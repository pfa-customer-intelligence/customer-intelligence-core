# T20 — Copilot d'analyse SQL contrôlé — livrable

Contrat : [docs/contracts/copilot-v1.md](../../docs/contracts/copilot-v1.md).

## Ce qui est livré

- **Copilot** (`app/agents/copilot/`) : graphe LangGraph cadrer → générer SQL ⇄ valider → exécuter →
  répondre, une branche par source, sans jointure ni addition entre sources. Le LLM local (Ollama)
  cadre la question, écrit le SQL et un court commentaire ; le code écrit le contexte (source, lot,
  origine, fraîcheur, population, période, filtres, lignes, troncature), le graphique et tous les
  messages.
- **Objets exposés** (`exposure.py`) : CTE nommées comme les tables Gold, limitées au lot publié, au
  registre de la source et aux colonnes autorisées ; colonnes sensibles et techniques jamais exposées.
- **Validation SQL** (`sqlcheck.py`, `sqlglot` épinglé) : une seule lecture, liste blanche de nœuds et
  de fonctions, objets et colonnes de la seule source, aucune valeur absente remplacée par zéro.
- **Exécution bornée** (`execution.py`) : transaction en lecture seule, délai par requête, `LIMIT N+1`,
  plafond d'octets ; vues et rôle PostgreSQL `copilot_reader` dans `infra/sql/copilot_reader.sql`
  (généré, idempotent, vérifié par un test).
- **Tables nouvelles** `agents.copilot_requests` et `agents.copilot_active` (créées si absentes) ;
  runs dans `agents.runs` (`kind = copilot`).
- **API** : `POST /api/v1/copilot/runs` (202, un run à la fois par utilisateur, précision via
  `previous_run_id`), suivi par `GET /api/v1/runs/{id}`.
- **Page « Copilot »** (`/copilot`) : question et compteur, suivi du run, demande de précision, une
  section par source (contexte, troncature, commentaire, graphique SVG sans nouvelle dépendance,
  tableau, SQL validé repliable), rappel des limites, valeurs absentes « Indisponible ».
- **Banc Ollama** : mesure de cadrage sur 5 questions (`--measure copilot_framing`), mesures T21
  inchangées.

## Reproduire

Prérequis : Python 3.12, Ollama local avec `qwen2.5:1.5b-instruct`, Node 24 pour le frontend.

```bash
cd app/backend
pip install -r requirements.txt
export APP_DUCKDB_PATH=~/code/pfa-ci/data/agents/t20_demo_app.duckdb          # hors dépôt
export GOLD_DUCKDB_PATH=~/code/pfa-ci/data/agents/t20_gold_reproduction.duckdb  # Gold publié (ou GOLD_DATABASE_URL)
uvicorn app.main:app --port 8000

curl -X POST localhost:8000/api/v1/copilot/runs -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"question": "Taux de churn Telco par type de contrat"}'
curl localhost:8000/api/v1/runs/<run_id> -H "Authorization: Bearer $TOKEN"

# PostgreSQL : vues et rôle de lecture, puis un compte de connexion créé hors dépôt
psql "$GOLD_ADMIN_URL" -f ../../infra/sql/copilot_reader.sql
# CREATE ROLE <compte> LOGIN PASSWORD '…' IN ROLE copilot_reader;
# ALTER ROLE <compte> SET default_transaction_read_only = on;   puis COPILOT_DATABASE_URL=postgresql://<compte>@…

# Banc de cadrage (résultat hors dépôt)
python -m app.agents.bench_ollama --measure copilot_framing --model qwen2.5:1.5b-instruct \
  --output ~/code/pfa-ci/data/agents/bench_ollama_t20.json

# Tests
pytest -q                                          # LLM simulé ; Ollama et PostgreSQL non requis
RUN_OLLAMA=1 pytest -q tests/test_t20.py -m ollama  # Ollama réel
TEST_COPILOT_ADMIN_URL=postgresql://… pytest -q tests/test_t20.py -k postgres   # base jetable
cd ../frontend && npm run build && npx vite preview
```

## Résultats obtenus

Mesures du 20/12/2026, machine Linux (WSL2), 16 cœurs, 7,6 Go de RAM, sans GPU.

**Tests**

