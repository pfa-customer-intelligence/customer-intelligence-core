# T14 — Rapport d'évaluation du défaut de paiement AmEx v1

> Généré par `models/default/train.py`. Contrat T14 **proposé**, à valider dans `docs/contracts/`.

## Cadrage

- **Cible** : `défaut de paiement dans les 120 jours suivant le dernier relevé (pas un churn)`.
- **Source** : export Silver AmEx T03 (`source = amex`), sans jointure avec une autre source et sans utilisation du churn.
- **Origine des données** : `observed` ; **version du modèle** : `97d6ff57618440a98ed5f57606d7b2f5` ; **révision du code** : `ff6eb5727d4e752cf4fe2252ef478264f83c8257`.
- **Empreinte du jeu client** : `351e9f512af067a9806d796da773a4bbbf75005465bc8d7bb1cd8d77998d5aef`.
- **Variables** : 188 variables du dernier relevé (177 numériques, 11 catégorielles) + `n_statements`, soit 189 variables du modèle ; aucune variable d'identifiant, de date, de source ou de cible.
- **Arrêt anticipé XGBoost** : itération retenue `299` sur `300` estimateurs configurés ; le Booster est tronqué à `best_iteration + 1` arbres pour l'évaluation, SHAP et le scoring.
- **Découpage** : stratifié par client, 60% entraînement / 20% validation / 20% test, graine 42. La validation temporelle est impossible : tous les derniers relevés sont en mars 2018 et aucune cohorte antérieure de labels n'est disponible.
- **Déséquilibre** : prévalence réelle conservée, aucun rééquilibrage ni échantillonnage ; le seuil est choisi sur la validation (F1 maximal) puis figé ; le test n'est utilisé qu'une fois.

## Effectifs par partition

| Partition | Clients | Défauts | Prévalence |
| :--- | ---: | ---: | ---: |
| train | 275347 | 71296 | 25.89 % |
| validation | 91783 | 23766 | 25.89 % |
| test | 91783 | 23766 | 25.89 % |

## Métriques

### Validation

| Métrique | Référence logistique | XGBoost |
| :--- | ---: | ---: |
| PR-AUC (average precision) | 0.883471 | 0.890606 |
| PR-AUC (aire précision-rappel) | 0.883447 | 0.890603 |
| ROC-AUC | 0.955572 | 0.958462 |
| Seuil de décision | 0.346925 | 0.386907 |
| Précision | 0.754710 | 0.764355 |
| Rappel | 0.866364 | 0.867079 |
| F1 | 0.806692 | 0.812483 |
| Balanced accuracy | 0.883988 | 0.886838 |
| Brier | 0.073081 | 0.070583 |
| Part de positifs prédits | 0.297245 | 0.293736 |

### Test

| Métrique | Référence logistique | XGBoost |
| :--- | ---: | ---: |
| PR-AUC (average precision) | 0.887932 | 0.894839 |
| PR-AUC (aire précision-rappel) | 0.887908 | 0.894836 |
| ROC-AUC | 0.957750 | 0.960146 |
| Seuil de décision | 0.346925 | 0.386907 |
| Précision | 0.759132 | 0.764972 |
| Rappel | 0.866616 | 0.868552 |
| F1 | 0.809321 | 0.813478 |
| Balanced accuracy | 0.885269 | 0.887655 |
| Brier | 0.071494 | 0.069349 |
| Part de positifs prédits | 0.295599 | 0.293998 |

## Matrices de confusion (test)

| Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |
| :--- | ---: | ---: | ---: | ---: |
| reference_logistique | 61482 | 6535 | 3170 | 20596 |
| xgboost | 61675 | 6342 | 3124 | 20642 |

## Calibration (test, probabilités moyennes par intervalle)

**reference_logistique** (10 intervalles demandés, non vides affichés) :

| Probabilité moyenne prédite | Fraction observée de défauts |
| ---: | ---: |
| 0.0189 | 0.0135 |
| 0.1446 | 0.1618 |
| 0.2475 | 0.2675 |
| 0.3491 | 0.3887 |
| 0.4497 | 0.4783 |
| 0.5507 | 0.5756 |
| 0.6519 | 0.6645 |
| 0.7521 | 0.7545 |
| 0.8520 | 0.8313 |
| 0.9673 | 0.9552 |

**xgboost** (10 intervalles demandés, non vides affichés) :

| Probabilité moyenne prédite | Fraction observée de défauts |
| ---: | ---: |
| 0.0144 | 0.0134 |
| 0.1462 | 0.1498 |
| 0.2484 | 0.2442 |
| 0.3502 | 0.3624 |
| 0.4495 | 0.4583 |
| 0.5498 | 0.5302 |
| 0.6516 | 0.6505 |
| 0.7520 | 0.7513 |
| 0.8528 | 0.8596 |
| 0.9617 | 0.9657 |

## Explications SHAP (XGBoost, test)

- Valeur de base moyenne (log-odds) : `-1.0755`.
- Contrôle de reconstruction de la marge : 91783 lignes, écart absolu maximal `9.06e-06`, conforme = `True`.

| Variable transformée | Contribution absolue moyenne (log-odds) | Contribution signée moyenne |
| :--- | ---: | ---: |
| `P_2` | 1.17866 | -0.49915 |
| `B_1` | 0.25323 | -0.04725 |
| `B_4` | 0.19191 | -0.09174 |
| `B_9` | 0.15321 | -0.02745 |
| `B_3` | 0.14984 | -0.05967 |
| `S_3` | 0.14608 | -0.04442 |
| `D_45` | 0.14022 | -0.04790 |
| `D_48` | 0.13243 | -0.03554 |
| `D_39` | 0.12904 | 0.00147 |
| `R_1` | 0.11954 | -0.02564 |
| `B_5` | 0.11755 | -0.00923 |
| `D_43` | 0.11664 | -0.03021 |
| `D_46` | 0.11007 | -0.02865 |
| `D_112` | 0.10577 | -0.01943 |
| `B_7` | 0.10326 | -0.06202 |
| `D_41` | 0.09158 | -0.01163 |
| `D_47` | 0.08731 | -0.02928 |
| `D_51` | 0.08509 | -0.03650 |
| `B_2` | 0.08261 | -0.01910 |
| `D_44` | 0.07513 | -0.02689 |

## Limites

- **Pas de validation temporelle** : tous les derniers relevés sont en mars 2018 ; le split stratifié par client mesure la performance sur cette cohorte, pas sur une période future.
- **Défaut, pas churn** : la cible est le défaut de paiement à 120 jours ; aucune conclusion de churn n'est tirée.
- **Historiques courts** : 72 879 clients ont moins de 13 relevés et leur taux de défaut est plus élevé (40,3 % contre 23,2 %) ; `n_statements` est fourni mais aucune correction d'échantillonnage n'est appliquée.
- **Valeurs manquantes** : 13 colonnes dépassent 95 % de manquants ; l'imputation médiane ou constante est ajustée sur l'entraînement et ne fabrique pas de mesure métier.
- **Modèle simple** : la v1 utilise le dernier relevé et le nombre de relevés ; les agrégats d'historique plus riches sont une amélioration ultérieure, pas une information cachée.
- **Explications** : SHAP décrit les contributions du modèle sur cette cohorte, sans interprétation causale ; les variables AmEx sont anonymisées.
