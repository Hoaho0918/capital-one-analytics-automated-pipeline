# KPI Definitions (approved)

Every KPI below is computed only from existing gold columns (`data/gold/*.parquet`, exported from the DuckDB `gold` schema) or from the audit CSV files. Anything that required a judgment call is marked **ASSUMPTION**. The dashboard (`dashboards/app.py`) implements exactly these definitions.

Formulas are DuckDB SQL over the Parquet files. For example, `gold.transaction_daily_summary` means `read_parquet('data/gold/transaction_daily_summary.parquet')`.

---

## Rules that apply to every KPI

1. **Snapshot fields are never summed across days.** Balance, deposits, withdrawals, transfers, international transfers and investments are one value per account. They come only from `gold.customer_account_snapshot` (one row per account), and are never read from a daily table.
2. **Daily fields** (transaction amount, repayments, days above cap, active accounts) come only from the daily tables, `gold.transaction_daily_summary` and `gold.customer_daily_summary`.
3. **Never average averages.** `customer_segment_metrics.average_*` columns are per-segment values. To combine segments, weight them by `total_segmented_customers`.
4. **Per-account windows.** Each account has its own 365-day window, and together the windows span 682 days (2024-01-01 to 2025-11-12). The number of active accounts per day ranges from 2 to 1,000, so daily totals near the start and end of the range cover few accounts. Read daily totals together with D3 and D4.
5. **`customer_id` is never displayed** (see section 5).
6. **No fraud labels.** Exceeding the threshold is described only as "above assumed daily cap". It is not labeled as fraud, suspicious activity or risk.

---

## 1. Daily KPIs (grain: day, or day x account type)

| ID | KPI (display label) | Formula | Source table.column | Grain | Meaning | Chart |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| D1 | **Transaction Amount (assumed daily)** | `SUM(total_transaction_amount)` grouped by `activity_date` | `gold.transaction_daily_summary.total_transaction_amount` | daily | Total transaction amount across all active accounts that day. **ASSUMPTION:** each time-series value is one day's amount, not a count. The source has amounts only. | Line chart |
| D2 | Daily Repayments | `SUM(aggregate_loan_debt_repayments)` grouped by `activity_date` | `gold.transaction_daily_summary.aggregate_loan_debt_repayments` | daily | Total loan repayments made that day. | Line chart |
| D3 | Active Accounts | `SUM(impacted_accounts_count)` grouped by `activity_date` | `gold.transaction_daily_summary.impacted_accounts_count` | daily | Number of accounts with a time-series entry that day. Summing across account types is valid because each account has exactly one type. | Line chart |
| D4 | Average Transaction Amount per Active Account | `D1 / D3` for the same `activity_date` | `gold.transaction_daily_summary` (`total_transaction_amount`, `impacted_accounts_count`) | daily | Typical daily amount per account. **Note:** each account has its own 365-day window, so the number of active accounts per day ranges from 2 to 1,000 (rule 4). D1 mostly follows that count. D4 removes its effect, but days near the start and end of the range average over very few accounts. | Line chart |
| D5 | **Days above assumed daily cap** | `SUM(high_velocity_threshold_breaches)` grouped by `account_type` over the selected date range | `gold.transaction_daily_summary.high_velocity_threshold_breaches` | daily (summed over a date range) | Number of account-days where an account's daily transaction amount exceeded the customer's `transaction_threshold`. **ASSUMPTION:** the threshold is a daily amount cap (see the caveat below). | Bar chart by account type |
| D6 | **Days-above-cap rate** | `SUM(high_velocity_threshold_breaches) / SUM(impacted_accounts_count)` grouped by `account_type` over the same date range | `gold.transaction_daily_summary` (`high_velocity_threshold_breaches`, `impacted_accounts_count`) | daily (ratio over a date range) | Share of account-days above the assumed daily cap, comparable across account types of different sizes. **ASSUMPTION:** same as D5. | Bar chart by account type |
| D7 | Active Approved Borrowers | `SUM(active_borrower_count)` grouped by `activity_date` | `gold.transaction_daily_summary.active_borrower_count` | daily | Number of customers with an approved loan who had account activity that day. Summing across account types is valid today because every customer has exactly one account. | Line chart |

### Caveat on the threshold (D5, D6)

An investigation of the current data found that the unit and period of `Account Activity.transaction_threshold` cannot be confirmed:

- **The threshold is set entirely by account type:** SAVINGS 500, CHECKING 1,000, CREDIT 3,000, INVESTMENT 5,000. It is not set per customer.
- **Daily amounts have the same distribution for every account type:** median about 955 and 90th percentile about 2,315.
- **So the differences in D5 and D6 between account types come only from the threshold level, not from account behavior.** Rates are about 78% for SAVINGS, 48% for CHECKING, 4% for CREDIT and 0.5% for INVESTMENT.
- **No period fits the data.** As a daily cap, savings accounts are above it on 78% of days. As a monthly cap, 98–100% of account-months are above it for every type. As a per-transaction limit, 90% of individual savings transactions and 81% of checking transactions exceed it.
- **The dataset appears to be synthetic.** Individual transaction amounts stop at about 4,999 for most types, which is just under the highest threshold.

The daily interpretation is kept because it is the least implausible of the three, and it is labeled "assumed" wherever it is displayed.

---

## 2. Snapshot KPIs (grain: one row per account)

Source for every row in this section: `gold.customer_account_snapshot`. These values are never taken from a daily table.

| ID | KPI (display label) | Formula | Source table.column | Grain | Meaning | Chart |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| S1 | Total Cash Balance | `SUM(current_balance)` | `gold.customer_account_snapshot.current_balance` | snapshot | Combined balance of all accounts at the snapshot. | Metric tile |
| S2 | Average Balance per Account | `AVG(current_balance)` | `gold.customer_account_snapshot.current_balance` | snapshot | Typical account balance. | Metric tile |
| S3 | Balance by Segment | `SUM(current_balance)` and `AVG(current_balance)` grouped by `account_type` | `gold.customer_account_snapshot` (`current_balance`, `account_type`) | snapshot | How balances are split across account types. **ASSUMPTION:** "segment" means `account_type`, the only segment column in the snapshot. Customer cohorts are covered by S8. | Bar chart by account type |
| S4 | **Total Deposits (cumulative, as of snapshot)** | `SUM(deposit_amount)` | `gold.customer_account_snapshot.deposit_amount` | snapshot | Total deposits recorded across accounts. **ASSUMPTION:** a cumulative total. The source does not state the period it covers. | Metric tile |
| S5 | **Total Withdrawals (cumulative, as of snapshot)** | `SUM(withdrawal_amount)` | `gold.customer_account_snapshot.withdrawal_amount` | snapshot | Total withdrawals recorded across accounts. **ASSUMPTION:** cumulative, as for S4. | Metric tile |
| S6 | **Total Transfers (cumulative, as of snapshot)**, shown as domestic and international | `SUM(transfer_amount)`, `SUM(international_transfer_amount)` | `gold.customer_account_snapshot.transfer_amount`, `.international_transfer_amount` | snapshot | Total domestic and cross-border transfers recorded across accounts. **ASSUMPTION:** cumulative, as for S4. | Metric tiles |
| S7 | Total Investments | `SUM(market_investment_amount)` | `gold.customer_account_snapshot.market_investment_amount` | snapshot | Total amount invested across accounts. | Metric tile |
| S8 | Average Cash Balance by Customer Segment | `SUM(average_cash_balance * total_segmented_customers) / SUM(total_segmented_customers)`, grouped by one selected dimension (income band, risk tolerance, investment goal, education or region) | `gold.customer_segment_metrics` (`average_cash_balance`, `total_segmented_customers`) | snapshot (per cohort) | Customer-weighted average balance for a cohort. It is built from the snapshot upstream, so it is not inflated by days. Only single-dimension roll-ups are shown, never raw 5-key rows, because many contain one customer. | Bar chart by selected dimension |

---

## 3. Loan KPIs (grain: one status per customer)

