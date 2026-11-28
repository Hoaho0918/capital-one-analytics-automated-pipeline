# Capital One Analytics: End-to-End Financial & Credit Risk Pipeline

A local medallion pipeline (Bronze -> Silver -> Gold) over a Kaggle fintech dataset of customer profiles, account activity, loan applications and daily time series. It is built with **Python (pandas)**, **dbt** on a local **DuckDB** warehouse, and an optional **Airflow 3 + Cosmos** DAG. Gold tables are exported to Parquet for **Power BI Desktop**. No Snowflake or cloud warehouse is needed.

---

## Architecture

```text
data/bronze/sampledataset.csv                     (Kaggle source, 1,000 rows x 34 frozen columns)
        |
        |  src/ingestion/file_loader.py            adds ingested_at, source_file, batch_id
        v
data/bronze/bronze_raw_landing.csv
        |
        |  dbt (DuckDB: data/warehouse.duckdb)
        v
bronze.base_flattened_data      Python model: enforces the schema freeze, converts list cells to JSON
        v
silver.stg_*                    typed staging views; time series unnested to one row per account per day
        v
silver.int_clean_*              cleansed views (casing, range checks)
        v
gold.*                          reporting tables with key tests
        |
        |  scripts/export_gold.py
        v
data/gold/*.parquet  ->  Power BI Desktop

Audit: src/quality/tests.py writes data/audit/pipeline_runs.csv and data/audit/data_quality_checks.csv
Orchestration (optional): airflow/dags/customer_transactions_dag.py (Airflow 3 + astronomer-cosmos)
```

> `docs/architecture_diagram.png` is an older image. It shows the old file name spelling and does not show DuckDB, `gold.customer_account_snapshot` or the Parquet export. The text diagram above is current.

---

## Run locally

Requirements: Python 3.10+, `pandas`, `duckdb`, `dbt-core` and `dbt-duckdb`. For the DAG you also need `apache-airflow>=3` and `astronomer-cosmos`.

1. Put the source file at `data/bronze/sampledataset.csv`. The name is lowercase and case-sensitive, and this is the only spelling used anywhere in the project.
2. Land it in bronze, running from the repo root:
   ```bash
   python src/ingestion/file_loader.py
   ```
   It reads the newest CSV in `data/incoming/` (ranked by last git commit time, then file modification time), or `data/bronze/sampledataset.csv` when that folder has no CSV. It writes `data/bronze/bronze_raw_landing.csv` (git-ignored; rebuilt on every run). Use `--source` to force a file and `--output-dir` to change the landing folder. The command exits non-zero if ingestion fails.
3. Build and test every layer:
   ```bash
   cd dbt && dbt build
   ```
   `dbt/profiles.yml` points to `../data/warehouse.duckdb`. Override it with `DUCKDB_PATH`, and override the landing file with `BRONZE_LANDING_PATH`.
4. Export gold for Power BI:
   ```bash
   python scripts/export_gold.py
   ```

---

## Automated refresh (GitHub Actions)

`.github/workflows/run_pipeline.yml` runs on manual dispatch and on every push that changes `data/incoming/**`. To refresh the data, commit a new CSV (same 34 frozen headers) to `data/incoming/`.

| Step | Runs when | What it does |
| :--- | :--- | :--- |
| Run Bronze Ingestion | previous steps succeeded | Ingests the newest file in `data/incoming/`, falling back to `sampledataset.csv`. A failure fails the job. |
| Build and Test dbt Models | previous steps succeeded | `dbt build` (all models and tests). |
| Export Gold Tables to Parquet | previous steps succeeded | `scripts/export_gold.py` |
| Log dbt Results | always | Appends results to `data/audit/` and reports whether any check failed. |
| Investigate Failed Quality Checks | only if checks failed | Runs `src/quality/investigator.py`; skips quietly if the `ANTHROPIC_API_KEY` or `PII_HASH_SALT` secret is missing. |
| Publish Outputs to data-output Branch | `success()` only | Force-pushes a single orphan commit containing only `data/gold/*.parquet` and `data/audit/*.csv` to the `data-output` branch (never `.duckdb`, `dbt/target/`, source or raw bronze files). |
| Record Workflow Failure | `failure()` | Adds a `WORKFLOW,FAILED` row with the failed steps and run URL to `data/audit/pipeline_runs.csv`. |
| Commit Quality Audits | always | Commits `data/audit/` to the branch that ran. |
| Open or Update Failure Issue | `failure()` | Keeps one open issue labelled `pipeline-failure`, titled `Pipeline failure: run <run_id>`. A new failure retitles it with the latest run ID and adds a comment with the failed step names and run URL; if none is open, a new one is created. |

