"""Dense + lexical retrieval, RRF, evidence budgets and versioned Qdrant indexes."""
import hashlib
import json
import math
import os
import threading
import time
from collections import Counter, OrderedDict

import httpx
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from .chunking import chunk_documents
from .providers import Provider, terms


STORE_ERRORS = (ResponseHandlingException, UnexpectedResponse, httpx.TransportError, ConnectionError)
MIN_COVERAGE = 0.35  # Chosen on the dev half of data/evaluation.json; the test half was scored once, afterwards.


def inverse_frequency(token_lists):
    """How rare each word is in the documents this reader may see. An unseen word scores highest."""
    n, df = len(token_lists), Counter(t for doc in token_lists for t in set(doc))
    return lambda t: math.log(1 + (n - df[t] + .5) / (df[t] + .5))


def bm25_parts(query, chunks):
    """BM25 contribution of every matching word, per chunk, so a rank can be explained."""
    tokens = [terms(c["text"]) for c in chunks]
    avg = sum(map(len, tokens)) / max(len(tokens), 1) or 1
    rarity, words, result = inverse_frequency(tokens), sorted(set(terms(query))), []
    for doc in tokens:
        tf = Counter(doc)
        result.append({t: rarity(t) * tf[t] * 2.5 / (tf[t] + 1.5 * (1 - .75 + .75 * len(doc) / avg)) for t in words if tf[t]})
    return result


def ordered(scores):
    """Best first. Ties keep document order, so every store and the browser version agree."""
    return [(identity, score) for _, _, identity, score in sorted((-round(score, 6), position, identity, score) for position, (identity, score) in enumerate(scores))]


def bm25(query, chunks):
    return ordered([(c["id"], sum(p.values())) for c, p in zip(chunks, bm25_parts(query, chunks)) if p])


def coverage(query, texts, chunks):
    """Share of the question's wording, weighted by rarity, that the best single passage contains.

    A transparent lexical measure for the offline lab. It is NOT a calibrated confidence score, and it
    refuses good questions that use different words from the document.
    """
    words = sorted(set(terms(query)))
    rarity = inverse_frequency([terms(c["text"]) for c in chunks])
    total = sum(rarity(t) for t in words)
    if not total:
        return 0.0
    return max((sum(rarity(t) for t in words if t in found) / total for found in (set(terms(text)) for text in texts)), default=0.0)


def fuse(rankings, order, constant=60):
    scores = Counter()
    for ranking in rankings:
        for rank, (identity, _) in enumerate(ranking, 1):
            scores[identity] += 1 / (constant + rank)
    return ordered([(identity, scores[identity]) for identity in order if scores[identity]])


def pack_context(chunks, budget):
    packed, used = [], 0
    for chunk in chunks:
        # Never truncate a chunk and then pretend its full citation supported the answer.
        if used + chunk["words"] <= budget:
            packed.append(chunk)
            used += chunk["words"]
    return packed


class StoreError(RuntimeError):
    """The vector database could not answer. Safe to show to the reader."""


