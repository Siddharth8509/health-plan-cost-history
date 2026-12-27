{# The last thing we know about every record, from silver. Gold forgets a record as soon as somebody deletes it in the HR
   application, and with it every month in which it did count. Here it stays, with the moment of the deletion.
   Whoever deletes something within a month after entering it made a typing mistake, for example the same employee entered
   twice. Such a record never counted. The application knows when it was entered: our history may start years later. #}
{% macro last_known(table) -%}
(
    select
        *,
        if(_is_deleted, _valid_to) as deleted_at
    from (
        select
            *,
            row_number() over (partition by id order by _change_seq desc) as newest_first
        from {{ table }}
    )
    where newest_first = 1
      and not (_is_deleted and _valid_to < created_at + interval '31' day)
)
{%- endmacro %}

{# A deleted record counts for the months that began before the deletion. #}
{% macro was_there(deleted_at, moment) -%}
({{ deleted_at }} is null or {{ moment }} < {{ deleted_at }})
{%- endmacro %}
