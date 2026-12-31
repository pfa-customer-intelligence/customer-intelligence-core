{{ config(post_hook="{{ customer_index('amex', 'amex_statements') }}") }}
-- amex_statements : une ligne du dernier lot réussi de amex.
-- Le lot courant vient du registre T06 ; aucune révision n'est écrite en dur.
-- customer_key est déjà au format <source>:<identifiant> : ne pas le recalculer.
select s.*, b.batch_id
from {{ source('staging', 'amex_statements') }} as s
join {{ current_batches() }} as b
  on b.source = 'amex'
 and s._batch_pk = b.batch_pk
