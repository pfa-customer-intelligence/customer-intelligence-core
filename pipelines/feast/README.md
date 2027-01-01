# T10 — Variables Feast

Le premier contrat couvre le comportement KKBox et produit une extraction Parquet par client et par instant de prédiction. Apprentissage et scoring par lot utilisent la même vue Feast hors ligne. L’instant de disponibilité du snapshot est le timestamp Feast.

[Contrat de données et de scoring v1](../../docs/contracts/kkbox-feast-v1.md)

## Variables v1

| Nom | Fenêtre et calcul |
| --- | --- |
| `transaction_count_30d` | Nombre de transactions présentes sur les 30 jours UTC entiers précédant le jour du scoring |
| `paid_amount_30d` | Somme de `actual_amount_paid` sur cette fenêtre, dans l’unité de la source |
| `listening_days_30d` | Nombre de jours avec un journal visible dans la fenêtre |
| `listening_seconds_30d` | Somme de `total_secs` sur la fenêtre |

## Contrat temporel

Un seul format d’instant : **UTC, à la microseconde** (précision PostgreSQL). Une valeur plus fine est refusée, pas tronquée. Un snapshot porte `observed_through` (fin exclusive de l’observation), `available_at` (instant où il était connu), `batch_id`, `feature_version` et, depuis Gold, `observation_end` et `published_at`. Un snapshot est utilisable si `observed_through <= available_at <= prediction_at`.

La **fraîcheur** est une politique explicite et configurable (`pipelines/feast/contract.py`), à valider par l’équipe :

- fraîcheur d’observation : `prediction_at - observed_through <= max_snapshot_age` (défaut `P1D`) ;
- fraîcheur de publication : `available_at - observed_through <= max_observation_lag` (défaut `P2D`) et, pour Gold, `published_at - observation_end <= publish_lag_tolerance` (défaut `P30D`).

Une demande sans variable disponible garde sa ligne, variables nulles, avec le motif dans `unavailable_reason` (`customer_not_in_batch` pour un client absent du lot Gold lu). Une variable à 0 signifie un client présent dans le lot sans activité dans la fenêtre ; `availability_basis` indique l’origine de la datation (`publication`, `replay` ou `snapshot`).

## Reproduire

Avec Python 3.12, depuis la racine. Les fichiers Parquet (clés clients) restent hors du dépôt.

```sh
python -m pip install -r pipelines/feast/requirements.txt
python -m unittest pipelines.feast.test_extract -v
```

Jeu synthétique minimal (demandes, snapshots, labels) pour la recette complète Feast → T11 :

```sh
python -m pipelines.feast.make_fixture --output ../data/churn --customers 60 --seed 42
python -m pipelines.feast.extract --requests ../data/churn/requests.parquet --snapshots ../data/churn/snapshots.parquet --output ../data/churn/extraction.parquet --max-snapshot-age P60D
```

Extraction depuis Gold (PostgreSQL + journal T09, variables `POSTGRES_*` de [T08](../dbt/README.md)) :

```sh
POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_USER=postgres POSTGRES_PASSWORD=... POSTGRES_DB=customer_intelligence \
  python -m pipelines.feast.extract --gold --requests ../data/churn/requests.parquet --output ../data/churn/extraction-gold.parquet
```

Rejeu historique pour l’apprentissage et le test sur 2015-2017 (dernier lot publié, `available_at = observed_through`, voir le [contrat](../../docs/contracts/kkbox-feast-v1.md#rejeu-historique)) :

```sh
POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_USER=postgres POSTGRES_PASSWORD=... POSTGRES_DB=customer_intelligence \
  python -m pipelines.feast.extract --gold --availability replay --requests ../data/churn/requests.parquet --output ../data/churn/extraction-replay.parquet
```

Options de fraîcheur : `--max-snapshot-age P1D` et `--freshness-config ../data/churn/freshness.json` (voir `contract.DEFAULT_FRESHNESS_POLICY`).

### PostgreSQL réel

Les tests Gold utilisent une base jetable par test (`T10_POSTGRES_DSN`) :

```sh
docker run -d --name t10-pg -e POSTGRES_PASSWORD=${POSTGRES_PASSWORD} -p 127.0.0.1:55432:5432 postgres:16.4
T10_POSTGRES_DSN="host=127.0.0.1 port=55432 user=postgres password=${POSTGRES_PASSWORD} dbname=postgres" \
  python -m unittest pipelines.feast.test_gold -v
docker rm -f t10-pg
```

## Adaptateur Gold

`read_gold` relit `publish.published_batch` (T09) pour choisir, par demande, le lot `kkbox` le plus récemment publié **avant** `prediction_at` (mode `publication`, par défaut) ou le dernier lot inscrit (mode `replay`), puis calcule les variables sur `staging.kkbox_transactions` / `staging.kkbox_user_logs` de ce lot. En mode `publication`, publier un lot plus récent ne change donc pas une demande historique. Il rend aussi les demandes dont le client est absent du lot. Les vues `gold.gold_kkbox_*` restent le dernier lot publié (contrat T08 inchangé).

## Historique complet sans PostgreSQL (T33)

`duckdb_snapshots.py` calcule les mêmes variables sur les Parquet de l'historique KKBox, avec une mémoire limitée ; `extract.py --snapshots` lit sa sortie. Un test compare ce calcul à `gold.py` sur PostgreSQL. Commandes : [README du churn](../../models/churn/README.md#chemin-réel-données-observées).

## Variables v2 (T37)

`kkbox_v2.py` calcule `kkbox_behavior_v2` avec DuckDB : les 4 variables de v1, l'abonnement en cours, l'historique, l'ancienneté, l'écoute sur 7, 30 et 90 jours et le canal d'inscription. [Contrat v2](../../docs/contracts/kkbox-feast-v2.md). La vue v1 ne change pas.

```sh
D=../data/kkbox
python -m pipelines.feast.kkbox_v2 --requests $D/demandes.parquet --transactions $D/clean/transactions_clean.parquet --members $D/clean/members_clean.parquet --user-logs $D/journaux --batch-id kkbox-historique --output $D/variables-v2.parquet
python -m unittest pipelines.feast.test_kkbox_v2 -v
```

Traiter un mois d'expiration à la fois : environ 40 secondes et 3,4 Go de mémoire pour 800 000 demandes.

## Reste à valider

Le raccordement au Gold partagé et les bornes de fraîcheur, avec l'équipe. Les cohortes KKBox sont fixées par T33. Telco ne fournit pas d'historique prédictif daté comparable.
