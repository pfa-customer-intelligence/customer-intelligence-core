# Contrat proposé T16 — offres, éligibilité et simulation v1

Statut : **v1 de socle**, à valider par le groupe avant intégration T21–T23.
Code : `models/offers/`. Dépendances : T11 (churn), T12/T13 (CLV), T15 (segments), Phase 2 validée.

Le moteur produit des **candidates simulés** : il ne crée ni proposition persistée,
ni ticket CRM, ni engagement budgétaire. La validation humaine et le contrôle
concurrent du budget relèvent de T22. Aucun gain n'est présenté comme un effet
causal mesuré : les hypothèses d'efficacité sont déclarées dans le catalogue.

## 1. Périmètres admis

| Source | Support | Raison |
|---|---|---|
| `telco` | oui | churn T11 et CLV T13 exploitables |
| `kkbox` | oui | churn T11 et revenu/CLV T13 exploitables |
| `amex` | non | score de défaut uniquement, jamais utilisé comme churn |
| `bank` | non | ni churn ni CLV validée |

`assess_source_support(source)` renvoie `{supported, source, reason}` sans lever d'erreur.
Une offre hors périmètre est écartée avec `source_not_supported` ou `source_not_allowed`.

La clé client est préfixée par la source (`<source>:<id>`, DAT-01). Aucune jointure
ni agrégation monétaire entre sources n'est autorisée : `currency = "source"` et
les montants restent dans l'unité de la source, sans conversion implicite.

## 2. Entrée JSON

Schéma : `offers_input_v1`. Un jeu synthétique est fourni dans
`models/offers/examples/sample_scores.json` avec `is_simulated = true`.

| Champ | Type | Règle |
|---|---|---|
| `schema_version` | chaîne | `offers_input_v1` |
| `as_of` | date ISO | date de référence des comparaisons |
| `is_simulated` | booléen | obligatoire pour distinguer démonstration et observation |
| `provenance` | chaîne | origine des scores, jamais une donnée personnelle |
| `customers[]` | liste | non vide |

Chaque élément de `customers[]` :

| Champ | Type | Règle |
|---|---|---|
| `customer_id` | chaîne | `<source>:<id>` obligatoire |
| `source` | chaîne | `telco` ou `kkbox` pour les scénarios intégrés |
| `active` | booléen | requis ; `null` écarte l'offre |
| `churn_probability` | nombre `[0,1]` | score T11 ; absent ⇒ `missing_churn_score` |
| `churn_model_version` | chaîne | version du modèle T11, obligatoire pour traçabilité |
| `clv_amount` | nombre >= 0 | revenu CLV T13 ; absent ⇒ `missing_clv` |
| `clv_model_version` | chaîne | version T13, obligatoire pour traçabilité |
| `clv_currency`, `amount_unit` | chaîne | `source` uniquement |
| `clv_horizon_months` | entier | horizon T13, ex. 12 |
| `score_at` | date ISO | date des scores ; absente ⇒ `missing_score_date` |
| `data_origin` | chaîne | `observed`, `replay` ou `simulated` quand connu |
| `risk_segment`, `value_segment` | chaîne | segments T15 ; requis si l'offre les contraint |
| `proposal_in_progress` | booléen | `true` bloque la proposition (RET-02) |
| `last_action_at` | date ISO | utilisée pour le délai minimal depuis la dernière action |

Une valeur manquante ou non calculable reste **nulle** et produit un motif : elle
n'est jamais remplacée par zéro ni par une offre inventée.

## 3. Catalogue versionné

Fichier : `models/offers/catalog.json` (`schema_version = offers_catalog_v1`).
Chaque offre porte : `id`, `label`, `version`, `valid_from`, `valid_until`,
`sources`, `cost`, `currency = "source"`, `hypothetical_retention_lift`,
`assumption` et des `conditions`.

| Condition | Comparaison | Effet |
|---|---|---|
| `churn_min` | `>=` | seuil minimal de risque |
| `churn_max` | `<=` | seuil maximal de risque |
| `clv_min` | `>=` | seuil minimal de valeur |
| `risk_segments`, `value_segments` | appartenance | segments T15 autorisés |
| `active_required` | `active is True` | client actif obligatoire |
| `exclude_in_progress` | `proposal_in_progress is not True` | pas de doublon actif |
| `min_days_since_last_action` | `>=` | délai minimal depuis la dernière action |
| `max_score_age_days` | `<=` | fraîcheur des scores |

Les bornes sont **inclusives** : une valeur exactement égale au seuil est admise.
Une offre expirée, non encore valide, hors périmètre ou non éligible est écartée
avec un motif explicite.

`hypothetical_retention_lift` est une hypothèse de simulation, jamais un effet
mesuré. Le champ `assumption` est obligatoire et repris dans chaque sortie.

## 4. Motifs d'écart (vocabulaire stable)

