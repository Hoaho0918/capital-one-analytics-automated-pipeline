{{ config(materialized='view') }}

-- Grain: one row per account per day (account_id, activity_date).
-- The three "Time Series Data.*" JSON arrays are index-aligned (365 entries each),
-- so they are unnested together by position.
-- "Transaction Description" (a list of individual transactions) has a different
-- grain and is intentionally not carried here; it remains in bronze.

with raw_source as (
    select * from {{ ref('base_flattened_data') }}
    where "Account Activity.account_id" is not null
),

parsed as (
    select
        *,
        from_json("Time Series Data.dates", '["VARCHAR"]')        as ts_dates,
        from_json("Time Series Data.transactions", '["DOUBLE"]')  as ts_transactions,
        from_json("Time Series Data.repayments", '["DOUBLE"]')    as ts_repayments
    from raw_source
),

exploded as (
    select
        *,
        unnest(generate_series(1, len(ts_dates))) as day_index  -- DuckDB lists are 1-based
    from parsed
)

select
    -- Keys
    trim(cast("Account Activity.account_id" as varchar)) as account_id,
    trim(cast("Account Activity.customer_id" as varchar)) as customer_id,
    cast(ts_dates[day_index] as date) as activity_date,
    nullif(trim(cast("Account Activity.account_type" as varchar)), '') as account_type,

    -- Account snapshot (same value on every day of the account's series)
    cast("Account Activity.balance" as double) as current_balance,
    coalesce(cast("Account Activity.deposits" as double), 0.0) as deposit_amount,
    coalesce(cast("Account Activity.withdrawals" as double), 0.0) as withdrawal_amount,
    coalesce(cast("Account Activity.transfers" as double), 0.0) as transfer_amount,
    coalesce(cast("Account Activity.international_transfers" as double), 0.0) as international_transfer_amount,
    coalesce(cast("Account Activity.investments" as double), 0.0) as market_investment_amount,

    -- Loan attributes attached to the account
    cast("Loan Application Summary.loan_amount" as double) as requested_loan_amount,
    nullif(trim(cast("Loan Application Summary.loan_purpose" as varchar)), '') as loan_purpose,
    cast("Loan Application Summary.loan_term" as integer) as loan_term_months,
    cast("Loan Application Summary.interest_rate" as double) as applied_interest_rate,

    -- Daily time series values
    coalesce(ts_transactions[day_index], 0.0) as daily_transaction_amount,
    coalesce(ts_repayments[day_index], 0.0) as debt_repayment_amount

from exploded
