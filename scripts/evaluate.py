"""Run explicit retrieval evaluations. Live providers require --allow-provider-calls."""
import argparse
import json
import sys

from app.corpus import SAMPLE
from app.evaluation import evaluate, load_cases
from app.retrieval import MIN_COVERAGE, Workbench

METHODS = ["keyword", "vector", "hybrid"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=[*METHODS, "all"], default="hybrid")
    parser.add_argument("--strategy", choices=["sections", "paragraphs", "fixed", "tables"], default="sections")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="all", help="tune on dev; look at test last")
    parser.add_argument("--min-coverage", type=float, default=MIN_COVERAGE, help="0 never refuses")
    parser.add_argument("--summary", action="store_true", help="print a short table instead of JSON")
    parser.add_argument("--require-hit", type=float, help="exit 1 if any method's hit rate is lower (used by CI)")
    parser.add_argument("--max-wrong-answers", type=int, help="exit 1 if more unanswerable questions than this get evidence (used by CI)")
    parser.add_argument("--allow-provider-calls", action="store_true")
    args = parser.parse_args(argv)
    bench = Workbench(json.loads(SAMPLE.read_text(encoding="utf-8")))
    if bench.provider.kind != "offline" and not args.allow_provider_calls:
        parser.error("Use --allow-provider-calls to opt in to model calls and any provider charges.")
    cases = [c for c in load_cases() if args.split in ("all", c["split"])]
    results = {m: evaluate(bench, cases, method=m, strategy=args.strategy, min_coverage=args.min_coverage) for m in (METHODS if args.method == "all" else [args.method])}
    if args.summary:
        print(f"{'method':<9}{'questions':>10}{'hit@3':>8}{'MRR':>8}{'wrongly refused':>17}{'wrongly answered':>18}")
        for method, r in results.items():
            print(f"{method:<9}{r['cases']:>10}{r['hit_at_k']:>8.3f}{r['mrr']:>8.3f}{str(r['wrongly_refused']) + ' of ' + str(r['answerable']):>17}{str(r['wrongly_answered']) + ' of ' + str(r['unanswerable']):>18}")
    else:
        print(json.dumps({"provider": bench.provider.kind, "embedding_model": bench.provider.embedding_model, "split": args.split,
                          "strategy": args.strategy, "min_coverage": args.min_coverage if bench.provider.kind == "offline" else None, "methods": results}, indent=2))
    failures = [f"{m}: hit@3 {r['hit_at_k']:.3f} is below {args.require_hit}" for m, r in results.items() if args.require_hit is not None and r["hit_at_k"] < args.require_hit]
    failures += [f"{m}: {r['wrongly_answered']} unanswerable questions got evidence, over {args.max_wrong_answers}" for m, r in results.items() if args.max_wrong_answers is not None and r["wrongly_answered"] > args.max_wrong_answers]
    for failure in failures:
        print("REGRESSION " + failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
