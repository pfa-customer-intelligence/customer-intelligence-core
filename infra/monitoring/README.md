# Surveillance des données et modèles (T26, EvidentlyAI)

Module isolé du backend : il lit des lots Parquet/CSV/JSON, exécute de vrais
calculs EvidentlyAI (`ValueDrift` et `DataSummaryPreset`) et écrit hors du dépôt
Git un rapport HTML, un résumé JSON et un fichier d'alertes JSON. Aucune donnée
brute, aucun identifiant client, aucun secret ni rapport généré n'est stocké
dans Git. La vérification du registre T25 est optionnelle et strictement en
lecture seule.

## Installation (environnement dédié, hors dépôt)

```powershell
python -m venv C:\Users\eibar\code\pfa-ci\.venv-t26
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pip install -r infra\monitoring\requirements.txt
```

Version vérifiée par exécution réelle : Python 3.12.10, `evidently==0.7.23`
(API `Report(metrics=[DataSummaryPreset(...), ValueDrift(...)], include_tests=True)`,
`Dataset.from_pandas(..., data_definition=DataDefinition(...))`,
`snapshot.dict()`, `snapshot.save_html()`).

## Tests et démonstration

Depuis la racine du dépôt :

```powershell
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pytest -q infra\monitoring\test_monitoring.py
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final
```

La suite compte 24 tests (scénarios 1 à 8, dégradation de performance, registre
T25 en lecture seule, parcours bout en bout Banque/Telco (survie et CLV
`revenue_clv`)/AmEx sur lots synthétiques, intégration Evidently réelle,
colonne de score physique, F1 et distributions nulles, seuil de manquants
exact, identifiants complets et règles personnalisées). La démo est déterministe (graine
`20261224`, 240 lignes synthétiques KKBox, `churn_probability`) et rejoue cinq
scénarios via la vraie CLI : témoin stable, dérive variable + score, qualité
(manquants) sans vérité terrain, labels différés et dégradation de performance
sans dérive (labels observés inversés). Elle produit `demo_result.json` avec
`all_expected`.

## Commande de surveillance

```powershell
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.cli `
  --reference <variables_reference.parquet> `
  --current <variables_courant.parquet> `
  --reference-scores <scores_reference.parquet> `
  --current-scores <scores_courant.parquet> `
  --reference-batch-id <lot_reference> `
  --current-batch-id <lot_courant> `
  --source kkbox --score-kind churn_probability `
  --labels <labels.parquet> --as-of 2017-07-31T00:00:00Z `
  --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-monitoring
```

Options principales : `--reference`, `--current`, `--source`, `--score-kind`,
`--reference-scores`, `--current-scores`, `--score-column`,
`--reference-batch-id`, `--current-batch-id`, `--labels`, `--as-of`,
`--data-origin`, `--model-version`, `--registry-uri`, `--registry-model`,
`--output-dir` (obligatoire, refusé dans tout dépôt Git, y compris un dépôt
tiers englobant). Les variables sont lues sans DuckDB (pandas/pyarrow).
`--score-column` désigne la colonne de score des fichiers natifs, de l'export
`model_metrics` ou d'un score porté par le fichier de variables ; une colonne
explicite absente est refusée (`colonne_obligatoire_absente`, code 2).
`batches.<role>.score_column` est la colonne physique réellement lue (repli
`label` pour un score catégoriel dont `value` est entièrement nulle sans option
explicite ; repli sur `score_kind` si le score est absent) et
`score_rows_matched` compte les lignes du lot rapprochées d'une source de score.
Avec `--labels` sans `--as-of`, la fin de période du lot courant
(`max(prediction_at)`) sert de date d'évaluation ; sans `--labels`, la
performance reste `non_evaluable` et `--as-of` est seulement recopié dans
`performance.as_of`.

Registre T25 (optionnel) : `--registry-uri` accepte un chemin SQLite local ou
une URI `sqlite:///...` ; la version enregistrée est résolue par
`run_id == model_version`, éventuellement restreinte par `--registry-model`.
`source` et `feature_version` doivent correspondre au lot
(`registre_incompatible`, code 2) ; `data_origin` est bloquante lorsqu'elle est
déclarée dans le registre et divergente, et un simple avertissement lorsqu'elle
est absente du registre (`data_origin_compatible=null`). Une `decision_version`
divergente produit seulement un avertissement. Seules les lectures T25
(`list_models`, `get_model`) sont utilisées : aucune écriture, aucune promotion,
aucun horodatage.

## Sorties (toujours hors dépôt Git)

| Fichier | Contenu |
|---|---|
| `evidently_report.html` | Rapport EvidentlyAI : synthèse des données par colonne (`DataSummaryPreset`, section `Dataset Summary`) et `ValueDrift` par colonne évaluée (numérique : Wasserstein ; catégorielle : Jensen-Shannon) |
| `monitoring_summary.json` | Schéma `monitoring_summary_v1` : lots, compatibilité, bloc `registry`, qualité, distributions, dérive, performance observée et `performance.degradation`, moteur, alertes |
| `monitoring_alerts.json` | Schéma `monitoring_alerts_v1` : alertes au format T24 + champs T26/T27 |

