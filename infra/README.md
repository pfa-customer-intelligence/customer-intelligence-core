# T27 — Déploiement et supervision

Un seul `compose.yaml` à la racine regroupe les services. Les compose de T05, T06 et T07 restent utilisables seuls, mais **pas en même temps** que celui-ci (mêmes ports).

## Prérequis

Docker Engine / Docker Desktop avec Compose ≥ 2.24, et un accès Internet au premier lancement. Sous Windows, lancer les scripts `.sh` avec Git Bash ou WSL.

## Démarrer

```bash
sh infra/scripts/init-env.sh          # crée .env avec des secrets aléatoires
docker compose --env-file .env --env-file infra/profiles/light.env up -d --build --wait
docker compose --env-file .env --env-file infra/profiles/light.env ps -a
```

La commande renvoie 0 quand tous les services sont sains, et un autre code si l'un d'eux échoue. `minio-init` et `ollama-init` restent en veille une fois leur travail fait (environ 1 Mo mesuré pour `minio-init`) : c'est voulu, `--wait` renvoie 1 pour un service terminé, même avec succès. Le premier lancement télécharge les images et compile MinIO : 16 min mesurées pour `light` à environ 1 Mo/s, 26 s ensuite.

Port déjà pris sur la machine : ajouter par exemple `POSTGRES_PORT=5433` dans `.env`. Si `.env` existait déjà, le mettre de côté avant `init-env.sh`, puis y reporter vos valeurs.

| Fichier de profil | Usage |
| --- | --- |
| `light.env` | données, application, supervision (sans LLM ni pipeline) : 1,6 Go mesurés |
| `full.env` | tout. 4,6 Go mesurés modèle chargé, dont Airflow 1,65 Go et Ollama 1,3 Go |
| `split-main.env` + `split-llm.env` | Ollama sur une seconde machine (adapter les adresses) |

Mémoire : somme de `docker stats --no-stream` au repos, le 30/12/2026, WSL limité à 7,6 Go. Prévoir une marge pour les traitements.

| Service | Adresse | Identifiants (`.env`) |
| --- | --- | --- |
| Application | http://localhost:5173 | comptes créés dans Keycloak |
| API / métriques | http://localhost:8000/api/v1/docs, `/metrics` | |
| Keycloak | http://localhost:8080 | `KEYCLOAK_ADMIN` / `KEYCLOAK_ADMIN_PASSWORD` |
| Grafana | http://localhost:3000 | `admin` / `GRAFANA_ADMIN_PASSWORD` |
| Prometheus | http://localhost:9090 | |
| Airflow | http://localhost:8081 | `admin`, mot de passe : `docker compose exec airflow cat /opt/airflow/standalone_admin_password.txt` |

## Comptes de l'application

Dans Keycloak, realm `customer-intelligence` :

