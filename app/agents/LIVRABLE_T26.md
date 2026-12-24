# Livrable T26 — Surveillance des données et modèles (EvidentlyAI)

Statut : **prêt pour relecture** (démonstration EvidentlyAI réelle exécutée,
rapport HTML et alerte vérifiés). Contrat proposé :
[monitoring-v1](../../docs/contracts/monitoring-v1.md). Module :
[infra/monitoring](../../infra/monitoring/README.md).

## Périmètre

- Module de surveillance isolé du backend (`infra/monitoring/`), dépendances
  dédiées dans `infra/monitoring/requirements.txt` (`evidently==0.7.23`).
  `app/backend/requirements.txt`, le backend, le frontend et les modèles ne sont
  pas modifiés.
- Contrôles de qualité et distributions (schéma, types, colonnes obligatoires,
  effectifs, doublons, manquants, non finis, domaines publiés), disponibilité du
  score (0 = mesure réelle, distinct d'`indisponible`).
- Dérive EvidentlyAI `ValueDrift` par variable, score et classe prédite/segment,
  paramètres centralisés et versionnés (`monitoring_rules_v1`, empreinte
  SHA-256 `f9853d218e843de9b47a1e70dae3ef0c3784fecad7365eb2f69a21b1e954b2fe`),
  règle globale d'alerte.
- Performance observée uniquement depuis des labels séparés, datés
  (`label_known_at`) et matures à `--as-of` ; sinon « performance non évaluable »
  avec motif. La colonne `label` d'un lot ou d'un export `app_read.model_metrics`
  est une classe prédite ou un segment, jamais une vérité terrain.
- Sorties hors dépôt Git : rapport HTML Evidently, résumé JSON
  (`monitoring_summary_v1`), alertes JSON (`monitoring_alerts_v1`) au format T24
  enrichi T26/T27. CLI avec codes `0` (succès sans alerte), `1` (succès avec
  alerte métier), `2` (entrée invalide ou erreur technique).
- Démonstration déterministe (`python -m infra.monitoring.demo`, graine
  `20261224`, 240 lignes synthétiques KKBox) ; aucun réentraînement ni promotion
  automatique (validation humaine).

## Fichiers

| Fichier | Rôle |
|---|---|
| `infra/__init__.py`, `infra/monitoring/__init__.py` | Paquet, version `1.0.0`, exposition des règles |
| `infra/monitoring/monitoring_rules.json` | Seuils, méthodes, sens des métriques, statuts et catalogue des 8 règles d'alerte T26 |
| `infra/monitoring/config.py` | Chargement/validation des règles, empreinte canonique SHA-256 |
| `infra/monitoring/contracts.py` | 4 sources (`kkbox`, `amex`, `telco`, `bank`), 10 types de score alignés sur `MODEL_KINDS`, alias de labels |
| `infra/monitoring/inputs.py` | Lecture Parquet/CSV/JSON, sélection de lot, validation, jointure, compatibilité des populations, refus explicites |
| `infra/monitoring/quality.py` | Schéma, qualité par colonne, distributions, disponibilité du score, findings qualité |
| `infra/monitoring/drift.py` | `ValueDrift` Evidently par colonne, statuts/motifs, règle globale, rapport vide de repli |
| `infra/monitoring/performance.py` | Labels séparés, maturité/as_of, couverture, métriques binaires/régression/multiclasse, provenance |
| `infra/monitoring/alerts.py` | `alert_id` SHA-256 déterministe (convention T24), champs T24 + T26/T27, tri |
| `infra/monitoring/report.py` | Orchestration, refus de sortie dans le dépôt, écriture HTML/JSON, contrôle d'absence d'identifiants |
| `infra/monitoring/cli.py` | CLI et codes de sortie 0/1/2, `monitoring_cli_result_v1` / `monitoring_error_v1` |
| `infra/monitoring/demo.py` | Démo reproductible 4 scénarios + `demo_result.json` |
| `infra/monitoring/test_monitoring.py` | 14 tests automatisés |
| `infra/monitoring/requirements.txt` | Dépendances isolées : `evidently==0.7.23`, `pandas==2.3.3`, `numpy==2.5.5`, `scipy==1.18.1`, `scikit-learn==1.10.0`, `pyarrow==25.0.1`, `pytest==8.3.4` |
| `infra/monitoring/README.md` | Guide court d'installation, commandes, sorties, limites |
| `docs/contracts/monitoring-v1.md` | Contrat T26 : entrées, seuils, statuts, sorties, contrat T27 |

## Installation et commandes (PowerShell, racine du dépôt)

```powershell
python -m venv C:\Users\eibar\code\pfa-ci\.venv-t26
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pip install -r infra\monitoring\requirements.txt
```

Environnement vérifié : Python `3.12.10`, Evidently `0.7.23`, pandas `2.3.3`,
numpy `2.5.5`, scipy `1.18.1`, scikit-learn `1.10.0`, pyarrow `25.0.1`,
pytest `8.3.4`. API Evidently vérifiée par exécution réelle :
`Report(metrics=[ValueDrift(...)], include_tests=True)`,
`Dataset.from_pandas(..., data_definition=DataDefinition(...))`,
`snapshot.dict()`, `snapshot.save_html()`.

Tests :

```powershell
cd C:\Users\eibar\.codex\worktrees\t26-monitoring-evidently\customer-intelligence-core
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pytest -q infra\monitoring\test_monitoring.py
```

Démonstration (sortie hors dépôt) :

```powershell
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final
```

Surveillance d'un lot (exemple KKBox local synthétique, lot `2016-12` contre
`2017-01`, labels matures au 31/07/2017) :

