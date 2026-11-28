"""
Streamlit dashboard over the gold Parquet exports and the audit CSV files.

Every KPI shown here is defined in docs/kpi_definitions.md (IDs D1-D7, S1-S8,
L1-L4b, Q1-Q4). Nothing else is computed.

Run from the repo root:
    streamlit run dashboards/app.py
"""
import hashlib
import os
import secrets
from pathlib import Path

import altair as alt
import duckdb
import pandas as pd
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[1]
# Overridable for tests or for reading a checkout of the data-output branch.
GOLD_DIR = Path(os.environ.get("DASHBOARD_GOLD_DIR", REPO_ROOT / "data" / "gold"))
AUDIT_DIR = Path(os.environ.get("DASHBOARD_AUDIT_DIR", REPO_ROOT / "data" / "audit"))
CHECKS_CSV = AUDIT_DIR / "data_quality_checks.csv"
FAULTS_CSV = AUDIT_DIR / "fault_reports.csv"

GOLD_TABLES = [
    "customer_account_snapshot",
    "customer_daily_summary",
    "customer_segment_metrics",
    "transaction_daily_summary",
]
FAULT_COLUMNS = [
    "run_id", "check_id", "check_name", "failing_row_count",
    "likely_cause", "suggested_fix", "model_used", "created_at",
]
ACCOUNT_TYPE_ORDER = ["CHECKING", "CREDIT", "INVESTMENT", "SAVINGS"]
LOAN_STATUS_ORDER = ["APPROVED", "DENIED", "PENDING"]
SEGMENT_DIMENSIONS = {
    "Income band": "income_band",
    "Risk tolerance": "risk_tolerance_tier",
    "Investment goal": "investment_goal",
    "Education level": "education_level",
    "Region": "region_code",
}

# Reference palette, slot 1 (validated light and dark). Every chart is a single
# measure, so one hue; the chart title names the series.
SERIES_LIGHT, SERIES_DARK = "#257de0", "#338ced"

st.set_page_config(page_title="Capital One Analytics", layout="wide")


# ---------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------
def _parquet(table: str) -> str:
    path = str(GOLD_DIR / f"{table}.parquet").replace("'", "''")
    return f"read_parquet('{path}')"


def _mtime_ns(path: Path):
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def gold_version() -> tuple:
    """Modified time of every gold Parquet file. Part of each cache key, so a new export
    (e.g. pulled from the data-output branch) shows up on the next page load without a restart."""
    return tuple((t, _mtime_ns(GOLD_DIR / f"{t}.parquet")) for t in GOLD_TABLES)


@st.cache_data(show_spinner=False)
def _cached_query(sql: str, version: tuple) -> pd.DataFrame:  # version is only a cache key
    with duckdb.connect() as con:  # in-memory; reads Parquet/CSV files only
        return con.execute(sql).df()


def query(sql: str) -> pd.DataFrame:
    return _cached_query(sql, gold_version())


@st.cache_data(show_spinner=False)
def _cached_csv(path: str, version) -> pd.DataFrame:  # version is only a cache key
    escaped = path.replace("'", "''")
    with duckdb.connect() as con:
        return con.execute(f"select * from read_csv('{escaped}', all_varchar = true, header = true)").df()


def read_csv_text(path: str) -> pd.DataFrame:
    return _cached_csv(path, _mtime_ns(Path(path)))


# ---------------------------------------------------------------------------
# Privacy: customer_id is never displayed (docs/kpi_definitions.md section 5)
# ---------------------------------------------------------------------------
def _hash_salt() -> str:
    salt = os.environ.get("DASHBOARD_HASH_SALT")
    if salt:
        return salt
    if "hash_salt" not in st.session_state:
        st.session_state["hash_salt"] = secrets.token_hex(16)  # per-session random salt
    return st.session_state["hash_salt"]


