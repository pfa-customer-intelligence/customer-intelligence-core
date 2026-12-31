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

## Identité visuelle (T31)

Les valeurs sont des variables CSS définies une seule fois dans `app/frontend/src/styles.css` ; une page n'écrit jamais une couleur en dur.

| Rôle | Clair | Sombre |
|---|---|---|
| Fond | `#F6F5FB` | `#100F1F` |
| Texte | `#1E1B4B` | `#F4F2FF` |
| Panneau | `#FFFFFF` | `#1C1A38` |
| Violet principal | `#6D28D9` / `#7C3AED` | `#C4B5FD` / `#A78BFA` |
| Indigo (menu, onglet actif) | `#312E81` | `#312E81` |
| Accent jaune | `#FFC21A` | `#FFC21A` |
| Perte | `#E11D48` | `#FF7088` |

- **Typographies** : Unbounded pour les titres et les chiffres, Plus Jakarta Sans pour le texte.
- **Jaune** : en petite quantité, pour l'entrée de menu active, l'anneau de taux, le chiffre clé et les morceaux détachés de la carte. Jamais en texte sur fond clair.
- **Rouge** : réservé aux pertes (défaut de paiement, clients inactifs). Les erreurs, les refus et la sévérité haute utilisent un brique distinct.
- **Contraste** : 4,5:1 au minimum pour le texte, dans les deux thèmes. Cibles d'au moins 44 px.
- **Thèmes** : clair par défaut, sombre avec la classe `dark` sur la racine. Le choix est mémorisé dans le navigateur ; sans stockage, il vaut pour la page ouverte.
- **Cartes** : une par source autorisée (Telco « Télécom », KKBox « Abonnements », AmEx « Carte de crédit », Bank « Banque »). La part détachée est égale au taux ; sur une proposition, elle vaut 0,42 × la probabilité de churn, et 0 quand le statut est `approuvee`.

Champs de `GET /api/v1/dashboard` qui portent le taux :

| Source | Champ |
|---|---|
| `telco` | `indicators[]` où `indicator_id = telco_churn_rate`, `value` |
| `kkbox` | `indicators[]` où `indicator_id = kkbox_churn_rate`, `value` |
| `amex` | `indicators[]` où `indicator_id = amex_default_rate`, `value` |
| `bank` | `models[]` où `kind = segment` : `value` du `label` `no_recent_activity` divisée par la somme des `value` ; les lignes sans libellé (hors population) sont exclues |

- **Population du taux** : quand le taux ne porte pas sur tout le registre, la page affiche à côté le nombre de clients sur lequel il est calculé (KKBox : 860 967 sur 6 769 473).
- **Période refusée** (`reason = period_unavailable`) : « Période non disponible pour ce volume ».
- **Taux absent** : lot non publié, indicateur indisponible ou segment `no_recent_activity` manquant donnent une carte entière et « Taux non disponible », jamais 0.
- **Sans WebGL** : une carte statique en CSS remplace la scène, avec une bande jaune de même largeur que la perte. Les chiffres restent en texte dans la page.
- **Mouvement réduit** (`prefers-reduced-motion`) : état final immédiat, sans assemblage, flottement ni transition.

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
