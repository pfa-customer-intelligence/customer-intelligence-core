# Livrable T26 — Surveillance des données et modèles (EvidentlyAI)

Statut : **prêt pour relecture** (corrections demandées intégrées : alerte de
dégradation de performance sur labels séparés matures, vérification en lecture
seule du registre T25, rapport HTML Evidently enrichi, parcours bout en bout
des 4 sources en tests synthétiques et recette Banque observée ; audit complet
du code, des tests, des sorties et du patch effectué le 25/12/2026, puis
corrections des deux constats de l'audit indépendant le 25/12/2026 : maturité
KKBox J+31 avec `expires_at = prediction_at + 1 jour` et publication protégée
des trois rapports — staging, validation, verrou, sauvegarde, rollback — sans
perte du dernier ensemble valide).
Contrat proposé : [monitoring-v1](../../docs/contracts/monitoring-v1.md).
Module : [infra/monitoring](../../infra/monitoring/README.md).

## Périmètre

- Module de surveillance isolé du backend (`infra/monitoring/`), dépendances
  dédiées dans `infra/monitoring/requirements.txt` (`evidently==0.7.23`).
  `app/backend/requirements.txt`, le backend, le frontend, les modèles et
  `models/lifecycle` ne sont pas modifiés ; pas de DuckDB.