Permissions: `contents: write`, `issues: write`, `actions: read`. Runs are serialized per branch (`concurrency`).
Repository secrets: `ANTHROPIC_API_KEY` and `PII_HASH_SALT` (both optional; without them the investigator is skipped).

To use the published data, check out the branch, for example `git fetch origin data-output && git worktree add ../data-output origin/data-output`. Then point the dashboard at it with `DASHBOARD_GOLD_DIR=../data-output/data/gold DASHBOARD_AUDIT_DIR=../data-output/data/audit`.

---

## Schema freeze

The 34 source headers (for example `Customer Profile.customer_id` and `Time Series Data.dates`) are frozen and must not be renamed, added or dropped. The full list, real types and observed values are in [docs/schema_freeze.md](docs/schema_freeze.md). `bronze.base_flattened_data` fails the build if the landing file does not match the list exactly. It allows the three ingestion metadata columns.

---

## Data dictionary

The full column-level contract is in [docs/data_contracts.md](docs/data_contracts.md).

| Layer | Table | Key / grain | Description |
| :--- | :--- | :--- | :--- |
| **Bronze** | `bronze.base_flattened_data` | one row per source row (`Account Activity.account_id`) | All 34 frozen columns as text, list cells as JSON, plus ingestion metadata. |
| **Silver** | `silver.stg_customer_profile` | `customer_id` | Typed customer demographics. |
| **Silver** | `silver.stg_account_activity` | `account_id`, `activity_date` | Daily account activity (time series unnested). |
| **Silver** | `silver.stg_loan_application_summary` | `customer_id` | Risk profile, threshold and loan status. |
| **Silver** | `silver.int_clean_customers` / `int_clean_accounts` / `int_clean_loans` | same as staging | Cleansed versions used by gold. |
| **Gold** | `gold.customer_account_snapshot` | `account_id` | One row per account with snapshot fields (balance, deposits, investments, loan terms). |
| **Gold** | `gold.customer_daily_summary` | `customer_id`, `activity_date` | Daily customer activity: active accounts, transaction amount, repayments. |
| **Gold** | `gold.customer_segment_metrics` | `income_band`, `risk_tolerance_tier`, `investment_goal`, `education_level`, `region_code` | Cohort metrics with balances taken from the snapshot. |
| **Gold** | `gold.transaction_daily_summary` | `activity_date`, `account_type` | Daily volume, repayments, borrower count and `high_velocity_threshold_breaches`. |
| **Audit** | `data/audit/pipeline_runs.csv` | `run_id` | One row per DAG run with the true final status and failed task ids. |
| **Audit** | `data/audit/data_quality_checks.csv` | `check_id` | Bronze checks and dbt results (PASS / WARN / SKIPPED / FAIL) with dbt node names. |

dbt creates the DuckDB `audit` schema, but the audit logs are currently written as CSV files, not DuckDB tables.

Every gold key has `unique` and `not_null` tests. Composite keys are tested as a single concatenated key.

---

## Resolved source inconsistencies

| Issue | Resolution |
| :--- | :--- |
| `loan_status` vs `loan_approval_status` | The source column is `Loan Application Summary.loan_status`. Staging exposes `loan_approval_status` (cleaned) and `loan_status_raw` (original). `int_clean_loans` and gold use `loan_status`. |
| Loan status values | The source has `approved` / `pending` / `rejected`. Staging upper-cases them and recodes `REJECTED` to `DENIED`, so the contract values are `APPROVED`, `DENIED` and `PENDING`. |
| `region` vs `region_code` | The source column is `Customer Profile.region`. It is exposed as `region_code` and upper-cased. The values are continents (`AFRICA`, `ASIA`, `AUSTRALIA`, `EUROPE`, `NORTH AMERICA`, `SOUTH AMERICA`), not codes. |
| Date-only join in the old sample query | The old query joined customers to `transaction_daily_summary` on `activity_date` only, which paired every customer with every account type on that date. The query below joins on `customer_id`. |
| Snapshot vs daily values | Balance, deposits, withdrawals, transfers and investments are a single value per account. They are only in `gold.customer_account_snapshot` and are never summed across days. |

---

## Sample query

Approved borrowers whose total daily transaction amount exceeded their transaction threshold on at least one day. This is a customer-level query: every join is on `customer_id`.

