# T21 — Retention Agent et propositions persistées — livrable

Contrat : [docs/contracts/retention-v1.md](../../docs/contracts/retention-v1.md).

## Ce qui est livré

- **Base applicative** (`app/backend/app/appdb.py`) : connexion d'écriture `APP_DATABASE_URL`
  (PostgreSQL) ou `APP_DUCKDB_PATH` (dev/test), distincte de Gold, schémas `agents` et `retention`
  créés de façon idempotente ; la connexion refuse toute requête vers un schéma Gold. Table
  `agents.runs` commune à T20/T21 et route `GET /api/v1/runs/{id}` (auteur seulement, 404 sinon).
- **Retention Agent** (`app/agents/retention/`) : graphe LangGraph charger → évaluer → enregistrer
  « preparee » → rédiger ⇄ valider → contrôles métier → « en_attente », checkpoints persistants
  (`PostgresSaver` ou `SqliteSaver` hors dépôt, `thread_id = run_id`), reprise sans doublon. Le moteur
  T16 `models/offers` est importé tel quel ; le LLM local (Ollama) ne rédige que la justification et
  le texte commercial, validés par schéma et contrôles (nombres, promesses, devise, hypothèse simulée).
- **Propositions persistées** : `retention.proposals`, `retention.active_proposals` (une proposition
  active par client et par usage, remplie dans la même transaction), `retention.proposal_events`.
- **API** : `POST /retention/runs`, `POST /retention/runs/{id}/resume`, `GET /retention/proposals`,
  `GET /retention/proposals/{id}` ; préparation réservée à `analyst`/`manager`, périmètre `source:<x>`
  à chaque appel, `amex`/`bank` refusées.
- **CLI de démonstration** : `python -m app.agents.retention.run` (jamais exposée par l'API),
  propositions `is_simulated = true`.
- **Page « Propositions »** (`/proposals`, `/proposals/:id`) : liste et détail en lecture seule,
  badge « Simulé », états chargement / vide / erreur / accès refusé, valeurs absentes « Indisponible ».
- **Banc Ollama** (`app/agents/bench_ollama.py`) et choix du modèle par défaut.

## Reproduire

Prérequis : Python 3.12, Ollama local.

```bash
ollama pull qwen2.5:1.5b-instruct        # qwen2.5:7b-instruct si la machine a au moins 16 Go
cd app/backend
pip install -r requirements.txt
export APP_DUCKDB_PATH=~/code/pfa-ci/data/agents/t21_demo_app.duckdb   # hors dépôt

# Démonstration sur le jeu synthétique T16 (puis relance : aucun doublon)
python -m app.agents.retention.run --input ../../models/offers/examples/sample_scores.json --source telco
python -m app.agents.retention.run --input ../../models/offers/examples/sample_scores.json --source telco

# Reprise d'un run démo en échec (Ollama coupé pendant la rédaction, par exemple)
python -m app.agents.retention.run --resume <run_id> --input ../../models/offers/examples/sample_scores.json

# API (avec GOLD_DUCKDB_PATH ou GOLD_DATABASE_URL pour le mode réel) puis frontend
uvicorn app.main:app --port 8000
curl -X POST localhost:8000/api/v1/retention/runs -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"source": "telco"}'

# Banc des modèles (résultat hors dépôt)
python -m app.agents.bench_ollama --output ~/code/pfa-ci/data/agents/bench_ollama.json \
  --model qwen2.5:1.5b-instruct --model qwen2.5:7b-instruct

# Tests
pytest -q                                   # LLM simulé ; Ollama et PostgreSQL non requis
RUN_OLLAMA=1 pytest -q -m ollama            # test réel contre Ollama local
TEST_APP_DATABASE_URL=postgresql://… pytest -q tests/test_t21.py -k postgres
cd ../.. && pytest -q models/offers
cd app/frontend && npm run build
```

## Résultats obtenus

Mesures du 20/12/2026, machine Linux (WSL2), 16 cœurs, 7,6 Go de RAM, sans GPU.

**Tests**

| Suite | Résultat |
|---|---|
| `app/backend` (`pytest -q`, LLM simulé) | 71 réussis, 2 ignorés (tests Ollama et PostgreSQL sur demande) |
| `RUN_OLLAMA=1 pytest -m ollama` (Ollama réel, `qwen2.5:1.5b-instruct`) | 1 réussi |
| `TEST_APP_DATABASE_URL=… -k postgres` (PostgreSQL 16 local) | 1 réussi, stable sur 25 exécutions |
| `models/offers` (T16, inchangé) | 33 réussis, 1 ignoré |
| `app/frontend` : `npm run build` | OK |

**Démonstration réelle (Ollama local, jeu synthétique T16, base applicative neuve)**

- Run 1 : `succeeded` en 42 s ; 6 propositions `en_attente` (telco:0001, 0002, 0006, 0007, 0008,
  0009), toutes `is_simulated = true`, rédigées avec le prompt `retention_text_v2` et validées au
  premier essai (aucun événement `text_rejected`). Exemple de justification : « Probabilité de churn
  de 55 % et CLV de revenu de 120 (unité de la source) : l'offre « Bonus fidélité 5 » (coût 5, unité
  de la source) est la mieux classée par les règles. Le gain de rétention est une hypothèse simulée,
  non mesurée. » ; motifs d'inéligibilité des
  autres clients : `segment_not_allowed` 2, `churn_below_min` 1, `clv_below_min` 1,
  `clv_unavailable:horizon_beyond_follow_up` 1, `no_churn_score` 1, `proposal_in_progress` 1.
- Run 2 (relance, 2 s) : `no_eligible`, **aucun doublon** (`proposal_in_progress` 7, `recent_action` 6) ;
  la base contient toujours 6 propositions pour 6 clients distincts.

**Mode réel (API, Keycloak local, Gold reproduisant l'état publié)**

- `telco` : `no_eligible`, `{"no_churn_score": 3}` (aucun score de churn publié).
- `kkbox` : `no_eligible`, motifs `clv_unavailable:no_survival_model`, `customer_inactive`,
  `stale_score`, `missing_last_action_date`.
- `amex` : 422 `source_not_supported`.

**Banc Ollama** : tableau dans la section 11 du contrat ; modèle retenu `qwen2.5:1.5b-instruct`
(`free -g` : 7 Go de RAM au total, sous le seuil de 16 Go).

**Contrôle visuel** (build de production, 1440 et 1024 px), captures hors dépôt dans
`~/code/pfa-ci/data/agents/screens/` : `proposals_list_1440.png`, `proposals_list_1024.png`,
`proposal_detail_1440.png`, `proposal_detail_1024.png`, `proposals_empty_1440.png`,
`proposal_not_found_1440.png`. À 1024 px, le tableau de la liste ne défile pas horizontalement (identifiants telco de la démonstration),
les identifiants client ne sont jamais coupés et les codes techniques ne se coupent qu'après « _ »
(vérification automatique de la mise en page en plus de la relecture des captures).

## Hypothèses et limites

Voir la section « Known limits » du contrat. En particulier : aucun client n'est éligible sur les
données réelles (Telco sans churn publié, kkbox sans CLV), l'état « actif » n'existe pas dans Gold,
et les seuils sont les valeurs de démonstration T16 à valider par le groupe.
