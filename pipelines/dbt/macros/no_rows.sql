{# Aucune ligne n'est autorisée : le modèle doit être vide. #}
{% test no_rows(model) %}
select *
from {{ model }}
limit 1
{% endtest %}
