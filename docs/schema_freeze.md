# SCHEMA FREEZE
**File Source:** https://www.kaggle.com/datasets/s3r1alsh0ck/finance-dataset-for-fintech-applications

**Local file:** `data/bronze/sampledataset.csv`. The name is lowercase and case-sensitive, and this is the only spelling used anywhere in the project.
**Shape:** 1,000 rows x 34 columns. Each row is one customer with one account.

The 34 headers below are frozen. Do not rename, add or drop them. `bronze.base_flattened_data` fails the dbt build if `data/bronze/bronze_raw_landing.csv` differs from this list. The only allowed extras are the ingestion metadata columns `ingested_at`, `source_file` and `batch_id`.

Types and values below were observed in the current file. The file stores every value as text, and staging casts types explicitly.
**List** columns hold a Python-repr list in the CSV, for example `[datetime.date(2024, 5, 9), ...]`. Bronze converts them to JSON.
**PII** marks fields that must be masked or dropped before any LLM call.

## Categorized Fields Matrix

### 1. Customer Fields
*Static, demographic, or identifying details of the entity.*
*   `Customer Profile.customer_id` (String, UUID) - Unique identifier linking demographics to the user. Unique per row. **PII**
*   `Customer Profile.age` (Integer) - Age of the account holder. Observed 18 to 85. **PII**
*   `Customer Profile.occupation` (String) - Profession. 10 values: Artist, Data Scientist, Developer, Doctor, Engineer, Lawyer, Manager, Retiree, Student, Teacher.
*   `Customer Profile.education_level` (String) - Bachelor's, High School, Master's, PhD.
*   `Customer Profile.marital_status` (String) - Divorced, Married, Single, Widowed.
*   `Customer Profile.dependents` (Integer) - Number of household dependents. Observed 0 to 4.
*   `Customer Profile.region` (String) - Continent, not a code: Africa, Asia, Australia, Europe, North America, South America. Exposed downstream as `region_code`.
*   `Customer Profile.employment_history` (List of objects) - Past jobs, 1 to 5 entries per row, each `{sector, income, years, position}`. **PII**
*   `Customer Profile.address` (String) - Postal address. May contain a line break. **PII**

### 2. Transaction Fields
*Core operational mechanics, balances, logs, and financial flows.*
*   `Transaction Description` (List of objects) - Individual transactions, 5 to 15 per row, each `{transaction_id, account_id, customer_id, amount, date, description, account_type}`. Kept in bronze as JSON and not modeled yet.
*   `Account Activity.account_id` (String, UUID) - Account identifier. Unique per row.
*   `Account Activity.balance` (Float) - Snapshot balance. Observed 1,000 to 100,000.
*   `Account Activity.deposits` (Float) - Snapshot total deposits. Observed about 100 to 47,869.
*   `Account Activity.withdrawals` (Float) - Snapshot total withdrawals.
*   `Account Activity.transfers` (Float) - Snapshot total transfers.
*   `Account Activity.international_transfers` (Float) - Snapshot total cross-border transfers.
*   `Account Activity.investments` (Float) - Snapshot total invested.
*   `Account Activity.account_type` (String) - checking, credit, investment, savings (lowercase in the source).
*   `Loan Application Summary.loan_amount` (Float) - Requested amount. Observed 5,000 to 50,000.
*   `Loan Application Summary.loan_purpose` (String) - Auto Purchase, Debt Consolidation, Home Improvement, Medical Expenses, Small Business.
*   `Loan Application Summary.loan_term` (Integer, months) - 12, 24, 36, 48, 60.
*   `Loan Application Summary.interest_rate` (Float, fraction) - Observed about 0.045 to 0.145.
*   `Time Series Data.transactions` (List of floats) - Daily transaction **amount** (not a count). 365 entries per row, aligned by position with `Time Series Data.dates`.
*   `Time Series Data.repayments` (List of floats) - Daily repayment amount. 365 entries, aligned with `Time Series Data.dates`. Some entries are stored as `np.float64(...)`.

### 3. Risk or Financial Behavior Fields
*Analytical tracking variables, safety triggers, risk profiles, and statuses.*
*   `Customer Profile.risk_tolerance` (String) - High, Low, Medium.
*   `Customer Profile.investment_goals` (String) - Growth, Income Generation, Speculation, Wealth Preservation.
*   `Customer Profile.financial_history` (String) - Average, Excellent, Good, Poor.
*   `Customer Profile.sector` (String) - Education, Finance, Healthcare, Manufacturing, Retail, Technology.
*   `Customer Profile.income_level` (Float) - A continuous amount, not a tier. Observed about 12 to 154,712. Gold buckets it into income bands.
*   `Account Activity.customer_id` (String, UUID) - Owning customer of the account. Equals `Customer Profile.customer_id` on every row. **PII**
*   `Account Activity.transaction_threshold` (Float) - Daily transaction amount threshold: 500, 1000, 3000 or 5000.
*   `Loan Application Summary.employment_status` (String) - Employed, Retired, Self-Employed, Unemployed.
*   `Loan Application Summary.loan_status` (String) - approved, pending, rejected (lowercase). Staging recodes these to APPROVED, PENDING and DENIED, and keeps the original as `loan_status_raw`.

### 4. Date/Time Fields
*System timestamps and execution logs utilized for chronological partitioning.*
*   `Time Series Data.dates` (List of dates) - 365 consecutive daily dates per row, stored as `datetime.date(Y, M, D)`. Each account has its own 365-day window. Across all rows the dates run from 2024-01-01 to 2025-11-12.

---

## Raw Columns Matrix Configuration
*This programmatic contract explicitly locks down the structure for future ingestion layers:*

1. CUSTOMER: `['Customer Profile.customer_id', 'Customer Profile.age', 'Customer Profile.occupation', 'Customer Profile.education_level', 'Customer Profile.marital_status', 'Customer Profile.dependents', 'Customer Profile.region', 'Customer Profile.employment_history', 'Customer Profile.address']`
2. TRANSACTION: `['Transaction Description', 'Account Activity.account_id', 'Account Activity.balance', 'Account Activity.deposits', 'Account Activity.withdrawals', 'Account Activity.transfers', 'Account Activity.international_transfers', 'Account Activity.investments', 'Account Activity.account_type', 'Loan Application Summary.loan_amount', 'Loan Application Summary.loan_purpose', 'Loan Application Summary.loan_term', 'Loan Application Summary.interest_rate', 'Time Series Data.transactions', 'Time Series Data.repayments']`
3. RISK_BEHAVIOR: `['Customer Profile.risk_tolerance', 'Customer Profile.investment_goals', 'Customer Profile.financial_history', 'Customer Profile.sector', 'Customer Profile.income_level', 'Account Activity.customer_id', 'Account Activity.transaction_threshold', 'Loan Application Summary.employment_status', 'Loan Application Summary.loan_status']`
4. DATE_TIME: `['Time Series Data.dates']`

This list is duplicated in `dbt/models/staging/base_flattened_data.py` (`FROZEN_COLUMNS`). Keep both in sync.
