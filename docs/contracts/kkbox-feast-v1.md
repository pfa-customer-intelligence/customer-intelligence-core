# Contrat proposé T10/T11 — Variables datées KKBox v1

`kkbox_behavior_v1` est la vue de variables Feast, et `kkbox_churn_v1` son service hors ligne. La clé `customer_key` est une chaîne de la forme `kkbox:<msno>`, produite par T06. La demande et la sortie ont une ligne unique par couple `customer_key, prediction_at`.

## Sortie de l'extraction

| Colonne | Type et sens |
| --- | --- |
| `customer_key` | Chaîne, clé source |
| `prediction_at` | Timestamp UTC, instant auquel la décision est prise |
| `transaction_count_30d` | Float64 nullable, nombre de transactions (0 = client présent sans activité, NaN = pas de donnée) |
| `paid_amount_30d` | Float64 nullable, somme dans l’unité de la source |
| `listening_days_30d` | Float64 nullable, jours avec activité enregistrée |
| `listening_seconds_30d` | Float64 nullable, somme en secondes |
| `observed_through` | Timestamp UTC nullable, fin exclusive de l’observation du snapshot retenu |
| `available_at` | Timestamp UTC nullable, instant où les valeurs étaient connues |
| `observation_end` | Timestamp UTC nullable, fin de la période d’observation (= lendemain du dernier jour observé), fourni par Gold |
| `published_at` | Timestamp UTC nullable, inscription du lot Gold dans le journal T09, fourni par Gold |
| `batch_id` | Chaîne nullable, lot Gold du snapshot retenu |
| `feature_version` | Chaîne, `kkbox_behavior_v1` |
| `availability_basis` | Chaîne nullable, origine de la datation d’une demande servie : `publication` (Gold, journal T09), `replay` (Gold, rejeu historique) ou `snapshot` (fichier `--snapshots`) ; nulle si la demande n’est pas servie |
| `unavailable_reason` | Chaîne nullable, motif quand aucune variable n’est disponible (`no_snapshot_before_prediction`, `customer_not_in_batch`, `stale_snapshot>…`, `observation_lag>…`, `late_publication>…`) |

**0 ou NaN.** Une variable à 0 signifie que le client est présent dans le lot retenu (au moins une ligne, à n’importe quelle date, dans `staging.kkbox_transactions` ou `staging.kkbox_user_logs`) sans activité dans la fenêtre. NaN signifie qu’aucune donnée n’est disponible : la demande porte alors un motif dans `unavailable_reason`.

## Les quatre instants

| Instant | Sens | Règle |
| --- | --- | --- |
| `prediction_at` | Instant de la décision (demande) | Ne jamais utiliser d’information connue après lui |
| `available_at` | Instant où le snapshot était connu | `observed_through <= available_at <= prediction_at` |
| `observed_through` | Fin exclusive de la période observée | Préfixe la fenêtre de 30 jours UTC |
| `published_at` / `observation_end` | Journal T09 : publication du lot, fin de sa période d’observation | Contrôlés séparément (fraîcheur de publication) |

## Précision et fuseau

Un seul format d’instant est accepté : **UTC, à la microseconde**, la précision des colonnes `timestamp`/`timestamptz` de PostgreSQL. Une valeur sans fuseau est refusée en entrée (les sources KKBox n’ont pas de fuseau : une date est lue comme minuit UTC à la construction du snapshot). Un instant plus fin que la microseconde est **refusé**, jamais tronqué. Les doublons de `(customer_key, prediction_at)` ou `(customer_key, available_at)` sont détectés après normalisation, avant toute requête sur la base (collision au sens PostgreSQL).

## Fraîcheur (politique configurable — à valider par l’équipe)

Deux notions distinctes, toutes deux réglées par `pipelines/feast/contract.py` (`FreshnessPolicy`) :

- **Fraîcheur d’observation** : `prediction_at - observed_through <= max_snapshot_age` (par défaut `P1D`). Une fenêtre observée plus ancienne n’est pas utilisée.
- **Fraîcheur de publication** : `available_at - observed_through <= max_observation_lag` (défaut `P2D`) et, pour Gold, `published_at - observation_end <= publish_lag_tolerance` (défaut `P30D`). Un backfill découvert longtemps après la fin de son observation est refusé, même si sa date d’observation est récente.

