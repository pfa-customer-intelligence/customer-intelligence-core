{{ config(post_hook="{{ customer_index('bank', 'bank_transactions') }}") }}
-- bank_transactions : une ligne du dernier lot réussi de bank.
-- Le lot courant vient du registre T06 ; aucune révision n'est écrite en dur.
-- customer_key est déjà au format <source>:<identifiant> : ne pas le recalculer.
select s.*, b.batch_id
from {{ source('staging', 'bank_transactions') }} as s
join {{ current_batches() }} as b
  on b.source = 'bank'
 and s._batch_pk = b.batch_pk
