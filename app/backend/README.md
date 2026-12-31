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

## Retention Agent (T21)

Le backend importe `app/agents` (rattaché au paquet `app`) et le moteur T16 `models/offers` depuis la
racine du dépôt, ajoutée au chemin Python par `app/__init__.py` : aucun code n'est copié. Les commandes
se lancent depuis `app/backend`.

Variables (voir `.env.example`, aucune n'est un secret commité) :

| Variable | Rôle |
|---|---|
| `APP_DATABASE_URL` | PostgreSQL applicatif, compte d'écriture limité aux schémas `agents` et `retention` (distinct de Gold) |
| `APP_DUCKDB_PATH` | alternative DuckDB, dev/test seulement, fichier hors dépôt différent de `GOLD_DUCKDB_PATH` |
| `AGENT_CHECKPOINT_PATH` | checkpoints LangGraph SQLite hors dépôt quand `APP_DATABASE_URL` est vide |
| `AGENT_MAX_STEPS`, `AGENT_MAX_SECONDS`, `AGENT_MAX_PROPOSALS`, `AGENT_MAX_LLM_ATTEMPTS`, `AGENT_MAX_CONTEXT_CHARS` | limites provisoires des agents |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT_SECONDS` | LLM local (`qwen2.5:1.5b-instruct` par défaut, `qwen2.5:7b-instruct` à partir de 16 Go de RAM) |

```bash
ollama pull qwen2.5:1.5b-instruct
python -m app.agents.retention.run --input ../../models/offers/examples/sample_scores.json --source telco
python -m app.agents.bench_ollama --output ~/code/pfa-ci/data/agents/bench_ollama.json --model qwen2.5:1.5b-instruct
```

Contrat : [retention-v1](../../docs/contracts/retention-v1.md). L'image Docker du backend doit être
construite depuis la racine du dépôt pour embarquer `app/agents` et `models/offers` (voir Known limits du contrat).

## Tests

Les tests n'ont pas besoin de Keycloak ni de Docker : ils exécutent le vrai `JWKSVerifier` ; seul `PyJWKClient` est remplacé par un client simulé qui renvoie la clé publique RSA de test (ou simule un JWKS injoignable).

```bash
cd app/backend
pytest -q
```

Résultat observé : **18 tests réussis** (`18 passed`).

T21 : le LLM est simulé par un client scripté ; deux tests sont ignorés par défaut et s'activent par
variable d'environnement : `RUN_OLLAMA=1` (Ollama local, marqueur `ollama`) et
`TEST_APP_DATABASE_URL=postgresql://…` (base PostgreSQL jetable).

## Limites

- Les routes `/customers` lisent les vues Gold autorisées. Voir [le contrat T18](../../docs/contracts/customers-v1.md) pour les réglages, les remises de scores et les tests.
- La gestion fine des périmètres (par entité/portefeuille) sera étendue selon les contrats phase 4.
- `AUTH_DISABLED=true` est réservé aux tests automatisés : l'application refuse de démarrer si `AUTH_DISABLED=true` et `ENVIRONMENT` est différent de `test`.
