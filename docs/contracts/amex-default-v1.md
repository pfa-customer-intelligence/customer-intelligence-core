# Contrat proposé T14 — Défaut AmEx v1

Le modèle de défaut AmEx traite **le défaut de paiement** de la source American Express
(`target` de T03 : défaut dans les **120 jours** suivant le dernier relevé). Ce n'est **ni
un churn, ni une décision réelle de crédit** ; le score produit est un **score
expérimental de défaut AmEx**, séparé des scores de churn, de survie et de valeur. Code :
`models/default/`.

## Entrées

| Entrée | Source | Contrôle |
| --- | --- | --- |
| Relevés | `statements.parquet` T03 ou vue Gold `gold_amex_statements` | `source = 'amex'`, `customer_ID` non vide, `S_2` DATE, clé `(customer_ID, S_2)` unique, `is_synthetic = false` pour la remise réelle |
| Labels | `labels.parquet` T03 ou vue Gold `gold_amex_labels` | `source = 'amex'`, `customer_ID` unique, `target ∈ {0, 1}`, chaque client a un relevé |
| Manifeste | `manifest.json` T03 | SHA-256 des deux Parquet, lignes, prévalence `target` si présents |

La clé client est **`amex:<customer_ID>`**. La jointure entre relevés et labels est
**strictement AmEx** : `source = 'amex'` des deux côtés, `customer_ID` de part et d'autre.
Aucun identifiant n'est utilisé comme variable ; les identifiants d'autres sources ne
peuvent pas entrer dans le jeu.

### Définition de la cible et disponibilité

- **Cible** : `target = 1` si le client fait défaut de paiement dans les **120 jours**
  suivant la date de son **dernier relevé** (`S_2` maximale de sa cohorte complète), 0
  sinon. Taux documenté par T03 : 25,89 % (118 828 / 458 913 clients) sur la remise réelle.
- **Fenêtre de performance de la source** : relevés de **2017-03-01 à 2018-03-31** ;
  tous les derniers relevés documentés sont en **mars 2018**, donc la fenêtre de défaut de
  120 jours court de mars à juillet 2018.
- **Disponibilité des labels** : un label n'est défini qu'au dernier relevé de sa cohorte ;
  il n'est **pas rattaché** à un relevé intermédiaire. À la date de référence `as_of`,
  seuls les clients dont le dernier relevé de la cohorte est `≤ as_of` et coïncide avec leur
  dernier relevé connu à `as_of` reçoivent leur label (`statement_date ==
  label_statement_date`). Un client dont le dernier relevé de la cohorte est postérieur à
  `as_of` est compté `labels_outside_cohort_at_as_of` et reste sans label à cette date.
- **Généralisation temporelle** : tous les derniers relevés étant en mars 2018, une
  validation hors période est impossible sur cette remise. Le découpage est **aléatoire,
  stratifié sur la cible et par client** (graine 42, 60/20/20). Le test final est réservé
  au rapport ; il ne change ni modèle ni seuil.

## Variables (`amex_statements_v0`)

Extraction DuckDB (`features.py`) : une ligne par client, uniquement les relevés
**datés au plus tard à `as_of`**. Le dernier relevé de chaque client fournit ses valeurs
(`arg_max_null(col, S_2)` : une valeur nulle au dernier relevé reste nulle). Les relevés
postérieurs à `as_of` sont exclus (`statements_future`) ; un client qui n'a que des
relevés postérieurs n'a pas de ligne (`customers_future_only`).

| Colonne | Sens |
| --- | --- |
| `source` | `'amex'` |
| `customer_key` | `amex:<customer_ID>` |
| `statement_date` | Date du dernier relevé ≤ `as_of` |
| `as_of` | Date de référence |
| `feature_version` | `amex_statements_v0` |
| `statement_count` | Nombre de relevés ≤ `as_of` (historiques courts : 15,9 % des clients ont moins de 13 relevés dans T03) |
| `<variable>_last` | Valeur de la variable au dernier relevé (`p_2_last`, `b_1_last`, `d_39_last` puis les autres variables numériques `B_*`, `D_*`, `P_*`, `R_*`, `S_*`) |

Le jeu d'entraînement (`dataset.py`, `amex_default_dataset_v1`) ajoute : `label_statement_date`
(date du dernier relevé de la cohorte), `target` (nul si non rattaché), `dataset_version`,
`in_reference_cohort`. Les colonnes texte catégorielles restent dans la source et hors
des variables du modèle v0 (`excluded_text_columns`). Les 13 colonnes à plus de 95 % de
NULL restent des variables (pas de suppression), imputées par la médiane d'entraînement.

