"""The guide runs without a server using web/engine.js. It must teach the same results as the Python code."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.chunking import split_text
from app.evaluation import evaluate, load_cases
from app.providers import terms
from app.retrieval import Workbench
from app.support import check_support

ROOT = Path(__file__).resolve().parent.parent
TEXT = "# Prices\nIntro line.\n\nModel | Weight\n--- | ---\nA1 | B2 | C3\nTrail 200 | 310 | IP54\n\nNote the café's naïve cancellations: 1,000 units, running_total e-mail.\n\n## Next\n" + "word " * 45 + "\n\nshort paragraph\n\nanother one here"
SUPPORT = [["Return it in 30 days. [1] Refunds take ten days [1]. Nobody pays. It is 45 days [1][2]! Bananas ripen quickly in warm kitchens [1].", ["Return within 30 days. Refunds take 5 to 10 days."]]]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is only needed to check the browser engine")
def test_browser_and_python_agree_on_every_question(monkeypatch):
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.setenv("RAG_PROVIDER", "offline")
    chunking = [[TEXT, strategy, size, 5] for strategy in ("fixed", "paragraphs", "sections", "tables") for size in (20, 60)]
    retrieval = [{"method": m} for m in ("keyword", "vector", "hybrid")] + [{"strategy": "tables", "size": 60, "overlap": 5, "top_k": 6, "min_coverage": 0}, {"strategy": "fixed", "size": 30, "overlap": 10, "budget": 50}]
    run = subprocess.run(["node", str(ROOT / "tests/browser_engine.mjs")], input=json.dumps({"text": TEXT, "chunking": chunking, "retrieval": retrieval, "support": SUPPORT}), capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    browser = json.loads(run.stdout)
    assert browser["hash"] == hashlib.sha256(("é" * 70).encode()).hexdigest()
    assert browser["terms"] == terms(TEXT)
    assert browser["chunks"] == [split_text(*c) for c in chunking]
    assert browser["support"] == [check_support(a, [{"text": p} for p in passages]) for a, passages in SUPPORT]
    bench, cases = Workbench(json.loads((ROOT / "data/documents.json").read_text(encoding="utf-8"))), load_cases()
    for settings, results in zip(retrieval, browser["retrieval"]):
        for case, theirs in zip(cases, results):
            ours = bench.retrieve(case["question"], scope=case.get("scope", "public"), **settings)
            label = f'{settings} {case["question"]}'
            assert theirs["order"] == [[c["document_id"], c["chunk"]] for c in ours["candidates"]], label
            assert (theirs["evidence"], theirs["refused"]) == (len(ours["evidence"]), ours["refused"]), label
            assert theirs["coverage"] == pytest.approx(ours["coverage"], abs=.0011), label
            assert [[m["term"] for m in c] for c in theirs["matches"]] == [[m["term"] for m in c["matches"]] for c in ours["candidates"]], label
    ours = evaluate(bench, cases)
    ours.pop("rows")
    assert browser["summary"] == json.loads(json.dumps(ours))
