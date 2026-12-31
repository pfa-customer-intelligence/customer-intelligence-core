# Contrat v1 — Segmentation client (T15)

Statut : `segmentation-v1`, rédigé pour la relecture T15 (issue #15). Version des règles :
`bank_activity_v1` (règle comportementale TTRS), `risk_value_v2` (croisement risque /
valeur, sources churn T11 et CLV T13) et `telco_segmentation_v1` (règles Telco, §8). Le
module lit la remise TTRS de T04 (`../data/bank/remise-bank/`, contrat `bank-ttrs-0.1`),
l'export Telco `telco_clean` de T01 (§8) et, pour la règle risque / valeur, les sorties
des modules T11 (churn) et T13 (CLV). Chaque source est segmentée séparément, sans
jointure entre sources.

Les sections 1 à 6 décrivent la banque TTRS et le croisement risque / valeur ; la
section 8 décrit Telco.

## 1. Source, lot et provenance

| Élément | Valeur |
| --- | --- |
| Source | `bank` (TTRS) |
| Colonne `data_origin` | `observed` |
| Clé client | `customer_key = 'bank:ttrs:<party_rk>'`, préfixe obligatoire (autre clé rejetée) |
| Lot | `batch_id` explicite (défaut `ttrs-654843a-run2`) |
| Provenance | `origin` explicite de la remise (défaut `silver/ttrs-654843a-run2`) |
| Date d'observation | `as_of` (date sans heure) ; toute opération datée `>= as_of` est exclue |
| Version de règle | `rule_version` (`bank_activity_v1`) et `rule_fingerprint` (SHA-256 de la règle, fenêtre, seuil, comparaison, segments et ordre des motifs) |
| Seuil | `frequent_count` (seuil retenu 5, grille comparée 3..10) |
| Motif | `segment_reason` explicite pour chaque ligne éligible ; motif d'inéligibilité pour les lignes hors population |

Les opérations et le registre doivent partager la même source (`bank`) et être
rattachés (`bank:ttrs:`). Les opérations sans client du registre, les clés non TTRS,
les doublons de `transaction_id` ou `source_row_number` et les registres en double
clé sont rejetés (`ValueError`). Toute entrée d'une autre provenance (AmEx, KKBox...)
est rejetée : la règle ne croise jamais deux sources.

## 2. Règle comportementale `bank_activity_v1`

Fenêtre de 30 jours antérieurs à `as_of`, **`as_of` exclu** : `[as_of - 30 jours, as_of)`.

| Mesure | Définition |
| --- | --- |
| `last_transaction_date` | Dernière date d'opération connue `< as_of` (toutes dates du lot) |
| `recency_days` | `as_of - last_transaction_date` en jours ; nul si aucun historique |
| `operations_30d` | Nombre d'opérations `< as_of` dans la fenêtre ; nul hors population |
| `active_days_30d` | Jours distincts d'opération dans la fenêtre ; nul hors population |
| `categories_30d` | Catégories de commerçant distinctes (`merchant_category_code`) dans la fenêtre ; nul hors population |
| `history_days` | `as_of - first_known_date` (première opération ou `first_seen_date` du registre) ; nul hors population |

Segments, par ordre de priorité :

| Segment | `segment_reason` | Condition |
| --- | --- | --- |
| `frequent` | `operations_at_least_threshold` | `operations_30d >= frequent_count` (seuil 5) |
| `occasional` | `operations_below_threshold` | 1 à `frequent_count - 1` opérations dans la fenêtre |
| `no_recent_activity` | `no_operation_in_window` | Historique connu avant `as_of`, aucune opération dans la fenêtre |
| `no_history` | `no_history_before_as_of` | Aucune opération avant `as_of` (mesures nulles) |
| *(hors population)* | `observed_after_as_of`, `no_observation` | `eligible = false`, `segment = NULL` ; compté dans `not_eligible` du rapport |

**Population éligible à `as_of`** : clients du registre TTRS observés strictement avant
`as_of` — au moins une opération datée `< as_of`, ou `first_seen_date < as_of` si le
registre fournit cette colonne (extension documentée, optionnelle). Un client vu pour
la première fois à ou après `as_of` est hors population (`eligible = false`,
`segment` nul, motif `observed_after_as_of`). Un client du registre sans aucune
observation datée est hors population (`no_observation`). Les lignes hors population
n'entrent ni dans les effectifs ni dans les parts ; elles sont comptées à part.

L'**absence d'activité n'est pas une résiliation** : `no_recent_activity` est un état
d'observation, pas une décision. La devise et l'unité monétaire TTRS sont **inconnues**
(`currency_status = unknown` dans `quality.json`) : la règle n'utilise **jamais** les
montants (`amount_raw`), seulement le comportement (dates, nombre d'opérations, jours
actifs, catégories).

**Couverture de la fenêtre** : par défaut (`require_window_coverage = True`),
l'extraction refuse (`ValueError`) une date dont la fenêtre `[as_of - 30, as_of - 1]`
n'est pas couverte par les dates du lot (première date `<= as_of - 30` et dernière date
`>= as_of - 1`). Sans ce contrôle, une fenêtre tronquée au début de l'historique (ex.
2019-01-01 pour TTRS) serait confondue avec une absence d'activité.