1. *Realm settings > General > Unmanaged attributes* : **Enabled** (sinon l'attribut `data_scopes` est ignoré).
2. Créer les utilisateurs, rôles et attributs comme dans `app/keycloak/README.md` (`data_scopes` = `source:telco`, ... ou `*`).

## Parcours de validation (à faire par un autre membre)

1. Démarrer avec `light.env`, créer un `analyst` et un `manager`, se connecter. Les écrans de données répondent « indisponible » tant qu'aucun lot n'est publié.
2. Avec `full.env` : déposer un lot Silver (`storage/transfer.py`, comptes du `.env`), puis
   `docker compose exec airflow airflow dags unpause customer_intelligence_pipeline` et
   `... airflow dags trigger customer_intelligence_pipeline --conf '{"source":"bank","batch_id":"<lot>"}'`.
3. Publier les scores des modèles (`app_read.model_metrics`) avec la commande T18, depuis la machine, avec `GOLD_DATABASE_URL` pointant sur le compte `POSTGRES_USER` (le compte de l'API est en lecture seule).
4. `sh infra/scripts/enable-copilot.sh`, puis relancer `api` avec le même profil. Le script ne crée que les vues des sources déjà publiées. Ensuite, chaque passage du DAG les remet à jour. Avec un autre nom de projet Compose, ajouter `COMPOSE_PROJECT_NAME=<nom>` dans `.env`.
5. Panne : `docker compose stop minio` ; après environ 1 min 15, l'alerte `ServiceIndisponible` est « firing » dans Prometheus > Alerts. Relancer avec `start`.

## Ce qui est observable

| Besoin | Source |
| --- | --- |
| État des services | `ci_service_up` |
| Erreurs et latences API | `ci_api_requests_total`, `ci_api_request_duration_seconds` |
| Pipelines : échecs, durées | métriques StatsD d'Airflow |
| Lots, fraîcheur, agents, rejets | `exporter` (PostgreSQL, compte en lecture seule) |
| Retard Kafka | fin de partition − progression T07 stockée dans PostgreSQL |
| Scoring / entraînement | `timed.py` → Pushgateway (ci-dessous) |
| Qualité, dérive, performance, dégradation, registre (T26) | rapports JSON lus par l'exporteur, tableau « Données et modèles » |

Une mesure T26 non évaluable n'a pas de valeur : `t26_evaluation_info` donne son statut et sa raison.

Les sondes et les sections de l'exporteur tournent en parallèle, avec un budget de 10 s, sous les 14 s de `scrape_timeout`.

Les règles sont dans `prometheus/rules.yml` (composant, gravité, durée, action). Il n'y a pas d'envoi de notification (pas d'Alertmanager) : les alertes se lisent dans Prometheus et Grafana.

```bash
# Durée et échec d'un traitement lancé sur la machine
python -m infra.supervision.timed --name scoring-churn -- <commande de scoring>

# T26 : écrire les rapports dans un dossier hors dépôt, un sous-dossier par rapport,
# et mettre T26_OUTPUT_DIR=/chemin/absolu/t26 dans .env avant `up`
python -m infra.monitoring.cli ... --output-dir /chemin/absolu/t26/kkbox
```

**T25** : l'API lit le registre dans le volume `mlflow-data` (`/data/mlflow/tracking.db`). Copier une base existante avec `docker compose cp tracking.db api:/data/mlflow/tracking.db`, puis vérifier que ses artefacts sont accessibles.

**Modèle Ollama** : pour réutiliser celui d'un Ollama local, créer le conteneur (`docker compose ... create ollama`), puis copier le manifeste et ses fichiers dans le volume avant `up` :

```bash
docker run --rm -v /usr/share/ollama/.ollama/models:/src:ro -v customer-intelligence_ollama-data:/dst --entrypoint sh ollama/ollama:0.40.19 -ec '
  m=manifests/registry.ollama.ai/library/qwen2.5/1.5b-instruct
  mkdir -p /dst/models/blobs "/dst/models/${m%/*}"; cp "/src/$m" "/dst/models/$m"
  for d in $(grep -o "sha256:[0-9a-f]*" "/src/$m" | tr : -); do cp "/src/blobs/$d" /dst/models/blobs/; done'
```

## Arrêt et données

`docker compose --env-file .env --env-file infra/profiles/full.env down` conserve les volumes ; ajouter `-v` efface toutes les données. Les comptes PostgreSQL ne sont créés qu'à la première initialisation du volume : changer les mots de passe de `.env` ensuite ne les modifie pas.

## Vérifications

```bash
python -m pytest -q infra/supervision          # pip install -r infra/supervision/requirements.txt -r pipelines/kafka/requirements.txt pytest
cd app/backend && python -m pytest -q
# Règle PipelineEnEchec, depuis la racine du dépôt
docker run --rm -v "$PWD/infra/prometheus:/r:ro" --entrypoint promtool prom/prometheus:v3.1.0 test rules /r/rules_test.yml
```

Exécuté le 30/12/2026 (Ubuntu 24.04 sous WSL 2, Docker 29.1.3, Compose 2.40.3) :

| Étape | Résultat |
| --- | --- |
| Tests | 14 réussis (supervision), 373 réussis / 8 ignorés (backend) |
| Configuration | `docker compose config` valide pour les 4 profils ; `promtool` : configuration et 11 règles |
| Profil `light` | code 0, 12 services sains, aucun redémarrage ; `minio-init` en échec volontaire → code 1 |
| Keycloak | connexion d'un `analyst` et d'un `manager` sur l'application ; `/auth/me` → 200 ; sans lot publié, tableau de bord → 503 « indisponible » |
| Prometheus, Grafana | 4 cibles UP, 11 règles ; les deux tableaux affichent des données |
| Arrêt de `minio` | `ServiceIndisponible` en firing après 71 s, visible dans Grafana, disparue 18 s après le redémarrage |
| 7 conteneurs gelés (PostgreSQL et Kafka compris) | collecte en 3,1 s, exporteur UP, 5 alertes `ServiceIndisponible` |
| Pipeline, lot bancaire synthétique (60 clients, 900 opérations) | 4 tâches réussies en 2 min 20, lot publié, visible dans l'exporteur et l'application |
| Pipeline, `batch_id` inexistant | échec après 2 reprises (10 min), `PipelineEnEchec` en firing 19 s plus tard |
| Kafka | consommateur arrêté : retard de 900 ; relancé : retour à 0 en 9 s, sans doublon |
| `timed.py` | durées visibles ; traitement en échec → `ScoringEnEchec` en firing |
| Profil complet, `models` compris (T32) | code 0 en 91 s, 16 services, modèle copié depuis l'Ollama local ; Copilot et Retention Agent lancés sur le vrai Telco : [résultats](recette/resultats.md#rejeu-sur-le-vrai-jeu-telco-telco-r2) |

## Limites

- Profil à deux machines (`split-main.env` + `split-llm.env`) : configuration validée, jamais lancé.
- Modèle déjà présent dans un Ollama local : le copier évite le téléchargement (voir « Modèle Ollama » plus haut). Le premier téléchargement par `ollama-init` n'a jamais été mené au bout ici.
- Ollama tourne sans GPU. L'image `0.40.19` traite le texte trois fois plus vite que `0.5.7` sur la même machine (72 contre 24 jetons/s), mais elle est plus lourde (8,6 Go contre 4,9 Go sur disque).
- Port 11434 déjà pris par un Ollama local : mettre `OLLAMA_BIND=127.0.0.2` dans `.env`. Vérifié : les conteneurs s'appellent entre eux par `ollama:11434`.
- Copilot : sur 30 questions Telco, 19 réponses justes, 7 échecs déclarés, 4 questions à refuser sans résultat affiché et aucune réponse fausse ([bancs](recette/resultats.md#copilot-après-correction-de-a28-11)). Compter 20 à 90 s par question sans GPU. Relire la requête SQL affichée. Les panneaux Grafana « Agents » et « Rejets Kafka », vides en T27, affichent des données.
- Registre T25 : seul l'état `non_configure` a été vu sur de vrais rapports ; `verifie` n'est couvert que par un test.
- Pas d'envoi de notifications : les alertes se lisent dans Prometheus et Grafana.
- `ci_monitor` peut lire plus de tables que nécessaire : tous les schémas `publish`, `ingestion`, `events` et `agents`, dont `agents.copilot_requests` et `events.customer_events`.
- PostgreSQL et Kafka sont sondés par simple connexion TCP : figés mais joignables, ils restent à 1 dans `ci_service_up`, et c'est `CollecteIncomplete` qui les signale après 5 min.
- `consumer` n'a pas de healthcheck : un arrêt juste après le démarrage peut échapper à `--wait`.
- Avant la première publication, les réponses 503 « indisponible » comptent comme erreurs et peuvent déclencher `ErreursApi`.
- Sous WSL, après un gros import, l'ouverture d'une session peut échouer (`0x8007274c`) alors que les services tournent : attendre et réessayer plutôt que redémarrer ([détail](recette/resultats.md#sessions-wsl-refusées)).
- Déploiement local de démonstration : HTTP, Keycloak en `start-dev`, pas de haute disponibilité, pas de sauvegarde automatique, procédure manuelle dans [infra/recette/README.md](recette/README.md).
- Les entraînements et scorings se lancent sur la machine, pas dans un conteneur.
- Versions d'images fixées par étiquette, pas par empreinte.
