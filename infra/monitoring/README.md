# Surveillance des données et modèles (T26, EvidentlyAI)

Module isolé du backend : il lit des lots Parquet/CSV/JSON, exécute de vrais
calculs EvidentlyAI (`ValueDrift` et `DataSummaryPreset`) et écrit hors du dépôt
Git un rapport HTML, un résumé JSON et un fichier d'alertes JSON. Aucune donnée
brute, aucun identifiant client, aucun secret ni rapport généré n'est stocké
dans Git. La vérification du registre T25 est optionnelle et strictement en
lecture seule. Les trois sorties sont préparées et validées dans un dossier
temporaire dédié (même volume que la destination, hors dépôt), puis publiées
sous verrou avec sauvegarde et rollback : un échec laisse le dernier ensemble
valide intact. Pour KKBox `churn_probability`, la maturité suit le contrat
`docs/contracts/kkbox-churn-v1.md` (`expires_at = prediction_at + 1 jour`,
label connu à J+31).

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
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pip check
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m pytest -q infra\monitoring\test_monitoring.py
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-1
C:\Users\eibar\code\pfa-ci\.venv-t26\Scripts\python.exe -m infra.monitoring.demo --output-dir C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954\demo-2
```

La suite compte 33 tests (scénarios 1 à 8, dégradation de performance, registre
T25 en lecture seule, parcours bout en bout Banque/Telco (survie et CLV
`revenue_clv`)/AmEx sur lots synthétiques, intégration Evidently réelle,
colonne de score physique, F1 et distributions nulles, seuil de manquants
exact, identifiants complets, règles personnalisées, régressions KKBox
`test_19` à `test_25` et publication `test_26`/`test_27`). La démo est
déterministe (graine `20261224`, 240 lignes synthétiques KKBox,
`churn_probability`) et rejoue cinq scénarios via la vraie CLI : témoin stable,
dérive variable + score, qualité (manquants) sans vérité terrain, labels
différés et dégradation de performance sans dérive (labels observés inversés).
Elle produit `demo_result.json` avec `all_expected`.

Résultats mesurés du 25/12/2026 (rejeu de la recette dans
`C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954`) :
`pip check` → « No broken requirements found. » (code 0) ; `pytest -q` →
**33 passed, 0 failed, 0 skipped, 10 warnings tiers en 313,87 s** (les
avertissements viennent d'Evidently : `DeprecationWarning` `numpy.core` et
`LitestarDeprecationWarning` `Dependency`/`DependencyKwarg`, aucun du code T26).
Après correction, les tests de régression échouaient sur le code audité
(`6 failed / 3 passed`) et passent tous. Démonstration : code sortie `0`,
`all_expected=true`, 5 checks `true`, Evidently `0.7.23`, empreinte des règles
`659df7a8671993a3f25c3f8c3ae30d3c1e1582de5ab33c1cf5fa32b489f73508` ; les JSON
`monitoring_summary.json` et `monitoring_alerts.json` sont identiques octet
pour octet entre `demo-1` et `demo-2` (le HTML diffère d'un tirage à l'autre à
taille égale). Dans les scénarios avec labels, `performance.provenance.expires_at`
indique `fournies=480`, `deduites=0`, `horizon_jours=30`. Les 7 rapports HTML
de la recette (5 démo, Banque observée, Telco CLV) ont été ouverts dans le
navigateur intégré (Chromium) : chargement complet, DOM rendu, `Dataset
Summary` et widgets de dérive visibles, aucun identifiant client, seule erreur
console un 404 `favicon.ico` (contrôle de rendu, pas pixel ni accessibilité) ;
le HTML AmEx local (10,8 Mo) n'a pas été ouvert dans le navigateur.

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

Règle KKBox `churn_probability` (contrat `docs/contracts/kkbox-churn-v1.md`) :
`prediction_at` est la veille de l'expiration ciblée, `expires_at =
prediction_at + 1 jour`, et le label n'est connu qu'à `expires_at + 30 jours`
(J+31 après `prediction_at`). Une `expires_at` fournie dans les labels et
différente de `prediction_at + 1 jour` est refusée (`expires_at_incoherente`,
`relation="expires_at == prediction_at + 1 jour"`, code 2) ; une `expires_at`
absente ou nulle est déduite ligne à ligne et comptée dans
`performance.provenance.expires_at` (`fournies`, `deduites`,
`horizon_jours=30`, `regle`). Le contrôle d'horizon porte sur l'expiration
effective (`label_known_at >= expires_at + 30 jours`, sinon
`horizon_incompatible`), donc J+30 est refusé et J+31 admissible dès que
`--as-of` atteint J+31 ; une date réelle J+35 reste exclue
(`horizon_non_atteint`) jusqu'à J+35. `expires_at` des variables et des scores
est propagée et confrontée aux labels pour la même observation
(`expires_at_incoherente` en cas de contradiction). Les autres sources et
scores (Telco, AmEx, Banque, CLV) gardent la règle générique. Le lot KKBox
synthétique local historique `C:\Users\eibar\code\pfa-ci\data\churn` (labels à
`expires_at - prediction_at = 10 jours`) est refusé par cette règle stricte :
3 essais `mature`/`early`/`derive` → code 2, `expires_at_incoherente`,
`violations=360`, aucune sortie.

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
Tailles HTML mesurées : 3,89 à 3,95 Mo pour 6 à 7 colonnes, 4 790 829 octets
pour 29 colonnes (Telco CLV), 10 853 559 octets pour 191 colonnes (AmEx
synthétique local, 60 lignes par lot).

Publication : après validation complète (entrées, registre T25, calculs), un
staging `.t26-monitoring-*` est créé dans le parent de la destination (même
volume, hors dépôt). Les trois fichiers y sont générés, sérialisés, contrôlés
par `_assert_no_identifiers`, relus et validés (`<!DOCTYPE html>`, JSON
relisibles et cohérents : alertes, compteurs, statuts). La publication prend
un verrou inter-processus par destination (fichier
`t26-monitoring-locks/<sha256>.lock` dans le dossier temporaire système, hors
destination), sauvegarde les trois fichiers existants, puis remplace HTML,
résumé, alertes via `os.replace`. En cas d'échec avant publication ou pendant
un remplacement (même après le premier fichier), la destination et ses autres
fichiers restent intacts : rollback des trois noms cibles depuis la sauvegarde
(ou suppression s'ils n'existaient pas), nettoyage du seul staging de
l'exécution. Deux exécutions concurrentes vers la même destination sont
sérialisées et l'ensemble final correspond intégralement à l'une des deux.
Codes d'erreur concernés (code 2) : `rapport_html_impossible`,
`fuite_identifiant_client`, `serialisation_impossible`,
`ecriture_impossible`, `publication_impossible` (`details.step` =
`validation|preparation|verrou|sauvegarde|publication`). Limites : pas
d'atomicité transactionnelle multi-fichiers du système de fichiers (arrêt
brutal de la machine entre deux remplacements, verrou externe ou destination
non accessible en écriture), verrou limité à la machine locale.

La sortie standard de la CLI est un JSON court (`monitoring_cli_result_v1` en
succès, `monitoring_error_v1` en erreur). Codes de sortie : `0` succès sans
alerte, `1` succès avec alerte(s) métier (dérive, qualité ou dégradation de
performance), `2` entrée invalide, population incompatible, registre T25
incompatible ou erreur technique. Les noms de fichiers et formats JSON sont
inchangés.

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
  de vérité terrain : performance et dégradation `non_evaluable`). Le lot KKBox
  synthétique local historique (`C:\Users\eibar\code\pfa-ci\data\churn`, 60
  lignes/lot, 360 labels, `expires_at - prediction_at = 10 jours`) est refusé
  par la règle KKBox J+1/J+31 (`expires_at_incoherente`, 360 violations, code
  2) et n'a pas été modifié ; les scénarios KKBox sont couverts par les tests
  `test_19` à `test_25` et la démo. Aucun lot local AmEx ou Telco **observé**
  n'est disponible ; ces sources, ainsi que la régression CLV (`revenue_clv`
  Telco, horizon `12 mois`), sont couvertes par les tests bout en bout sur lots
  synthétiques (des lots synthétiques locaux Banque/Telco CLV/AmEx servent
  uniquement de contrôle de non-régression, sans valeur de preuve observée).
- Le rapport HTML Evidently pèse 3 891 024 à 3 945 041 octets pour 6 à 7
  colonnes, 4 790 829 octets pour 29 colonnes (Telco CLV) et 10 853 559 octets
  pour les 191 colonnes AmEx (60 lignes/lot en local ; > 5 Mo pour 160 lignes
  dans `test_14`) ; il ne contient que des agrégats, sans identifiant client,
  et n'est pas déterministe octet pour octet.
- Publication : verrou et staging locaux à la machine ; pas d'atomicité
  transactionnelle multi-fichiers (un arrêt brutal entre deux remplacements ou
  une destination non inscriptible peut empêcher le rollback) ; le dossier de
  verrou `t26-monitoring-locks` reste dans le dossier temporaire système (aucun
  artefact dans la destination ni dans le dépôt).
- Les contrats Banque et CLV ne définissent pas de colonne `label` dédiée :
  la colonne `label` surveillée est alors la classe prédite ou le segment
  publié par le lot de scores.

## Recette du 25/12/2026 — empreintes mesurées

Dossier de recette :
`C:\Users\eibar\AppData\Local\Temp\opencode\t26-relecture-20261225-092954`.
SHA-256 de `monitoring_summary.json` / `monitoring_alerts.json` (identiques
entre `demo-1` et `demo-2`) et taille du HTML :

| Scénario | Taille résumé / alertes | SHA-256 résumé | SHA-256 alertes | Taille HTML |
|---|---:|---|---|---:|
| `temoin_stable` | 37 677 / 363 o | `dda358f9bb9acc573e43e1e6c1f2d03a940d9decf8985c9c2e626473c98ec277` | `b94c0e5a656cb85194f5affd172d168ecc53d4b5626f64737666149cd523463f` | 3 891 024 o |
| `derive_variable_et_score` | 48 400 / 11 105 o | `eb5516c8d62192bf7d1644471cd5e2413460d38ae1ee4315d499c765d73bee77` | `b3666cb97b7c67604a0d2b40b8c220fd8b68f1f8fa98f9ffaf71a129d2c8a8a5` | 3 891 455 o |
| `qualite_et_sans_verite_terrain` | 36 013 / 3 406 o | `a655a7b6065d25e08b4aefa8f87db9f32519b4513ae258020f41f0a1b4b521db` | `b38ad98b39aaf9ebbd65f5a949163d876c00cef0158ffbd9b635aab9f2851359` | 3 891 623 o |
| `labels_differes` | 34 645 / 363 o | `c0a10c1a8b04a99076b8e5d637f123704e5a998ca8382ab55c7226ebf9f90c47` | `b94c0e5a656cb85194f5affd172d168ecc53d4b5626f64737666149cd523463f` | 3 891 024 o |
| `degradation_performance_sans_derive` | 45 309 / 7 876 o | `e3962a8c23e6ead8ec8f997c9707f2fc86313ea4e7f90e73ff4d3dddcac8d641` | `b7b05198c6427223d77ea023eeaa9ddb418d7169642cfd5debb334a94295f680` | 3 891 024 o |

Autres contrôles de non-régression (hors dépôt) :

| Recette | Sortie | Résumé (taille, SHA-256) | Alertes (taille, SHA-256) | HTML |
|---|---|---|---|---|
| Banque T15 observée (50 000 lignes/lot) | code 1, 1 alerte `derive_variable` `history_days` `0.30329392 >= 0.2` (`d7779597…`), JSON identiques aux preuves antérieures | 39 540 o, `33064749b36e2a45f9abbbf8d72a808767149d4cbb7969facd60f3aa8c667bf1` | 3 941 o, `937d4e4fa43ed07c2cca397384e4400d50391f1337b05d9eff44668af06b99cb` | 3 945 041 o, SHA `4695bbe314ac532aef327cf3c16c9f6a8c482fc369ea81fb545cf70763da3eb5` |
| Telco CLV synthétique | code 1, 3 alertes `degradation_performance` (`mae`, `r2`, `rmse`), JSON identiques aux preuves antérieures | 111 734 o, `11bfe8208c99440439886d7de4f4a47f75e2c4101ddc96c972b708fd6202664b` | 11 472 o, `0a7f2344788c01579cc1b937f1df51b671e5cacb9a19f6d3a6f4106f01b55b64` | 4 790 829 o, SHA `1f7b1acf9b1ce5cc6996050f2f4b9790c3afb4d957418383424d78278a3293f6` |
| AmEx synthétique local (60 lignes/lot, 191 colonnes) | code 1, 109 alertes (2 haute, 107 moyenne), JSON identiques aux preuves antérieures | 896 300 o, `9e3abc9d5e08bd7aaae246269188b5a2d64377900bcaefb6491ac19f68726559` | 379 510 o, `8f6df3034acad70bea350ca4a24699d267474c0615f4a44bd0a7c225e2382937` | 10 853 559 o |
| KKBox synthétique local historique (`data\churn`, 3 essais) | code 2, `expires_at_incoherente`, 360 violations, aucune sortie | — | — | — |

Voir le contrat détaillé : `docs/contracts/monitoring-v1.md`.
