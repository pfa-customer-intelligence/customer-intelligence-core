# T17 — Backend (FastAPI)

Socle API pour le PFA Customer Intelligence.

## Rôle

- Expose une API versionnée (`/api/v1`).
- Vérifie les jetons Keycloak/OIDC côté serveur (signature, issuer, audience, expiration).
- Applique les contrôles d'accès par rôle (`analyst`, `manager`, `admin`) et par périmètre (`scope`).
- Ne confie aucun secret au frontend ni au LLM.

## Démarrage local

```bash
cd app/backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

- API: http://localhost:8000/api/v1/health
- Swagger: http://localhost:8000/api/v1/docs

## Contrat d'authentification

Les routes protégées attendent un header :

```http
Authorization: Bearer <access_token_keycloak>
```

Le token doit contenir :
- `iss` = `OIDC_ISSUER_URL`
- `aud` contenant `OIDC_AUDIENCE`
- `sub`, `exp`
- rôles dans `realm_access.roles` ou `resource_access.<client>.roles`
- périmètres de données dans `scope` (ex. `source:telco source:kkbox`)

## Tests

Les tests n'ont pas besoin de Keycloak ni de Docker : la vérification JWT est simulée avec une clé RSA locale.

```bash
cd app/backend
pytest -q
```

## Limites

- Les routes `/customers` sont des points d'intégration (T18 branchera les vues Gold autorisées).
- La gestion fine des périmètres (par entité/portefeuille) sera étendue selon les contrats phase 4.
- `AUTH_DISABLED=true` est réservé aux tests automatisés.
