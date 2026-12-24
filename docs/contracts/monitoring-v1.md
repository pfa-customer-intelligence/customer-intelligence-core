# Contrat T26 — Surveillance des données et modèles (v1)

Statut : proposition à valider par le chef d'équipe. Ce contrat fixe les entrées,
les contrôles, les paramètres versionnés, les sorties et le format attendu par T27.
Le module `infra/monitoring/` est isolé du backend (ni FastAPI, ni DuckDB, ni
MLflow) ; ses dépendances sont dans `infra/monitoring/requirements.txt`
(`evidently==0.7.23`, API vérifiée par exécution réelle sur Python 3.12.10).

## 1. Périmètre

- Qualité des lots : schéma, types, colonnes obligatoires, effectifs, doublons de
  clés, valeurs manquantes, valeurs non finies, domaines publiés.
- Distributions : résumés numériques, fréquences catégorielles, distribution du
  score, disponibilité du score (0 est une mesure réelle, distinct d'`indisponible`).
- Dérive EvidentlyAI `ValueDrift` par variable, score et classe prédite/segment,
  avec règle d'alerte globale.
- Performance observée uniquement depuis un fichier `--labels` séparé, daté
  (`label_known_at`) et mature à `--as-of` ; sinon « performance non évaluable »
  avec motif explicite. La colonne `label` d'un lot ou d'un export
  `app_read.model_metrics` est une classe prédite ou un segment, **jamais une
  vérité terrain**.
- Sorties : rapport HTML Evidently consultable, résumé JSON et alertes JSON,
  toujours dans un dossier **hors du dépôt Git**.
- Hors périmètre : planification, collecte continue, stockage d'historique,
  Prometheus/Grafana et alerting externe (T27), réentraînement et promotion
  automatiques (toute décision reste soumise à validation humaine).

## 2. Fichiers du module

| Fichier | Rôle |
|---|---|
| `infra/monitoring/monitoring_rules.json` | Paramètres centralisés `monitoring_rules_v1` (seuils, méthodes, sens des métriques, catalogue des 8 règles d'alerte) |
| `infra/monitoring/config.py` | Chargement, validation et empreinte SHA-256 canonique des règles |
| `infra/monitoring/contracts.py` | Contrats des 4 sources, des 10 types de score et des alias de labels |
| `infra/monitoring/inputs.py` | Lecture Parquet/CSV/JSON, sélection de lot, validation, jointure variables/scores, compatibilité des populations |
| `infra/monitoring/quality.py` | Qualité, distributions, disponibilité du score, alertes qualité |
| `infra/monitoring/drift.py` | Moteur Evidently `ValueDrift`, statuts par colonne, règle globale, fallback rapport vide |
| `infra/monitoring/performance.py` | Labels séparés, maturité, couverture, métriques binaires/régression/multiclasse |
| `infra/monitoring/alerts.py` | Alertes compatibles T24 + champs T26/T27, identifiant stable |
| `infra/monitoring/report.py` | Orchestration, validation du dossier de sortie, écriture HTML/JSON, contrôle d'absence d'identifiants |
| `infra/monitoring/cli.py` | CLI `python -m infra.monitoring.cli`, codes de sortie 0/1/2 |
| `infra/monitoring/demo.py` | Démonstration déterministe `python -m infra.monitoring.demo` |
| `infra/monitoring/test_monitoring.py` | 14 tests automatisés (scénarios 1 à 8, intégration Evidently réelle, contrats, métriques, alertes) |

## 3. Contrats des sources et des scores

Les types de score reprennent exactement `MODEL_KINDS` de
`app/backend/app/model_metrics.py` (`app_read.model_metrics`, colonnes
`customer_key, source, batch_id, kind, as_of, value, version, data_origin,
unit, horizon, label, reason`) ; les listes de variables sont contrôlées par
les tests contre `models/default/contract.py`, `models/survival/dataset.py` et
les contrats `docs/contracts/kkbox-feast-v1.md`, `segmentation-v1.md`.

| Source | `feature_version` | Variables surveillées | Scores contractuels (`unit`, horizon, évaluation) |
|---|---|---|---|
| `kkbox` | `kkbox_behavior_v1` | 4 numériques : `transaction_count_30d`, `paid_amount_30d`, `listening_days_30d`, `listening_seconds_30d` | `churn_probability` (`ratio`, `30 jours après expiration`, binaire) ; `revenue_clv`, `margin_clv` (`source`, horizon mensuel optionnel, régression) ; `monthly_revenue` (`source`, `1 mois`, régression) ; `risk_value_segment` (`catégorie`, multiclasse) |
| `amex` | `amex_default_features_v1` | 178 numériques (`n_statements` + 177 features) et 11 catégorielles (`D_63`, `D_64`, `D_66`, `D_68`, `B_30`, `B_38`, `D_114`, `D_116`, `D_117`, `D_120`, `D_126`), soit 188 features + `n_statements` | `default_probability` (`ratio`, `120 jours`, binaire) |
| `telco` | `survival_features_v1` | 23 numériques et 5 catégorielles (`Contract`, `Gender`, `Internet Type`, `Offer`, `Payment Method`) | `survival_3m/6m/12m` (`ratio`, `3/6/12 mois`, binaire, probabilité de survie inversée `1 - score` pour l'événement) ; `revenue_clv`, `margin_clv`, `monthly_revenue` (`source`, régression) ; `segment` (`catégorie`, multiclasse) |
| `bank` | `bank_activity_v1` | 5 numériques issues de la règle T15 : `recency_days`, `operations_30d`, `active_days_30d`, `categories_30d`, `history_days` | `segment` (`catégorie`, `30 jours`, multiclasse ; segments autorisés `frequent`, `occasional`, `no_recent_activity`, `no_history`) |

Couverture des preuves : le parcours de bout en bout (CLI, Evidently, HTML, JSON,
alertes, performance) est exécuté et testé sur `kkbox` / `churn_probability`,
seule source disposant de lots locaux (synthétiques, `data_origin=synthetic`).
Les contrats AmEx et Telco sont vérifiés contre les constantes du dépôt ; la
Banque est vérifiée contre `docs/contracts/segmentation-v1.md` ; les contrats
CLV sont alignés sur `docs/contracts/clv-v1.md` (horizon mensuel optionnel,
unité `source`, aucune CLV bancaire ni AmEx). Aucun lot local AmEx, Telco ou
Banque n'a été exécuté dans T26 ; aucun chiffre ne leur est attribué.

## 4. Entrées

### 4.1 Fichiers de variables (`--reference`, `--current`)

Formats : Parquet, CSV ou JSON (tableau d'objets), lus avec pandas/pyarrow.
Colonnes obligatoires : `customer_key` (préfixe `<source>:`), `prediction_at`
(UTC avec fuseau) et toutes les variables du contrat de la source. Un lot vide,
une colonne obligatoire absente, une colonne obligatoire entièrement nulle, un
doublon `(customer_key, prediction_at)`, une clé sans préfixe de source, une
valeur non numérique/non finie ou hors domaine publié (KKBox : compteurs et
montants `>= 0`, `listening_days_30d` dans `[0, 30]`) sont refusés (code 2).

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

- sortie native T11/T14/T15 : colonnes `customer_key`, `prediction_at`,
  `batch_id`, colonne de score (`probability`, `risk_class`, `segment`, etc. ;
  `--score-column` pour lever une ambiguïté), `model_version`, `data_origin`,
  `horizon`, `unit`, `threshold`, `decision_version`, `expires_at`,
  `eligibility_reason` et colonnes de motifs ;
- export `app_read.model_metrics` : `customer_key, source, batch_id, kind, as_of,
  value, label, unit, horizon, version, data_origin, reason` ; `label` est une
  classe prédite, jamais la vérité terrain. `--score-column` explicite absent
  est refusé (`colonne_obligatoire_absente`).

La jointure se fait strictement sur `(customer_key, prediction_at)`. Les scores
sans clé correspondante ne sont tolérés que s'ils portent un motif
d'inéligibilité explicite (ex. `no_expiration_context`), comptés dans
`dropped_score_reasons` ; sinon `jointure_incompatible`. Une probabilité hors
`[0, 1]`, une catégorie hors domaine ou des scores vides sont refusés
(`probabilite_hors_domaine`, `categorie_hors_domaine`, `lot_vide`).
Une colonne de score entièrement nulle est acceptée comme exécution réussie
avec alerte `colonne_entierement_nulle` et statut `indisponible` (distinct de
`score_absent` quand aucun score n'est fourni).

### 4.3 Labels séparés (`--labels`)

Fichier séparé (Parquet/CSV/JSON) avec `customer_key`, `prediction_at`, une
colonne cible parmi les alias du contrat (`is_churn`, `target`, `Churn`,
`observed_outcome`, `segment`, etc.), `label_known_at` (UTC avec fuseau) et
optionnellement `expires_at`, `source`, `data_origin`, `label_version`.
`label_known_at` absent : toutes les lignes appariées sont classées
`date_connaissance_label_absente` et la performance est `non_evaluable` (pas de
refus technique). Doublons, clé sans préfixe, ou métadonnées déclarées
contradictoires avec les lots (`source`, `data_origin`) : refus (code 2).

Contrôles temporels : `label_known_at >= prediction_at`, `label_known_at >=
expires_at`, et si `expires_at` et un horizon contractuel en jours sont connus,
`label_known_at >= expires_at + horizon` (ex. KKBox : 30 jours après
expiration). Toute violation est refusée (`fuite_temporelle`,
`horizon_incompatible`). La maturité est évaluée ligne à ligne :
`label_known_at <= as_of`, valeur observée renseignée. `--as-of` doit porter un
fuseau (`date_sans_fuseau`) ; par défaut, la date de fin de période du lot
courant est utilisée lorsque `--labels` est fourni.

## 5. Contrôles, seuils et statuts

Tous les paramètres vivent dans `monitoring_rules.json` (version
`monitoring_rules_v1`, empreinte SHA-256 `f9853d218e843de9b47a1e70dae3ef0c3784fecad7365eb2f69a21b1e954b2fe`
reportée dans chaque résumé et chaque alerte). Une métrique dont la valeur est
`0` est une mesure réelle (`statut=calcule`), jamais une indisponibilité.

### 5.1 Qualité (`quality`)

| Contrôle | Règle | Sévérité |
|---|---|---|
| Schéma | colonnes obligatoires présentes, clés uniques, préfixe source, dates UTC | refus code 2 |
| Effectif | `row_count < min_rows` (50) | alerte `effectif_insuffisant`, moyenne |
| Manquants | taux de valeurs manquantes `> 0,05` (5 %) par colonne surveillée | alerte `taux_valeurs_manquantes_depasse`, moyenne |
| Colonne tout nulle | taux `== 1,0` | alerte `colonne_entierement_nulle`, haute (score) ou refus code 2 (variable obligatoire) |
| Score absent | aucun fichier de score ou score non trouvé | alerte `score_absent`, haute, statut `indisponible` |
| Non finis / domaines | `inf`, `-inf`, bornes publiées | refus code 2 |
| Doublons de clés | `(customer_key, prediction_at)` dupliqué | refus code 2 |

Chaque colonne expose `status` (`calcule|indisponible|non_evaluable`), `reason`,
`missing_count`, `missing_rate`, `availability_rate`, `non_finite_count`,
`all_null`, `distinct_count`, et pour le score `all_null`, `reason`. Les
distributions donnent moyenne, écart-type, min, p05, p25, médiane, p75, p95,
max pour les numériques, effectifs et parts des catégories principales pour les
catégorielles, et `score_availability` (statut, motif, disponible/total/taux)
par lot.

### 5.2 Dérive Evidently (`drift`)

Moteur : EvidentlyAI `0.7.23`, `Report(metrics=[ValueDrift(...)], include_tests=True)`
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
les messages et actions le rappellent explicitement. Si aucune colonne n'est
évaluable, un rapport Evidently vide est tout de même produit.

### 5.3 Performance observée (`performance`)

Seuils : `min_matured_samples = 30`, seuil de décision par défaut `0,5`
(surchargé par `threshold` du lot), minimum 2 classes observées. Une seule
classe observée suffit à rendre la classification `non_evaluable` avec
`reason = une_seule_classe` ; les métriques sont adaptées au type d'évaluation :

- binaire (probabilité) : matrice de confusion `tn, fp, fn, tp`, `accuracy`,
  `precision`, `recall`, `specificity`, `f1`, `roc_auc`, `brier_score`,
  `observed_rate`, `predicted_positive_rate`, `mean_predicted_event_probability`,
  `decision_threshold`, `score_orientation` (`probabilite_evenement` ou
  `probabilite_survie_inversee`) ;
- régression (CLV, revenu) : `mae`, `mse`, `rmse`, `r2` (motif
  `cible_constante_ou_effectif_insuffisant` si R² non calculable) ;
- multiclasse (segment) : `accuracy`, `macro_f1`, `per_class`, classes observées.

Couverture par lot : `score_rows`, `labels_file_rows`, `labeled_rows_matched`,
`date_connaissance_label_absente`, `horizon_non_atteint`, `label_inconnu`,
`matured_rows`, `score_absent_on_matured`, `evaluated_rows`,
`coverage_rate_evaluated_vs_batch`, `coverage_rate_matured_vs_matched`,
`coverage_rate_evaluated_vs_matured`. La comparaison entre lots fournit les
écarts `courant - référence` à titre indicatif, sans alerte automatique ni
décision de promotion.

Statuts et motifs de `non_evaluable` : `verite_terrain_absente` (aucun
`--labels`), `aucun_label_apparie`, `date_connaissance_label_absente`,
`horizon_non_atteint`, `labels_indisponibles` (`label_inconnu`),
`aucun_label_mature`, `score_absent`, `colonne_entierement_nulle`,
`effectif_mature_insuffisant`, `une_seule_classe`. Libellé imposé dans ces cas :
`performance non évaluable` (`status_label`).

## 6. Sorties

Dossier `--output-dir` obligatoire, refusé sous tout dépôt Git
(`sortie_dans_depot`) ; écrit après toutes les validations. Aucun horodatage
d'exécution n'est injecté : un rejeu produit les mêmes mesures, conclusions et
identifiants d'alerte. Les fichiers sont en UTF-8, fins de ligne LF.

| Fichier | Schéma | Contenu |
|---|---|---|
| `evidently_report.html` | Rapport EvidentlyAI 0.7.23 | Rapport HTML autonome `Value Drift` (Wasserstein / Jensen-Shannon), ouvrable dans un navigateur ; ~3,8 Mo ; aucune ligne client |
| `monitoring_summary.json` | `monitoring_summary_v1` | `status` (`sans_alerte|alerte`), `rule_version`, `rule_fingerprint`, `source`, `score_kind`, `data_origin`, `model_version`, `feature_version`, `period`, `population`, `batches`, `rules_snapshot`, `quality`, `distributions`, `drift`, `performance`, `engine`, `alerts`, `alert_counts`, `outputs` |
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
`rule_version|rule_id|source|resource_type|resource_id`, comme T24.
`occurred_at` est dérivé de `period_end` du lot concerné (déterminisme).
`customer_key` reste nul ; aucun identifiant client n'entre dans `details`.

| `rule_id` | Sévérité | Origine | Déclenchement |
|---|---|---|---|
| `derive_variable` | moyenne | T26 | `ValueDrift` d'une variable `>=` seuil |
| `derive_score` | haute | T26 | `ValueDrift` du score `>=` seuil |
| `derive_classe_predite` | moyenne | T26 | `ValueDrift` de la colonne `label` (classe prédite/segment) `>=` seuil |
| `derive_globale` | haute | T26 | Part des colonnes évaluées `variable`/`score` dérivées `>= 0,5` (min 2 évaluées) |
| `effectif_insuffisant` | moyenne | T26 | `row_count < 50` |
| `taux_valeurs_manquantes_depasse` | moyenne | T26 | Taux de manquants `> 0,05` |
| `colonne_entierement_nulle` | haute | T26 | Colonne de score ou surveillée à 100 % nulle |
| `score_absent` | haute | T26 | Score absent du lot |

Sévérités : `haute`, `moyenne`, `basse` ; tri par sévérité puis règle, ressource
et `alert_id`. Les 8 règles sont versionnées dans `monitoring_rules.json`
(empreinte dans chaque alerte) ; `alerts_rules.json` de T24 n'est pas modifié.
Les alertes T24-T26 sont compatibles par leurs champs communs ; leur
persistance/exposition HTTP reste hors T26.

### 6.2 Sortie standard de la CLI

- Succès : `monitoring_cli_result_v1` (`status`, `exit_code`, `rule_version`,
  `rule_fingerprint`, `source`, `score_kind`, `data_origin`, `model_version`,
  `alert_counts`, `alerts`, `output_dir`, `files`, `message`).
- Erreur technique/entrée invalide : `monitoring_error_v1` (`status`
  `invalide|erreur_technique`, `exit_code: 2`, `rule_version`, `error: {code,
  message, details?}`), écrit sur la sortie standard, sans fichier HTML/JSON de
  succès.
- Codes de sortie : `0` succès sans alerte, `1` succès avec alerte(s) métier,
  `2` entrée invalide/population incompatible/erreur technique. Une alerte
  métier est donc distinguée d'une erreur technique.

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
`lecture_impossible`, `calcul_derive_impossible`, `evidently_indisponible`,
`rapport_evidently_impossible`, `rapport_html_impossible`,
`fuite_identifiant_client`, `ecriture_impossible`.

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
  restent exposés en étiquettes pour distinguer « non évaluable » de zéro.

Les rapports HTML ne doivent pas être servis par Prometheus ; ils peuvent être
archivés hors dépôt par T27. Toute action de réentraînement ou de promotion
déclenchée à partir de ces signaux doit passer par une validation humaine et le
registre T25 (`models/lifecycle`) ; T26 n'écrit jamais dans MLflow.

## 8. Limites connues

- Seule la source KKBox dispose de lots locaux (synthétiques) exécutés de bout
  en bout ; les autres sources sont contractualisées et vérifiées par tests,
  sans jeu local T26.
- Pas de lecture directe de DuckDB/Gold ni de MLflow : les fichiers doivent
  porter `model_version`, `data_origin`, `feature_version` ou les recevoir en
  options ; la correspondance avec les versions enregistrées T25 n'est pas
  contrôlée automatiquement.
- Pas d'historique ni de tendance multi-lots, pas de planification, pas de
  notification ; l'alerting continu est laissé à T27.
- Le rapport HTML Evidently couvre `ValueDrift` ; qualité, distributions et
  performance sont dans le résumé JSON.
- Les seuils sont calibrés pour des lots d'au moins 50 lignes (minimum 30
  labels matures) ; sur des lots plus petits, les mesures sont marquées
  `non_evaluable` ou `effectif_insuffisant` plutôt qu'interprétées.
- La comparaison de performance est indicative et ne déclenche pas d'alerte
  dans `monitoring_rules_v1` ; toute baisse doit être confirmée par un humain
  sur des labels matures.
- `label_known_at` est obligatoire pour évaluer la maturité : sans cette date,
  la performance reste « non évaluable » même si les labels existent.
