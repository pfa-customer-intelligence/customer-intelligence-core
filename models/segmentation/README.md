# T15 — Segmentation client

Segmentation reproductible et traçable de la remise TTRS (T04, source `bank`, origine
`observed`, clés `bank:ttrs:<party_rk>`) et croisement risque / valeur des sources churn
(T11) et CLV (T13). Contrats versionnés : [`docs/contracts/segmentation-v1.md`](../../docs/contracts/segmentation-v1.md)
(règles `bank_activity_v1` et `risk_value_v1`). Aucun fichier de données, d'affectation
ligne par ligne ou de rapport avec identifiant n'est versionné : toutes les sorties
vont hors du dépôt (`../data/...`).

## Contenu

| Fichier | Rôle |
| --- | --- |
| `registry.py` | Règles versionnées : `bank_activity_v1` (fenêtre 30 j, seuil `frequent_count`, grille 3..10, motifs), `risk_value_v1`, constat de stabilité par seuil, empreintes SHA-256 |
| `bank.py` | Segmentation comportementale TTRS (`segment_bank`), rapport agrégé (`aggregate_report`), CLI |
| `report.py` | Rapport agrégé complet : seuils comparés, stabilité multi-dates, transitions agrégées, évaluation risque / valeur par source, CLI |
| `risk_value.py` | Croisement churn / valeur par source avec refus si source, date ou origine incompatibles |
| `verify_ttrs.py` | Vérification de la remise TTRS (manifeste `quality.json`, empreintes, schéma, clés, cohérence, couverture des fenêtres, raccordement Gold) |
| `test_bank.py`, `test_report.py` | Tests : fenêtre, bornes, motifs, traçabilité, profils, seuils, stabilité, risque / valeur, vérification |

## Installation et tests

```sh
python -m pip install -r models/segmentation/requirements.txt
python -m unittest models.segmentation.test_bank models.segmentation.test_report -v
```

## Règle comportementale `bank_activity_v1`

Fenêtre de 30 jours **antérieurs** à `as_of`, `as_of` exclu : `[as_of - 30 jours, as_of)`.
La fenêtre doit être couverte par le lot (première date `<= as_of - 30`, dernière date
`>= as_of - 1`), sinon l'extraction est refusée : une fenêtre tronquée ne doit jamais
être lue comme une absence d'activité.

| Segment | Motif | Condition |
| --- | --- | --- |
| `frequent` | `operations_at_least_threshold` | `operations_30d >= 5` (seuil retenu) |
| `occasional` | `operations_below_threshold` | 1 à 4 opérations dans la fenêtre |
| `no_recent_activity` | `no_operation_in_window` | Historique connu avant `as_of`, aucune opération dans la fenêtre |
| `no_history` | `no_history_before_as_of` | Aucune opération avant `as_of` ; mesures nulles |
| *(hors population)* | `observed_after_as_of`, `no_observation` | `eligible = false`, `segment = NULL`, motif explicite |

- **Population éligible à `as_of`** : clients du registre observés strictement avant
  `as_of` (une opération `< as_of`, ou `first_seen_date < as_of` si le registre porte
  cette colonne optionnelle). Un client vu pour la première fois à ou après `as_of` est
  **hors population** (`observed_after_as_of`), jamais classé `no_history` ni
  `no_recent_activity`. Sans opération datée ni date de première observation :
  `no_observation`.
- **Absence d'activité n'est pas une résiliation.** `no_recent_activity` est un état
  d'observation.
