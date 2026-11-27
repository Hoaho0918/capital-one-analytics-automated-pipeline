{{ config(materialized='table') }}

-- Grain: one row per (activity_date, account_type).
-- Reads silver intermediate models only (no staging).
-- Accounts link to loans through customer_id.
-- Snapshot fields (deposits, withdrawals, wires, ...) are not daily values and
-- are intentionally excluded; see customer_account_snapshot.

with accounts as (
    select * from {{ ref('int_clean_accounts') }}
),

loans as (
    select * from {{ ref('int_clean_loans') }}
)

select
    a.activity_date,
    a.account_type,

    -- Daily activity
    count(distinct a.account_id) as impacted_accounts_count,
    sum(a.transaction_amount) as total_transaction_amount,
    sum(a.repayment_amount) as aggregate_loan_debt_repayments,

    -- Risk breach indicators
    -- One breach = one account-day whose transaction amount exceeds the
    -- customer's transaction_threshold. A null threshold never counts as a breach.
    count(*) filter (where a.transaction_amount > l.velocity_risk_threshold) as high_velocity_threshold_breaches,
    count(distinct case when l.loan_status = 'APPROVED' then a.customer_id end) as active_borrower_count

from accounts a
left join loans l
    on a.customer_id = l.customer_id
group by a.activity_date, a.account_type
