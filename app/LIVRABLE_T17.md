# T17 — Socle applicatif et accès — livrable

## Ce qui est livré

- **Backend FastAPI** (`app/backend/`) :
  - API versionnée `/api/v1`, OpenAPI/Swagger, CORS, gestion d'erreurs uniforme.
  - Vérification JWT Keycloak/OIDC (signature via JWKS, `iss`, `aud`, `exp`, `sub`).
  - Contrôle d'accès backend par rôle (`analyst`/`manager`/`admin`) et périmètre (`scope`).
  - Routes socle : `/health`, `/auth/me`, `/customers`, `/admin/config`.
- **Frontend React/Vite** (`app/frontend/`) :
  - Authentification Keycloak OIDC + PKCE.
  - Routes protégées, navigation selon rôles, page erreur accès/backend.
  - Client API centralisé avec token Bearer.
- **Keycloak local** (`app/keycloak/`) :
  - Export realm sans secret : rôles métier et clients frontend/API.
  - Instructions de création d'utilisateurs locaux (jamais commités).
- **Contrats** (`docs/contracts/api-v1.md`, `ui-v1.md`).

## Critère de validation T17

> Les accès non autorisés sont refusés côté backend ; les modules peuvent être raccordés au socle.

Vérifié par les tests automatisés du backend :

```bash
cd app/backend
pip install -r requirements.txt
pytest -q
```

Résultat obtenu : **11 tests réussis**.

Les tests couvrent : token absent, token invalide, token expiré, audience invalide,
rôle insuffisant (403), périmètre insuffisant (403), et accès autorisé avec bon rôle/scope.

## Reproduire le socle

Voir `app/README.md`, `app/backend/README.md`, `app/frontend/README.md` et `app/keycloak/README.md`.

## Hypothèses et limites

- Le socle ne contient aucune donnée client réelle ni secret.
- Les handlers `/customers` sont des points d'entrée pour T18 (data Gold branchée ensuite).
- Les scopes sont conventionnés `source:<source>` et `*` ; les scopes d'action arriveront avec T21–T23.
- `AUTH_DISABLED=true` est réservé aux tests ; doit rester `false` en dev/prod.
- Le frontend utilise Vite 5 (Node >= 18 recommandé).
