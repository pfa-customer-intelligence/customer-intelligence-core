-- Clé client Gold : `<couverture>:<clé Silver>`.
-- La couverture nomme la révision de la source, pour qu'une clé ne corresponde
-- jamais à deux extractions différentes du même client.
-- Un client sans affectation T09 n'est pas publié : la jointure est interne.
with coverage as (
    select * from (values
        ('telco', 'telco-r1'),
        ('kkbox', 'kkbox-r1'),
        ('amex', 'amex-r1'),
        ('bank', 'ttrs-654843a')
    ) as t(source, coverage_start_date)
)

select
    c.coverage_start_date || ':' || k.customer_id as gold_customer_id,
    k.customer_id,
    k.source,
    a.group_id,
    a.cohort_start_date,
    a.locked_at
from {{ ref('silver_customer_key') }} as k
join coverage as c on c.source = k.source
join {{ ref('stg_customer_assignment') }} as a
  on right(a.gold_customer_id, length(k.customer_id) + 1) = ':' || k.customer_id