`monitoring_summary.json` et `monitoring_alerts.json` sont déterministes octet
pour octet ; le HTML Evidently ne l'est pas (hash différent à taille égale).
Tailles HTML mesurées : 3,86 à 3,95 Mo pour 6 à 7 colonnes, 4 790 829 octets
pour 29 colonnes (Telco CLV), 11 479 648 octets pour 191 colonnes (AmEx).

La sortie standard de la CLI est un JSON court (`monitoring_cli_result_v1` en
succès, `monitoring_error_v1` en erreur). Codes de sortie : `0` succès sans
alerte, `1` succès avec alerte(s) métier (dérive, qualité ou dégradation de
performance), `2` entrée invalide, population incompatible, registre T25
incompatible ou erreur technique.

## Paramètres et statuts

Tous les seuils par défaut sont dans `infra/monitoring/monitoring_rules.json`
(`monitoring_rules_v1`, empreinte SHA-256 `659df7a8...` reportée dans chaque
sortie et chaque alerte) ; l'empreinte, la version et le catalogue des alertes
sont dérivés des règles actives : dérive numérique/probabilité Wasserstein
>= 0,2 (min 50), catégorielle Jensen-Shannon >= 0,15 (min 50), règle globale
part de colonnes dérivées >= 0,5 (min 2 colonnes évaluées), effectif minimal 50,
taux de manquants comparé exactement `missing / rows > 5 %` (jamais sur le taux
arrondi), colonne toute nulle == 100 %, performance >= 30 labels matures.
Statuts de mesure : `calcule` (0 est une mesure réelle), `indisponible` (score
absent ou colonne toute nulle), `non_evaluable` (effectif insuffisant ou
conditions manquantes). Une distribution de colonne entièrement nulle est
`indisponible` avec `count=0`, `missing_rate=1.0`, `availability_rate=0.0` et
sans moyenne ni quantiles ; en binaire, `f1` vaut `0.0` lorsqu'une des
composantes est indéfinie dans un lot non vide (`precision`/`recall` restent
`null` si leur dénominateur est nul). `label` est une classe prédite ou un
segment, jamais une vérité terrain : la performance n'est calculée que depuis
`--labels`, datée par `label_known_at` et mature à `--as-of`, sinon le libellé
est « performance non évaluable » avec un motif explicite.

Neuvième règle `degradation_performance` (sévérité haute) : alerte calculée
uniquement sur des labels séparés et matures, lorsque chaque lot compte au
moins 100 observations évaluées et que l'ampleur de la dégradation atteint le
seuil (`>=`) : binaire `roc_auc` 0,05, `accuracy` 0,15, `f1` 0,15,
`brier_score` 0,05 (valeur basse meilleure) ; régression `rmse` et `mae`
relatifs 0,25, `r2` absolu 0,1 ; multiclasse `accuracy` et `macro_f1` absolus
0,15. Sans labels séparés et matures, ou si l'effectif est insuffisant, le bloc
`performance.degradation` est `non_evaluable` avec un motif et aucune alerte
n'est émise. Une dérive statistique ne déclenche jamais cette alerte.

Registre T25 : `registry.status` vaut `non_configure` (sans `--registry-uri`)
ou `verifie`. Erreurs code 2 : `registre_invalide`, `registre_indisponible`,
`modele_absent_registre`, `registre_ambigu`, `registre_incompatible`.

## Limites

- Pas de planification, d'exécution depuis DuckDB, de stockage d'historique ni
  de tendance multi-lots : la surveillance s'exécute à la demande sur des
  fichiers avec `model_version` déclarée.
- Prometheus/Grafana, l'exposition continue et l'alerting externe relèvent de
  T27 ; aucun réentraînement ni promotion n'est déclenché automatiquement
  (validation humaine requise).
- Registre T25 : vérification optionnelle en lecture seule d'une base SQLite
  locale (pas de serveur MLflow distant, pas d'écriture, pas d'historique) ; un
  run MLflow doit désigner une seule version enregistrée (`model_version` =
  `run_id`), sinon `registre_ambigu` impose `--registry-model` ou l'enregistrement
  d'un run distinct.
- Preuves locales : Banque T15 observée (2 lots de 50 000 lignes, sans labels
  de vérité terrain : performance et dégradation `non_evaluable`) et KKBox
  synthétique local (60 lignes/lot : dégradation `non_evaluable` car moins de
  100 labels matures). Aucun lot local AmEx ou Telco n'est disponible ; ces
  sources, ainsi que la régression CLV (`revenue_clv` Telco, horizon
  `12 mois`), sont couvertes par les tests bout en bout sur lots synthétiques.
- Le rapport HTML Evidently pèse 3 891 024 à 3 945 041 octets pour 6 à 7
  colonnes, 4 790 829 octets pour 29 colonnes (Telco CLV) et 11 479 648 octets
  pour les 191 colonnes AmEx ; il ne contient que des agrégats, sans identifiant
  client, et n'est pas déterministe octet pour octet.
- Les contrats Banque et CLV ne définissent pas de colonne `label` dédiée :
  la colonne `label` surveillée est alors la classe prédite ou le segment
  publié par le lot de scores.

Voir le contrat détaillé : `docs/contracts/monitoring-v1.md`.
