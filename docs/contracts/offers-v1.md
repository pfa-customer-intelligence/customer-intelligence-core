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

La clé client `customer_key` est préfixée par la source (`<source>:<id>`, DAT-01).
Aucune jointure ni agrégation monétaire entre sources n'est autorisée :
`currency = "source"` et les montants restent dans l'unité de la source, sans
conversion implicite. Une entrée ne porte qu'une seule source.

## 2. Entrée JSON

Schéma : `offers_input_v1`. L'entrée reprend **telles quelles** les sorties T11,
T13 et T15, sans couche intermédiaire. Un jeu synthétique est fourni dans
`models/offers/examples/sample_scores.json` avec `is_simulated = true`.

| Champ | Type | Règle |
|---|---|---|
| `schema_version` | chaîne | `offers_input_v1` |
| `as_of` | date ISO | date de référence de la simulation (fraîcheur, délais) |
| `is_simulated` | booléen | obligatoire pour distinguer démonstration et observation |
| `provenance` | chaîne | origine des scores, jamais une donnée personnelle |
| `churn[]` | table | sortie churn T11, au moins une ligne |
| `clv[]` | table | sortie CLV T13 |
| `segments[]` | table | segments T15 `risk_value_v1` |
| `customer_state[]` | table | état opérationnel du client (hors scores) |

Chaque table est une liste d'objets JSON ou, en Python, un DataFrame (lu par
exemple depuis le Parquet de sortie). Les colonnes ci-dessous sont obligatoires ;
les autres colonnes des sorties sont ignorées.

| Table | Colonnes lues |
|---|---|
| `churn` (T11) | `customer_key`, `prediction_at`, `probability`, `data_origin`, `eligibility_reason`, `model_version` |
| `clv` (T13) | `customer_key`, `as_of`, `revenue_clv`, `amount_unit`, `data_origin`, `unavailable_reason`, `clv_version` |
| `segments` (T15) | `customer_key`, `segment` ∈ `high_risk_high_value`, `high_risk_low_value`, `low_risk_high_value`, `low_risk_low_value`, `unscored` |
| `customer_state` | `customer_key`, `active`, `proposal_in_progress` (RET-02), `last_action_at` |

Une ligne est évaluée par clé de la table `churn` (comme T15). Les motifs de
scores manquants reprennent T15 :

| Situation | Motif |
|---|---|
| `probability` nulle ou `eligibility_reason` renseigné | `no_churn_score` |
| client absent de `clv`, ou `revenue_clv` nulle sans motif | `no_clv` |
| `unavailable_reason` renseigné (ex. `no_survival_model`) | `clv_unavailable:<unavailable_reason>` |

Une valeur nulle (`probability`, `revenue_clv`) n'est **jamais remplacée par
zéro** ni par une offre inventée : elle produit l'un de ces motifs. Un client
absent de `customer_state` est écarté (`customer_inactive`,
`missing_proposal_state`, `missing_last_action_date`).

`no_prior_action = true` (facultatif) signale un historique lu et vide : aucun délai
n'est alors à respecter. Sans ce champ, une `last_action_at` nulle reste une date
inconnue et écarte le client. Aucune date n'est inventée.

### Contrôles de croisement (T15 §5)

L'entrée est **refusée** (`ValueError` ; le CLI écrit un rapport
`status = refused` avec `refusal_reason`) si :

- les clés de `churn`, `clv`, `segments` et `customer_state` n'ont pas toutes la
  même source ;
- les dates `prediction_at` (churn) diffèrent des dates `as_of` (CLV), ou l'une
  d'elles manque ;
- plusieurs `data_origin` sont mélangées (ex. `observed` et `synthetic`) ;
- une clé est dupliquée dans une table ;
- une colonne obligatoire manque ou la table `churn` est vide.

## 3. Catalogue versionné

Fichier : `models/offers/catalog.json` (`schema_version = offers_catalog_v1`).
Chaque offre porte : `id`, `label`, `version`, `valid_from`, `valid_until`,
`sources`, `cost`, `currency = "source"`, `hypothetical_retention_lift`,
`assumption` et des `conditions`.

