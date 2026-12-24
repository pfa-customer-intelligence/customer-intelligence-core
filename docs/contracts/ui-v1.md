# Contrat UI v1 (T17)

Statut : **brouillon de socle** — conventions pour brancher les modules T18–T24.

## Principes

- L'interface reflète les rôles, mais **l'API applique la sécurité**.
- Les états visibles obligatoires : chargement, vide, erreur, accès refusé, données périmées (quand applicable).
- Une donnée absente/périmée n'est jamais affichée comme `0`.
- Les montants, unités, horizons et fraîcheur doivent être affichés avec leurs libellés.

## Navigation socle

- Dashboard (tous rôles métier)
- Clients (analyst/manager/admin) — T18
- Propositions (analyst/manager/admin, consultation seule) — T21
- Copilot (analyst/manager/admin) — T20
- Alertes & exports (`/alerts`, analyst/manager/admin ; journal d'audit admin) — T24
- Administration (admin)

## Conventions

- Routes frontend stables, modules ajoutés sans casser les URLs existantes.
- Composants d'état partagés (`loading/empty/error/forbidden/stale`).
- Appels API centralisés (`src/api/client.js`) avec injection automatique du Bearer token.
- Pas de secret dans le frontend (Keycloak public client + PKCE).

## Mapping modules

| Tâche | Zone UI |
|---|---|
| T18 | `/customers`, `/customers/:id` |
| T19 | Dashboard indicateurs Gold |
| T20 | `/copilot` — Copilot d'analyse (question, précision, une section par source, tableau, graphique, SQL validé) |
| T21 | `/proposals`, `/proposals/:id` — propositions de rétention (lecture seule) |
| T22 | Validation manager + CRM : `/validation`, décision sur `/proposals/:proposalId`, `/crm`, `/crm/tickets/:ticketId` |
| T23 | Campagnes : `/campaigns`, `/campaigns/:campaignId` (`manager` explicite), période, responsable et offres admises modifiables en brouillon |
| T24 | Alertes + exports : `/alerts` (alertes filtrables, création et téléchargement d'exports, journal d'audit visible par `admin`) |