- Contrôles de qualité et distributions (schéma, types, colonnes obligatoires,
  effectifs, doublons, manquants, non finis, domaines publiés), disponibilité du
  score (0 = mesure réelle, distinct d'`indisponible`).
- Dérive EvidentlyAI `ValueDrift` par variable, score et classe prédite/segment,
  paramètres centralisés et versionnés (`monitoring_rules_v1`, empreinte
  SHA-256 `659df7a8671993a3f25c3f8c3ae30d3c1e1582de5ab33c1cf5fa32b489f73508`),
  règle globale d'alerte. Le rapport HTML est enrichi par un `DataSummaryPreset`
  Evidently (section `Dataset Summary`) en plus des `ValueDrift`.
- Performance observée uniquement depuis des labels séparés, datés
  (`label_known_at`) et matures à `--as-of` ; sinon « performance non évaluable »
  avec motif. La colonne `label` d'un lot ou d'un export `app_read.model_metrics`
  est une classe prédite ou un segment, jamais une vérité terrain.
- **Maturité KKBox `churn_probability` alignée sur `docs/contracts/kkbox-churn-v1.md`** :
  `prediction_at` est la veille de l'expiration ciblée, `expires_at =
  prediction_at + 1 jour`, le label n'est connu qu'à `expires_at + 30 jours`
  (J+31). Une `expires_at` fournie et contradictoire est refusée
  (`expires_at_incoherente`) ; absente ou nulle, elle est déduite ligne à ligne
  et comptée dans `performance.provenance.expires_at` (`fournies`, `deduites`,
  `horizon_jours=30`, `regle`). `label_known_at` avant J+31 → refus
  `horizon_incompatible` (`expires_at + horizon <= label_known_at`), date
  postérieure à `--as-of` → exclusion `horizon_non_atteint`. La règle ne
  s'applique qu'à KKBox `churn_probability` ; Telco, AmEx, Banque et CLV
  conservent la règle générique. `expires_at` des scores et variables est
  propagée et confrontée aux labels (contradiction → `expires_at_incoherente`).
- **Publication sûre des trois sorties** : génération, sérialisation, contrôle
  d'absence d'identifiants et validation des trois fichiers dans un staging
  dédié (`.t26-monitoring-*` dans le parent de la destination, même volume,
  hors dépôt), puis publication sous verrou par destination avec sauvegarde et
  rollback. Un échec de génération HTML, de confidentialité, de sérialisation,
  d'écriture ou de remplacement (y compris après le premier fichier) laisse le
  dernier ensemble valide complet et les autres fichiers de la destination
  intacts ; deux exécutions concurrentes vers la même destination ne mélangent
  pas leurs rapports.
- Neuvième règle `degradation_performance` (sévérité haute) : alerte calculée
  uniquement sur labels séparés et matures, avec au moins 100 observations
  évaluées par lot, sur les métriques binaires, de régression ou multiclasses.
  Aucun réentraînement ni promotion automatique.
- Vérification optionnelle en lecture seule du registre T25 : `--registry-uri`
  (SQLite MLflow local) et `--registry-model` (optionnel), résolution par
  `run_id == model_version` ; `source` et `feature_version` bloquants (code 2),
  `data_origin` bloquante si déclarée et divergente (avertissement si absente),
  `decision_version` divergente en avertissement ; bloc `registry` déterministe
  sans horodatage. Aucune écriture dans le registre.
- Sorties hors dépôt Git : rapport HTML Evidently, résumé JSON
  (`monitoring_summary_v1`), alertes JSON (`monitoring_alerts_v1`) au format T24
  enrichi T26/T27. CLI avec codes `0` (succès sans alerte), `1` (succès avec
  alerte métier, y compris dégradation), `2` (entrée invalide, registre
  incompatible ou erreur technique).
- Démonstration déterministe (`python -m infra.monitoring.demo`, graine
  `20261224`, 240 lignes synthétiques KKBox, 5 scénarios dont une dégradation
  de performance sans dérive).

## Fichiers

| Fichier | Rôle |
|---|---|
| `infra/__init__.py`, `infra/monitoring/__init__.py` | Paquet, version `1.0.0`, exposition des règles |
| `infra/monitoring/monitoring_rules.json` | Seuils, méthodes, sens des métriques, statuts, bloc `performance.degradation` et catalogue des 9 règles d'alerte T26 |
| `infra/monitoring/config.py` | Chargement/validation des règles (dont `performance.degradation`), empreinte canonique SHA-256 |
| `infra/monitoring/contracts.py` | 4 sources (`kkbox`, `amex`, `telco`, `bank`), 10 types de score alignés sur `MODEL_KINDS`, alias de labels |
| `infra/monitoring/inputs.py` | Lecture Parquet/CSV/JSON, sélection de lot, validation, jointure, compatibilité des populations, refus explicites ; normalisation des variables en une passe (moins de fragmentation pandas sur AmEx) ; `--score-column` physique (repli `label` catégoriel si `value` toute nulle sans option), `score_column` et `score_rows_matched` ; pour KKBox `churn_probability`, propagation optionnelle d'`expires_at` (variables et scores) et refus `expires_at_incoherente` en cas de contradiction (`expires_at variables == expires_at scores`) |
| `infra/monitoring/quality.py` | Schéma, qualité par colonne, distributions (colonne toute nulle `indisponible` sans moyenne/quantiles), disponibilité du score, findings qualité (seuil de manquants comparé exactement) |
| `infra/monitoring/drift.py` | `DataSummaryPreset` + `ValueDrift` Evidently par colonne, statuts/motifs, règle globale, rapport vide de repli ; parsing JSON limité aux métriques `ValueDrift` |
| `infra/monitoring/performance.py` | Labels séparés, maturité/as_of (défaut : fin de période du lot courant), couverture, métriques binaires/régression/multiclasse (F1 = 0.0 si précision ou rappel indéfini), provenance ; règle KKBox `expires_at = prediction_at + 1 jour`, déduction des `expires_at` absentes/nulles avec compteurs de provenance, contrôle d'horizon `expires_at + 30 jours <= label_known_at` et cohérence croisée labels/lots (`_check_expires_coherence`) ; comparaison (`macro_f1` inclus) et `evaluate_performance_degradation` |
| `infra/monitoring/registry.py` | Vérification en lecture seule du registre T25 (`verify_registry_model`, `disabled_registry`), codes d'erreur `registre_*`, bloc `registry` sans horodatage |
| `infra/monitoring/alerts.py` | `alert_id` SHA-256 déterministe (convention T24), `rule_version`/`rule_fingerprint` dérivés des règles actives, champs T24 + T26/T27, sections `drift`/`quality`/`performance`, tri |
| `infra/monitoring/report.py` | Orchestration, registre vérifié avant Evidently, dégradation ajoutée aux alertes, refus de sortie dans tout dépôt Git (y compris tiers englobant), empreinte/snapshot/alertes dérivés des règles actives, contrôle exhaustif d'absence d'identifiants ; **publication** : staging `.t26-monitoring-*` dans le parent de la destination, sérialisation contrôlée (`serialisation_impossible`), validation des trois fichiers avant publication (`_validate_staged_outputs`), verrou inter-processus par destination (`t26-monitoring-locks/<sha256>.lock` en dossier temporaire système), sauvegarde des trois rapports existants, remplacement séquentiel (`os.replace`), rollback en cas d'échec (`publication_impossible`), nettoyage limité au staging de l'exécution |
| `infra/monitoring/cli.py` | CLI et codes de sortie 0/1/2, options `--registry-uri`/`--registry-model`, `monitoring_cli_result_v1` / `monitoring_error_v1` |
| `infra/monitoring/demo.py` | Démo reproductible 5 scénarios + `demo_result.json` (blocs `degradation` et `registry_status` inclus) ; dates KKBox alignées : `expires_at = prediction_at + 1 jour`, `label_known_at = prediction_at + 31 jours`, `effective_horizon_days = 1.0` |
| `infra/monitoring/test_monitoring.py` | 33 tests automatisés (dont `test_19` à `test_25` régressions KKBox J+31 et `test_26`/`test_27` publication) |
| `infra/monitoring/requirements.txt` | Dépendances isolées : `evidently==0.7.23`, `pandas==2.3.3`, `numpy==2.5.5`, `scipy==1.18.1`, `scikit-learn==1.10.0`, `pyarrow==25.0.1`, `pytest==8.3.4` |
| `infra/monitoring/README.md` | Guide court d'installation, commandes, registre, sorties, limites |
| `docs/contracts/monitoring-v1.md` | Contrat T26 : entrées, registre T25, seuils, dégradation, statuts, sorties, contrat T27 |

## Installation et commandes (PowerShell, racine du dépôt)

```powershell
python -m venv C:\Users\eibar\code\pfa-ci\.venv-t26
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pip install -r infra\monitoring\requirements.txt
```

Environnement vérifié : Python `3.12.10`, Evidently `0.7.23`, pandas `2.3.3`,
numpy `2.5.5`, scipy `1.18.1`, scikit-learn `1.10.0`, pyarrow `25.0.1`,
pytest `8.3.4`. API Evidently vérifiée par exécution réelle :
`Report(metrics=[DataSummaryPreset(columns=[...]), *[ValueDrift(...)]], include_tests=True)`,
`Dataset.from_pandas(..., data_definition=DataDefinition(...))`,
`snapshot.dict()`, `snapshot.save_html()`.

Tests :

```powershell
cd C:\Users\eibar\.codex\worktrees\t26-monitoring-evidently\customer-intelligence-core
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pytest -q infra\monitoring\test_monitoring.py
```

Démonstration (sortie hors dépôt ; recette du 25/12/2026) :

```powershell
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-2
```

Surveillance d'un lot — exemple de commande KKBox (lot `2016-12` contre
`2017-01`, `--as-of 2017-07-31T00:00:00Z`) : cette commande est conservée pour
la forme, mais le lot local historique `C:\Users\eibar\code\pfa-ci\data\churn`
porte des labels `expires_at = prediction_at + 10 jours` et est désormais refusé
par la règle contractuelle (`expires_at_incoherente`, code 2, aucune sortie).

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
  --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\kkbox-local-legacy\mature
```

Variante registre T25 (lecture seule, base SQLite locale) : ajouter
`--registry-uri C:\chemin\hors\depot\tracking.db` (et éventuellement
`--registry-model kkbox-churn`).

Variantes KKBox rejouées sur ce lot historique (25/12/2026) : `mature`
(`--as-of 2017-07-31T00:00:00Z`), `early` (`--as-of 2017-02-01T00:00:00Z`) et
`derive` (`--current-batch-id kkbox-synthetic-2017-05`) → toutes les trois code
`2`, erreur `expires_at_incoherente` (`role="labels"`, `violations=360`,
`relation="expires_at == prediction_at + 1 jour"`, `column="expires_at"`),
aucun fichier produit. Le lot n'a pas été modifié. Les cas KKBox J+30/J+31,
`--as-of` avant/à la date de disponibilité, J+35, `expires_at` partielle et
contradictions, classe prédite seule et CLI bout en bout sont couverts par
`test_19` à `test_25` sur lots synthétiques alignés, et par la démo.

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
| Maturité KKBox `churn_probability` | `expires_at = prediction_at + 1 jour`, horizon `30 jours` après expiration (J+31) | labels séparés, contrat `kkbox-churn-v1` | `expires_at_incoherente` / `horizon_incompatible` (code 2) ; `horizon_non_atteint` si `label_known_at > --as-of` ; `date_connaissance_label_absente` si date absente |
| Dégradation de performance | labels séparés matures `>= 100` observations évaluées par lot, `>=` seuil, `higher_is_more_degraded` | `performance.degradation` | `degradation_performance` (haute, une alerte par métrique) |

### Dégradation de performance (`performance.degradation`)

| Évaluation | Métrique | Sens | Forme | Seuil |
|---|---|---|---|---|
| `binary` | `roc_auc` | `higher_is_better` | absolue | `0,05` |
| `binary` | `accuracy` | `higher_is_better` | absolue | `0,15` |
| `binary` | `f1` | `higher_is_better` | absolue | `0,15` |
| `binary` | `brier_score` | `lower_is_better` | absolue | `0,05` |
| `regression` | `rmse` | `lower_is_better` | relative | `0,25` |
| `regression` | `mae` | `lower_is_better` | relative | `0,25` |
| `regression` | `r2` | `higher_is_better` | absolue | `0,10` |
| `multiclass` | `accuracy` | `higher_is_better` | absolue | `0,15` |
| `multiclass` | `macro_f1` | `higher_is_better` | absolue | `0,15` |

L'ampleur mesurée (`measured_value`) est positive en cas de dégradation :
`référence - courant` si une valeur haute est meilleure, `courant - référence`
sinon, divisée par `|référence|` pour la forme relative. Bloc
`performance.degradation` : statuts `non_evaluable`, `non_detectee`,
`detectee` ; motifs `regle_desactivee`, `verite_terrain_absente`,
`metriques_matures_insuffisantes`, `effectif_mature_insuffisant`,
`aucune_metrique_comparable`. Une alerte `degradation_performance` porte
`resource_type="monitoring_performance"`, `target_role="performance"`,
`target_name=<métrique>`, `variable=null`,
`method="comparaison_lots_matures"`, `report_ref.section="performance"`,
`summary_path="/performance/degradation/checks/<métrique>"` et
`alert_id = SHA-256(rule_version|degradation_performance|source|monitoring_performance|batch_id:métrique)`.
Le message rappelle les labels séparés matures et l'absence de lien causal avec
une dérive ; l'action exige une validation humaine et aucun réentraînement
automatique.

### Registre T25 (lecture seule)

- `registry.status` : `non_configure` (sans `--registry-uri`, motif
  `registre_non_fourni`) ou `verifie` (`enabled=true`, `backend="mlflow_sqlite"`,
  `tracking_file` réduit au nom du fichier, `resolution="run_id_egal_model_version"`,
  `model` avec nom, version, `run_id`, alias, statut de cycle de vie, versions
  déclarées, `compatibility` avec booléens et avertissements).
- Contrôles bloquants (code 2, avant Evidently, sans sortie écrite) :
  `source` ou `feature_version` absents/divergents, ou `data_origin` déclarée
  et divergente → `registre_incompatible` (`details.blocking_reasons`).
- Avertissements non bloquants : `data_origin` absente du registre
  (`data_origin_compatible=null`) ; `decision_version` divergente
  (`decision_version_compatible=false`) ou absente du lot quand le registre en
  porte une (`decision_version_compatible=null`).
- Erreurs : `registre_invalide` (URI vide/non SQLite, nom de modèle vide ou
  invalide), `registre_indisponible` (fichier absent, non SQLite, schéma
  incomplet), `modele_absent_registre` (modèle ou run absent),
  `registre_ambigu` (plusieurs versions pour le même `run_id`, liste
  `candidates`), `registre_incompatible`.
- Lecture seule garantie par l'usage exclusif de `ModelRegistry.list_models` et
  `get_model` ; le test vérifie que l'empreinte SHA-256 et la date de
  modification de la base SQLite sont inchangées après un parcours complet.

Statuts de mesure : `calcule` (0 est une mesure réelle), `indisponible` (score
absent ou colonne toute nulle), `non_evaluable` (effectif/conditions
insuffisants). Motifs de performance : `verite_terrain_absente`,
`aucun_label_apparie`, `date_connaissance_label_absente`, `horizon_non_atteint`,
`labels_indisponibles`, `aucun_label_mature`, `score_absent`,
`colonne_entierement_nulle`, `effectif_mature_insuffisant`, `une_seule_classe`.
Une dérive statistique ne déclenche jamais l'alerte `degradation_performance`.

Maturité KKBox (`source="kkbox"`, `score_kind="churn_probability"` uniquement) :

- `expires_at` fournie non nulle dans `--labels` : doit valoir
  `prediction_at + 1 jour`, sinon `expires_at_incoherente`
  (`role="labels"`, `violations`, `relation="expires_at == prediction_at + 1
  jour"`, `column="expires_at"`).
- `expires_at` absente ou nulle : déduite à `prediction_at + 1 jour` ligne à
  ligne ; compteurs `performance.provenance.expires_at.fournies` / `deduites`,
  `horizon_jours=30`, `regle`, et vérifications
  `expires_at_prediction_plus_un_jour` / `coherence_expires_at_scores_variables`.
- Horizon : `label_known_at >= expires_at + 30 jours` (relation `expires_at +
  horizon <= label_known_at`), sinon `horizon_incompatible` ; J+30 refusé, J+31
  admissible dès `--as-of` = J+31 ; `label_known_at` à J+35 exclu jusqu'à J+35
  (`horizon_non_atteint`) ; date absente →
  `date_connaissance_label_absente` (pas de refus technique).
- Cohérence croisée : `expires_at` des variables et des scores propagée
  (contradiction → `expires_at_incoherente`,
  `relation="expires_at variables == expires_at scores"`), puis comparée aux
  labels après jointure `(customer_key, prediction_at)` (`relation="expires_at
  labels == expires_at scores/variables"`, `role=<lot>`).
- Les autres sources/scores (Telco, AmEx, Banque, CLV) gardent la règle
  générique `prediction_at + horizon <= label_known_at` inchangée.

Publication des trois sorties (`report.py`) :

- Le dossier de sortie est créé uniquement après toutes les validations ; un
  staging `.t26-monitoring-*` est ouvert dans son parent (même volume, hors
  dépôt). HTML, résumé et alertes y sont générés, sérialisés, contrôlés par
  `_assert_no_identifiers`, relus et validés (`_validate_staged_outputs` :
  `<!DOCTYPE html>`, HTML non vide identique, JSON relisibles et cohérents en
  `alerts`, `counts`, `status`) avant tout remplacement.
- Sous verrou inter-processus par destination (`msvcrt` Windows / `flock`
  POSIX ; fichier dans `t26-monitoring-locks` du dossier temporaire système,
  attente bornée à 300 s) : sauvegarde des trois fichiers existants, puis
  remplacement séquentiel HTML → résumé → alertes via `os.replace`. En cas
  d'échec, rollback des trois noms cibles (copie sauvegarde → temporaire →
  `os.replace`, ou suppression s'ils n'existaient pas), autres fichiers
  intacts, puis `publication_impossible` (`step="publication"`, `file`,
  `error`, `published_before_echec`, `restauration_ok`,
  `restauration_erreurs`).
