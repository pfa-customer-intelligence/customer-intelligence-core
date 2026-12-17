# T14 — Défaut AmEx

Modèle de **défaut de paiement AmEx** : `target` de T03 = défaut dans les **120 jours**
suivant le dernier relevé. Ce n'est ni un churn ni une décision réelle de crédit ; le
score est un **score expérimental de défaut AmEx**, séparé des autres périmètres.

[Contrat des variables, partitions, métriques et scoring v1](../../docs/contracts/amex-default-v1.md)

## État de la remise réelle

La remise T03 (`statements.parquet` 4,2 Go, `labels.parquet` 15 Mo, `manifest.json`)
n'est **pas présente** sur cette machine (`~/code/pfa-ci/data/amex/silver` absent), et
MinIO/PostgreSQL ne sont pas joignables (Docker non démarré). `verify_source.py` le
signale explicitement (`status = missing`). Toute la chaîne est donc déroulée sur une
**fixture synthétique reproductible** (`fixture.py`, `data_origin = synthetic`,
`is_synthetic = true`) : aucun résultat ci-dessous n'est un résultat observé.

Ce qui manque pour la recette réelle :

1. déposer `statements.parquet`, `labels.parquet` et `manifest.json` T03 dans
   `~/code/pfa-ci/data/amex/silver` (ou relire le lot Silver/MinIO) ;
2. exécuter `verify_source.py --expected-origin observed` (empreintes, lignes, prévalence,
   schéma, clé `(customer_ID, S_2)` unique, label rattaché au dernier relevé) ;
3. exécuter `train.py` et `score.py` avec `--data-origin observed`, `--as-of 2018-03-31`,
   `--batch-id <lot T05/T06>` et `--code-revision <SHA>`.

## Contenu

| Fichier | Rôle |
| --- | --- |
| `contract.py` | Constantes, manifeste T03 (empreintes), contrôle des labels, clé `amex:` |
| `features.py` | Extraction DuckDB : dernier relevé ≤ `as_of`, une ligne par client, couverture |
| `dataset.py` | Jointure strictement AmEx, label du véritable dernier relevé, partitions par client |
| `train.py` | Référence logistique et XGBoost, seuil sur validation, évaluation, SHAP, MLflow |
| `score.py` | Scoring de recherche/production : probabilité, classe, SHAP local, motifs sans score |
| `kaggle_metric.py` | Métrique Kaggle AmEx (pondérations officielles) publiée séparément |
| `verify_source.py` | Contrôle d'accès, empreintes, schéma, clés, labels et contrat Gold |
| `fixture.py` | Fixture synthétique reproductible (même forme que T03) |
| `test_features.py`, `test_dataset.py`, `test_model.py` | Tests ciblés |

## Protocole

- **Cible** : défaut 120 jours après le **dernier** relevé de la cohorte du client.
  Labels `0/1` séparés ; un label n'est rattaché que si `statement_date ==
  label_statement_date` (véritable dernier relevé). Un relevé futur après `as_of` n'entre
  pas dans les variables ; un client sans relevé ≤ `as_of` n'a pas de ligne.
- **Fenêtre source** : relevés 2017-03-01 → 2018-03-31 ; tous les derniers relevés en
  mars 2018 ; fenêtre de défaut mars → juillet 2018.
- **Partitions** : aléatoires, stratifiées sur la cible, **par client**, graine 42,
  60 % train / 20 % validation / 20 % test réservé. Aucune séparation temporelle n'est
  possible (une seule cohorte de dernier relevé) : la généralisation à une autre période
  n'est pas mesurée.
- **Prétraitement** : imputation médiane et standardisation ajustées sur `train`
  seulement, appliquées à validation et test ; paramètres enregistrés dans le manifeste.
- **Seuil** : F1 maximal sur la validation, figé avant le test ; décision versionnée
  `amex_default_decision_v1` + empreinte SHA-256.
- **Variables** : `<variable>_last` du dernier relevé (`p_2_last`, `b_1_last`,
  `d_39_last` puis les autres variables numériques `B_*`, `D_*`, `P_*`, `R_*`, `S_*`).
  Identifiants, dates, source et label restent hors des variables. Les colonnes texte
  catégorielles ne sont pas utilisées en v0.

## Exécuter (recette fixture)

Depuis la racine du dépôt, Python 3.12, données hors dépôt (`../data/default`).

```sh
python -m pip install -r models/default/requirements.txt
python -m unittest models.default.test_features models.default.test_dataset models.default.test_model -v

# 1. Fixture synthétique reproductible (mêmes empreintes à chaque exécution).
python -m models.default.fixture --output ../data/default/fixture-02 --customers 600 --seed 42
python -m models.default.verify_source --statements ../data/default/fixture-02/statements.parquet \
  --labels ../data/default/fixture-02/labels.parquet \
  --manifest ../data/default/fixture-02/manifest.json --expected-origin synthetic \
  --report ../data/default/source-check-fixture.json

# 2. Extraction des variables à la date de référence (une ligne par client).
python -m models.default.features --statements ../data/default/fixture-02/statements.parquet \
  --as-of 2018-03-31 --output ../data/default/features-02.parquet \
  --coverage ../data/default/coverage-02.json

# 3. Entraînement (référence + candidat), seuil sur validation, test réservé, SHAP, MLflow.
python -m models.default.train --statements ../data/default/fixture-02/statements.parquet \
  --labels ../data/default/fixture-02/labels.parquet \
  --manifest ../data/default/fixture-02/manifest.json --as-of 2018-03-31 \
  --data-origin synthetic --batch-id fixture-02 --code-revision "$(git rev-parse HEAD)" \
  --output-dir ../data/default/exp-fixture-02

