# T17 — Frontend (React)

Socle UI pour le PFA Customer Intelligence.

## Rôle

- Initialise l'authentification Keycloak (OIDC + PKCE).
- Affiche la navigation selon les rôles renvoyés par l'API.
- Appelle l'API FastAPI avec le token Bearer.
- Ne fait pas confiance au frontend pour la sécurité : les décisions d'accès sont prises côté backend.

## Démarrage local

```bash
cd app/frontend
npm install
cp .env.example .env
npm run dev
```

Application: http://localhost:5173

Le proxy Vite redirige `/api/*` vers `http://localhost:8000` (configurable via `VITE_API_PROXY_TARGET`).

## Variables

Voir `.env.example`. Aucune valeur secrète n'est nécessaire côté frontend.

## Pages livrées (socle)

- `Dashboard` : état du socle et santé API.
- `Clients` : point d'intégration T18, appelle `GET /api/v1/customers`.
- `Administration` : page protégée par rôle `admin`, appelle `GET /api/v1/admin/config`.
- `Accès refusé` / erreur de connexion : états explicites.

## Limites

- Les écrans métier (fiches, scores, SHAP, CLV, CRM, campagnes) sont livrés par T18+.
- Le frontend masque les liens non autorisés, mais l'API reste la source d'autorité.
