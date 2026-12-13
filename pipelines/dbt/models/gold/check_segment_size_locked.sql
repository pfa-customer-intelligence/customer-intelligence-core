-- Un groupe verrouillé ne change plus d'effectif : l'effectif figé et l'effectif
-- courant doivent coïncider. Toute ligne retournée bloque la publication.
select s.group_id
from {{ ref('gold_segment_size') }} as s
join {{ ref('gold_group_coverage') }} as c
  on s.group_id = c.group_id
 and s.cohort_start_date = c.cohort_start_date
where s.customer_count is distinct from c.locked_customer_count
