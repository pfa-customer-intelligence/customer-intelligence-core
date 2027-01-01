# T11 — Modèle de churn KKBox

**Version publiée : [v2](#version-2-t37)** ([résultats](reports/kkbox_churn_v2.md), [contrat](../../docs/contracts/kkbox-churn-v2.md)). Les sections suivantes décrivent v1, toujours disponible.

Le modèle v1 est entraîné sur l'historique réel de Kaggle (T33) : [résultats](reports/kkbox_churn_v1.md). Il compare une régression logistique à XGBoost et conserve les scores, leurs explications et les expériences MLflow hors du dépôt.

[Contrat des labels, du contexte, des partitions et du scoring v1](../../docs/contracts/kkbox-churn-v1.md) · [Contrat des variables T10](../../docs/contracts/kkbox-feast-v1.md)

## Contrat et partitions

- Entrée variables : sortie de `pipelines.feast.extract` (T10), contrat `kkbox_behavior_v1`, avec la clé source, la date de référence, le lot Gold, les instants (`observed_through`, `available_at`, `published_at`, `observation_end`), `availability_basis` (`publication`, `replay`, `snapshot` ou nulle) et `unavailable_reason`.
- Entrée labels séparée, Parquet avec `customer_key`, `prediction_at`, `expires_at`, `label_known_at`, `is_churn`. Les dates portent un fuseau. La cible vaut 1 si l’abonnement n’a pas été renouvelé dans les 30 jours suivant l’expiration, selon la définition KKBox. La date de prédiction précède ou coïncide avec l’expiration. Tous les labels attendent la fin de la fenêtre de 30 jours.
- Les dates de transition sont explicites. Les données d’entraînement sont antérieures à la validation, qui est antérieure au test final. Les labels qui ne sont pas connus à temps pour l’étape suivante sont écartés et comptés ; les demandes sans variable sont ventilées par `unavailable_reason`, et `model_metadata.json` compte les lignes retenues par `availability_basis`. Les transformations (imputation, standardisation) sont ajustées sur l’apprentissage. Le seuil de chaque modèle maximise F1 sur la validation, puis reste fixe sur le test ; c’est une décision distincte du modèle (`kkbox_churn_decision_v1` + empreinte SHA-256).
- Le rapport contient ROC-AUC, PR-AUC, une validation croisée à 5 plis par membre (sans le test), précision, rappel, prévalence, matrice de confusion et calibration (Brier et valeurs par intervalle), tailles de cohortes, équilibre des classes et exclusions par partition.
- Le score exige un **contexte d’expiration** (`customer_key`, `prediction_at`, `expires_at`). Une demande est éligible si elle a des variables exploitables **et** une expiration dans l’horizon (30 jours après la prédiction ou le jour même). Sinon `probability`, `risk_class` et les SHAP restent nuls, avec un motif dans `eligibility_reason` (`no_features`, `no_expiration_context`, `expiration_outside_horizon`). Jamais un zéro artificiel.
- Le contexte est joint aux variables par `(customer_key, prediction_at)`. Le scoring refuse toute ligne `availability_basis = replay` : le scoring courant reste en mode `publication` (contrat T10).
- Chaque ligne de score porte : date de prédiction, date d’expiration, horizon effectif (jours), instants des variables, lot Gold, métadonnées T10 (`availability_basis`, `unavailable_reason`, `published_at`, `observation_end`), version du modèle, version des variables, origine des données (`observed`/`synthetic`), seuil, version et empreinte de la décision.
- TreeSHAP fournit des contributions locales en log-cotes et une valeur de base ; le scoring vérifie que les contributions locales reconstituent la marge du modèle. Les moyennes absolues par variable sont rapportées sur le test.

## Préparer les labels

Le script `labels.py` recalcule les labels par cohorte d’expiration (règle officielle KKBox, fenêtre de 30 jours) et rapporte la couverture. L’expiration ciblée est la dernière expiration connue la veille (`prediction_at`) ; un renouvellement est une transaction non annulée datée après `prediction_at` et au plus tard 30 jours après l’expiration, vers une expiration plus lointaine (voir le contrat). Les labels ne sont connus que si les transactions couvrent la fin de la fenêtre ; sinon `label_known_at = NaT` et `is_churn` manquant.

```sh
python -m models.churn.labels --transactions ../data/churn/transactions_clean.parquet --train-labels ../data/churn/train_clean.parquet --target-month 2017-03 --coverage-through 2017-04-30 --output ../data/churn/labels-recomputed.parquet --report ../data/churn/labels-report.json
```

Avec `--only-known`, seules les lignes `label_known_at` renseigné sont écrites. `--train-labels` ne sert que de contrôle (`agreement_with_train`), jamais d’entrée.

## Chemin réel (données observées)

1. `data_prep/kkbox/prepare_full.py` prépare l'historique complet (transactions 2015-01 à 2017-03, journaux d'écoute par mois).
2. `cohorts.py` calcule les labels connus, **un mois d'expiration à la fois**, et les demandes de variables. Un seul appel sur plusieurs mois ne garderait que la dernière expiration de chaque membre, donc trop de départs dans les premiers mois.
3. `pipelines.feast.duckdb_snapshots` calcule les variables avec DuckDB, à l'identique de `gold.py` en rejeu, puis `extract.py --snapshots` les sert. Les journaux ne passent pas dans PostgreSQL. Traiter un mois à la fois limite la mémoire.
4. `train.py --data-origin observed`.
5. `amount_reference.py` : référence simple, taux de départ par tranche de `paid_amount_30d`. Point de comparaison seulement, ajouté après lecture du test.
6. `cohorts.py --scoring-at` écrit les demandes et le contexte des abonnés à une date, puis `score.py`.

