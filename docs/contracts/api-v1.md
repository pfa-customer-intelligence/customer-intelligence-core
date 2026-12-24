# Contrat API v1 (T17)

Statut : **brouillon de socle** — fige les conventions communes pour les tâches T18–T24.

## Base

- Préfixe : `/api/v1`
- Format : JSON UTF-8
- Authentification : `Authorization: Bearer <JWT Keycloak>`
- Le backend est la source d'autorité (rôles + périmètres). Le frontend ne suffit jamais.

## Rôles métier

| Rôle | Usage principal |
|---|---|
| `analyst` | Consultation, exploration, analyse, préparation de propositions |
| `manager` | Priorisation, validation/refus, budget, pilotage |
| `admin` | Configuration, exploitation, gestion des accès |

`admin` hérite des accès des autres rôles dans le socle T17.

## Périmètres (scopes)

Claim token `data_scopes` (liste ou chaîne espace-séparée) ; la claim OAuth standard `scope` n'est pas lue :
- `source:telco`, `source:kkbox`, `source:amex`, `source:bank`
- `*` (tous périmètres, usage admin/contrôlé)

Convention : un identifiant client est préfixé par la source (`<source>:<id>`), conformément à DAT-01.

## Erreurs

Format commun :

```json
{
  "error": {
    "code": "missing_token",
    "message": "Authentication required."
  }
}
```

Codes utilisés par le socle :
- `missing_token` (401)
- `invalid_token` / `token_expired` / `invalid_audience` / `invalid_issuer` (401)
- `auth_service_unavailable` (503, JWKS Keycloak injoignable)
- `forbidden_role` / `forbidden_scope` (403)
- `not_found` (404), `run_not_resumable` (409), `source_not_supported` (422), `app_unavailable` (503) — T21
- `copilot_run_in_progress` (409), `invalid_question` (422) — T20
- `validation_error` (422)
- `internal_error` (500)

Les messages d'erreur ne doivent pas exposer de secrets, stack traces ni détails SQL.

## Endpoints livrés (T17)

| Méthode | Chemin | Auth | Rôle | Description |
|---|---|---|---|---|
| GET | `/health` | non | public | Santé du service |
| GET | `/auth/me` | oui | tout rôle authentifié | Identité + rôles + scopes |
| GET | `/customers` | oui | analyst/manager/admin | Liste T18 avec recherche, filtre source/origine et pagination. |
| GET | `/customers/{customer_id}` | oui | analyst/manager/admin | Fiche T18, historique et scores, contrôle scope source. |
| GET | `/dashboard` | oui | analyst/manager/admin | T19 : indicateurs Gold, modèles et volumes par source et période. |
| POST | `/retention/runs` | oui | analyst/manager (explicite) | T21 : prépare des propositions de rétention (mode réel, arrière-plan). |
| POST | `/retention/runs/{id}/resume` | oui | analyst/manager, auteur | T21 : reprise d'un run en échec (ou interrompu au-delà de `AGENT_MAX_SECONDS`), sans doublon. |
| GET | `/retention/proposals` | oui | analyst/manager/admin | T21 : propositions des sources autorisées, filtres source/statut, pagination. |
| GET | `/retention/proposals/{id}` | oui | analyst/manager/admin | T21 : détail, versions, motifs, hypothèses, historique. |
| POST | `/copilot/runs` | oui | analyst/manager/admin + périmètre source | T20 : question d'analyse (ou précision via `previous_run_id`), exécution bornée en arrière-plan ; un run à la fois par utilisateur. |
| GET | `/runs/{id}` | oui | auteur du run | T20/T21 : état d'une exécution d'agent ; 404 sinon (Copilot : toutes les sources du run dans le périmètre). |
| GET | `/admin/config` | oui | admin | Point d'intégration admin |

## Conventions pour T18–T24

Contrat détaillé T18 : [Exploration et fiche client](customers-v1.md).

Contrat détaillé T19 : [Dashboard et définitions des indicateurs](dashboard-v1.md).

Contrat détaillé T20 : [Copilot d'analyse SQL contrôlé](copilot-v1.md).

Contrat détaillé T21 : [Retention Agent et propositions persistées](retention-v1.md).

### T22 — Validation et CRM

Le rôle `manager` explicite est requis, avec le périmètre de la source. Une ressource hors
périmètre renvoie `404` ; une source explicitement demandée et interdite renvoie `403`.

- `POST /retention/proposals/{id}/decision` : `proposal_version`, `decision` (`approuvee`,
  `refusee`, `a_reexaminer`), `reason` facultatif. Conflits et préconditions d'approbation : `409`.
- `GET /retention/proposals/{id}/decision` : dernier accord ou décision, avec `ticket_id`
  (`null` si le ticket reste à créer).
- `POST /retention/proposals/{id}/revisions` : `proposal_version`, `reason` (3 caractères
  minimum), `justification`, `texte_commercial` et `offer_id` facultatifs ; crée une nouvelle
  version en attente d'un nouvel accord. Texte invalide : `422 invalid_proposal_text` (codes
  de rejet séparés par des virgules). Offre absente du catalogue ou de la source :
  `422 offer_not_available` ; offre qui ne passerait pas les contrôles d'approbation T16 :
  `409 offer_not_eligible` (motifs dans le message), sans nouvelle version.
