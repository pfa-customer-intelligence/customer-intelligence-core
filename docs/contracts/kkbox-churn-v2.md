# Contrat T37 — Churn KKBox v2

Modèle publié pour `churn_probability` et `risk_value_segment` du lot `kkbox-r1` depuis T37. [La version 1](kkbox-churn-v1.md) reste disponible : code, contrat, rapport et modèle `kkbox-churn` du registre.

**Ce qui ne change pas** : labels `kkbox_churn_label_v1`, contexte d'expiration, horizon de 30 jours, motifs d'inéligibilité, colonnes de sortie et règle de décision. Voir le contrat v1.

**Ce qui change**

| Élément | v1 | v2 |
| --- | --- | --- |
| Variables | 4, [`kkbox_behavior_v1`](kkbox-feast-v1.md) | 36, [`kkbox_behavior_v2`](kkbox-feast-v2.md) |
| Modèle | XGBoost, 80 arbres de profondeur 3 | XGBoost, 35 arbres de profondeur 9 |
| Seuil | 0,2668 | 0,3612 |
| Colonnes `shap_<variable>` | 4 | 36 ; l'application garde les 10 plus fortes par abonné |

## Configuration figée

`models/churn/configs/kkbox_churn_v2.json` fixe variables, algorithme, réglages, nombre d'arbres, étapes et critère d'adoption. `evaluate` la relit et s'arrête si les étapes du code sont différentes.

## Étapes

Mois d'expiration. Apprentissage sur 4 mois.

| Étape | Apprentissage | Validation | Test |
| --- | --- | --- | --- |
| Développement | mars à juin 2016 | août 2016 | octobre 2016 |
| Test A | juin à septembre 2016 | novembre 2016 | janvier 2017 |
| Test B | juillet à octobre 2016 | décembre 2016 | février 2017 |

Un label sert à l'apprentissage s'il est connu avant le début de la validation, à la validation s'il est connu avant le début du test. Le seuil maximise F1 sur la validation de l'étape.

**Labels non observables.** Les expirations du moyen de paiement 39 du 01/02/2016 au 30/06/2016 sont retirées de l'apprentissage, pour v1 comme pour v2 : la source n'a presque plus ses transactions sur cette période.

## Manifeste

`model_metadata.json` a les champs de v1, plus `algorithm`, `params`, `rounds` et `adoption`. `score.py` lit la version des variables et l'algorithme dans ce fichier : un manifeste v1 garde son comportement. `package` refuse d'écrire un manifeste si v2 ne remplit pas le critère.

## Registre

v2 est enregistré sous le nom `kkbox-churn-v2`. Le [registre](model-lifecycle-v1.md) refuse de remplacer un champion par une version aux variables différentes : `kkbox-churn` garde donc v1 comme champion, et le retour à v1 se fait en republiant ses scores.

## Présence

Un abonné sans aucune ligne avant `prediction_at` n'a aucune variable et n'est pas scoré (`no_features`). Aucun cas au 01/04/2017.

[Résultats et limites](../../models/churn/reports/kkbox_churn_v2.md).
