-- telco_customers : une ligne du dernier lot réussi de telco.
-- Le lot courant vient du registre T06 ; aucune révision n'est écrite en dur.
-- customer_key est déjà au format <source>:<identifiant> : ne pas le recalculer.
select s.*, b.batch_id
from {{ source('staging', 'telco_customers') }} as s
join {{ source('ingestion', 'v_current_batches') }} as b
  on b.source = 'telco'
 and s._batch_pk = b.batch_pk
