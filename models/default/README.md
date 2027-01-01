# T14 — Modèle de défaut de paiement AmEx (v1, proposition)

Entraîne une **référence logistique** et un modèle **XGBoost** pour prédire le défaut
de paiement AmEx, puis produit le scoring et les explications SHAP.

> **Cible :** `target = 1` si le client fait **défaut de paiement dans les 120 jours
> suivant son dernier relevé**, 0 sinon. Ce n'est **pas un churn**.
>
> **Contrat :** [contrat T14 — défaut de paiement AmEx v1](../../docs/contracts/amex-default-v1.md)
> (contrat proposé, à valider par l'équipe).

## Source et conditions d'utilisation

- Export **Silver T03** AmEx, stocké hors dépôt dans
  `../data/amex/silver` :
  - `statements.parquet` : 5 531 451 relevés × 192 colonnes, SHA-256
    `3c4947f76fc7f723e3388a763dab66440fb704c0ac4474f4dc3af255efb1bc36` ;
  - `labels.parquet` : 458 913 clients × 3 colonnes, SHA-256
    `4c2181320ae4fc6bee34f4de260b3af9bfb9e1a5157dcc58297e085136e82b8e` ;
  - `manifest.json` : manifeste T03 de l'export.
- Les fichiers ont été récupérés depuis le dataset Hugging Face privé
  `pfa-customer-intelligence/pfa-data` (`amex/silver/*`), réservé aux membres de
  l'organisation. Les CSV bruts Kaggle (15,27 Go) ne sont pas nécessaires à T14.
- **Aucune donnée client, aucun Parquet ni CSV n'est commité** ; le `.gitignore` les
  exclut. Les sorties de recette sont écrites dans `../data/t14_amex/`, hors
  du dépôt. Seuls le code, les tests, le README et le rapport agrégé sont versionnés.
- Cible : **25,89 %** de défauts (118 828 clients sur 458 913). Le défaut est mesuré
  à 120 jours après le dernier relevé ; ce n'est pas un churn.

## Contrat proposé

| Élément | Proposition T14 |
| :--- | :--- |
| Périmètre | AmEx seule, aucune jointure avec une autre source |
| Unité | un client (`customer_key = amex:<customer_ID>`) |
| Date de référence | `prediction_at` = date du dernier relevé `S_2` |
| Variables | 188 variables du dernier relevé + `n_statements` (189 variables) |
| Colonnes exclues des features | `customer_ID`, `S_2`, `source`, `is_synthetic`, `target`, `partition` |
| Encodage | numériques : médiane ajustée sur l'entraînement puis standardisation pour la référence ; catégorielles : modalité manquante explicite + one-hot ajusté sur l'entraînement |
| Découpage | stratifié **par client** 60 / 20 / 20, graine 42 |
| Validation temporelle | **impossible** avec cet export : tous les derniers relevés sont en mars 2018 et aucune cohorte antérieure de labels n'existe ; le split est aléatoire stratifié, pas temporel |
| Déséquilibre | prévalence réelle conservée, aucun rééquilibrage ni échantillonnage ; métriques PR-AUC, ROC-AUC, précision, rappel, F1, balanced accuracy, Brier, matrice de confusion, calibration |
| Seuil de décision | choisi sur la **validation** pour maximiser F1 (seuil le plus élevé à égalité), puis figé ; version `amex_default_decision_v1` et empreinte SHA-256 |
| Test | réservé, utilisé une seule fois pour le rapport ; il ne change ni modèle ni seuil |
| Modèles | référence `reference_logistique` et candidat `xgboost` (arrêt anticipé sur la validation ; le Booster est tronqué à `best_iteration + 1` arbres pour l'évaluation, SHAP et le scoring) |
| Explications | TreeSHAP XGBoost en log-odds sur le test ; contrôle de reconstruction de la marge ; contributions locales dans le scoring |

Versions proposées : `amex_default_features_v1`, `amex_default_label_v1`,
`amex_default_decision_v1`. Le jeu client est construit par lecture par lots de
`statements.parquet` (dernier relevé + comptage), sans charger les 5,5 M de relevés
d'un coup.

## Fichiers

| Fichier | Rôle |
| :--- | :--- |
| `contract.py` | constantes du contrat proposé, 188 variables, versions, empreintes Silver |
| `dataset.py` | lecture par lots, dernier relevé par client, split stratifié, manifeste |
| `train.py` | prétraitement, référence logistique, XGBoost, seuil validation, métriques, SHAP, rapport et MLflow |
| `score.py` | scoring traçable, classe selon seuil, SHAP local, contrôle des empreintes |
| `test_default.py` | 13 tests synthétiques (contrat, split, non-fuite du test, métriques, SHAP, scoring, contrôles d'entrée) |
| `requirements.txt` | versions Python épinglées |
| `reports/amex_default_v1.md` | rapport agrégé généré par `train.py` (aucune donnée client) |

## Reproductibilité (depuis la racine)

```sh
python -m pip install -r models/default/requirements.txt
python -m unittest models.default.test_default -v

# 1. Jeu client T14 hors dépôt (vérifie les SHA-256 Silver).
python -m models.default.dataset \
  --statements ../data/amex/silver/statements.parquet \
  --labels ../data/amex/silver/labels.parquet \
  --output-dir ../data/t14_amex/data \
  --code-revision "$(git rev-parse HEAD)"

# 2. Entraînement + évaluation + MLflow + rapport agrégé.
python -m models.default.train \
  --dataset ../data/t14_amex/data/clients.parquet \
  --output-dir ../data/t14_amex/experience-01 \
  --report models/default/reports/amex_default_v1.md \
  --data-origin observed \
  --code-revision "$(git rev-parse HEAD)"

# 3. Scoring du test (scores et SHAP locaux hors dépôt).
python -m models.default.score \
  --dataset ../data/t14_amex/data/clients.parquet \
  --partition test \
  --model-dir ../data/t14_amex/experience-01 \
  --output ../data/t14_amex/scores_test.parquet \
  --report ../data/t14_amex/scoring_report.json
```

L'entraînement écrit dans le dossier d'expérience hors dépôt `model.ubj`,
`xgboost_preprocessor.joblib`, `reference_logistique.joblib`,
`model_metadata.json`, `evaluation.json`, `report.md`, `tracking.db` (MLflow SQLite)
et `artifacts/`. Le scoring vérifie les empreintes du modèle et du préprocesseur avant
de charger. `--report` réécrit le rapport agrégé versionné (sans identifiant client).

## Recette

Exécution réelle observée le 19/12/2026 (PowerShell, Python 3.14.0, MLflow 3.17.2),
code exécuté à la révision `ff6eb5727d4e752cf4fe2252ef478264f83c8257` (les commits
ultérieurs ne modifient que la documentation).

### Jeu client (`dataset`)

- Durée : 147 s ; `clients.parquet` : 343 908 180 octets, SHA-256
  `351e9f512af067a9806d796da773a4bbbf75005465bc8d7bb1cd8d77998d5aef`.
- 5 531 451 relevés lus en 56 lots ; 458 913 clients, 118 828 défauts,
  prévalence 25,8934 % ; dates des derniers relevés du 2018-03-01 au 2018-03-31 ;
  `n_statements` de 1 à 13.
- Partitions : train 275 347 clients (71 296 défauts, 25,8931 %), validation
  91 783 (23 766, 25,8937 %), test 91 783 (23 766, 25,8937 %).
- `dataset_manifest.json` : SHA-256
  `14a884a7f9dd9eb327841e9f15e85c8c46b3185fbd2b53fc83c5ed91102e5efd`.

### Entraînement (`train`)

- Durée : 530 s ; dossier `../data/t14_amex/experience-01` hors dépôt.
- MLflow SQLite : expérience `t14-amex-default`, run/modèle
  `97d6ff57618440a98ed5f57606d7b2f5`, statut `FINISHED`, 55 métriques et
  25 paramètres ; artefacts `model.ubj`, `xgboost_preprocessor.joblib`,
  `reference_logistique.joblib`, `model_metadata.json`, `evaluation.json`,
  `report.md` enregistrés.
- XGBoost : `best_iteration = 299` sur 300 estimateurs configurés (arrêt anticipé
  non déclenché), Booster tronqué à 300 arbres ; 228 colonnes transformées.
- Seuil de décision validation figé : `0.3869072198867798` ; configuration
  `amex_default_decision_v1`, empreinte
  `ae70bd70115fc8f921609f349b03fd42f15504232c235dee6d37adc4abfe4218`.
- Empreintes : `model.ubj`
  `6c0ed536320513543ed9d926f965dc54f9f646eee648d33694109a08868f874f` ;
  préprocesseur XGBoost
  `1a6e6ab1d5426422c4823550e76e7a373bad28892f7dd16ab892a398e6ec63f4` ;
  référence logistique
  `435d1726db264a89134e3e4d85c3455aac399be72b904ce604918653dfa0f7cf`.
- Rapport agrégé `reports/amex_default_v1.md` : SHA-256
  `f06c6159639c06248f1cdbc5331368a0ff88eb6a568a29c2d0a26ae2cb658eb8`,
  identique à `experience-01/report.md`. Cette empreinte porte sur le fichier écrit
  sous Windows (fins de ligne CRLF) ; le fichier versionné dans Git (LF) a l'empreinte
  `a55bb2ad9543e18fbad3869b41a9fac93ffa0601beefca0e6844829d333591c0`.

| Métrique | Validation référence | Validation XGBoost | Test référence | Test XGBoost |
| :--- | ---: | ---: | ---: | ---: |
| PR-AUC (average precision) | 0,883471 | 0,890606 | 0,887932 | 0,894839 |
| ROC-AUC | 0,955572 | 0,958462 | 0,957750 | 0,960146 |
| Précision | 0,754710 | 0,764355 | 0,759132 | 0,764972 |
| Rappel | 0,866364 | 0,867079 | 0,866616 | 0,868552 |
| F1 | 0,806692 | 0,812483 | 0,809321 | 0,813478 |
| Balanced accuracy | 0,883988 | 0,886838 | 0,885269 | 0,887655 |
| Brier | 0,073081 | 0,070583 | 0,071494 | 0,069349 |
| Seuil figé | 0,346925 | 0,386907 | 0,346925 | 0,386907 |

- Matrices de confusion test : référence `[[61482, 6535], [3170, 20596]]` ;
  XGBoost `[[61675, 6342], [3124, 20642]]` (format `[[TN, FP], [FN, TP]]`).
- SHAP TreeSHAP test XGBoost : 91 783 lignes, écart maximal de reconstruction de
  la marge `9,059906e-06` (conforme, tolérance `1e-4`) ; principales contributions
  absolues moyennes (log-odds) : `P_2` 1,17866, `B_1` 0,25323, `B_4` 0,19191.

### Scoring test (`score`)

- Durée : 208 s ; `scores_test.parquet` : 123 836 214 octets, SHA-256
  `7b3fe92774fc36dcae055207c5a528e6c76199f3a33b360c8f30b6ee3245242e` ;
  91 783 lignes éligibles, 0 inéligible, aucun doublon ni score nul, même ordre
  de `customer_key` que la partition test.
- 26 984 positifs prédits (`risk_class = 1`), 64 799 négatifs ; probabilité
  moyenne 0,258806 (min 0,000317, max 0,999444) ; matrice recalculée depuis les
  scores identique au rapport. Le rapport `scoring_report.json` (SHA-256
  `7173e7a542f815528a9be610820ffa3269a2e1f221bf562e5a71c59dcd11f31c`)
  retrouve les mêmes 15 variables SHAP ; l'écart numérique maximal avec le
  rapport d'entraînement est `1,3e-05`, dû à l'agrégation float32 côté
  `train.py` contre float64 côté `score.py`.
- Les 13 tests synthétiques passent (`python -m unittest models.default.test_default`).

### Réentraînement et publication (T35)

Le 31/12/2026, l'artefact d'origine manquait : le modèle a été réentraîné avec le même jeu client, les mêmes versions et les mêmes réglages. Sur le test : ROC-AUC 0,960099 (0,960146 à l'origine), F1 0,812524 (0,813478), seuil 0,4237 (0,3869). Les scores des 458 913 clients sont publiés sous `amex-r1` ([recette](../../infra/recette/resultats.md#banque-amex-et-rejeu-kkbox-t35)).

| Partition | Clients | ROC-AUC | F1 |
| --- | ---: | ---: | ---: |
| Entraînement | 275 347 | 0,968507 | 0,835893 |
| Validation | 91 783 | 0,958372 | 0,811139 |
| **Test** | 91 783 | **0,960099** | **0,812524** |

## Version 2 (T38)

v2 lit tous les relevés d'un client, et non plus le dernier seulement. v1, son code et [son rapport](reports/amex_default_v1.md) restent disponibles. [Contrat v2](../../docs/contracts/amex-default-v2.md), [rapport v2](reports/amex_default_v2.md), [configuration figée](configs/amex_default_v2.json).

| Fichier | Rôle |
| :--- | :--- |
| `history.py` | variables `amex_default_features_v2`, calculées avec DuckDB par groupes de clients |
| `model_v2.py` | recherche, comparaison, test unique, manifeste MLflow, scores par lots |
| `test_history.py`, `test_model_v2.py` | tests synthétiques : valeurs recalculées, indépendance entre clients, métriques, plis, SHAP, scores |

Depuis la racine, avec le jeu client et le modèle v1 des étapes 1 et 2. Toutes les sorties restent hors du dépôt.

```sh
D=../data/t38_amex; V1=../data/t14_amex

# 1. Variables : environ 5 min, 4 Go de mémoire au plus.
python -m models.default.history --statements ../data/amex/silver/statements.parquet --clients $V1/data/clients.parquet --output-dir $D/variables

# 2. Réglages (reprise possible), puis familles et algorithmes, dans l'apprentissage seulement.
python -m models.default.model_v2 search --matrix $D/variables/matrice --algorithm lightgbm --trials 30 --output $D/recherche-lightgbm.json
python -m models.default.model_v2 search --matrix $D/variables/matrice --algorithm xgboost --trials 16 --output $D/recherche-xgboost.json
python -m models.default.model_v2 compare --matrix $D/variables/matrice --search $D/recherche-xgboost.json $D/recherche-lightgbm.json --output $D/comparaison.json

# 3. Test, une seule fois, avec la configuration enregistrée dans Git.
python -m models.default.model_v2 evaluate --matrix $D/variables/matrice --v1 $V1/experience-01 --clients $V1/data/clients.parquet --output $D/final --code-revision "$(git rev-parse HEAD)"

# 4. Manifeste MLflow (refusé si v2 n'est pas adopté), puis scores des 458 913 clients.
python -m models.default.model_v2 package --model-dir $D/final
python -m models.default.model_v2 score --matrix $D/variables/matrice --clients $V1/data/clients.parquet --model-dir $D/final --output $D/defaut.parquet

# 5. Publication, puis valeurs du tableau de bord.
cd app/backend
python -m app.model_metrics --source amex --batch-id amex-r1 --model default --file ../../$D/defaut.parquet
python -m app.dashboard_read --source amex
```

Sans la dernière commande, le tableau de bord AmEx relit tous les relevés à chaque ouverture et ne s'affiche pas.

Le fichier de scores porte `shap_top`, les 10 contributions les plus fortes de chaque client, et non une colonne par variable.

Tests : `python -m pytest models/default`.

## Limites

Limites de v1. Celles de v2 sont dans [son rapport](reports/amex_default_v2.md#limites).

- **Scores publiés** : ils couvrent aussi les clients d'entraînement et de validation. Seule la partition test mesure la qualité.

- **Pas de validation temporelle** : la performance est mesurée sur un split
  stratifié par client dans la cohorte de mars 2018, pas sur une période future.
- **Défaut, pas churn** : aucune conclusion de churn n'est tirée de ce modèle.
- **Historiques courts** : 72 879 clients ont moins de 13 relevés, avec un taux de
  défaut plus élevé (40,3 % contre 23,2 %) ; `n_statements` est fourni sans correction
  d'échantillonnage.
- **Manquants** : 13 colonnes dépassent 95 % de valeurs manquantes ; l'imputation
  (médiane ou modalité `__MANQUANT__`) est ajustée sur l'entraînement seulement.
- **Modèle v1** : dernier relevé + nombre de relevés ; les agrégats d'historique plus
  riches sont une amélioration ultérieure, pas une information cachée.
- **Explications** : SHAP décrit les contributions du modèle sur cette cohorte, sans
  interprétation causale ; les variables AmEx sont anonymisées.
- Le contrat T14 ([amex-default-v1](../../docs/contracts/amex-default-v1.md)) reste à
  valider par l'équipe et l'issue #14 est à rattacher au suivi d'équipe.