### Grille de seuils

Le seuil `frequent_count` par défaut (5) est comparé à la grille `3, 4, 5, 6, 7, 8, 10`
avec la borne `operations_30d >= frequent_count` (borne basse incluse, seuil exact). Le
rapport (`report.py`) donne, pour chaque seuil, `frequent_count`, `comparison`,
`rule_version`, `fingerprint`, effectifs et parts par segment, profil médian et variation
du nombre de `frequent` par rapport au seuil précédent. Un seuil < 2 est refusé (le
segment `occasional` serait vide).

## 3. Sortie d'affectation (Parquet, hors dépôt)

Une ligne par client du registre TTRS et par date `as_of`, triée par `customer_key`.

| Colonne | Type | Description |
| --- | --- | --- |
| `source` | VARCHAR | `bank` |
| `customer_key` | VARCHAR | `bank:ttrs:<party_rk>` |
| `data_origin` | VARCHAR | `observed` |
| `batch_id` | VARCHAR | Lot TTRS |
| `origin` | VARCHAR | Provenance de la remise |
| `as_of` | DATE | Date de référence |
| `rule_version` | VARCHAR | `bank_activity_v1` |
| `frequent_count` | INTEGER | Seuil appliqué |
| `rule_fingerprint` | VARCHAR | Empreinte SHA-256 de la règle complète |
| `first_seen_date` | DATE (nullable) | Première observation déclarée du registre |
| `last_transaction_date` | DATE (nullable) | Dernière opération `< as_of` |
| `recency_days` | INTEGER (nullable) | Récence en jours |
| `operations_30d`, `active_days_30d`, `categories_30d`, `history_days` | INTEGER (nullable) | Mesures ; nulles hors population |
| `eligible` | BOOLEAN | Dans la population de `as_of` |
| `segment` | VARCHAR (nullable) | `frequent`, `occasional`, `no_recent_activity`, `no_history`, `not_eligible` ; `not_eligible` n'est jamais écrit comme segment : `segment` est nul et `eligible = false` |
| `segment_reason` | VARCHAR | Motif d'affectation ou d'inéligibilité (toujours renseigné) |
| `segment_reason_rule` | VARCHAR | Comparaison de la règle : `operations_30d >= frequent_count` |

Chaque affectation est donc traçable : source, origine, lot, date d'observation,
version de règle, seuil, empreinte, mesures et motif.

Les **lignes sans score** (hors population) ont un motif explicite : `observed_after_as_of`
(client vu seulement à partir de `as_of`), `no_observation` (registre sans observation
datée). Aucune valeur nulle n'est remplacée par un zéro.

## 4. Rapport agrégé (JSON, hors dépôt, sans identifiant client)

Le rapport `report.py` (`--output` hors dépôt, fichier neuf) produit **uniquement des
agrégats** : aucun identifiant client, aucun montant. Sections :

- `rule` : `rule_version`, `window_days`, `frequent_count`, `threshold_comparison`,
  `segments`, `fingerprint` ;
- `threshold_grid` : grille des seuils comparés ;
- `stability_by_threshold` : stabilité recalculée pour chaque seuil sur les dates du rapport (part `frequent` min/max/moyenne,
  taux moyen de changement entre dates, `observed` faux si non mesuré) ;
- `aggregate` : date `as_of`, population totale et éligible, couverture (part éligible),
  effectifs et parts par segment (`share_of_eligible`, `share_of_population`), profils
  médians et moyens (`median_recency_days`, `median_operations_30d`,
  `median_active_days_30d`, `median_categories_30d`, `mean_operations_30d`,
  `mean_categories_30d`, `share_active`, `share_multi_category`), `not_eligible` avec
  effectif et motifs, comptage des motifs ;
- `threshold_comparison` : une entrée par seuil de la grille (effectifs, parts, médianes
  des `frequent`/`occasional`, variation par rapport au seuil précédent) ;
- `stability` : une entrée par date de référence (effectifs, parts, profils, couverture),
  transitions agrégées entre dates consécutives (`common_eligible`, `changed_segment`,
  `unchanged_segment`, `change_rate`, `transition_matrix` ancien segment × nouveau
  segment, `newly_eligible`, `left_eligible`) et résumé des parts (`share_min`,
  `share_max`, `share_mean`) ;
- `risk_value` : évaluation par source (voir §5) ;
- `notes` : limites documentées (devise inconnue, absence de résiliation, population).

