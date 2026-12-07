# T04 — Proposition de contrat Silver TTRS

Version proposée `bank-ttrs-0.1`. Le groupe valide la compatibilité avec le contrat commun de phase 1 avant l'intégration par T05. Les types sont exprimés dans la notation SQL de DuckDB.

## bank_transactions.parquet

Une ligne par opération de la révision TTRS. Les opérations sont ordonnées par date, puis par numéro de ligne dans le fichier source.

| Champ | Type | Origine et règle |
| --- | --- | --- |
| `source` | VARCHAR | Valeur `bank`. |
| `data_origin` | VARCHAR | Valeur `observed`. |
| `is_simulated` | BOOLEAN | Valeur `false` pour les opérations observées conservées dans Silver. |
| `transaction_id` | VARCHAR | Identifiant technique unique `ttrs:<sha256 du .csv.gz>:<source_row_number>`. Stable pour cette révision et indépendant du tri. |
| `source_row_number` | BIGINT | Numéro d'enregistrement à partir de 1, hors en-tête, dans l'ordre du CSV. |
| `customer_id` | VARCHAR | `bank:ttrs:<party_rk>`, clé étrangère vers `bank_customers.customer_id`. |
| `transaction_date` | DATE | `transaction_dttm` au format ISO, précision au jour. |
| `amount_raw` | BIGINT | Valeur entière de `transaction_amt` telle que diffusée. Les six zéros observés sont conservés. |
| `currency` | VARCHAR nullable | Valeur NULL. La documentation publique ne précise ni devise ni unité de `transaction_amt`. |
| `account_type_code` | SMALLINT | Code de `financial_account_type_cd`, valeurs 1 et 2. |
| `transaction_type_code` | SMALLINT | Code de `transaction_type_desc`, valeurs 1 à 4. |
| `merchant_type_code` | SMALLINT | Code de `merchant_type`. |
| `merchant_group_code` | INTEGER | Code de `merchant_group_rk`. Les valeurs 0 sont conservées comme code source. |
| `merchant_category_code` | SMALLINT | Code de `category`, valeurs 1 à 37 dans ce fichier. |

## bank_customers.parquet

Une ligne par identifiant client présent dans les opérations.

| Champ | Type | Origine et règle |
| --- | --- | --- |
| `source` | VARCHAR | Valeur `bank`. |
| `customer_id` | VARCHAR | Clé primaire `bank:ttrs:<party_rk>`. |
| `source_customer_id` | BIGINT | Identifiant entier anonymisé `party_rk`, unique pour cette source. |

## Contrôles et usages

- `currency` est le seul champ nullable des exports. L'en-tête, les formats entiers, les types, le domaine des codes et la couverture de cette révision sont contrôlés. Les schémas Parquet sont comparés à la présente proposition après relecture, puis chaque opération est comparée, par numéro de ligne source, à la table DuckDB intermédiaire chargée depuis l'archive (et non au CSV relu).
- Les clés de transaction et de client sont uniques. Les opérations se rattachent à la table des clients TTRS via `customer_id`. Les identifiants des autres sources appartiennent à leur propre périmètre.
- Le numéro de ligne est attribué avant le tri. Deux lignes dont les huit valeurs métier sont identiques sont conservées et comptées. Les champs observables ne permettent pas de distinguer répétitions métier et opérations distinctes ayant les mêmes valeurs.
- Pour T15, les variables disponibles incluent la récence, le nombre d'opérations, les jours actifs et la diversité des catégories. Les agrégats en devise et les comparaisons de valeur monétaire restent suspendus à la confirmation de l'unité.
- Pour T07, la date métier conserve une précision au jour. Le rejeu pourra reprendre `transaction_id` comme base stable et documenter son heure technique ainsi que le statut rejoué de l'événement.
