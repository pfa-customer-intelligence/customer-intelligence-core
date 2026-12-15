-- Gold de kkbox_user_logs : le dernier lot importé, sans jointure entre sources.
-- Une valeur absente reste NULL : aucune imputation n'est appliquée ici.
select * from {{ ref('stg_kkbox_user_logs') }}