Les clients inéligibles à une date ne sont jamais comptés dans les segments, ne créent
pas de faux `no_history` et ne sont pas comptés dans `common_eligible`.

## 5. Segmentation risque / valeur `risk_value_v2`

Le croisement churn / valeur utilise **uniquement des entrées de même source**,
compatibles en date de référence et en provenance (`data_origin`). Le croisement est
**refusé** (`ValueError`) si :

- les clés churn et CLV n'ont pas la même source (toutes clés d'une même source dans
  chaque table, sources égales entre churn et CLV) ;
- les dates de référence diffèrent (`prediction_at` churn ≠ `as_of` CLV) ;
- les origines de données diffèrent (`observed` contre `synthetic`) ou plusieurs
  origines sont mélangées ;
- une clé est dupliquée dans churn ou CLV.

Entrées : churn T11 (`customer_key`, `prediction_at`, `probability`, `data_origin`,
`eligibility_reason`, `model_version`, `threshold`) et CLV T13 KKBox (`customer_key`,
`as_of`, `revenue_clv`, `amount_unit`, `data_origin`, `unavailable_reason`).

| Segment | Condition |
| --- | --- |
| `high_risk_high_value` | `probability >= risk_threshold` (0,5) et `revenue_clv > value_threshold` |
| `high_risk_low_value` | `probability >= risk_threshold` et `revenue_clv <= value_threshold` |
| `low_risk_high_value` | `probability < risk_threshold` et `revenue_clv > value_threshold` |
| `low_risk_low_value` | `probability < risk_threshold` et `revenue_clv <= value_threshold` |
| `unscored` | Score churn ou CLV manquant / non calculable : `segment_reason` explicite |

`value_threshold` = **médiane des CLV calculables du lot** (tous les clients qui ont une CLV, avant croisement).
Elle est recalculée à chaque lot et enregistrée dans chaque ligne (`value_threshold`), dans le rapport
(`rule.value_threshold`, `rule.value_threshold_method`) et dans `explanations` à la publication. Une CLV
égale à la médiane est « valeur faible ». Sans aucune CLV calculable, le seuil est nul et tous les clients
sont `unscored`. Le seuil de risque reste 0,5.

`risk_value_v1` utilisait un seuil de 0 : toutes les CLV étant positives, « valeur faible » n'existait jamais.
« Valeur forte » est donc **relatif au lot** : un même client peut changer de classe d'un lot à l'autre.

Motifs `unscored` : `no_churn_score` (churn manquant ou client non éligible à la
prédiction churn), `no_clv` (client absent du CLV), `clv_unavailable:<motif>` (CLV non
calculable, ex. `no_survival_model` pour KKBox faute de modèle de survie, `already_churned`
ou `horizon_beyond_follow_up` pour Telco ; voir contrat CLV v1). Aucune valeur de score
n'est inventée.

```sh
python -m models.segmentation.risk_value --churn <scores.parquet> --clv <clv.parquet> --as-of <date du churn> --output <risk_value.parquet> --report <risk_value.json>
```

`--as-of` date une CLV qui n'a pas de colonne de date (Telco). C'est la date du calcul,
pas une date d'observation ; elle doit être égale à `prediction_at` du churn.

### Résultat par source

| Source | Risque / valeur | Raison |
| --- | --- | --- |
| `kkbox` | Oui, sous conditions | Churn T11 `observed` et revenu T13 ; `revenue_clv` nul avec `no_survival_model` pour KKBox (libellé `unscored`), `amount_unit = source` |
| `telco` | Oui, sous conditions | Churn T32 et CLV T13 sur Telco synthétique (`data_origin = synthetic`) ; jamais croisé avec du observé |
| `bank` (TTRS) | **Non** | TTRS ne fournit ni churn, ni CLV, ni revenu/marge/devise (contrat CLV v1) : seul le module comportemental `bank_activity_v1` s'applique, indépendamment |
| `amex` | **Non applicable** | Le score de défaut AmEx (T14, contrat `amex-default-v1`) est un score de défaut expérimental, distinct du churn : il n'entre pas dans la règle risque / valeur |

`risk_value_segments` lève `ValueError` pour `bank` et `amex` ; `assess_source_support`
renvoie le diagnostic sans exception ; `risk_value_assessment` (rapport) documente le
résultat par source.

## 6. Vérification de la remise TTRS (`verify_ttrs.py`)

Commandes et sorties hors dépôt. Contrôles : `quality.json` (révision
`654843ad…`, licence, `currency_status = unknown`, `orphaned_customer_keys = 0`),
SHA-256 et taille des exports comparés au manifeste (`bank_transactions.parquet`,
`bank_customers.parquet`), archive `ttrs.csv.gz` si présente, schéma du contrat
`bank-ttrs-0.1` (types des colonnes), unicité de `transaction_id`, `source_row_number`,
`customer_id`, préfixes `bank:ttrs:`, source `bank`, `data_origin = observed`,
`is_simulated = false`, absence de client orphelin, absence de valeurs nulles
interdites, couverture de chaque fenêtre `[as_of - 30, as_of)` demandée (`covered`,
bornes, opérations, jours actifs).

