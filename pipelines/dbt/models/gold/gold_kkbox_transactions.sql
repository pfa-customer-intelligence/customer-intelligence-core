-- Gold de kkbox_transactions : le dernier lot importé, sans jointure entre sources.
-- Une valeur absente reste NULL : aucune imputation n'est appliquée ici.
select * from {{ ref('stg_kkbox_transactions') }}
