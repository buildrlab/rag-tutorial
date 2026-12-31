import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from qdrant_client.http.exceptions import ResponseHandlingException

from app.chunking import split_text
from app.corpus import CorpusError, load_corpus
from app.evaluation import load_cases
from app.providers import stem
from app.retrieval import StoreError, Workbench
from app.support import check_support
from scripts.build_site import build
from scripts.evaluate import main as evaluate_cli

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS = json.loads((ROOT / "data/documents.json").read_text(encoding="utf-8"))
TABLE = DOCUMENTS[3]["text"]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("QDRANT_URL", "RAG_CORPUS", "RAG_ALLOW_HOSTED_CORPUS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RAG_PROVIDER", "offline")


@pytest.fixture
def bench():
    return Workbench(DOCUMENTS)


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


# Refusing
def test_irrelevant_evidence_is_refused_but_shown_as_the_closest(bench):
    question = "What is the internal staging environment identifier?"
    refused = bench.retrieve(question)
    assert refused["refused"] and not refused["evidence"] and refused["closest"][0]["audience"] == "public"
    assert bench.retrieve(question, min_coverage=0)["evidence"]
    allowed = bench.retrieve(question, scope="engineering")["evidence"]
    assert any("NORTHSTAR-STAGING-42" in c["text"] for c in allowed)


def test_refusal_rule_never_overrules_learned_embeddings(bench, monkeypatch):
    bench.build("sections", 100, 15)
    vector = bench.provider.embed(["identifier"])
    monkeypatch.setattr(bench.provider, "embed", lambda texts, query=False: vector * len(texts))
    monkeypatch.setattr(bench.provider, "kind", "ollama")
    assert bench.retrieve("What is the internal staging environment identifier?")["evidence"]


def test_word_endings_match_without_touching_codes():
    assert stem("cancelled") == stem("cancellation") == stem("cancel")
    assert stem("deliveries") == stem("delivery")
    assert stem("ip65s") == "ip65s"


# Explaining a rank
def test_matches_add_up_to_the_keyword_score(bench):
    top = bench.retrieve("Trail 400 battery runtime", method="keyword")["evidence"][0]
    assert {m["term"] for m in top["matches"]} == {"trail", "400", "batter", "runtim"}
    assert sum(m["score"] for m in top["matches"]) == pytest.approx(top["score"], abs=.01)
    assert top["keyword_rank"] == 1


# Tables
def test_every_table_row_keeps_its_headings_and_footnote():
    chunks = split_text(TABLE, "tables", 80, 10)
    rows = [c for c in chunks if "Trail 400 | 14 hours" in c]
    assert len(rows) == 1
    assert "Battery runtime" in rows[0] and "# Product specifications" in rows[0] and "50 percent brightness" in rows[0]
    assert "Trail 200 | 8 hours" not in rows[0]
    assert all(len(c.split()) <= 80 for c in chunks)


def test_table_budget_is_respected_when_notes_or_rows_do_not_fit():
    tight = split_text(TABLE, "tables", 30, 5)
    assert all(len(c.split()) <= 30 for c in tight)
    assert any("50 percent brightness" in c for c in tight)
    wide = "a | b | c\n" + " | ".join(["word " * 15] * 3)
    assert all(len(c.split()) <= 20 for c in split_text(wide, "tables", 20, 0))


# Your own documents
def test_own_folder_is_read_page_by_page_and_bad_files_are_reported(tmp_path, monkeypatch):
    (tmp_path / "policies").mkdir()
    (tmp_path / "policies/leave.md").write_text("# Leave\nStaff receive 25 days of paid holiday.", encoding="utf-8")
    (tmp_path / "handbook.pdf").write_bytes((ROOT / "web/assets/northstar-handbook.pdf").read_bytes())
    (tmp_path / "broken.pdf").write_bytes(b"not a pdf")
    (tmp_path / "old.txt").write_bytes(b"\xff\xfe\x00")
    (tmp_path / "budget.xlsx").write_bytes(b"x")
    (tmp_path / ".secret.txt").write_text("hidden")
    (tmp_path / "link.txt").symlink_to(ROOT / "README.md")
    monkeypatch.setenv("RAG_CORPUS", str(tmp_path))
    documents, details = load_corpus()
    assert [d["id"] for d in documents] == ["handbook.pdf#page-1", "handbook.pdf#page-2", "policies/leave.md"]
    assert {s["file"] for s in details["skipped"]} == {"broken.pdf", "old.txt", "budget.xlsx", "link.txt"}
    assert Workbench(documents).retrieve("How many days of paid holiday?")["evidence"][0]["document_id"] == "policies/leave.md"