`cost` est défini **par source**, dans l'unité de la source (`amount_unit =
source`), ex. `{"telco": 5.0, "kkbox": 15.0}`. Un coût unique partagé entre
sources est refusé à la validation du catalogue. Une offre sans coût pour la
source du client est écartée avec `cost_not_defined_for_source`. Le classement
(pénalité de coût) et la sélection sous budget utilisent le coût de la source du
scénario. Coûts telco : 10, 25 et 5 ; coûts kkbox (démonstration) : 30, 45 et 15.

| Condition | Comparaison | Effet |
|---|---|---|
| `churn_min` | `>=` | seuil minimal de risque |
| `churn_max` | `<=` | seuil maximal de risque |
| `clv_min` | `>=` sur `revenue_clv` | seuil minimal de valeur, **par source** (`{"telco": …, "kkbox": …}`) dans l'unité de la source |
| `segments` | appartenance | segments T15 `risk_value_v1` autorisés |
| `active_required` | `active is True` | client actif obligatoire |
| `exclude_in_progress` | `proposal_in_progress is not True` | pas de doublon actif |
| `min_days_since_last_action` | `>=` | délai minimal depuis la dernière action |
| `max_score_age_days` | `<=` | fraîcheur des scores |

Les bornes sont **inclusives** : une valeur exactement égale au seuil est admise.
`clv_min` doit couvrir chaque source de l'offre ; une valeur commune à plusieurs
sources est refusée.
Une offre expirée, non encore valide, hors périmètre ou non éligible est écartée
avec un motif explicite.

`hypothetical_retention_lift` est une hypothèse de simulation, jamais un effet
mesuré. Le champ `assumption` est obligatoire et repris dans chaque sortie.

## 4. Motifs d'écart (vocabulaire stable)

`offer_not_yet_valid`, `offer_expired`, `source_not_allowed`, `source_not_supported`,
`unsupported_currency`, `cost_not_defined_for_source`, `no_churn_score`, `missing_model_version`, `no_clv`,
`clv_unavailable:<motif>`, `missing_clv_version`, `customer_inactive`,
`missing_proposal_state`, `proposal_in_progress`, `churn_below_min`, `churn_above_max`,
`clv_below_min`, `missing_segment`, `segment_not_allowed`, `score_in_future`,
`stale_score`, `missing_last_action_date`, `last_action_in_future`, `recent_action`.

Tous les motifs sont collectés, dans cet ordre, pour une offre donnée. La liste
complète est exposée dans `rejected[].reasons`. La fraîcheur compare
`prediction_at` à `as_of` de la simulation.

Une offre éligible non retenue parce que le client a déjà une offre dans le
scénario est listée dans `not_selected[]` avec le motif `one_offer_per_customer`.

## 5. Classement (NBO-02)

Règles : `models/offers/rules.json` (`rules_version = offers_rules_v1`).

```
risk_n     = clip((probability - risk_low) / (risk_high - risk_low), 0, 1)
value_n    = clip((revenue_clv - value_low[source]) / (value_high[source] - value_low[source]), 0, 1)
cost_n     = clip((cost[source] - cost_low[source]) / (cost_high[source] - cost_low[source]), 0, 1)
score      = round(w_risk * risk_n + w_value * value_n - w_cost * cost_n, digits)
```

Défauts : `w_risk = 0.4`, `w_value = 0.4`, `w_cost = 0.2`, `risk [0,1]`,
`digits = 6`. `value_bounds` et `cost_bounds` sont définis **par source**, dans
l'unité de la source : `value` telco `[0,1000]`, kkbox `[0,3000]` ; `cost` telco
`[0,50]`, kkbox `[0,50]`. Une source sans bornes est refusée.

Départage deterministe : `score décroissant`, puis `customer_key`, puis `offer_id`.
La formule, ses poids et ses bornes sont versionnés ; le LLM ne peut pas les
remplacer par une préférence non vérifiable. Aucun apprentissage d'effet causal
n'est tenté sans campagne réelle et groupe de comparaison.

## 6. Scénarios de coûts et budgets

Un scénario est `{name, budget_amount, source, policy}`. **Un budget porte sur une
seule source** : `source` est obligatoire et un scénario sans source est refusé
(CLI : `nom:budget:source`). `budget_amount = null` signifie « sans plafond » ;
`0` signifie « aucune offre sélectionnée ». La seule politique v1 est
`rank_greedy` : on parcourt le classement et on retient, pour chaque client,
**au plus une offre** : celle de meilleur rang qui tient dans le budget restant
simulé. Les autres offres éligibles du client sont listées dans `not_selected[]`
avec `one_offer_per_customer`.

Aucun coût ni gain n'est additionné entre sources : chaque scénario ne contient
que des clients de sa source, et les comparaisons ne rapprochent que des
scénarios de la même source (`comparisons[].compared_to` = premier scénario de
cette source).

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
| `scenarios[]` | résultats détaillés par source (`selected`, `not_selected`, `rejected`, coûts, gains) |
| `comparisons[]` | écarts par rapport au premier scénario de la même source |

Chaque offre retenue conserve les scores utilisés (`probability`,
`model_version`, `prediction_at`, `revenue_clv`, `amount_unit`, `clv_version`,
`as_of`, `segment`, `data_origin`), la version de classement, le coût simulé, le
gain hypothétique (`revenue_clv × hypothetical_retention_lift`) et son hypothèse. Exemple complet : `models/offers/examples/simulation_output_example.json`.

## 8. Reproduire

Depuis la racine du dépôt :

```bash
python -m models.offers.simulate \
  --input models/offers/examples/sample_scores.json \
  --scenario reference:0:telco \
  --scenario budget_25:25:telco \
  --scenario budget_100:100:telco \
  --output "$HOME/code/pfa-ci/data/offers/simulation.json"