```powershell
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.cli `
  --reference C:\Users\eibar\code\pfa-ci\data\churn\extraction.parquet `
  --current C:\Users\eibar\code\pfa-ci\data\churn\extraction.parquet `
  --reference-scores C:\Users\eibar\code\pfa-ci\data\churn\scores.parquet `
  --current-scores C:\Users\eibar\code\pfa-ci\data\churn\scores.parquet `
  --reference-batch-id kkbox-synthetic-2016-12 `
  --current-batch-id kkbox-synthetic-2017-01 `
  --source kkbox --score-kind churn_probability `
  --labels C:\Users\eibar\code\pfa-ci\data\churn\labels.parquet `
  --as-of 2017-07-31T00:00:00Z --data-origin synthetic `
  --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-kkbox-local\mature
```

Variantes exécutées : `--as-of 2017-02-01T00:00:00Z` (labels non matures) et
`--current-batch-id kkbox-synthetic-2017-05` avec `--as-of 2017-07-31T00:00:00Z`
(dérive du score).

## Seuils, statuts et alertes

| Contrôle | Paramètre (`monitoring_rules_v1`) | Règle | Alerte / statut |
|---|---|---|---|
| Dérive numérique / probabilité | `wasserstein`, seuil `0,2`, min 50, `>=`, `higher_is_more_drifted` | `ValueDrift` Evidently | `derive_variable` (moyenne) / `derive_score` (haute) |
| Dérive catégorielle / classe prédite | `jensen_shannon`, seuil `0,15`, min 50, `>=` | `ValueDrift` Evidently | `derive_variable` (moyenne) / `derive_classe_predite` (moyenne) |
| Dérive globale | part des colonnes `variable`+`score` évaluées dérivées `>= 0,5`, min 2 colonnes | `part_colonnes_derivees` | `derive_globale` (haute) |
| Effectif | `row_count < 50` | contrôle qualité | `effectif_insuffisant` (moyenne) |
| Manquants | taux `> 0,05` (5 %) | par colonne surveillée | `taux_valeurs_manquantes_depasse` (moyenne) |
| Colonne tout nulle | taux `== 1,0` | score : alerte ; variable obligatoire : refus code 2 | `colonne_entierement_nulle` (haute) |
| Score absent | aucun score fourni / trouvé | statut `indisponible` | `score_absent` (haute) |
| Performance | labels matures `>= 30`, 2 classes observées | labels séparés uniquement | `calcule` ou `non_evaluable` + motif, libellé « performance non évaluable » |

