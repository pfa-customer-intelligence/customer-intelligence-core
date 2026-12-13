-- Clé client telle que DAT-01 la définit : `<source>:<identifiant>`.
-- Les sources ne sont jamais fusionnées : deux sources portant le même
-- identifiant restent deux clients distincts.
select source, customer_id
from {{ ref('stg_customers') }}