- Erreurs code 2 : `rapport_html_impossible`, `fuite_identifiant_client`,
  `serialisation_impossible`, `ecriture_impossible`, `publication_impossible`
  (`step` = `validation|preparation|verrou|sauvegarde|publication`). Noms de
  fichiers, formats JSON et codes CLI `0/1/2` inchangés. Le staging de
  l'exécution est toujours supprimé (`finally`), rien n'est laissé dans la
  destination ni dans son parent.
- Limites : pas d'atomicité transactionnelle multi-fichiers du système de
  fichiers (arrêt brutal de la machine entre deux remplacements, verrou
  externe ou destination non inscriptible) ; verrou local à la machine.

## Recette — preuves synthétiques (démo reproductible, 5 scénarios)

Commandes (recette du 25/12/2026) :
`C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1`
puis le même appel avec `demo-2` (journaux `demo-1.log` et `demo-2.log` dans le
même dossier). Résultat des deux exécutions : code sortie `0`, `status=ok`,
`all_expected=true`, 5 checks `true`, Evidently `0.7.23`, graine `20261224`,
240 lignes par lot, empreinte des règles
`659df7a8671993a3f25c3f8c3ae30d3c1e1582de5ab33c1cf5fa32b489f73508`.
`demo_result.json` : 21 905 octets ; son SHA-256 diffère entre `demo-1`
(`3b0a99c0839dd257746cb7cfe551a570f97ff6cad57f6c9d82bc746e6cc735ba`) et
`demo-2` (`e3bf6b5d548d529b57925ad19e27d372ddda3f7e29ddd592668b88b2bce69394`)
car il contient le chemin de sortie. Pour chacun des 5 scénarios,
`monitoring_summary.json` et `monitoring_alerts.json` sont identiques octet pour
octet entre `demo-1` et `demo-2` ; le HTML diffère d'un tirage à l'autre à
taille égale (Evidently non déterministe).

| Scénario | Résultat attendu | Résultat observé | Verdict |
|---|---|---|---|
| `temoin_stable` (lots identiques, labels matures) | Code 0, 0 alerte, dérive nulle, performance calculée, dégradation non détectée | Code 0, `sans_alerte`, 0 alerte ; 6 colonnes `calcule` à `0.0`, part globale `0.0` ; performance référence et courante `calcule` (n=240, accuracy 0.566667, precision 0.524390, recall 0.767857, f1 0.623188, ROC AUC 0.628697, Brier 0.252206) ; `performance.degradation.status="non_detectee"`, 4 checks à `0.0` ; `registry.status="non_configure"` | Conforme |
| `derive_variable_et_score` (`transaction_count_30d` +5, score +0.18 borné dans [0,1]) | Code 1, alertes dérive variable et score, pas de dérive globale (2/5 < 0.5), pas d'alerte de dégradation | Code 1, `alerte`, 3 alertes : `derive_score` haute `churn_probability` Wasserstein `1.15471056 >= 0.2` (`a060ab83c129a6e7c46cfd53313a8f7f0d195da95e91da5f423ba99d8f3dcb58`) ; `derive_classe_predite` moyenne `label` Jensen-Shannon `0.35317156 >= 0.15` (`488c85bbe79b47d644a498f917111533c98ddd9868010c7a6b4ce5f4438c2277`) ; `derive_variable` moyenne `transaction_count_30d` Wasserstein `1.73206584 >= 0.2` (`818e7349d73ad905f5ef1578a20374562b53b958308e8a697fdb77bd569814b8`) ; part globale `0.4 < 0.5` ; performance courante calculée (accuracy 0.466667, ROC AUC 0.628697) ; dégradation `non_detectee` (ampleurs 0.0, 0.1, -0.013176, -0.0096 sous seuils) | Conforme |
| `qualite_et_sans_verite_terrain` (12 % manquants sur `paid_amount_30d`, aucun `--labels`) | Code 1, alerte manquants, performance « non évaluable » motif vérité terrain absente, aucune baisse de précision | Code 1, `alerte`, 1 alerte `taux_valeurs_manquantes_depasse` moyenne `paid_amount_30d` `0.120833` (29/240) `> 0.05` (`393d4b4d57316aed1842b18988b8d511cdac7a70006f805b4b44b41f9756fa34`) ; performance référence et courante `non_evaluable` motif `verite_terrain_absente` ; dégradation `non_evaluable` motif `verite_terrain_absente`, aucune alerte ; `label` classé `classe_predite_ou_segment` | Conforme |
| `labels_differes` (`--as-of 2026-03-15`) | Code 0, référence mature calculée, courant exclu (horizon non atteint), dégradation non évaluable | Code 0, `sans_alerte`, 0 alerte ; performance référence `calcule` (n=240, accuracy 0.566667), courante `non_evaluable` motif `horizon_non_atteint` (240 lignes exclues) ; dégradation `non_evaluable` motif `metriques_matures_insuffisantes` | Conforme |
| `degradation_performance_sans_derive` (variables et score identiques au témoin, labels observés inversés) | Code 1, aucune dérive, performance dégradée, alertes `degradation_performance` | Code 1, `alerte`, 2 alertes haute `degradation_performance` : `brier_score` `0.252206 -> 0.341393` (ampleur `0.089187 >= 0.05`, `dd428ea18272878d45b679edeb501d5f1f29d9cb8580a2887850c02c92e63e6f`) ; `roc_auc` `0.628697 -> 0.371303` (ampleur `0.257394 >= 0.05`, `4854652821efe5b04dad17a05d6ed168d433f010bcb19647e36419c285d99a88`) ; accuracy `0.133334 < 0.15` et f1 `0.088941 < 0.15` non déclenchées ; dérive globale `0.0`, 0 dérive ; `is_simulated=true`, `report_ref.section="performance"` | Conforme |

Empreintes mesurées dans `demo-1` (JSON identiques dans `demo-2`) :

