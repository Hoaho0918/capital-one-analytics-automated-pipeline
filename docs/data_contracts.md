# Data Contracts

This document describes what each layer guarantees, as implemented in the code. The frozen source headers are in [schema_freeze.md](schema_freeze.md). The warehouse is DuckDB at `data/warehouse.duckdb`, and dbt creates the schemas `bronze`, `silver`, `gold` and `audit` on every run.

Unless noted otherwise, every key below is enforced by dbt tests that run with `cd dbt && dbt build`.

---

## 1. Source file

| Item | Contract |
| :--- | :--- |
| Path | `data/bronze/sampledataset.csv` (lowercase; the only spelling used) |
| Columns | Exactly the 34 headers in `schema_freeze.md` |
| Grain | One row per customer with one account (`Customer Profile.customer_id` and `Account Activity.account_id` are both unique) |

## 2. Bronze landing file

`src/ingestion/file_loader.py` (`ingest_to_bronze`) reads the source with every value as text and writes `data/bronze/bronze_raw_landing.csv`. It adds three columns:

| Column | Content |
| :--- | :--- |
| `ingested_at` | UTC ISO-8601 timestamp of the ingestion |
| `source_file` | Source file name (`sampledataset.csv`) |
| `batch_id` | UUID, the same for every row of one ingestion |

## 3. Bronze: `bronze.base_flattened_data` (dbt Python model, table)

- **Grain:** one row per landing-file row (1,000 rows).
- **Columns:** the 34 frozen headers with their original names, plus the 3 metadata columns. All values are text.
- **Schema gate:** the model raises an error if any frozen header is missing or an unexpected column appears.
- **List columns:** `Transaction Description`, `Customer Profile.employment_history`, `Time Series Data.dates`, `Time Series Data.transactions` and `Time Series Data.repayments` are converted from Python-repr text to valid JSON. Dates become `YYYY-MM-DD` strings and `np.float64(x)` becomes `x`.
- **Input path:** the model looks for `data/bronze/bronze_raw_landing.csv` in the current directory and its parents. Override it with `BRONZE_LANDING_PATH`.

## 4. Silver: staging (views, schema `silver`)

All casts are explicit. Money columns are `DOUBLE`, and dates are `DATE`.

### `silver.stg_customer_profile`
- **Key:** `customer_id` (tests: unique, not_null)

| Column | Type | Source |
| :--- | :--- | :--- |
| customer_id | VARCHAR | `Customer Profile.customer_id` |
| customer_age | INTEGER | `Customer Profile.age` (test: not_null) |
| occupation | VARCHAR | `Customer Profile.occupation` |
| education_level | VARCHAR | `Customer Profile.education_level` |
| marital_status | VARCHAR | `Customer Profile.marital_status` |
| dependent_count | INTEGER | `Customer Profile.dependents`, nulls become 0 |
| region_code | VARCHAR | `Customer Profile.region` |
| employment_history | VARCHAR (JSON) | `Customer Profile.employment_history` |
| physical_address | VARCHAR | `Customer Profile.address` |

### `silver.stg_account_activity`
- **Grain / key:** `(account_id, activity_date)`, 365 rows per account (tests: unique on the pair, not_null on each). `customer_id` is not_null and must exist in `stg_customer_profile`.
- **Unnesting:** the three `Time Series Data.*` JSON arrays are unnested together by position. Snapshot fields repeat on every day of the account.

