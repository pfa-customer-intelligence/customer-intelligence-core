# Livrable T24 — Alertes internes et exports filtrés

Statut : **livré, à valider par le chef d'équipe** (validation du contrat et de l'intégration
au dépôt). Contrat proposé : [alerts-exports-v1](../../docs/contracts/alerts-exports-v1.md).

## Périmètre

- **Centre d'alertes internes** : calcul à la demande depuis les états persistés T19/T21/T22/T23,
  jeu de règles versionné `alerts_rules_v1`, filtrage par source autorisée, sévérité et règle,
  pagination. Aucune alerte n'est stockée ni inventée.
- **Exports filtrés** : clients (T18), propositions (T21) et indicateurs (T19) en `csv` ou `json`,
  périmètre `data_scopes` contrôlé côté backend, contenu figé avec `sha256` dans `ops.exports`.
- **Idempotence** : clé `Idempotency-Key` obligatoire ; rejeu strict → `200` avec le même
  `export_id` et `replayed: true` sans nouvelle écriture ni ligne d'audit ; réutilisation avec une
  autre requête, un autre acteur ou un autre périmètre → `409 idempotency_conflict`.
- **Audit** : création et téléchargement journalisés dans `ops.audit_events` ; consultation
  réservée au rôle `admin` via `GET /exports/audit`. Un utilisateur ne liste et ne télécharge que
  ses propres exports, et seulement si son périmètre couvre encore leurs sources.

## Backend

- `app/backend/app/alerts_rules.json` : 8 règles versionnées (`alerts_rules_v1`).
- `app/backend/app/alerts_read.py` : calcul déterministe, empreinte des règles, filtres, tri.
- `app/backend/app/exports.py` : normalisation des filtres, génération CSV/JSON, idempotence,
  persistance et audit.
- `app/backend/app/api/routes/alerts.py` et `exports.py` : endpoints REST et contrôle rôles/scopes.
- `app/backend/app/appdb.py` : schéma `ops` (`ops.exports`, `ops.audit_events`), migration
  idempotente via `ensure_schema`.
- `app/backend/app/main.py` : routeurs `alerts` et `exports` enregistrés.

### Endpoints

| Méthode | Chemin | Accès |
|---|---|---|
| GET | `/api/v1/alerts` | analyst/manager/admin + scopes |
| GET | `/api/v1/alerts/rules` | analyst/manager/admin |
| POST | `/api/v1/exports` | analyst/manager/admin + scopes, `Idempotency-Key` |
| GET | `/api/v1/exports` | ses propres exports |
| GET | `/api/v1/exports/{id}/download` | son propre export, si le périmètre couvre ses sources |
| GET | `/api/v1/exports/audit` | admin uniquement |

Codes d'erreur : `invalid_idempotency_key`, `invalid_filters`, `invalid_rule`,
`idempotency_conflict`, `forbidden_scope`, `forbidden_role`, `not_found` — format uniforme
`{"error":{"code","message"}}`.

## Frontend

- `app/frontend/src/pages/AlertsExports.jsx` : `/alerts` — filtres et tableau des alertes, création
  d'export (ressource, format, filtres conditionnels selon la ressource), liste de ses exports avec
  téléchargement authentifié, journal d'audit affiché seulement pour `admin`.
- `app/frontend/src/api/client.js` : `fetchAlerts`, `fetchAlertRules`, `fetchExports`,
  `createExport`, `fetchExportAudit`, `downloadExport`.
- Navigation (`Layout.jsx`) et route protégée (`App.jsx`) ajoutées pour les trois rôles.
- Contrats `api-v1.md` et `ui-v1.md` mis à jour.

## Vérifications

- `app/backend/tests/test_t24.py` : règles versionnées et contrôle d'accès aux alertes ; alertes
  de publication absente/périmée (unitaires) ; alertes calculées depuis les états persistants
  (ticket en retard, proposition non prête, attente > 7 jours, plafond source et campagne,
  campagne active expirée) et filtres/périmètre ; exports clients/propositions/indicateurs,
  filtres, formats JSON/CSV, rejeu idempotent sans doublon, conflits `409`, téléchargement
  restreint à son propre export et à son périmètre, audit admin seul, schéma idempotent et
  refus d'une requête applicative vers un schéma Gold.
- Commande exécutée (WSL Ubuntu, venv de test hors dépôt `~/.venvs/ci`, DuckDB 1.5.6) :

```bash
cd app/backend
~/.venvs/ci/bin/python -m pytest -q -p no:cacheprovider tests/test_t24.py
# 6 passed
```

- Suite backend complète (WSL Ubuntu, venv `~/.venvs/ci`, 24/12/2026) : **360 passed, 6 skipped**
  (les 6 tests PostgreSQL historiques restent ignorés faute de bases `TEST_*_DATABASE_URL`).
- Limites de vérification locale : le poste Windows bloque la DLL DuckDB (`_duckdb.pyd` par
  stratégie de contrôle d'application) ; les tests ont donc été exécutés dans WSL Ubuntu avec un
  venv Python 3.12 créé pour l'occasion, sans modification du dépôt. Aucun serveur PostgreSQL
  local n'était disponible : le chemin PostgreSQL de T24 n'a pas été exécuté ici (les tests
  historiques PostgreSQL restent ignorés sans `TEST_*_DATABASE_URL`). Le frontend n'a pas été
  compilé localement faute de `node_modules` (aucune installation de paquets effectuée).

## Limites connues

- Pas d'alertes planifiées, de notifications push/e-mail ni d'acquittement.
- Pas d'export XLSX/PDF, de compression, de quota de taille ni de purge des exports/audits.
- Exports calculés de façon synchrone, sans plafond de volume propre au-delà de la pagination
  interne de lecture.
- Les alertes de dépassement de plafond ne font que constater un état persistant incohérent
  (une baisse de plafond sous les engagements est refusée par l'API T22/T23).
- La clé d'idempotence est globalement unique ; une même clé ne peut pas être réutilisée par un
  autre acteur (conflit `409`).
- Aucun export ni audit n'est chiffré au repos par T24 : s'appuient sur la base applicative
  existante (`ops`), distincte des schémas Gold.
