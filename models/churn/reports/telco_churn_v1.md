# T32 — Churn Telco v1

Généré par `models/churn/telco_train.py` ([contrat](../../../docs/contracts/telco-churn-v1.md)). Telco est un jeu **fictif** (`data_origin = synthetic`) : ces chiffres ne valent pas pour de vrais clients.

## Données et protocole

- Export T01 : 7043 clients, SHA-256 `c2b4f7acccabf3aa88f9dc25e1d66748255302c341e079efb54598767033cf1c`.
- Code `5056cba307d9bb65a4948a94473b48d74ab5bd7b`, run MLflow `fcfc0a6f80224468b3241c2217defd63`, modèle `e0f3ab2366c3fa3e33ca0cf1af6486599fc3565438269abcbb6303a7bee2759c`.
- 28 variables `telco_churn_features_v1` : `survival_features_v2` (sans `Offer`) et `Tenure in Months`.
- Seuil choisi sur la validation (F1 maximal), puis figé. Test utilisé une fois.

| Partition | Clients | Départs | Part |
| --- | ---: | ---: | ---: |
| train | 4225 | 1121 | 26,5 % |
| validation | 1409 | 374 | 26,5 % |
| test | 1409 | 374 | 26,5 % |

## Validation

| Métrique | Régression logistique | XGBoost |
| --- | ---: | ---: |
| ROC-AUC | 0,8728 | 0,8786 |
| PR-AUC (précision moyenne) | 0,7095 | 0,7251 |
| PR-AUC (trapèzes) | 0,7088 | 0,7245 |
| Précision | 0,6810 | 0,6068 |
| Rappel | 0,6791 | 0,7674 |
| F1 | 0,6801 | 0,6777 |
| Brier | 0,1245 | 0,1216 |
| Seuil | 0,4700 | 0,3564 |

## Test

| Métrique | Régression logistique | XGBoost |
| --- | ---: | ---: |
| ROC-AUC | 0,8719 | 0,8803 |
| PR-AUC (précision moyenne) | 0,7302 | 0,7460 |
| PR-AUC (trapèzes) | 0,7296 | 0,7457 |
| Précision | 0,6605 | 0,6082 |
| Rappel | 0,6711 | 0,7513 |
| F1 | 0,6658 | 0,6722 |
| Brier | 0,1225 | 0,1195 |
| Seuil | 0,4700 | 0,3564 |

Écart XGBoost moins référence sur le test, intervalle à 95 % (1000 rééchantillonnages appariés) : ROC-AUC [0,0010 ; 0,0164], PR-AUC [-0,0084 ; 0,0396].

**Les deux modèles sont presque à égalité.** XGBoost gagne 0,008 de ROC-AUC, un écart faible dont l'intervalle exclut à peine 0. L'écart de PR-AUC n'est pas distinguable de 0. Au seuil choisi, XGBoost trouve plus de départs (rappel 0,75 contre 0,67) mais se trompe plus souvent (précision 0,61 contre 0,66). La régression logistique reste une alternative valable et plus simple. XGBoost est publié parce que le protocole de T11 le prévoyait, pas parce qu'il domine.

### Matrices de confusion (test)

| Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |
| --- | ---: | ---: | ---: | ---: |
| Régression logistique | 906 | 129 | 123 | 251 |
| XGBoost | 854 | 181 | 93 | 281 |

### Calibration (test, 5 intervalles)

| Modèle | Probabilité moyenne prédite | Départs observés |
| --- | ---: | ---: |
| Régression logistique | 0,054 | 0,071 |
| Régression logistique | 0,297 | 0,245 |
| Régression logistique | 0,506 | 0,429 |
| Régression logistique | 0,700 | 0,686 |
| Régression logistique | 0,856 | 0,878 |
| XGBoost | 0,067 | 0,055 |
| XGBoost | 0,288 | 0,269 |
| XGBoost | 0,499 | 0,480 |
| XGBoost | 0,693 | 0,721 |
| XGBoost | 0,850 | 0,979 |

## Stabilité (5 plis, apprentissage + validation, 5634 clients)

| Métrique | Régression logistique | XGBoost |
| --- | ---: | ---: |
| ROC-AUC | 0,8791 ± 0,0047 | 0,8847 ± 0,0050 |
| PR-AUC | 0,7344 ± 0,0124 | 0,7410 ± 0,0082 |
| Brier | 0,1192 ± 0,0023 | 0,1185 ± 0,0014 |

## SHAP (XGBoost, test)

Les contributions reconstituent la marge sur 1409 clients (écart maximal 1.6e-06). Elles décrivent le modèle, pas une cause de départ.

| Variable | Contribution absolue moyenne (log-cotes) |
| --- | ---: |
| `Contract` | 0,8289 |
| `Tenure in Months` | 0,4954 |
| `Dependents` | 0,3682 |
| `Monthly Charge` | 0,2267 |
| `Age` | 0,1726 |
| `Payment Method` | 0,1492 |
| `Paperless Billing` | 0,1226 |
| `Internet Type` | 0,1214 |
| `Avg Monthly GB Download` | 0,1074 |
| `Population` | 0,0835 |
| `Streaming Music` | 0,0670 |
| `Premium Tech Support` | 0,0498 |

## Rôle de l'ancienneté

`Offer` est exclue : ses catégories découpent l'ancienneté en tranches (voir le [rapport de survie](../../survival/reports/telco_survival_v1.md)). Pour le churn, l'ancienneté est une variable autorisée (`Tenure in Months`), connue au moment du score. Elle est donc utilisée directement, sans passer par `Offer`.

## Limites

- Données fictives : aucun résultat sur données observées.
- Un seul trimestre : découpage aléatoire, sans validation temporelle.
- L'horizon est le trimestre observé. Le modèle n'annonce pas de date de départ.
- Les scores publiés couvrent aussi les clients de l'apprentissage : ils y sont optimistes. Seule la partition test mesure la performance.
