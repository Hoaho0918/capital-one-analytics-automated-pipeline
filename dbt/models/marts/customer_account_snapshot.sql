{{ config(materialized='table') }}

-- Grain: one row per account_id.
-- Balance, deposits, withdrawals, transfers, investments and loan terms are a
-- single snapshot per account in the source; int_clean_accounts repeats them on
-- every day of the series. Aggregate them from here, never from the daily tables,
-- to avoid multiplying them by the number of days.

with accounts as (
    select * from {{ ref('int_clean_accounts') }}
),

series_window as (
    select
        account_id,
        min(activity_date) as series_start_date,
        max(activity_date) as series_end_date,
        count(*) as series_day_count
    from accounts
    group by account_id
),

latest_row as (
    -- (account_id, activity_date) is unique, so this pick is deterministic
    select *
    from accounts
    qualify row_number() over (partition by account_id order by activity_date desc) = 1
)

select
    l.account_id,
    l.customer_id,
    l.account_type,

    l.current_balance,
    l.deposit_amount,
    l.withdrawal_amount,
    l.transfer_amount,
    l.international_transfer_amount,
    l.market_investment_amount,

    l.loan_amount,
    l.loan_purpose,
    l.loan_term_months,
    l.interest_rate,

    w.series_start_date,
    w.series_end_date,
    w.series_day_count

from latest_row l
inner join series_window w
    on l.account_id = w.account_id