Statuts de mesure : `calcule` (0 est une mesure réelle), `indisponible` (score
absent ou colonne toute nulle), `non_evaluable` (effectif/conditions
insuffisants). Motifs de performance : `verite_terrain_absente`,
`aucun_label_apparie`, `date_connaissance_label_absente`, `horizon_non_atteint`,
`labels_indisponibles`, `aucun_label_mature`, `score_absent`,
`colonne_entierement_nulle`, `effectif_mature_insuffisant`, `une_seule_classe`.
Une dérive statistique ne déclenche jamais d'annonce de baisse de précision :
elle renvoie vers les labels matures et une validation humaine.

## Recette — preuves synthétiques (démo reproductible)

Commande : `python -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final`.
Résultat CLI : `status=ok`, `all_expected=true`, code sortie `0`, Evidently
`0.7.23`, graine `20261224`, 240 lignes par lot, empreinte des règles
`f9853d218e843de9b47a1e70dae3ef0c3784fecad7365eb2f69a21b1e954b2fe`.
Détail : `C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final\demo_result.json`.

| Scénario | Résultat attendu | Résultat observé | Verdict |
|---|---|---|---|
| `temoin_stable` (lots identiques, labels matures) | Code 0, 0 alerte, dérive nulle, performance calculée | Code 0, `sans_alerte`, 0 alerte ; 6 colonnes `calcule` à `0.0`, part globale `0.0` ; performance référence et courante `calcule` (n=240, accuracy 0.566667, precision 0.524390, recall 0.767857, f1 0.623188, ROC AUC 0.628697, Brier 0.252206) | Conforme |
| `derive_variable_et_score` (`transaction_count_30d` +5, score +0.18 borné dans [0,1]) | Code 1, alertes dérive variable et score, pas de dérive globale (2/5 < 0.5), performance non alertée | Code 1, `alerte`, 3 alertes : `derive_score` haute `churn_probability` Wasserstein `1.15471056 >= 0.2` (`a060ab83c129a6e7c46cfd53313a8f7f0d195da95e91da5f423ba99d8f3dcb58`) ; `derive_classe_predite` moyenne `label` Jensen-Shannon `0.35317156 >= 0.15` (`488c85bbe79b47d644a498f917111533c98ddd9868010c7a6b4ce5f4438c2277`) ; `derive_variable` moyenne `transaction_count_30d` Wasserstein `1.73206584 >= 0.2` (`818e7349d73ad905f5ef1578a20374562b53b958308e8a697fdb77bd569814b8`) ; autres colonnes `0.0` ; part globale `0.4 < 0.5` ; performance courante calculée (accuracy 0.466667, ROC AUC 0.628697) sans alerte de performance | Conforme |
| `qualite_et_sans_verite_terrain` (12 % manquants sur `paid_amount_30d`, aucun `--labels`) | Code 1, alerte manquants, performance « non évaluable » motif vérité terrain absente, aucune baisse de précision | Code 1, `alerte`, 1 alerte `taux_valeurs_manquantes_depasse` moyenne `paid_amount_30d` `0.120833` (29/240) `> 0.05` (`393d4b4d57316aed1842b18988b8d511cdac7a70006f805b4b44b41f9756fa34`) ; performance référence et courante `non_evaluable` motif `verite_terrain_absente`, `metrics=null`, `status_label="performance non évaluable"` ; `label` classé `classe_predite_ou_segment` | Conforme |
| `labels_differes` (`--as-of 2026-03-15`) | Code 0, référence mature calculée, courant exclu (horizon non atteint) | Code 0, `sans_alerte`, 0 alerte ; performance référence `calcule` (n=240, accuracy 0.566667), courante `non_evaluable` motif `horizon_non_atteint` (240 lignes exclues) | Conforme |

Rapports HTML Evidently (ouvrables, `<!DOCTYPE html>`, `Value Drift`,
Wasserstein, Jensen-Shannon, aucune clé client ni valeur brute de ligne) :

- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final\temoin_stable\evidently_report.html`
- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final\derive_variable_et_score\evidently_report.html`
- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final\qualite_et_sans_verite_terrain\evidently_report.html`
- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final\labels_differes\evidently_report.html`

Résumés et alertes JSON correspondants dans chaque sous-dossier
(`monitoring_summary.json`, `monitoring_alerts.json`), plus
`C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final\demo_result.json`.

