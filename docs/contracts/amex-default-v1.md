# Contrat T14 — Défaut de paiement AmEx v1

Contrat **proposé**, à valider par l'équipe. Le modèle de défaut AmEx consomme l'export Silver T03 de la source `amex` et prédit un **défaut de paiement**, jamais un churn. Code : `models/default/` (constantes dans `models/default/contract.py`).

> T38 ajoute une [version 2](amex-default-v2.md), calculée sur tous les relevés du client. Le contrat v1 reste valable pour les scores et modèles v1.

## Périmètre et clé

| Élément | Règle |
| --- | --- |
| Source | `amex` seule (`SOURCE`), aucune jointure avec une autre source |
| Unité | un client |
| Clé | `customer_key = amex:<customer_ID>` (`KEY_PREFIX = "amex:"`) |
| Date de référence | `prediction_at` = date du dernier relevé `S_2` du client |

## Cible `amex_default_label_v1`

`target = 1` si le client fait **défaut de paiement dans les 120 jours suivant son dernier relevé** (`TARGET_HORIZON_DAYS = 120`), 0 sinon. Ce n'est **pas un churn** : aucune conclusion de churn n'est tirée de ce modèle.

Les labels viennent de `labels.parquet` (colonnes exactement `source`, `customer_ID`, `target`). La prévalence réelle est conservée, sans rééquilibrage ni échantillonnage.

## Variables `amex_default_features_v1`

| Élément | Règle |
| --- | --- |
| Variables | les 188 variables du dernier relevé (`FEATURES`, dans l'ordre du schéma T03) + `n_statements`, soit 189 variables (`MODEL_FEATURES`) |
| `n_statements` | nombre de relevés du client |
| Catégorielles | `D_63`, `D_64`, `D_66`, `D_68`, `B_30`, `B_38`, `D_114`, `D_116`, `D_117`, `D_120`, `D_126` (`CATEGORICAL_FEATURES`) ; les autres sont numériques |
| Colonnes exclues des features | `customer_ID`, `S_2`, `source`, `is_synthetic`, `target`, `partition` |
| Encodage | numériques : médiane ajustée sur l'entraînement puis standardisation pour la référence ; catégorielles : modalité manquante explicite + one-hot ajusté sur l'entraînement |

Le jeu client porte les colonnes `customer_key`, `prediction_at`, `n_statements`, `partition`, `target` et les 188 variables (`DATASET_COLUMNS`). Il est construit par lecture par lots de `statements.parquet` (dernier relevé + comptage), sans charger les 5,5 M de relevés d'un coup.

## Partitions

| Élément | Règle |
| --- | --- |
| Découpage | stratifié **par client** : `train` 60 %, `validation` 20 %, `test` 20 % (`SPLIT_FRACTIONS`), graine 42 (`SEED`) |
| Validation temporelle | **impossible** avec cet export : tous les derniers relevés sont en mars 2018 et aucune cohorte antérieure de labels n'existe ; le split est aléatoire stratifié, pas temporel |
| Test | réservé, utilisé une seule fois pour le rapport ; il ne change ni modèle ni seuil |

## Modèles et évaluation

| Élément | Règle |
| --- | --- |
| Modèles | référence `reference_logistique` et candidat `xgboost` (arrêt anticipé sur la validation ; le Booster est tronqué à `best_iteration + 1` arbres pour l'évaluation, SHAP et le scoring) |
| Métriques | PR-AUC, ROC-AUC, précision, rappel, F1, balanced accuracy, Brier, matrice de confusion, calibration |
| Explications | TreeSHAP XGBoost en log-odds sur le test ; contrôle de reconstruction de la marge ; contributions locales dans le scoring |

## Décision `amex_default_decision_v1`

Le seuil est choisi sur la **validation** pour maximiser F1 (seuil le plus élevé à égalité), puis figé. La configuration porte la version `amex_default_decision_v1` et une empreinte SHA-256.

## Versions

| Objet | Version |
| --- | --- |
| Variables | `amex_default_features_v1` |
| Label | `amex_default_label_v1` |
| Décision | `amex_default_decision_v1` |

## Entrée Silver T03 attendue

Export hors dépôt ; les empreintes sont vérifiées avant lecture (`EXPECTED_SILVER`).

| Fichier | SHA-256 | Octets | Lignes | Colonnes |
| --- | --- | ---: | ---: | ---: |
| `statements.parquet` | `3c4947f76fc7f723e3388a763dab66440fb704c0ac4474f4dc3af255efb1bc36` | 4 553 423 921 | 5 531 451 | 192 |
| `labels.parquet` | `4c2181320ae4fc6bee34f4de260b3af9bfb9e1a5157dcc58297e085136e82b8e` | 15 754 181 | 458 913 | 3 |

## Ce qui reste à valider

Le contrat lui-même, par l'équipe (voir `models/default/README.md`).
