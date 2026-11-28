"""Headless tests for dashboards/app.py (Streamlit AppTest). Run from the repo root: python -m pytest tests/ -v

Requires the gold Parquet exports (cd dbt && dbt build, then python scripts/export_gold.py).
"""
import json
from pathlib import Path

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APP = str(REPO_ROOT / "dashboards" / "app.py")
GOLD = REPO_ROOT / "data" / "gold"
GOLD_TABLES = ["customer_account_snapshot", "customer_daily_summary",
               "customer_segment_metrics", "transaction_daily_summary"]

pytestmark = pytest.mark.skipif(
    any(not (GOLD / f"{t}.parquet").exists() for t in GOLD_TABLES),
    reason="gold Parquet files missing; run dbt build and scripts/export_gold.py first",
)

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest


def _open(page: str):
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.sidebar.radio[0].set_value(page).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _chart_titles(at) -> list:
    return [json.loads(c.proto.spec).get("title") for c in at.get("arrow_vega_lite_chart")]


def _all_text(at) -> str:
    parts = [m.label for m in at.metric] + [c.value for c in at.caption] + [i.value for i in at.info]
    parts += [str(t) for t in _chart_titles(at)]
    return "\n".join(parts)


def test_daily_page_renders_approved_labels():
    at = _open("Daily activity")
    titles = _chart_titles(at)
    assert "D1 · Transaction Amount (assumed daily)" in titles
    assert "D5 · Days above assumed daily cap" in titles
    assert "D6 · Days-above-cap rate" in titles
    assert len(titles) == 7


def test_balances_page_values_and_labels():
    at = _open("Balances and loans")
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["L4a · Approval Rate (all applications)"] == "44.8%"
    assert metrics["L4b · Approval Rate (decided applications)"] == "62.6%"
    for label in ["S4 · Total Deposits (cumulative, as of snapshot)",
                  "S5 · Total Withdrawals (cumulative, as of snapshot)",
                  "S6 · Total Transfers, domestic (cumulative, as of snapshot)",
                  "S6 · Total Transfers, international (cumulative, as of snapshot)"]:
        assert label in metrics


def test_education_segment_shows_phd():
    at = _open("Balances and loans")
    at.selectbox[0].set_value("Education level").run()
    assert not at.exception
    spec = json.loads(at.get("arrow_vega_lite_chart")[1].proto.spec)  # S8 chart
    assert spec["title"] == "S8 · Average cash balance by education level"
    values = duckdb.sql(
        f"select distinct education_level from '{GOLD / 'customer_segment_metrics.parquet'}'").fetchall()
    assert ("PhD",) in values and ("Phd",) not in values


def test_data_quality_page_and_fault_reports_message():
    at = _open("Data quality")
    labels = [m.label for m in at.metric]
    assert labels[-3:] == ["Q1 · Check Pass Rate", "Q2 · Failed Checks", "Q3 · Warnings / Skipped"]
    if not (REPO_ROOT / "data" / "audit" / "fault_reports.csv").exists():
        assert "no fault reports found" in [i.value for i in at.info]


@pytest.mark.parametrize("page", ["Daily activity", "Balances and loans", "Data quality"])
def test_no_customer_id_or_fraud_wording(page):
    at = _open(page)
    for frame in at.dataframe:
        assert not any("customer_id" in str(c).lower() for c in frame.value.columns)
    text = _all_text(at).lower()
    assert "fraud" not in text and "suspicious" not in text


# ---------------------------------------------------------------------------
# Status header, failure banner and mtime-keyed cache (isolated copies of the data)
# ---------------------------------------------------------------------------
import os
import shutil
import time

import pandas as pd

RUN_COLUMNS = ["run_id", "layer", "status", "started_at", "completed_at", "error_message"]
CHECK_COLUMNS = ["check_id", "run_id", "layer", "test_name", "target_column", "status", "failure_count", "checked_at"]


def _isolated_data(tmp_path, monkeypatch, runs, checks):
    gold, audit = tmp_path / "gold", tmp_path / "audit"
    shutil.copytree(GOLD, gold, ignore=shutil.ignore_patterns("*.txt"))
    audit.mkdir()
    pd.DataFrame(runs, columns=RUN_COLUMNS).to_csv(audit / "pipeline_runs.csv", index=False)
    pd.DataFrame(checks, columns=CHECK_COLUMNS).to_csv(audit / "data_quality_checks.csv", index=False)
    monkeypatch.setenv("DASHBOARD_GOLD_DIR", str(gold))
    monkeypatch.setenv("DASHBOARD_AUDIT_DIR", str(audit))
    return gold, audit


def _header(at):
    return {m.label: m.value for m in at.metric}, [c.value for c in at.caption], [e.value for e in at.error]


def test_header_shows_last_successful_run_and_row_counts_without_banner(tmp_path, monkeypatch):
    _isolated_data(tmp_path, monkeypatch,
                   runs=[["r1", "DBT_BUILD", "SUCCESS", "2026-11-27T10:00:00+00:00", "2026-11-27T10:05:00+00:00", ""]],
                   checks=[["c1", "r1", "DBT_BUILD", "t1", "DBT_ASSERTION", "PASS", "0", "2026-11-27T10:05:00+00:00"]])
    at = _open("Daily activity")
    metrics, captions, errors = _header(at)
    assert metrics["Last successful run"] == "2026-11-27 10:05 UTC"
    assert any("customer_daily_summary: 365,000" in c for c in captions)
    assert not any("Pipeline alert" in e for e in errors)


def test_banner_when_latest_run_failed_or_checks_failed(tmp_path, monkeypatch):
    _isolated_data(tmp_path, monkeypatch,
                   runs=[["r1", "DBT_BUILD", "SUCCESS", "2026-11-27T10:00:00+00:00", "2026-11-27T10:05:00+00:00", ""],
                         ["123", "WORKFLOW", "FAILED", "2026-11-28T09:00:00+00:00", "2026-11-28T09:01:00+00:00",
                          "Failed step(s): Build and Test dbt Models (DuckDB)"]],
                   checks=[["c1", "r2", "DBT_BUILD", "accepted_values_x", "DBT_ASSERTION", "FAIL", "1",
                            "2026-11-28T09:00:30+00:00"]])
    at = _open("Data quality")
    metrics, _, errors = _header(at)
    banner = next(e for e in errors if "Pipeline alert" in e)
    assert "latest pipeline run failed (WORKFLOW" in banner and "1 data-quality check(s) failed" in banner
    assert metrics["Last successful run"] == "2026-11-27 10:05 UTC"   # last *successful* run, not the latest


def test_new_parquet_appears_without_restart(tmp_path, monkeypatch):
    gold, _ = _isolated_data(tmp_path, monkeypatch,
                             runs=[["r1", "DBT_BUILD", "SUCCESS", "2026-11-27T10:00:00+00:00",
                                    "2026-11-27T10:05:00+00:00", ""]], checks=[])
    at = _open("Daily activity")
    assert any("customer_account_snapshot: 1,000" in c for c in _header(at)[1])

    # Replace one Parquet file with a smaller version (as a new export would), then just re-run the app.
    snapshot = gold / "customer_account_snapshot.parquet"
    duckdb.sql(f"copy (select * from '{snapshot}' limit 10) to '{tmp_path / 'small.parquet'}' (format parquet)")
    time.sleep(0.01)
    os.replace(tmp_path / "small.parquet", snapshot)
    at.run()
    assert any("customer_account_snapshot: 10" in c and "1,000" not in c.split("customer_daily")[0]
               for c in _header(at)[1])
