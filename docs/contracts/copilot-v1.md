# Contrat T20 — Copilot d'analyse SQL contrôlé v1

Statut : **v1**, à valider par le groupe.
Code : `app/agents/copilot/` (graphe, objets exposés, validation SQL, exécution bornée, prompts
versionnés), `app/backend/app/api/routes/copilot.py` et `runs.py` (API), `infra/sql/copilot_reader.sql`
(vues et rôle de lecture PostgreSQL), `app/frontend/src/pages/Copilot.jsx` (page `/copilot`).
Dépendances : T17 (accès), T18/T19 (lecture Gold, publications, dictionnaire des indicateurs),
T21 (`agents.runs`, client Ollama, neutralisation des données, format des nombres), importés tels quels.

Le Copilot répond à une question d'analyse sur les données Gold publiées des sources autorisées
(§9.2) : il cadre la question, écrit une requête SQL par source, la fait contrôler puis exécuter en
lecture seule et bornée, et rend les résultats avec un tableau, un graphique et un commentaire
vérifié. Il n'approuve aucune offre, ne crée ni ticket ni proposition et n'écrit rien dans Gold.
Les sources ne sont **jamais jointes ni additionnées** : une section par source.

## 1. Entrées

`POST /api/v1/copilot/runs` `{question, previous_run_id?}` (aucun autre champ accepté).

- `question` : 1 à `COPILOT_MAX_QUESTION_CHARS` caractères après suppression des espaces de bord,
  sinon `422 invalid_question`.
- `previous_run_id` : réponse à une demande de précision. Le run cité doit appartenir au même
  utilisateur, être un run Copilot `succeeded` d'issue `clarification_needed` et rester dans son
  périmètre ; sinon `404 not_found` (aucune fuite). La question analysée devient
  « Question initiale : … / Précision apportée : … » (chaîne de 5 précisions au plus).
- Les sources autorisées (`source:<x>` ou `*`) sont figées au lancement dans
  `agents.copilot_requests.allowed_sources`.

## 2. Graphe

```
cadrer → (refus | précision) ou, pour chaque source : préparer → générer SQL ⇄ valider → exécuter → répondre
```

