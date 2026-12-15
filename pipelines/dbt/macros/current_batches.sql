{#
  Lots lus par les modèles staging : (source, batch_pk, batch_id).
  Par défaut, le dernier lot publié de chaque source (T09, publish.v_published_batches).
  Avec --vars "candidate_batch_pk: N", le seul lot candidat N, s'il a réussi l'import T06 :
  c'est ce lot, et lui seul, que l'étape check contrôle avant sa publication.
#}
{% macro current_batches() -%}
  {%- set candidate = var('candidate_batch_pk', none) -%}
  {%- if candidate is none -%}
    publish.v_published_batches
  {%- else -%}
    {%- if not (candidate | string).isdigit() -%}
      {{ exceptions.raise_compiler_error("candidate_batch_pk doit être un entier positif : " ~ candidate) }}
    {%- endif -%}
    (select source, batch_pk, batch_id from ingestion.batches
     where batch_pk = {{ candidate | int }} and status = 'succeeded')
  {%- endif -%}
{%- endmacro %}
