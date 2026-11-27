"""
Export every table in the DuckDB `gold` schema to data/gold/<table>.parquet
for Power BI Desktop.

Usage (from anywhere):
    python scripts/export_gold.py

Run after `cd dbt && dbt build`. Override the warehouse with DUCKDB_PATH.
Each file is written to a temp name and then renamed, so Power BI never reads
a half-written file.
"""
import os
import sys
from pathlib import Path

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[1]
WAREHOUSE_PATH = Path(os.environ.get("DUCKDB_PATH", REPO_ROOT / "data" / "warehouse.duckdb"))
GOLD_DIR = REPO_ROOT / "data" / "gold"


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def export_gold(warehouse_path: Path = WAREHOUSE_PATH, gold_dir: Path = GOLD_DIR) -> list[Path]:
    if not warehouse_path.exists():
        raise FileNotFoundError(f"Warehouse not found at {warehouse_path}. Run `cd dbt && dbt build` first.")

    gold_dir.mkdir(parents=True, exist_ok=True)
    written = []

    with duckdb.connect(str(warehouse_path), read_only=True) as con:
        tables = [
            row[0]
            for row in con.execute(
                """
                select table_name
                from information_schema.tables
                where table_schema = 'gold' and table_type = 'BASE TABLE'
                order by table_name
                """
            ).fetchall()
        ]
        if not tables:
            raise RuntimeError(f"No tables found in schema 'gold' of {warehouse_path}.")

        for table in tables:
            final_path = gold_dir / f"{table}.parquet"
            tmp_path = gold_dir / f".{table}.parquet.tmp"
            con.execute(
                f"copy gold.{_sql_identifier(table)} "
                f"to {_sql_literal(str(tmp_path))} (format parquet)"
            )
            os.replace(tmp_path, final_path)
            rows = con.execute(f"select count(*) from gold.{_sql_identifier(table)}").fetchone()[0]
            print(f"Exported gold.{table}: {rows} rows -> {final_path.relative_to(REPO_ROOT)}")
            written.append(final_path)

    return written


if __name__ == "__main__":
    try:
        export_gold()
    except Exception as exc:  # surface a clear message and a non-zero exit code for CI
        print(f"Gold export failed: {exc}", file=sys.stderr)
        sys.exit(1)