| Scénario | Taille résumé / alertes | SHA-256 résumé | SHA-256 alertes | Taille HTML | SHA-256 HTML demo-1 / demo-2 |
|---|---:|---|---|---:|---|
| `temoin_stable` | 37 677 / 363 o | `dda358f9bb9acc573e43e1e6c1f2d03a940d9decf8985c9c2e626473c98ec277` | `b94c0e5a656cb85194f5affd172d168ecc53d4b5626f64737666149cd523463f` | 3 891 024 o | `0769b909…` / `04ecfd13…` |
| `derive_variable_et_score` | 48 400 / 11 105 o | `eb5516c8d62192bf7d1644471cd5e2413460d38ae1ee4315d499c765d73bee77` | `b3666cb97b7c67604a0d2b40b8c220fd8b68f1f8fa98f9ffaf71a129d2c8a8a5` | 3 891 455 o | `b87a89d9…` / `9ef5c2e2…` |
| `qualite_et_sans_verite_terrain` | 36 013 / 3 406 o | `a655a7b6065d25e08b4aefa8f87db9f32519b4513ae258020f41f0a1b4b521db` | `b38ad98b39aaf9ebbd65f5a949163d876c00cef0158ffbd9b635aab9f2851359` | 3 891 623 o | `92b9fa1f…` / `7c0f7e63…` |
| `labels_differes` | 34 645 / 363 o | `c0a10c1a8b04a99076b8e5d637f123704e5a998ca8382ab55c7226ebf9f90c47` | `b94c0e5a656cb85194f5affd172d168ecc53d4b5626f64737666149cd523463f` | 3 891 024 o | `589ee988…` / `5a8bc5f3…` |
| `degradation_performance_sans_derive` | 45 309 / 7 876 o | `e3962a8c23e6ead8ec8f997c9707f2fc86313ea4e7f90e73ff4d3dddcac8d641` | `b7b05198c6427223d77ea023eeaa9ddb418d7169642cfd5debb334a94295f680` | 3 891 024 o | `dd911c64…` / `73d8d80f…` |

Les mesures, seuils, alertes et `alert_id` sont inchangés par rapport aux
preuves antérieures ; les résumés diffèrent uniquement par l'ajout de
`expires_at` dans `quality.<lot>.schema.observed_columns` et, pour les quatre
scénarios avec labels, par `performance.provenance.expires_at` (`regle`,
`fournies=480`, `deduites=0`, `horizon_jours=30`,
`date_connaissance_minimale="expires_at + 30 jours (J+31 apres prediction_at)"`)
et les deux vérifications `expires_at_prediction_plus_un_jour`,
`coherence_expires_at_scores_variables`. Dates KKBox de la démo : lots
`2026-01-20` et `2026-02-20`, `expires_at` = +1 jour, `label_known_at` = +31
jours (`2026-02-20` et `2026-03-23`) ; `labels_differes` (`--as-of
2026-03-15`) garde la référence mature (n=240) et exclut les 240 lignes du lot
courant (`horizon_non_atteint`), dégradation `metriques_matures_insuffisantes`.

Rapports HTML Evidently (ouvrables, `<!DOCTYPE html>`, `Dataset Summary`,
`Value Drift`, Wasserstein, Jensen-Shannon, aucune clé client ni valeur brute
de ligne ; 3 891 024 à 3 891 623 octets selon le scénario, hash non déterministe
d'un tirage à l'autre ; ouverts dans le navigateur intégré Chromium : 3 462 à
3 484 nœuds DOM selon le scénario, `Dataset Summary` et widgets de dérive
visibles, seule erreur console un 404 `favicon.ico`) :

- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1\temoin_stable\evidently_report.html`
- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1\derive_variable_et_score\evidently_report.html`
- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1\qualite_et_sans_verite_terrain\evidently_report.html`
- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1\labels_differes\evidently_report.html`
- `C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1\degradation_performance_sans_derive\evidently_report.html`

Résumés et alertes JSON correspondants dans chaque sous-dossier
(`monitoring_summary.json`, `monitoring_alerts.json`), plus
`C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1\demo_result.json`.
Les mêmes fichiers existent dans `demo-2` (JSON identiques octet pour octet,
HTML de même taille mais hash différent).

## Recette — preuve réelle locale : Banque T15 observée (50 000 lignes/lot)

Source : affectations Banque T15 `C:\Users\eibar\AppData\Local\Temp\opencode\t26-bank-raw\assign-20200201.parquet`
et `assign-20200301.parquet`, normalisées en entrées hors dépôt dans
`C:\Users\eibar\AppData\Local\Temp\opencode\t26-bank-observed\inputs`
(`data_origin=observed`, `feature_version=bank_activity_v1`,
`decision_version=bank_activity_v1`, `model_version=bank_activity_segment_v1`,
scores export `model_metrics` `kind=segment`, `unit=catégorie`,
`horizon=30 jours`, lots `bank-activity-20200201` et `bank-activity-20200301`,
`--as-of 2020-03-01T00:00:00Z`, aucun fichier `--labels`). Aucun identifiant
client ni donnée brute n'est copié dans le dépôt ; sorties rejouées le
25/12/2026 dans
`C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\bank-observed`
(journal CLI : `bank-observed.cli.json` dans le dossier de recette).

