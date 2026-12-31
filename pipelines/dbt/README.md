# T08 — Modèle Gold

Le Gold est construit à partir de la zone de dépôt `staging` alimentée par l'import reproductible T06 (issue #6). Il n'existe aucun schéma `silver` supposé et aucune jointure entre sources.

## Principes

- Une table Gold par table importée : `gold_telco_customers`, `gold_kkbox_members`, `gold_kkbox_train`, `gold_kkbox_transactions`, `gold_kkbox_user_logs`, `gold_amex_statements`, `gold_amex_labels`, `gold_bank_customers`, `gold_bank_transactions`.
- Chaque vue ne lit que le **dernier lot publié** de sa source, filtré sur `_batch_pk` via `publish.v_published_batches` (journal T09) ; en mode candidat (`--vars candidate_batch_pk`), elle lit le seul lot candidat dans `ingestion.batches`. Aucune révision (`telco-r1`, `ttrs-654843a`, …) n'est écrite en dur : le `batch_id` vient du registre T06.
- La colonne `customer_key` est fournie par T01–T04 puis vérifiée et écrite par T06 au format `<source>:<identifiant>`. Le Gold **ne la recalcule pas** : deux sources portant le même identifiant restent deux clients distincts (DAT-01).
- Aucune valeur absente n'est remplacée par zéro : une colonne sans donnée reste `NULL`.
- Le calcul des indicateurs et la segmentation (groupes, cohortes) relèvent de tâches ultérieures, notamment T15 : ils ne sont pas dans ce modèle.

## Schémas

| Objet | Schéma | Contenu |
| --- | --- | --- |
| Vues `gold_*` | `gold` | Une vue par table importée du dernier lot |
| Dictionnaire `indicator_dictionary` | `reference` | 16 indicateurs, source unique de la liste |
| Vues intermédiaires `stg_*` | `staging_current` | Lot courant de chaque source |
| Sources | `staging`, `ingestion` | Zone de dépôt et registre T06 |

Le schéma `target.schema` de dbt ne sert que de valeur par défaut ; le macro `generate_schema_name` utilise les schémas configurés tels quels, sans préfixe.

## Index par client (KKBox, banque, AmEx)

Les vues Gold n'ont pas d'index : elles utilisent ceux des tables `staging`. Sur PostgreSQL, le macro `customer_index`, appelé après `stg_kkbox_transactions`, `stg_kkbox_user_logs`, `stg_bank_transactions` et `stg_amex_statements`, crée un index par client **limité au lot lu** (`where _batch_pk = N`), dès le contrôle du lot candidat, s'il manque.

- Un index sur toute la table a été essayé et écarté : les clés arrivent sans ordre, et l'insertion des journaux passait de 51 à 186 s.
- Seule une requête qui donne `_batch_pk` l'utilise ; la fiche client le fait.
- La table des membres n'en a pas besoin : l'import crée déjà un index unique par lot et `msno`.

Temps mesurés : [recette](../../infra/recette/resultats.md#publication-kkbox-kkbox-r1-t33).

## Contrats

- [`docs/contracts/ingestion-staging.md`](../../docs/contracts/ingestion-staging.md) : lot, `staging`, registre `ingestion`, clé `customer_key`.
- `pipelines/ingestion/contracts/*.yaml` : colonnes, types et clés par source.

## Lancer dbt

Avec PostgreSQL (cible modèle) :

```sh
python -m pip install -r pipelines/dbt/requirements.txt
export POSTGRES_USER=... POSTGRES_PASSWORD=... POSTGRES_DB=customer_intelligence
export DBT_TARGET=postgres
dbt build --project-dir pipelines/dbt --profiles-dir pipelines/dbt --no-partial-parse
```

Avec DuckDB (recette locale) :

```sh
DBT_TARGET=duckdb DBT_DUCKDB_PATH=target/dev.duckdb \
  dbt build --project-dir pipelines/dbt --profiles-dir pipelines/dbt --no-partial-parse
```

## Tests

```sh
python -m unittest pipelines.dbt.test_gold -v
```

Les tests DuckDB fabriquent un dépôt T06 synthétique (deux clients par source, une ligne d'un lot ancien, une colonne `NULL`) et vérifient trois critères : clés uniques et lot courant, même identifiant dans deux sources distinct, valeur absente laissée à `NULL`.

Pour la même vérification sur PostgreSQL avec un vrai import T06 depuis des Parquet synthétiques :

```sh
T08_POSTGRES_DSN="host=localhost port=5432 dbname=customer_intelligence user=... password=..." \
  python -m unittest pipelines.dbt.test_gold -v
```

Sans `T08_POSTGRES_DSN`, le test PostgreSQL est ignoré et aucun résultat PostgreSQL n'est revendiqué.

## Limites

- Le poste de correction ne dispose ni de PostgreSQL ni de Docker : la cible PostgreSQL est configurée et son test est fourni, mais il n'a pas pu être exécuté ici. Seul DuckDB a été vérifié.
- Le calcul de `value` des indicateurs n'est pas implémenté : le dictionnaire est une liste de référence, sans valeur fabriquée.
- Les vues Gold héritent des types des tables `staging` créées par T06 ; un changement de schéma entre deux lots est bloqué par T06, pas par dbt.
