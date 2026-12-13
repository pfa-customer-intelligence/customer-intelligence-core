-- Orphelins : une clé Gold désignée par T09 qui ne correspond à aucun client
-- d'aucune source. Aucune ligne n'est autorisée.
--
-- La clé Gold est `<couverture>:<clé Silver>`, où la clé Silver suit DAT-01
-- (`<source>:<identifiant>`). Le rattachement vérifie donc que la clé Silver
-- termine la clé Gold, sans découpage de chaîne dépendant du dialecte.
select a.gold_customer_id
from {{ ref('stg_customer_assignment') }} as a
anti join {{ ref('silver_customer_key') }} as s
  on right(a.gold_customer_id, length(s.customer_id) + 1) = ':' || s.customer_id
