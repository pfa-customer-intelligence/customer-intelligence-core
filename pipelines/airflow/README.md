# T09 — Ordonnancement des traitements

Le DAG `customer_intelligence_pipeline` traite un lot `(source, batch_id)` : import, transformations, contrôles et publication. Il tient les deux critères de la fiche :

- **un échec bloquant empêche une publication incohérente** : le Gold publié ne montre que des lots contrôlés ; un lot dont un contrôle échoue n'est jamais publié, et le Gold garde le lot précédent ;
- **une reprise retrouve un état valide** : chaque étape est idempotente ; rejouer un run ou une étape ne change ni le journal ni le Gold.

## Lot candidat et lot publié

- Les vues `gold.*` lisent `publish.v_published_batches` : pour chaque source, le **dernier lot publié**. Importer un lot ne change donc pas le Gold.
- Le **lot candidat** est le lot du run, et lui seul (son `batch_pk` T06). dbt le construit avec `--vars '{"candidate_batch_pk": N}'` dans des schémas à part : `staging_current_candidate`, `gold_candidate`, `reference_candidate`.
- La macro dbt `current_batches()` choisit les lots lus par les modèles staging : `publish.v_published_batches` par défaut, ou le seul lot `N` de `ingestion.batches` (statut `succeeded`) en mode candidat.
- `publish.published_batch (source, batch_id, batch_pk, published_at)`, clé primaire `(source, batch_id)`, est le journal des publications ; `pipelines/airflow/schema.sql` le crée (script idempotent).

## Étapes

L'ordre est strict : `import >> transform >> check >> publish`. Chaque étape ne touche que les modèles de la source du run (`stg_<source>_*`, `gold_<source>_*`) et le dictionnaire des indicateurs.

| Tâche | Rôle |
| --- | --- |
| `import` | `run_import` de T06 (`MinioStore`) ; `loaded` ou `skipped_duplicate` ; pousse le `batch_pk` du lot en XCom |
| `transform` | `dbt seed` puis `dbt run` du lot candidat |
| `check` | `dbt test` du lot candidat et des tables de dépôt de la source ; un seul échec arrête le run |
| `publish` | `schema.sql`, `dbt seed` et `dbt run` du Gold publié, puis, dans une transaction, inscription `(source, batch_id, batch_pk, now())` avec `ON CONFLICT DO NOTHING` : le Gold bascule au COMMIT |

Si le Copilot est activé (schéma `copilot` présent), `publish` recrée ensuite ses vues : dbt les supprime en recréant le Gold.

`(source, batch_id)` est relu dans `ingestion.batches` pour le `batch_pk` du lot : si T06 renvoie un lot jumeau (mêmes fichiers sous un autre identifiant), c'est ce lot réel qui est inscrit.

## Paramètres du DAG

- `source` : `telco`, `kkbox`, `amex` ou `bank`. Obligatoire.
- `batch_id` : identifiant du lot déposé par T05. Obligatoire.

Un paramètre manquant fait échouer la tâche avec un message clair. dbt est lancé sur PostgreSQL (profil `postgres`), par l'exécutable désigné par `DBT_BIN`.

## Procédure de reprise

1. Lire la tâche en échec et son journal dans Airflow.
   - `import` : refus T06 (`ImportBlocked`, `ImportConflict`) ; voir `ingestion.v_errors`.
   - `check` : le test dbt en échec est nommé dans le journal ; le lot candidat reste consultable dans `gold_candidate`.
2. Corriger la cause : redéposer un lot corrigé sous un **nouveau** `batch_id`, ou rétablir le service indisponible.
3. Relancer : `Clear` de la tâche en échec dans Airflow, ou nouveau run avec les mêmes paramètres :

```sh
airflow dags trigger customer_intelligence_pipeline --conf '{"source": "bank", "batch_id": "bank-r2"}'
```

Rejouer un run déjà publié ne change rien : l'import revient `skipped_duplicate` et la publication est ignorée. Rejouer un ancien lot après un lot refusé contrôle cet ancien lot, pas le dernier importé. `max_active_runs=1` empêche deux runs simultanés.

## Installation

dbt-core 1.12.8 demande protobuf 6, et Airflow 2.10.5 exige protobuf < 5 : dbt tourne donc dans un environnement séparé.

```sh
python3.12 -m venv .venv/airflow
.venv/airflow/bin/pip install apache-airflow==2.10.5 \
  --constraint https://raw.githubusercontent.com/apache/airflow/constraints-2.10.5/constraints-3.12.txt
.venv/airflow/bin/pip install -r pipelines/airflow/requirements.txt

python3.12 -m venv .venv/dbt
.venv/dbt/bin/pip install -r pipelines/dbt/requirements.txt -r pipelines/ingestion/requirements.txt

export DBT_BIN="$PWD/.venv/dbt/bin/dbt"
```

PostgreSQL : `POSTGRES_*` dans `.env`, comme pour T06.

## Tests

Huit tests sur PostgreSQL 16.4, avec de vrais lots synthétiques importés par T06 (`LocalStore`) : chargement du DAG et ordre des quatre tâches, publication d'un lot valide, rejeu sans effet, lot refusé par `check` jamais publié, paramètre manquant, rejeu d'un ancien lot après un lot refusé, et un run complet par Airflow (`dag.test()`). Ils ne sont jamais ignorés : sans `T09_POSTGRES_DSN` ou `DBT_BIN`, ils échouent. Chaque test crée puis supprime sa propre base.

```sh
docker run -d --name t09-pg -e POSTGRES_PASSWORD=<mot de passe> -p 127.0.0.1:55432:5432 postgres:16.4
T09_POSTGRES_DSN="host=127.0.0.1 port=55432 user=postgres password=<mot de passe> dbname=postgres" \
DBT_BIN="$PWD/.venv/dbt/bin/dbt" \
  .venv/airflow/bin/python -m unittest pipelines.airflow.test_publication -v
docker rm -f t09-pg
```

## Limites

- Le DAG ne lance pas le rejeu Kafka de T07, qui reste une chaîne séparée.
- Un lot publié n'est pas dépublié : revenir à un lot antérieur demande de le republier sous un nouvel identifiant.