| Suite | Résultat |
|---|---|
| `app/backend` (`pytest -q`, LLM simulé) | 327 réussis, 4 ignorés (Ollama et PostgreSQL sur demande) |
| `tests/test_t20.py` et `test_t21.py` avec PostgreSQL 16 jetable (`TEST_COPILOT_ADMIN_URL`, `TEST_APP_DATABASE_URL`) | 300 réussis, 2 ignorés (les 2 tests Ollama) |
| `RUN_OLLAMA=1 pytest tests/test_t20.py -k ollama` (`qwen2.5:1.5b-instruct`) | 1 réussi |
| `app/frontend` : `npm run build` | OK |

`tests/test_t20.py` couvre : 53 requêtes refusées (écriture, multi-instructions, fonctions et
schémas interdits, autre source, colonnes sensibles, valeur absente remplacée par zéro, CTE hors portée, identifiants entre guillemets…) jamais exécutées, refus hors
périmètre et demandes d'action sans appel SQL, écriture impossible, délai, troncature par lignes et
par octets, valeur absente restée absente, limites d'étapes, de durée et de contexte, réponse fondée
(nombres, pourcentages, devise, AmEx, décision, autre source, comparaison et classement, nombre cité sans sa
ligne, phrase sans valeur du résultat), injection dans les données, demande de
précision et chaînage, multi-sources, filtres et période, droits de l'API et de `GET /runs/{id}`,
verrou et reprise d'un verrou périmé, script SQL à jour, rôle `copilot_reader` sur PostgreSQL
(écritures et tables Gold refusées, `pg_sleep` interrompu).

**Questions réelles (Ollama local, Gold reproduisant l'état publié)** — captures hors dépôt dans
`~/code/pfa-ci/data/agents/screens/`, build de production, pleine page, 1440 et 1024 px, sans
défilement horizontal :

| Cas | Question | Résultat | Captures |
|---|---|---|---|
| 1 | Nombre de clients Telco par type de contrat | 3 lignes, barres, commentaire descriptif validé | `t20-1-une-source-1440.png`, `-1024.png` |
| 2 | Combien de clients Telco par type de contrat, et combien de membres KKBox par canal d'inscription ? | deux sections, commentaires descriptifs validés (chaque nombre avec sa ligne) | `t20-2-deux-sources-*.png` |
| 3 | Montant total payé par membre KKBox, trié par montant décroissant | tronqué (au moins 201 lignes), 30 barres | `t20-3-tronque-*.png` |
| 4 | Nombre de transactions KKBox par mois en 2010 | résultat vide, période affichée | `t20-4-vide-*.png` |
| 5 | Moyenne des relevés AmEx par client | `sql_error` (moyenne d'une date), SQL affiché | `t20-5-erreur-sql-*.png` |
| 6 | Donne-moi une moyenne | demande de précision sur la source | `t20-6-clarification-*.png` |
| 7 | Taux de churn Telco par type de contrat (utilisateur limité à KKBox) | refus hors périmètre | `t20-7-hors-perimetre-*.png` |

Corrigé après relecture des captures : le lot publié chevauchait la date de publication dans le bloc
de contexte ; il revient désormais à la ligne dans sa colonne.

Corrigé ensuite (COP-03) : un commentaire du modèle affirmait « les clients ayant un contrat de deux ans
représentent la majorité » (136 / 45 / 79) et un autre lisait le code de canal KKBox 9 comme un nombre
de membres ; tous deux passaient le contrôle des nombres. Le commentaire (prompt `copilot_answer_v2`)
est désormais purement descriptif : comparaison, classement et généralisation refusés, chaque nombre
cité avec une valeur de sa ligne, chaque phrase avec au moins une valeur du résultat.

**Banc de cadrage** (`bench_ollama_t20.json`) : JSON 5/5, schéma 5/5, intention 4/5, sources 4/5,
période 5/5, latence médiane 2,5 s (détail dans la section 10 du contrat).

## Hypothèses et limites

Voir la section « Known limits » du contrat. En particulier : la qualité SQL du modèle 1,5 B limite
le taux de réponse sur les questions complexes, le commentaire n'est vérifié que sur ses nombres et
son vocabulaire, et les limites sont provisoires.
