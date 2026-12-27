"""Export blind dev questions or score a JSON object mapping question IDs to SQL.

    python -m evals.benchmark_accuracy spider --per-db 2 --seed 42 > questions.json
    python -m evals.benchmark_accuracy spider --per-db 2 --seed 42 --predictions arm.json

Omit --per-db for a full split. Give predictors only the exported questions and
their assigned database context, never the cache. This local execution metric
is not the official Spider or BIRD evaluator. Compare exact tuples (including
column order and duplicates), in sequence only for an outer reference ORDER BY.
Missing and invalid predictions count as misses; failed references are reported
and excluded. As with any single snapshot, matching rows need not imply equivalent SQL.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evals.sql_benchmarks import REVISION, SUITES, Case, execute, prepare


def sample_cases(cases: list[Case], per_db: int, seed: int) -> list[Case]:
    groups = defaultdict(list)
    for case in cases:
        groups[case.db_id].append(case)
    rng = random.Random(seed)
    return [case for db in sorted(groups)
            for case in rng.sample(groups[db], min(per_db, len(groups[db])))]


def blind_questions(cases):
    return [
        {"id": c.id, "db_id": c.db_id, "question": c.question,
         **({"evidence": c.evidence} if c.evidence else {})}
        for c in cases
    ]


def load_predictions(path: Path, cases: list[Case]) -> dict[str, str]:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate prediction ID: {key}")
            result[key] = value
        return result

    predictions = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(predictions, dict) or not all(isinstance(s, str) for s in predictions.values()):
        raise ValueError("expected a JSON object mapping IDs to SQL strings")
    unknown = predictions.keys() - {str(c.id) for c in cases}
    if unknown:
        raise ValueError(f"IDs outside the selected split/sample: {sorted(unknown)}")
    return predictions


# Ignore quoted text, comments and nested SELECT/window clauses.
_TOKENS = re.compile(
    r"""--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|"(?:""|[^"])*"|\x60[^\x60]*\x60|\[[^\]]*\]|\w+|\S""",
    re.DOTALL,
)


def ordered(sql: str) -> bool:
    depth = 0
    previous = None
    for match in _TOKENS.finditer(sql):
        token = match.group().upper()
        if token.startswith(("--", "/*")):
            continue
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        if depth == 0 and previous == "ORDER" and token == "BY":
            return True
        previous = token
    return False


def score_case(case: Case, sql: str) -> dict:
    result = {"id": case.id, "db_id": case.db_id}
    try:
        expected = execute(case.db_path, case.reference_sql)
    except sqlite3.Error as exc:
        return dict(result, status="reference_error", error=str(exc))
    if not sql.strip():
        return dict(result, status="missing")
    try:
        actual = execute(case.db_path, sql)
    except (sqlite3.Error, ValueError) as exc:
        return dict(result, status="prediction_error", error=str(exc))
    if ordered(case.reference_sql):
        match = actual == expected
    else:
        match = Counter(actual) == Counter(expected)
    return dict(result, status="correct" if match else "incorrect")


def score(cases: list[Case], predictions: dict[str, str], workers: int = 4) -> dict:
    def check(case):
        return score_case(case, predictions.get(str(case.id), ""))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(check, cases))
    counts = Counter(r["status"] for r in results)
    scored = len(results) - counts["reference_error"]
    return {
        "total": len(results), "scored": scored, "correct": counts["correct"],
        "accuracy": counts["correct"] / scored if scored else None,
        "counts": counts, "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("suite", choices=SUITES)
    parser.add_argument("--cache-dir", type=Path, default=Path.home() / ".cache/stackatlas")
    parser.add_argument("--per-db", type=int, help="sample up to N questions per database")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--predictions", type=Path, help="score this file instead of exporting questions")
    args = parser.parse_args()
    if args.workers < 1 or (args.per_db is not None and args.per_db < 1):
        parser.error("workers and per-db must be positive")
    cases = prepare(args.suite, args.cache_dir)
    if args.per_db:
        cases = sample_cases(cases, args.per_db, args.seed)
    if not args.predictions:
        print(json.dumps(blind_questions(cases), indent=2))
        return 0
    try:
        predictions = load_predictions(args.predictions, cases)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    report = score(cases, predictions, args.workers)
    report.update(suite=args.suite, split="dev", revision=REVISION,
                  per_db=args.per_db, seed=args.seed)
    print(json.dumps(report, indent=2))
    return int(report["scored"] != report["total"] or not report["scored"])


if __name__ == "__main__":
    raise SystemExit(main())
