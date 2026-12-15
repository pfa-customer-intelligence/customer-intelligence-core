-- Utilise le schéma configuré tel quel : target.schema sert seulement de
-- schéma par défaut, il ne doit pas être préfixé devant gold ou reference.
-- En mode candidat (variable candidate_batch_pk, T09), chaque schéma reçoit le
-- suffixe _candidate : le lot contrôlé ne touche jamais les schémas publiés.
{% macro generate_schema_name(custom_schema_name, node) -%}
  {%- if custom_schema_name is none -%}
    {%- set schema = target.schema -%}
  {%- else -%}
    {%- set schema = custom_schema_name | trim -%}
  {%- endif -%}
  {%- if var('candidate_batch_pk', none) is not none -%}
    {{ schema }}_candidate
  {%- else -%}
    {{ schema }}
  {%- endif -%}
{%- endmacro %}
