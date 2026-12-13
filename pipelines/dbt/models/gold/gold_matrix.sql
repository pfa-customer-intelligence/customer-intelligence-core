-- Matrice des indicateurs attendus : une ligne par couple (grain, indicateur).
-- Le dictionnaire est la source unique de la liste, donc un indicateur déclaré
-- apparaît même si sa valeur n'est pas encore calculée.
select distinct grain, indicator_id
from {{ ref('indicator_dictionary') }}