## Prétraitement et partitions

- Imputation médiane et standardisation **ajustées sur `train` seulement**, puis appliquées
  à `validation` et `test` (médianes, moyenne et écart-type enregistrés dans le manifeste).
- Partitions **par client** (une ligne par client) : `train` 60 %, `validation` 20 %,
  `test` 20 %, stratifiées sur `target`, graine 42. Chaque partition garde les deux classes.
- Seuil de décision choisi sur la **validation** (F1 maximal), puis figé ; décision
  versionnée `amex_default_decision_v1` avec empreinte SHA-256. Objectif et seuil sont
  dans `evaluation.json` et le manifeste modèle.

## Modèles

| Modèle | Définition |
| --- | --- |
| `reference_logistique` | Imputation médiane + standardisation + régression logistique (seuil sur validation) |
| `xgboost` | XGBoost binaire (`n_estimators=120`, `max_depth=4`, `learning_rate=0.05`, `subsample=0.8`, `colsample_bytree=0.8`, `min_child_weight=5`, graine 42) |

Aucun rééquilibrage ni échantillonnage (décision T03) : le déséquilibre est traité par les
métriques et le choix du seuil.

## Évaluation

Rapport `evaluation.json` (agrégé, sans identifiant) : tailles et prévalence des
partitions, exclusions, pour chaque modèle et chaque partition (validation, test) :

| Métrique | Définition |
| --- | --- |
| `prevalence` | Part de défauts dans la partition |
| `average_precision` | `sklearn.metrics.average_precision_score` : moyenne pondérée par le rappel des précisions aux seuils (aire par marches de la courbe précision-rappel) |
| `pr_auc` | Aire au trapèze sous la courbe précision-rappel (`auc(recall, precision)`) |
| `precision`, `recall`, `f1` | Au seuil retenu |
| `confusion_matrix` | `[[vrais négatifs, faux positifs], [faux négatifs, vrais positifs]]` au seuil retenu |
| `brier` | Erreur quadratique moyenne des probabilités |
| `calibration` | Courbe observé/prédit par 5 intervalles uniformes, effectifs par intervalle |
| `kaggle_amex` | Métrique Kaggle AmEx **publiée séparément** (moyenne du Gini normalisé et du rappel des défauts dans les 4 % de poids en tête du classement ; poids 1 pour un défaut, 20 sinon) : ni calibration, ni PR-AUC |

SHAP (TreeSHAP via XGBoost) : contributions locales en log-cotes et moyenne absolue par
variable sur le test ; vérification que les contributions reconstituent la marge du modèle
(tolérance 1e-4).

## Scoring (`score.py`)

Une ligne par client du jeu de variables. Colonnes exposées : `customer_key`,
`source`, `statement_date`, `as_of`, `statement_count`, `batch_id` (s'il existe),
`feature_version`, `dataset_version`, `model_version`, `model_sha256`, `data_origin`,
`threshold`, `decision_version`, `decision_fingerprint`, `eligibility_reason`,
`default_probability`, `risk_class`, `shap_<variable>`, `shap_base_log_odds`, `scored`
(et `target` en mode `historical` seulement).

**Motifs de ligne sans score** (`eligibility_reason`, priorité) :

| Motif | Condition | Effet |
| --- | --- | --- |
| `no_statement` | `statement_date` ou `as_of` manquant | probabilité, classe et SHAP nulles |
| `no_features` | Toutes les variables sont manquantes | probabilité, classe et SHAP nulles |

Une ligne sans score reste **nulle**, jamais un zéro artificiel. Le mode `production`
refuse un jeu portant `target`. Le modèle est vérifié par SHA-256 avant chargement. Un
`future_statement_only` n'est pas dans le jeu à `as_of` (aucune ligne) : sa couverture est
comptée par `features.coverage`.

## Traçabilité

`model_metadata.json` : source, lot (`batch_id`), révision du code, origine des données,
versions des variables et du jeu, empreintes SHA-256 des entrées et du modèle, rapport de
données (couverture, labels, familles, variables, variables presque vides), partitions,
variables, seuil, configuration de décision, version MLflow (`model_version`) et
paramètres du modèle. L'expérience MLflow (SQLite + artefacts) enregistre les mêmes
paramètres, les métriques de validation et de test des deux modèles, et les artefacts
modèle, manifeste et évaluation. Données, scores et modèles restent **hors du dépôt**.
