# T15 — Segmentation client

Segmentation reproductible et traçable, **source par source**, sans jointure entre sources :

- **Telco** (`data_origin = synthetic`) : règles ordonnées, déterministes et versionnées
  ancienneté × contrat (`telco_segmentation_v1`) ;
- **banque TTRS** (remise T04, source `bank`, `data_origin = observed`, clés
  `bank:ttrs:<party_rk>`) : règle comportementale `bank_activity_v1` ;
- **croisement risque / valeur** (`risk_value_v2`) des sorties churn (T11) et CLV (T13)
  d'une même source, refusé dès que les entrées ne sont pas compatibles.

Contrat versionné : [`docs/contracts/segmentation-v1.md`](../../docs/contracts/segmentation-v1.md)
(règles `bank_activity_v1`, `risk_value_v2` et `telco_segmentation_v1`). Chaque client
reçoit au plus un segment, avec une définition lisible et un motif explicite quand il
n'est pas affecté. Aucune cible n'est utilisée pour affecter un client Telco. Aucun
fichier de données, d'affectation ligne par ligne ou de rapport avec identifiant n'est
versionné : toutes les sorties vont hors du dépôt (`../data/...`).

## Périmètre par source

| Source | Origine | Segmentation | Entrée |
| --- | --- | --- | --- |
| `telco` | synthétique | `telco_segmentation_v1` (cycle de vie × contrat, descriptive) | `telco_clean.csv`, export T01 conforme à DAT-01 : `source = telco`, `customer_key = telco:<Customer ID>`, 7 043 clients, 45 colonnes |
| `bank` (TTRS) | observée | `bank_activity_v1` (comportement sur 30 jours) | remise TTRS T04 (`bank_transactions.parquet`, `bank_customers.parquet`, `quality.json`) |
| `kkbox`, `telco` | selon la source | `risk_value_v2` (croisement churn T11 × CLV T13) | sorties T11 et T13 d'une même source |
| `amex` | observée | aucune | le score de défaut T14 n'est pas un churn (voir ci-dessous) |

- **Règles Telco versionnées** : `telco_segmentation_v1`, algorithme `regles_ordonnees_v1`,
  empreinte SHA-256 `58fd6e4a651c2504e37efc979dae10d5677a7dc82613465be1e8f3841df48b02`.
- Le moteur Telco (`engine.py`) est générique (`RuleSet`, `SegmentRule`, `Condition`)
  pour accueillir d'autres sources par règles ordonnées, sans jamais joindre deux sources.
- **Croisement risque / valeur** : n'accepte que des entrées de même source, de même date
  de référence et de même provenance ; sinon il est refusé (détails et refus ci-dessous).
  TTRS n'a ni churn ni CLV et AmEx n'a pas de churn : aucun croisement pour elles.

## Contenu

| Fichier | Rôle |
| --- | --- |
| `engine.py` | Moteur générique de règles ordonnées (`RuleSet`, `SegmentRule`, `Condition`), affectation, empreintes, refus des sorties dans le dépôt |
| `telco.py` | Segmentation Telco `telco_segmentation_v1`, profils agrégés JSON et Markdown, CLI |
| `registry.py` | Règles versionnées : `bank_activity_v1` (fenêtre 30 j, seuil `frequent_count`, grille 3..10, motifs), `risk_value_v2`, constat de stabilité par seuil, empreintes SHA-256 |
| `bank.py` | Segmentation comportementale TTRS (`segment_bank`), rapport agrégé (`aggregate_report`), CLI |
| `report.py` | Rapport agrégé complet : seuils comparés, stabilité multi-dates, transitions agrégées, évaluation risque / valeur par source, CLI |
| `risk_value.py` | Croisement churn / valeur par source avec refus si source, date ou origine incompatibles |
| `verify_ttrs.py` | Vérification de la remise TTRS (manifeste `quality.json`, empreintes, schéma, clés, cohérence, couverture des fenêtres, raccordement Gold) |
| `test_segmentation.py` | Tests Telco : affectation, bornes, ordre des règles, motifs, invariance à `Churn`, clés, profils, empreintes, sorties, déterminisme |
| `test_bank.py`, `test_report.py` | Tests TTRS : fenêtre, bornes, motifs, traçabilité, profils, seuils, stabilité, risque / valeur, vérification |