| Column | Type | Source |
| :--- | :--- | :--- |
| account_id | VARCHAR | `Account Activity.account_id` |
| customer_id | VARCHAR | `Account Activity.customer_id` |
| activity_date | DATE | element *i* of `Time Series Data.dates` |
| account_type | VARCHAR | `Account Activity.account_type` |
| current_balance | DOUBLE | `Account Activity.balance` (snapshot; test: not_null) |
| deposit_amount | DOUBLE | `Account Activity.deposits` (snapshot, nulls become 0) |
| withdrawal_amount | DOUBLE | `Account Activity.withdrawals` (snapshot, nulls become 0) |
| transfer_amount | DOUBLE | `Account Activity.transfers` (snapshot, nulls become 0) |
| international_transfer_amount | DOUBLE | `Account Activity.international_transfers` (snapshot, nulls become 0) |
| market_investment_amount | DOUBLE | `Account Activity.investments` (snapshot, nulls become 0) |
| requested_loan_amount | DOUBLE | `Loan Application Summary.loan_amount` |
| loan_purpose | VARCHAR | `Loan Application Summary.loan_purpose` |
| loan_term_months | INTEGER | `Loan Application Summary.loan_term` |
| applied_interest_rate | DOUBLE | `Loan Application Summary.interest_rate` |
| daily_transaction_amount | DOUBLE | element *i* of `Time Series Data.transactions` |
| debt_repayment_amount | DOUBLE | element *i* of `Time Series Data.repayments` |

`Transaction Description` is not carried into staging. It stays in bronze.

### `silver.stg_loan_application_summary`
- **Key:** `customer_id` (tests: unique, not_null, and must exist in `stg_customer_profile`).
- **Accepted values:** `loan_approval_status` must be `APPROVED`, `DENIED` or `PENDING`.

| Column | Type | Source |
| :--- | :--- | :--- |
| customer_id | VARCHAR | `Account Activity.customer_id` |
| risk_tolerance | VARCHAR | `Customer Profile.risk_tolerance` |
| investment_goals | VARCHAR | `Customer Profile.investment_goals` |
| financial_history | VARCHAR | `Customer Profile.financial_history` |
| institutional_sector | VARCHAR | `Customer Profile.sector` |
| income_tier | VARCHAR | `Customer Profile.income_level` (a continuous amount stored as text) |
| velocity_risk_threshold | DOUBLE | `Account Activity.transaction_threshold` |
| borrower_employment_status | VARCHAR | `Loan Application Summary.employment_status` |
| loan_approval_status | VARCHAR | `upper(trim(loan_status))`, with `REJECTED` recoded to `DENIED` |
| loan_status_raw | VARCHAR | `Loan Application Summary.loan_status`, unchanged |

## 5. Silver: intermediate (views, schema `silver`)

| Model | Grain | Changes from staging |
| :--- | :--- | :--- |
| `int_clean_customers` | `customer_id` | Title-cases occupation, education and marital status. Sets age to null outside 18 to 110. Upper-cases `region_code`. Renames `physical_address` to `home_address` (unchanged otherwise). |
| `int_clean_accounts` | `(account_id, activity_date)` | Upper-cases `account_type` and title-cases `loan_purpose`. Sets `current_balance` to null below -50,000. Renames `requested_loan_amount` to `loan_amount`, `applied_interest_rate` to `interest_rate`, `daily_transaction_amount` to `transaction_amount` and `debt_repayment_amount` to `repayment_amount`. |
| `int_clean_loans` | `customer_id` | Upper-cases the risk, history, sector, income and employment fields. Title-cases `investment_goal`. Renames `loan_approval_status` to `loan_status`. |

Title-casing uses the `title_case` macro (DuckDB has no `INITCAP`). It lower-cases each word after its first letter. Words in the macro's `special_cases` map keep a fixed casing: `phd` becomes `PhD`.

## 6. Gold (tables, schema `gold`)

Gold reads only silver `int_clean_*` models and other gold models, never staging. Every key column is tested not_null, and every key (composite ones as a single concatenated value) is tested unique.

### `gold.customer_account_snapshot`
- **Key:** `account_id`.
- **Columns:** account_id, customer_id, account_type, current_balance, deposit_amount, withdrawal_amount, transfer_amount, international_transfer_amount, market_investment_amount, loan_amount, loan_purpose, loan_term_months, interest_rate, series_start_date, series_end_date, series_day_count.
- **Snapshot rule:** this is the only gold table that holds the snapshot money fields. Aggregate them from here, never from a daily table.

### `gold.customer_daily_summary`
- **Key:** `(customer_id, activity_date)`.
- **Columns:** customer_id, activity_date, active_accounts_count, total_transaction_amount, total_repayment_amount. Daily activity only.

