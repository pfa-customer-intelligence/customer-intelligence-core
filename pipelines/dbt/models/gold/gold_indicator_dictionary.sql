-- Dictionnaire des indicateurs : référence des 17 indicateurs attendus.
-- Le calcul des valeurs reste à une tâche ultérieure.
select * from {{ ref('indicator_dictionary') }}