## Telco : définitions (`telco_segmentation_v1`)

Chaque règle teste **ancienneté** (`Tenure in Months`, bornes incluses) **et** **contrat** (`Contract`). Les règles sont évaluées dans l'ordre ; la première qui correspond affecte le client.

| Rang | `segment_id` | Libellé | Conditions |
| ---: | --- | --- | --- |
| 1 | `telco_nouveau_flexible` | Nouveau client — sans engagement | ancienneté 1–12 mois et `Month-to-Month` |
| 2 | `telco_nouveau_un_an` | Nouveau client — engagement 1 an | ancienneté 1–12 mois et `One Year` |
| 3 | `telco_nouveau_deux_ans` | Nouveau client — engagement 2 ans | ancienneté 1–12 mois et `Two Year` |
| 4 | `telco_confirme_flexible` | Client confirmé — sans engagement | ancienneté 13–48 mois et `Month-to-Month` |
| 5 | `telco_confirme_un_an` | Client confirmé — engagement 1 an | ancienneté 13–48 mois et `One Year` |
| 6 | `telco_confirme_deux_ans` | Client confirmé — engagement 2 ans | ancienneté 13–48 mois et `Two Year` |
| 7 | `telco_fidele_flexible` | Client fidèle — sans engagement | ancienneté 49–72 mois et `Month-to-Month` |
| 8 | `telco_fidele_un_an` | Client fidèle — engagement 1 an | ancienneté 49–72 mois et `One Year` |
| 9 | `telco_fidele_deux_ans` | Client fidèle — engagement 2 ans | ancienneté 49–72 mois et `Two Year` |

Un client n'est jamais forcé dans un segment :

| `unavailable_reason` | Condition (par priorité) |
| --- | --- |
| `invalid_tenure` | ancienneté manquante, non numérique, < 1 ou > 72 |
| `invalid_contract` | contrat manquant ou hors `{Month-to-Month, One Year, Two Year}` |
| `no_matching_rule` | client valide ne correspondant à aucune règle (ne devrait pas arriver avec `v1`) |

**`Churn` n'est jamais utilisé pour l'affectation.** La colonne observée n'apparaît que dans les profils, sous `outcome`, avec la mention « descriptif uniquement ». Les colonnes de fuite de T01 (`Customer Status`, `Churn Score`, `Churn Reason`, etc.) ne sont ni lues ni utilisées par les règles. Les clés et le code postal ne sont jamais des variables de segmentation.

### Sorties Telco

`python -m models.segmentation.telco --telco <telco_clean> --output-dir <nouveau dossier hors dépôt>` refuse tout dossier dans le dépôt ou déjà existant, puis écrit :

- `telco_segments.parquet` : une ligne par client, triée par `customer_key`, colonnes `source`, `customer_key`, `segment_id`, `segment_label`, `rule_rank`, `segmentation_version`, `rules_fingerprint`, `data_origin`, `unavailable_reason` ;
- `telco_profiles.json` : profils agrégés par segment (effectifs, parts, statistiques numériques, répartitions catégorielles, taux de churn descriptif, clients non affectés par motif) ;
- `telco_profiles.md` : mêmes profils rendus en Markdown, générés uniquement par le code.

Métadonnées de version : `segmentation_version` et `rules_fingerprint` (SHA-256 du contenu canonique des règles, de la version et des colonnes requises) sont écrites dans chaque ligne et dans les profils. Toute modification d'une condition ou de la version change l'empreinte.

## Banque TTRS : règle comportementale `bank_activity_v1`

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

## Segments risque / valeur (`risk_value_v2`)

Le croisement churn T11 / CLV T13 n'accepte que des entrées **de même source**,
compatibles en date de référence et en provenance (`data_origin`) ; sinon le croisement
est **refusé** (`ValueError`) : sources différentes, dates différentes (`prediction_at`
≠ `as_of`), origines différentes (`observed` contre `synthetic`), clés dupliquées.
Segments : `high_risk_high_value`, `high_risk_low_value`, `low_risk_high_value`,
`low_risk_low_value` (`probability >= 0,5`, `revenue_clv` au-dessus de la médiane des CLV calculables du lot), et `unscored` avec motif
explicite (`no_churn_score`, `no_clv`, `clv_unavailable:<motif>`).

