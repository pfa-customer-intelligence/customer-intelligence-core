# Contrat T26 — Surveillance des données et modèles (v1)

Statut : proposition à valider par le chef d'équipe (révision du 27/12/2026 :
manquants comparés à la référence et lecture des sorties natives T14 et T15 ;
révision du 25/12/2026 :
règle de maturité KKBox J+31 et publication protégée des trois rapports :
staging, validation préalable, verrou par destination, sauvegarde et rollback).
Ce contrat fixe les entrées, les contrôles, les paramètres versionnés, les
sorties et le format attendu par T27.
Le module `infra/monitoring/` est isolé du backend (ni FastAPI, ni DuckDB) ; ses
dépendances sont dans `infra/monitoring/requirements.txt` (`evidently==0.7.23`,
API vérifiée par exécution réelle sur Python 3.12.3). Le registre T25
(`models/lifecycle`, MLflow SQLite) est consulté optionnellement et uniquement
en lecture.

## 1. Périmètre

- Qualité des lots : schéma, types, colonnes obligatoires, effectifs, doublons de
  clés, valeurs manquantes, valeurs non finies, domaines publiés.
- Distributions : résumés numériques, fréquences catégorielles, distribution du
  score, disponibilité du score (0 est une mesure réelle, distinct d'`indisponible`).
- Dérive EvidentlyAI `ValueDrift` par variable, score et classe prédite/segment,
  avec règle d'alerte globale ; le rapport HTML est enrichi par un
  `DataSummaryPreset` par colonne évaluée.
- Performance observée uniquement depuis un fichier `--labels` séparé, daté
  (`label_known_at`) et mature à `--as-of` ; sinon « performance non évaluable »
  avec motif explicite. La colonne `label` d'un lot ou d'un export
  `app_read.model_metrics` est une classe prédite ou un segment, **jamais une
  vérité terrain**.
- Alerte de dégradation de performance (`degradation_performance`) calculée
  exclusivement sur labels séparés et matures, par comparaison des lots de
  référence et courant, avec un plancher de 100 observations évaluées par lot.
- Vérification optionnelle en lecture seule de la version de modèle déclarée
  (`model_version` = `run_id` MLflow) dans le registre T25 : résolution,
  contrôle de compatibilité et bloc `registry` dans le résumé ; aucune écriture,
  aucune promotion, aucun événement de cycle de vie.
- Sorties : rapport HTML Evidently consultable, résumé JSON et alertes JSON,
  toujours dans un dossier **hors du dépôt Git**.
- Hors périmètre : planification, collecte continue, stockage d'historique,
  Prometheus/Grafana et alerting externe (T27), réentraînement et promotion
  automatiques (toute décision reste soumise à validation humaine).

## 2. Fichiers du module

| Fichier | Rôle |
|---|---|
| `infra/monitoring/monitoring_rules.json` | Paramètres centralisés `monitoring_rules_v1` (seuils, méthodes, sens des métriques, catalogue des 9 règles d'alerte, bloc `performance.degradation`) |
| `infra/monitoring/config.py` | Chargement, validation et empreinte SHA-256 canonique des règles |
| `infra/monitoring/contracts.py` | Contrats des 4 sources, des 10 types de score et des alias de labels |
| `infra/monitoring/inputs.py` | Lecture Parquet/CSV/JSON, sélection de lot, validation, jointure variables/scores, compatibilité des populations ; normalisation des variables en une passe ; pour KKBox `churn_probability`, propagation optionnelle d'`expires_at` et contrôle de cohérence variables/scores |
| `infra/monitoring/quality.py` | Qualité, distributions, disponibilité du score, alertes qualité |
| `infra/monitoring/drift.py` | Moteur Evidently `ValueDrift` + `DataSummaryPreset`, statuts par colonne, règle globale, fallback rapport vide |
| `infra/monitoring/performance.py` | Labels séparés, maturité (dont règle KKBox `expires_at = prediction_at + 1 jour` et J+31), couverture, métriques binaires/régression/multiclasse, provenance, comparaison et dégradation de performance |
| `infra/monitoring/registry.py` | Vérification en lecture seule du registre T25 (`verify_registry_model`, `disabled_registry`) |
| `infra/monitoring/alerts.py` | Alertes compatibles T24 + champs T26/T27, identifiant stable |
| `infra/monitoring/report.py` | Orchestration, validation du dossier de sortie (y compris dépôt Git tiers englobant), préparation et validation des trois sorties dans un staging dédié, verrou par destination, sauvegarde/rollback, contrôle exhaustif d'absence d'identifiants |
| `infra/monitoring/cli.py` | CLI `python -m infra.monitoring.cli`, codes de sortie 0/1/2 |
| `infra/monitoring/demo.py` | Démonstration déterministe `python -m infra.monitoring.demo` (5 scénarios, dates KKBox alignées sur `expires_at = prediction_at + 1 jour` et `label_known_at = prediction_at + 31 jours`) |
| `infra/monitoring/test_monitoring.py` | 51 tests automatisés (scénarios 1 à 8, dégradation, registre T25, 4 sources, régression CLV, intégration Evidently réelle, contrats, métriques, alertes, colonne de score, seuils exacts, identifiants, régressions KKBox J+31, publication protégée, manquants comparés à la référence, sorties natives T14 et T15) |

## 3. Contrats des sources et des scores

Les types de score reprennent exactement `MODEL_KINDS` de
`app/backend/app/model_metrics.py` (`app_read.model_metrics`, colonnes
`customer_key, source, batch_id, kind, as_of, value, label, unit, horizon,
version, data_origin, reason`, plus `explanations` dans la table complète,
lue optionnellement pour `threshold`/`decision_version`) ; les listes de variables sont contrôlées par
les tests contre `models/default/contract.py`, `models/survival/dataset.py` et
les contrats `docs/contracts/kkbox-feast-v1.md`, `segmentation-v1.md`.

| Source | `feature_version` | Variables surveillées | Scores contractuels (`unit`, horizon, évaluation) |
|---|---|---|---|
| `kkbox` | `kkbox_behavior_v1` | 4 numériques : `transaction_count_30d`, `paid_amount_30d`, `listening_days_30d`, `listening_seconds_30d` | `churn_probability` (`ratio`, `30 jours après expiration`, binaire) ; `revenue_clv`, `margin_clv` (`source`, horizon mensuel optionnel, régression) ; `monthly_revenue` (`source`, `1 mois`, régression) ; `risk_value_segment` (`catégorie`, multiclasse) |
| `kkbox` (churn v2, T37) | `kkbox_behavior_v2` | 32 numériques et 4 catégorielles (`plan_auto_renew`, `payment_method_id`, `cancelled_after_last_payment`, `registered_via`), liste du [contrat v2](kkbox-feast-v2.md) | `churn_probability` et `risk_value_segment`, mêmes unités et horizons qu'en v1 |
| `kkbox` (survie, T33) | `kkbox_survival_features_v1` | 4 numériques (`age`, `payment_plan_days`, `plan_list_price`, `actual_amount_paid`) et 5 catégorielles (`payment_method_id`, `is_auto_renew`, `city`, `gender`, `registered_via`), connues à l'entrée du membre | `survival_3m/6m/12m` (`ratio`, `90/180/365 jours`, binaire, événement `1 - score`) |
| `amex` | `amex_default_features_v1` | 178 numériques (`n_statements` + 177 features) et 11 catégorielles (`D_63`, `D_64`, `D_66`, `D_68`, `B_30`, `B_38`, `D_114`, `D_116`, `D_117`, `D_120`, `D_126`), soit 188 features + `n_statements` | `default_probability` (`ratio`, `120 jours`, binaire) |
| `telco` | `survival_features_v2` | 23 numériques et 4 catégorielles (`Contract`, `Gender`, `Internet Type`, `Payment Method`) | `survival_3m/6m/12m` (`ratio`, `3/6/12 mois`, binaire, probabilité de survie inversée `1 - score` pour l'événement ; modèle `survival_v2`, entrée retardée) ; `revenue_clv`, `margin_clv`, `monthly_revenue` (`source`, régression) ; `segment` (`catégorie`, multiclasse) |
| `telco` (churn, T32) | `telco_churn_features_v1` | les 27 variables ci-dessus et `Tenure in Months` | `churn_probability` (`ratio`, `trimestre observé`, binaire, label `Churn` exploitable 90 jours après la prédiction) ; `risk_value_segment` (`catégorie`, multiclasse) |
| `bank` | `bank_activity_v1` | 5 numériques issues de la règle T15 : `recency_days`, `operations_30d`, `active_days_30d`, `categories_30d`, `history_days` | `segment` (`catégorie`, `30 jours`, multiclasse ; segments autorisés `frequent`, `occasional`, `no_recent_activity`, `no_history`) |

**Deux versions pour le churn KKBox.** Le `feature_version` du lot de variables choisit la liste attendue : v1 ou v2. Un lot sans version est lu en v1. Une référence v1 ne se compare pas à un lot v2 (`versions_incompatibles`) : après le passage à v2, prendre une référence v2. Une valeur absente est permise en v2 ; `days_since_last_cancel` l'est pour la plupart des abonnés.

**Deux versions pour le défaut AmEx.** Même règle : sans version, ou avec `amex_default_features_v1`, le lot est lu en v1 ; avec `amex_default_features_v2`, les 1 442 variables de la [configuration figée](../../models/default/configs/amex_default_v2.json) sont attendues. Une valeur absente est permise, `n_statements` va de 1 à 13, et les durées, écarts types et nombres de valeurs ne sont jamais négatifs.

Couverture des preuves :

- **Tests bout en bout sur lots synthétiques** (`data_origin=synthetic`, 160
  lignes par lot, labels séparés matures) pour les quatre sources et les trois
  types d'évaluation : `kkbox/churn_probability` (démo et tests, dont la règle
  de maturité J+31 couverte par les tests `test_19` à `test_25`),
  `bank/segment` (multiclasse), `telco/survival_3m` (binaire, horizon 3 mois),
  `telco/churn_probability` (binaire, test `test_13b`), `telco/revenue_clv` (régression, horizon `12 mois`, labels `observed_outcome`
  à J+370, RMSE/MAE/R² indépendamment vérifiés) et `amex/default_probability`
  (binaire, 178 variables numériques + 11 catégorielles). Les seuils de
  dégradation (toutes évaluations) sont en outre couverts par des tests
  unitaires. La publication des rapports est couverte par `test_26` (échecs de
  génération, confidentialité, sérialisation, écriture et publication après
  premier remplacement, avec conservation des trois empreintes initiales et
  d'un témoin) et `test_27` (deux exécutions concurrentes vers la même
  destination).
- **Recette locale Banque T15 observée** (25/12/2026, avant la correction des
  manquants ; `data_origin=observed`, 2 lots de
  50 000 lignes, `segment`, horizon 30 jours) : documents de scores sans labels
  de vérité terrain, donc performance et dégradation `non_evaluable`
  (`verite_terrain_absente`) ; une alerte de dérive `history_days`.
- **KKBox synthétique local historique** (`<dossier-hors-depot>/churn`,
  `data_origin=synthetic`, 60 lignes par lot, 6 lots) : ses labels portent les
  anciennes hypothèses (`expires_at - prediction_at = 10 jours`,
  `label_known_at - expires_at = 30 jours`) et sont donc refusés par la règle
  stricte KKBox (`expires_at_incoherente`, code 2, 360 lignes en violation) ;
  les fichiers sources n'ont pas été modifiés. Les cas matures/précoces/dérive
  ne sont plus rejouables sur ces données legacy ; la règle J+31 est prouvée
  par les tests `test_19` à `test_25` et par la démo alignée.
- Aucun lot local AmEx ou Telco **observé** n'est disponible ; aucun chiffre
  réel ne leur est attribué. Les contrats CLV sont alignés sur
  `docs/contracts/clv-v1.md` (horizon mensuel optionnel, unité `source`, aucune
  CLV bancaire ni AmEx). Des lots synthétiques locaux de travail (Banque/Telco
  CLV/AmEx) peuvent être rejoués hors dépôt à titre de contrôle de
  non-régression, sans valeur de preuve observée.

## 4. Entrées

### 4.1 Fichiers de variables (`--reference`, `--current`)

Formats : Parquet, CSV ou JSON (tableau d'objets), lus avec pandas/pyarrow.
Colonnes obligatoires : `customer_key` (préfixe `<source>:`), `prediction_at`
(ou `as_of`, voir plus bas) et toutes les variables du contrat de la source. Un lot vide,
une colonne obligatoire absente, une colonne obligatoire entièrement nulle, un
doublon `(customer_key, prediction_at)`, une clé sans préfixe de source, une
valeur non numérique/non finie ou hors domaine publié (KKBox : compteurs et
montants `>= 0`, `listening_days_30d` dans `[0, 30]`) sont refusés (code 2).

**Dates.** Une date sans fuseau est lue comme UTC, comme `gold.utc` ; une date
avec fuseau est convertie en UTC. Une date invalide est refusée
(`date_invalide`) : texte illisible, nombre, ou texte sans fuseau qui n'est pas
au format ISO 8601. Cette règle vaut pour les variables, les scores natifs et
les labels. `--as-of` et l'export `app_read.model_metrics` doivent toujours
porter un fuseau (`date_sans_fuseau`).

**Correspondances des sorties natives.** Elles sont appliquées une seule fois,
juste après la lecture, aux fichiers de variables et de scores natifs ; tous les
contrôles suivants voient donc les mêmes colonnes.

| Colonne attendue | Colonne utilisée si elle est absente | Priorité si les deux existent |
|---|---|---|
| `prediction_at` | `as_of` (DATE publiée par T15) | `prediction_at` |
| `model_version` ou `version` | `rule_version` (règle T15, ex. `bank_activity_v1`) | `model_version` / `version` |

L'export `app_read.model_metrics` n'est pas concerné : `as_of` et `version` y
gardent leur rôle.

Un fichier peut contenir plusieurs lots : `--reference-batch-id` /
`--current-batch-id` sélectionnent le lot (colonne `batch_id`) ; sans sélection
explicite, un fichier contenant plusieurs lots est refusé (`melange_lots`). Les
deux lots doivent être distincts, de périodes strictement ordonnées
(`reference < current`), avec des clés disjointes.

Métadonnées : `data_origin` (`observed|synthetic|replayed`) et `model_version`
(ou `version`) peuvent être portés par les fichiers, les scores ou les options
`--data-origin` / `--model-version`. Si plusieurs sources se contredisent, le
lot est refusé. `feature_version`, `unit`, `horizon`, `threshold` (défaut 0.5
pour une probabilité), `decision_version` sont vérifiés contre le contrat et
entre lots. Colonnes temporelles optionnelles contrôlées avant jointure :
`observed_through <= available_at <= prediction_at`,
`observation_end <= prediction_at`, `published_at <= prediction_at`,
`prediction_at <= expires_at` ; toute violation est une `fuite_temporelle`.

### 4.2 Fichiers de scores (`--reference-scores`, `--current-scores`)

Deux formats acceptés :

- sortie native T11/T14/T15, lue telle quelle (dates sans fuseau et
  correspondances `as_of` / `rule_version` : voir 4.1) : colonnes
  `customer_key`, `prediction_at`,
  `batch_id`, colonne de score (`probability`, `risk_class`, `segment`, etc. ;
  `--score-column` pour lever une ambiguïté ou désigner une colonne
  spécifique), `model_version`, `data_origin`, `horizon`, `unit`, `threshold`,
  `decision_version`, `expires_at`, `eligibility_reason` et colonnes de motifs ;
- export `app_read.model_metrics` : `customer_key, source, batch_id, kind, as_of,
  value, label, unit, horizon, version, data_origin, reason` (et
  `explanations` optionnelle) ; `label` est une
  classe prédite, jamais la vérité terrain. Pour un score numérique, `value`
  (ou la colonne désignée par `--score-column`) porte la valeur. Pour un score
  catégoriel, `value` porte le segment, avec `unit="catégorie"` ; si `value`
  est entièrement nulle et qu'aucun `--score-column` n'est fourni, la colonne
  `label` (classe prédite/segment) est utilisée en repli et signalée dans
  `batches.<role>.score_column`. Un `--score-column value` explicite reste
  honoré tel quel, même si la colonne est entièrement nulle.

Une sortie T15 (`segment_bank`) porte à la fois les variables et le segment :
elle se passe directement à `--reference` / `--current`, un fichier par lot,
sans `--reference-scores` ni `--current-scores`.

`--score-column` s'applique aux fichiers de scores natifs, à l'export
`model_metrics` et à une colonne de score portée directement par le fichier de
variables. Une colonne demandée explicitement mais absente du fichier est
refusée avant tout filtre de lot (`colonne_obligatoire_absente`, code 2).

`batches.<role>.score_column` est la colonne physique réellement lue
(`probability`, `value`, `label` en repli, ou colonne explicite) ; lorsque le
score est absent (aucun fichier, lot absent de l'export, aucune colonne
candidate) ou qu'aucune trame de score n'est exploitable, il retombe sur le
`score_kind` logique et `score_input_format` vaut `null` s'il n'y a pas de
fichier de scores. `batches.<role>.score_rows_matched` compte les lignes du lot
rapprochées d'une source de score : lignes appariées par jointure, effectif du
lot lorsque la colonne de score est portée par le fichier de variables, `0`
lorsque le score est absent ou sans trame exploitable.

La jointure se fait strictement sur `(customer_key, prediction_at)`. Les scores
sans clé correspondante ne sont tolérés que s'ils portent un motif
d'inéligibilité explicite (ex. `no_expiration_context`), comptés dans
`dropped_score_reasons` ; sinon `jointure_incompatible`. Une probabilité hors
`[0, 1]`, une catégorie hors domaine ou des scores vides sont refusés
(`probabilite_hors_domaine`, `categorie_hors_domaine`, `lot_vide`).
Une colonne de score entièrement nulle est acceptée comme exécution réussie
avec alerte `colonne_entierement_nulle` et statut `indisponible` (distinct de
`score_absent` quand aucun score n'est fourni). Les deux lots doivent lire la
même colonne physique de score (`score_incompatible` sinon).

### 4.3 Labels séparés (`--labels`)

Fichier séparé (Parquet/CSV/JSON) avec `customer_key`, `prediction_at`, une
colonne cible parmi les alias du contrat (`is_churn`, `target`, `Churn`,
`observed_outcome`, `segment`, etc.), `label_known_at` (UTC ; sans fuseau, lue comme UTC) et
optionnellement `expires_at`, `source`, `data_origin`, `label_version`.
`label_known_at` absent : toutes les lignes appariées sont classées
`date_connaissance_label_absente` et la performance est `non_evaluable` (pas de
refus technique). Doublons, clé sans préfixe, ou métadonnées déclarées
contradictoires avec les lots (`source`, `data_origin`) : refus (code 2).

Contrôles temporels génériques (toutes sources autres que KKBox
`churn_probability`) : `label_known_at >= prediction_at`, `label_known_at >=
expires_at`, et si `expires_at` et un horizon contractuel en jours sont connus,
`label_known_at >= expires_at + horizon` ; pour Telco, l'horizon contractuel est
en jours (`survival_3m` : 90 jours, `survival_6m` : 180 jours,
`survival_12m` : 365 jours) et une date `expires_at` éventuelle s'y ajoute.
Toute violation est refusée (`fuite_temporelle`, `horizon_incompatible`).

**Règle KKBox `churn_probability` (contrat `docs/contracts/kkbox-churn-v1.md`).**
`prediction_at` est la veille de l'expiration ciblée : `expires_at =
prediction_at + 1 jour`, et le label n'est connu qu'à `expires_at + 30 jours`,
soit J+31 après `prediction_at`. Cette règle ne s'applique qu'à
`source="kkbox"` avec `score_kind="churn_probability"` ; Telco, AmEx, Banque et
CLV conservent la règle générique.

- Si `expires_at` est fournie (non nulle) sur une ligne de labels, elle doit
  être égale à `prediction_at + 1 jour` ; toute ligne contradictoire est
  refusée par `expires_at_incoherente` (`role="labels"`, `violations`,
  `relation="expires_at == prediction_at + 1 jour"`, `column="expires_at"`).
- Si `expires_at` est absente du fichier ou nulle sur une ligne, elle est
  déduite à `prediction_at + 1 jour` pour cette ligne ; la déduction est
  documentée par les compteurs `performance.provenance.expires_at.fournies`,
  `deduites`, `horizon_jours` (30) et `regle`, et par
  `performance.provenance.verifications` (`expires_at_prediction_plus_un_jour`,
  `coherence_expires_at_scores_variables`).
- Pour KKBox, l'horizon contractuel est contrôlé sur l'expiration effective
  (fournie ou déduite) : `label_known_at >= expires_at + 30 jours`
  (`relation="expires_at + horizon <= label_known_at"`), sinon refus
  `horizon_incompatible`. Un label connu à J+30 est donc refusé ; à J+31 il est
  admissible dès que `--as-of` atteint J+31 ; si `label_known_at` est
  postérieure (ex. J+35), la ligne reste exclue (`horizon_non_atteint`) jusqu'à
  cette date réelle. `label_known_at` absente reste classée
  `date_connaissance_label_absente` (pas de refus technique) et un label
  postérieur à `--as-of` est exclu (`horizon_non_atteint`).
- Cohérence croisée : pour KKBox `churn_probability`, `expires_at` portée par
  les variables et/ou les scores est propagée (valeurs optionnelles ; si les
  deux sont non nulles et différentes → `expires_at_incoherente`,
  `relation="expires_at variables == expires_at scores"`). Après jointure avec
  les labels `(customer_key, prediction_at)`, toute contradiction avec
  l'expiration des labels (fournie ou déduite) est refusée
  (`expires_at_incoherente`,
  `relation="expires_at labels == expires_at scores/variables"`). Les autres
  sources ne changent pas ; la trame canonique KKBox expose `expires_at` dans
  `quality.*.schema.observed_columns`.

La maturité est évaluée ligne à ligne : `label_known_at <= as_of`, valeur
observée renseignée. `--as-of` doit porter un fuseau (`date_sans_fuseau`).
Lorsque `--labels` est fourni sans `--as-of`, la date de fin de période du lot
courant (`max(prediction_at)`) est utilisée. Sans `--labels`, la performance
reste `non_evaluable` (`verite_terrain_absente`) et `--as-of` n'est que recopié
dans `performance.as_of` (ou `null` s'il est omis).

### 4.4 Registre T25 (optionnel, lecture seule)

Options : `--registry-uri` (chemin de fichier SQLite ou URI `sqlite:///...`,
résolue par `models.lifecycle.resolve_sqlite_tracking_uri`) et
`--registry-model` (nom de modèle T25, optionnel). Sans `--registry-uri`, le
bloc `registry` vaut `non_configure` (`reason="registre_non_fourni"`).

Résolution : la version est cherchée par `run_id == model_version` (la valeur
`model_version` du lot, nécessairement identique pour référence et courant).
Sans `--registry-model`, tous les modèles renvoyés par `ModelRegistry.list_models`
sont parcourus via `get_model` ; exactement une version doit correspondre. Avec
`--registry-model`, seul ce modèle (via `get_model`) est examiné. Le nom est
validé par les règles T25 (`^[a-z0-9][a-z0-9._-]{1,63}$`).

Contrôles bloquants (`registre_incompatible`, code 2, avant tout calcul
Evidently et sans écriture de sortie) : `source` et `feature_version` de la
version enregistrée doivent être présents et égaux à ceux du lot ; `data_origin`
doit être égal à celui du lot lorsqu'il est déclaré dans le registre. Le détail
expose `blocking_reasons`, `expected` et `registry`.

Avertissements non bloquants (`compatibility.warnings`) :

- `data_origin` absent de la version enregistrée → `data_origin_compatible=null` ;
- `decision_version` divergente entre registre et lot →
  `decision_version_compatible=false` ; si le lot ne porte pas de
  `decision_version`, `decision_version_compatible=null` (avertissement si le
  registre en porte une).

Bloc `registry` — cas `verifie` :

```json
{
  "enabled": true,
  "status": "verifie",
  "reason": null,
  "backend": "mlflow_sqlite",
  "tracking_file": "tracking.db",
  "resolution": "run_id_egal_model_version",
  "model": {
    "name": "kkbox-churn",
    "version": 1,
    "run_id": "<run_id MLflow>",
    "artifact_source": "runs:/<run_id>",
    "lifecycle_status": "READY",
    "aliases": {"champion": 1},
    "is_champion": true,
    "champion_version": 1,
    "data_source": "kkbox",
    "feature_version": "kkbox_behavior_v1",
    "label_version": "kkbox_churn_label_v1",
    "decision_version": "t26_kkbox_decision_v1",
    "data_origin": "synthetic"
  },
  "compatibility": {
    "compatible": true,
    "source_compatible": true,
    "feature_version_compatible": true,
    "data_origin_compatible": true,
    "decision_version_compatible": true,
    "blocking_reasons": [],
    "warnings": []
  }
}
```

Le bloc ne contient aucun horodatage d'exécution ni date de création de la
version ; `tracking_file` est réduit au nom du fichier. Le registre est
strictement en lecture : seules `list_models` et `get_model` sont appelées ;
aucune écriture, promotion, création d'alias ou d'événement. Le test associé
vérifie que l'empreinte SHA-256 et la date de modification de la base SQLite
sont inchangées après un parcours complet.

Erreurs (code 2, préfixe `registre` dans les détails) :

| Code | Cause | `details` principaux |
|---|---|---|
| `registre_invalide` | URI vide, URI non SQLite (`postgresql://...`), nom de modèle vide ou invalide | `reason` (`uri_vide`, `nom_modele_vide`, `nom_modele_invalide`, code T25) |
| `registre_indisponible` | fichier SQLite absent, fichier non SQLite ou schéma MLflow incomplet | `reason` (`fichier_absent`, `mlflow_unavailable`) |
| `modele_absent_registre` | modèle demandé introuvable, ou aucun modèle / aucune version avec `run_id == model_version` | `model_name` / `model_version` / `models_checked` |
| `registre_ambigu` | plusieurs versions T25 portent le même `run_id` | `model_version`, `candidates: [{model_name, version}]` |
| `registre_incompatible` | `source` ou `feature_version` absent/divergent du registre, ou `data_origin` déclaré et divergent (`data_origin` absent du registre = avertissement non bloquant) | `model_name`, `version`, `run_id`, `blocking_reasons`, `expected`, `registry` |

## 5. Contrôles, seuils et statuts

Tous les paramètres par défaut vivent dans `monitoring_rules.json` (version
`monitoring_rules_v1`, empreinte SHA-256
`4bfecce1cab38720f270e9337672fd934bd4246506f964d34b04bf0b60a283bc`
reportée dans chaque résumé et chaque alerte). L'empreinte, `rule_version` et
le catalogue des règles utilisés dans les sorties sont calculés à partir des
règles actives (une surcharge de seuils sans changement de `schema_version`
change donc l'empreinte sans changer `alert_id`). Une métrique dont la valeur
est `0` est une mesure réelle (`statut=calcule`), jamais une indisponibilité.

### 5.1 Qualité (`quality`)

| Contrôle | Règle | Sévérité |
|---|---|---|
| Schéma | colonnes obligatoires présentes, clés uniques, préfixe source, dates UTC | refus code 2 |
| Effectif | `row_count < min_rows` (50) | alerte `effectif_insuffisant`, moyenne |
| Manquants | lot courant uniquement : taux courant `> 0,05` (`max_missing_rate`) **et** taux courant − taux de référence `> 0,05` (`max_missing_rate_increase`), par colonne surveillée | alerte `taux_valeurs_manquantes_depasse`, moyenne |
| Colonne tout nulle | taux `== 1,0` | alerte `colonne_entierement_nulle`, haute (score) ou refus code 2 (variable obligatoire) |
| Score absent | aucun fichier de score ou score non trouvé | alerte `score_absent`, haute, statut `indisponible` |
| Non finis / domaines | `inf`, `-inf`, bornes publiées | refus code 2 |
| Doublons de clés | `(customer_key, prediction_at)` dupliqué | refus code 2 |

**Manquants comparés à la référence.** Des manquants structurels, présents au
même niveau dans les deux lots, ne déclenchent pas d'alerte. Les deux
comparaisons sont faites exactement, à partir des effectifs : une hausse de
5 points pile ne déclenche rien. Si la série de référence est indisponible
(absente ou entièrement nulle), le taux de référence vaut 0. Le lot de référence
ne déclenche jamais cette règle ; ses taux restent dans
`quality.reference.columns`. L'alerte garde `measured_value` (taux courant) et
`threshold` (`0.05`), et ajoute dans `details` : `reference_missing_rate`,
`missing_rate_increase` et `max_missing_rate_increase`. Les deux paramètres
figurent dans `rules_snapshot.quality` et `quality.thresholds`.
`max_missing_rate_increase` est obligatoire : nombre fini, positif ou nul.

Chaque colonne de qualité expose `status` (`calcule|indisponible`), `role`,
`type`, `source_column`, `missing_count`, `missing_rate`, `availability_rate`,
`non_finite_count`, `all_null`, `distinct_count` (si `calcule`), et `reason`
quand le score est indisponible (`score_absent` ou
`colonne_entierement_nulle`). Dans ces deux cas de score indisponible,
`missing_count`, `missing_rate`, `availability_rate` et `non_finite_count`
valent `null` ; `all_null` vaut `true` pour `colonne_entierement_nulle` et
`null` pour `score_absent`.
Les distributions donnent, pour une colonne `calcule` (au moins une valeur non
nulle, y compris une moyenne ou une médiane à `0`), moyenne, écart-type, min,
p05, p25, médiane, p75, p95, max pour les numériques, effectifs et parts des
catégories principales pour les catégorielles, avec `total`, `count`,
`missing_count`, `missing_rate`, `availability_rate`. Une colonne entièrement
nulle produit `status="indisponible"`, `reason="colonne_entierement_nulle"`,
`total`, `count=0`, `missing_count`, `missing_rate=1.0`,
`availability_rate=0.0` et aucune moyenne, aucun quantile ni catégorie ; un
score absent produit `status="indisponible"`, `reason="score_absent"`,
`availability_rate=null`, `missing_rate=null`. `score_availability` fournit le
statut, le motif, le total, le disponible et le taux par lot, et le statut
global (`indisponible` avec préfixe `reference:`/`courant:` si un lot n'a pas
de score disponible, notamment `colonne_entierement_nulle`).

### 5.2 Dérive Evidently (`drift`)

Moteur : EvidentlyAI `0.7.23`, `Report(metrics=metrics, include_tests=True)` avec
`metrics = [DataSummaryPreset(columns=<colonnes évaluées>), *ValueDrift(...)]`
sur les colonnes évaluables, `Dataset.from_pandas(..., data_definition=DataDefinition(...))`.
Chaque colonne surveillée (variables du contrat, score, colonne `label` jouant le
rôle `classe_predite_ou_segment`) est évaluée par `ValueDrift` avec les
paramètres suivants :

| Type de colonne | Méthode (`method` / `evidently_method`) | Seuil | Effectif minimal | Comparaison | Sens |
|---|---|---|---|---|---|
| Numérique (variable) | `wasserstein` | `0,2` | 50 par lot | `>=` | `higher_is_more_drifted` |
| Probabilité (score) | `wasserstein` | `0,2` | 50 par lot | `>=` | `higher_is_more_drifted` |
| Catégorielle (variable ou classe prédite/segment) | `jensen_shannon` / `jensenshannon` | `0,15` | 50 par lot | `>=` | `higher_is_more_drifted` |

Wasserstein est la distance normalisée par l'écart-type de référence d'Evidently.
Le `DataSummaryPreset` enrichit le HTML (section `Dataset Summary`) ; seules les
métriques `ValueDrift` (configuration contenant `ValueDrift`) alimentent
`drift.columns` et `drift.global` du résumé JSON. `engine.metrics_computed`
compte les colonnes évaluées par `ValueDrift` ; `engine.summary_preset` vaut
`true`.

Statuts : `calcule` (valeur mesurée, `drifted` booléen, `evidently_test_status`),
`indisponible` (`score_absent`, `colonne_entierement_nulle`),
`non_evaluable` (effectif insuffisant, colonne constante ou vide). Une colonne
non évaluable n'entre ni dans le numérateur ni dans le dénominateur de la règle
globale.

Règle globale : part des colonnes évaluées de rôles `variable` et `score` dont
`drifted=true` (`part_colonnes_derivees`), seuil `>= 0,5`, minimum 2 colonnes
évaluées, sévérité haute. La colonne `label` (classe prédite/segment) est
exclue du calcul global mais peut déclencher `derive_classe_predite`.

Sévérités : dérive de variable `moyenne`, dérive de score `haute`, dérive de
classe prédite `moyenne`, dérive globale `haute`. Une dérive statistique décrit
un changement de distribution et **ne prouve pas** une baisse de performance :
elle ne déclenche jamais l'alerte `degradation_performance`. Si aucune colonne
n'est évaluable, un rapport Evidently vide est tout de même produit.

### 5.3 Performance observée (`performance`)

Seuils : `min_matured_samples = 30`, seuil de décision par défaut `0,5`
(surchargé par `threshold` du lot), minimum 2 classes observées. Une seule
classe observée suffit à rendre la classification `non_evaluable` avec
`reason = une_seule_classe` ; les métriques sont adaptées au type d'évaluation :

- binaire (probabilité) : matrice de confusion `tn, fp, fn, tp`, `accuracy`,
  `precision`, `recall`, `specificity`, `f1`, `roc_auc`, `brier_score`,
  `observed_rate`, `predicted_positive_rate`, `mean_predicted_event_probability`,
  `decision_threshold`, `score_orientation` (`probabilite_evenement` ou
  `probabilite_survie_inversee`). Une métrique au dénominateur nul est `null`
  (`precision` sans prédiction positive, `recall` sans positif observé,
  `specificity` sans prédiction négative) ; `f1` vaut `0.0` dès que l'effectif
  est non nul et qu'au moins une des deux composantes est indéfinie ou que leur
  somme est nulle (formule standard sinon), jamais `null` dans un lot évalué ;
- régression (CLV, revenu) : `mae`, `mse`, `rmse`, `r2` (motif
  `cible_constante_ou_effectif_insuffisant` si R² non calculable) ;
- multiclasse (segment) : `accuracy`, `macro_f1`, `per_class`, classes observées.

Couverture par lot : `score_rows`, `labels_file_rows`, `labeled_rows_matched`,
`date_connaissance_label_absente`, `horizon_non_atteint`, `label_inconnu`,
`matured_rows`, `score_absent_on_matured`, `evaluated_rows`,
`coverage_rate_evaluated_vs_batch`, `coverage_rate_matured_vs_matched`,
`coverage_rate_evaluated_vs_matured`. La comparaison entre lots fournit les
écarts `courant - référence` (`accuracy`, `precision`, `recall`, `f1`,
`macro_f1`, `roc_auc`, `brier_score`, `mae`, `rmse`, `r2`) et alimente la
règle de dégradation ci-dessous ; aucune décision de promotion n'en découle.

Statuts et motifs de `non_evaluable` : `verite_terrain_absente` (aucun
`--labels`), `aucun_label_apparie`, `date_connaissance_label_absente`,
`horizon_non_atteint`, `labels_indisponibles` (`label_inconnu`),
`aucun_label_mature`, `score_absent`, `colonne_entierement_nulle`,
`effectif_mature_insuffisant`, `une_seule_classe`. Libellé imposé dans ces cas :
`performance non évaluable` (`status_label`).

Provenance (`performance.provenance`) : en KKBox `churn_probability`, le bloc
`expires_at` expose `regle`, `fournies`, `deduites`, `horizon_jours` et
`date_connaissance_minimale` (`expires_at + 30 jours (J+31 apres
prediction_at)`), et `verifications` inclut
`expires_at_prediction_plus_un_jour` et
`coherence_expires_at_scores_variables`. Pour les autres sources, le bloc
`expires_at` est absent et `verifications` reste inchangé. En l'absence de
`--labels`, `performance.provenance` vaut `null`.

### 5.4 Dégradation de performance (`performance.degradation`)

Règle `degradation_performance` (sévérité `haute`, `enabled=true`,
`min_matured_samples=100`, `comparison=">="`,
`metric_direction="higher_is_more_degraded"`). Elle compare les métriques des
lots de référence et courant **uniquement** lorsque :

1. `performance.comparison.status == "calcule"` (labels séparés, matures à
   `as_of`, au moins 30 observations évaluées et métriques calculées pour les
   deux lots) ;
2. chaque lot compte au moins 100 observations évaluées (`evaluated_rows`).

La colonne `label` des lots n'entre jamais dans ce calcul. Pour chaque métrique
configurée, l'ampleur signée de la dégradation (`measured_value`, positive si
dégradation, arrondie à 6 décimales) est :

- `higher_is_better` : `reference - current` ;
- `lower_is_better` : `current - reference` ;
- forme `relative` : divisée par `abs(reference)` (métrique indisponible si la
  référence est nulle) ; forme `absolute` : sans division.

`degraded = measured_value >= threshold`. Une alerte est produite par métrique
dégradée.

| Évaluation | Métrique | `direction` | `form` | Seuil |
|---|---|---|---|---|
| `binary` | `roc_auc` | `higher_is_better` | `absolute` | `0,05` |
| `binary` | `accuracy` | `higher_is_better` | `absolute` | `0,15` |
| `binary` | `f1` | `higher_is_better` | `absolute` | `0,15` |
| `binary` | `brier_score` | `lower_is_better` | `absolute` | `0,05` |
| `regression` | `rmse` | `lower_is_better` | `relative` | `0,25` |
| `regression` | `mae` | `lower_is_better` | `relative` | `0,25` |
| `regression` | `r2` | `higher_is_better` | `absolute` | `0,10` |
| `multiclass` | `accuracy` | `higher_is_better` | `absolute` | `0,15` |
| `multiclass` | `macro_f1` | `higher_is_better` | `absolute` | `0,15` |

Statuts du bloc `performance.degradation` : `non_evaluable`, `non_detectee`,
`detectee`. Motifs de `non_evaluable` : `regle_desactivee` ; motif de
`performance.comparison` lorsque celui-ci n'est pas calculé
(`verite_terrain_absente`, `metriques_matures_insuffisantes`) ;
`effectif_mature_insuffisant` si un lot a moins de 100 observations évaluées ;
`aucune_metrique_comparable` si aucune métrique configurée n'est disponible.
Dans tous ces cas, `checks={}`, `triggered_metrics=[]` et aucune alerte.

Champs du bloc : `rule_id`, `enabled`, `evaluation`
(`binary|regression|multiclass`), `status`, `reason`, `min_matured_samples`,
`comparison`, `metric_direction`, `thresholds`, `reference_evaluated_rows`,
`current_evaluated_rows`, `checks`, `triggered_metrics`,
`unavailable_metrics`, `interpretation`. Chaque entrée de `checks.<metric>` :
`metric`, `direction`, `form`, `reference`, `current`,
`delta_courant_moins_reference`, `measured_value`, `threshold`, `comparison`,
`metric_direction`, `degraded`, `reference_evaluated_rows`,
`current_evaluated_rows`.

Alerte produite (une par métrique déclenchée) : `rule_id="degradation_performance"`,
`severity="haute"`, `resource_type="monitoring_performance"`,
`resource_id="<current_batch_id>:<metric>"`, `target_role="performance"`,
`target_name=<metric>`, `variable=null`, `score=<score_kind>`,
`method="comparaison_lots_matures"`, `measured_value=<ampleur>`,
`threshold=<seuil>`, `comparison=">="`, `report_ref.section="performance"`,
`report_ref.summary_path="/performance/degradation/checks/<metric>"`,
`alert_id = SHA-256("monitoring_rules_v1|degradation_performance|<source>|monitoring_performance|<batch_id>:<metric>")`.
Le message précise que le calcul repose sur des labels séparés et matures et ne
résulte pas d'une dérive statistique ; l'action exige une validation humaine et
rappelle qu'aucun réentraînement ni promotion automatique n'est déclenché.

## 6. Sorties

Dossier `--output-dir` obligatoire, refusé sous tout dépôt Git, y compris un
dépôt tiers englobant le chemin (`sortie_dans_depot`). Aucun horodatage
d'exécution n'est injecté : un rejeu produit les mêmes mesures, conclusions et
identifiants d'alerte ; `monitoring_summary.json` et `monitoring_alerts.json`
sont déterministes octet pour octet. Le HTML Evidently, lui, n'est pas
déterministe octet pour octet (son hash change entre deux exécutions à contenu
et taille équivalents). Les fichiers sont en UTF-8, fins de ligne LF.

**Préparation et publication (garanties).** Une fois toutes les validations
d'entrée, le registre T25 et les calculs terminés, le dossier de sortie est créé
et un dossier de staging dédié à l'exécution est ouvert dans le parent de la
destination (`tempfile.mkdtemp(prefix=".t26-monitoring-", dir=out_dir.parent)`,
même volume que la destination, hors dépôt Git). Les trois sorties y sont
entièrement produites puis contrôlées avant toute publication :

1. HTML Evidently écrit dans le staging (`snapshot.save_html`), relu, puis
   contrôlé avec le résumé et les alertes sérialisés par `_assert_no_identifiers`
   (aucun identifiant client des deux lots) ; une erreur HTML lève
   `rapport_html_impossible`, un refus de confidentialité
   `fuite_identifiant_client`, une erreur de sérialisation JSON
   `serialisation_impossible`, une erreur d'écriture `ecriture_impossible` ; la
   destination n'est pas modifiée et le staging est supprimé.
2. `_validate_staged_outputs` relit les trois fichiers du staging et vérifie :
   HTML non vide, commençant par `<!DOCTYPE html>`, identique au texte relu ;
   JSON identiques à la sérialisation, relisibles, avec `alerts`, `counts` et
   `status` cohérents entre résumé et alertes. Tout écart lève
   `publication_impossible` (`details={"step": "validation", "raison": ...}`).
3. `_publish_staged_outputs` prend un verrou inter-processus par destination
   (fichier `t26-monitoring-locks/<sha256(normcase(chemin résolu))>.lock` dans
   le dossier temporaire système, hors destination et hors dépôt ; `msvcrt`
   sous Windows, `flock` sous POSIX ; attente bornée à 300 s). Sous ce verrou,
   les trois fichiers existants éventuels sont sauvegardés dans
   `staging/backup` (échec → `publication_impossible`, `step="sauvegarde"`),
   puis remplacés séquentiellement dans l'ordre HTML, résumé, alertes via
   `os.replace` depuis le staging (même volume). En cas d'erreur pendant les
   remplacements, y compris après le premier fichier remplacé, tous les noms
   cibles sont restaurés depuis la sauvegarde (ou supprimés s'ils n'existaient
   pas avant) sans repasser par le remplacement faillible, puis
   `publication_impossible` est levée avec `step="publication"`, `file`,
   `error`, `published_before_echec`, `restauration_ok`,
   `restauration_erreurs` ; les autres fichiers de la destination (témoin, etc.)
   ne sont jamais modifiés.
4. Dans tous les cas, seul le staging de l'exécution courante est supprimé
   (`shutil.rmtree(staging, ignore_errors=True)` en `finally`) ; aucun dossier
   temporaire ne reste dans la destination ni dans son parent.

Deux exécutions concurrentes vers la même destination sont sérialisées par le
verrou : chaque ensemble publié (HTML + résumé + alertes) est cohérent et
correspond intégralement à l'une des deux exécutions, sans mélange. Limites :
la publication reste séquentielle fichier par fichier (pas d'atomicité
transactionnelle multi-fichiers au niveau du système de fichiers) ; une panne
totale de la machine ou un verrou externe (antivirus, sauvegarde) entre deux
remplacements peut nécessiter une relance ; le rollback suppose que la
destination reste accessible en écriture.

| Fichier | Schéma | Contenu |
|---|---|---|
| `evidently_report.html` | Rapport EvidentlyAI 0.7.23 | Rapport HTML autonome : `Dataset Summary` (statistiques par colonne via `DataSummaryPreset`) et `Value Drift` (Wasserstein / Jensen-Shannon), ouvrable dans un navigateur ; tailles mesurées : 3 890 164 à 3 890 763 octets pour 6 colonnes (démo KKBox, 240 lignes) ; > 5 Mo pour 191 colonnes (AmEx, 160 lignes, `test_14`) ; aucune ligne client |
| `monitoring_summary.json` | `monitoring_summary_v1` | `status` (`sans_alerte|alerte`), `rule_version`, `rule_fingerprint`, `source`, `score_kind`, `data_origin`, `model_version`, `feature_version`, `period`, `population`, `batches`, `registry`, `rules_snapshot`, `quality`, `distributions`, `drift`, `performance` (dont `degradation`), `engine` (dont `summary_preset: true`), `alerts`, `alert_counts`, `outputs` |
| `monitoring_alerts.json` | `monitoring_alerts_v1` | `schema_version`, `rule_version`, `rule_fingerprint`, `status`, `source`, `score_kind`, `counts`, `alerts` |

### 6.1 Alertes

Chaque alerte reprend les champs T24 (`alert_id`, `rule_id`, `rule_version`,
`rule_fingerprint`, `severity`, `status`, `source`, `resource_type`,
`resource_id`, `customer_key`, `title`, `message`, `occurred_at`, `details`,
`is_simulated`) et ajoute les champs T26/T27 : `period` (`batch_id`,
`batch_role`, `start`, `end`, `reference_batch_id`, `current_batch_id`),
`target_role`, `target_name`, `variable`, `score`, `method`, `measured_value`,
`threshold`, `comparison`, `action`, `report_ref` (`html`, `summary`, `alerts`,
`section`, `summary_path`, `target`). `alert_id` = SHA-256 de
`rule_version|rule_id|source|resource_type|resource_id`, comme T24 ; `rule_version`
et `rule_fingerprint` sont dérivés des règles actives (par défaut
`monitoring_rules_v1`). `occurred_at` est dérivé de `period_end` du lot
concerné (déterminisme).
`customer_key` reste nul ; aucun identifiant client n'entre dans `details`.
`report_ref.section` vaut `drift`, `quality` ou `performance` ;
`resource_type` vaut `monitoring_metrique`, `monitoring_lot`,
`monitoring_derive_globale` ou `monitoring_performance`.

| `rule_id` | Sévérité | Origine | Déclenchement |
|---|---|---|---|
| `derive_variable` | moyenne | T26 | `ValueDrift` d'une variable `>=` seuil |
| `derive_score` | haute | T26 | `ValueDrift` du score `>=` seuil |
| `derive_classe_predite` | moyenne | T26 | `ValueDrift` de la colonne `label` (classe prédite/segment) `>=` seuil |
| `derive_globale` | haute | T26 | Part des colonnes évaluées `variable`/`score` dérivées `>= 0,5` (min 2 évaluées) |
| `effectif_insuffisant` | moyenne | T26 | `row_count < 50` |
| `taux_valeurs_manquantes_depasse` | moyenne | T26 | Lot courant : taux de manquants `> 0,05` et hausse `> 0,05` sur la référence |
| `colonne_entierement_nulle` | haute | T26 | Colonne de score ou surveillée à 100 % nulle |
| `score_absent` | haute | T26 | Score absent du lot |
| `degradation_performance` | haute | T26 | Baisse observée sur labels séparés et matures `>=` seuil, lots >= 100 observations évaluées chacun (une alerte par métrique) |

Sévérités : `haute`, `moyenne`, `basse` ; tri par sévérité puis règle, ressource
et `alert_id`. Les 9 règles sont versionnées dans `monitoring_rules.json`
(empreinte dans chaque alerte) ; `alerts_rules.json` de T24 n'est pas modifié.
Les alertes T24-T26 sont compatibles par leurs champs communs ; leur
persistance/exposition HTTP reste hors T26.

### 6.2 Sortie standard de la CLI

- Succès : `monitoring_cli_result_v1` (`status`, `exit_code`, `rule_version`,
  `rule_fingerprint`, `source`, `score_kind`, `data_origin`, `model_version`,
  `registry_status`, `alert_counts`, `alerts`, `output_dir`, `files`,
  `message`).
- Erreur technique/entrée invalide : `monitoring_error_v1` (`status`
  `invalide|erreur_technique`, `exit_code: 2`, `rule_version`, `error: {code,
  message, details?}`), écrit sur la sortie standard, sans fichier HTML/JSON de
  succès.
- Codes de sortie : `0` succès sans alerte, `1` succès avec alerte(s) métier
  (dérive, qualité ou dégradation de performance), `2` entrée
  invalide/population incompatible/registre T25 invalide ou indisponible ou
  incompatible/erreur technique. Une alerte métier est donc distinguée d'une
  erreur technique.

Principaux codes d'erreur : `lot_vide`, `colonne_obligatoire_absente`,
`colonne_entierement_nulle`, `valeur_hors_domaine`, `valeur_non_finie`,
`type_invalide`, `doublons_cles`, `cle_client_invalide`, `date_invalide`,
`date_sans_fuseau`, `melange_lots`, `lot_incompatible`, `jointure_incompatible`,
`probabilite_hors_domaine`, `categorie_hors_domaine`, `source_inconnue`,
`source_incompatible`, `type_score_inconnu`, `score_incompatible`,
`provenance_absente`, `provenance_incompatible`, `definition_score_absente`,
`versions_incompatibles`, `unite_incompatible`, `horizon_incompatible`,
`metadonnee_incompatible`, `fuite_temporelle`, `periodes_incompatibles`,
`schema_incompatible`, `lots_identiques`, `sortie_dans_depot`,
`sortie_invalide`, `fichier_introuvable`, `format_non_supporte`,
`lecture_impossible`, `registre_invalide`, `registre_indisponible`,
`modele_absent_registre`, `registre_ambigu`, `registre_incompatible`,
`calcul_derive_impossible`, `evidently_indisponible`,
`rapport_evidently_impossible`, `rapport_html_impossible`,
`fuite_identifiant_client`, `ecriture_impossible`, `expires_at_incoherente`,
`serialisation_impossible`, `publication_impossible`. Les erreurs de
publication (`serialisation_impossible`, `publication_impossible`, cette
dernière avec `details.step` = `validation|preparation|verrou|sauvegarde|publication`)
sortent en code 2 via `MonitoringEngineError` ; les noms de fichiers, formats
JSON et codes CLI `0/1/2` sont inchangés.

## 7. Contrat de sortie pour T27 (Prometheus/Grafana)

T26 ne déploie ni collecteur, ni endpoint `/metrics`, ni tableau de bord. T27
peut consommer `monitoring_summary.json` et `monitoring_alerts.json` sans
transformation :

- `monitoring_summary_v1.status` → jauge/état `t26_monitoring_run_status`
  (`1` sans alerte, `2` avec alerte) étiquetée par `source`, `score_kind`,
  `model_version`, `data_origin` ;
- `alert_counts` et chaque entrée de `alerts` → compteurs par `severity`,
  `rule_id`, `source`, `target_role` ; `alert_id` sert de clé stable de
  déduplication et de corrélation ; `period.end` permet de dater l'alerte ;
- `drift.columns.<cible>.measured_value`, `threshold`, `status` → jauges
  `t26_drift_value` / `t26_drift_threshold` par variable/score, avec `status`
  en étiquette (ne pas exposer une valeur numérique quand `status != calcule`) ;
- `drift.global.share` → jauge `t26_drift_global_share` ;
- `quality.current.columns.<col>.missing_rate`, `distributions.score_availability`
  → jauges de qualité/disponibilité ;
- `performance.<lot>.metrics.*` et `performance.comparison` → jauges
  indicatives, uniquement quand `status == calcule` ; `status` et `reason`
  restent exposés en étiquettes pour distinguer « non évaluable » de zéro ;
- `performance.degradation.status`, `checks.<metric>.measured_value`,
  `checks.<metric>.threshold` et `triggered_metrics` → jauges/états de
  dégradation par métrique (n'exposer `measured_value` que si la métrique est
  présente dans `checks`), avec `rule_id="degradation_performance"` dans les
  compteurs d'alertes ;
- `registry.status` (`non_configure|verifie`) → étiquette de disponibilité de la
  vérification T25, sans exposer de chemin de base ni d'identifiant.

Les rapports HTML ne doivent pas être servis par Prometheus ; ils peuvent être
archivés hors dépôt par T27. Toute action de réentraînement ou de promotion
déclenchée à partir de ces signaux doit passer par une validation humaine et le
registre T25 (`models/lifecycle`) ; T26 n'écrit jamais dans MLflow.

## 8. Limites connues

- Quatre sources sont exécutées de bout en bout dans les tests sur lots
  synthétiques (KKBox, Banque, Telco, AmEx), y compris la régression CLV
  (`telco/revenue_clv`, lot synthétique, horizon `12 mois`). En preuve locale
  réelle, seule la Banque T15 observée est disponible (50 000 lignes par lot,
  sans labels de vérité terrain). Le lot KKBox synthétique local historique
  (`<dossier-hors-depot>/churn`, 60 lignes par lot, 360 labels)
  porte les anciennes hypothèses (`expires_at - prediction_at = 10 jours`,
  `label_known_at - expires_at = 30 jours`) et est refusé par la règle stricte
  (`expires_at_incoherente`, 360 violations, code 2, aucune sortie) ; il n'a
  pas été modifié. Les parcours KKBox matures/précoces/dérive sont couverts par
  les tests `test_19` à `test_25` et par la démo alignée. Aucun lot local
  AmEx, Telco ou CLV **observé** n'a été exécuté (des lots synthétiques locaux
  de contrôle de non-régression existent hors dépôt et ne constituent pas des
  preuves observées).
- Le registre T25 est vérifié uniquement en lecture depuis une base SQLite locale
  (`mlflow_sqlite`) ; pas de serveur MLflow distant, pas d'accès aux artefacts,
  pas de contrôle d'historique. La résolution exige `run_id == model_version` et
  une version unique pour ce run (sinon `registre_ambigu` ou
  `modele_absent_registre`). Un écart de `decision_version` et une
  `data_origin` absente du registre ne sont que des avertissements ; `source`
  et `feature_version` sont bloquants, et `data_origin` est bloquant lorsqu'il
  est déclaré dans le registre et divergent du lot.
- Pas de lecture directe de DuckDB/Gold : les fichiers doivent porter
  `model_version` (ou `rule_version`), `data_origin`, `feature_version` ou les
  recevoir en options.
- Pas d'historique ni de tendance multi-lots, pas de planification, pas de
  notification ; l'alerting continu est laissé à T27.
- Le rapport HTML Evidently combine `DataSummaryPreset` et `ValueDrift` ; la
  qualité détaillée, les distributions, la performance et la dégradation sont
  dans le résumé JSON. Sa taille croît avec le nombre de colonnes
  (3,9 Mo environ pour les 6 colonnes de la démo, plus de 5 Mo pour les
  191 colonnes AmEx). Il n'est pas
  déterministe octet pour octet (hash différent à taille égale) ; le
  déterminisme contractuel porte sur `monitoring_summary.json` et
  `monitoring_alerts.json`. Le rendu a été contrôlé dans le navigateur intégré
  (Chromium) sur 7 rapports le 25/12/2026, avant la correction des manquants (5 démo,
  Banque observée, Telco CLV ; le HTML AmEx local n'a pas été ouvert) :
  chargement complet, DOM rendu, `Dataset Summary` et widgets de dérive
  visibles, seule erreur console un 404 `favicon.ico` ; aucun contrôle pixel ni
  accessibilité.
- Publication multi-fichiers : le staging, la validation préalable, le verrou
  par destination et le rollback protègent le dernier ensemble valide en cas
  d'échec applicatif ou d'erreur de remplacement (testés dans `test_26`) et
  empêchent le mélange de deux exécutions concurrentes (`test_27`). Il ne
  s'agit pas d'une transaction atomique multi-fichiers du système de
  fichiers : un arrêt brutal de la machine entre deux remplacements, ou une
  impossibilité de restaurer la destination (droits, verrou externe), peut
  laisser un ensemble incomplet ; le verrou est local à la machine
  (dossier temporaire système) et n'orchestre pas plusieurs machines.
- Les seuils sont calibrés pour des lots d'au moins 50 lignes (minimum 30
  labels matures pour les métriques, 100 observations évaluées par lot pour
  l'alerte de dégradation) ; sur des lots plus petits, les mesures sont marquées
  `non_evaluable` ou `effectif_insuffisant` plutôt qu'interprétées.
- La règle `degradation_performance` applique des seuils fixes (absolus ou
  relatifs) sans test de significativité statistique et ne couvre que les
  métriques configurées ; elle signale une dégradation observée à investiguer,
  sans établir de causalité ni déclencher de réentraînement ou de promotion.
- `label_known_at` est obligatoire pour évaluer la maturité : sans cette date,
  la performance et la dégradation restent « non évaluable » même si les labels
  existent.