def test_own_files_are_never_sent_to_a_hosted_model_without_consent(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("private text")
    monkeypatch.setenv("RAG_CORPUS", str(tmp_path))
    with pytest.raises(CorpusError, match="RAG_ALLOW_HOSTED_CORPUS"):
        load_corpus("openai")
    monkeypatch.setenv("RAG_ALLOW_HOSTED_CORPUS", "1")
    assert len(load_corpus("openai")[0]) == 1


@pytest.mark.parametrize("content", [None, "[]", '[{"id":"a"}]', '[{"id":"a","title":"t","text":"x"},{"id":"a","title":"t","text":"y"}]'])
def test_unusable_corpus_is_explained(tmp_path, monkeypatch, content):
    path = tmp_path / "docs.json"
    if content is not None:
        path.write_text(content)
    monkeypatch.setenv("RAG_CORPUS", str(path))
    with pytest.raises(CorpusError):
        load_corpus()


# Comparing
def test_compare_runs_the_same_question_three_ways(client):
    data = client.post("/api/compare", json={"question": "How long does a refund take?"}).json()
    assert list(data["methods"]) == ["keyword", "vector", "hybrid"]
    assert all(m["method"] == name for name, m in data["methods"].items())


# Citation support
@pytest.mark.parametrize("answer,status", [
    ("Return it within 30 days of delivery [1].", "matched"),
    ("Return it within 30 days of delivery. [1]", "matched"),
    ("Return it within 45 days of delivery [1].", "unsupported"),
    ("Return it within ten days of delivery [1].", "unsupported"),
    ("Return it within 30 days of delivery.", "uncited"),
    ("Return it within 30 days of delivery [2].", "invalid"),
    ("Bananas ripen quickly in warm kitchens [1].", "weak"),
])
def test_each_sentence_is_checked_against_its_own_source(answer, status):
    assert [s["status"] for s in check_support(answer, [{"text": "Unopened items: return within 30 days of delivery."}])] == [status]


# Evaluation
def test_question_set_is_balanced_and_valid():
    cases, ids = load_cases(), {d["id"]: d["audience"] for d in DOCUMENTS}
    assert len(cases) == len({c["question"] for c in cases}) == 100
    assert sum(c["split"] == "test" for c in cases) == 50
    assert all(c["expected"] is None or c["expected"] in ids for c in cases)
    assert all(ids[c["expected"]] == "public" or c.get("scope") == "engineering" for c in cases if c["expected"])


def test_evaluation_command_fails_on_a_regression(capsys):
    assert evaluate_cli(["--method", "all", "--summary", "--require-hit", "0.68", "--max-wrong-answers", "6"]) == 0
    assert evaluate_cli(["--summary", "--min-coverage", "0", "--max-wrong-answers", "6"]) == 1
    assert "REGRESSION hybrid" in capsys.readouterr().err


def test_browser_benchmark_reports_both_kinds_of_mistake(client):
    data = client.post("/api/evaluate", json={}).json()
    assert data["cases"] == 100 and data["wrongly_answered"] <= 6
    assert set(data["by_split"]) == {"dev", "test"} and "paraphrase" in data["by_kind"]


# A vector store that is starting, restarting or gone
def unreachable(*args, **kwargs):
    raise ResponseHandlingException(ConnectionError("refused"))


def test_store_failure_is_retried_once_then_explained(bench, monkeypatch):
    attempts, real = [], bench.db.query_points
    monkeypatch.setattr(bench, "retry_delay", 0)

    def flaky(*args, **kwargs):
        attempts.append(1)
        return unreachable() if len(attempts) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(bench.db, "query_points", flaky)
    assert bench.retrieve("How long does a refund take?")["evidence"] and len(attempts) == 2
    monkeypatch.setattr(bench.db, "query_points", unreachable)
    with pytest.raises(StoreError, match="not answering"):
        bench.retrieve("How long does a refund take?")


def test_api_reports_a_missing_store_clearly(client, monkeypatch):
    from app.main import bench as live
    assert client.get("/api/ready").json() == {"status": "ready"}
    monkeypatch.setattr(live, "retry_delay", 0)
    monkeypatch.setattr(live.db, "query_points", unreachable)
    monkeypatch.setattr(live.db, "get_collections", unreachable)
    response = client.post("/api/query", json={"question": "How long does a refund take?"})
    assert response.status_code == 503 and "not answering" in response.json()["detail"]
    assert client.get("/api/ready").status_code == 503
    assert client.get("/api/health").status_code == 200


def test_half_built_index_is_rebuilt(bench):
    name, chunks = bench.build("fixed", 40, 5)
    bench.db.delete(name, points_selector=[chunks[0]["id"]])
    bench.indexes.clear()
    bench.build("fixed", 40, 5)
    assert bench.db.count(name).count == len(chunks)


# The version with no server
def test_static_site_has_no_server_links_and_can_be_rebuilt(tmp_path):
    out = build(build(tmp_path / "site"))
    lessons = (out / "lessons.js").read_text(encoding="utf-8")
    assert 'href="api/' not in lessons and 'href="/' not in lessons and 'href="docs"' not in lessons
    assert 'content="static"' in (out / "index.html").read_text(encoding="utf-8")
    for name in ("chunking", "providers", "retrieval"):
        assert (out / f"source/{name}.py.txt").exists()


def test_static_site_refuses_a_folder_it_did_not_make(tmp_path):
    (tmp_path / "thesis.txt").write_text("keep me")
    with pytest.raises(SystemExit):
        build(tmp_path)
    assert [f.name for f in tmp_path.iterdir()] == ["thesis.txt"]


def test_download_leaves_out_the_readers_own_files():
    with ZipFile(ROOT / "web/starter.zip") as archive:
        names = archive.namelist()
    assert "rag-field-guide/my-documents/.gitkeep" in names and "rag-field-guide/web/engine.js" in names
    assert not [n for n in names if "/my-documents/" in n and not n.endswith(".gitkeep")]
