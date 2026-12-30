# T28 — Recette et essais de robustesse

Exécuter sur un environnement jetable et un lot synthétique publié. Les tests
PostgreSQL créent ou vident des tables et des bases de test, suivant la suite.
Utiliser des bases réservées à la recette pour chaque variable de connexion.
Les journaux, archives, clés et données restent hors du dépôt. Le
[procès-verbal](resultats.md) identifie la version et le niveau d'intégration
effectivement vérifiés.

## Rejouer les scénarios applicatifs

Depuis la racine, avec Python 3.12 et un environnement activé :

```bash
python -m pip install -r app/backend/requirements.txt
(cd app/backend && python -m pytest -q -ra)
python -m pip install -r pipelines/ingestion/requirements.txt -r pipelines/kafka/requirements.txt
python -m pytest -q -ra pipelines/ingestion/test_ingest.py pipelines/kafka/test_kafka.py
(cd app/frontend && npm ci && npm run build)
```

Sur PostgreSQL, renseigner `TEST_APP_DATABASE_URL` et `TEST_COPILOT_ADMIN_URL`
(deux bases jetables), `T06_POSTGRES_ADMIN_DSN` (compte d'un cluster jetable
autorisé à créer des bases) et `PFA_TEST_DSN` (base jetable distincte).
Lire le bilan `-ra` pour identifier les scénarios ignorés. Avec le broker
de recette, renseigner aussi `T07_KAFKA_INTEGRATION=1` et
`KAFKA_BOOTSTRAP_SERVERS`. Les exemples T25 utilisent une base de suivi
SQLite synthétique. Pour Evidently, installer
`infra/monitoring/requirements.txt` dans un environnement séparé et lancer
`python -m pytest -q -ra infra/monitoring`.

## Recette sur le déploiement T27

Sur le commit final de [T27](https://github.com/pfa-customer-intelligence/customer-intelligence-core/pull/61),
utiliser les profils et le parcours du guide T27. Consigner les versions, le profil,
la machine, les volumes de données et l'heure de chaque observation.

| Scénario | Attendu et preuve à relever |
| --- | --- |
| Droits | Se connecter via Keycloak comme analyste Telco puis comme manager. Vérifier un accès Telco autorisé, un accès hors périmètre refusé et une validation interdite à l'analyste. Relever les codes et l'absence de données de l'autre source. |
| Budgets | Configurer un plafond, soumettre deux validations concurrentes qui le dépasseraient ensemble, vérifier budget engagé et décisions. |
| Doublons | Rejouer un lot et une exportation avec la même clé. Comparer le nombre de lignes, de publications, de tickets et d'événements d'audit. Une requête d'export différente avec la même clé doit répondre `409`. |
| Performance | Publier un lot Telco représentatif, relever p50, p95 et maximum avec la commande ci-dessous. Consigner le volume et les ressources. |
| Panne et reprise | Arrêter puis relancer l'API, MinIO et le consommateur un par un sur le projet Compose de recette. Observer l'alerte T27 puis son retour à l'état normal. Rejouer l'opération interrompue et comparer les effets métier avant et après. Vérifier qu'un lot invalide ne remplace pas le dernier lot publié. |
| Restauration | Exécuter le parcours ci-dessous sur une cible de restauration séparée. Tester ensuite la lecture Gold, les droits et un accès au registre T25 via l'application restaurée. |

Pour la mesure HTTP, placer un jeton d'analyste Telco de recette dans
`T28_BEARER_TOKEN` et le retirer ensuite. Utiliser l'adresse de la pile de
recette et un lot Telco non vide. Le script fait trois requêtes de chauffe
par route, puis 30 mesures séquentielles par défaut. Le p95 est le rang
`ceil(0,95 × n)`. Les corps et le jeton ne figurent pas dans le bilan.

```bash
python -m infra.recette.latency http://127.0.0.1:8000 --requests 30
```

## Sauvegarde et restauration

1. Mettre les écritures en pause pour obtenir un point cohérent entre PostgreSQL,
   les objets MinIO et les modèles. Relever les derniers lots publiés et la
   progression du consommateur, puis consigner l'heure du point de sauvegarde.
2. Sur le serveur PostgreSQL de recette, configurer `PGHOST`, `PGPORT` et
   `PGUSER`. Utiliser des outils clients compatibles avec le serveur et un
   rôle de recette autorisé à lire et restaurer les objets. Utiliser `PGPASSFILE`
   si nécessaire. L'exercice crée une nouvelle base `t28_restore_…` sur ce
   serveur, préserve les propriétaires et droits des objets, et laisse son
   archive dans un répertoire temporaire. Relever le SHA-256, les durées et
   le contrôle des agrégats.

   ```bash
   python -m infra.recette.postgres_roundtrip customer_intelligence
   ```

   Le SQL livré compare les effectifs métier, les engagements et les droits.
   Pour un sinistre complet, préparer un serveur séparé avec les rôles et
   extensions requis, puis restaurer les archives avec `pg_restore`. Sauvegarder
   aussi les bases Keycloak et Airflow quand ces services sont utilisés, avec
   leurs vérifications propres. Les droits des objets sont inclus dans la
   sauvegarde, les rôles globaux se provisionnent séparément.
3. Pour les objets, configurer les alias `t28-source` et `t28-restore` sur
   deux MinIO distincts. Les buckets de destination sont créés par les commandes. Exporter
   les buckets `bronze` et `silver` dans un dossier neuf hors dépôt, puis
   les recopier vers la cible. Comparer le nombre d'objets, les clés et le
   SHA-256 de leur contenu. Reprovisionner les comptes et politiques depuis
   la configuration. Ce parcours couvre la version courante des objets.

   ```bash
   case_dir=$(mktemp -d)
   for bucket in bronze silver; do
     mkdir "$case_dir/$bucket"
     mc mirror "t28-source/$bucket" "$case_dir/$bucket"
     mc mb "t28-restore/$bucket"
     mc mirror "$case_dir/$bucket" "t28-restore/$bucket"
   done
   ```

4. Sauvegarder le registre SQLite MLflow avec l'API de sauvegarde SQLite
   (`sqlite3 tracking.db ".backup <copie>"`) et copier les artefacts
   référencés. Ouvrir une copie restaurée, exécuter `PRAGMA integrity_check`,
   puis vérifier le champion, sa version précédente et l'accès aux artefacts.
5. Pour Kafka, enregistrer la progression stockée et garantir la disponibilité
   de l'historique à rejouer. Rejouer sur la pile isolée et vérifier unicité et
   complétude. La reprise avec un broker recréé et des offsets réinitialisés
   nécessite un exercice séparé. Consigner le temps total de reprise
   et le point de sauvegarde réellement retrouvé.
