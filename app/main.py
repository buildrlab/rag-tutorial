import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from .chunking import split_text
from .corpus import load_corpus
from .evaluation import evaluate as run_evaluation, load_cases
from .ingest import extract
from .providers import Provider, ProviderError
from .retrieval import MIN_COVERAGE, StoreError, Workbench
from .support import check_support

ROOT = Path(__file__).resolve().parent.parent
provider = Provider()
docs, corpus = load_corpus(provider.kind)
bench = Workbench(docs, provider=provider)
app = FastAPI(title="RAG Field Guide API", version="0.2.0", description="Local teaching application. Do not expose this unauthenticated lab to the internet.")


@app.exception_handler(ProviderError)
@app.exception_handler(StoreError)
async def dependency_failed(request: Request, exc: Exception):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.middleware("http")
async def protect_local_lab(request: Request, call_next):
    # Prevent cross-origin browser writes to a local unauthenticated teaching server.
    origin = request.headers.get("origin")
    extra = {o.strip().rstrip("/") for o in os.getenv("RAG_ALLOWED_ORIGINS", "").split(",") if o.strip()}
    if request.method == "POST" and origin and origin != str(request.base_url).rstrip("/") and origin.rstrip("/") not in extra:
        return JSONResponse({"detail": "Cross-origin requests are not allowed."}, status_code=403)
    size = request.headers.get("content-length")
    if size:
        try:
            too_big = int(size) > 3 * 1024 * 1024 + 16_384
        except ValueError:
            return JSONResponse({"detail": "Invalid Content-Length header."}, status_code=400)
        if too_big:
            return JSONResponse({"detail": "Request exceeds the 3 MB lab limit."}, status_code=413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    return response


class Settings(BaseModel):
    strategy: Literal["fixed", "paragraphs", "sections", "tables"] = "sections"
    size: int = Field(100, ge=20, le=400)
    overlap: int = Field(15, ge=0, le=100)
    method: Literal["keyword", "vector", "hybrid"] = "hybrid"
    top_k: int = Field(3, ge=1, le=6)
    scope: Literal["public", "engineering"] = "public"
    budget: int = Field(500, ge=50, le=1500)
    min_coverage: float = Field(MIN_COVERAGE, ge=0, le=1)

    @model_validator(mode="after")
    def check_overlap(self):
        if self.overlap >= self.size:
            raise ValueError("Overlap must be smaller than the chunk size.")
        return self


class Query(Settings):
    question: str = Field(min_length=3, max_length=1000)


class SupportRequest(BaseModel):
    answer: str = Field(min_length=1, max_length=5000)
    passages: list[str] = Field(min_length=1, max_length=6)


class ChunkRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    strategy: Literal["fixed", "paragraphs", "sections", "tables"] = "sections"
    size: int = Field(60, ge=20, le=400)
    overlap: int = Field(10, ge=0, le=100)


@app.get("/api/health")
def health():
    return {"status": "ok", "provider": bench.provider.kind, "embedding_model": bench.provider.embedding_model,
            "generation_model": bench.provider.generation_model, "documents": len(bench.documents),
            "vector_store": "Qdrant server" if os.getenv("QDRANT_URL") else "Qdrant embedded (in memory)",
            "ocr_available": bool(shutil.which("tesseract") and shutil.which("pdftoppm")),
            "corpus": corpus,
            "data_leaves_machine": bench.provider.kind == "openai"}


@app.get("/api/ready")
def ready():
    """Health says the process is up. Ready says it can also reach its vector store."""
    if not bench.ready():
        return JSONResponse({"status": "starting", "detail": "Waiting for the vector database."}, status_code=503)
    return {"status": "ready"}


@app.get("/api/documents")
def documents():
    return bench.documents


@app.post("/api/chunks")
def chunks(request: ChunkRequest):
    try:
        result = split_text(request.text, request.strategy, request.size, request.overlap)
        return {"chunks": result, "word_counts": [len(c.split()) for c in result]}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/query")
def query(request: Query):
    start = time.perf_counter()
    result = bench.retrieve(**request.model_dump())
    retrieval_ms = (time.perf_counter() - start) * 1000
    answer = bench.provider.answer(request.question, result["evidence"])
    citations = [int(v) for v in re.findall(r"\[(\d+)\]", answer["text"])]
    valid = all(1 <= i <= len(result["evidence"]) for i in citations)
    generated = bench.provider.kind != "offline" and bool(result["evidence"])
    return {**result, "answer": answer["text"], "usage": answer["usage"], "abstained": answer["abstained"],
            "citation_ids_valid": valid, "citations_present": bool(citations),
            "citation_check": "Lexical check only; factual support still requires evaluation.",
            "support": check_support(answer["text"], result["evidence"]) if generated else [],
            "retrieval_ms": round(retrieval_ms, 1), "total_ms": round((time.perf_counter() - start) * 1000, 1),
            "provider": bench.provider.kind, "context_words": sum(c["words"] for c in result["evidence"])}


@app.post("/api/compare")
def compare(request: Query):
    """The same question through all three retrieval methods. No answer is generated."""
    settings = request.model_dump(exclude={"method"})
    return {"question": request.question, "methods": {method: bench.retrieve(method=method, **settings) for method in ("keyword", "vector", "hybrid")}}


@app.post("/api/support")
def support(request: SupportRequest):
    return {"sentences": check_support(request.answer, [{"text": p} for p in request.passages])}


@app.post("/api/evaluate")
def evaluate(request: Settings):
    if bench.provider.kind != "offline":
        raise HTTPException(409, "The browser benchmark runs offline only. Use the evaluation CLI for an explicit live-model run.")
    if corpus["kind"] != "sample":
        raise HTTPException(409, "These questions are about the Northstar sample, and you have loaded your own documents. Clear RAG_CORPUS to run the benchmark.")
    return {**run_evaluation(bench, load_cases(), **request.model_dump()),
            "note": "A small synthetic retrieval benchmark, not answer accuracy. Refusing more often lowers wrong answers and raises wrong refusals; there is no setting that fixes both."}


@app.post("/api/extract")
async def extraction(file: UploadFile = File(...)):
    # Preview only. Uploading is not consent to send content to a hosted model.
    content = await file.read(3 * 1024 * 1024 + 1)
    try:
        pages = extract(file.filename or "upload.txt", content)
        return {"pages": pages, "filename": Path(file.filename or "upload").name,
                "note": "Extracted locally for inspection only. It has not been added to the index or sent to an inference provider."}
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(422, "Extraction failed. Check the file format, OCR availability and page quality.") from exc


@app.get("/api/source/{name}")
def source(name: str):
    allowed = {"chunking.py", "providers.py", "retrieval.py", "ingest.py", "corpus.py", "evaluation.py", "support.py"}
    if name not in allowed:
        raise HTTPException(404)
    return FileResponse(ROOT / "app" / name, media_type="text/plain")


@app.get("/api/readme")
def readme():
    return FileResponse(ROOT / "README.md", media_type="text/plain")


app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="tutorial")