### `gold.customer_segment_metrics`
- **Composite key:** `(income_band, risk_tolerance_tier, investment_goal, education_level, region_code)`.
- **Income bands** (from `Customer Profile.income_level`): `01: <1K`, `02: 1K-5K`, `03: 5K-15K`, `04: 15K-50K`, `05: 50K+`, or `UNKNOWN` when the value is missing.
- **Metrics:** total_segmented_customers, average_segment_age, average_cash_balance, average_investment_balance (both from the snapshot), total_allocated_risk_threshold, approved_loan_applications_count, denied_loan_applications_count, pending_loan_applications_count.
- **Small segments:** many segments contain one customer. Treat this table as sensitive (see section 9).

### `gold.transaction_daily_summary`
- **Key:** `(activity_date, account_type)`.
- **Columns:** activity_date, account_type, impacted_accounts_count, total_transaction_amount, aggregate_loan_debt_repayments, high_velocity_threshold_breaches, active_borrower_count.
- **Breach rule:** `high_velocity_threshold_breaches` counts account-days where `transaction_amount > velocity_risk_threshold` (the customer's `Account Activity.transaction_threshold`). A missing threshold never counts as a breach.
- **Join:** accounts join loans on `customer_id`.

### Power BI export
`python scripts/export_gold.py` writes each table in `gold` to `data/gold/<table>.parquet`. It writes to a temp file and then renames it. Files for gold tables that no longer exist are not deleted.

## 7. Audit

dbt creates the `audit` schema, but the audit logs are currently CSV files written by `src/quality/tests.py`. Their paths are absolute, based on the repo root.

### `data/audit/pipeline_runs.csv`
- **Key:** `run_id`. This is not enforced; rows are appended.
- **Columns:** run_id, layer, status, started_at, completed_at, error_message.
- The DAG's final task (`write_audit`, which runs after both success and failure) writes `status = SUCCESS` or `FAILED`. On failure, `error_message` lists the failed task ids and the task raises so the DAG run stays failed.

### `data/audit/data_quality_checks.csv`
- **Key:** `check_id` (a UUID per row; not enforced).
- **Columns:** check_id, run_id, layer, test_name, target_column, status, failure_count, checked_at.
- **Status mapping from dbt:** `success` and `pass` become `PASS`, `warn` becomes `WARN`, `skipped` becomes `SKIPPED`, and everything else becomes `FAIL`.
- **`test_name`:** the dbt node name, for example `unique_stg_customer_profile_customer_id`, without the hash suffix.

## 8. Resolved inconsistencies

| Topic | Decision |
| :--- | :--- |
| `loan_status` vs `loan_approval_status` | Staging exposes `loan_approval_status` (clean) and `loan_status_raw` (original). Intermediate and gold use `loan_status`. |
| `rejected` vs `DENIED` | `REJECTED` is recoded to `DENIED` in staging. Contract values: `APPROVED`, `DENIED`, `PENDING`. |
| `region` vs `region_code` | Exposed as `region_code`. The values are upper-cased continent names, not codes. |
| Date-only join | Customer-level queries must join on `customer_id`. Joining daily tables on `activity_date` alone pairs every customer with every account type on that date. See the sample query in the README. |
| Time series "transactions" | These are daily amounts, not counts. They are named `daily_transaction_amount` / `transaction_amount`. |

## 9. PII

| Field | Where it appears |
| :--- | :--- |
| `Customer Profile.address` | bronze, `stg_customer_profile.physical_address`, `int_clean_customers.home_address` |
| `Customer Profile.employment_history` | bronze, staging and intermediate customers (JSON text) |
| `Customer Profile.age` | bronze, staging and intermediate customers; gold only as a segment average |
| `customer_id` | every layer, including gold |

These fields must be masked or dropped before any data is sent to an LLM. No LLM step exists yet.

## 10. Known gaps

- Staging column names do not follow the `customer_profile_customer_id` convention yet.
- The audit logs are CSV files, not tables in the DuckDB `audit` schema, and `run_id` / `check_id` uniqueness is not tested.
- `Transaction Description` is not modeled beyond bronze.
