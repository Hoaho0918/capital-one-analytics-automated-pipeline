# Project: Fintech medallion pipeline (Bronze -> Silver -> Gold)

## Goal
Run fully locally with NO Snowflake. Warehouse = DuckDB (data/warehouse.duckdb).
Gold tables are exported to data/gold/ for Power BI Desktop.

## Rules
- Do not use Snowflake-only SQL (FLATTEN, VARIANT). Use DuckDB SQL.
- Make small changes, one file at a time. Show what changed.
- After every change, run: cd dbt && dbt build
- Never commit secrets or real customer data.

## Data contract (from README, treat as source of truth)
- Frozen input headers are in docs/schema_freeze.md. Do not rename, add, or drop them.
- Staging must map "Table Name.column" headers to snake_case (e.g. customer_profile_customer_id)
  and cast types explicitly.
- Gold tables: gold.customer_daily_summary (customer_id, activity_date),
  gold.customer_segment_metrics (define the composite key explicitly),
  gold.transaction_daily_summary (activity_date, account_type).
- Audit tables: audit.pipeline_runs (run_id), audit.data_quality_checks (check_id).
- Create DuckDB schemas: bronze, silver, gold, audit.
- Filename is case-sensitive in CI. Use ONE spelling for the source CSV everywhere.
- PII fields (address, employment_history, age, customer_id) must never be sent to any LLM.
  Mask or drop before calling the investigator.
- Known README inconsistencies to resolve and report: loan_status vs loan_approval_status,
  region vs region_code, the date-only join in the sample query.
