-- Utilise le schéma configuré tel quel : target.schema sert seulement de
-- schéma par défaut, il ne doit pas être préfixé devant gold ou reference.
{% macro generate_schema_name(custom_schema_name, node) -%}
  {%- if custom_schema_name is none -%}
    {{ target.schema }}
  {%- else -%}
    {{ custom_schema_name | trim }}
  {%- endif -%}
{%- endmacro %}