Ces valeurs par défaut sont une **proposition** : elles sont exposées dans chaque sortie (`unavailable_reason`) et réglables par `--max-snapshot-age` et `--freshness-config fichier.json`. La validation de ces bornes appartient à l’équipe (point ouvert T10).

## Historique Gold

Le journal de publication T09 (`publish.published_batch`) permet de retrouver le lot qui était publié à la date d’une demande : pour chaque `(customer_key, prediction_at)`, on retient le lot `source = 'kkbox'` le plus récemment inscrit **avant** `prediction_at`. Publier un lot plus récent ne change donc pas une demande historique. Les faits sont relus dans `staging.kkbox_transactions` et `staging.kkbox_user_logs` du lot retenu (`_batch_pk`). Les vues `gold.gold_kkbox_*` restent le dernier lot publié : le contrat T08 n’est pas modifié.

Sans lot publié à la date de la demande, aucun snapshot n’est produit : les variables restent nulles et `unavailable_reason` vaut `no_snapshot_before_prediction`. Un client absent du lot retenu (aucune ligne dans ses tables `staging`) n’a pas non plus de snapshot : `unavailable_reason` vaut `customer_not_in_batch`. Le calcul Gold prend les 30 jours UTC entiers précédant la date de prédiction : `[date(prediction_at) - 30, date(prediction_at))`.

## Rejeu historique

**Pourquoi.** Tous les lots KKBox sont inscrits au journal T09 en 2026 alors que les faits datent de 2015 à 2017. En mode `publication`, toute demande en 2017 précède la première publication et reçoit `no_snapshot_before_prediction` : aucune donnée réelle n’est disponible pour l’apprentissage.

**Règle.** En mode `replay` (`read_gold(..., availability="replay")`, `--gold --availability replay`), chaque demande est servie par le lot `kkbox` le plus récemment inscrit au journal, sans comparaison avec `prediction_at`, sur la même fenêtre `[date(prediction_at) - 30, date(prediction_at))`. Le snapshot est réputé connu à la fin de sa fenêtre : `available_at = observed_through = date(prediction_at) 00:00 UTC`. Il ne porte ni `published_at` ni `observation_end` (NaT en sortie) : le contrôle `published_at <= available_at` et la fraîcheur de publication `published_at - observation_end` ne s’appliquent pas. `batch_id` est conservé et `availability_basis` vaut `replay`.

**Usage.** Le rejeu sert à l’apprentissage et au test sur l’historique : il suppose que les faits d’un jour étaient connus dès le lendemain. Le scoring courant reste en mode `publication` (par défaut), le seul qui garantit qu’aucune information publiée après `prediction_at` n’est utilisée.

### Calcul hors PostgreSQL (T33)

`pipelines/feast/duckdb_snapshots.py` calcule les mêmes snapshots sur des fichiers Parquet, pour l'historique complet : même fenêtre de 30 jours, `available_at = observed_through`, 0 pour un membre présent sans activité, aucun snapshot pour un membre absent. Un test compare les deux calculs sur un vrai PostgreSQL. La sortie se lit avec `extract.py --snapshots`, donc `availability_basis = snapshot`.

## Feast

Feast recherche le dernier snapshot avec `available_at <= prediction_at` pour la clé `customer_key`. La vue n’a pas de TTL : la fraîcheur est appliquée avant la jointure, par la politique ci-dessus ; la jointure Feast sert uniquement à choisir le snapshot le plus récent parmi ceux que la politique autorise. L’apprentissage et le scoring par lot utilisent la même extraction.

## Ce qui reste à valider

Les cibles, expirations et instants où les labels deviennent connus sont fournis à T11 dans un fichier indépendant de l’extraction. La date de coupe KKBox, les cohortes, les bornes de fraîcheur et le raccordement au Gold partagé restent à valider avant la recette.