| Nœud | Rôle |
|---|---|
| `cadrer` | demande d'action ou d'écriture (approuver, `DELETE`, `UPDATE … SET`…) → refus sans LLM ; sinon cadrage LLM (`Frame`) ; source citée ou retenue hors périmètre, ou `hors_perimetre` → refus ; aucune source citée et plusieurs devinées, ou `ambigu` → demande de précision ; une seule source autorisée → elle est retenue |
| `preparer` | objets exposés de la source (lot publié), période appliquée aux objets datés si la question en donne une ; **indicateur demandé détecté par le code** (§4 bis), objets limités en conséquence |
| `generer` | SQL écrit par le LLM pour **la seule source courante**, à partir de la partie de la question qui la concerne |
| `valider` | contrôle de sûreté `sqlglot` (§4) puis contrôle du sens (§4 bis) ; refus → nouvelle tentative avec le motif (et la colonne ou fonction fautive si c'est un identifiant simple) |
| `executer` | requête enveloppée, transaction en lecture seule, délai, `LIMIT N+1`, plafond d'octets (§5) |
| `repondre` | bloc de contexte, graphique, commentaire LLM vérifié (§6) |

### Questions simples : sans LLM (T34)

`direct.py` prend en charge une question sur **une seule source** quand tous ses mots sont compris :

- une mesure : moyenne, médiane, maximum, minimum, nombre ou taux de churn observé ;
- un indicateur : probabilité de churn, survie, CLV, segment, risque / valeur, ou parmi les données observées
  le churn, la charge mensuelle et l'ancienneté ;
- au plus un seuil (« supérieur à 80 % », « au moins 24 mois ») ;
- au plus une répartition : contrat, moyen de paiement, type d'internet, offre, canal d'inscription, segment.

Le code écrit alors la requête et le commentaire, qui recopie les valeurs du tableau. Aucun appel au LLM.
La requête passe les mêmes contrôles (§4 et §4 bis) que celle du LLM.

Un mot inconnu, une négation, une période, deux mesures, deux seuils, un filtre (« clients seniors »), un
niveau sans seuil (« CLV élevée ») ou « quel client » : la question suit le chemin habituel avec le LLM.
« Répartition » compte des clients par segment ou par attribut ; un score continu n'est pas découpé en tranches.

**Banque et AmEx (T36).** Ces deux sources ont leur propre lecture (`_parse_amex_bank`) ; celle de Telco et KKBox ne change pas.

| Question | Requête | Nom dans le résultat |
|---|---|---|
| nombre total de clients | `gold_bank_customers` ou `gold_amex_labels`, sans jointure | `clients` |
| AmEx : clients en défaut, taux de défaut | `target = 1`, `avg(target)` | `clients`, `taux` |
| AmEx : probabilité, risque ou score (moyenne, médiane, minimum, maximum, seuil) | `default_probability` | `moyenne`…, `clients` |
| AmEx : relevés, au total ou par mois | `gold_amex_statements` | `releves` |
| banque : opérations ou transactions, au total ou par mois | `gold_bank_transactions` | `operations` |
| banque : clients par segment, ou d'un seul niveau d'activité | `segment` | `clients` |

- « Défaut » ou « impayé » seul désigne le défaut **observé** ; « probabilité », « risque » ou « score » désigne le modèle.
- Banque : « fréquent » = `frequent`, « occasionnel » = `occasional`, « inactif » ou « sans activité récente » (ou « n'ont pas d'activité récente ») = `no_recent_activity`.
- Une seule chose est comptée. « Combien de clients ont des opérations ? » ou « clients et opérations » suit le chemin du LLM.
- Un comptage ne voit que sa table, avec la clé, la date et la colonne lue (`focus`).
- **Churn AmEx** : AmEx n'en a pas. La section répond `amex_has_no_churn`, avec une explication, sans requête, sans LLM et sans valeur de défaut.
  Le run porte le même motif et le même message ; la page ne l'affiche qu'une fois.

Chaque section indique `query_origin` : `code` ou `llm`. `COPILOT_DIRECT_QUERIES=false` désactive ce chemin.

Sans checkpointer : un run interrompu n'est pas repris, la question se repose. `recursion_limit =
AGENT_MAX_STEPS`. Cadrage : `Frame` pydantic `extra=forbid` (`intention` ∈ `analyse`,
`hors_perimetre`, `ambigu` ; `sources` ; `periode_debut`/`periode_fin` ensemble ou absentes ;
`question_precision` ≤ 300 caractères). Une question de précision du LLM qui cite une source hors
périmètre est remplacée par un message fixe.

Prompts versionnés : `prompts/copilot_frame_v2.md`, `copilot_sql_v2.md`, `copilot_answer_v2.md`
(les versions précédentes restent dans le dépôt ; les v2 du cadrage et du SQL décrivent les scores et donnent un exemple ;
`copilot_answer_v1.md` reste dans le dépôt : v2 interdit comparaison, classement et généralisation,
et demande de citer chaque nombre avec sa ligne).
Données transmises dans le bloc `<<<DONNEES>>> … <<<FIN_DONNEES>>>` de T21, balises neutralisées
dans les valeurs (AI-02).

## 3. Objets exposés

Une requête ne voit que des CTE nommées comme les tables Gold, construites par le backend : lot
publié de la source, clients du registre de la source, colonnes autorisées (`exposure.py`). Clés
toujours exposées : `customer_key`, `batch_id`.

| Source | Objets (colonnes métier) | Colonne de date |
|---|---|---|
| telco | `gold_telco_customers` (contrat, ancienneté, charges, services, `senior_citizen`, `churn`…) | — (instantané) |
| kkbox | `gold_kkbox_members` (`registered_via`, `registration_init_time`), `gold_kkbox_train` (`is_churn`), `gold_kkbox_transactions`, `gold_kkbox_user_logs` | `transaction_date`, `date` |
| amex | `gold_amex_labels` (`target`), `gold_amex_statements` (`s_2`) | `s_2` |
| bank | `gold_bank_customers` (clés seules), `gold_bank_transactions` | `transaction_date` |
| toutes | `model_metrics` (sans `explanations`), `indicator_dictionary` (filtré sur la source) | — |

Jamais exposées : Telco `age`, `gender`, `city`, `latitude`, `longitude`, `zip_code`, `population`,
`married`, `partner`, `dependents`, `number_of_dependents`, `under_30` ; KKBox members `city`, `bd`,
`gender` ; partout `_batch_pk`, `_row_number`, `_source` (et `_origin`). `model_metrics` et
`indicator_dictionary` suivent les filtres de T19 (`model_selection`, lot publié et registre).

AmEx : `target` = **défaut de paiement à 120 jours, jamais un churn** (note de section, contrôle du
commentaire). Une valeur absente reste absente : jamais 0.

## 4. Validation SQL

`sqlglot` 30.41.0 (épinglé), lecture `postgres`, rendu `postgres` ou `duckdb`. Refus si : texte
vide ou > 4000 caractères, plus d'une instruction, racine autre que `SELECT`/`UNION`/`INTERSECT`/
`EXCEPT`, nœud hors liste blanche (structure et fonctions d'agrégat, de date, de texte, de fenêtre
listées dans `sqlcheck.py` ; paramètres, verrous, `INTO`, fonctions de table interdits), conversion
vers un type non listé, valeur absente remplacée par zéro (`COALESCE(x, 0)`, `-0`, `'0'`, `1 - 1`,
`GREATEST(x, 0)`, `CASE`/`IF` qui teste une valeur absente et peut rendre 0), nom de table, de
CTE ou d'alias de table autre qu'un identifiant simple en minuscules, `WITH` ailleurs qu'en tête ou récursif, référence à une CTE hors de
sa portée (une CTE ne voit que les précédentes), CTE qui masque un objet exposé, plus de 6 références de table, préfixe de schéma ou de catalogue, objet inconnu ou d'une
autre source (`cross_source`), aucune lecture d'un objet exposé, colonne inconnue (une colonne
qualifiée est contrôlée contre **son** objet ; les alias de colonnes sont acceptés).

Le motif reste interne (journal, retour au LLM) : l'utilisateur ne voit qu'un message fixe. Les
filtres `WHERE`/`HAVING` validés sont rendus dans le bloc de contexte.

## 4 bis. Accord entre la question et la requête (A28-11)

Une requête sûre peut répondre à une autre question. `semantics.py` compare donc la requête à la question,
sans LLM.

**Indicateur imposé.** Le code reconnaît le score demandé et impose `model_metrics` avec son `kind` :

| La question parle de | `kind` imposé |
|---|---|
| probabilité, score, risque ou prédiction de churn / départ | `churn_probability` |
| survie, rester client, à 3, 6 ou 12 mois | `survival_3m`, `survival_6m`, `survival_12m` (sans horizon : au moins un des trois, regroupés par `kind`) |
| CLV, valeur vie, valeur client | `revenue_clv` ; `margin_clv` si la marge est citée |
| risque / valeur | `risk_value_segment` |
| segment | `segment` |
| probabilité ou risque de défaut | `default_probability` |

- Le LLM ne voit alors que `model_metrics`, déjà filtrée sur ces kinds par le code, et la table Gold
  seulement si la question cite un attribut du client (« par contrat »).
- Sans mot d'estimation, un churn ou un défaut est **observé** : la table Gold est lue et `model_metrics` est retirée.
- Un `kind` absent du lot (survie à 9 mois, par exemple) donne `indicator_unavailable`, sans appel au LLM.

**Contrôles de la requête** (motif renvoyé au LLM, puis nouvelle tentative) :

- vue et `kind` : `score_view_required`, `kind_missing`, `kind_not_requested`, `kinds_mixed`, `observed_view_required` ;
- mesure demandée (moyenne, médiane, nombre, somme, taux, extrême) et colonne mesurée ;
- regroupement demandé présent, regroupement non demandé refusé ;
- seuils : tous ceux de la question, aucun autre, dans le bon sens (« plus de » = `>`, « au moins » = `>=`) ;
- filtres : seulement sur une colonne citée, avec une valeur existante ;
- durée (T36, toutes les sources) : « par jour », « par mois », « par an » imposent un regroupement à cette durée exacte, avec sa
  date dans le résultat. Une forme non reconnue est refusée, comme « par jour de la semaine » (`date_grain`) ;
- clés (T36) : aucun filtre sur `customer_key` ni `batch_id`, sauf un client cité par la question (`key_filter`). Restent permises les
  jointures sur `customer_key` et une sous-requête de clients ;
- lignes nommées (T36) : des transactions, écoutes ou relevés se lisent dans leur table (`event_table_missing`) et se comptent
  une par une (`count_rows`) ;
- banque (T36) : un client fréquent, occasionnel ou inactif se lit dans le segment publié (`activity_segment_required`), avec le
  label exact (`label_mismatch`). « Clients actifs » n'a pas de label : refus ;
- comptages : un client sans score n'est pas compté, un client n'est compté qu'une fois ;
- jointure sur `customer_key` seulement, pas d'arrondi grossier ni de division entière.

Après `AGENT_MAX_LLM_ATTEMPTS` : `answer_unverified`, message fixe, **aucun résultat ni requête affichés**.
Le contrôle est lexical et volontairement strict : il refuse parfois une requête juste.

## 5. Exécution bornée

- Requête finale : `WITH <objets exposés> SELECT * FROM (<requête validée>) AS copilot_result LIMIT N+1`.
- DuckDB (dev/test) : connexion Gold en lecture seule, `BEGIN TRANSACTION`, accès aux fichiers et
  URL coupé (`enable_external_access = false`, configuration verrouillée), interruption par minuterie
  à `COPILOT_STATEMENT_TIMEOUT_SECONDS`.
- PostgreSQL : `COPILOT_DATABASE_URL` (facultative, **différente** de `APP_DATABASE_URL`, sinon
  erreur de configuration) ; transaction `READ ONLY`, `SET LOCAL statement_timeout`. Le rôle
  `copilot_reader` (`infra/sql/copilot_reader.sql`, idempotent, `NOLOGIN`,
  `default_transaction_read_only = on`) n'a que `USAGE` sur le schéma `copilot` et `SELECT` sur ses
  vues (`security_barrier`, lot publié, registre, colonnes autorisées) ; un compte de connexion est
  créé hors dépôt `IN ROLE copilot_reader`. Il hérite des droits mais pas des réglages du rôle :
  `ALTER ROLE <compte> SET default_transaction_read_only = on` est à appliquer aussi (le backend ouvre
  de toute façon une transaction `READ ONLY`). Sans `COPILOT_DATABASE_URL`, lecture Gold habituelle
  (T18/T19) avec les mêmes CTE.
- Dans cette transaction seulement, `SET LOCAL` coupe les boucles imbriquées, le parallélisme et le JIT
  (`PLANNER`, `execution.py`) : les vues sont estimées à une ligne et le plan choisi ne finissait pas sur KKBox.
- `app_read.model_metrics.registered` indique si le client du score a une fiche dans le registre du lot. La colonne
  est remplie à la publication des scores (sous PostgreSQL), pour ne pas refaire cette recherche à chaque question.
  `copilot.model_metrics` ne montre que les scores `registered`. Le lot doit donc être publié avant ses scores.
  `copilot.published_kinds` donne au backend les noms des indicateurs et labels publiés.
  Les questions sur un score lisent l'index `model_metrics_kind_idx`, qui contient aussi la valeur.
- Compose fixe `COPILOT_STATEMENT_TIMEOUT_SECONDS` à 45 : une répartition d'un score KKBox par attribut lit 6,8 millions de fiches.
  Un comptage des 14,3 millions d'opérations ou des 5,5 millions de relevés relit toute la table. Écrit par le code, il utilise deux processus de lecture de plus
  (`COUNT_PLANNER`), sans index ajouté : environ deux fois plus rapide, mais encore 6 à 12 s au repos et jusqu'à 30 s sur une machine chargée.
- Le script crée les vues des seules sources dont le Gold existe. dbt supprime ces vues en recréant
  le Gold : l'étape `publish` du DAG rejoue le script après chaque publication, si le Copilot est activé.
- Au plus `COPILOT_MAX_ROWS` lignes puis au plus `COPILOT_MAX_RESULT_BYTES` octets ; toute coupe
  est déclarée (« tronqué : au moins N+1 lignes, total non calculé »). Aucun total n'est calculé sur
  un résultat tronqué.
- Erreurs : délai → `query_timeout` ; autre erreur → `sql_error` (aucun détail SQL renvoyé) ; Gold
  injoignable → `gold_unavailable` ; aucun lot publié → `source_unavailable`.

## 6. Réponse

Une section par source : `source`, `source_label`, `status` (`answered`, `empty`, `error`), `code`,
`message`, `sql` (requête validée), `columns`, `rows`, `context`, `chart`, `comment`,
`comment_status`, `comment_message`.

Bloc de contexte, **écrit par le code** : source, lot publié, date de publication, origine
(« données simulées » / « données observées », badge « Simulé »), fraîcheur (`publication_status`
de T19), population (« clients du registre … du lot publié … »), période (bornes appliquées aux
objets datés, ou « instantané à la publication du AAAA-MM-JJ »), filtres de la requête, nombre de
lignes et troncature, note de la source.

Graphique, calculé depuis les lignes (première paire de colonnes adaptée) : barres (texte + nombre)
ou courbe (date + nombre) ; les valeurs absentes ne sont pas tracées et sont comptées à part.

Commentaire LLM (une à trois phrases), purement descriptif (COP-03), accepté seulement si :

- schéma strict ;
- tout nombre présent dans les cellules (un pourcentage = ratio × 100 ; 120 accepté pour AmEx) ;
- chaque nombre tiré du résultat cité avec une autre valeur de sa ligne (catégorie, date, code,
  identifiant ou autre nombre), dans sa proposition, ou dans une proposition voisine de la même
  phrase quand la sienne ne cite qu'une valeur du résultat : « 136 clients ont un contrat
  Month-to-Month », « Pour le contrat Month-to-Month, on compte 136 clients », et non « 9 membres
  via le site web » quand 9 est un code de canal, ni « le canal 9 compte 58 membres, le canal 4
  compte 57 membres » quand les nombres sont intervertis (`number_without_row`) ; un résultat
  d'une seule ligne n'est pas concerné ;
- chaque phrase cite au moins une valeur du résultat : une phrase sans valeur est une
  interprétation, quel que soit son vocabulaire (`sentence_without_value`) ;
- aucune comparaison, aucun classement ni aucune généralisation ou interprétation
  (`comparative_claim`, comparaison sans accents comme `FORBIDDEN` de T21) : « majorité », « la
  plupart », « minoritaire », « moitié », « plus/moins … que », « plus de », « le/la/les plus »,
  « le/la/les moins », « supérieur », « inférieur », « principal(ement) », « dominant », « domine »,
  « essentiel(lement) », « tendance », « augmente », « diminue », « hausse », « baisse », « double »,
  « triple », et les termes du même ordre : classement et opposition (« en tête », « devance »,
  « suivi de », « contre », « dépasse », « seul », « ne … que », « deuxième », « rang »),
  rapprochement (« mais », « autant », « comme », « proche », « loin »), proportion (« proportion »,
  « part », « fois », « quasi »), évolution (« passe de », « évolue », « monte », « tombe », « repli »,
  « stable », « pic », « creux »), intensité et fréquence (« élevé », « faible », « fort », « modeste »,
  « marginal », « populaire », « courant », « fréquent », « très », « souvent »), opposition et
  similarité (« cependant », « en revanche », « équivalent », « légèrement »), approximation
  (« environ », « jusqu'à »), ordre (« après », « ensuite », « suivant »), jugement (« préoccupant »,
  « à risque », « attention », « au-delà », « bon », « meilleur », « satisfaisant », « anormal »,
  « succès »), « plus » et « moins » seuls, et interprétation
  (« indique », « reflète », « traduit », « préfèrent », « donc ») ; une valeur du résultat écrite
  telle quelle (« le forfait Plus »), hors tête de phrase, n'est pas lue comme un terme de comparaison ;
- aucune unité de durée que les colonnes lues ou la question ne donnent pas (« 32,39 années » pour une
  ancienneté en mois, `wrong_unit`) ;
- aucun total sur un résultat tronqué, aucun churn AmEx, aucune décision ni approbation, aucune
  devise, aucune autre source citée (une valeur du résultat comme « Bank transfer (automatic) » chez
  Telco n'est pas la source Bank).

Sinon nouvelle tentative avec le motif et sa consigne de correction, puis, après
`AGENT_MAX_LLM_ATTEMPTS`, tableau seul et « Commentaire non vérifiable ». Les messages
d'erreur sont fixes et sans chiffre.

## 7. Tables et états

Créées de façon idempotente par `appdb.ensure_schema` (`CREATE TABLE IF NOT EXISTS`, aucune table
existante modifiée) :

- `agents.copilot_requests` : `run_id` (clé), `question`, `previous_run_id`, `allowed_sources`, `created_at`.
- `agents.copilot_active` : `user_sub` (clé), `run_id`, `created_at` — un run Copilot à la fois par
  utilisateur (`409 copilot_run_in_progress`). Un verrou dont le run n'est plus `queued`/`running`, ou
  plus vieux que `AGENT_MAX_SECONDS`, est repris : l'ancien run passe `failed` (`run_interrupted`).

`agents.runs` (T21) : `kind = copilot`, `mode = real`, `source` = liste triée des sources séparées
par des virgules (vide pour un refus), statuts `queued`, `running`, `succeeded`, `failed`.

| Issue (`result.outcome`) | Statut | Contenu |
|---|---|---|
| `answered` | `succeeded` | `sources`, `sections`, `period` ; au moins une section `answered` |
| `empty` | `succeeded` | sections `empty` |
| `refused` | `succeeded` | `message` fixe, aucune source |
| `clarification_needed` | `succeeded` | `clarification_question`, `sources` |
| — | `failed` | `error_code`, `error_message` fixes ; sections en erreur conservées |

## 8. Limites (AI-01)

| Variable | Défaut (provisoire) | Effet |
|---|---|---|
| `COPILOT_MAX_ROWS` | 200 | lignes rendues par source (`LIMIT N+1`) |
| `COPILOT_STATEMENT_TIMEOUT_SECONDS` | 10 | durée d'une requête → `query_timeout` |
| `COPILOT_MAX_RESULT_BYTES` | 200000 | taille du résultat d'une source |
| `COPILOT_MAX_QUESTION_CHARS` | 1000 | taille de la question |
| `COPILOT_DATABASE_URL` | vide | connexion PostgreSQL du rôle de lecture |
| `AGENT_MAX_STEPS`, `AGENT_MAX_SECONDS`, `AGENT_MAX_LLM_ATTEMPTS`, `AGENT_MAX_CONTEXT_CHARS`, `OLLAMA_*` | T21 | étapes, durée, tentatives par appel, contexte, LLM local |

Les limites appliquées sont enregistrées avec le run (`limits`). Un dépassement arrête le run dans un
état compréhensible (`step_limit`, `time_limit`, `context_limit`) ; un commentaire trop long pour le
contexte laisse le tableau seul.

## 9. Droits et API

| Méthode | Chemin | Rôle | Effet |
|---|---|---|---|
| POST | `/copilot/runs` | `analyst`, `manager`, `admin` avec au moins un périmètre source | 202 `{run_id, status: queued}`, exécution en arrière-plan ; 403 `forbidden_role`/`forbidden_scope`, 404, 409 `copilot_run_in_progress`, 422 `invalid_question`, 503 `app_unavailable` |
| GET | `/runs/{id}` | auteur du run, **toutes** ses sources dans le périmètre courant | état, limites, résultat, `question`, `previous_run_id` ; sinon 404 `not_found` |

## 10. Banc Ollama (cadrage)

`python -m app.agents.bench_ollama --measure copilot_framing --model qwen2.5:1.5b-instruct --output
~/code/pfa-ci/data/agents/bench_ollama_t20.json` : 5 questions (une source, une période, deux sources,
ambiguë, hors périmètre), mesures historiques T21 inchangées (`--measure t21`, défaut).

Mesuré le 20/12/2026 (WSL2, 16 cœurs, 7,6 Go de RAM, sans GPU), `qwen2.5:1.5b-instruct` : JSON
valide 5/5, schéma 5/5, intention 4/5, sources 4/5, période 5/5, latence médiane 2,5 s. Écart : la
question ambiguë est cadrée « analyse » sur les quatre sources ; le graphe la transforme en demande de
précision (aucune source citée, plusieurs devinées).

## 11. Known limits

- Le contrôle du sens (§4 bis) repose sur une liste de mots. Une formulation absente de cette liste peut encore
  donner une réponse à côté de la question : la requête reste affichée pour relecture.
- Banque, AmEx, et KKBox « par mois » ou « par jour » (T36) : sur 20 questions rédigées sans connaître le code, 7 réponses justes,
  0 fausse, 13 échecs déclarés. Une tournure que le code ne connaît pas passe par le LLM, dont la requête est presque toujours refusée.
- Qualité SQL du modèle 1,5 B (7 Go de RAM, sans GPU) : une partie des questions finit en
  `answer_unverified` ou `sql_rejected` après les tentatives, ou en `sql_error` (moyenne d'une date, par exemple) ; le
  filtre ou une période non demandés sont refusés.
  `qwen2.5:7b-instruct` est conseillé à partir de 16 Go.
- Les contrôles du commentaire sont lexicaux : ils peuvent écarter un commentaire juste (tableau seul,
  « Commentaire non vérifiable »), et une comparaison formulée hors de la liste de mots, dans une
  phrase qui cite une valeur du résultat (« entre X et Y », « un total de … » sur un résultat
  complet), peut encore passer ; une ligne de résultat d'une seule
  valeur, ou un résultat d'une seule ligne, n'est pas contrôlé sur l'association nombre-ligne.
- Le découpage de la question par source est lexical (propositions séparées par « , », « ; », « et »,
  « puis ») : une proposition qui ne cite aucune source est envoyée à chaque branche.
- Aucune reprise d'un run interrompu : la question se repose (verrou repris après `AGENT_MAX_SECONDS`).
- Limites provisoires (§8), à valider par le groupe.
- AmEx : seule la date `s_2` des relevés est exposée ; les variables anonymisées ne le sont pas.
- `CREATE OR REPLACE VIEW` ne peut pas retirer une colonne d'une vue : retirer une colonne exposée
  demande un `DROP VIEW` manuel avant de rejouer le script.
- `COPILOT_DATABASE_URL` est comparée à `APP_DATABASE_URL`, pas à l'URL Gold ; l'isolation repose sur
  les droits du rôle. Le script retire les droits du seul `copilot_reader` : les droits déjà accordés à
  `PUBLIC` sur d'autres schémas relèvent de l'administration de la base.
- DuckDB (dev/test) : les connexions au même fichier partagent une instance ; une fois une connexion
  Copilot ouverte, l'accès aux fichiers reste coupé pour tout le processus.
- Un `CASE … ELSE 0` dont la condition ne teste pas une valeur absente reste accepté
  (`avg(CASE WHEN x > 0 THEN x ELSE 0 END)` compte une valeur absente comme 0) : l'interdire
  bloquerait les comptages légitimes (`sum(CASE … THEN 1 ELSE 0 END)`). La requête est affichée.
- DuckDB (dev/test) : deux connexions Copilot ouvertes au même instant peuvent faire échouer la
  seconde (`gold_unavailable`), sans jamais rouvrir l'accès aux fichiers.
- Des colonnes de résultat de même nom sont renommées `x`, `x_2`… avant affichage.
- Le graphique ne trace que la première paire de colonnes adaptée (30 barres au plus) ; un identifiant
  numérique (`registered_via`) n'est pas tracé en barres.
- Sur un résultat tronqué de 200 lignes, le commentaire dépasse souvent `AGENT_MAX_CONTEXT_CHARS` :
  le tableau est affiché seul.
