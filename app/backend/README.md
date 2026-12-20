# T17 — Backend (FastAPI)

Socle API pour le PFA Customer Intelligence.

## Rôle

- Expose une API versionnée (`/api/v1`).
- Vérifie les jetons Keycloak/OIDC côté serveur (signature, issuer, audience, expiration).
- Applique les contrôles d'accès par rôle (`analyst`, `manager`, `admin`) et par périmètre (claim `data_scopes`).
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
- périmètres de données dans la claim `data_scopes` (ex. `["source:telco", "source:kkbox"]`) ; la claim OAuth standard `scope` n'est pas lue

Si l'endpoint JWKS de Keycloak est injoignable, l'API répond `503 auth_service_unavailable`.

## Tests

Les tests n'ont pas besoin de Keycloak ni de Docker : ils exécutent le vrai `JWKSVerifier` ; seul `PyJWKClient` est remplacé par un client simulé qui renvoie la clé publique RSA de test (ou simule un JWKS injoignable).

```bash
cd app/backend
pytest -q
```

Résultat observé : **18 tests réussis** (`18 passed`).

## Limites

- Les routes `/customers` lisent les vues Gold autorisées. Voir [le contrat T18](../../docs/contracts/customers-v1.md) pour les réglages, les remises de scores et les tests.
- La gestion fine des périmètres (par entité/portefeuille) sera étendue selon les contrats phase 4.
- `AUTH_DISABLED=true` est réservé aux tests automatisés : l'application refuse de démarrer si `AUTH_DISABLED=true` et `ENVIRONMENT` est différent de `test`.
