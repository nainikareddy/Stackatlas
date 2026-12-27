"""Offline connector tests with the archive layout of both dev splits."""
import io
import json
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import Mock

import huggingface_hub
import pytest

from evals.sql_benchmarks import ARCHIVE, REVISION, execute, prepare


def _database(path, number):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE items (n INTEGER)")
        conn.execute("INSERT INTO items VALUES (?)", (number,))
        conn.commit()
    return path


@pytest.fixture
def archive(tmp_path, monkeypatch):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        spider = "benchmarks/spider_data"
        bird = "benchmarks/bird/dev"
        rows = [{"db_id": name, "question": "Number?", "query": "SELECT n FROM items"}
                for name in ("a", "a", "b")]
        z.writestr(f"{spider}/dev.json", json.dumps(rows))
        z.writestr(f"{bird}/dev.json", json.dumps([
            {"db_id": "a", "question": "Number?", "SQL": "SELECT n FROM items",
             "question_id": 42, "evidence": "Use items"}
        ]))
        for index, member in enumerate((f"{spider}/database/a/a.sqlite",
                                        f"{spider}/database/b/b.sqlite",
                                        f"{bird}/dev_databases/a/a.sqlite")):
            z.write(_database(tmp_path / str(index), index), member)

    def open_zip(path, mode, **kwargs):
        assert path == ARCHIVE and mode == "rb"
        return io.BytesIO(data.getvalue())

    fs = Mock()
    fs.open.side_effect = open_zip
    monkeypatch.setattr(huggingface_hub, "HfFileSystem", lambda: fs)
    return fs


def test_incremental_cache_and_parallel_routing(tmp_path, archive):
    cases = prepare("spider", tmp_path, limit=2)
    assert cases[0].db_path == cases[1].db_path
    assert not (cases[0].db_path.parent / "b.sqlite").exists()
    cases = prepare("spider", tmp_path)
    bird = prepare("bird", tmp_path)
    assert (bird[0].id, bird[0].evidence) == (42, "Use items")
    archive.open.reset_mock()
    assert prepare("spider", tmp_path) == cases
    archive.open.assert_not_called()
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = pool.map(lambda c: execute(c.db_path, c.reference_sql), (cases + bird) * 5)
        assert list(results) == [[(0,)], [(0,)], [(1,)], [(2,)]] * 5


def test_reject_unsafe_id(tmp_path):
    cache = tmp_path / REVISION / "spider"
    cache.mkdir(parents=True)
    (cache / "dev.json").write_text('[{"db_id": "../other"}]')
    with pytest.raises(ValueError, match="database id"):
        prepare("spider", tmp_path)


def test_read_only_and_bounded(tmp_path):
    path = _database(tmp_path / "a #1.sqlite", 1)
    for sql in ("DELETE FROM items", "ATTACH ':memory:' AS other", "PRAGMA query_only=OFF",
                "SELECT 1; SELECT 2", "-- comment only", ""):
        with pytest.raises(sqlite3.Error):
            execute(path, sql)
    assert execute(path, "SELECT n FROM items WHERE 0") == []
    with pytest.raises(sqlite3.DataError):
        execute(path, "SELECT 1 UNION ALL SELECT 2", max_rows=1)
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        execute(path, "WITH RECURSIVE t(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM t) "
                      "SELECT sum(n) FROM t", timeout=0.01)
    assert execute(path, "SELECT n, 'ok', CAST(x'ff' AS TEXT) FROM items") == [(1, "ok", b"\xff")]
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        execute(missing, "SELECT 1")
    assert not missing.exists()