`offer_not_yet_valid`, `offer_expired`, `source_not_allowed`, `source_not_supported`,
`unsupported_currency`, `missing_churn_score`, `missing_churn_model_version`,
`missing_clv`, `missing_clv_model_version`, `missing_score_date`, `customer_inactive`,
`missing_proposal_state`, `proposal_in_progress`, `churn_below_min`, `churn_above_max`,
`clv_below_min`, `missing_risk_segment`, `risk_segment_not_allowed`,
`missing_value_segment`, `value_segment_not_allowed`, `score_in_future`,
`stale_score`, `missing_last_action_date`, `last_action_in_future`, `recent_action`.

Tous les motifs sont collectés, dans cet ordre, pour une offre donnée. La liste
complète est exposée dans `rejected[].reasons`.

## 5. Classement (NBO-02)

Règles : `models/offers/rules.json` (`rules_version = offers_rules_v1`).

```
risk_n     = clip((churn_probability - risk_low) / (risk_high - risk_low), 0, 1)
value_n    = clip((clv_amount - value_low) / (value_high - value_low), 0, 1)
cost_n     = clip((cost - cost_low) / (cost_high - cost_low), 0, 1)
score      = round(w_risk * risk_n + w_value * value_n - w_cost * cost_n, digits)
```

Défauts : `w_risk = 0.4`, `w_value = 0.4`, `w_cost = 0.2`, bornes
`risk [0,1]`, `value [0,1000]`, `cost [0,50]`, `digits = 6`.

Départage deterministe : `score décroissant`, puis `customer_id`, puis `offer_id`.
La formule, ses poids et ses bornes sont versionnés ; le LLM ne peut pas les
remplacer par une préférence non vérifiable. Aucun apprentissage d'effet causal
n'est tenté sans campagne réelle et groupe de comparaison.

## 6. Scénarios de coûts et budgets

Un scénario est `{name, budget_amount, source?, policy}`. `budget_amount = null`
signifie « sans plafond » ; `0` signifie « aucune offre sélectionnée ». La seule
politique v1 est `rank_greedy` : on parcourt le classement et on retient une offre
si son coût tient dans le budget restant simulé.

Invariants vérifiés par les tests :

- `budget_engaged = false` à tous les niveaux ;
- `cost.budget_committed = 0.0`, `cost.is_real_expense = false` ;
- `selected[].decision = "simulated_candidate_only"` et
  `requires_manager_approval = true` ;
- l'entrée JSON n'est pas modifiée ; aucun ticket, proposition ou réservation
  n'est créé ;
- `hypothetical_gain.is_simulated = true` et `causal_effect_measured = false` ;
- les comparaisons entre scénarios portent les mêmes indicateurs de simulation.

Le budget est un plafond de sélection, pas une dépense. Le contrôle concurrent
et l'engagement effectif sont implémentés dans T22, après validation du manager.

## 7. Sortie JSON

Schéma : `offers_simulation_v1`. Champs racine :

| Champ | Signification |
|---|---|
| `schema_version`, `input_schema_version` | versions des contrats |
| `as_of`, `input_fingerprint` | date et empreinte de l'entrée |
| `rules_version`, `catalog_version`, `rules_fingerprint` | traçabilité des règles |
| `input_is_simulated`, `input_provenance` | provenance déclarée |
| `assumptions` | devises, absence de conversion, lift simulé, fraîcheur |
| `commitment` | toujours zéro, étape `T16_simulation` |
| `budget_engaged` | toujours `false` |
| `scenarios[]` | résultats détaillés (sélection, écarts, coûts, gains) |
| `comparisons[]` | écarts par rapport au scénario de référence |

Chaque offre retenue conserve les scores utilisés, leurs versions, la date de
score, la version de classement, le coût simulé, le gain hypothétique et son
hypothèse. Exemple complet : `models/offers/examples/simulation_output_example.json`.

## 8. Reproduire

Depuis la racine du dépôt :

```bash
python -m models.offers.simulate \
  --input models/offers/examples/sample_scores.json \
  --scenario reference:0 \
  --scenario budget_25:25 \
  --scenario budget_100:100 \
  --output "$HOME/code/pfa-ci/data/offers/simulation.json"
python -m pytest models/offers/test_offers.py -q
```

Le rapport est refusé s'il pointe dans le dépôt. Les runs MLflow optionnels
(`--log-mlflow`) utilisent une base SQLite locale hors dépôt ou
`MLFLOW_TRACKING_URI` ; aucun secret ni donnée réelle n'est journalisé.

## 9. Limites et points à valider

- Les seuils et poids ci-dessus sont des valeurs de démonstration, pas des
  paramètres métier validés ; ils doivent être confirmés par le groupe.
- Le lift de rétention est une hypothèse : aucune performance commerciale n'est
  revendiquée avant campagne réelle et évaluation contrôlée.
- `retention_credit_25` nécessite un segment de risque `high` ou `critical`
  issu de T15 ; les autres sources que telco/kkbox restent hors périmètre.
- T21 devra conserver versions, motifs et hypothèses dans sa proposition ;
  T22 appliquera l'engagement budgétaire et le ticket unique.
