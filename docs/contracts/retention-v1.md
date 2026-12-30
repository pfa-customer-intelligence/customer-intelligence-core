# Contrat T21 — Retention Agent et propositions persistées v1

Statut : **v1**, à valider par le groupe avant T22.
Code : `app/agents/retention/` (graphe, prompt versionné, validation), `app/backend/app/appdb.py`
(base applicative), `app/backend/app/api/routes/retention.py` et `runs.py` (API),
`app/frontend/src/pages/Proposals.jsx` et `ProposalDetail.jsx` (consultation).
Dépendances : T16 (moteur d'offres, importé tel quel), T17 (accès), T18/T19 (lecture Gold).

Le Retention Agent reçoit un client éligible, ses scores, explications et offres admissibles ; il
prépare une justification et un texte commercial. Il ne change ni scores ni règles, ne décide rien,
ne crée ni ticket ni engagement budgétaire (§9.3, AI-03). Il ne produit que les états `preparee` et
`en_attente` (§10.1) ; les décisions relèvent de T22.

## 1. Entrées

### Mode réel (API)

`POST /api/v1/retention/runs {source}` lit `app_read.model_metrics` sur le **lot publié** de la
source, avec le même filtrage que le dashboard T19 (`batch_id` publié, `data_origin` du lot, client
présent dans la table Gold de la source, dernier résultat par client et par type). L'entrée
`offers_input_v1` est construite ainsi :

| `model_metrics.kind` | Table T16 | Colonnes |
|---|---|---|
| `churn_probability` | `churn` | `probability` ← `value`, `prediction_at` ← `as_of`, `model_version` ← `version`, `eligibility_reason` ← `reason` si valeur absente, SHAP ← `explanations.shap_log_odds` |
| `revenue_clv` | `clv` | `revenue_clv` ← `value`, `as_of`, `clv_version` ← `version`, `unavailable_reason` ← `reason` si valeur absente, `amount_unit = source` |
| `risk_value_segment` | `segments` | `segment` ← `label` |
| — | `customer_state` | `active` ← `Churn = 0` dans le lot publié (telco), inconnu pour kkbox ; `proposal_in_progress` ← propositions ; `last_action_at` ← action la plus récente parmi propositions, décisions, événements de ticket et résultats de contact ; `no_prior_action = true` si aucune n'existe |

Une valeur absente reste absente : elle n'est jamais remplacée par zéro et produit le motif T16
correspondant. Un client telco parti (`Churn = 1`) et tout client kkbox, dont l'état est inconnu, sont
écartés avec `customer_inactive` : personne n'est supposé actif. Un client sans action enregistrée n'a
aucun délai à respecter, et aucune date n'est inventée. La date de référence est le jour UTC du run.

`is_simulated` vaut `true` si l'origine du lot publié n'est pas `observed` ; la provenance cite le lot.
Les sources ne sont jamais jointes ni additionnées (DAT-01) ; `amex` (défaut, jamais churn) et `bank`
sont refusées avant tout traitement (`422 source_not_supported`).

### Mode démonstration (CLI uniquement)

```bash
cd app/backend
python -m app.agents.retention.run --input ../../models/offers/examples/sample_scores.json --source telco
```

L'entrée est un fichier `offers_input_v1` d'une seule source, égale à `--source` (sinon refus). Les
propositions sont **toujours** `is_simulated = true` et leur provenance commence par
`Démonstration T21 —` suivi de la provenance du fichier (DAT-02). L'état opérationnel du fichier est
complété par les propositions T21 : une proposition active ou plus récente l'emporte. Une proposition
T21 postérieure à la date de référence du fichier compte comme une action à cette date (délai nul,
motif `recent_action`). Ce mode n'est jamais accessible par l'API.

## 2. Constat sur les données publiées

- **Telco** (T32) : churn, CLV et croisement risque / valeur sont publiés ; des clients sont éligibles. Le croisement suit `risk_value_v2` (seuil = médiane des CLV du lot).
  Le lot est fictif, donc chaque proposition porte `is_simulated = true`. Sans score de churn publié,
  le moteur n'est pas sollicité : run `no_eligible`, motif `no_churn_score` pour chaque client.
- **kkbox** : `revenue_clv` est nul avec `unavailable_reason = no_survival_model`. Run `no_eligible`
  avec les motifs T16 `clv_unavailable:no_survival_model` et `customer_inactive` (et `stale_score` si le score a plus de 30 jours).

Résultat d'un run sans score (`GET /api/v1/runs/{id}`, champ `result.summary`) :

```json
{"evaluated": 3, "ineligible": {"count": 3, "reasons": {"no_churn_score": 3}}}
```

La démonstration passe par le jeu synthétique T16 (`models/offers/examples/sample_scores.json`).

## 3. Choix de l'offre

Le moteur T16 est importé tel quel (`models.offers.engine` : `normalize_input`, `check_inputs`,
`parse_customers`, `evaluate_candidates`, `rank_candidates` ; `models.offers.rules` : `load_rules`,
`load_catalog`, `rules_fingerprint`). Aucune copie de ses règles. Pour chaque client, l'offre retenue
est la **mieux classée** parmi les offres admissibles ; les autres offres admissibles sont listées
dans `not_selected` (`one_offer_per_customer`), les offres écartées dans `rejected_offers` avec leurs
motifs. Seuils, délai minimal (90 jours) et fraîcheur (30 jours) viennent de `catalog.json` et
`rules.json`, versions et empreinte comprises. Le LLM ne choisit ni ne classe rien. Aucun budget
n'est réservé.

## 4. Graphe et états

```
charger → évaluer → enregistrer « preparee » → rédiger (LLM) ⇄ valider le texte → contrôles métier → « en_attente »
```

| Nœud | Rôle |
|---|---|
| `charger` | entrée réelle (Gold) ou démo ; état opérationnel lu dans les propositions T21 |
| `evaluer` | moteur T16 ; aucun brouillon → run `no_eligible` avec motifs |
| `enregistrer` | proposition `preparee` + verrou `active_proposals` + événement, dans une transaction |
| `rediger` | appel LLM local, données délimitées, une tentative par passage |
| `valider` | schéma, nombres, promesses, hypothèse ; rejet → nouvelle tentative avec motifs |
| `controler` | réévaluation du **même instantané** : mêmes empreintes, offre toujours admissible et toujours la meilleure |
| `mettre_en_attente` | `en_attente`, nouvelle version, événement |

Checkpointer persistant, `thread_id = run_id` : `PostgresSaver` (schéma `agents`) si
`APP_DATABASE_URL`, sinon `SqliteSaver` sur un fichier hors dépôt (`AGENT_CHECKPOINT_PATH`, par défaut
`<APP_DUCKDB_PATH>.checkpoints.sqlite` ; un chemin dans le dépôt est refusé).

États produits par T21 :

| Proposition | Signification |
|---|---|
| `preparee` | enregistrée, texte absent ou non encore contrôlé ; `status_reason` donne le motif d'arrêt éventuel |
| `en_attente` | texte validé, contrôles passés : attend une décision (T22) |

Transitions T21 : création → `preparee` (v1) → texte validé (v2) → `en_attente` (v3). Chaque
modification incrémente `proposal_version` et ajoute un événement. Une contrainte `CHECK` limite le
statut à ces deux valeurs.

| Run (`agents.runs.status`) | Signification |
|---|---|
| `queued`, `running` | en file, en cours |
| `succeeded` | toutes les propositions du run sont `en_attente` (ou déjà préparées par un autre run) |
| `no_eligible` | aucun client éligible ; motifs dans `result.summary` |
| `failed` | au moins une proposition est restée `preparee` (`error_code`), ou arrêt sur limite/erreur |

## 5. Tables (schémas `agents` et `retention`)

Créées de façon idempotente par `appdb.ensure_schema`, en DuckDB comme en PostgreSQL.

`agents.runs` : `run_id`, `kind` (`retention`|`copilot`), `user_sub`, `source`, `mode`
(`real`|`demo`), `status`, `error_code`, `error_message` (message fixe, sans secret ni donnée),
`limits` (JSON), `executions`, `created_at`, `started_at`, `finished_at`, `result` (JSON).

`retention.proposals` : `proposal_id`, `proposal_version`, `status`, `status_reason`,
`customer_key`, `source`, `usage = 'retention'`, `idempotency_key` (unique), `offer_id`,
`offer_version`, `offer_label`, `cost`, `amount_unit = source`, `rank_score`, `scores` (JSON :
`probability`, `model_version`, `prediction_at`, `revenue_clv`, `amount_unit`, `clv_version`,
`as_of`, `segment`, `data_origin`, `score_components`, `top_shap` ou `null` avec `top_shap_reason`),
`rejected_offers` (JSON, motifs), `not_selected` (JSON), `assumption`,
`hypothetical_retention_lift` + `lift_is_simulated = true`, `rules_version`, `catalog_version`,
`rules_fingerprint`, `input_fingerprint`, `input_snapshot` (JSON, non exposé par l'API),
`is_simulated`, `provenance`, `justification`, `texte_commercial`, `llm_model`, `prompt_version`,
`budget_engaged` (toujours `false`), `run_id`, `prepared_by`, `created_at`, `updated_at`.

`retention.active_proposals` : `(customer_key, usage)` **clé primaire**, `proposal_id`,
`created_at`. Remplie dans la même transaction que la proposition.

`retention.proposal_events` : `event_id`, `proposal_id`, `proposal_version`, `event_type`
(`prepared`, `text_drafted`, `text_rejected`, `llm_failed`, `checks_passed`, `checks_failed`,
`put_on_hold`, `run_stopped`), `actor` (`agent:retention`), `run_id`, `detail` (JSON), `created_at`.

## 6. Idempotence et unicité (RET-02)

- `idempotency_key = SHA-256(customer_key, usage, input_fingerprint, rules_fingerprint)`, où
  `input_fingerprint` est l'empreinte de l'instantané du client (ses lignes d'entrée, état compris,
  et les métadonnées) et `rules_fingerprint` celle de T16 (règles + catalogue).
- Rejouer le même run (ou la même entrée) renvoie le **même `proposal_id`**.
- Une proposition active ou une proposition de moins de 90 jours bloque toute nouvelle proposition
  pour le même client et le même usage (`proposal_in_progress`, `recent_action`).
- En concurrence, la clé primaire de `active_proposals` garantit une seule proposition active : la
  transaction perdante échoue (conflit DuckDB ou `UniqueViolation` PostgreSQL), la proposition
  existante est renvoyée et le client est listé dans `result.skipped`
  (`prepared_by_other_run` ou `proposal_in_progress`).

## 7. Reprise

Panne d'Ollama ou texte invalide après les tentatives : la proposition reste `preparee` avec son
motif (`llm_unavailable`, `llm_timeout`, `llm_error`, `invalid_llm_output`), le run passe `failed`.
La reprise continue **la même proposition** (même `proposal_id`, pas de doublon), depuis le dernier
checkpoint, avec des compteurs de tentatives remis à zéro :

- API : `POST /api/v1/retention/runs/{id}/resume` (runs réels, auteur seulement, run `failed`) ;
- CLI : `python -m app.agents.retention.run --resume <run_id> --input <fichier>` (runs démo).

Un run resté `running` après l'arrêt brutal du processus (redémarrage du backend) est aussi
repris, mais seulement si son démarrage date de plus de `AGENT_MAX_SECONDS` : un run récent est
considéré en cours et la reprise répond 409. La prise du run est atomique : deux reprises
simultanées n'exécutent le graphe qu'une fois.

## 8. Limites (AI-01) et LLM

| Variable | Défaut (provisoire) | Effet |
|---|---|---|
| `AGENT_MAX_STEPS` | 25 | `recursion_limit` LangGraph ; atteinte → `step_limit` |
| `AGENT_MAX_SECONDS` | 600 | durée d'une exécution ; atteinte → `time_limit` |
| `AGENT_MAX_PROPOSALS` | 20 | propositions préparées par exécution, les mieux classées d'abord ; `summary.eligible` et `summary.not_prepared` donnent le reste, repris au run suivant |
| `AGENT_MAX_LLM_ATTEMPTS` | 3 | tentatives de rédaction par proposition |
| `AGENT_MAX_CONTEXT_CHARS` | 6000 | taille maximale prompt + données ; dépassement → `context_limit` |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama local uniquement, aucune API payante |
| `OLLAMA_MODEL` | `qwen2.5:1.5b-instruct` | `qwen2.5:7b-instruct` sur une machine d'au moins 16 Go |
| `OLLAMA_TIMEOUT_SECONDS` | 120 | délai d'un appel |

Toute limite atteinte arrête le run dans un état compréhensible (`failed` + `error_code`), les
propositions concernées restent `preparee` avec ce motif, sans action commerciale.

Appel : `POST /api/chat`, `format` = schéma JSON `{justification, texte_commercial}`,
`temperature = 0`, `num_predict = 512`. Prompt versionné `prompts/retention_text_v2.md`
(`prompt_version = retention_text_v2` enregistrée sur chaque proposition) ; `retention_text_v1.md`
reste dans le dépôt pour les propositions déjà rédigées avec lui.

Format des nombres (v2) : les nombres sont transmis au LLM **en texte, déjà écrits à la française**
(virgule décimale, sans « ,0 » inutile, sans séparateur de milliers, arrondis à 2 décimales) :
`0.55` → probabilité « 55 » %, `55.5` → « 55,5 », `120.0` → « 120 », `5.0` → « 5 », `0.25` → « 0,25 ».
Une valeur absente reste absente (`null`), jamais « 0 ». Gabarit de la justification :
« Probabilité de churn de {probabilite_churn_pourcent} % et CLV de revenu de {clv_revenu} (unité de
la source) : l'offre « {libelle} » (coût {cout}, unité de la source) est la mieux classée par les
règles. Le gain de rétention est une hypothèse simulée, non mesurée. » Le gabarit du texte
commercial est inchangé. Les données passent dans un bloc `<<<DONNEES>>> … <<<FIN_DONNEES>>>`
marqué comme contenu ; les balises sont neutralisées dans les valeurs (AI-02). Aucun identifiant
client n'est transmis au LLM.

Validation de la sortie (rejet → nouvelle tentative avec les motifs) : schéma strict (aucun autre
champ : un statut ou une offre proposés par le LLM sont ignorés et rejetés), tout nombre doit figurer
dans les preuves (les deux écritures d'une même valeur sont acceptées : « 55 », « 55,0 », « 55.0 » ;
tout autre nombre, dates et versions comprises, est refusé), aucune promesse d'effet (`garanti`, taux de rétention, certitude…), aucune annonce
de décision, aucune devise, pas de vocabulaire interne dans le texte client (churn, score, segment,
coût, rétention, hypothèse…), le lift n'apparaît pas dans le texte client, et la justification
présente le gain comme une **hypothèse simulée**.

## 9. Droits et API

| Méthode | Chemin | Rôle | Effet |
|---|---|---|---|
| POST | `/retention/runs` `{source}` | `analyst` ou `manager` (explicite) | 202, `{run_id, status: queued}` ; exécution en arrière-plan, mode réel |
| POST | `/retention/runs/{id}/resume` | `analyst` ou `manager`, auteur du run | 202 ; 409 `run_not_resumable` si le run n'est ni `failed` ni `running` depuis plus de `AGENT_MAX_SECONDS` |
| GET | `/runs/{id}` | auteur du run, périmètre de la source | état, limites, résultat ; sinon 404 `not_found` sans fuite |
| GET | `/retention/proposals` | `analyst`/`manager`/`admin` | filtres `source`, `status`, `page`, `page_size` ; sources limitées au périmètre |
| GET | `/retention/proposals/{id}` | `analyst`/`manager`/`admin` | détail + historique ; hors périmètre → 404 |

Préparer et reprendre exige explicitement `analyst` ou `manager` (§13.1), sans `has_any_role` : un
`admin` seul reçoit `403 forbidden_role`. Le périmètre `source:<x>` est contrôlé à chaque appel
(`403 forbidden_scope`). `amex` et `bank` → `422 source_not_supported`. Erreurs au format
`{"error": {"code", "message"}}`. Aucun nouveau scope d'action.

## 10. Ce que T22 doit faire

- Décider sur une proposition `en_attente` avec **contrôle de `proposal_version`** (mise à jour
  conditionnelle `WHERE proposal_version = ?`) et étendre la contrainte `CHECK` du statut.
- Transitions vers `approuvee`, `refusee`, `a_reexaminer`, avec événement et acteur (manager).
- Engager le budget **en concurrence** (contrôle atomique du budget de la source), passer
  `budget_engaged` à vrai seulement à l'approbation.
- Créer **un seul ticket** lié à `proposal_id` (clé d'idempotence côté CRM).
- Libérer `active_proposals` à la décision finale (le délai minimal de 90 jours continue de
  s'appliquer via la date de la proposition).
- Une proposition modifiée (offre, coût, texte) repasse par un **nouvel accord** : nouvelle version,
  retour à `en_attente`.

## 11. Banc Ollama

Script : `app/agents/bench_ollama.py` (résultat écrit hors dépôt). Textes : 6 propositions du jeu
synthétique ; SQL (préparation T20) : 10 questions Gold simples, requête unique en lecture acceptée
par `EXPLAIN` DuckDB sur un schéma Gold vide.

Mesuré le 20/12/2026 avec le prompt `retention_text_v2` (Ollama 0.40.19, température 0, schéma JSON imposé) :

| Élément | Valeur |
|---|---|
| Machine | Linux (WSL2), 16 cœurs x86_64, sans GPU (inférence CPU) |
| RAM | 7,6 Go (`free -g` : 7 Go au total) |

| Modèle | Paramètres | Quantification | Licence | JSON valide | Schéma texte | Contrôles texte | SQL valide | Latence médiane |
|---|---|---|---|---|---|---|---|---|
| `qwen2.5:1.5b-instruct` | 1,5 B | Q4_K_M | Apache 2.0 | 6/6 | 6/6 | 6/6 | 10/10 | 2,2 s |
| `qwen2.5:7b-instruct` | 7,6 B | Q4_K_M | Apache 2.0 | 6/6 | 6/6 | 6/6 | 9/10 | 5,2 s |

**Modèle retenu par défaut : `qwen2.5:1.5b-instruct`** (règle du projet : `qwen2.5:7b-instruct` à
partir de 16 Go de RAM, sinon le 1,5 B ; jamais le 3 B, dont la licence n'est pas Apache 2.0). Sur
cette machine, le 7 B tient en mémoire mais au prix de la quasi-totalité de la RAM et d'une latence
plus que doublée, sans gain mesuré. Sur une machine de 16 Go ou plus, définir
`OLLAMA_MODEL=qwen2.5:7b-instruct`. Le banc se relance à l'identique avec la commande du livrable.

## 12. Known limits

- Déclenchement automatique après scoring (Airflow) non branché : le run est lancé par l'API ou la CLI.
- L'état « client actif » n'est connu que pour telco (`Churn = 0`) ; tout client kkbox est écarté
  (`customer_inactive`) tant qu'une source opérationnelle ne le publie pas.
- Seuils, coûts, bornes et délai sont les **valeurs de démonstration T16**, à valider par le groupe ;
  la configuration des seuils par le manager est à venir.
- La dernière action connue se limite à cette application : une action menée ailleurs est inconnue.
- Le mode réel charge en mémoire les résultats du lot publié de la source ; à paginer pour un lot
  kkbox complet.
- Le petit modèle par défaut suit fidèlement le gabarit du prompt : textes corrects mais peu variés.
- La reprise API est réservée aux runs réels ; un run démo se reprend par la CLI avec son fichier.
- La séparation Gold / base applicative est vérifiée par comparaison des URL et chemins configurés
  et par un filtre des schémas Gold dans les requêtes applicatives ; deux URL différentes vers la même
  base ne sont pas détectées. L'isolation effective repose sur les droits PostgreSQL : le rôle de
  `APP_DATABASE_URL` ne doit avoir aucun droit d'écriture sur les schémas Gold.
- Les contrôles du texte (nombres, promesses, devise, termes internes) sont des règles lexicales
  en français : elles écartent les dérives observées au banc mais ne remplacent pas la relecture du
  manager prévue par T22.
- Les identifiants client ne sont jamais coupés : un identifiant kkbox réel (`kkbox:` suivi d'un
  `msno` de 44 caractères) ferait défiler horizontalement le tableau de la liste à 1024 px ; aucune
  proposition kkbox n'existe aujourd'hui (CLV indisponible). À traiter par une troncature avec
  l'identifiant complet en info-bulle.
- La validation des nombres ignore le signe (« -55 » est lu comme 55) et refuse un séparateur de
  milliers (« 1 234,5 ») : les seuils excluent aujourd'hui CLV et coûts négatifs, et un refus ne fait
  que relancer la rédaction. Les nombres de la justification n'ont pas de séparateur de milliers
  (« 1234,5 »), alors que la page en affiche un (« 1 234,5 »).
- En mode développement (`npm run dev`), le double montage de React `StrictMode` initialise Keycloak
  deux fois (« A 'Keycloak' instance can only be initialized once ») : défaut antérieur à T21 (T17),
  non corrigé ici ; le build de production (`npm run build` puis `npm run preview`) n'est pas concerné.
