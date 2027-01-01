# Contrat T38 : défaut de paiement AmEx v2

Le modèle prédit un **défaut de paiement**, jamais un churn. Ce contrat complète le [contrat v1](amex-default-v1.md), qui reste valable : même source, même clé, même date de référence, même label `amex_default_label_v1` et même découpage (graine 42).

Code : `models/default/history.py` (variables) et `models/default/model_v2.py` (modèle). Réglages : [`amex_default_v2.json`](../../models/default/configs/amex_default_v2.json). Mesures : [rapport v2](../../models/default/reports/amex_default_v2.md).

## Variables `amex_default_features_v2`

v1 lit le dernier relevé. v2 lit tous les relevés du client, de 1 à 13. Aucun label et aucun autre client n'entrent dans le calcul.

| Suffixe | Calcul sur les relevés du client |
| --- | --- |
| `_last` | valeur du dernier relevé, identique à v1 |
| `_first` | valeur du premier relevé |
| `_mean`, `_std`, `_min`, `_max` | moyenne, écart type (n − 1), minimum, maximum des valeurs présentes |
| `_last_minus_mean` | dernière valeur moins moyenne |
| `_last_minus_first` | dernière valeur moins première |
| `_distinct` | nombre de valeurs différentes, pour les 11 variables catégorielles |

| Variable d'historique | Calcul |
| --- | --- |
| `n_statements` | nombre de relevés |
| `days_covered` | jours entre le premier et le dernier relevé |
| `mean_days_between` | écart moyen entre deux relevés, en jours |
| `last_days_between` | jours entre les deux derniers relevés |

Les 177 variables numériques ont 8 mesures, les 11 catégorielles en ont 2 : avec les 4 variables d'historique, 1 442 variables en `float32`.

**Valeurs absentes.** Une valeur absente du dernier ou du premier relevé reste absente, même si un autre relevé la contient. Aucune imputation : les arbres lisent les valeurs absentes. Un client avec un seul relevé n'a ni écart type, ni évolution, ni écart entre relevés.

**Catégorielles.** Codes entiers appris sur la partition d'apprentissage. Une valeur inconnue de l'apprentissage devient absente.

**Sens des variables.** Les noms d'origine (`P_2`, `D_39`…) sont anonymes. L'application traduit la mesure, par exemple « P_2, moyenne des relevés », jamais la variable.

## Familles

Les jeux sont emboîtés, pour mesurer l'apport de chaque ajout : dernier relevé (les 189 variables de v1), puis moyennes et extrêmes, puis évolutions, avec les catégorielles et les durées.

## Modèle

| Élément | Règle |
| --- | --- |
| Algorithme | moyenne des log-cotes d'un modèle XGBoost et d'un modèle LightGBM |
| Choix | validation croisée à 3 plis dans la partition d'apprentissage seulement |
| Validation | arrêt anticipé final et seuil (F1 maximal) |
| Test | mesuré une seule fois, avec la configuration enregistrée dans Git |
| Seuil | 0,4064, décision `amex_default_decision_v1` |
| Explications | TreeSHAP en log-cotes : moyenne des contributions des deux modèles, dont la somme reconstitue la marge |

`package` refuse un modèle non adopté. `score` refuse un modèle dont l'empreinte ne correspond pas au manifeste, et s'arrête si les contributions SHAP ne reconstituent pas la marge à 0,001 près.

## Fichier de scores

Une ligne par client : `customer_key`, `prediction_at`, `model_version`, `data_origin`, `feature_version`, `threshold`, `decision_version`, `decision_fingerprint`, `probability`, `risk_class`, `shap_base_log_odds` et `shap_top`.

`shap_top` est un objet JSON : les 10 contributions les plus fortes en valeur absolue, de la plus forte à la plus faible. Leur somme n'est donc pas la marge complète. `app.model_metrics` lit cette colonne ; les fichiers avec une colonne `shap_*` par variable restent acceptés.

Les scores couvrent les 458 913 clients, y compris ceux de l'apprentissage et de la validation. Seule la partition de test mesure la qualité.

## Registre et surveillance

v2 est enregistré sous le nom `amex-default-v2`. Le [registre](model-lifecycle-v1.md) refuse de remplacer un champion par une version aux variables différentes. L'artefact référencé est `model.ubj` ; `model.txt` (LightGBM) et le manifeste sont dans le même run.

La surveillance choisit la liste des variables selon le `feature_version` du lot : v1 par défaut, v2 pour `amex_default_features_v2` ([contrat](monitoring-v1.md)).

## Retour à v1

Republier le fichier de scores v1 avec `app.model_metrics`, puis lancer `app.dashboard_read --source amex`.