```sql
with approved_borrowers as (
    select customer_id, velocity_risk_threshold
    from silver.int_clean_loans
    where loan_status = 'APPROVED'
),

breach_days as (
    select
        d.customer_id,
        count(*) filter (where d.total_transaction_amount > b.velocity_risk_threshold) as high_velocity_threshold_breaches,
        count(*) as active_days
    from gold.customer_daily_summary d
    inner join approved_borrowers b
        on d.customer_id = b.customer_id
    group by d.customer_id
),

balances as (
    select customer_id, sum(current_balance) as total_cash_balance
    from gold.customer_account_snapshot
    group by customer_id
)

select
    bd.customer_id,
    c.region_code,
    bal.total_cash_balance,
    bd.high_velocity_threshold_breaches,
    bd.active_days
from breach_days bd
inner join balances bal
    on bd.customer_id = bal.customer_id
inner join silver.int_clean_customers c
    on bd.customer_id = c.customer_id
where bd.high_velocity_threshold_breaches > 0
order by bal.total_cash_balance desc;
```

On the current dataset this returns 427 customers (one row each). Gold has no customer-level threshold or region, so the query reads those from the silver `int_clean_*` views.

---

## Run log

Real output from a local run of `cd dbt && dbt build` followed by `python scripts/export_gold.py`. The dbt upgrade banner and the per-node `START` lines are omitted.

