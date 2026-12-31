{#
  Index par client d'une table de dépôt, limité au lot lu, pour qu'une fiche ne parcoure pas tout le lot.
  À appeler en post_hook, sur PostgreSQL seulement ; sans lot courant, rien n'est créé.
  Un index par lot, créé une fois l'import fini : l'insertion des lots suivants n'a rien à tenir à jour.
  Il ne sert qu'aux requêtes qui donnent _batch_pk.
#}
{% macro customer_index(source_name, table) -%}
  {%- if execute and target.type == 'postgres' -%}
    {%- set batches = run_query("select b.batch_pk from " ~ current_batches() ~ " as b where b.source = '" ~ source_name ~ "'") -%}
    {%- for row in batches.rows -%}
      create index if not exists {{ table }}_customer_{{ row[0] | int }}
        on {{ source('staging', table) }} (customer_key) where _batch_pk = {{ row[0] | int }}
    {%- endfor -%}
  {%- endif -%}
{%- endmacro %}