| Source | Risque / valeur | Raison |
| --- | --- | --- |
| `kkbox` | Oui, sous conditions | Churn T11 observé et revenu T13 ; `revenue_clv` nul avec `no_survival_model` (aucun modèle de survie KKBox) → `unscored` documenté, `amount_unit = source` |
| `telco` | Oui, sous conditions | Churn T11 et CLV T13 sur Telco synthétique ; jamais croisé avec du observé |
| `bank` (TTRS) | **Non** | TTRS ne fournit ni churn, ni CLV, ni revenu/marge/devise : seul le module comportemental `bank_activity_v1` s'applique, indépendamment |
| `amex` | **Non applicable** | Le score de défaut AmEx (T14) est un score de défaut expérimental, distinct du churn |

Le module comportemental TTRS s'exécute donc indépendamment ; aucune segmentation
risque / valeur n'est produite pour TTRS.

## Reproduire

Depuis la racine du dépôt, avec les versions épinglées dans `requirements.txt`
(pandas 3.0.2, numpy 2.4.4, pyarrow 24.0.0, duckdb 1.4.4 ; psycopg optionnel pour le
raccordement Gold). Toutes les sorties vont hors du dépôt, dans des fichiers ou dossiers
neufs.

```sh
python -m pip install -r models/segmentation/requirements.txt
python -m unittest models.segmentation.test_segmentation models.segmentation.test_bank models.segmentation.test_report -v
```

### Telco

```sh
# 1. Régénérer telco_clean hors du dépôt avec le script T01 de main, depuis un dossier
#    de travail hors dépôt (ici ../data/segmentation) contenant data/train.csv,
#    data/validation.csv et data/test.csv ; le script écrit dans ./output.
repo="$(pwd)"
(cd ../data/segmentation && python "$repo/data_prep/telco/telco_preprocessing.py")

# 2. Segmentation depuis la racine du dépôt, vers un nouveau dossier hors du dépôt.
python -m models.segmentation.telco \
  --telco ../data/segmentation/output/telco_clean.csv \
  --output-dir ../data/segmentation/recette
```

Remplacer les chemins `../data/segmentation/...` par les emplacements réels (ou passer
`telco_clean.parquet`) ; aucun chemin personnel n'est codé dans le code.

### Banque TTRS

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

Les CLI refusent un `--output` / `--report` / `--output-dir` situé dans le dépôt ou déjà
existant. Le rapport TTRS ne contient que des agrégats (effectifs, parts, profils
médians/moyens, couverture, matrices de transition agrégées) : aucun identifiant client,
aucun montant.

## Vérifications

`python -m unittest models.segmentation.test_segmentation models.segmentation.test_bank models.segmentation.test_report -v`
exécute **31 tests** sur des données fabriquées en mémoire :

- `test_segmentation` (12 tests, Telco) : affectation unique et reproductible, couverture des 9 segments et de leurs bornes, ordre des règles (première correspondance), motifs d'indisponibilité et priorité, invariance de l'affectation quand `Churn` change ou disparaît, contrôle des clés (`source`, `customer_key`, préfixe, doublons, cohérence avec `Customer ID`), cohérence des profils et du Markdown, changement d'empreinte avec la version ou une règle, refus des sorties dans le dépôt ou déjà existantes, et déterminisme octet pour octet de la chaîne complète sur deux exécutions ;
- `test_bank` et `test_report` (19 tests, TTRS et risque / valeur) : fenêtre, bornes, motifs, traçabilité, profils, seuils, stabilité, risque / valeur, vérification de la remise.

## Recette Telco

Résultat attendu de la recette sur les 7 043 clients Telco : 7 043 affectés, 0 non affecté, 9 segments non vides.

Exécutée depuis le commit de code `91dd43d06bbe33beee8be807549ce82529be9e6c` de la branche `t15-segmentation`, hors du dépôt :

- entrée : `telco_clean.csv` régénéré par `data_prep/telco/telco_preprocessing.py` de `main` (7 043 lignes × 45 colonnes, SHA-256 `943f2e9cd5c8a41715f5d68712f29817557ccac4c3aa5165d274ec76baa6a740`) ;
- 7 043 clients, 7 043 affectés, 0 non affecté, 9 segments non vides ;
- empreinte des règles : `58fd6e4a651c2504e37efc979dae10d5677a7dc82613465be1e8f3841df48b02` ;
- 12 tests unitaires réussis (`python -m unittest models.segmentation.test_segmentation -v`) ;
- sorties (hors dépôt, dans un nouveau dossier de recette) :

