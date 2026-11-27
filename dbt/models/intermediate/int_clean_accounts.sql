{{ config(materialized='view') }}

-- Grain: one row per (account_id, activity_date), same as stg_account_activity.
-- Uniqueness of that key is enforced by the staging test, so no dedupe here
-- (the old "latest row per account" dedupe collapsed the daily series).

with staging_source as (
    select * from {{ ref('stg_account_activity') }}
)

select
    account_id,
    customer_id,
    activity_date,
    upper(account_type) as account_type,

    -- Validate financial bounds
    case
        when current_balance >= -50000.00 then current_balance
        else null
    end as current_balance,

    deposit_amount,
    withdrawal_amount,
    transfer_amount,
    international_transfer_amount,
    market_investment_amount,

    -- Loan quantities belonging to the account
    requested_loan_amount as loan_amount,
    {{ title_case('loan_purpose') }} as loan_purpose,
    loan_term_months,
    applied_interest_rate as interest_rate,

    -- Daily time series values
    daily_transaction_amount as transaction_amount,
    debt_repayment_amount as repayment_amount

from staging_source