## Recette — preuve réelle locale (KKBox synthétique déjà présent, 60 lignes/lot)

Source unique disponible localement : `C:\Users\eibar\code\pfa-ci\data\churn\`
(`extraction.parquet`, `scores.parquet`, `labels.parquet`), `data_origin=synthetic`,
`model_version=fa17064445ff4eb9b916a2d5677f7e12`, lots
`kkbox-synthetic-2016-12` à `kkbox-synthetic-2017-05`. Les données sont
synthétiques (origine déclarée) ; aucun jeu privé n'est utilisé.

| Essai | Résultat attendu | Résultat observé | Verdict |
|---|---|---|---|
| `2016-12` vs `2017-01`, `--as-of 2017-07-31` | Code 0, pas de dérive au seuil, performance calculée | Code 0, `sans_alerte`, 0 alerte ; dérives sous seuils (max variable `listening_days_30d` `0.18065678 < 0.2`, score `0.1724541 < 0.2`, `label` `0.02861779 < 0.15`), part globale `0.0` ; performance référence et courante `calcule` n=60 (accuracy 0.716667 → 0.483333, ROC AUC 0.973304 → 0.637714) ; 1 score inéligible écarté et tracé (`no_expiration_context: 1` pour la référence) ; aucune fuite d'identifiant | Conforme |
| `2016-12` vs `2017-01`, `--as-of 2017-02-01` | Code 0, aucun label mature, performance non évaluable | Code 0, `sans_alerte`, 0 alerte ; performance référence et courante `non_evaluable` motif `horizon_non_atteint`, 60 lignes exclues par lot (labels disponibles au 01/03/2017) | Conforme |
| `2016-12` vs `2017-05`, `--as-of 2017-07-31` | Code 1, dérive du score au-delà de 0.2, dérive globale non atteinte | Code 1, `alerte`, 1 alerte `derive_score` haute `churn_probability` Wasserstein `0.33319849 >= 0.2` (`fb71e6bd8ef62a761397e9787d51f968a54fb4ca44f7601751406d8c3947bb19`, `occurred_at=2017-06-20T00:00:00Z`) ; `transaction_count_30d` `0.17556203 < 0.2` non dérivée ; part globale `0.2 < 0.5` ; performance courante `calcule` (accuracy 0.516667, ROC AUC 0.61055) | Conforme |

Sorties : `C:\Users\eibar\AppData\Local\Temp\opencode\t26-kkbox-local\{mature,early,derive}\evidently_report.html`
(3,79 Mo chacune), `monitoring_summary.json`, `monitoring_alerts.json`.
Contrôle automatisé : 0 occurrence des 360 clés client dans les 9 fichiers
produits. Aucun avertissement à l'exécution.

## Tests automatisés

Commande : `C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pytest -q infra\monitoring\test_monitoring.py`
Résultat : **14 passed, 0 failed, 0 skipped**, 10 warnings tiers, 69,62 s.
Warnings : 2 `DeprecationWarning` `numpy.core` émis par
`evidently/legacy/tests/utils.py` et 8 `LitestarDeprecationWarning` émis par la
dépendance Litestar d'Evidently ; aucun avertissement du code T26.

| Test | Scénario couvert |
|---|---|
| `test_01_temoin_stable_sans_alerte` | 1 — témoin stable, 0 alerte, zéro mesure réelle, performance calculée, HTML/JSON sans identifiant |
| `test_02_derive_variable_numerique` | 2 — dérive d'une variable numérique, alerte `derive_variable`, seuil et sens |
| `test_03_derive_score_dans_intervalle_zero_un` | 3 — dérive du score `churn_probability` dans [0,1], alerte `derive_score` |
| `test_03b_regle_globale_derive` | Règle globale `derive_globale` (part >= 0,5, 5 colonnes évaluées) |
| `test_04_qualite_taux_valeurs_manquantes` | 4 — taux de manquants 12,5 % > 5 %, alerte qualité |
| `test_05_absence_verite_terrain_label_classe_predite` | 5 — export `model_metrics` sans labels, forte dérive, performance « non évaluable », aucune baisse de précision |
| `test_06_labels_differes_maturite_et_une_seule_classe` | 6 — labels différés (90 matures / 70 exclus), métriques comparées à un calcul sklearn indépendant, horizon non atteint, une seule classe, `label_known_at` absent |
| `test_07_entrees_invalides_et_codes_sortie` | 7 — lot vide, colonne absente, colonne obligatoire toute nulle, domaine, doublons, probabilité hors [0,1], source/version/clé incompatibles, jointure incompatible, score absent, fuites temporelles, horizon, provenance, mélange de lots, sortie dans le dépôt (code 2) |
| `test_07b_colonne_score_toute_nulle_et_score_absent` | Score tout nul (exécution code 1, alerte, statut `indisponible`) distinct de score absent |
| `test_08_rejeu_stable_hors_horodatages` | 8 — rejeu : résumés, mesures et `alert_id` identiques, aucun horodatage d'exécution |
| `test_integration_rapport_evidently_reel` | Intégration réelle par sous-processus CLI : HTML Evidently ouvrable (> 1 Mo), perturbations retrouvées dans le JSON, alertes et absence d'identifiants |
| `test_contrats_sources_et_model_metrics` | Alignement sur `app_read.model_metrics` (12 colonnes, 10 `MODEL_KINDS`), AmEx (`amex_default_features_v1`), Telco (`survival_features_v1`), KKBox, Banque (`bank_activity_v1`) |
| `test_metriques_adaptees_binaire_regression_multiclasse` | Métriques binaires, régression et multiclasse |
| `test_alert_id_stable_et_conforme_t24` | Convention `alert_id` T24 stable |

## Audit et non-régression

- Seuls des fichiers nouveaux sous `infra/monitoring/` (et le retrait du
  `.gitkeep` devenu inutile) sont ajoutés ; aucun fichier backend, frontend,
  modèle, Docker ou `alerts_rules.json` T24 n'est modifié. Les régressions des
  composants touchés se limitent donc au module T26 ; sa suite complète passe.
  `app/backend/requirements.txt` reste inchangé.
- `git diff --check` et `git diff --cached --check` : propres.
- Sorties de démo et d'essais toutes hors dépôt ; le contrôle
  `validate_output_dir` refuse tout chemin sous un dépôt Git
  (`sortie_dans_depot`, testé).

## Limites et points à valider

- Un seul parcours de scoring est exécuté de bout en bout sur des données
  locales : KKBox `churn_probability` (`data_origin=synthetic`, 60 lignes par
  lot). AmEx, Telco et Banque sont couverts par les contrats et les tests de
  constantes, sans lots locaux exécutés ; les contrats CLV sont alignés sur
  `clv-v1.md` sans jeu local.
- Pas d'accès direct à DuckDB/Gold ni à MLflow : la version du modèle est lue
  dans les fichiers ou `--model-version`, sans vérification automatique contre
  le registre T25.
- Pas de planification, d'historique multi-lots, de stockage des alertes ni
  d'alerting externe : Prometheus/Grafana et l'exposition continue relèvent de
  T27 (format de sortie documenté dans `monitoring-v1.md`, section 7).
- La comparaison de performance entre lots est indicative et ne déclenche pas
  d'alerte dans `monitoring_rules_v1` ; une baisse doit être confirmée par un
  humain sur labels matures.
- Le rapport HTML Evidently pèse environ 3,8 Mo par exécution ; il ne contient
  que des agrégats, sans identifiant client.
- Aucun blocage technique. Reprise : recréer le venv hors dépôt avec les
  commandes ci-dessus, relancer pytest puis la démo vers un dossier vide hors
  dépôt.

## Proposition de PR

**Titre** : `T26 — Surveillance des données et modèles avec EvidentlyAI (OPS-03)`

**Description** : module isolé `infra/monitoring/` (EvidentlyAI 0.7.23) pour la
qualité, les distributions, la dérive par variable/score et la performance
observée sur labels matures ; 4 sources et 10 types de score contractualisés ;
seuils versionnés `monitoring_rules_v1` ; sorties HTML/JSON/alertes hors dépôt ;
CLI codes 0/1/2 ; démo déterministe ; 14 tests ; documentation et contrat T27.
Aucun changement backend/frontend. Refs #26.