class Workbench:
    retry_delay = 1.5

    def __init__(self, documents, path=":memory:", provider=None, max_indexes=None):
        self.documents = documents
        self.provider = provider or Provider()
        self.lock = threading.RLock()
        url = os.getenv("QDRANT_URL")
        self.db = QdrantClient(url=url, timeout=30) if url else QdrantClient(location=":memory:") if path == ":memory:" else QdrantClient(path=path)
        # Each distinct (strategy, size, overlap) builds a collection and, with a hosted provider, re-embeds
        # every document. Cap the cache and drop the least recently used collection so cost and storage stay bounded.
        self.max_indexes = max(1, max_indexes or int(os.getenv("RAG_MAX_INDEXES", "8")))
        self.indexes = OrderedDict()

    def ready(self):
        """True when the vector store answers. Used by the readiness probe, not by queries."""
        try:
            self.db.get_collections()
            return True
        except STORE_ERRORS:
            return False

    def build(self, strategy, size, overlap):
        with self.lock:
            contract = {"provider": self.provider.kind, "model": self.provider.embedding_model, "chunker": "word-v2", "strategy": strategy, "size": size, "overlap": overlap, "documents": self.documents}
            fingerprint = hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()[:20]
            name = "rag_" + fingerprint
            if name in self.indexes:
                self.indexes.move_to_end(name)
                return name, self.indexes[name]
            chunks = chunk_documents(self.documents, strategy, size, overlap)
            # Interrupted builds are rebuilt, not accepted just because a collection exists.
            if self.db.collection_exists(name) and self.db.count(name, exact=True).count != len(chunks):
                self.db.delete_collection(name)
            if not self.db.collection_exists(name):
                vectors = []
                for start in range(0, len(chunks), 32):
                    vectors.extend(self.provider.embed([c["text"] for c in chunks[start:start + 32]]))
                self.db.create_collection(name, vectors_config=models.VectorParams(size=len(vectors[0]), distance=models.Distance.COSINE))
                points = [models.PointStruct(id=c["id"], vector=v, payload=c) for c, v in zip(chunks, vectors)]
                for start in range(0, len(points), 128):
                    self.db.upsert(name, points=points[start:start + 128], wait=True)
                if self.db.count(name, exact=True).count != len(chunks):
                    self.db.delete_collection(name)
                    raise StoreError("The vector index did not store every chunk. Check the Qdrant logs and disk space, then try again.")
            self.indexes[name] = chunks
            while len(self.indexes) > self.max_indexes:
                oldest, _ = self.indexes.popitem(last=False)
                self.db.delete_collection(oldest)
            return name, chunks

    def retrieve(self, *args, **kwargs):
        """Search, retrying once if the store dropped the connection (it may still be starting)."""
        for attempt in (1, 2):
            try:
                return self._retrieve(*args, **kwargs)
            except STORE_ERRORS as exc:
                # The store may have restarted without its data, so do not trust the cached list of indexes.
                with self.lock:
                    self.indexes.clear()
                if attempt == 2:
                    raise StoreError("The vector database is not answering. It may still be starting: wait a few seconds and try again, or run `docker compose logs qdrant`.") from exc
                time.sleep(self.retry_delay)

    def _retrieve(self, question, strategy="sections", size=100, overlap=15, method="hybrid", top_k=3, scope="public", budget=500, min_coverage=MIN_COVERAGE):
        with self.lock:
            name, all_chunks = self.build(strategy, size, overlap)
            allowed = ["public"] if scope == "public" else ["public", "engineering"]
            chunks = [c for c in all_chunks if c.get("audience", "public") in allowed]
            by_id = {c["id"]: c for c in chunks}
            parts = {c["id"]: p for c, p in zip(chunks, bm25_parts(question, chunks))}
            lexical = bm25(question, chunks)
            dense = []
            if method != "keyword" and chunks:
                vector = self.provider.embed([question], query=True)[0]
                hits = self.db.query_points(name, query=vector, query_filter=models.Filter(must=[models.FieldCondition(key="audience", match=models.MatchAny(any=allowed))]), limit=len(chunks) if len(chunks) <= 200 else 20, with_payload=False).points
                scores = {str(p.id): p.score for p in hits if p.score > 0}
                dense = ordered([(i, scores[i]) for i in by_id if i in scores])[:20]
            ranked = lexical if method == "keyword" else dense if method == "vector" else fuse([lexical[:20], dense], by_id)
            offline = self.provider.kind == "offline"
            if offline:
                ranked = [(i, s) for i, s in ranked if parts[i]]
            places = {kind: {i: rank for rank, (i, _) in enumerate(ranking, 1)} for kind, ranking in (("keyword", lexical), ("vector", dense))}
            selected = [{**by_id[i], "score": round(score, 5), "keyword_rank": places["keyword"].get(i), "vector_rank": places["vector"].get(i),
                         "matches": [{"term": t, "score": round(v, 3)} for t, v in sorted(parts[i].items(), key=lambda p: (-round(p[1], 6), p[0]))]}
                        for i, score in ranked[:top_k]]
            evidence = pack_context(selected, budget)
            covered = coverage(question, [c["text"] for c in evidence], chunks)
            # Offline, refuse rather than quote a passage that shares only a stray word with the question.
            # Learned embeddings match different wording, so this lexical test must not overrule them.
            refused = offline and bool(evidence) and covered < min_coverage
            return {"collection": name, "chunks_total": len(all_chunks), "candidates": selected, "evidence": [] if refused else evidence,
                    "closest": evidence[:1] if refused else [], "coverage": round(covered, 3), "min_coverage": min_coverage if offline else None,
                    "refused": refused, "ranking": {"keyword": lexical[:5], "vector": dense[:5]}, "method": method}