python -m pytest models/offers/test_offers.py -q
```

Résultat observé sur le jeu synthétique (telco) : `reference` 0 offre, coût
simulé 0 ; `budget_25` 5 offres, coût simulé 25.0 ; `budget_100` 6 offres, coût
simulé 30.0 ; budget engagé 0.0 partout. Empreinte des règles
(`rules_fingerprint`) : `a6f3cfabc1a32bd55930575a120e056f4b21e2b82ee5b5f26eaec9b93b1a9f4a`. Tests : **34 réussis**.

Le rapport est refusé s'il pointe dans le dépôt. Les runs MLflow optionnels
(`--log-mlflow`) utilisent une base SQLite locale hors dépôt ou
`MLFLOW_TRACKING_URI` ; aucun secret ni donnée réelle n'est journalisé.

## 9. Limites et points à valider

- Les seuils et poids ci-dessus sont des valeurs de démonstration, pas des
  paramètres métier validés ; ils doivent être confirmés par le groupe.
- Les seuils `clv_min`, les bornes `value_bounds` / `cost_bounds` et les coûts
  kkbox sont des **valeurs de démonstration** à valider par le groupe.
- kkbox ne produit **aucune offre** tant que T13 rend `revenue_clv` nul
  (`unavailable_reason = no_survival_model`) : chaque offre est écartée avec
  `clv_unavailable:no_survival_model`.
- Le lift de rétention est une hypothèse : aucune performance commerciale n'est
  revendiquée avant campagne réelle et évaluation contrôlée.
- `retention_credit_25` nécessite le segment T15 `high_risk_high_value` ; les
  autres sources que telco/kkbox restent hors périmètre.
- T13 Telco ne fournit pas `as_of`, alors que T15 l'exige pour le croisement
  (`prediction_at = as_of`) : la sortie CLV Telco doit porter cette date pour
  être acceptée.
- T21 devra conserver versions, motifs et hypothèses dans sa proposition ;
  T22 appliquera l'engagement budgétaire et le ticket unique.
