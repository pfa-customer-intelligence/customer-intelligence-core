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

## Corrections après relecture

- **Requêtes simultanées avec la même `Idempotency-Key`** : le perdant recevait
  `503 app_unavailable`. Le conflit est maintenant intercepté dans la connexion applicative, puis
  l'export existant est relu : rejeu `200` avec le même `export_id`, ou `409 idempotency_conflict`
  si la requête diffère.
- **Export clients** : lecture en une seule requête au lieu de pages de 200. L'écran T18 et l'export
  partagent la construction de la requête (`customer_read.py`) : mêmes filtres, même ordre.
- **Journal d'audit** : filtres lisibles, empreinte raccourcie à 12 caractères (valeur complète au
  survol), date sur une seule ligne.

## Vérifications

- `app/backend/tests/test_t24.py` : règles versionnées et contrôle d'accès aux alertes ; alertes
  de publication absente/périmée (unitaires) ; alertes calculées depuis les états persistants
  (ticket en retard, proposition non prête, attente > 7 jours, plafond source et campagne,
  campagne active expirée) et filtres/périmètre ; exports clients/propositions/indicateurs,
  filtres, formats JSON/CSV, rejeu idempotent sans doublon, conflits `409`, téléchargement
  restreint à son propre export et à son périmètre, audit admin seul, schéma idempotent et
  refus d'une requête applicative vers un schéma Gold ; requêtes simultanées avec la même clé
  (identiques, puis différentes) sous DuckDB et PostgreSQL ; export de plus de 200 clients comparé
  à l'écran T18.
- Commande exécutée (WSL Ubuntu, venv de test hors dépôt, DuckDB 1.5.6) :

```bash
cd app/backend
TEST_APP_DATABASE_URL=postgresql://… python -m pytest -q -p no:cacheprovider tests/test_t24.py
# 11 passed
```

- Suite backend complète (WSL Ubuntu, PostgreSQL 16.4 jetable, `TEST_APP_DATABASE_URL`, 24/12/2026) :
  **368 passed, 3 skipped** (test Copilot PostgreSQL sans
  `TEST_COPILOT_ADMIN_URL`, 2 tests Ollama sans `RUN_OLLAMA=1`).
- Concurrence hors tests, 8 requêtes identiques simultanées par manche : 55 manches sous DuckDB et
  20 sous PostgreSQL, toutes avec un seul `201`, sept `200`, une ligne `ops.exports` et un événement
  `export_created`. Sur l'ancien code, toutes les `503` venaient d'un conflit de clé
  (`ConstraintException` ou `TransactionException` DuckDB) ; aucune autre erreur n'a été observée.
- Export CSV de 458 913 clients AmEx synthétiques (DuckDB, base hors dépôt, même machine) :
  **369,9 s avant, 5,8 s après**, mesures
  consécutives, fichier identique (même SHA-256).
- Frontend : `npm run build` réussi (Vite 5) ; `/alerts` contrôlée avec le rôle `admin` sur le build
  de production, en 1440 px et 820 px.
- Limites de vérification locale : le poste Windows bloque la DLL DuckDB (`_duckdb.pyd` par
  stratégie de contrôle d'application) ; les tests ont donc été exécutés dans WSL Ubuntu avec un
  venv Python 3.12 créé pour l'occasion, sans modification du dépôt.

## Limites connues

- Pas d'alertes planifiées, de notifications push/e-mail ni d'acquittement.
- Pas d'export XLSX/PDF, de compression, de quota de taille ni de purge des exports/audits.
- Exports calculés de façon synchrone et en mémoire, sans plafond de volume (592 Mo au maximum pour
  458 913 clients).
- DuckDB (développement et tests) n'accepte qu'un processus en écriture : un second processus reçoit
  `503 app_unavailable` (`IOException`, verrou du fichier), ce qui n'est pas un conflit de clé.
- Les alertes de dépassement de plafond ne font que constater un état persistant incohérent
  (une baisse de plafond sous les engagements est refusée par l'API T22/T23).
- La clé d'idempotence est globalement unique ; une même clé ne peut pas être réutilisée par un
  autre acteur (conflit `409`).
- Aucun export ni audit n'est chiffré au repos par T24 : s'appuient sur la base applicative
  existante (`ops`), distincte des schémas Gold.
