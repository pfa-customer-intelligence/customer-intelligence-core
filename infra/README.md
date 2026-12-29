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

`minio-init` et `ollama-init` s'arrêtent normalement avec le code 0 (si `--wait` signale leur sortie, vérifier avec `ps -a`). Le premier build compile MinIO et prend plusieurs minutes. Si `.env` existait déjà, le mettre de côté avant `init-env.sh`, puis y reporter vos valeurs.

| Fichier de profil | Usage |
| --- | --- |
| `light.env` | ~8 Go : données, application, supervision (sans LLM ni pipeline) |
| `full.env` | ≥ 16 Go : tout |
| `split-main.env` + `split-llm.env` | Ollama sur une seconde machine (adapter les adresses) |

Les seuils de mémoire sont indicatifs : ils n'ont pas été mesurés.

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
4. `sh infra/scripts/enable-copilot.sh`, puis relancer `api` avec le même profil.
5. Panne : `docker compose stop minio` ; après environ 1 min 30, l'alerte `ServiceIndisponible` est « firing » dans Prometheus > Alerts. Relancer avec `start`.

## Ce qui est observable

| Besoin | Source |
| --- | --- |
| État des services | `ci_service_up` |
| Erreurs et latences API | `ci_api_requests_total`, `ci_api_request_duration_seconds` |
| Pipelines : échecs, durées | métriques StatsD d'Airflow |
| Lots, fraîcheur, agents, rejets | `exporter` (PostgreSQL, compte en lecture seule) |
| Retard Kafka | fin de partition − progression T07 stockée dans PostgreSQL |
| Scoring / entraînement | `timed.py` → Pushgateway (ci-dessous) |
| Qualité et dérive (T26) | rapports JSON lus par l'exporteur, tableau « Données et modèles » |

Les règles sont dans `prometheus/rules.yml` (composant, gravité, durée, action). Il n'y a pas d'envoi de notification (pas d'Alertmanager) : les alertes se lisent dans Prometheus et Grafana.

```bash
# Durée et échec d'un traitement lancé sur la machine
python -m infra.supervision.timed --name scoring-churn -- <commande de scoring>

# T26 : écrire les rapports dans un dossier hors dépôt, un sous-dossier par rapport,
# et mettre T26_OUTPUT_DIR=/chemin/absolu/t26 dans .env avant `up`
python -m infra.monitoring.cli ... --output-dir /chemin/absolu/t26/kkbox
```

**T25** : l'API lit le registre dans le volume `mlflow-data` (`/data/mlflow/tracking.db`). Copier une base existante avec `docker compose cp tracking.db api:/data/mlflow/tracking.db`, puis vérifier que ses artefacts sont accessibles.

## Arrêt et données

`docker compose --env-file .env --env-file infra/profiles/full.env down` conserve les volumes ; ajouter `-v` efface toutes les données. Les comptes PostgreSQL ne sont créés qu'à la première initialisation du volume : changer les mots de passe de `.env` ensuite ne les modifie pas.

## Vérifications

```bash
python -m pytest -q infra/supervision          # pip install -r infra/supervision/requirements.txt pytest
cd app/backend && python -m pytest -q
```

Exécuté le 29/12/2026 (Linux, sans Docker) :

- tests : 7 (supervision) et 373 réussis / 8 ignorés (backend) ;
- `docker compose config` valide pour les quatre profils (Compose 2.32.4) ; `promtool` valide la configuration et 11 règles ;
- PostgreSQL 16 local : script des rôles, schémas des modules et droits de lecture ;
- Prometheus 3.1.0 local : arrêt de l'API → `ServiceIndisponible` en « firing » (délai raccourci pour l'essai) ;
- statsd-exporter et Pushgateway locaux ; lecture de vrais rapports de la démo T26 ; build Vite du frontend.

## Limites

- **Non exécuté : aucun `docker build` ni `up`.** Les images, Keycloak, Kafka, Airflow, Grafana et les tableaux de bord restent à vérifier par le parcours ci-dessus.
- Le retard Kafka est testé avec un broker simulé.
- Déploiement local de démonstration : HTTP, Keycloak en `start-dev`, pas de haute disponibilité, pas de sauvegarde (T28).
- Les entraînements et scorings se lancent sur la machine, pas dans un conteneur.
- Versions d'images fixées par étiquette, pas par empreinte.
