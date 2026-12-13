-- Clients de chaque source Silver, sans jointure entre sources.
-- Chaque clé respecte déjà DAT-01 (`<source>:<identifiant>`) : le préfixe de la
-- source est posé par le producteur, T01 à T04, et n'est donc pas ajouté ici.
with telco as (
    select 'telco' as source, cast(customer_key as varchar) as customer_id
    from {{ source('silver', 'telco_clean') }}
),
kkbox as (
    select 'kkbox' as source, cast(members_key as varchar) as customer_id
    from {{ source('silver', 'kkbox_members_clean') }}
),
amex as (
    select 'amex' as source, cast(customer_id as varchar) as customer_id
    from {{ source('silver', 'amex_labels') }}
),
bank as (
    select 'bank' as source, cast(customer_id as varchar) as customer_id
    from {{ source('silver', 'bank_customers') }}
)

select * from telco
union all
select * from kkbox
union all
select * from amex
union all
select * from bank
