{# ZIP and county codes are text of five characters. A leading zero gets lost as soon as somebody opens them in Excel. #}
{% macro five_character_code(column) -%}
lpad(trim(cast({{ column }} as varchar)), 5, '0')
{%- endmacro %}

{# Who a group of insured people is, as the application calls it. An aggregate: group by the group's key. #}
{% macro family_unit(member_type) -%}
case
    when count_if({{ member_type }} = 'SPOUSE_OR_DOMESTIC_PARTNER') > 0
     and count_if({{ member_type }} = 'CHILD_OR_OTHER_DEPENDENT') > 0 then 'FAMILY'
    when count_if({{ member_type }} = 'SPOUSE_OR_DOMESTIC_PARTNER') > 0 then 'EMPLOYEE_SPOUSE'
    when count_if({{ member_type }} = 'CHILD_OR_OTHER_DEPENDENT') > 0 then 'EMPLOYEE_CHILD'
    when count({{ member_type }}) > 0 then 'EMPLOYEE_ONLY'
end
{%- endmacro %}

{# Where an enrollment stands, in the words the operations team uses. The first line that applies decides.
   The application changes its own states at night. The dates count here as well, so that a report is also right when
   that didn't happen: a window past its last day is closed, and a plan past its last day has ended.

   "Cancelled" means that the coverage never started. The application has no word for it. It says ENDED, as for a plan
   that did run. There are two ways to see it: the last day lies before the first one (somebody left the company, or
   chose again), or the insurer never confirmed the plan.

   "Unknown" means that the application got a new state that we haven't been told about. #}
{% macro enrollment_status(is_active, is_waived, last_user_login, onboarding_until, effective_from, effective_until, benefit_status, confirmed_at) -%}
case
    when {{ is_active }} and {{ onboarding_until }} >= {{ today() }} and {{ last_user_login }} is null then 'Election Active: Has Not Started'
    when {{ is_active }} and {{ onboarding_until }} >= {{ today() }} then 'Election Active: Started'
    when {{ is_waived }} and {{ effective_from }} > {{ today() }} then 'Waived Election'
    when {{ is_waived }} then 'Coverage Waived'
    when {{ effective_until }} < {{ effective_from }} then 'Cancelled'
    when coalesce({{ benefit_status }}, 'IN_CART') = 'IN_CART' and {{ onboarding_until }} <= {{ today() }} then 'Deadline Passed'
    when coalesce({{ benefit_status }}, 'IN_CART') = 'IN_CART' then 'Pending Election Window'
    when {{ benefit_status }} not in ('READY_TO_APPLY', 'AWAITING_MEDICAL', 'AWAITING_EMPLOYEE', 'CARRIER_APPLICATION_SENT',
                                     'AWAITING_PAYMENT', 'ENROLLMENT_CONFIRMED', 'ACTIVE', 'ENDED') then 'Unknown'
    when {{ benefit_status }} not in ('ENROLLMENT_CONFIRMED', 'ACTIVE') and {{ confirmed_at }} is null
     and ({{ benefit_status }} = 'ENDED' or {{ effective_until }} < {{ today() }}) then 'Cancelled'
    when {{ benefit_status }} in ('READY_TO_APPLY', 'AWAITING_MEDICAL', 'AWAITING_EMPLOYEE') then 'Election Submitted'
    when {{ benefit_status }} in ('CARRIER_APPLICATION_SENT', 'AWAITING_PAYMENT') then 'Enrollment in Progress'
    when {{ benefit_status }} = 'ENDED' or {{ effective_until }} < {{ today() }} then 'Coverage Ended'
    when {{ benefit_status }} = 'ACTIVE' or {{ effective_from }} <= {{ today() }} then 'Coverage Active'
    when {{ benefit_status }} = 'ENROLLMENT_CONFIRMED' then 'Enrollment Confirmed'
end
{%- endmacro %}

{# Did, does or will this plan insure somebody on the days of its coverage? Only then it counts as coverage. A plan that
   waits for the insurer doesn't yet, and a cancelled one never did. #}
{% macro is_real_coverage(enrollment_status) -%}
{{ enrollment_status }} in ('Enrollment Confirmed', 'Coverage Active', 'Coverage Ended')
{%- endmacro %}

{# What somebody earns in a month, by the "rate of pay" method (26 CFR 54.4980H-5(e)(2)(iii)).
   For a full-time employee paid by the hour that is 130 hours, not the 173 of a normal month: the law wants to be sure
   that they can pay it in a short month too. The application stores the pay of a year of 2,080 hours.
   Part-time staff can't cause a fine, so that method isn't meant for them. We also don't know their hours. A twelfth of
   the yearly pay is what they really earn, and that is what decides about their tax credits.
   Empty when we can't tell: no pay on record, or a kind of work we don't know. A guess could cost a company a fine. #}
{% macro monthly_income(yearly_pay, wage_type, employment_type) -%}
try_cast(
    case
        when {{ wage_type }} = 'HOURLY' and {{ employment_type }} = 'FULL_TIME' then {{ yearly_pay }} / 2080 * 130
        when {{ wage_type }} in ('SALARY', 'HOURLY') and {{ employment_type }} in ('FULL_TIME', 'PART_TIME') then {{ yearly_pay }} / 12
    end as decimal(12, 2)
)
{%- endmacro %}

{# The most an employee may have to pay for the cheapest silver plan, per month. To the nearest cent, because that is how
   the regulation calculates: 9.5% of $11,670 / 12 is $92.3875, and its example 6 allows $92.39
   (26 CFR 54.4980H-5(e)(2)(v)). #}
{% macro affordable_limit(monthly_income, percent_of_income) -%}
cast(round({{ monthly_income }} * {{ percent_of_income }} / 100, 2) as decimal(12, 2))
{%- endmacro %}
