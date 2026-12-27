"""Offline StackAtlas catalogs for BIRD and Spider SQLite snapshots.

    python -m pipeline.sqlite_catalog path/to/concert_singer.sqlite > catalog.json

Build once per database, not per question: row counts are exact. Traffic and
orphan counts are zero placeholders, not observations. Health reflects only
unresolved schema references. No model, benchmark answers or row samples used.
"""
import argparse
import json
import sqlite3
from contextlib import closing
from itertools import groupby
from pathlib import Path

from pipeline.docgen import compute_health
from pipeline.introspect import grid_layout


def _table(db, name, pos):
    quoted = '"' + name.replace('"', '""') + '"'
    rows = db.execute(f"SELECT count(*) FROM main.{quoted}").fetchone()[0]
    # Ordinary rowid tables allow NULL in indexed (non-rowid) primary keys.
    indexed_pk = db.execute(
        "SELECT 1 FROM pragma_index_list(?) WHERE origin='pk'", (name,)
    ).fetchone()
    columns = []
    for c in db.execute("SELECT * FROM pragma_table_xinfo(?) ORDER BY cid", (name,)):
        if c["hidden"] == 1:  # Virtual table internals, not generated columns.
            continue
        columns.append({
            "name": c["name"], "type": c["type"], "default": c["dflt_value"],
            "nullable": not (c["notnull"] or (c["pk"] and not indexed_pk)),
            "primaryKey": bool(c["pk"]), "primaryKeyOrder": c["pk"],
        })
    return {
        "name": name, "rows": rows, "columns": columns, "pos": pos,
        "readsPerDay": 0, "writesPerDay": 0, "status": "healthy", "issues": [],
    }


def _edges(db, tables):
    # SQLite stores references as written, not necessarily in the target's case.
    by_name = {t["name"].lower(): t for t in tables}
    for table in tables:
        refs = db.execute("SELECT * FROM pragma_foreign_key_list(?) ORDER BY id, seq",
                          (table["name"],))
        for _, group in groupby(refs, key=lambda row: row["id"]):
            parts = list(group)
            name = parts[0]["table"]
            target = by_name.get(name.lower())
            columns = target["columns"] if target else []
            names = {c["name"].lower(): c["name"] for c in columns}
            pk = {c["primaryKeyOrder"]: c["name"] for c in columns if c["primaryKey"]}
            dest = [names.get(p["to"].lower()) if p["to"] is not None
                    else pk.get(p["seq"] + 1) for p in parts]
            if None in dest or (parts[0]["to"] is None and len(pk) != len(parts)):
                table["status"] = "warning"
                table["issues"].append(f"Unresolved foreign key to {name}")
                continue
            via = ", ".join(f"{p['from']} -> {col}" for p, col in zip(parts, dest))
            yield {"from": table["name"], "to": target["name"], "via": via,
                   "enforced": True}


def build_sqlite_catalog(db_path: str | Path, db_id: str | None = None) -> dict:
    """Read a snapshot without creating a missing file. Enforced means declared
    in the DDL, not that every writer enabled SQLite's foreign_keys setting.
    """
    path = Path(db_path).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        names = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )]
        tables = [_table(db, name, pos) for name, pos in zip(names, grid_layout(len(names)))]
        edges = list(_edges(db, tables))

    catalog = {
        "database": db_id or path.stem, "tables": tables, "edges": edges,
        "stats": {
            "tables": len(tables), "columns": sum(len(t["columns"]) for t in tables),
            "fkCoverage": 1.0,  # Only declared edges, no inferred joins.
            "docCoverage": 0.0, "orphans": 0,
        },
    }
    catalog["healthScore"] = compute_health(catalog)
    return catalog


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db_path")
    parser.add_argument("--db-id")
    args = parser.parse_args()
    print(json.dumps(build_sqlite_catalog(args.db_path, args.db_id), indent=2))