- `POST /retention/proposals/{id}/ticket/recover` : reprend l'accord déjà enregistré.
  `owner` facultatif, jamais vide ni fait d'espaces (`422`).
- `GET /retention/budget?source=…`, `PUT /retention/budget/{source}` (`cap_amount`).
- `GET /crm/tickets` (filtres `source`, `owner`, `status`, `late`), `GET/PATCH /crm/tickets/{id}`
  (`owner` jamais vide ni fait d'espaces : `422`), `POST /crm/tickets/{id}/results` (`outcome`,
  `comment` facultatif). Tout résultat est simulé.

Voir la [procédure de démo T22](../../app/agents/LIVRABLE_T22.md).

### T23 — Campagnes

`manager` explicite et périmètre de la source : `GET/POST /campaigns`, `GET/PATCH /campaigns/{id}`,
`GET /campaigns/{id}/targeting`, `POST /campaigns/{id}/simulate`, `GET /campaigns/{id}/proposals` et
`POST /campaigns/{id}/proposals/{proposal_id}`. `GET /campaigns/offers?source=…` liste les offres
du catalogue T16 disponibles pour la source (`offer_id`, `label`, `version`, `cost`, `amount_unit`) ;
une source hors périmètre renvoie `403`. En brouillon, `starts_at` ou `ends_at` à `null` explicite
dans `PATCH /campaigns/{id}` efface la date, un champ absent la laisse inchangée. Une campagne accepte une période, un responsable,
des offres admises et un segment valide pour la source. Le ciblage lit les propositions déjà
préparées par T21. L'association vérifie la source, le segment, l'offre, la période, l'état et
l'instantané d'activation ; une proposition déjà associée ne peut pas être transférée. L'approbation
suit T22 et applique les plafonds source et campagne, cette dernière devant être active.
La simulation projette le coût des propositions ciblables sans écriture. La première activation
enregistre dans l'historique un instantané versionné des propositions ciblables. Les résultats
CRM sont simulés et comptés par offre, version et segment, avec horizon et nombre de tickets.
Limites connues : pas de lancement automatique de T21, pas de comparaison de scénarios, et une
proposition ne peut être associée qu'après la date de début de la campagne.

Voir la [procédure de démo T23](../../app/agents/LIVRABLE_T23.md).

### T24 — Alertes internes et exports filtrés

Contrat détaillé : [Alertes et exports](alerts-exports-v1.md). `GET /alerts` et `GET /alerts/rules`
(analyst/manager/admin, périmètre `source:<x>` ou `*`) calculent à la demande les alertes du jeu
versionné `alerts_rules_v1` : publication absente/périmée, ticket en retard, proposition non prête
ou en attente depuis plus de 7 jours, plafond source ou campagne dépassé, campagne active expirée.
Filtres `source`, `severity`, `rule` et pagination ; règle inconnue : `422 invalid_rule`.

`POST /exports` (analyst/manager/admin, en-tête obligatoire `Idempotency-Key` de 8 à 128 caractères)
crée un export figé `customers`, `proposals` ou `indicators` en `csv` ou `json`, avec filtres
explicites par ressource ; `201` à la création, `200` avec `replayed: true` au rejeu strict,
`409 idempotency_conflict` si la clé est réutilisée avec une autre requête, un autre acteur ou un
autre périmètre, `422 invalid_idempotency_key` / `invalid_filters` sinon. `GET /exports` liste ses
propres exports ; `GET /exports/{id}/download` télécharge uniquement son propre export si le
périmètre actuel couvre encore ses sources. `GET /exports/audit` est réservé au rôle `admin`
(`export_created`, `export_downloaded`, filtres `export_id` et `event_type`).

Voir la [procédure de démo T24](../../app/agents/LIVRABLE_T24.md).

- Pagination : `page` (>=1), `page_size` (1..200) ; réponse `{ items, meta }`.
- Filtres explicites dans la query string ; pas de valeurs implicites.
- Toute ressource métier inclut la source/périmètre pour contrôle backend.
- Les actions sensibles (validation, ticket, export) sont journalisées (audit) et idempotentes.
- Les dates exposées : ISO 8601 UTC.

### T25 — Cycle de vie des modèles versionnés

Contrat détaillé : [Cycle de vie des modèles versionnés MLflow](model-lifecycle-v1.md).

Le rôle `admin` est requis pour `/admin/models` et ses sous-routes : liste et détail des modèles
enregistrés, enregistrement idempotent d'une version depuis un run MLflow terminé, comparaison
de deux versions avec contrôle de compatibilité (`feature_version` et `source`), promotion
(`champion`) et retour arrière (`previous`) uniquement entre versions compatibles, journal des
événements. Base MLflow SQLite locale configurée par `MLFLOW_TRACKING_URI` (hors dépôt) ;
`503 mlflow_unavailable` si elle est absente ou non SQLite.

Voir la [procédure de démo T25](../../app/agents/LIVRABLE_T25.md).
