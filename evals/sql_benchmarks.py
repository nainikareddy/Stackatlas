"""Prepare and check SQLite dev cases from Dream-AI-HUST/sql_benchmarks."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

REVISION = "875719426f36fcd418c589dac3b610f92506532e"
ARCHIVE = f"datasets/Dream-AI-HUST/sql_benchmarks@{REVISION}/benchmarks.zip"
# Dev split directory, database subdirectory, reference SQL field.
SUITES = {
    "spider": ("benchmarks/spider_data", "database", "query"),
    "bird": ("benchmarks/bird/dev", "dev_databases", "SQL"),
}


@dataclass(frozen=True)
class Case:
    id: int
    db_id: str
    question: str
    reference_sql: str
    evidence: str
    db_path: Path


def _download(cache: Path, members: dict[Path, str]) -> None:
    missing = {path: name for path, name in members.items() if not path.is_file()}
    if not missing:
        return

    from huggingface_hub import HfFileSystem

    # Seek via HTTP ranges instead of fetching the full 19 GB archive.
    with HfFileSystem().open(ARCHIVE, "rb", block_size=4 << 20) as remote, \
            zipfile.ZipFile(remote) as archive, \
            tempfile.TemporaryDirectory(dir=cache) as tmp:
        for path, name in missing.items():
            staging = Path(tmp) / path.name
            with archive.open(name) as src, staging.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
            staging.replace(path)


def prepare(suite: str, cache_dir: Path, limit: int | None = None) -> list[Case]:
    """Cache only the selected split metadata and the databases its cases need."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    root, databases, sql_field = SUITES[suite]
    cache = Path(cache_dir) / REVISION / suite
    cache.mkdir(parents=True, exist_ok=True)
    metadata = cache / "dev.json"
    _download(cache, {metadata: f"{root}/dev.json"})
    cases = []
    members = {}
    for index, row in enumerate(json.loads(metadata.read_bytes())[:limit]):
        db_id = row["db_id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", db_id):
            raise ValueError(f"invalid database id: {db_id!r}")
        path = cache / f"{db_id}.sqlite"
        members[path] = f"{root}/{databases}/{db_id}/{path.name}"
        cases.append(Case(row.get("question_id", index), db_id, row["question"],
                          row[sql_field], row.get("evidence", ""), path))
    _download(cache, members)
    return cases


def _read_only(action, arg1, arg2, database, source):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                  sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _decode_text(raw: bytes) -> str | bytes:
    # Spider wta_1 contains invalid UTF-8. Preserve distinct values for scoring.
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return raw


def execute(db_path: Path, sql: str, *, timeout: float = 10, max_rows: int = 300_000) -> list[tuple]:
    """Execute one SELECT on an isolated connection; never silently truncate rows."""
    if timeout <= 0 or max_rows < 1:
        raise ValueError("timeout and max_rows must be positive")
    uri = Path(db_path).resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as conn:
        conn.text_factory = _decode_text
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.set_authorizer(_read_only)
        deadline = time.monotonic() + timeout
        conn.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
        try:
            cursor = conn.execute(sql)
            if cursor.description is None:
                raise sqlite3.ProgrammingError("expected a query returning columns")
            rows = cursor.fetchmany(max_rows + 1)
        except sqlite3.Warning as exc:  # Python 3.10 reports multiple statements this way.
            raise sqlite3.ProgrammingError(str(exc)) from exc
        if len(rows) > max_rows:
            raise sqlite3.DataError(f"result exceeds {max_rows} rows")
        return rows


def _check(case: Case) -> str | None:
    try:
        execute(case.db_path, case.reference_sql)
    except sqlite3.Error as exc:
        return f"case {case.id} ({case.db_id}): {exc}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=SUITES)
    parser.add_argument("--cache-dir", type=Path, default=Path.home() / ".cache/stackatlas")
    parser.add_argument("--limit", type=int, help="prepare the first N cases")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if args.workers < 1 or (args.limit is not None and args.limit < 1):
        parser.error("workers and limit must be positive")
    cases = prepare(args.suite, args.cache_dir, args.limit)
    print(f"{args.suite} dev: {len(cases)} cases, {len({c.db_id for c in cases})} databases")
    if args.prepare_only:
        return 0
    failures = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for error in pool.map(_check, cases):
            if error:
                print(error)
                failures += 1
    print(f"Reference queries executed: {len(cases) - failures}/{len(cases)}")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
