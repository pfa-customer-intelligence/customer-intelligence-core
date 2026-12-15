# T11 — Premier modèle de churn KKBox

Cette version exécute le protocole sur des données de recette synthétiques. Elle compare une régression logistique à XGBoost et conserve les scores, leurs explications et les expériences MLflow hors du dépôt.

## Contrat et partitions

- Entrée variables T10, contrat `kkbox_behavior_v1`, avec la clé source, la date de référence, le lot Gold et les instants (`observed_through`, `available_at`).
- Entrée labels séparée, Parquet avec `customer_key`, `prediction_at`, `expires_at`, `label_known_at`, `is_churn`. Les dates portent un fuseau. La cible vaut 1 si l’abonnement n’a pas été renouvelé dans les 30 jours suivant l’expiration, selon la définition KKBox. La date de prédiction précède ou coïncide avec l’expiration. Tous les labels attendent la fin de la fenêtre de 30 jours.
- Les dates de transition sont explicites. Les données d’entraînement sont antérieures à la validation, qui est antérieure au test final. Les labels qui ne sont pas connus à temps pour l’étape suivante sont écartés et comptés. Les transformations (imputation, standardisation) sont ajustées sur l’apprentissage. Le seuil de chaque modèle maximise F1 sur la validation, puis reste fixe sur le test ; c’est une décision distincte du modèle (`kkbox_churn_decision_v1` + empreinte SHA-256).
- Le rapport contient PR-AUC, précision, rappel, prévalence, matrice de confusion et calibration (Brier et valeurs par intervalle), tailles de cohortes, équilibre des classes et exclusions par partition.
- Le score exige un **contexte d’expiration** (`customer_key`, `prediction_at`, `expires_at`). Une demande est éligible si elle a des variables exploitables **et** une expiration dans l’horizon (30 jours après la prédiction ou le jour même). Sinon `probability`, `risk_class` et les SHAP restent nuls, avec un motif dans `eligibility_reason` (`no_features`, `no_expiration_context`, `expiration_outside_horizon`). Jamais un zéro artificiel.
- Chaque ligne de score porte : date de prédiction, date d’expiration, horizon effectif (jours), instants des variables, lot Gold, version du modèle, version des variables, origine des données (`observed`/`synthetic`), seuil, version et empreinte de la décision.
- TreeSHAP fournit des contributions locales en log-cotes et une valeur de base ; le scoring vérifie que les contributions locales reconstituent la marge du modèle. Les moyennes absolues par variable sont rapportées sur le test.

## Préparer les labels

Le script `labels.py` recalcule les labels par cohorte d’expiration (règle officielle KKBox, fenêtre de 30 jours) et rapporte la couverture. Les labels ne sont connus que si les transactions couvrent la fin de la fenêtre ; sinon `label_known_at = NaT` et `is_churn` manquant.

```sh
python -m models.churn.labels --transactions ../data/churn/transactions_clean.parquet --train-labels ../data/churn/train_clean.parquet --target-month 2017-03 --coverage-through 2017-04-30 --output ../data/churn/labels-recomputed.parquet --report ../data/churn/labels-report.json
```

Avec `--only-known`, seules les lignes `label_known_at` renseigné sont écrites. `--train-labels` ne sert que de contrôle (`agreement_with_train`), jamais d’entrée.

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

- **Labels réels** : l’export T02 ne couvre `transactions_v2` que jusqu’au 2017-03-31 (`LABEL_CUTOFF` non fixée) ; les expirations de mars ne sont connues que fin avril. `train_v2` (`is_churn`) n’est donc pas provablement connu au 1er mars 2017. Raccorder le producteur de labels réels et mesurer la couverture avant de publier des métriques KKBox.
- `gold.gold_kkbox_train` contient `is_churn` mais ne documente ni la date de référence de chaque cohorte, ni la date de connaissance des labels, ni une partition finale hors période : à valider avec T02/T08.
- **Dépendance T10** : cette branche suppose le contrat T10 non fusionné (`kkbox_behavior_v1`, colonnes `observed_through`/`available_at`/`unavailable_reason`). PR empilé sur `t10-feast-features`.
- **Telco** (première chaîne du cahier des charges) : évalué séparément par `models/churn/telco.py` (`telco_assessment`). Export unique trimestriel : pas de partition chronologique honnête, pas de date de référence par client, `Satisfaction Score` (enquête de fin de trimestre) en risque de fuite, `Churn = 0` pour 454 clients arrivés dans le trimestre. Aucune métrique Telco revendiquée.
