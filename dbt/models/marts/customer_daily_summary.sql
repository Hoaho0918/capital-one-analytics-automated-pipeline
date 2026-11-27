{{ config(materialized='table') }}

-- Grain: one row per (customer_id, activity_date).
-- Daily activity only. Snapshot fields (balances, deposits, investments, ...)
-- live in customer_account_snapshot and must not be summed across days.

with accounts as (
    select * from {{ ref('int_clean_accounts') }}
)

select
    customer_id,
    activity_date,

    count(distinct account_id) as active_accounts_count,
    sum(transaction_amount) as total_transaction_amount,
    sum(repayment_amount) as total_repayment_amount

from accounts
group by customer_id, activity_date
