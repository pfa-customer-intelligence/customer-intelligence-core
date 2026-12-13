-- Affectation client vers groupe, produite par T09.
-- Un client sans affectation n'est pas publié : la jointure du Gold est interne.
select
    gold_customer_id,
    group_id,
    cohort_start_date,
    locked_at
from {{ source('publish', 'customer_assignment') }}