# 4. Scoring de recherche (jeu sans cible ; le mode production refuse target).
python -m models.default.score --features ../data/default/features-02.parquet \
  --model-dir ../data/default/exp-fixture-02 --output ../data/default/scores-02.parquet \
  --report ../data/default/scoring-report-02.json --mode production
```

Sur Windows, remplacer `python` par `./.venv/Scripts/python.exe` ou l'interpréteur
équivalent. `train.py` écrit `model.ubj`, `model_metadata.json`, `evaluation.json`,
`dataset.parquet`, `partition-{train,validation,test}.parquet`, `tracking.db` (MLflow
SQLite) et `artifacts/` hors du dépôt. `score.py` vérifie l'empreinte SHA-256 du modèle
avant chargement.

## Chemins réels (données observées)

Le jeu Silver de l'équipe est disponible dans le [dépôt privé Hugging Face](https://huggingface.co/datasets/pfa-customer-intelligence/pfa-data). Télécharger `amex/silver/` avec un compte membre de l'organisation avant de vérifier le manifeste T03.
La vérification lit les clés et les colonnes de provenance dans DuckDB. La préparation
charge les variables en mémoire après sélection du dernier relevé de chaque client à
la date de référence.

```sh
python -m models.default.verify_source --statements ../data/amex/silver/statements.parquet \
  --labels ../data/amex/silver/labels.parquet --manifest ../data/amex/silver/manifest.json \
  --expected-origin observed --report ../data/default/source-check-real.json
python -m models.default.features --statements ../data/amex/silver/statements.parquet \
  --as-of 2018-03-31 --output ../data/default/features-real.parquet
python -m models.default.train --statements ../data/amex/silver/statements.parquet \
  --labels ../data/amex/silver/labels.parquet --manifest ../data/amex/silver/manifest.json \
  --as-of 2018-03-31 --data-origin observed --batch-id amex-r1 \
  --code-revision "$(git rev-parse HEAD)" --output-dir ../data/default/exp-real
```

Les vues Gold `gold_amex_statements` et `gold_amex_labels` portent le même contenu
(colonnes en minuscules + `customer_key`, `batch_id`, colonnes techniques T06) : un
export Parquet de ces vues se vérifie avec `verify_source.gold_contract_columns` /
`check_gold_views`, puis s'utilise avec `--statements` / `--labels` (clé `customer_key`
alors déjà préfixée `amex:`).

## Résultats — fixture synthétique (`data_origin = synthetic`, 600 clients)

Fixture `fixture-02` : 8 488 relevés, 600 clients, 18 mois (octobre 2016 → mars 2018),
derniers relevés en mars 2018, prévalence **0,26** (156 / 600). 16 variables numériques
dont 2 presque vides (`d_44_last`, `d_45_last`). Partitions : train 360 (26,1 %), validation
120 (25,8 %), test réservé 120 (25,8 %). Ces chiffres ne sont pas des résultats observés.

| Modèle | Partition | Prévalence | Average Precision | PR-AUC | Précision | Rappel | F1 | Brier | Matrice de confusion |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `reference_logistique` | validation | 0,2583 | 0,2929 | 0,2805 | 0,2935 | 0,8710 | 0,4390 | 0,1972 | [[24, 65], [4, 27]] |
| `reference_logistique` | test | 0,2583 | 0,3318 | 0,3210 | 0,3043 | 0,9032 | 0,4553 | 0,1923 | [[25, 64], [3, 28]] |
| `xgboost` | validation | 0,2583 | 0,2909 | 0,2805 | 0,2627 | 1,0000 | 0,4161 | 0,2224 | [[2, 87], [0, 31]] |
| `xgboost` | test | 0,2583 | 0,2793 | 0,2626 | 0,2522 | 0,9355 | 0,3973 | 0,2202 | [[3, 86], [2, 29]] |

Seuils choisis sur la validation : `0,1720` (référence), `0,0487` (XGBoost). Sur cette
fixture au signal faible, le candidat XGBoost ne dépasse pas la référence : aucun modèle
n'est promu ni déclaré retenu. La métrique de la compétition Kaggle AmEx (moyenne du
Gini pondéré normalisé et du taux de capture dans les 4 % pondérés supérieurs) vaut
0,1070 (référence) et 0,0235 (XGBoost) sur le test. SHAP global test (XGBoost, moyenne absolue en
log-cotes) : `b_2_last`, `b_4_last`, `b_3_last`, `b_1_last`, `d_39_last` ; les
contributions locales reconstituent la marge (écart max 1,1e-6). Scoring : 600 / 600
lignes scorées, 0 ligne sans score.

## Limites

- **Remise réelle absente** : aucun résultat observé ; la fixture ne remplace pas la
  recette réelle.
- **Une seule cohorte** (derniers relevés en mars 2018) : le découpage par client mesure
  la performance sur cette cohorte, pas la généralisation temporelle.
- **Variables anonymisées** : aucune sémantique métier ; SHAP indique une contribution
  statistique, pas une causalité prouvée.
- **Historiques courts** (15,9 % des clients sous 13 relevés dans T03) : `statement_count`
  est conservé comme variable, sans traitement spécifique.
- **Fixture synthétique** : prévalence fixée à 26 %, signal faible et bruité ; les
  métriques n'ont qu'une valeur de test du code et du protocole.
