"""One scoring routine for the browser benchmark, the CLI and CI."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_cases():
    return json.loads((ROOT / "data/evaluation.json").read_text(encoding="utf-8"))


def summarise(rows):
    """Answerable and unanswerable questions fail in opposite ways, so they are never averaged together."""
    answerable = [r for r in rows if r["expected"]]
    unanswerable = [r for r in rows if not r["expected"]]
    return {"cases": len(rows), "answerable": len(answerable), "unanswerable": len(unanswerable),
            "hit_at_k": sum(r["hit"] for r in answerable) / len(answerable) if answerable else None,
            "mrr": sum(r["reciprocal_rank"] for r in answerable) / len(answerable) if answerable else None,
            "wrongly_refused": sum(r["empty_result"] for r in answerable),
            "wrongly_answered": sum(not r["empty_result"] for r in unanswerable)}


def evaluate(bench, cases, **settings):
    settings.pop("scope", None)  # Each question states who is asking; that is part of the test.
    rows = []
    for case in cases:
        result = bench.retrieve(case["question"], scope=case.get("scope", "public"), **settings)
        found = list(dict.fromkeys(c["document_id"] for c in result["evidence"]))
        rank = found.index(case["expected"]) + 1 if case["expected"] in found else None
        rows.append({**case, "retrieved": found, "hit": bool(rank) if case["expected"] else None,
                     "reciprocal_rank": 1 / rank if rank else 0, "empty_result": not found, "coverage": result["coverage"]})
    groups = {name: {value: summarise([r for r in rows if r[name] == value]) for value in dict.fromkeys(r[name] for r in rows)} for name in ("split", "kind")}
    return {"rows": rows, **summarise(rows), "by_split": groups["split"], "by_kind": groups["kind"]}
