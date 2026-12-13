-- Effectif publié par groupe et par cohorte.
select
    group_id,
    cohort_start_date,
    cast(count(*) as bigint) as customer_count
from {{ ref('gold_customer_key') }}
group by group_id, cohort_start_date