def salted_key(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return hashlib.sha256((_hash_salt() + str(value)).encode()).hexdigest()[:12]


def sanitize(df: pd.DataFrame) -> pd.DataFrame:
    """Replace any customer_id column with a salted hash key before display."""
    out = df.copy()
    for col in [c for c in out.columns if "customer_id" in c.lower()]:
        out[col.lower().replace("customer_id", "customer_key")] = out[col].map(salted_key)
        out = out.drop(columns=[col])
    return out


def show_table(df: pd.DataFrame, **kwargs) -> None:
    st.dataframe(sanitize(df), hide_index=True, use_container_width=True, **kwargs)


# ---------------------------------------------------------------------------
# Chart helpers (thin marks, hairline chrome, tooltip on every mark)
# ---------------------------------------------------------------------------
def series_color() -> str:
    theme = getattr(st.context, "theme", None)  # available in newer Streamlit versions
    return SERIES_DARK if getattr(theme, "type", None) == "dark" else SERIES_LIGHT


def secondary_ink() -> str:
    theme = getattr(st.context, "theme", None)
    return "#9c9c9c" if getattr(theme, "type", None) == "dark" else "#666666"


def line_chart(df: pd.DataFrame, y: str, title: str, y_title: str, fmt: str = ",.0f") -> alt.Chart:
    """Single-series daily line with a nearest-date crosshair and tooltip."""
    base = alt.Chart(df).encode(x=alt.X("activity_date:T", title=None))
    line = base.mark_line(strokeWidth=2, color=series_color()).encode(
        y=alt.Y(f"{y}:Q", title=y_title, axis=alt.Axis(format=fmt))
    )
    hover = alt.selection_point(fields=["activity_date"], nearest=True, on="pointerover",
                                empty=False, clear="pointerout")
    hit = base.mark_rule(opacity=0).encode(
        tooltip=[alt.Tooltip("activity_date:T", title="Date"),
                 alt.Tooltip(f"{y}:Q", title=y_title, format=fmt)]
    ).add_params(hover)
    rule = base.mark_rule(strokeWidth=1, color="#9c9c9c").transform_filter(hover)
    point = base.mark_point(size=64, filled=True, color=series_color()).encode(
        y=f"{y}:Q").transform_filter(hover)
    return (line + hit + rule + point).properties(title=title, height=260)


def bar_chart(df: pd.DataFrame, category: str, value: str, title: str, value_title: str,
              fmt: str = ",.0f", order=None) -> alt.Chart:
    """Single-measure horizontal bars with rounded ends and an end-of-bar value label."""
    sort = order if order is not None else "-x"
    max_value = float(df[value].max()) if len(df) else 0.0
    base = alt.Chart(df).encode(
        y=alt.Y(f"{category}:N", title=None, sort=sort,
                scale=alt.Scale(paddingInner=0.35),
                axis=alt.Axis(labelOverlap=False, labelLimit=200)),
        # Headroom so the end-of-bar value label is never clipped.
        x=alt.X(f"{value}:Q", title=value_title, axis=alt.Axis(format=fmt),
                scale=alt.Scale(domain=[0, max_value * 1.15 if max_value > 0 else 1], nice=False)),
        tooltip=[alt.Tooltip(f"{category}:N", title=category.replace("_", " ").title()),
                 alt.Tooltip(f"{value}:Q", title=value_title, format=fmt)],
    )
    bars = base.mark_bar(color=series_color(), cornerRadiusEnd=4)
    labels = base.mark_text(align="left", dx=6, fontSize=12).encode(
        text=alt.Text(f"{value}:Q", format=fmt), color=alt.value(secondary_ink()))
    # Fixed height per category band, so every label fits regardless of count.
    return (bars + labels).properties(title=title, height=alt.Step(40))


def chart_with_table(chart: alt.Chart, table: pd.DataFrame, label: str = "View data") -> None:
    st.altair_chart(chart, use_container_width=True)
    with st.expander(label):
        show_table(table)


def fmt_num(value, decimals: int = 0) -> str:
    return "-" if value is None or pd.isna(value) else f"{value:,.{decimals}f}"


def fmt_pct(value) -> str:
    return "-" if value is None or pd.isna(value) else f"{value:.1%}"


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
def page_daily() -> None:
    st.header("Daily activity")
    t = _parquet("transaction_daily_summary")
    bounds = query(f"select min(activity_date) lo, max(activity_date) hi from {t}").iloc[0]
    lo, hi = bounds["lo"].date(), bounds["hi"].date()

    # One filter row above every chart it scopes.
    picked = st.date_input("Date range", value=(lo, hi), min_value=lo, max_value=hi)
    start, end = (picked if isinstance(picked, (tuple, list)) and len(picked) == 2 else (lo, hi))
    where = f"activity_date between date '{start}' and date '{end}'"

    st.caption(
        "Each account has its own 365-day window, so the number of active accounts per day "
        "ranges from 2 to 1,000 across 2024-01-01 to 2025-11-12. Daily totals near the start "
        "and end of the range cover few accounts; read D1 together with D3 and D4."
    )

    daily = query(f"""
        select activity_date,
               sum(total_transaction_amount)                               as d1_transaction_amount,
               sum(aggregate_loan_debt_repayments)                         as d2_repayments,
               sum(impacted_accounts_count)                                as d3_active_accounts,
               sum(total_transaction_amount) / sum(impacted_accounts_count) as d4_amount_per_account,
               sum(active_borrower_count)                                  as d7_active_approved_borrowers
        from {t}
        where {where}
        group by activity_date
        order by activity_date
    """)

    left, right = st.columns(2)
    with left:
        chart_with_table(line_chart(daily, "d1_transaction_amount",
                                    "D1 · Transaction Amount (assumed daily)", "Amount"),
                         daily[["activity_date", "d1_transaction_amount"]])
        chart_with_table(line_chart(daily, "d3_active_accounts", "D3 · Active Accounts", "Accounts"),
                         daily[["activity_date", "d3_active_accounts"]])
        chart_with_table(line_chart(daily, "d7_active_approved_borrowers",
                                    "D7 · Active Approved Borrowers", "Customers"),
                         daily[["activity_date", "d7_active_approved_borrowers"]])
    with right:
        chart_with_table(line_chart(daily, "d4_amount_per_account",
                                    "D4 · Average Transaction Amount per Active Account", "Amount"),
                         daily[["activity_date", "d4_amount_per_account"]])
        st.caption("D4 divides by D3 for the same day, so days with very few active accounts "
                   "(near the start and end of the range) average over only a handful of accounts.")
        chart_with_table(line_chart(daily, "d2_repayments", "D2 · Daily Repayments", "Amount"),
                         daily[["activity_date", "d2_repayments"]])

    st.subheader("Days above assumed daily cap, by account type")
    st.caption(
        "The threshold's unit and period are not documented in the source. It is fixed per account "
        "type (SAVINGS 500, CHECKING 1,000, CREDIT 3,000, INVESTMENT 5,000), while daily amounts have "
        "the same distribution for every type, so differences between types come from the threshold "
        "level, not from account behavior. See docs/kpi_definitions.md."
    )
    by_type = query(f"""
        select account_type,
               sum(high_velocity_threshold_breaches)                                as d5_days_above_cap,
               sum(high_velocity_threshold_breaches) / sum(impacted_accounts_count)  as d6_days_above_cap_rate
        from {t}
        where {where}
        group by account_type
    """)
    left, right = st.columns(2)
    with left:
        chart_with_table(bar_chart(by_type, "account_type", "d5_days_above_cap",
                                   "D5 · Days above assumed daily cap", "Account-days",
                                   order=ACCOUNT_TYPE_ORDER),
                         by_type[["account_type", "d5_days_above_cap"]])
    with right:
        chart_with_table(bar_chart(by_type, "account_type", "d6_days_above_cap_rate",
                                   "D6 · Days-above-cap rate", "Share of account-days", fmt=".1%",
                                   order=ACCOUNT_TYPE_ORDER),
                         by_type[["account_type", "d6_days_above_cap_rate"]])


def page_balances_loans() -> None:
    st.header("Balances and loans")
    s = _parquet("customer_account_snapshot")
    seg = _parquet("customer_segment_metrics")

    st.caption("All values on this page are snapshot values: one row per account, never summed across days.")
    totals = query(f"""
        select sum(current_balance)               as s1_total_cash_balance,
               avg(current_balance)               as s2_avg_balance_per_account,
               sum(deposit_amount)                as s4_total_deposits,
               sum(withdrawal_amount)             as s5_total_withdrawals,
               sum(transfer_amount)               as s6_total_transfers_domestic,
               sum(international_transfer_amount) as s6_total_transfers_international,
               sum(market_investment_amount)      as s7_total_investments
        from {s}
    """).iloc[0]

    c = st.columns(3)
    c[0].metric("S1 · Total Cash Balance", fmt_num(totals["s1_total_cash_balance"]))
    c[1].metric("S2 · Average Balance per Account", fmt_num(totals["s2_avg_balance_per_account"]))
    c[2].metric("S7 · Total Investments", fmt_num(totals["s7_total_investments"]))
    # Two per row so the full "(cumulative, as of snapshot)" labels are never truncated.
    c = st.columns(2)
    c[0].metric("S4 · Total Deposits (cumulative, as of snapshot)", fmt_num(totals["s4_total_deposits"]))
    c[1].metric("S5 · Total Withdrawals (cumulative, as of snapshot)", fmt_num(totals["s5_total_withdrawals"]))
    c = st.columns(2)
    c[0].metric("S6 · Total Transfers, domestic (cumulative, as of snapshot)",
                fmt_num(totals["s6_total_transfers_domestic"]))
    c[1].metric("S6 · Total Transfers, international (cumulative, as of snapshot)",
                fmt_num(totals["s6_total_transfers_international"]))

    st.subheader("S3 · Balance by segment (account type)")
    by_type = query(f"""
        select account_type,
               sum(current_balance) as total_balance,
               avg(current_balance) as average_balance,
               count(*)             as accounts
        from {s}
        group by account_type
    """)
    measure = st.radio("Measure", ["Total balance", "Average balance per account"], horizontal=True)
    col = "total_balance" if measure == "Total balance" else "average_balance"
    chart_with_table(bar_chart(by_type, "account_type", col, f"S3 · {measure} by account type", measure,
                               order=ACCOUNT_TYPE_ORDER),
                     by_type)

    st.subheader("S8 · Average cash balance by customer segment")
    dim_label = st.selectbox("Segment dimension", list(SEGMENT_DIMENSIONS))
    dim = SEGMENT_DIMENSIONS[dim_label]
    by_dim = query(f"""
        select {dim} as segment,
               sum(average_cash_balance * total_segmented_customers) / sum(total_segmented_customers)
                   as s8_avg_cash_balance,
               sum(total_segmented_customers) as customers
        from {seg}
        group by {dim}
    """)
    order = sorted(by_dim["segment"].tolist()) if dim == "income_band" else None
    chart_with_table(bar_chart(by_dim, "segment", "s8_avg_cash_balance",
                               f"S8 · Average cash balance by {dim_label.lower()}",
                               "Customer-weighted average balance", order=order),
                     by_dim)

    st.subheader("Loan applications")
    loans = query(f"""
        select sum(approved_loan_applications_count) as approved,
               sum(denied_loan_applications_count)   as denied,
               sum(pending_loan_applications_count)  as pending
        from {seg}
    """).iloc[0]
    approved, denied, pending = (int(loans["approved"]), int(loans["denied"]), int(loans["pending"]))
    loan_df = pd.DataFrame({"loan_status": LOAN_STATUS_ORDER, "applications": [approved, denied, pending]})

    left, right = st.columns([2, 1])
    with left:
        chart_with_table(bar_chart(loan_df, "loan_status", "applications",
                                   "L1-L3 · Loan applications by status", "Applications",
                                   order=LOAN_STATUS_ORDER),
                         loan_df)
    with right:
        total, decided = approved + denied + pending, approved + denied
        st.metric("L4a · Approval Rate (all applications)", fmt_pct(approved / total if total else None))
        st.metric("L4b · Approval Rate (decided applications)", fmt_pct(approved / decided if decided else None))
        st.caption("L4a = approved ÷ (approved + denied + pending). "
                   "L4b = approved ÷ (approved + denied); pending applications are excluded.")


def page_data_quality() -> None:
    st.header("Data quality")

    st.subheader("Quality checks (latest run)")
    if not CHECKS_CSV.exists():
        st.info("No data-quality checks found. Run `cd dbt && dbt build` and then "
                "`python scripts/log_dbt_results.py`.")
    else:
        checks = read_csv_text(str(CHECKS_CSV))
        if checks.empty:
            st.info("No data-quality checks recorded yet.")
        else:
            checks["checked_at_ts"] = pd.to_datetime(checks["checked_at"], utc=True, format="ISO8601")
            checks["failure_count"] = pd.to_numeric(checks["failure_count"], errors="coerce").fillna(0).astype(int)
            latest_run = checks.sort_values("checked_at_ts").iloc[-1]["run_id"]
            run = checks[checks["run_id"] == latest_run]

            total = len(run)
            passed = int((run["status"] == "PASS").sum())
            failed = run[run["status"] == "FAIL"]
            attention = int(run["status"].isin(["WARN", "SKIPPED"]).sum())

            c = st.columns(3)
            c[0].metric("Q1 · Check Pass Rate", fmt_pct(passed / total if total else None))
            c[1].metric("Q2 · Failed Checks", f"{len(failed):,}")
            c[2].metric("Q3 · Warnings / Skipped", f"{attention:,}")
            st.caption(f"Latest run: `{latest_run}` · {total} checks · "
                       f"last checked {run['checked_at_ts'].max():%Y-%m-%d %H:%M} UTC")

            if failed.empty:
                st.success("No failed checks in the latest run.")
            else:
                show_table(failed[["layer", "test_name", "failure_count", "checked_at"]])
            with st.expander("All checks in the latest run"):
                show_table(run[["layer", "test_name", "target_column", "status", "failure_count", "checked_at"]])

    st.subheader("Q4 · Fault reports")
    if not FAULTS_CSV.exists():
        st.info("no fault reports found")
        return
    faults = read_csv_text(str(FAULTS_CSV))
    if faults.empty:
        st.info("no fault reports found")
        return
    missing = [c for c in FAULT_COLUMNS if c not in faults.columns]
    if missing:
        st.warning(f"fault_reports.csv is missing expected columns: {', '.join(missing)}")
    faults["_created"] = pd.to_datetime(faults.get("created_at"), utc=True, errors="coerce", format="ISO8601")
    faults = faults.sort_values("_created", ascending=False).drop(columns="_created")
    show_table(faults[[c for c in FAULT_COLUMNS if c in faults.columns]])


# ---------------------------------------------------------------------------
# Status header and failure banner (shown on every page)
# ---------------------------------------------------------------------------
RUNS_CSV = AUDIT_DIR / "pipeline_runs.csv"


def _read_audit(path: Path, time_col: str) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    df = read_csv_text(str(path))
    if df.empty or time_col not in df.columns:
        return pd.DataFrame()
    df = df.copy()
    df["_ts"] = pd.to_datetime(df[time_col], utc=True, format="ISO8601", errors="coerce")
    return df.dropna(subset=["_ts"]).sort_values("_ts")


def pipeline_status() -> dict:
    runs = _read_audit(RUNS_CSV, "completed_at")
    checks = _read_audit(CHECKS_CSV, "checked_at")
    latest_run = runs.iloc[-1] if not runs.empty else None
    successes = runs[runs["status"] == "SUCCESS"] if not runs.empty else runs
    failed_checks = 0
    if not checks.empty:
        latest_checks = checks[checks["run_id"] == checks.iloc[-1]["run_id"]]
        failed_checks = int((latest_checks["status"] == "FAIL").sum())
    return {
        "latest_run": latest_run,
        "last_success": successes.iloc[-1]["_ts"] if not successes.empty else None,
        "failed_checks": failed_checks,
    }


def render_status_header(missing_tables: list) -> None:
    status = pipeline_status()
    latest = status["latest_run"]

    alerts = []
    if latest is not None and latest["status"] == "FAILED":
        detail = str(latest.get("error_message") or "").strip()
        detail = (detail[:200] + "…") if len(detail) > 200 else detail
        alerts.append(f"the latest pipeline run failed ({latest['layer']}, "
                      f"{latest['_ts']:%Y-%m-%d %H:%M} UTC)" + (f": {detail}" if detail else ""))
    if status["failed_checks"]:
        alerts.append(f"{status['failed_checks']} data-quality check(s) failed in the latest run")
    if alerts:
        st.error("**Pipeline alert:** " + "; ".join(alerts) + ". See the Data quality page.")

    left, right = st.columns([1, 3])
    last_success = status["last_success"]
    left.metric("Last successful run",
                f"{last_success:%Y-%m-%d %H:%M} UTC" if last_success is not None else "none recorded")
    counts = []
    for t in GOLD_TABLES:
        if t in missing_tables:
            counts.append(f"{t}: missing")
        else:
            n = int(query(f"select count(*) as n from {_parquet(t)}").iloc[0]["n"])
            counts.append(f"{t}: {n:,}")
    right.caption("**Gold row counts** · " + " · ".join(counts))


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
missing_tables = [t for t in GOLD_TABLES if not (GOLD_DIR / f"{t}.parquet").exists()]

PAGES = {
    "Daily activity": page_daily,
    "Balances and loans": page_balances_loans,
    "Data quality": page_data_quality,
}
page = st.sidebar.radio("Page", list(PAGES))
st.sidebar.caption("KPI definitions: docs/kpi_definitions.md")

render_status_header(missing_tables)

if missing_tables and page != "Data quality":
    st.error("Missing gold Parquet files: " + ", ".join(f"{t}.parquet" for t in missing_tables)
             + ". Run `cd dbt && dbt build`, then `python scripts/export_gold.py`.")
    st.stop()

PAGES[page]()
