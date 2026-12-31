# T16 — Moteur d'offres et de simulation

Moteur deterministe et versionné qui filtre les offres, les classe, puis compare
des scénarios de coûts et budgets. **La simulation n'engage aucun budget** : elle
ne crée ni proposition persistée, ni ticket, ni réservation. Les gains affichés
sont des hypothèses explicitement signalées.

Contrat : [`../../docs/contracts/offers-v1.md`](../../docs/contracts/offers-v1.md).
Dépendances : T11 (churn), T12/T13 (CLV), T15 (segments). L'entrée reprend telles
quelles les sorties T11 (`probability`, `prediction_at`…), T13 (`revenue_clv`,
`as_of`…) et T15 (`segment` `risk_value_v2`), avec les contrôles de T15 §5 : une
seule source, `prediction_at = as_of`, une seule `data_origin`, aucune clé
dupliquée ; sinon refus explicite.

## Structure

| Fichier | Rôle |
|---|---|
| `catalog.json` | Catalogue versionné des offres (`offers_catalog_v1`) |
| `rules.json` | Règles de classement et fraîcheur (`offers_rules_v1`) |
| `rules.py` | Validation du catalogue, versions et empreinte SHA-256 |
| `engine.py` | Éligibilité, motifs d'écart, classement, scénarios, rapport |
| `simulate.py` | CLI JSON, garde-fou « hors dépôt » |
| `tracking.py` | Journalisation MLflow optionnelle, locale et sans secret |
| `examples/sample_scores.json` | Scores **synthétiques** (telco) aux colonnes T11/T13/T15 |
| `examples/simulation_output_example.json` | Rapport produit par le CLI, marqué `is_simulated` |
| `test_offers.py` | 34 vérifications automatisées |

## Périmètres

`telco` et `kkbox` sont supportés (churn + CLV exploitables). `amex` est un score
de défaut et n'est jamais traité comme un churn ; `bank` n'a pas de CLV validée.
`assess_source_support()` fournit un diagnostic sans lever d'erreur.

## Reproduire (depuis la racine du dépôt)

```bash
python -m models.offers.simulate \
  --input models/offers/examples/sample_scores.json \
  --scenario reference:0:telco \
  --scenario budget_25:25:telco \
  --scenario budget_100:100:telco \
  --output "$HOME/code/pfa-ci/data/offers/simulation.json"
```

Le format d'un scénario est `nom:budget:source` : un budget porte sur une seule
source, et un scénario sans source est refusé. `budget` peut valoir `none` (pas
de plafond). Chaque client reçoit au plus une offre par scénario (la mieux classée
qui tient dans le budget restant) ; ses autres offres éligibles sont listées avec
`one_offer_per_customer`. Les seuils `clv_min`, les bornes `value_bounds` /
`cost_bounds` et le coût `cost` des offres sont définis par source, dans l'unité
de la source ; un coût partagé entre sources est refusé, et une offre sans coût
pour la source est écartée (`cost_not_defined_for_source`). Le chemin de
sortie est refusé s'il est dans le dépôt Git ; une entrée refusée produit un
rapport `status = refused` avec son motif.

Pour journaliser l'expérimentation dans MLflow (installation :
`pip install -r models/offers/requirements.txt`) :

```bash
python -m models.offers.simulate ... --log-mlflow
```

Par défaut la base SQLite est `$HOME/code/pfa-ci/data/offers/mlflow/tracking.db`,
hors du dépôt. `MLFLOW_TRACKING_URI` ou `--tracking-uri` permet de la remplacer.

## Vérifications

```bash
python -m pytest models/offers/test_offers.py -q
```

Résultat observé : **34 tests réussis**. Ils couvrent :

- catalogue invalide (coût négatif, lift hors `[0,1]`, identifiants dupliqués) ;
- offres expirées, hors périmètre, sources non supportées, devises non converties ;
- scores manquants jamais remplacés par zéro (`no_churn_score`, `no_clv`,
  `clv_unavailable:<motif>`), seuils inclusifs exacts ;
- lecture de DataFrames lus depuis Parquet aux colonnes exactes T11/T13/T15,
  anciens noms refusés ;
- refus des entrées incompatibles (source, `prediction_at` ≠ `as_of`, mélange
  `observed`/`synthetic`, clé dupliquée), motif dans le rapport du CLI ;
- scénario sans source refusé, comparaisons limitées à une même source ;
- une seule offre par client, la mieux classée qui tient dans le budget ;
- seuils, bornes et coûts par source (coût partagé refusé,
  `cost_not_defined_for_source`) ;
- doublon actif, scores périmés, action trop récente ;
- classement deterministe et pénalité de coût ;
- absence d'offre acceptable sans offre inventée ;
- plafond budgétaire, zéro engagement, non-mutation de l'entrée ;
- gain hypothétique signalé et comparaisons entre scénarios ;
- CLI hors dépôt et traçabilité MLflow (module simulé dans les tests).

## Résultat livré

`examples/simulation_output_example.json` est produit par la commande ci-dessus
sur le jeu synthétique telco (9 clients) : référence à budget 0 (aucune offre),
budget 25 (5 offres, coût simulé 25.0), budget 100 (6 offres, coût simulé 30.0).
Dans tous les cas `budget_committed = 0.0` et `budget_engaged = false`.
Empreinte des règles (`rules_fingerprint`) :
`a6f3cfabc1a32bd55930575a120e056f4b21e2b82ee5b5f26eaec9b93b1a9f4a`.

## Limites

- Seuils, poids et lifts sont des valeurs de démonstration à valider par le groupe.
- Les seuils `clv_min`, les bornes `value_bounds` / `cost_bounds` et les coûts
  kkbox sont des **valeurs de démonstration** à valider par le groupe.
- kkbox a une CLV depuis T33, mais ses scores portent sur 2017 et l'état du client reste
  inconnu : aucune offre (`stale_score`, `customer_inactive`).
- T13 Telco ne fournit pas `as_of`, alors que T15 l'exige pour le croisement
  (`prediction_at = as_of`).
- Aucun effet de rétention n'est mesuré ni promis : il faut une campagne réelle
  avec groupe de comparaison pour en parler.
- L'engagement budgétaire, la validation manager et le ticket unique sont T22.
- Aucune donnée client ni secret n'est commité ; les rapports restent hors dépôt.
