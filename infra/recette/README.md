# T28 — Recette et essais de robustesse

Exécuter sur un environnement jetable. Les tests PostgreSQL créent ou vident des
bases, suivant la suite. Les journaux, archives, clés et données restent hors du
dépôt. Le [procès-verbal](resultats.md) indique ce qui a réellement été exécuté.

## Tests automatiques

Python 3.12, depuis la racine. Trois environnements séparés, car les versions
exigées par le backend, les pipelines et Evidently sont incompatibles entre elles.

```bash
# Environnement 1 : pip install -r app/backend/requirements.txt
(cd app/backend && python -m pytest -q -ra)
# Environnement 2 : pip install -r pipelines/ingestion/requirements.txt -r pipelines/kafka/requirements.txt \
#                               -r infra/supervision/requirements.txt pytest
python -m pytest -q -ra pipelines/ingestion/test_ingest.py
python -m pytest -q -ra pipelines/kafka/test_kafka.py
python -m pytest -q -ra infra/supervision
# Environnement 3 : pip install -r infra/monitoring/requirements.txt pytest
python -m pytest -q -ra infra/monitoring
# Frontend
(cd app/frontend && npm ci && npm run build)
```

Sans ces variables, les tests concernés sont ignorés (`-ra` les liste) :

| Variable | Valeur |
| --- | --- |
| `TEST_APP_DATABASE_URL`, `TEST_COPILOT_ADMIN_URL`, `PFA_TEST_DSN` | trois bases jetables distinctes |
| `T06_POSTGRES_ADMIN_DSN` | compte autorisé à créer des bases |
| `T28_POSTGRES_ADMIN_URL` | super-utilisateur d'un serveur jetable, sans les rôles de T27 (le test les crée puis les supprime) ; `psql` et `pg_dump` requis |
| `T07_KAFKA_INTEGRATION=1`, `KAFKA_BOOTSTRAP_SERVERS` | broker Kafka de test |

## Recette sur le déploiement T27

Projet Compose dédié, avec ses propres volumes. `recette.env`, hors dépôt, contient :

```
COMPOSE_PROFILES=data,app,pipeline,monitoring
SUPERVISION_TARGETS=postgres,minio,kafka,keycloak,api,web,airflow,consumer
POSTGRES_PORT=5433
```

```bash
sh infra/scripts/init-env.sh
dc() { docker compose -p t28-recette --env-file .env --env-file recette.env "$@"; }
dc up -d --build --wait
```

Comptes : attributs non gérés activés, puis un `analyst` et un `manager`
(`source:telco`) et un `admin`, voir [infra/README.md](../README.md).

Lot Telco (`MINIO_ENDPOINT=http://127.0.0.1:9000` et comptes du `.env`) :

```bash
# Vrai fichier T01 seulement : 7 043 clients, 45 colonnes, 1 869 départs, aucun `SYNTH`.
python -c "import pandas as pd; from models.survival.dataset import verify_real_telco; verify_real_telco(pd.read_parquet('telco_clean.parquet'))"
python storage/transfer.py put silver telco telco-r2 synthetic data telco_clean.parquet
dc exec airflow airflow dags unpause customer_intelligence_pipeline
dc exec airflow airflow dags trigger customer_intelligence_pipeline --conf '{"source":"telco","batch_id":"telco-r2"}'
```

| Scénario | Attendu |
| --- | --- |
| a. Droits | Telco autorisé à l'analyste, autre source refusée sans donnée, validation réservée au manager, requête sans jeton refusée. |
| b. Budget | Deux validations concurrentes qui dépassent ensemble le plafond : une seule passe, budget engagé exact. |
| c. Doublons | Lot rejoué sans ligne en plus ; même clé d'export, un seul export ; autre requête avec la même clé, `409` ; validation rejouée, un seul ticket. |
| d. CORS | Export réussi depuis le front, servi par nginx puis configuré avec `VITE_API_BASE_URL=http://localhost:8000/api/v1`. |
| e. Performance | p50, p95 et maximum par route, avec volume et ressources. |
| f. Pannes | `docker stop` puis `docker start` de api, consumer, minio et postgres, un par un : alerte, délais, ni perte ni doublon. |
| g. Lot invalide | DAG en échec, dernier lot publié inchangé. |
| h. Restauration | Procédure ci-dessous. |

Performance, avec un jeton d'analyste Telco dans `T28_BEARER_TOKEN` : trois
requêtes de chauffe puis 30 mesures séquentielles par route.

```bash
python -m infra.recette.latency http://127.0.0.1:8000 --requests 30
```

## Sauvegarde et restauration

1. **Pause des écritures**, puis relever l'heure, le dernier lot publié et
   `events.consumer_offsets` : c'est le point de sauvegarde.

   ```bash
   dc stop api consumer airflow keycloak
   ```

2. **PostgreSQL.** Pour chaque base, le script sauvegarde, restaure dans une
   nouvelle base `t28_restore_…` du même serveur et compare. `PGHOST`, `PGPORT`,
   `PGUSER` et `PGPASSFILE` désignent le serveur ; le compte est super-utilisateur.

   ```bash
   for base in customer_intelligence keycloak airflow; do
     python -m infra.recette.postgres_roundtrip "$base"
   done
   ```

   `pg_dump` ne reprend pas ce qui est posé sur la base elle-même : le script
   reporte donc son propriétaire, ses droits (dont ceux retirés à `PUBLIC`) et ses
   réglages. [restore_check.sql](restore_check.sql) compare ensuite, dans tous les
   schémas non système, le contenu des tables, les vues, les séquences, les
   propriétaires, les droits et les budgets engagés. Seule l'empreinte est publiée ;
   en cas d'écart, le script échoue et nomme les objets différents. L'archive reste
   dans un dossier temporaire, à supprimer. Sur un autre serveur, créer d'abord les
   rôles (`infra/postgres/init-roles.sh`) : ils ne sont pas dans l'archive.

3. **MinIO.** Copier directement vers un second serveur, puis comparer clés,
   nombres et SHA-256. Une copie par un dossier local perd les métadonnées de
   provenance. Les comptes et politiques se recréent avec `minio-init`.

   ```bash
   for bucket in bronze silver; do
     mc mb "t28-restore/$bucket"
     mc mirror "t28-source/$bucket" "t28-restore/$bucket"
   done
   ```

4. **MLflow.** Copier `tracking.db` avec l'API de sauvegarde SQLite et le dossier
   `artifacts` vers un nouveau volume monté sur `/data/mlflow`, puis vérifier
   `PRAGMA integrity_check`, le champion, la version précédente et les artefacts.

5. **Reprise.** Redémarrer Keycloak avec `KC_DB_URL` sur sa base restaurée, et une
   seconde API (autre port) avec `GOLD_DATABASE_URL`, `APP_DATABASE_URL` et
   `MLFLOW_TRACKING_URI` sur les copies. Vérifier une connexion, une lecture Gold,
   un refus hors périmètre, un export et le registre. Relever le temps total.
