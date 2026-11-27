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
    assert labels == ["Q1 · Check Pass Rate", "Q2 · Failed Checks", "Q3 · Warnings / Skipped"]
    if not (REPO_ROOT / "data" / "audit" / "fault_reports.csv").exists():
        assert "no fault reports found" in [i.value for i in at.info]


@pytest.mark.parametrize("page", ["Daily activity", "Balances and loans", "Data quality"])
def test_no_customer_id_or_fraud_wording(page):
    at = _open(page)
    for frame in at.dataframe:
        assert not any("customer_id" in str(c).lower() for c in frame.value.columns)
    text = _all_text(at).lower()
    assert "fraud" not in text and "suspicious" not in text
