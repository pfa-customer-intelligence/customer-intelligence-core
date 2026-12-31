# Contrat T24 — Alertes internes et exports filtrés (v1)

Statut : proposition à valider par le chef d'équipe. Aucun contrat antérieur ne couvrait
les alertes ni les exports ; ce document fixe les règles retenues, sans inventer de score
métier. Les calculs réutilisent exclusivement les sorties T18/T19 (Gold), T21/T22 (base
applicative `retention`) et T23 (campagnes).

## 1. Centre d'alertes internes

- Calcul **à la demande** (`GET /alerts`) à partir des états persistés ; aucune alerte n'est
  stockée ni inventée. Chaque alerte expose `rule_id`, `rule_version` (`alerts_rules_v1`),
  `rule_fingerprint` (SHA-256 du jeu canonique `alerts_rules.json`), `severity`, `status`
  (`active`), `source`, `resource_type`, `resource_id`, `occurred_at` (ISO 8601 UTC),
  `title`, `message`, `details` et, si pertinent, `customer_key` / `is_simulated`.
- Jeu de règles versionné : `app/backend/app/alerts_rules.json` ; `alert_id` = SHA-256 de
  `rule_version|rule_id|source|resource_type|resource_id`.
- Tri : sévérité (`haute`, `moyenne`, `basse`), puis source, règle et date la plus récente.

| Règle | Sévérité | Origine | Déclenchement |
|---|---|---|---|
| `publication_missing` | haute | T18/T19 | Aucun lot réussi et publié pour une source autorisée |
| `publication_stale` | moyenne | T19 | `published_at` antérieure au seuil `FRESHNESS_DAYS` |
| `ticket_overdue` | haute | T22 | Ticket non clos dont `due_at` est dépassée |
| `proposal_not_ready` | moyenne | T21 | Proposition restée au statut `preparee` |
| `proposal_pending_stale` | moyenne | T21/T22 | Proposition `en_attente` depuis plus de 7 jours (seuil dans le jeu de règles) |
| `budget_cap_exceeded` | haute | T22 | Engagements (`proposal_decisions.budget_engaged=true`) > plafond de la source |
| `campaign_budget_exceeded` | haute | T23 | Coût des propositions approuvées > budget de la campagne |
| `campaign_expired_active` | moyenne | T23 | Campagne encore `active` dont `ends_at` est dépassée |

### Routes d'alertes

- `GET /alerts/rules` : version, empreinte et définitions des règles.
- `GET /alerts` : filtres explicites `source`, `severity`, `rule`, pagination `page` (>=1),
  `page_size` (1..200) ; réponse `{ items, meta }` où `meta` contient `rule_version`,
  `rule_fingerprint` et `sources` (périmètre effectif).
- Rôles : `analyst`, `manager`, `admin` authentifiés ; périmètre claim `data_scopes`
  (`source:<x>` ou `*`). Sans source couverte : `403 forbidden_scope` ; source demandée
  hors périmètre : `403 forbidden_scope` ; source ou sévérité invalide : `422` ; règle
  inconnue : `422 invalid_rule`.

## 2. Exports filtrés

- Ressources et colonnes figées :
  - `customers` : `customer_key, source, batch_id, data_origin, published_at, status`
    (mêmes lignes et même ordre que T18, périmètre et filtre `origin`/`q`/`source`).
  - `proposals` : `proposal_id, proposal_version, status, status_reason, customer_key,
    source, offer_id, offer_label, cost, amount_unit, rank_score, is_simulated, run_id,
    created_at, updated_at` (mêmes lignes que T21, statut et source optionnels).
  - `indicators` : une ligne par indicateur et par source du rapport T19
    (`source, batch_id, data_origin, published_at, publication_status, indicator_id, title,
    definition, unit, grain, value, denominator, basis, status, reference_start,
    reference_end, horizon, previous_value, previous_denominator, delta, reason`).
- Filtres autorisés (objet JSON `filters`, clés inconnues refusées en `422 invalid_filters`) :
  - `customers` : `source`, `q` (<=200 caractères), `origin` (`observed|synthetic|replayed`).
  - `proposals` : `source`, `status` (`preparee|en_attente|approuvee|refusee|a_reexaminer`).
  - `indicators` : `source`, `start` et `end` fournis ensemble (dates ISO `AAAA-MM-JJ`,
    entre 1900 et 2200, `start <= end`).
