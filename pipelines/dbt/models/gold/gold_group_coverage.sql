-- Effectif figé d'un groupe verrouillé. Un groupe verrouillé ne change plus
-- d'effectif : le contrôle `check_segment_size_locked` compare cette valeur à
-- l'effectif courant.
select
    group_id,
    cohort_start_date,
    locked_at,
    cast(count(*) as bigint) as locked_customer_count
from {{ ref('gold_customer_key') }}
group by group_id, cohort_start_date, locked_at