```sh
D=../data/kkbox
python -m models.churn.cohorts --transactions $D/clean/transactions_clean.parquet --target-month 2016-07 --target-month 2016-08 --target-month 2016-09 --target-month 2016-10 --target-month 2016-12 --target-month 2017-02 --coverage-through 2017-03-31 --control 2017-02 $D/clean/train_clean.parquet --control 2017-03 $D/clean/train_v2_clean.parquet --output-dir $D/cohortes
python -m pipelines.feast.duckdb_snapshots --requests $D/cohortes/requests.parquet --transactions $D/clean/transactions_clean.parquet --user-logs $D/clean/user_logs --batch-id kkbox-historique --output $D/snapshots.parquet
python -m pipelines.feast.extract --snapshots $D/snapshots.parquet --requests $D/cohortes/requests.parquet --output $D/extraction.parquet
python -m models.churn.train --features $D/extraction.parquet --labels $D/cohortes/labels.parquet --validation-start 2016-11-30T00:00:00Z --test-start 2017-01-31T00:00:00Z --evaluation-at 2017-03-31T00:00:00Z --data-origin observed --code-revision "$(git rev-parse HEAD)" --output-dir $D/churn-01
python -m models.churn.amount_reference --features $D/extraction.parquet --labels $D/cohortes/labels.parquet --model-dir $D/churn-01 --code-revision "$(git rev-parse HEAD)" --output $D/reference-tranches.json
python -m models.churn.cohorts --transactions $D/clean/transactions_clean.parquet --scoring-at 2017-04-01 --output-dir $D/score
```

## Version 2 (T37)

`kkbox_v2.py` : 36 variables, trois étapes dans le temps, XGBoost ou LightGBM. Un fichier par mois d'expiration, de 2016-03 à 2017-02, avec clés, label et variables v2 joints sur `customer_key, prediction_at`.

```sh
D=../data/kkbox; V2="python -m models.churn.kkbox_v2"
# 1. Par mois : labels, puis variables v2, puis jointure dans $D/mois/<mois>.parquet
python -m models.churn.cohorts --transactions $D/clean/transactions_clean.parquet --target-month 2016-03 --coverage-through 2017-03-31 --output-dir $D/cohortes/2016-03
python -m pipelines.feast.kkbox_v2 --requests $D/cohortes/2016-03/requests.parquet --transactions $D/clean/transactions_clean.parquet --members $D/clean/members_clean.parquet --user-logs $D/journaux --batch-id kkbox-historique --output $D/variables-2016-03.parquet
# 2. Développement : chaque variable seule, réglages, retrait des familles
$V2 single --months $D/mois --output $D/single.json
$V2 search --algorithm xgboost --sample 0.3 --months $D/mois --output $D/recherche-xgboost.json
$V2 ablation --months $D/mois --output $D/ablation.json
# 3. Conditions du score : 0 à 30 jours avant l'expiration
python -m models.churn.cohorts --transactions $D/clean/transactions_clean.parquet --usage-at 2016-10-01 --output-dir $D/usage
$V2 usage --usage-file $D/usage/usage.parquet --months $D/mois --output $D/usage.json
# 4. Tests, une seule fois, avec la configuration figée ; puis manifeste si v2 est adopté
$V2 evaluate --stage test_a --months $D/mois --output $D/test_a --code-revision "$(git rev-parse HEAD)"
$V2 evaluate --stage test_b --months $D/mois --output $D/test_b --code-revision "$(git rev-parse HEAD)"
$V2 package --test-a $D/test_a --test-b $D/test_b
# 5. Scores : même commande qu'en v1, avec les variables v2
python -m models.churn.score --features $D/score/variables-v2.parquet --context $D/score/context.parquet --model-dir $D/test_b --output $D/score/churn-v2.parquet
# 6. Après la publication des scores et des segments : valeurs du tableau de bord (7 min 24 mesurées)
cd app/backend && python -m app.dashboard_read --source kkbox
```

