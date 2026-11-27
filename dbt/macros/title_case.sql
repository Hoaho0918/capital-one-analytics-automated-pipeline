{#
    DuckDB replacement for Snowflake/Postgres INITCAP().
    Lower-cases the value, then upper-cases the first letter of each space-separated word.
    Words listed in `special_cases` (keyed by lower-case word) keep their exact casing,
    e.g. "PHD" / "phd" -> "PhD". NULL stays NULL.
#}
{% macro title_case(column_expr) -%}
    {%- set special_cases = {
        "phd": "PhD",
    } -%}
    array_to_string(
        list_transform(
            string_split(lower({{ column_expr }}), ' '),
            lambda w: case w
                {%- for word, cased in special_cases.items() %}
                when '{{ word }}' then '{{ cased }}'
                {%- endfor %}
                else upper(w[1]) || w[2:]
            end
        ),
        ' '
    )
{%- endmacro %}
