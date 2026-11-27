{{ config(materialized='view') }}

-- Grain: one row per customer_id. Uniqueness is enforced by the
-- unique test on stg_customer_profile.customer_id, so no dedupe here
-- (the old row_number() ordered by the partition key itself, which picked
-- an arbitrary row).

with staging_source as (
    select * from {{ ref('stg_customer_profile') }}
)

select
    customer_id,

    -- Validate numeric range for age (18 to 110)
    case
        when customer_age between 18 and 110 then customer_age
        else null
    end as customer_age,

    -- Standardize string casing
    {{ title_case('occupation') }} as occupation,
    {{ title_case('education_level') }} as education_level,
    {{ title_case('marital_status') }} as marital_status,
    dependent_count,

    -- Normalize region values to uppercase
    upper(region_code) as region_code,

    -- PII: passed through unchanged. Must be masked/dropped before any LLM call.
    employment_history,
    physical_address as home_address

from staging_source