Raccordement Gold : `check_gold_connection` (variables `POSTGRES_*` ou
`T15_POSTGRES_DSN`) compte `gold.gold_bank_customers` / `gold.gold_bank_transactions` et
les clés invalides ; sans connexion, le rapport porte `gold = unavailable` avec le motif
et la vérification reste `status = ok` (non bloquant). Aucun de ces contrôles ne lit ni
n'écrit de données individuelles hors du dossier de la remise ; le rapport ne contient
que des agrégats.

## 7. Hors dépôt public

Restent hors du dépôt public : données individuelles, rapports avec identifiants,
scores ou affectations ligne par ligne, modèles entraînés, bases MLflow et secrets. Les
CLI T15 refusent un fichier de sortie ou de rapport situé dans le dépôt ou déjà existant
(`--output`, `--report`, `--output` du rapport, `--output-dir` de Telco). Les exemples du README pointent vers
`../data/...`, hors de l'arbre suivi.

## 8. Segmentation Telco `telco_segmentation_v1`

| Élément | Valeur |
| --- | --- |
| Source | `telco` (export T01 `telco_clean`, `.csv` ou `.parquet`, conforme à DAT-01) |
| Colonne `data_origin` | `synthetic` |
| Clé client | `customer_key = 'telco:<Customer ID>'` ; `source` et `customer_key` obligatoires, préfixe `telco:`, sans doublon, cohérente avec `Customer ID` quand la colonne est présente |
| Version de règle | `segmentation_version` (`telco_segmentation_v1`), algorithme `regles_ordonnees_v1` |
| Empreinte | `rules_fingerprint` = `58fd6e4a651c2504e37efc979dae10d5677a7dc82613465be1e8f3841df48b02` (SHA-256 du contenu canonique des règles, de la version et des colonnes requises) ; toute modification d'une condition ou de la version change l'empreinte |
| Colonnes lues par les règles | `Tenure in Months`, `Contract` |

### Règles ordonnées ancienneté × contrat

Chaque règle teste l'**ancienneté** (`Tenure in Months`, bornes incluses) **et** le
**contrat** (`Contract`). Les règles sont évaluées dans l'ordre ; la première qui
correspond affecte le client. Chaque client reçoit au plus un segment.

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

Un client n'est jamais forcé dans un segment. Motifs `unavailable_reason`, par ordre de
priorité :

| `unavailable_reason` | Condition |
| --- | --- |
| `invalid_tenure` | Ancienneté manquante, non numérique, < 1 ou > 72 |
| `invalid_contract` | Contrat manquant ou hors `{Month-to-Month, One Year, Two Year}` |
| `no_matching_rule` | Client valide ne correspondant à aucune règle (ne devrait pas arriver avec `v1`) |

**`Churn` n'est jamais utilisé pour l'affectation.** La colonne observée n'apparaît que
dans les profils, sous `outcome`, avec la mention « descriptif uniquement ». Les colonnes
de fuite de T01 (`Customer Status`, `Churn Score`, `Churn Reason`, etc.) ne sont ni lues
ni utilisées par les règles. Les clés et le code postal ne sont jamais des variables de
segmentation.

### Sortie `telco_segments.parquet` (hors dépôt)

Une ligne par client, triée par `customer_key`.

| Colonne | Description |
| --- | --- |
| `source` | `telco` |
| `customer_key` | `telco:<Customer ID>` |
| `segment_id` | Segment affecté ; nul si non affecté |
| `segment_label` | Libellé lisible du segment ; nul si non affecté |
| `rule_rank` | Rang de la règle appliquée ; nul si non affecté |
| `segmentation_version` | `telco_segmentation_v1` |
| `rules_fingerprint` | Empreinte SHA-256 des règles |
| `data_origin` | `synthetic` |
| `unavailable_reason` | Nul si affecté, sinon motif |

`python -m models.segmentation.telco` écrit aussi, dans un nouveau dossier hors dépôt
(`--output-dir`), `telco_profiles.json` (profils agrégés par segment : effectifs, parts,
statistiques numériques, répartitions catégorielles, taux de churn descriptif, clients
non affectés par motif) et `telco_profiles.md` (mêmes profils en Markdown, générés
uniquement par le code). `segmentation_version` et `rules_fingerprint` sont écrits dans
chaque ligne et dans les profils.

Telco est synthétique : aucun résultat Telco ne vaut mesure sur des clients observés,
et la segmentation Telco n'est jamais jointe à une autre source.
