# Contrat proposé T32 — Churn Telco v1

Le modèle estime la probabilité qu'un client Telco parte pendant le **trimestre observé**. Telco est un jeu fictif d'IBM (`data_origin = synthetic`) : aucun chiffre ne vaut pour de vrais clients. Code : `models/churn/telco_train.py` et `models/churn/telco_score.py`.

## Entrée

`telco_clean` (T01), une ligne par client. L'entraînement s'arrête si le fichier n'a pas 7 043 clients distincts, 45 colonnes et 1 869 départs, ou si un identifiant contient `SYNTH` (générateur des tests). `--test-data` lève ce contrôle pour les tests et l'inscrit dans le manifeste.

| Élément | Définition |
| --- | --- |
| Cible | `Churn` : 1 = départ dans le trimestre. Vaut 0 pour les 454 clients arrivés dans le trimestre (T01) |
| Horizon | `trimestre observé`. Ce n'est pas la règle KKBox des 30 jours après expiration |
| Variables | `telco_churn_features_v1` : les 27 variables de `survival_features_v2` et `Tenure in Months`, soit 28 |
| Exclusions | Identifiants, localisation, fuites (`Satisfaction Score`, `Customer Status`, `Churn Reason`, `Churn Category`, `Churn Score`, `CLTV`), cumuls et `Offer` (voir le [contrat survie](survival-v2.md)) |

## Protocole

- Partitions de la survie T12 : 60/20/20, stratifiées sur `Churn`, graine 42.
- Imputation, standardisation et encodage ajustés sur l'apprentissage seul.
- Régression logistique de référence et XGBoost, avec les paramètres de T11.
- Seuil de chaque modèle : F1 maximal sur la validation, puis figé (`telco_churn_decision_v1` et empreinte SHA-256).
- Validation croisée à 5 plis sur apprentissage + validation, pour mesurer la stabilité seulement.
- Test utilisé une seule fois. Il ne change ni modèle ni seuil.

Métriques : ROC-AUC, PR-AUC, précision, rappel, F1, Brier, matrice de confusion, calibration, intervalle à 95 % de l'écart entre les deux modèles, SHAP avec contrôle de la marge. Résultats : [telco_churn_v1.md](../../models/churn/reports/telco_churn_v1.md).

Sorties hors du dépôt : `model.ubj`, `preprocessor.joblib`, `model_metadata.json` (empreintes des données, du modèle et du préprocesseur, SHA Git), `evaluation.json`, `report.md`, `tracking.db` et `artifacts/`.

## Score

`telco_score.py` vérifie les deux empreintes avant de charger le modèle, puis écrit une ligne par client.

| Colonne | Sens |
| --- | --- |
| `customer_key` | `telco:<Customer ID>` |
| `prediction_at` | Date du calcul, donnée par `--as-of`. Telco ne porte aucune date : ce n'est pas une date d'observation |
| `probability` | Probabilité de départ, nulle si non calculable |
| `risk_class`, `threshold`, `decision_version`, `decision_fingerprint` | Classe selon le seuil figé, et sa traçabilité |
| `eligibility_reason` | `already_churned` (`Churn = 1`) ou `no_features` ; nul si le score existe |
| `horizon`, `feature_version`, `model_version`, `model_sha256`, `data_origin` | Traçabilité |
| `shap_<variable>`, `shap_base_log_odds` | Contributions en log-cotes, sommées par variable d'origine |

La CLV et le croisement risque / valeur utilisent la même date.

## Limites

- Données fictives d'un seul trimestre, en Californie. Aucune validation temporelle.
- Pas de date de départ annoncée.
- Un client resté a une probabilité estimée sur le même trimestre : c'est un classement du risque, pas une prévision vérifiée du trimestre suivant.
- Les scores des clients de l'apprentissage sont optimistes. Seule la partition test mesure la performance.