```text
23:05:36  Running with dbt=1.12.7
23:05:36  Registered adapter: duckdb=1.11.1
23:05:37  Found 11 models, 4 operations, 28 data tests, 514 macros
23:05:37  Concurrency: 4 threads (target='dev')
23:05:37  1 of 4 OK hook: capital_one_analytics.on-run-start.0 ........................... [OK in 0.01s]
23:05:37  2 of 4 OK hook: capital_one_analytics.on-run-start.1 ........................... [OK in 0.00s]
23:05:37  3 of 4 OK hook: capital_one_analytics.on-run-start.2 ........................... [OK in 0.00s]
23:05:37  4 of 4 OK hook: capital_one_analytics.on-run-start.3 ........................... [OK in 0.00s]
23:05:40  1 of 39 OK created python table model bronze.base_flattened_data ............... [OK in 2.68s]
23:05:40  4 of 39 OK created sql view model silver.stg_loan_application_summary .......... [OK in 0.04s]
23:05:40  3 of 39 OK created sql view model silver.stg_customer_profile .................. [OK in 0.04s]
23:05:40  2 of 39 OK created sql view model silver.stg_account_activity .................. [OK in 0.04s]
23:05:40  6 of 39 PASS not_null_stg_loan_application_summary_customer_id ................. [PASS in 0.06s]
23:05:40  8 of 39 PASS not_null_stg_customer_profile_customer_age ........................ [PASS in 0.04s]
23:05:40  5 of 39 PASS accepted_values_stg_loan_application_summary_loan_approval_status__APPROVED__DENIED__PENDING  [PASS in 0.07s]
23:05:40  7 of 39 PASS unique_stg_loan_application_summary_customer_id ................... [PASS in 0.07s]
23:05:40  9 of 39 PASS not_null_stg_customer_profile_customer_id ......................... [PASS in 0.03s]
23:05:40  11 of 39 PASS unique_stg_customer_profile_customer_id .......................... [PASS in 0.03s]
23:05:40  12 of 39 PASS not_null_stg_account_activity_account_id ......................... [PASS in 0.03s]
23:05:40  10 of 39 PASS relationships_stg_loan_application_summary_customer_id__customer_id__ref_stg_customer_profile_  [PASS in 0.04s]
23:05:40  15 of 39 PASS not_null_stg_account_activity_customer_id ........................ [PASS in 0.02s]
23:05:40  13 of 39 PASS not_null_stg_account_activity_activity_date ...................... [PASS in 0.05s]
23:05:40  14 of 39 PASS not_null_stg_account_activity_current_balance .................... [PASS in 0.05s]
23:05:40  18 of 39 OK created sql view model silver.int_clean_loans ...................... [OK in 0.02s]
23:05:40  19 of 39 OK created sql view model silver.int_clean_customers .................. [OK in 0.02s]
23:05:40  16 of 39 PASS relationships_stg_account_activity_customer_id__customer_id__ref_stg_customer_profile_  [PASS in 0.07s]
23:05:40  17 of 39 PASS unique_stg_account_activity_account_id_cast_activity_date_as_varchar_  [PASS in 0.15s]
23:05:40  20 of 39 OK created sql view model silver.int_clean_accounts ................... [OK in 0.01s]
23:05:40  23 of 39 OK created sql table model gold.transaction_daily_summary ............. [OK in 0.23s]
23:05:40  24 of 39 PASS not_null_transaction_daily_summary_account_type .................. [PASS in 0.02s]
23:05:40  25 of 39 PASS not_null_transaction_daily_summary_activity_date ................. [PASS in 0.02s]
23:05:40  26 of 39 PASS unique_transaction_daily_summary_cast_activity_date_as_varchar_account_type  [PASS in 0.01s]
23:05:40  22 of 39 OK created sql table model gold.customer_daily_summary ................ [OK in 0.31s]
23:05:40  28 of 39 PASS not_null_customer_daily_summary_customer_id ...................... [PASS in 0.03s]
23:05:40  27 of 39 PASS not_null_customer_daily_summary_activity_date .................... [PASS in 0.03s]
23:05:40  21 of 39 OK created sql table model gold.customer_account_snapshot ............. [OK in 0.35s]
23:05:40  29 of 39 PASS unique_customer_daily_summary_customer_id_cast_activity_date_as_varchar_  [PASS in 0.05s]
23:05:40  31 of 39 PASS not_null_customer_account_snapshot_customer_id ................... [PASS in 0.02s]
23:05:40  30 of 39 PASS not_null_customer_account_snapshot_account_id .................... [PASS in 0.02s]
23:05:40  32 of 39 PASS unique_customer_account_snapshot_account_id ...................... [PASS in 0.02s]
23:05:40  33 of 39 OK created sql table model gold.customer_segment_metrics .............. [OK in 0.02s]
23:05:40  34 of 39 PASS not_null_customer_segment_metrics_education_level ................ [PASS in 0.02s]
23:05:40  35 of 39 PASS not_null_customer_segment_metrics_income_band .................... [PASS in 0.03s]
23:05:40  36 of 39 PASS not_null_customer_segment_metrics_investment_goal ................ [PASS in 0.03s]
23:05:40  37 of 39 PASS not_null_customer_segment_metrics_region_code .................... [PASS in 0.03s]
23:05:40  38 of 39 PASS not_null_customer_segment_metrics_risk_tolerance_tier ............ [PASS in 0.01s]
23:05:40  39 of 39 PASS unique_customer_segment_metrics_income_band_risk_tolerance_tier_investment_goal_education_level_region_code  [PASS in 0.01s]
23:05:40  Finished running 4 project hooks, 5 table models, 28 data tests, 6 view models in 0 hours 0 minutes and 3.62 seconds (3.62s).
23:05:40  Completed successfully
23:05:40  Done. PASS=43 WARN=0 ERROR=0 SKIP=0 NO-OP=0 REUSED=0 TOTAL=43

Exported gold.customer_account_snapshot: 1000 rows -> data/gold/customer_account_snapshot.parquet
Exported gold.customer_daily_summary: 365000 rows -> data/gold/customer_daily_summary.parquet
Exported gold.customer_segment_metrics: 692 rows -> data/gold/customer_segment_metrics.parquet
Exported gold.transaction_daily_summary: 2723 rows -> data/gold/transaction_daily_summary.parquet
```

---

## PII

`Customer Profile.address`, `Customer Profile.employment_history`, `Customer Profile.age` and `Customer Profile.customer_id` are PII. They must be masked or dropped before any data is sent to an LLM. No LLM step exists yet. Gold exposes `customer_id` and segment-level average age. Many segments in `customer_segment_metrics` contain a single customer, so treat that table as sensitive.

---

## Known limitations

- The workflow has been tested locally (step logic, publishing to a local remote, issue handling against a fake GitHub API) but not yet on GitHub itself. The fallback source `data/bronze/sampledataset.csv` must stay in the repository, or a run with an empty `data/incoming/` fails at ingestion.
- When the GitHub jobs API is unavailable, failure records and issues list step IDs (such as `dbt_build`) instead of step names.
- The Airflow DAG targets Airflow 3 with Cosmos and the local DuckDB profile, but it has not been run in a real Airflow 3 install yet. It runs one task at a time because DuckDB allows only one writer.
- When Cosmos runs dbt from a temporary copy of the project, `run_results.json` may not reach `dbt/target`, and the SILVER/GOLD audit tasks then log a warning instead of test results.
- Staging column names do not yet follow the `customer_profile_customer_id` naming convention.
- `Transaction Description` (a list of individual transactions) is kept in bronze but not modeled yet.
