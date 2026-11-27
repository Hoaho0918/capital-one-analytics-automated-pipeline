{{ config(materialized='table') }}

-- Grain / composite key (one row per segment):
--   (income_band, risk_tolerance_tier, investment_goal, education_level, region_code)
-- Balances come from customer_account_snapshot (one row per account),
-- so they are counted once per account, not once per day.

with customers as (
    select * from {{ ref('int_clean_customers') }}
),

loans as (
    select * from {{ ref('int_clean_loans') }}
),

customer_balances as (
    select
        customer_id,
        sum(current_balance) as total_cash_balance,
        sum(market_investment_amount) as total_investment_balance
    from {{ ref('customer_account_snapshot') }}
    group by customer_id
),

customer_level as (
    select
        c.customer_id,
        c.customer_age,
        c.education_level,
        c.region_code,
        l.risk_tolerance_tier,
        l.investment_goal,
        l.loan_status,
        l.velocity_risk_threshold,
        -- income_level is a continuous amount in the source; bucket it into bands
        case
            when cast(l.income_tier as double) is null then 'UNKNOWN'
            when cast(l.income_tier as double) < 1000 then '01: <1K'
            when cast(l.income_tier as double) < 5000 then '02: 1K-5K'
            when cast(l.income_tier as double) < 15000 then '03: 5K-15K'
            when cast(l.income_tier as double) < 50000 then '04: 15K-50K'
            else '05: 50K+'
        end as income_band,
        b.total_cash_balance,
        b.total_investment_balance
    from customers c
    inner join loans l
        on c.customer_id = l.customer_id
    left join customer_balances b
        on c.customer_id = b.customer_id
)

select
    -- Composite key
    income_band,
    risk_tolerance_tier,
    investment_goal,
    education_level,
    region_code,

    -- Demographic & wealth metrics
    count(distinct customer_id) as total_segmented_customers,
    avg(customer_age) as average_segment_age,
    avg(coalesce(total_cash_balance, 0.0)) as average_cash_balance,
    avg(coalesce(total_investment_balance, 0.0)) as average_investment_balance,

    -- Credit risk & application summaries
    sum(coalesce(velocity_risk_threshold, 0.0)) as total_allocated_risk_threshold,
    count(distinct case when loan_status = 'APPROVED' then customer_id end) as approved_loan_applications_count,
    count(distinct case when loan_status = 'DENIED' then customer_id end) as denied_loan_applications_count,
    count(distinct case when loan_status = 'PENDING' then customer_id end) as pending_loan_applications_count

from customer_level
group by income_band, risk_tolerance_tier, investment_goal, education_level, region_code
