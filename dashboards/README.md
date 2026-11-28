# Dashboard

`dashboards/app.py` is a Streamlit dashboard that reads the gold Parquet files in `data/gold/` and the audit CSV files in `data/audit/` with DuckDB. It shows only the KPIs defined in [`docs/kpi_definitions.md`](../docs/kpi_definitions.md), labeled with their IDs (D1–D7, S1–S8, L1–L4b, Q1–Q4).

## Run it

From the repo root:

```bash
pip install -r requirements.txt

# 1. Build the warehouse and log the dbt results to data/audit/
cd dbt && dbt build && cd ..
python scripts/log_dbt_results.py

# 2. Export the gold tables to data/gold/*.parquet
python scripts/export_gold.py

# 3. Start the dashboard
streamlit run dashboards/app.py
```

Streamlit opens at http://localhost:8501. If any gold Parquet file is missing, the dashboard shows which files are missing and the commands that create them.

### Fresh data without a restart

Every read is cached by the modification time of the file it reads (each gold Parquet file and each audit CSV). After a new export, or a pull of the `data-output` branch, reload the browser page to see the new data. There is no need to restart Streamlit.

To read the published `data-output` branch instead of local files:

```bash
git fetch origin data-output && git worktree add ../data-output origin/data-output
DASHBOARD_GOLD_DIR=../data-output/data/gold DASHBOARD_AUDIT_DIR=../data-output/data/audit \
  streamlit run dashboards/app.py
```

### Status header and alert banner (every page)

- **Header:** time of the last successful run (latest `SUCCESS` row in `data/audit/pipeline_runs.csv`) and the row count of each gold table.
- **Red banner:** shown when the latest logged run has status `FAILED` (a dbt build or a workflow failure recorded by `scripts/report_failure.py`), or when the latest run in `data/audit/data_quality_checks.csv` has failed checks.

## Pages

| Page | Contents |
| :--- | :--- |
| Daily activity | A date-range filter that applies to every chart on the page. Line charts for D1 Transaction Amount (assumed daily), D2 Daily Repayments, D3 Active Accounts, D4 Average Transaction Amount per Active Account and D7 Active Approved Borrowers. Bar charts by account type for D5 Days above assumed daily cap and D6 Days-above-cap rate. |
| Balances and loans | Snapshot tiles S1, S2, S4–S7, with deposits, withdrawals and transfers labeled "cumulative, as of snapshot". An S3 balance-by-account-type bar chart (total or average). An S8 customer-weighted average balance by a selected segment dimension. A bar chart of approved, denied and pending loans (L1–L3), with L4a and L4b approval rates. |
| Data quality | Q1–Q3 for the latest run in `data/audit/data_quality_checks.csv`, and a table of failed checks. Q4 shows `data/audit/fault_reports.csv` newest first, or "no fault reports found" if the file does not exist. |

Every chart has a **View data** expander with the underlying numbers.

## Data rules the dashboard follows

- **Snapshot vs daily:** snapshot fields (balance, deposits, withdrawals, transfers, investments) come only from `customer_account_snapshot.parquet` and are never summed across days. Daily charts use only the daily tables.
- **No fraud labels:** values above the threshold are described only as "above assumed daily cap". The threshold's unit and period are not documented in the source; see the caveat in `docs/kpi_definitions.md`.
- **`customer_id` is never displayed.** Any table that contains it shows a salted hash (`customer_key`) instead. Set `DASHBOARD_HASH_SALT` for keys that stay stable across sessions:
  ```bash
  DASHBOARD_HASH_SALT='choose-a-secret' streamlit run dashboards/app.py
  ```
  Without it, a random salt is generated for each browser session. Do not commit the salt.
- **Small segments:** raw 5-key segment rows are never shown, only single-dimension roll-ups.

## `fault_reports.csv` format

If present, `data/audit/fault_reports.csv` must have these columns: `run_id`, `check_id`, `check_name`, `failing_row_count`, `likely_cause`, `suggested_fix`, `model_used`, `created_at`. The dashboard warns if any are missing. The file is written by the investigator:

```bash
export PII_HASH_SALT='choose-a-secret'        # required; never commit it
python -m src.quality.investigator --dry-run  # preview prompts and token estimates; no API call, no writes
export ANTHROPIC_API_KEY=...                  # needed only for a real run
python -m src.quality.investigator --max-checks 5
```

## Screenshots

Local visual-check screenshots go in `dashboards/screenshots/`, which is listed in `.gitignore`.