Sans l'étape 6, le tableau de bord KKBox ne s'affiche pas : il relit tous les journaux d'écoute à chaque ouverture.

`search` et `single` lisent les étapes dans le code ; `ablation`, `usage` et `evaluate` lisent la [configuration figée](configs/kkbox_churn_v2.json).

Tests : `python -m pytest models/churn/test_kkbox_v2.py models/churn/test_score_v2.py pipelines/feast/test_kkbox_v2.py`.

## Exécuter

Avec Python 3.12, depuis la racine. Les dates ci-dessous illustrent uniquement la recette synthétique (générée par T10, `pipelines/feast/make_fixture.py`).

```sh
python -m pip install -r models/churn/requirements.txt
python -m unittest models.churn.test_churn -v

# 1. Fixture synthétique et extraction Feast (T10), hors dépôt.
python -m pipelines.feast.make_fixture --output ../data/churn --customers 60 --seed 42
python -m pipelines.feast.extract --snapshots ../data/churn/snapshots.parquet --requests ../data/churn/requests.parquet --output ../data/churn/extraction.parquet

# 2. Contexte d'expiration pour le scoring (fourni par l'appelant).
python -c "import pandas as pd; d='../data/churn/'; l=pd.read_parquet(d+'labels.parquet'); l[['customer_key','prediction_at','expires_at']].to_parquet(d+'context.parquet', index=False)"

# 3. Entraînement + MLflow (SHA Git complet).
python -m models.churn.train --features ../data/churn/extraction.parquet --labels ../data/churn/labels.parquet --validation-start 2017-03-20T00:00:00Z --test-start 2017-05-20T00:00:00Z --evaluation-at 2017-07-30T00:00:00Z --data-origin synthetic --code-revision "$(git rev-parse HEAD)" --output-dir ../data/churn/experience-01

# 4. Scoring traçable.
python -m models.churn.score --features ../data/churn/extraction.parquet --context ../data/churn/context.parquet --model-dir ../data/churn/experience-01 --output ../data/churn/scores.parquet --report ../data/churn/scoring-report.json
```

La commande d’entraînement écrit `model.ubj`, `model_metadata.json`, `evaluation.json`, `tracking.db` (MLflow SQLite) et `artifacts/`. Le manifeste référence les empreintes des entrées et du modèle ; le scoring vérifie l’empreinte avant chargement.

## Limites

- L'export T02 seul (fichiers `_v2`) ne suffit pas : ses journaux couvrent mars 2017 seulement. D'où l'historique complet.
- `train` et `train_v2` servent de contrôle, jamais d'entrée. Les labels de mars 2017 restent inconnus : il faudrait des transactions jusqu'à fin avril.
- Les données s'arrêtent au 31/03/2017 : le score publié porte sur le 01/04/2017, pas sur aujourd'hui.

## Telco

Modèle à part (T32), sur l'export T01 fictif : `telco_train.py` et `telco_score.py`, [contrat](../../docs/contracts/telco-churn-v1.md), [résultats](reports/telco_churn_v1.md). `telco.py` reste l'examen préalable des limites : un seul trimestre, donc pas de validation temporelle.

```sh
python -m models.churn.telco_train --help
python -m models.churn.telco_score --help
python -m unittest models.churn.test_telco_churn -v
```
