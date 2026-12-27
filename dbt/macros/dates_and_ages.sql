{# The application stores dates as text, sometimes with a time behind them. Text that is no date becomes empty: one typing
   mistake may not stop the reports of everybody. The test assert_dates_can_be_read names it. #}
{% macro to_date(column) -%}
try_cast(substr(cast({{ column }} as varchar), 1, 10) as date)
{%- endmacro %}

{# The day on which something happened, where the employers are. #}
{% macro business_date(moment) -%}
cast({{ moment }} at time zone '{{ var("business_time_zone") }}' as date)
{%- endmacro %}

{# A macro, so that unit tests can choose the day. #}
{% macro today() -%}
{{ business_date('current_timestamp') }}
{%- endmacro %}

{# The report looks one month ahead. Not a fixed date: that is right until the day it isn't. #}
{% macro last_month() -%}
date_add('month', 1, date_trunc('month', {{ today() }}))
{%- endmacro %}

{# Midnight at the start of a day where the employers are, as a moment in time. #}
{% macro start_of_day(day) -%}
with_timezone(cast({{ day }} as timestamp(6)), '{{ var("business_time_zone") }}')
{%- endmacro %}

{# Age in full years: one less while this year's birthday is still to come. #}
{% macro age_on(date_of_birth, day) -%}
(
    year({{ day }}) - year({{ date_of_birth }})
    - case when month({{ day }}) * 100 + day({{ day }}) < month({{ date_of_birth }}) * 100 + day({{ date_of_birth }})
           then 1 else 0 end
)
{%- endmacro %}

{# Insurers file prices for ages 0 to 64. By law everybody older pays the price of 64. #}
{% macro rating_age(age) -%}
greatest(least({{ age }}, 64), 0)
{%- endmacro %}
