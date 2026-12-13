-- Valeurs d'indicateurs par groupe.
-- `value` reste NULL tant que le calcul n'est pas livré : une valeur absente
-- reste absente, elle n'est jamais remplacée par zéro (retour de phase 1).
select
    g.group_id,
    d.indicator_id,
    d.title as name,
    d.note,
    cast(null as numeric) as value
from {{ ref('gold_customer_key') }} as g
cross join {{ ref('indicator_dictionary') }} as d
