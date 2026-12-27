"""Offline contract tests for SQLite benchmark catalogs."""
import json
import sqlite3
from contextlib import closing

import pytest

from evals.verify import verify
from pipeline.sqlite_catalog import build_sqlite_catalog


def test_snapshot(tmp_path):
    path = tmp_path / "school #1?.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE "School ""Code" (
                id INTEGER PRIMARY KEY AUTOINCREMENT, "School Name" TEXT NOT NULL
            );
            INSERT INTO "School ""Code" ("School Name") VALUES ('private value');
            CREATE TABLE scores (
                cds INTEGER REFERENCES "school ""code"(ID),
                other INTEGER REFERENCES "School ""Code",
                score REAL DEFAULT 0, doubled AS (score * 2)
            );
            CREATE VIEW result AS SELECT * FROM scores;
        """)
    before = path.read_bytes()
    catalog = build_sqlite_catalog(path, "schools")
    assert catalog == build_sqlite_catalog(path, "schools")
    assert path.read_bytes() == before
    assert not verify(catalog)
    assert "private value" not in json.dumps(catalog)
    assert catalog["database"] == "schools"
    assert catalog["stats"] == {
        "tables": 2, "columns": 6, "fkCoverage": 1, "docCoverage": 0, "orphans": 0,
    }
    school, scores = catalog["tables"]
    assert school["rows"] == 1 and scores["rows"] == 0
    assert school["columns"][0]["primaryKey"]
    assert not school["columns"][0]["nullable"]
    assert not school["columns"][1]["nullable"]
    assert scores["columns"][2]["default"] == "0"
    assert scores["columns"][3]["name"] == "doubled"
    assert {e["via"] for e in catalog["edges"]} == {"cds -> id", "other -> id"}
    assert all(e["to"] == 'School "Code' for e in catalog["edges"])


def test_composite_and_missing_references(tmp_path):
    path = tmp_path / "concert.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE concert (a TEXT, b TEXT, PRIMARY KEY (b, a));
            CREATE TABLE singer (x, y, z REFERENCES missing,
                                 FOREIGN KEY (x, y) REFERENCES concert);
        """)
    catalog = build_sqlite_catalog(path)
    assert not verify(catalog)
    assert catalog["database"] == "concert"
    assert catalog["edges"] == [
        {"from": "singer", "to": "concert", "via": "x -> b, y -> a", "enforced": True},
    ]
    assert catalog["tables"][0]["columns"][0]["nullable"]
    assert catalog["tables"][1]["status"] == "warning"
    assert catalog["healthScore"] < 100


def test_missing_file_is_not_created(tmp_path):
    path = tmp_path / "absent.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        build_sqlite_catalog(path)
    assert not path.exists()