| Essai | Résultat attendu | Résultat observé | Verdict |
|---|---|---|---|
| Banque observée, 2 lots de 50 000 lignes, `segment`, sans labels terrain | Code 1 (dérive `history_days` attendue), aucune performance inventée, aucune dégradation, rapport HTML enrichi, 0 identifiant | Code 1, `alerte`, 1 alerte `derive_variable` moyenne `history_days` Wasserstein `0.30329392 >= 0.2` (`d77795970004d37928d15b79360807d5bea945c57a1c2a3092e9ba072edd8aaf`) ; autres dérives : `recency_days` `0.06164502`, `operations_30d` `0.0403249`, `active_days_30d` `0.03268241`, `categories_30d` `0.01460781`, `segment` et `label` `0.00713259` (< 0.15) ; part globale `0.16666667` (1/6) non dérivée ; `batches.*.score_column="value"` et `score_rows_matched=50000` (colonne physique lue dans l'export `model_metrics`, format `model_metrics`, `score_present=true`) ; performance référence et courante `non_evaluable` motif `verite_terrain_absente` ; `performance.degradation` `non_evaluable` motif `verite_terrain_absente`, 0 check ; `registry.status="non_configure"` ; HTML 3 945 041 octets avec `Dataset Summary` et `Value Drift` ; 0 occurrence de `bank:ttrs` dans les 3 sorties | Conforme |

Contrôle de non-régression après les correctifs du 25/12/2026 : les JSON
`monitoring_summary.json` (39 540 o, SHA-256
`33064749b36e2a45f9abbbf8d72a808767149d4cbb7969facd60f3aa8c667bf1`) et
`monitoring_alerts.json` (3 941 o, SHA-256
`937d4e4fa43ed07c2cca397384e4400d50391f1337b05d9eff44668af06b99cb`) sont
identiques octet pour octet aux preuves finales antérieures ; même `alert_id`
`d7779597...`. Le HTML conserve sa taille (3 945 041 octets) et son SHA-256 de
ce tirage est
`4695bbe314ac532aef327cf3c16c9f6a8c482fc369ea81fb545cf70763da3eb5` (non
déterministe d'un tirage à l'autre). Le rapport a été ouvert dans le navigateur
intégré Chromium (4 273 nœuds DOM, hauteur rendue 9 629 px). Limite : ces
données sont observées mais sans labels de vérité terrain ; la performance
observée et la dégradation restent donc non évaluables.

## Recette — contrôles locaux synthétiques de non-régression (hors dépôt)

- **Telco CLV synthétique** (`revenue_clv`, 160 lignes/lot) rejoué dans
  `C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\telco-clv`
  (`telco-clv.cli.json`) : code 1, 3 alertes `degradation_performance` haute
  (mêmes `alert_id` : `mae` `92e7ce0f…`, `r2` `6966344d…`, `rmse` `ef0af2a5…`),
  `monitoring_summary.json` 111 734 o SHA-256
  `11bfe8208c99440439886d7de4f4a47f75e2c4101ddc96c972b708fd6202664b` et
  `monitoring_alerts.json` 11 472 o SHA-256
  `0a7f2344788c01579cc1b937f1df51b671e5cacb9a19f6d3a6f4106f01b55b64`
  identiques aux preuves antérieures ; HTML 4 790 829 o SHA-256
  `1f7b1acf9b1ce5cc6996050f2f4b9790c3afb4d957418383424d78278a3293f6`
  (16 279 nœuds DOM dans Chromium) ; 29 colonnes à `0.0`, mesures inchangées.
- **AmEx synthétique local** (`default_probability`, 60 lignes/lot, 191
  colonnes ; entrées hors dépôt `t26-amex-exp-0520h9zg\inputs`) rejoué dans
  `...\t26-relecture-20261225-092954\amex-local` (`amex-local.cli.json`) :
  code 1, 109 alertes (2 haute : `derive_globale` `0.56842105 >= 0.5`,
  `derive_score` `0.20141732 >= 0.2` ; 107 moyenne `derive_variable`),
  performance calculée (accuracy 0.5 → 0.533333), dégradation `non_evaluable`
  (`effectif_mature_insuffisant`) ; `monitoring_summary.json` 896 300 o SHA-256
  `9e3abc9d5e08bd7aaae246269188b5a2d64377900bcaefb6491ac19f68726559` et
  `monitoring_alerts.json` 379 510 o SHA-256
  `8f6df3034acad70bea350ca4a24699d267474c0615f4a44bd0a7c225e2382937`
  identiques aux preuves antérieures ; HTML 10 853 559 o. Ces lots
  synthétiques locaux sont des contrôles de non-régression, pas des preuves
  observées.

Aucun lot local AmEx ou Telco **observé** n'est disponible.

## Recette — KKBox synthétique local historique : blocage attendu par la règle J+1/J+31

Source locale : `C:\Users\eibar\code\pfa-ci\data\churn\`
(`extraction.parquet`, `scores.parquet`, `labels.parquet`),
`data_origin=synthetic`, 360 lignes de labels, lots `kkbox-synthetic-2016-12` à
`kkbox-synthetic-2017-05`. Les fichiers n'ont **pas** été modifiés. Leurs labels
portent les anciennes hypothèses : `expires_at - prediction_at = 10 jours` sur
les 360 lignes et `label_known_at - expires_at = 30 jours` sur les 360 lignes.
La règle contractuelle KKBox (`expires_at = prediction_at + 1 jour`) les refuse
donc explicitement.

| Essai rejoué le 25/12/2026 | Résultat attendu | Résultat observé | Verdict |
|---|---|---|---|
| `mature` (`2016-12` vs `2017-01`, `--as-of 2017-07-31`), `early` (`--as-of 2017-02-01`), `derive` (`2016-12` vs `2017-05`) | Refus code 2, `expires_at_incoherente`, aucune sortie | Les 3 essais : code `2`, `monitoring_error_v1`, `status="invalide"`, `error.code="expires_at_incoherente"`, `details={"role": "labels", "violations": 360, "relation": "expires_at == prediction_at + 1 jour", "column": "expires_at"}` ; dossier de sortie non créé ; journaux `kkbox-local-{mature,early,derive}.cli.json` | Conforme (blocage contractuel attendu) |

Les anciennes preuves KKBox matures/précoces/dérive sur ce lot ne sont plus
valides sous le contrat corrigé : elles ne sont pas reprises comme preuves de
la règle J+31. Celle-ci est prouvée par `test_19` à `test_25` (lots synthétiques
alignés, 160 lignes/lot, détail ci-dessous) et par la démo alignée
(`labels_differes` : référence mature à J+31, courant exclu à `--as-of`
2026-03-15). Aucun identifiant client n'est présent dans les sorties de la démo
ou de la recette.

## Recette — publication des rapports (tests `test_26` et `test_27`)

Exécutées dans des dossiers temporaires `tmp_path` d'audit (hors dépôt, aucun
rapport conservé dans Git) ; un premier ensemble valide est publié, son
SHA-256 (HTML, résumé, alertes) et celui d'un témoin `temoin.txt` sont relevés
avant chaque scénario d'échec.

| Scénario provoqué | Code / erreur attendue | Preuve vérifiée après l'échec |
|---|---|---|
| Erreur pendant la génération HTML (`save_html` écrit un HTML partiel puis échoue) | `rapport_html_impossible` | 3 SHA-256 initiaux et témoin inchangés ; aucun `.t26-monitoring-*` résiduel |
| Refus de confidentialité (`_assert_no_identifiers` sur destination existante, puis destination vierge) | `fuite_identifiant_client` | Destination existante : 3 SHA-256 et témoin inchangés, JSON rejeté (`drift_all`) absent ; destination vierge : aucun des 3 fichiers, témoin intact |
| Erreur de sérialisation JSON (`_serialize`) | `serialisation_impossible` | 3 SHA-256 et témoin inchangés |
| Erreur d'écriture JSON dans le staging (`_write_text`) | `ecriture_impossible` | 3 SHA-256 et témoin inchangés |
| Erreur pendant la publication au 2ᵉ remplacement (après remplacement du HTML) | `publication_impossible` ; `published_before_echec=[HTML]`, `restauration_ok=true`, `restauration_erreurs=[]`, `calls=2` (le rollback n'utilise pas `_replace_file`) | 3 SHA-256 restaurés à l'identique et témoin inchangé ; HTML, résumé, alertes cohérents avec l'ancien ensemble |
| Même panne de publication sur destination vierge | `publication_impossible` ; `published_before_echec=[HTML]`, `restauration_ok=true` | Fichier HTML remplacé retiré : aucun des 3 fichiers ; témoin intact ; staging nettoyé |
| Nouvelle exécution réussie après les échecs (cas `drift_all`) | Publication complète, `status="alerte"` | 3 nouveaux SHA-256, tous différents des initiaux ; résumé == retour API, alertes cohérentes (`alerts`, `counts`, `status`), HTML `<!DOCTYPE html>` avec `Value Drift`, aucun identifiant client ; témoin intact |
| Deux exécutions concurrentes (sous-processus, `_replace_file` ralenti 0,35 s) vers la même destination | Les deux processus réussissent | JSON finaux égaux à l'un des deux résultats solo (SHA-256 identiques à `solo_a` ou `solo_b`), cohérence alertes/résumé, HTML valide, témoin intact, aucun staging résiduel |

## Recette — parcours multi-sources en tests (lots synthétiques, `data_origin=synthetic`)

Ces parcours sont exécutés par la suite automatisée sur des lots synthétiques
de 160 lignes par lot avec labels séparés matures ; ils ne constituent pas des
preuves sur données observées.

| Test | Source / score | Points vérifiés |
|---|---|---|
| `test_12_source_banque_segment_bout_en_bout` | `bank` / `segment` (5 variables numériques, export `model_metrics`, unité `catégorie`, horizon `30 jours`) | CLI code 1, 7 colonnes `calcule` à `0.0`, performance multiclasse sur labels matures (référence accuracy 1.0 / macro F1 1.0 ; courant 0.0 / 0.0), dégradation `detectee` sur `accuracy` et `macro_f1` (ampleur 1.0 chacune), 2 alertes `degradation_performance` section `performance`, HTML avec `Dataset Summary`, 0 identifiant |
| `test_13_source_telco_survie_bout_en_bout` | `telco` / `survival_3m` (23 numériques + 5 catégorielles, scores natifs, horizon `3 mois` = 90 jours) | Orientation `probabilite_survie_inversee`, 30 colonnes évaluées dont `label` (29 colonnes `variable`+`score` dans la règle globale), performance référence accuracy/ROC AUC 1.0 → courant 0.0, dégradation `detectee` sur les 4 métriques binaires, 4 alertes haute, HTML avec `Value Drift` et `Dataset Summary`, 0 identifiant |
| `test_14_source_amex_defaut_bout_en_bout` | `amex` / `default_probability` (178 numériques + 11 catégorielles = 189 features, horizon `120 jours`) | 191 colonnes `ValueDrift` (`metrics_computed=191`), 190 colonnes dans la règle globale (hors `label`), labels `target` matures, performance calculée (accuracy 1.0), dégradation `non_detectee`, 0 alerte, HTML > 5 Mo avec `Dataset Summary` et `Value Drift`, 0 identifiant |
| `test_15_source_telco_clv_regression_bout_en_bout` | `telco` / `revenue_clv` (23 numériques + 5 catégorielles, score natif unité `source`, horizon `12 mois` = 365 jours, labels `observed_outcome` à J+370) | 29 colonnes `ValueDrift` (`metrics_computed=29`) toutes à `0.0`, part globale `0.0`/29, aucune dérive ; performance de régression vérifiée indépendamment (numpy) : référence RMSE `12.269985`, MAE `9.76303`, R² `0.998119` ; courante (scores permutés, même distribution) RMSE `393.685929`, MAE `324.362675`, R² `-0.936641` ; dégradation `detectee` : `rmse` relatif `31.085282 >= 0.25`, `mae` relatif `32.223566 >= 0.25`, `r2` absolu `1.93476 >= 0.1` ; 3 alertes `degradation_performance` haute (`mae` `92e7ce0fa8ec4ded0d4d1f2ec7447e230caf87394eb72eb9839ee987bdafd76b`, `r2` `6966344d2b48b68b56c4b3233536053e68cb2f839e31afe181e0293aee194944`, `rmse` `ef0af2a55ddb4cef0eda659821d460226b14b706a657149ee237f2b3b95189bf`) ; HTML 4 790 829 octets avec `Dataset Summary` et `Value Drift` ; 0 identifiant |

## Tests automatisés

Commande : `C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pytest -q infra\monitoring\test_monitoring.py`
Résultat du rejeu complet du 25/12/2026 (journal
`C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\pytest-full.log`) :
**33 passed, 0 failed, 0 skipped**, 10 warnings tiers, 313,87 s. `pip check` :
code 0, « No broken requirements found. » (journal `pip-check.log`).
Warnings : `DeprecationWarning` `numpy.core` et `LitestarDeprecationWarning`
`Dependency`/`DependencyKwarg` émis par les dépendances internes d'Evidently ;
aucun avertissement du code T26.

Régressions avant/après correction : sur le code audité (`f0e9ffe4...`), les
9 nouveaux tests `test_19` à `test_27` donnaient **6 failed / 3 passed**
(`FFF.F.FF.` : `test_19` `DID NOT RAISE`, `test_20`, `test_21`, `test_23`,
`test_25` `KeyError: 'expires_at'`, `test_26` assertion de publication ; `test_22`,
`test_24`, `test_27` passaient déjà). Après correction : **7 passed** pour
`test_19`–`test_25` (74,32 s) et **2 passed** pour `test_26`–`test_27`
(83,70 s), puis 33 passed sur la suite complète. L'état antérieur à l'audit
précédent comptait 24 tests ; aucun test existant n'a été supprimé.

| Test | Scénario couvert |
|---|---|
| `test_01_temoin_stable_sans_alerte` | 1 — témoin stable, 0 alerte, zéro mesure réelle, performance calculée, dégradation `non_detectee` (4 checks à 0.0, seuils), registre `non_configure`, `score_column="probability"`, `score_rows_matched=160`, `rows_without_score=0`, HTML/JSON sans identifiant |
| `test_02_derive_variable_numerique` | 2 — dérive d'une variable numérique, alerte `derive_variable`, seuil et sens |
| `test_03_derive_score_dans_intervalle_zero_un` | 3 — dérive du score `churn_probability` dans [0,1], alerte `derive_score` |
| `test_03b_regle_globale_derive` | Règle globale `derive_globale` (part >= 0,5, 5 colonnes évaluées) |
| `test_04_qualite_taux_valeurs_manquantes` | 4 — taux de manquants 12,5 % > 5 %, alerte qualité |
| `test_05_absence_verite_terrain_label_classe_predite` | 5 — export `model_metrics` sans labels (`score_input_format="model_metrics"`, `score_column="value"`, `score_rows_matched=160`), forte dérive, performance « non évaluable » (`verite_terrain_absente`), dégradation `non_evaluable` (`verite_terrain_absente`), aucune baisse de précision ; `--score-column colonne_inexistante` refusé (`colonne_obligatoire_absente`) sans sortie |
| `test_06_labels_differes_maturite_et_une_seule_classe` | 6 — labels différés (90 matures / 70 exclus, dégradation `effectif_mature_insuffisant`), métriques comparées à un calcul sklearn indépendant, horizon non atteint (`metriques_matures_insuffisantes`), une seule classe, `label_known_at` absent, `--as-of` omis avec labels → `performance.as_of="2026-02-20T00:00:00Z"` (fin de période du lot courant) et les deux lots `horizon_non_atteint` |
| `test_07_entrees_invalides_et_codes_sortie` | 7 — lot vide, colonne absente, colonne obligatoire toute nulle, domaine, doublons, probabilité hors [0,1], source/version/clé incompatibles, jointure incompatible, `--score-column` explicite absente (avec fichier de scores et en score inline), fuites temporelles, horizon, provenance, mélange de lots, sortie dans le dépôt (code 2) |
| `test_07b_colonne_score_toute_nulle_et_score_absent` | Score tout nul (exécution code 1, alerte, statut `indisponible`, `score_column="probability"`, `score_rows_matched=160`, distribution `indisponible`/`colonne_entierement_nulle`, `count=0`) distinct de score absent (`score_present=false`, `score_input_format=null`, `score_column="churn_probability"`, `score_rows_matched=0`, `rows_without_score=160`, `score_absent` sur les deux lots) |
| `test_08_rejeu_stable_hors_horodatages` | 8 — rejeu : résumés, mesures, alertes de dégradation et `alert_id` identiques, blocs `degradation` et `registry` identiques, aucun horodatage d'exécution |
| `test_integration_rapport_evidently_reel` | Intégration réelle par sous-processus CLI : HTML Evidently ouvrable (> 1 Mo) contenant `Value Drift` et `Dataset Summary`, `engine.summary_preset=true`, `metrics_computed=6`, perturbations retrouvées dans le JSON, alertes et absence d'identifiants |
| `test_contrats_sources_et_model_metrics` | Alignement sur `app_read.model_metrics` (12 colonnes, 10 `MODEL_KINDS`), AmEx (`amex_default_features_v1`), Telco (`survival_features_v1`), KKBox, Banque (`bank_activity_v1`) |
| `test_metriques_adaptees_binaire_regression_multiclasse` | Métriques binaires, régression et multiclasse |
| `test_alert_id_stable_et_conforme_t24` | Convention `alert_id` T24 stable |
| `test_09_degradation_performance_binaire_detectee` | Dégradation binaire bout en bout KKBox (`drift_score`) : seule `accuracy` dépasse 0,15 ; contrat complet de l'alerte (`severity=haute`, `resource_type=monitoring_performance`, `target_role=performance`, `target_name=accuracy`, `variable=null`, `section=performance`, `summary_path=/performance/degradation/checks/accuracy`, `comparison=">="`, `alert_id` attendu, message labels séparés matures, action validation humaine / aucun réentraînement), cohérence avec `performance.degradation.checks` et `triggered_metrics`, 0 identifiant |
| `test_10_degradation_regression_multiclasse_et_cas_non_evaluables` | Tests unitaires de `evaluate_performance_degradation` : régression (RMSE relatif 0.30 ≥ 0.25, MAE relatif 0.10 < 0.25, R² absolu 0.15 ≥ 0.1), multiclasse (égalité exacte 0.15 ≥ 0.15 déclenche), règle désactivée, effectif 99 < 100, comparaison non évaluable, métriques absentes listées dans `unavailable_metrics`, aucune métrique comparable |
| `test_11_registre_t25_lecture_seule_et_contrats` | Registre T25 sur base SQLite temporaire (DDL MLflow minimal, `ModelRegistry.register_version` / `promote`) : succès CLI (`registry_status=verifie`, bloc `registry` complet, alias `champion`, `is_champion=true`), `--registry-model` optionnel, `non_configure`, erreurs code 2 (`registre_invalide`, `registre_indisponible`, `modele_absent_registre`, `registre_ambigu`, `registre_incompatible` avec `blocking_reasons` dont `data_origin` déclarée divergente), avertissements `decision_version` divergente et `data_origin` absente (`data_origin_compatible=null`), résolution explicite d'un run ambigu, SHA-256 et mtime de la base inchangés |
| `test_12_source_banque_segment_bout_en_bout` | Parcours Banque synthétique complet (drift, performance multiclasse, dégradation, alertes, HTML enrichi, absence d'identifiants ; `score_column="value"`, `score_rows_matched=160`, `rows_without_score=0` pour l'export `model_metrics`) |
| `test_13_source_telco_survie_bout_en_bout` | Parcours Telco synthétique complet (orientation survie inversée, 30 colonnes évaluées dont `label` ; règle globale sur 29 colonnes `variable`+`score`, dégradation binaire, 4 alertes, HTML) |
| `test_14_source_amex_defaut_bout_en_bout` | Parcours AmEx synthétique complet (189 features, 191 mesures `ValueDrift`, performance binaire, dégradation non détectée, HTML > 5 Mo avec `Dataset Summary` et `Value Drift` ; 10 853 559 octets mesurés sur le lot local AmEx à 60 lignes/lot) |
| `test_15_source_telco_clv_regression_bout_en_bout` | Parcours Telco CLV synthétique complet : 29 colonnes `ValueDrift` sans dérive, performance de régression (`revenue_clv`, horizon `12 mois`, labels `observed_outcome` séparés) comparée à un calcul numpy indépendant, dégradation `detectee` sur `rmse`/`mae` (relatifs) et `r2` (absolu), 3 alertes `degradation_performance` section `performance`, HTML enrichi (4 790 829 octets), 0 identifiant |
| `test_16_score_column_explicite_et_physique_modele_metrics` | `--score-column` explicite existant honoré sur export `model_metrics` (colonne alternative lue, `score_column` reflétée, valeurs utilisées) ; export sans ligne pour le lot courant → `score_absent`, `score_column="churn_probability"`, `score_rows_matched=0` ; colonne explicite absente refusée avant filtre de lot (tuples) et sans fichier de scores (inline) ; score catégoriel Banque avec `value` toute nulle sans option → repli `label` (`score_present=true`, `score_rows_matched=160`) ; `--score-column value` explicite honoré même toute-nul (`colonne_entierement_nulle`) |
| `test_17_f1_distributions_nulles_et_seuil_exact` | F1 binaire `0.0` sans prédiction positive (`precision=null`, `recall=0.0`) et sans positif observé (`precision=null`, `recall=null`, `roc_auc=null`) ; distribution d'une colonne `label` entièrement nulle (`status="indisponible"`, `reason="colonne_entierement_nulle"`, `count=0`, `missing_rate=1.0`, `availability_rate=0.0`, finding `colonne_entierement_nulle` de rôle `classe_predite_ou_segment`) ; seuil de manquants comparé exactement (`1/3 > 0.333333` déclenche malgré l'arrondi à 6 décimales) |
| `test_18_identifiants_complets_depot_tiers_et_regles_personnalisees` | `_sample_identifiers` retourne les 120 identifiants uniques (pas seulement tête/queue) ; `_assert_no_identifiers` détecte un identifiant au-delà de 600 caractères et ne déclenche pas sur un préfixe sans clé connue ; `validate_output_dir` refuse un sous-dossier d'un dépôt Git tiers (`.git` créé dans `tmp_path`) et accepte un dossier hors dépôt ; règles personnalisées (`min_rows=500`) → empreinte `rule_fingerprint(custom)` dans résumé, `rules_snapshot`, alertes JSON et alertes, différente de `RULES_FINGERPRINT`, avec `alert_id` T24 inchangé car `schema_version` inchangé |
| `test_19_kkbox_horizon_j30_refuse_avec_et_sans_expires_at` | (1) Label connu à J+30, avec `expires_at` fournie, colonne absente ou `expires_at` nulle (déduite) → `horizon_incompatible`, `relation="expires_at + horizon <= label_known_at"`, `horizon_days=30`, `violations=320` (2 lots × 160), aucune sortie créée |
| `test_20_kkbox_horizon_j31_admissible_avec_et_sans_expires_at` | (2) J+31 avec `expires_at` fournie / colonne absente / nulle / partiellement nulle (80 lignes par lot) → `calcule`, n=160, métriques attendues identiques, compteurs `fournies`/`deduites` exacts (`0`/`320` ou `160`/`160`), `horizon_jours=30`, règle mentionnant `prediction_at + 1 jour`, 3 sorties produites |
| `test_21_kkbox_as_of_avant_puis_a_la_date_de_disponibilite` | (3) `expires_at` déduite, `--as-of 2026-03-22T23:59:59Z` (veille de J+31) → référence `calcule`, courant `non_evaluable`/`horizon_non_atteint` (160 exclus, 0 mature, aucune alerte de dégradation) ; à `2026-03-23T00:00:00Z` (J+31 exact) → courant `calcule` n=160, 0 exclu |
| `test_22_kkbox_label_connu_j35_respecte` | (4) `label_known_at` à J+35 (avec et sans `expires_at`) : exclusion `horizon_non_atteint` à J+31 et jusqu'à J+35 moins 1 s, inclusion `calcule` n=160 seulement à `--as-of 2026-03-27T00:00:00Z` |
| `test_23_kkbox_expires_at_partiellement_nulle_et_incoherente` | (5) 80 `expires_at` nulles sur 160 par lot → déduction comptée (160 déduites / 160 fournies) et évaluation OK ; label `+2 j` (320 violations) ou une seule ligne `+10 j` (1 violation) → `expires_at_incoherente` (`expires_at == prediction_at + 1 jour`) ; label cohérent + score `+10 j` ou label déduit + score `+10 j` → `expires_at_incoherente` (`expires_at labels == expires_at scores/variables`, rôle du lot) ; variables `+2 j` vs scores `+1 j` → refus au chargement (`expires_at variables == expires_at scores`) |
| `test_24_kkbox_classe_predite_sans_verite_terrain_non_evaluable` | (6) Colonne `label` = classe prédite et export `model_metrics` sans `--labels` séparé : `label` classé `classe_predite_ou_segment`, performance des deux lots `non_evaluable`/`verite_terrain_absente`, `metrics=null`, `label_column=null`, comparaison et dégradation `non_evaluable`, aucune alerte `degradation_performance` |
| `test_25_kkbox_cli_bout_en_bout_maturite_effectifs_et_valeurs` | (7) CLI sur 160 observations/lot, labels courants 100 à J+31, 40 à J+35, 20 sans date, `expires_at` à moitié nulle : code 0 sans alerte ; référence 160 matures/évaluées ; courant 160 appariés, 20 `date_connaissance_label_absente`, 40 `horizon_non_atteint`, 100 matures/évalués, taux 0.625/0.625/1.0, métriques conformes au calcul indépendant ; provenance 160 fournies / 160 déduites ; JSON et HTML cohérents, aucun identifiant client |
| `test_26_publication_echecs_preservent_le_dernier_ensemble_valide` | Publication : premier ensemble valide + témoin, puis échecs séparés (HTML partiel, refus confidentialité sur destination existante et vierge, sérialisation JSON, écriture JSON, panne au 2ᵉ remplacement sur destination existante et vierge) → 3 SHA-256 et témoin intacts après chaque échec, aucun staging résiduel, aucun rapport rejeté dans la destination, rollback sans `_replace_file` (`restauration_ok=true`, `published_before_echec=[HTML]`), puis succès publié cohérent |
| `test_27_publication_concurrente_meme_destination` | Deux sous-processus concurrents (`drift` ralenti à 0,35 s par remplacement) vers la même destination : les deux réussissent, les 2 JSON finaux (SHA-256) correspondent exactement à l'un des deux résultats solo, alertes/résumé cohérents, HTML valide, témoin intact, aucun `.t26-monitoring-*` résiduel |

## Audit et non-régression

- Modifications limitées à 21 fichiers : `infra/__init__.py`, 17 fichiers sous
  `infra/monitoring/` (`README.md`, `__init__.py`, `alerts.py`, `cli.py`,
  `config.py`, `contracts.py`, `demo.py`, `drift.py`, `errors.py`, `inputs.py`,
  `monitoring_rules.json`, `performance.py`, `quality.py`, `registry.py`,
  `report.py`, `requirements.txt`, `test_monitoring.py`, plus suppression de
  `.gitkeep`) et les deux livrables `docs/contracts/monitoring-v1.md` et
  `app/agents/LIVRABLE_T26.md` ; aucun fichier backend, frontend, modèle,
  `models/lifecycle`, Docker, `alerts_rules.json` T24 ou
  `app/backend/requirements.txt` n'est modifié. Aucune dépendance DuckDB ajoutée.
- Le refactor de `_normalize_feature_frame` (construction du DataFrame en une
  passe) supprime les `PerformanceWarning` de fragmentation pandas observés sur
  AmEx (~190 colonnes) sans changer les sorties à code inchangé ; le changement
  de `batches.*.score_column` (`segment` → `value`) provient du correctif
  d'audit, pas du refactor. Le contrôle ciblé après les correctifs d'audit est
  décrit dans la recette Banque ci-dessus.
- Correctifs d'audit intégrés (aucun changement de seuil ni de l'empreinte
  `659df7a8...` des règles par défaut) :
  - `inputs.py` : `--score-column` explicite validé avant filtre de lot (fichier
    de scores, export `model_metrics`, score inline) ; repli documenté sur
    `label` pour un score catégoriel dont `value` est entièrement nulle sans
    option ; `batches.<role>.score_column` = colonne physique réellement lue
    (fallback `score_kind` si score absent) ; `score_rows_matched` = lignes
    appariées par jointure, effectif du lot pour un score inline, `0` si score
    absent ;
  - `quality.py` : seuil de manquants comparé sur `missing / rows` exact (pas
    sur le taux arrondi) ; distribution d'une colonne entièrement nulle
    `status="indisponible"`, `reason="colonne_entierement_nulle"`, `count=0`,
    `missing_count`, `missing_rate=1.0`, `availability_rate=0.0`, sans moyenne
    ni quantiles ;
  - `performance.py` : F1 binaire `0.0` lorsqu'une des composantes est indéfinie
    dans un lot non vide (`precision`/`recall` restent `null` si leur
    dénominateur est nul) ; `--as-of` par défaut = fin de période du lot courant
    lorsque `--labels` est fourni ;
  - `alerts.py` et `report.py` : `rule_version`, `rule_fingerprint`, snapshot des
    règles et catalogue des alertes dérivés des règles actives (API `rules=None`
    conservée) ; `validate_output_dir` refuse aussi un sous-dossier d'un dépôt
    Git tiers englobant ; `_sample_identifiers` retourne tous les identifiants
    uniques des deux lots et `_assert_no_identifiers` les vérifie
    exhaustivement dans les trois sorties (HTML, résumé, alertes) ;
  - documentation (`monitoring-v1.md`, `README.md`, ce livrable) alignée sur ces
    comportements, sur les tailles/hashes mesurés et sur le registre T25
    (`data_origin` absente = avertissement non bloquant, déclarée et divergente
    = bloquante) ; tests `test_16` à `test_18` ajoutés.
- **Corrections de l'audit indépendant du 25/12/2026** (code audité
  `f0e9ffe45e320e8f0f01051810bc5d9a84e73730` ; 5 fichiers code/tests modifiés
  `performance.py`, `inputs.py`, `report.py`, `demo.py`, `test_monitoring.py`
  et 3 livrables `LIVRABLE_T26.md`, `monitoring-v1.md`, `README.md` ; aucun
  changement de seuil, d'empreinte des règles, de `monitoring_rules.json`,
  d'`alerts_rules.json`, de `requirements.txt` ni de `models/lifecycle`) :
  - `performance.py` : branche KKBox `churn_probability` dans `load_labels`
    (`expires_at = prediction_at + 1 jour` fournie vérifiée ou déduite et
    comptée ; horizon `expires_at + 30 jours <= label_known_at` ;
    `expires_at_incoherente` / `horizon_incompatible`), `_check_expires_coherence`
    labels ↔ lot après jointure, provenance `expires_at` et vérifications
    associées ; les autres sources/scores gardent le code générique ;
  - `inputs.py` : propagation optionnelle de `expires_at` des scores (tuples et
    `model_metrics`) et des variables pour KKBox `churn_probability`
    uniquement ; conflit variables/scores non nuls → `expires_at_incoherente`
    (`expires_at variables == expires_at scores`) ; série tz-aware sans piège
    `.values` ; trame canonique KKBox exposant `expires_at` ;
  - `report.py` : staging `.t26-monitoring-*` dans le parent de la destination
    (même volume, hors dépôt), HTML généré dans le staging, contrôles de
    confidentialité étendus aux trois sorties, sérialisation encapsulée
    (`serialisation_impossible`), `_write_text` dans le staging,
    `_validate_staged_outputs` avant publication, verrou inter-processus par
    destination (`_destination_lock`, dossier temporaire système, `msvcrt` /
    `flock`, attente 300 s), `_publish_staged_outputs` avec sauvegarde,
    remplacement séquentiel, rollback (`_restore_previous_file`) et
    `publication_impossible` détaillée ; nettoyage du seul staging de
    l'exécution en `finally` ;
  - `demo.py` et `test_monitoring.py` : dates KKBox alignées
    (`expires_at` +1 jour, `label_known_at` +31 jours,
    `effective_horizon_days=1.0`), helpers et `test_06` mis à jour, ajout de
    `test_19` à `test_27` (KKBox J+30/J+31, `as_of` avant/à disponibilité,
    J+35, partiel/contradictions, classe prédite seule, CLI bout en bout,
    publication sur échecs et concurrence) ;
  - documentation alignée : règle J+31 et déduction `expires_at`, compteurs de
    provenance, garanties et limites de publication, nouveaux codes d'erreur,
    recette du 25/12/2026, blocage attendu du lot KKBox legacy.
- `git diff --check` et `git diff --cached --check` : propres.
- Sorties de démo, de tests et d'essais toutes hors dépôt ; le contrôle
  `validate_output_dir` refuse tout chemin sous un dépôt Git, y compris un
  dépôt tiers englobant (`sortie_dans_depot`, testé).
- Commits locaux sur la branche `t26-monitoring-evidently` (base
  `4164ae00314e911616a163e1541b45d21131339d`, T25) :
  `18b9097352f6b60483a9bff16640553b72e69de4` (« T26: surveillance des donnees
  et modeles avec EvidentlyAI (OPS-03) »), `f0e9ffe45e320e8f0f01051810bc5d9a84e73730`
  (correctifs et livrable du premier audit), puis commit local des corrections
  de l'audit indépendant (KKBox J+31 et publication) — HEAD de la branche, hash
  reporté dans le compte rendu de remise. Aucun push, merge ni PR.

## Limites et points à valider

- Preuves locales : Banque T15 observée (2 lots de 50 000 lignes/lot, sans
  labels de vérité terrain : performance et dégradation non évaluables). Le lot
  KKBox synthétique local historique (`C:\Users\eibar\code\pfa-ci\data\churn`,
  60 lignes/lot, 360 labels, `expires_at - prediction_at = 10 jours`) est refusé
  par la règle contractuelle (`expires_at_incoherente`, 360 violations, code 2,
  aucune sortie) et n'a pas été modifié : il n'est plus une preuve jouable des
  cas matures/précoces/dérive ; ceux-ci sont couverts par `test_19` à `test_25`
  et par la démo alignée. Aucun lot local AmEx ou Telco **observé** n'est
  disponible ; leur parcours est testé sur lots synthétiques (160 lignes/lot) et
  des lots synthétiques locaux Banque/Telco CLV/AmEx servent de contrôle de
  non-régression hors dépôt. La régression CLV est couverte de bout en bout sur
  un lot Telco synthétique (`revenue_clv`, horizon `12 mois`, 160 lignes/lot,
  `test_15`) et par les tests unitaires des seuils (`test_10`) ; aucun lot CLV
  réel ou observé n'est disponible.
- Maturité KKBox : la règle stricte J+1/J+31 s'applique à tout
  `kkbox/churn_probability` ; un producteur de labels qui fournit encore
  `expires_at = prediction_at + 10 jours` est refusé (`expires_at_incoherente`)
  et doit être réaligné sur `docs/contracts/kkbox-churn-v1.md` avant rejeu. Le
  lot legacy local n'a volontairement pas été modifié.
- Publication : staging, validation préalable, verrou par destination et
  rollback sont couverts par `test_26`/`test_27` ; il ne s'agit pas d'une
  atomicité transactionnelle multi-fichiers du système de fichiers. Un arrêt
  brutal de la machine entre deux remplacements, un verrou externe ou une
  destination non accessible en écriture peut empêcher le rollback ; le verrou
  (dossier temporaire système `t26-monitoring-locks`) est local à la machine.
  Contrôle navigateur : rendu réel des 7 HTML de la recette (5 démo, Banque
  observée, Telco CLV) dans Chromium (chargement complet, DOM, `Dataset
  Summary`, widgets de dérive, aucune erreur hors `favicon.ico` 404), sans
  inspection pixel ni accessibilité ; le HTML AmEx local (10,8 Mo) n'a pas été
  ouvert.
- Registre T25 : optionnel, lecture seule, SQLite local uniquement ; pas de
  serveur MLflow distant ni d'accès aux artefacts ; `model_version` doit être un
  `run_id` enregistré une seule fois (sinon `registre_ambigu` ou
  `modele_absent_registre`) ; `source` et `feature_version` sont bloquants,
  `data_origin` est bloquante lorsqu'elle est déclarée et divergente (simple
  avertissement lorsqu'elle est absente du registre), un écart de
  `decision_version` n'est qu'un avertissement.
- Pas de planification, d'historique multi-lots, de stockage des alertes ni
  d'alerting externe : Prometheus/Grafana et l'exposition continue relèvent de
  T27 (format de sortie documenté dans `monitoring-v1.md`, section 7).
- La règle `degradation_performance` applique des seuils fixes sans test de
  significativité, exige au moins 100 observations évaluées par lot et ne
  déclenche jamais de réentraînement ni de promotion ; elle signale une
  dégradation observée à investiguer.
- Le rapport HTML Evidently pèse 3,89 à 3,95 Mo environ pour 6 à 7 colonnes
  (3 891 024 à 3 945 041 octets), 4 790 829 octets pour 29 colonnes (Telco CLV)
  et 10 853 559 octets pour 191 colonnes (AmEx synthétique local, 60 lignes par
  lot ; > 5 Mo pour 160 lignes dans `test_14`) ; il ne contient que des
  agrégats, sans identifiant client. Il n'est pas déterministe octet pour octet
  (hash différent à taille égale) ; le déterminisme contractuel porte sur
  `monitoring_summary.json` et `monitoring_alerts.json`.
- Aucun blocage technique du module. Seule limite de rejeu : le lot KKBox
  synthétique local historique porte des labels J+10 au lieu de J+1 et est
  refusé comme attendu ; il faut des labels conformes au contrat
  `kkbox-churn-v1` pour rejouer un lot KKBox réel. Reprise : recréer le venv
  hors dépôt avec les commandes ci-dessus, relancer `pip check`, pytest puis la
  démo vers un dossier vide hors dépôt.

## Proposition de PR

**Titre** : `T26 — Surveillance des données et modèles avec EvidentlyAI (OPS-03)`

**Description** : module isolé `infra/monitoring/` (EvidentlyAI 0.7.23) pour la
qualité, les distributions, la dérive par variable/score (`ValueDrift` +
`DataSummaryPreset`), la performance observée sur labels séparés matures et
l'alerte de dégradation `degradation_performance` ; 4 sources et 10 types de
score contractualisés ; vérification optionnelle en lecture seule du registre
T25 (`--registry-uri`, `--registry-model`) ; seuils versionnés
`monitoring_rules_v1` (9 règles) ; sorties HTML/JSON/alertes hors dépôt ; CLI
codes 0/1/2 ; démo déterministe 5 scénarios ; **33 tests** couvrant les 8
scénarios, la dégradation (binaire, multiclasse, régression CLV), le registre
T25, les 4 sources, les contrôles d'audit (score, seuils exacts, identifiants,
règles personnalisées), la maturité KKBox J+1/J+31 (`test_19` à `test_25`) et
la publication sûre des trois rapports (`test_26`/`test_27`) ; documentation et
contrat T27.
Aucun changement backend/frontend/modèles. Refs #26.