- Formats : `csv` (UTF-8, en-tête, séparateur `,`, fins de ligne LF, valeurs `null` vides)
  ou `json` (liste d'objets, dates ISO 8601 UTC, indentation 2). Le contenu est calculé
  puis figé dans `ops.exports` avec son `sha256`.
- `POST /exports` exige l'en-tête `Idempotency-Key` (8 à 128 caractères parmi
  `A-Z a-z 0-9 . _ : -`). Corps : `{ "resource", "format": "csv"|"json",
  "filters": { ... } }`. Première creation : `201` ; rejeu stricte (même acteur, même
  ressource, même format, mêmes filtres normalisés, même périmètre de sources) : `200`,
  même `export_id`, `replayed: true`, aucune nouvelle écriture ni ligne d'audit. Même clé
  avec une requête différente : `409 idempotency_conflict`. La règle vaut aussi pour des requêtes
  simultanées : une seule reçoit `201`, les autres `200` (ou `409` si elles diffèrent).
- Export d'indicateurs avec une période que le tableau de bord ne calcule pas (lot de plus de 5 millions de lignes) :
  `422 period_unavailable`, aucun fichier incomplet.
- Deux demandes identiques au même instant : un seul export. Celle qui arrive en second relit la ligne de la
  première pendant 2 s au plus, puis répond `200` avec `replayed = true`.
- Clé invalide/absente : `422 invalid_idempotency_key` ; ressource/format hors valeurs :
  `422` (validation FastAPI). Source explicitement demandée hors périmètre :
  `403 forbidden_scope` ; aucune source couverte : `403 forbidden_scope`.
- `GET /exports` : liste paginée des exports de l'appelant uniquement (les exports des
  autres acteurs restent invisibles).
- `GET /exports/{export_id}/download` : télécharge le contenu figé de **son propre**
  export ; si l'acteur a perdu une source couverte par l'export ou n'en est pas l'auteur :
  `404 not_found` sans divulgation. En-têtes : `Content-Type` (`text/csv; charset=utf-8`
  ou `application/json`), `Content-Disposition: attachment`, `X-Content-Type-Options:
  nosniff`, `Cache-Control: no-store`.

## 3. Audit et idempotence

- Journal `ops.audit_events` (append-only côté API) : `event_id`, `export_id`, `event_type`
  (`export_created`, `export_downloaded`), `actor`, `source_scope`, `detail` (ressource,
  format, filtres, sources, nombre de lignes, `sha256`), `created_at` UTC. Aucun contenu
  d'export ni secret n'est stocké dans l'audit.
- `GET /exports/audit` : réservé au rôle `admin` (`403 forbidden_role` sinon), filtres
  `export_id`, `event_type`, pagination ; tri du plus récent au plus ancien.
- Toute mutation passe par une transaction applicative (`ops` séparé de Gold) ; la clé
  d'idempotence est unique dans `ops.exports`. Les lectures Gold restent en lecture seule
  via `read_gold` ; la base applicative refuse toute requête vers un schéma Gold.

## 4. Limites connues

- Pas d'alertes planifiées, de notification push/e-mail ni d'acquittement.
- Pas d'export XLSX/PDF, de compression, de quota de taille ni de purge des exports/audits.
- Les exports sont calculés de façon synchrone et en mémoire, sans plafond de volume.
- Avec DuckDB (développement et tests), un second processus ne peut pas ouvrir la base applicative :
  `503 app_unavailable`.
- Une alerte `budget_cap_exceeded` ou `campaign_budget_exceeded` peut n'apparaître qu'après
  une baisse de plafond effectuée hors contrôle applicatif (l'API refuse une baisse sous
  les engagements) ; la règle détecte alors l'état persistant incohérent.
- Les alertes ne portent aucun jugement métier supplémentaire : elles reflètent l'état des
  tables T19/T21/T22/T23 au moment de l'appel.

Voir la procédure de démonstration : [LIVRABLE_T24](../../app/agents/LIVRABLE_T24.md).
