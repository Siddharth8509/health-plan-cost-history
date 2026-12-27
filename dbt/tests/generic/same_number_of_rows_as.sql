{# dbt_utils.equal_rowcount writes SQL that Trino doesn't accept. #}
{% test same_number_of_rows_as(model, other) %}
select mine, theirs
from (select count(*) as mine from {{ model }})
cross join (select count(*) as theirs from {{ other }})
where mine <> theirs
{% endtest %}