| Fichier | SHA-256 | Taille |
| --- | --- | ---: |
| `telco_segments.parquet` | `a6db4d646437791490429aa0e79011a833846855df7d842af7685f8e833a3ae1` | 104 090 octets |
| `telco_profiles.json` | `affba9852ce778e3cd2f5990668b3f7d920c6064411a734b252123cf907d0372` | 41 865 octets |
| `telco_profiles.md` | `47af451cebd3e9acc3fe1981989c9c692e2c8f4bdedc33fb21ced75f69bf1b0d` | 11 302 octets |

Effectifs et taux de churn observé (descriptif, jamais utilisé pour l'affectation) :

| Segment | Effectif | Part | Churn observé |
| --- | ---: | ---: | ---: |
| `telco_nouveau_flexible` | 1 913 | 27,2 % | 53,5 % |
| `telco_nouveau_un_an` | 146 | 2,1 % | 8,9 % |
| `telco_nouveau_deux_ans` | 127 | 1,8 % | 0,0 % |
| `telco_confirme_flexible` | 1 401 | 19,9 % | 38,7 % |
| `telco_confirme_un_an` | 761 | 10,8 % | 9,3 % |
| `telco_confirme_deux_ans` | 456 | 6,5 % | 1,3 % |
| `telco_fidele_flexible` | 296 | 4,2 % | 30,1 % |
| `telco_fidele_un_an` | 643 | 9,1 % | 12,8 % |
| `telco_fidele_deux_ans` | 1 300 | 18,5 % | 3,2 % |

## Recette TTRS : résultats sur la remise réelle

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
| 8 | 52,2–57,6 % (54,8 %) | 22,5 % |
| 10 | 48,5–53,8 % (50,9 %) | 22,4 % |

Le seuil 5 est retenu : c'est le plus petit seuil de la grille dont la part de `frequent`
reste sous 65 % à chaque date. La part varie de 5,4 points entre dates et le taux
moyen de changement de segment (21,6 %) reste proche de celui des seuils voisins.
Les seuils 3 et 4 dépassent 65 % à au moins une date. Le nombre de clients `frequent`
décroît régulièrement avec le seuil (grille au 2020-03-01 ci-dessus). Le rapport
recalcule ces mesures pour chaque seuil sur les quatre dates. Le seuil reste configurable
avec `--frequent-count`.

## Limites et points ouverts

### Telco

- **Données Telco synthétiques** : aucun résultat ne vaut mesure sur des clients observés ; `data_origin = synthetic`.
- **Segments descriptifs** : cycle de vie × contrat, sans modèle de risque ni score de valeur ; le croisement risque / valeur est fait à part, par `risk_value_v2`.
- **Pas de validation temporelle** : Telco couvre un seul trimestre (hérité de T01/T12).
- **Ancienneté plafonnée à 72 mois** et contrats limités aux trois valeurs de la source ; toute autre valeur est signalée par un motif, pas reclassée.

### Banque TTRS

- **Devise inconnue** : aucun agrégat en montant, aucune valeur monétaire TTRS.
- **Absence de résiliation** : `no_recent_activity` n'est pas une résiliation ; TTRS ne
  porte pas de date de clôture exploitable ici.
- **Couverture Gold** : les vues `gold.gold_bank_*` n'ont pas pu être vérifiées
  (PostgreSQL non joignable, `unavailable`). Renseigner `POSTGRES_*` ou `T15_POSTGRES_DSN`
  pour contrôler les vues de la base de l'équipe.
- **Couverture temporelle** : le lot du 2019-01-01 au 2020-02-29 permet des dates
  `as_of` du 2019-01-31 au 2020-03-01 pour la fenêtre de 30 jours.

### Toutes sources

- **Aucune jointure entre sources** : chaque segmentation reste dans sa source.
- **AmEx non segmentée** : le score de défaut T14 n'est pas un churn et n'entre pas dans
  `risk_value_v2` ; aucune règle n'est inventée pour AmEx.