| ID | KPI (display label) | Formula | Source table.column | Grain | Meaning | Chart |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| L1 | Approved Loans | `SUM(approved_loan_applications_count)` | `gold.customer_segment_metrics.approved_loan_applications_count` | snapshot | Number of customers whose loan application is APPROVED. | Bar chart (with L2, L3) |
| L2 | Denied Loans | `SUM(denied_loan_applications_count)` | `gold.customer_segment_metrics.denied_loan_applications_count` | snapshot | Number of customers whose application is DENIED. This includes the source value `rejected`, which is recoded to DENIED. | Bar chart (with L1, L3) |
| L3 | Pending Loans | `SUM(pending_loan_applications_count)` | `gold.customer_segment_metrics.pending_loan_applications_count` | snapshot | Number of customers whose application is still PENDING. | Bar chart (with L1, L2) |
| L4a | **Approval Rate (all applications)** | `L1 / (L1 + L2 + L3)` | `gold.customer_segment_metrics` (the three columns above) | snapshot | Share of all applications that were approved, including those still pending. | Metric tile |
| L4b | **Approval Rate (decided applications)** | `L1 / (L1 + L2)` | `gold.customer_segment_metrics` (`approved_loan_applications_count`, `denied_loan_applications_count`) | snapshot | Share of decided applications (approved or denied) that were approved. Pending applications are excluded. | Metric tile |

Summing these counts across segments is valid because each customer belongs to exactly one segment. **ASSUMPTION:** one loan application per customer, which matches the source (one loan per row).

---

## 4. Data-quality KPIs (grain: audit record)

`data/audit/data_quality_checks.csv` is written by `scripts/log_dbt_results.py` after `dbt build` (locally or in CI), and by the Airflow DAG.

| ID | KPI (display label) | Formula | Source | Grain | Meaning | Chart |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Q1 | Check Pass Rate | `COUNT(*) FILTER (WHERE status = 'PASS') / COUNT(*)` for the latest `run_id` | `data/audit/data_quality_checks.csv` (`status`, `run_id`, `checked_at`) | per pipeline run | Share of quality checks that passed in the most recent run. **ASSUMPTION:** "latest run" is the `run_id` with the greatest `checked_at`. | Metric tile |
| Q2 | Failed Checks | `COUNT(*) FILTER (WHERE status = 'FAIL')` for the latest `run_id`, listed with `layer`, `test_name` and `failure_count` | `data/audit/data_quality_checks.csv` | per pipeline run | Which checks failed in the most recent run, and how many rows failed each. | Metric tile + table |
| Q3 | Warnings / Skipped | `COUNT(*)` grouped by `status IN ('WARN', 'SKIPPED')` for the latest `run_id` | `data/audit/data_quality_checks.csv` | per pipeline run | Checks that did not fail but need attention. | Metric tile |
| Q4 | Fault Reports | All rows, newest first by `created_at` | `data/audit/fault_reports.csv` | per fault record | Faults recorded for failing checks, with a likely cause and a suggested fix. If the file is missing, the dashboard shows "no fault reports found". | Table |

### `data/audit/fault_reports.csv` columns

| Column | Meaning |
| :--- | :--- |
| `run_id` | Pipeline run the fault belongs to (matches `data_quality_checks.run_id`) |
| `check_id` | The failing check (matches `data_quality_checks.check_id`) |
| `check_name` | Name of the failing check (matches `data_quality_checks.test_name`) |
| `failing_row_count` | Number of rows that failed the check |
| `likely_cause` | Short explanation of the probable cause |
| `suggested_fix` | Short suggested remediation |
| `model_used` | Model or method that produced the cause and fix |
| `created_at` | UTC ISO-8601 timestamp when the report was written |

This file is written by `src/quality/investigator.py`, which explains the FAIL rows of the latest run with Claude (`claude-haiku-5-5`). Before any prompt is built, it drops address, employment history and age, replaces `customer_id` and other identifiers with a salted hash (`PII_HASH_SALT`), and checks the result with `assert_masked`. Checks that target a PII column are never sent to the model; their row has `model_used = none (PII excluded)`. The days-above-cap KPI (D5/D6) is a known data limitation and is never reported as a fault.

---

## 5. Display rules

- **`customer_id` is never displayed.** No chart or table shows it. If a displayed table ever needs a row key, it uses a **salted hash** instead: the first 12 hex characters of SHA-256 of the salt plus the id. The salt comes from the `DASHBOARD_HASH_SALT` environment variable. If that is not set, a random salt is generated per session, so keys are not stable across sessions and cannot be reversed with a lookup table.
- **Small segments:** raw `customer_segment_metrics` rows are not displayed (see S8).
- **Units:** amounts are in the source currency, which the dataset does not specify (**ASSUMPTION:** no currency symbol is shown).
- **Wording:** see rule 6. No fraud language anywhere.
