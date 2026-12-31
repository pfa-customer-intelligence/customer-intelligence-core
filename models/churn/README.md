# T11 — Premier modèle de churn KKBox

Cette version exécute le protocole sur des données de recette synthétiques. Elle compare une régression logistique à XGBoost et conserve les scores, leurs explications et les expériences MLflow hors du dépôt.

[Contrat des labels, du contexte, des partitions et du scoring v1](../../docs/contracts/kkbox-churn-v1.md) · [Contrat des variables T10](../../docs/contracts/kkbox-feast-v1.md)

## Contrat et partitions

- Entrée variables : sortie de `pipelines.feast.extract` (T10), contrat `kkbox_behavior_v1`, avec la clé source, la date de référence, le lot Gold, les instants (`observed_through`, `available_at`, `published_at`, `observation_end`), `availability_basis` (`publication`, `replay`, `snapshot` ou nulle) et `unavailable_reason`.
- Entrée labels séparée, Parquet avec `customer_key`, `prediction_at`, `expires_at`, `label_known_at`, `is_churn`. Les dates portent un fuseau. La cible vaut 1 si l’abonnement n’a pas été renouvelé dans les 30 jours suivant l’expiration, selon la définition KKBox. La date de prédiction précède ou coïncide avec l’expiration. Tous les labels attendent la fin de la fenêtre de 30 jours.
- Les dates de transition sont explicites. Les données d’entraînement sont antérieures à la validation, qui est antérieure au test final. Les labels qui ne sont pas connus à temps pour l’étape suivante sont écartés et comptés ; les demandes sans variable sont ventilées par `unavailable_reason`, et `model_metadata.json` compte les lignes retenues par `availability_basis`. Les transformations (imputation, standardisation) sont ajustées sur l’apprentissage. Le seuil de chaque modèle maximise F1 sur la validation, puis reste fixe sur le test ; c’est une décision distincte du modèle (`kkbox_churn_decision_v1` + empreinte SHA-256).
- Le rapport contient PR-AUC, précision, rappel, prévalence, matrice de confusion et calibration (Brier et valeurs par intervalle), tailles de cohortes, équilibre des classes et exclusions par partition.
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

1. `labels.py` calcule les labels connus (`--only-known`) depuis les transactions T02.
2. Les demandes sont les couples `(customer_key, prediction_at)` de ces labels.
3. L’extraction Gold en rejeu historique sert ces demandes (le mode `publication` ne sert aucune demande de 2017, voir le contrat T10).
4. L’entraînement s’exécute avec `--data-origin observed`.

```sh
python -m models.churn.labels --transactions ../data/churn/transactions_clean.parquet --target-month 2017-02 --only-known --output ../data/churn/labels-observed.parquet --report ../data/churn/labels-observed-report.json
python -c "import pandas as pd; d='../data/churn/'; pd.read_parquet(d+'labels-observed.parquet')[['customer_key','prediction_at']].to_parquet(d+'requests-observed.parquet', index=False)"
POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_USER=postgres POSTGRES_PASSWORD=... POSTGRES_DB=customer_intelligence \
  python -m pipelines.feast.extract --gold --availability replay --requests ../data/churn/requests-observed.parquet --output ../data/churn/extraction-observed.parquet
python -m models.churn.train --features ../data/churn/extraction-observed.parquet --labels ../data/churn/labels-observed.parquet --validation-start ... --test-start ... --evaluation-at ... --data-origin observed --code-revision "$(git rev-parse HEAD)" --output-dir ../data/churn/experience-observed
```

Le scoring d’un modèle ainsi entraîné se fait sur une extraction en mode `publication`.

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

## Recette en attente

- **Labels réels et journaux d’écoute** : l’export T02 (`*_v2`) couvre les transactions du 2015-01-01 au 2017-03-31 et les journaux d’écoute du 2017-03-01 au 2017-03-31 seulement (`LABEL_CUTOFF` non fixée). Un label n’est connu que si `expires_at + 30 jours <= 2017-03-31`, soit une expiration au plus tard le 2017-03-01 ; la date de prédiction (veille) tombe donc au plus tard le 2017-02-28 et la fenêtre de 30 jours des variables en janvier-février 2017, où l’export ne contient aucun journal d’écoute. `listening_days_30d` et `listening_seconds_30d` vaudraient alors 0 (client présent dans le lot) au lieu d’une absence de donnée : le modèle apprendrait une inactivité fictive. La recette réelle attend l’import par T02 des fichiers KKBox d’origine (`transactions.csv`, `user_logs.csv`, `train.csv`).
- `gold.gold_kkbox_train` contient `is_churn` mais ne documente ni la date de référence de chaque cohorte, ni la date de connaissance des labels, ni une partition finale hors période : à valider avec T02/T08.

## Telco

Modèle à part (T32), sur l'export T01 fictif : `telco_train.py` et `telco_score.py`, [contrat](../../docs/contracts/telco-churn-v1.md), [résultats](reports/telco_churn_v1.md). `telco.py` reste l'examen préalable des limites : un seul trimestre, donc pas de validation temporelle.

```sh
python -m models.churn.telco_train --help
python -m models.churn.telco_score --help
python -m unittest models.churn.test_telco_churn -v
```
