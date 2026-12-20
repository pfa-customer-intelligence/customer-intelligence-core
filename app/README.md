# Application (T17 — socle)

Socle applicatif PFA : **React + FastAPI + Keycloak**.

## Structure

```text
app/
  backend/    FastAPI, auth JWT Keycloak, RBAC/scopes, tests
  frontend/   React/Vite, OIDC PKCE, routes protégées, appels API
  keycloak/   Realm export (sans secrets) + instructions locales
```

## Démarrage rapide (local)

### 1) Keycloak

Lancer Keycloak (Docker ou installation locale), puis importer `app/keycloak/realm-customer-intelligence.json`.
Créer les utilisateurs locaux et leurs rôles (voir `app/keycloak/README.md`).

### 2) Backend

```bash
cd app/backend
python -m venv .venv
# Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

### 3) Frontend

```bash
cd app/frontend
npm install
cp .env.example .env
npm run dev
```

## Vérification du critère T17

Le critère principal est démontré par des tests backend :

```bash
cd app/backend
pytest -q
```

Les tests prouvent que :
- un token absent/invalide/expiré est refusé (401) ;
- un rôle insuffisant est refusé côté backend (403) ;
- un périmètre source insuffisant est refusé côté backend (403).

## Contrats

- `docs/contracts/api-v1.md`
- `docs/contracts/ui-v1.md`
- [Exploration et fiche client T18](../docs/contracts/customers-v1.md)
- [Dashboard décisionnel T19](../docs/contracts/dashboard-v1.md)
