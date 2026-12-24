# Surveillance des données et modèles (T26, EvidentlyAI)

Module isolé du backend : il lit des lots Parquet/CSV/JSON, exécute de vrais
calculs EvidentlyAI (`ValueDrift`) et écrit hors du dépôt Git un rapport HTML,
un résumé JSON et un fichier d'alertes JSON. Aucune donnée brute, aucun
identifiant client, aucun secret ni rapport généré n'est stocké dans Git.

## Installation (environnement dédié, hors dépôt)

```powershell
python -m venv C:\Users\eibar\code\pfa-ci\.venv-t26
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pip install -r infra\monitoring\requirements.txt
```

Version vérifiée par exécution réelle : Python 3.12.10, `evidently==0.7.23`
(API `Report(metrics=[ValueDrift(...)], include_tests=True)`,
`Dataset.from_pandas(..., data_definition=DataDefinition(...))`,
`snapshot.dict()`, `snapshot.save_html()`).

## Tests et démonstration

Depuis la racine du dépôt :

```powershell
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pytest -q infra\monitoring\test_monitoring.py
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-demo-final
```

La démo est déterministe (graine `20261224`, 240 lignes synthétiques KKBox,
`churn_probability`) et rejoue quatre scénarios via la vraie CLI : témoin
stable, dérive variable + score, qualité (manquants) sans vérité terrain,
labels différés. Elle produit `demo_result.json` avec `all_expected`.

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
`--data-origin`, `--model-version`, `--output-dir` (obligatoire, refusé dans un
dépôt Git). Les variables sont lues sans DuckDB (pandas/pyarrow).

## Sorties (toujours hors dépôt Git)

| Fichier | Contenu |
|---|---|
| `evidently_report.html` | Rapport EvidentlyAI `ValueDrift` par colonne évaluée (numérique : Wasserstein ; catégorielle : Jensen-Shannon) |
| `monitoring_summary.json` | Schéma `monitoring_summary_v1` : lots, compatibilité, qualité, distributions, dérive, performance observée, moteur, alertes |
| `monitoring_alerts.json` | Schéma `monitoring_alerts_v1` : alertes au format T24 + champs T26/T27 |

La sortie standard de la CLI est un JSON court (`monitoring_cli_result_v1` en
succès, `monitoring_error_v1` en erreur). Codes de sortie : `0` succès sans
alerte, `1` succès avec alerte(s) métier, `2` entrée invalide ou erreur
technique.

## Paramètres et statuts

Tous les seuils sont dans `infra/monitoring/monitoring_rules.json`
(`monitoring_rules_v1`, empreinte SHA-256 reportée dans chaque sortie et
chaque alerte) : dérive numérique/probabilité Wasserstein >= 0,2 (min 50),
catégorielle Jensen-Shannon >= 0,15 (min 50), règle globale part de colonnes
dérivées >= 0,5 (min 2 colonnes évaluées), effectif minimal 50, taux de
manquants > 5 %, colonne toute nulle == 100 %, performance >= 30 labels
matures. Statuts de mesure : `calcule` (0 est une mesure réelle),
`indisponible` (score absent ou colonne toute nulle), `non_evaluable`
(effectif insuffisant ou conditions manquantes). `label` est une classe prédite
ou un segment, jamais une vérité terrain : la performance n'est calculée que
depuis `--labels`, datée par `label_known_at` et mature à `--as-of`, sinon le
libellé est « performance non évaluable » avec un motif explicite.

## Limites

- Pas de planification, d'exécution depuis DuckDB, de stockage d'historique ni
  d'intégration MLflow automatique : la surveillance s'exécute à la demande sur
  des fichiers avec `model_version` déclarée.
- Prometheus/Grafana, l'exposition continue et l'alerting externe relèvent de
  T27 ; aucun réentraînement ni promotion n'est déclenché automatiquement.
- La comparaison de performance entre lots est indicative et ne déclenche pas
  d'alerte dans le catalogue `monitoring_rules_v1`.
- Le rapport HTML Evidently pèse environ 3,8 Mo par exécution (données
  agrégées uniquement, sans identifiant client).
- Les contrats Banque et CLV ne définissent pas de colonne `label` dédiée :
  la colonne `label` surveillée est alors la classe prédite ou le segment
  publié par le lot de scores.

Voir le contrat détaillé : `docs/contracts/monitoring-v1.md`.