- **Devise et unité monétaire inconnues** (`currency_status = unknown` dans
  `quality.json`) : la règle n'utilise jamais les montants (`amount_raw`), uniquement le
  comportement (dates, nombre d'opérations, jours actifs, catégories).
- **Traçabilité** : chaque ligne d'affectation porte `source`, `customer_key`,
  `data_origin`, `batch_id`, `origin`, `as_of`, `rule_version`, `frequent_count`,
  `rule_fingerprint`, les mesures, `segment`, `segment_reason`, `segment_reason_rule`,
  `eligible`. Chaque ligne sans score (hors population) a un motif explicite, jamais un
  zéro ou un score inventé.

## Commandes (sorties hors dépôt, fichiers neufs)

```sh
# Vérification de la remise TTRS (empreintes, clés, schéma, fenêtres, Gold)
python -m models.segmentation.verify_ttrs \
  --directory ../data/bank/remise-bank \
  --as-of 2020-03-01 --as-of 2020-02-01 --as-of 2020-01-01 --as-of 2019-12-01 --as-of 2019-07-01 \
  --report ../data/segmentation/verify-ttrs.json

# Affectations d'une date (une ligne par client TTRS) + rapport agrégé de la date
python -m models.segmentation.bank \
  --transactions ../data/bank/remise-bank/bank_transactions.parquet \
  --customers ../data/bank/remise-bank/bank_customers.parquet \
  --as-of 2020-03-01 \
  --batch-id ttrs-654843a-run2 --origin silver/ttrs-654843a-run2 \
  --output ../data/segmentation/assignments-bank_activity_v1-20200301.parquet

# Rapport agrégé complet : seuils comparés, stabilité 2019-12 → 2020-03, risque / valeur
python -m models.segmentation.report \
  --transactions ../data/bank/remise-bank/bank_transactions.parquet \
  --customers ../data/bank/remise-bank/bank_customers.parquet \
  --as-of 2020-03-01 \
  --output ../data/segmentation/report-20200301.json
```

Les CLI refusent un `--output` / `--report` situé dans le dépôt ou déjà existant. Le
rapport ne contient que des agrégats (effectifs, parts, profils médians/moyens,
couverture, matrices de transition agrégées) : aucun identifiant client, aucun montant.

## Résultats sur la remise TTRS réelle

Remise `../data/bank/remise-bank`, révision source `654843ad…`, lot `ttrs-654843a-run2`
(provenance `silver/ttrs-654843a-run2`), licence CC-BY-NC-SA-4.0. `verify_ttrs` :
**ok** — 14 287 287 opérations, 50 000 clients, 37 catégories, 2019-01-01 → 2020-02-29,
0 opération orpheline, `data_origin = observed`, `is_simulated = false`,
`currency_status = unknown`, SHA-256 des exports conformes à `quality.json`, 5 fenêtres
de 30 jours vérifiées et couvertes (dont 1 180 383 opérations pour `[2020-01-31,
2020-02-29]`). Raccordement Gold : `unavailable` (aucune connexion PostgreSQL
configurée dans l'environnement d'exécution ; non bloquant).

### Date de référence 2020-03-01, seuil 5

50 000 clients, 50 000 éligibles (couverture 1,000), 0 hors population.

| Segment | Clients | Part des éligibles | Récence médiane | Opérations 30 j (médiane / moyenne) | Catégories 30 j (médiane) | Actifs | Multi-catégories |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `frequent` | 29 751 | 59,5 % | 1 j | 28 / 38,9 | 7 | 100 % | 98,7 % |
| `occasional` | 11 470 | 22,9 % | 12 j | 2 / 2,0 | 1 | 100 % | 40,7 % |
| `no_recent_activity` | 8 779 | 17,6 % | 111 j | 0 / 0 | 0 | 0 % | 0 % |
| `no_history` | 0 | 0 % | — | — | — | — | — |

### Seuils comparés (2020-03-01)

| Seuil (`operations_30d >=`) | 3 | 4 | 5 (retenu) | 6 | 7 | 8 | 10 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `frequent` | 33 401 | 31 404 | 29 751 | 28 329 | 27 176 | 26 085 | 24 227 |
| `occasional` | 7 820 | 9 817 | 11 470 | 12 892 | 14 045 | 15 136 | 16 994 |

Le segment `no_recent_activity` (8 779) est indépendant du seuil ; la variation du nombre
de `frequent` par rapport au seuil précédent est reportée dans le rapport
(`frequent_change_vs_previous`).

### Stabilité entre dates et justification du seuil 5

Parts de `frequent` parmi les éligibles, dates 2019-12-01, 2020-01-01, 2020-02-01,
2020-03-01 (seuil 5) :

| Date | Éligibles | `frequent` | `occasional` | `no_recent_activity` | Hors population |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2019-12-01 | 49 501 | 32 144 (64,9 %) | 11 155 (22,5 %) | 6 202 (12,5 %) | 499 (`observed_after_as_of`) |
| 2020-01-01 | 50 000 | 32 457 (64,9 %) | 10 769 (21,5 %) | 6 774 (13,5 %) | 0 |
| 2020-02-01 | 50 000 | 29 959 (59,9 %) | 11 638 (23,3 %) | 8 403 (16,8 %) | 0 |
| 2020-03-01 | 50 000 | 29 751 (59,5 %) | 11 470 (22,9 %) | 8 779 (17,6 %) | 0 |

Transitions agrégées entre dates consécutives (clients éligibles aux deux dates) : 21,7 %
(2019-12 → 2020-01), 22,0 % (2020-01 → 02), 21,1 % (2020-02 → 03) de changements de
segment. Les 499 clients vus seulement à partir du 2020-01-01 sont comptés hors
population au 2019-12-01 et n'entrent dans aucune transition.

Comparaison des seuils sur les 4 dates (agrégats ; part `frequent` min–max, taux moyen de
changement de segment entre dates consécutives) :

| Seuil | Part `frequent` min–max (moyenne) | Changement moyen |
| --- | --- | ---: |
| 3 | 66,8–72,4 % (69,7 %) | 19,3 % |
| 4 | 62,8–68,4 % (65,7 %) | 20,8 % |
| **5** | **59,5–64,9 % (62,3 %)** | **21,6 %** |
| 6 | 56,7–62,2 % (59,5 %) | 22,1 % |
| 7 | 54,4–59,7 % (57,0 %) | 22,3 % |

Le seuil 5 est retenu : c'est le plus petit seuil de la grille dont la part de `frequent`
reste sous 65 % à chaque date, avec l'écart entre dates le plus faible (5,4 points) et
un taux de changement (21,6 %) proche des seuils voisins (pas de zone instable). Les
seuils plus bas (3, 4) produisent un segment `frequent` majoritaire (≥ 66,8 %) moins
discriminant. Le nombre de `frequent` décroît régulièrement avec le seuil (grille à
2020-03-01 ci-dessus). Les seuils 8 et 10 n'ont pas pu être mesurés sur les quatre dates
lors de la recette (erreur mémoire DuckDB) : seul le 2020-03-01 figure au rapport. Ce
tableau est une mesure de comparaison, pas une preuve : le seuil reste un paramètre
métier configurable (`--frequent-count`).

## Segments risque / valeur (`risk_value_v1`)

Le croisement churn T11 / CLV T13 n'accepte que des entrées **de même source**,
compatibles en date de référence et en provenance (`data_origin`) ; sinon le croisement
est **refusé** (`ValueError`) : sources différentes, dates différentes (`prediction_at`
≠ `as_of`), origines différentes (`observed` contre `synthetic`), clés dupliquées.
Segments : `high_risk_high_value`, `high_risk_low_value`, `low_risk_high_value`,
`low_risk_low_value` (`probability >= 0,5`, `revenue_clv > 0`), et `unscored` avec motif
explicite (`no_churn_score`, `no_clv`, `clv_unavailable:<motif>`).

| Source | Risque / valeur | Raison |
| --- | --- | --- |
| `kkbox` | Oui, sous conditions | Churn T11 observé et revenu T13 ; `revenue_clv` nul avec `no_survival_model` (aucun modèle de survie KKBox) → `unscored` documenté, `amount_unit = source` |
| `telco` | Oui, sous conditions | Churn T11 et CLV T13 sur Telco synthétique ; jamais croisé avec du observé |
| `bank` (TTRS) | **Non** | TTRS ne fournit ni churn, ni CLV, ni revenu/marge/devise : seul le module comportemental `bank_activity_v1` s'applique, indépendamment |
| `amex` | **Non applicable** | Le score de défaut AmEx (T14) est un score de défaut expérimental, distinct du churn |

Le module comportemental TTRS s'exécute donc indépendamment ; aucune segmentation
risque / valeur n'est produite pour TTRS.

## Limites et points ouverts

- **Devise inconnue** : aucun agrégat en montant, aucune valeur monétaire TTRS.
- **Absence de résiliation** : `no_recent_activity` n'est pas une résiliation ; TTRS ne
  porte pas de date de clôture exploitable ici.
- **Couverture Gold** : les vues `gold.gold_bank_*` n'ont pas pu être vérifiées
  (PostgreSQL non joignable, `unavailable`) ; la vérification devient `ok` dès que
  `POSTGRES_*` ou `T15_POSTGRES_DSN` pointe vers la base de l'équipe.
- **Dates 2019-01-01 → 2019-06-30** : fenêtres non couvertes par le lot ; toute `as_of`
  antérieure au 2019-07-01 est refusée pour non-couverture.
- **Stabilité des seuils 8 et 10** : non mesurée sur les 4 dates (arrêt de l'exécution
  sur erreur mémoire DuckDB) ; seul le 2020-03-01 figure au rapport.
