{#
  Index par client sur une table de dépôt, pour lire une fiche sans parcourir tout le lot.
  Les vues Gold n'ont pas d'index : elles utilisent celui de la table lue.
  À appeler en post_hook : créé au premier passage, puis tenu à jour par PostgreSQL.
#}
{% macro customer_index(table) -%}
  {%- if target.type == 'postgres' -%}
    create index if not exists {{ table }}_customer on {{ source('staging', table) }} (customer_key, _batch_pk)
  {%- endif -%}
{%- endmacro %}
