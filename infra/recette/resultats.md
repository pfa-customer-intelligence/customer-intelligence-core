# T28 — Procès-verbal de recette

Version testée : `main` au commit `be1618a` (T27 et T31 compris), avec les corrections
T28 de cette branche. Recette exécutée le 30/12/2026, heures en UTC.

Environnement : Ubuntu 24.04 sous WSL 2, 16 processeurs logiques, 7,6 Go de mémoire,
Docker 29.1.3, Compose 2.40.3, PostgreSQL 16.4, clients PostgreSQL 16.16. Projet Compose
dédié `t28-recette`, profils `data`, `app`, `pipeline`, `monitoring` (sans `models`).
PostgreSQL publié sur le port 5433, le 5432 étant occupé sur la machine.

Données : vrai jeu Telco de T01 (origine `synthetic`), 7 043 clients et 45 colonnes (SHA-256 du Parquet
`776cac3c…8d14e`), déposé dans MinIO puis publié par le DAG Airflow en 47 s. Événements
Kafka : opérations bancaires synthétiques.

## Tests automatiques

| Suite | Réussis | Ignorés | Échoués |
| --- | ---: | ---: | ---: |
| Backend, avec PostgreSQL | 396 | 2 (Ollama réel) | 0 |
| Ingestion, avec PostgreSQL | 27 | 0 | 0 |
| Kafka, avec PostgreSQL et broker 3.9.0 | 36 | 0 | 0 |
| Supervision | 15 | 0 | 0 |
| Evidently | 48 | 0 | 0 |

Build du front réussi (Vite 5.4.21, 74 modules), règles Prometheus validées par
`promtool`, 4 profils Compose valides. Avec l'ancienne version du script de restauration,
13 des 17 tests de `test_t28.py` échouent, dont la connexion de `ci_app` à la base
restaurée (`permission denied for database`).

## Recette sur le déploiement T27

Comptes Keycloak : un `analyst` et un `manager` (`source:telco`), un `admin` (`*`).
Connexion par le parcours normal (code et PKCE), sans modifier le client.

### a. Droits — passé

| Heure | Requête | HTTP | Effet observé |
| --- | --- | ---: | --- |
| 16:36:24 | analyst, `GET /customers?source=telco` | 200 | 7 043 clients au total, source `telco` seule |
| 16:36:24 | analyst, `GET /customers?source=bank`, puis `kkbox` | 403 | `forbidden_scope`, aucune donnée |
| 16:36:24 | analyst, `GET /dashboard?source=bank` | 403 | `forbidden_scope`, aucune donnée |
| 16:36:24 | sans jeton, `GET /customers?source=telco` | 401 | `missing_token` |
| 16:36:25 | analyst, `POST /retention/proposals/{id}/decision` | 403 | `forbidden_role`, 0 décision en base |
| 16:36:27 | manager, même requête | 200 | décision créée, un ticket |

### b. Budget — passé

Six propositions simulées de coût 5, insérées comme dans `test_t22.py` avec un LLM
scripté, leur création normale exigeant Ollama.

| Heure | Engagé avant | Plafond | Deux validations simultanées | Engagé après |
| --- | ---: | ---: | --- | ---: |
| 16:37:22 | 5 | 14 | 200 et 409 `budget_exceeded` | 10 |
| 16:37:23 | 10 | 19 | 200 et 409 `budget_exceeded` | 15 |

En base : 15 engagés, 3 décisions, 3 tickets.

### c. Doublons — passé

| Heure | Opération | Résultat |
| --- | --- | --- |
| 16:35:37 | DAG relancé sur `telco-r1` | succès, import `skipped_duplicate` ; 1 publication et 7 043 lignes, comme avant |
| 16:36:28 | validation rejouée | 200 `replayed`, 1 seul ticket |
| 16:36:30 | même export, même `Idempotency-Key` | 201 puis 200, 1 export et 1 événement d'audit |
| 16:36:30 | autre format, même clé | 409 `idempotency_conflict` |

### d. CORS — passé

Export lancé dans Chromium depuis l'écran « Alertes et exports », puis téléchargé
(7 044 lignes avec l'en-tête), sans erreur de console.

| Heure | Front sur `localhost:5173` | Résultat |
| --- | --- | --- |
| 16:37:37 | image T27 : nginx relaie `/api`, même origine, donc aucun précontrôle CORS | `POST /exports` 201 |
| 16:40:35 | même front construit avec `VITE_API_BASE_URL=http://localhost:8000/api/v1` | précontrôle 200 avec `Idempotency-Key` autorisé, `POST /exports` 201 |

### e. Performance — passé

16:34, `infra.recette.latency`, 7 043 clients, 14 conteneurs actifs (environ 3,4 Go).
Un seul client, 3 chauffes puis 30 requêtes par route, toutes en 200.

| Route | p50 (ms) | p95 (ms) | max (ms) |
| --- | ---: | ---: | ---: |
| Santé | 4,39 | 5,79 | 6,23 |
| Clients Telco, page de 25 | 46,83 | 51,81 | 58,19 |
| Tableau de bord Telco | 115,37 | 143,97 | 154,17 |

### f. Pannes — passé après correction A28-07

`docker stop` puis `docker start`, un service à la fois. « Métrique » : délai avant
`ci_service_up` = 0. « Alerte » : délai avant `ServiceIndisponible` active. « Retour » :
délai entre la relance et la disparition de l'alerte.

| Service | Arrêt | Métrique | Alerte | Retour | Perte ou doublon |
| --- | --- | ---: | ---: | ---: | --- |
| api | 16:38:16 | 11 s | 104 s | 30 s | Export injoignable pendant l'arrêt ; rejoué avec la même clé : 200, aucun export en plus |
| consumer | 16:43:35 | 13 s | 89 s | 18 s | 1 800 événements produits pendant l'arrêt, dont 900 déjà connus : 900 puis 1 800 en base, tous distincts, inchangés après réémission |
| minio | 16:47:26 | 8 s | 85 s | 31 s | Dépôt en échec, puis réussi deux fois : un seul objet |
| postgres | 16:49:41 | 17 s | 108 s | 17 s | 503 `app_unavailable` et `gold_unavailable` ; même clé après retour : 201 puis 200, un seul export ; autres effectifs inchangés |

Pendant l'arrêt de l'API, `CibleSupervisionAbsente` est restée en attente. Pendant celui
de PostgreSQL, conteneur arrêté et non figé, `ci_service_up` passe bien à 0 ; les sections
`database` et `kafka` de l'exporteur aussi, et `CollecteIncomplete` était en attente à la
relance. `ServiceIndisponible` s'est aussi déclenchée pour `airflow`, sans se lever :
c'est l'anomalie A28-07. Le consommateur a été relancé par Docker et a traité 300 nouveaux
événements sans doublon.

Correction A28-07 vérifiée à 17:04 : PostgreSQL arrêté 15 s, conteneur Airflow relancé
automatiquement, ordonnanceur sain 29 s après le retour de la base, puis DAG réussi à 17:06.

### g. Lot invalide — passé

Lot `telco-invalide`, sans la colonne obligatoire `Age`. Import refusé (« colonne
obligatoire absente : Age »), DAG en échec à 16:46:35 après deux reprises, étapes suivantes
non exécutées, alerte `PipelineEnEchec` active. `telco-r1` reste le dernier lot publié,
avec 7 043 lignes.

### h. Sauvegarde et restauration coordonnées — passé

Écritures en pause : api, consumer, airflow et keycloak arrêtés. Point de sauvegarde
retrouvé : 16:52:32, lot `telco-r1` publié à 16:33:59, progression Kafka 2000, 2125 et 3375.
**Temps total, de la pause à l'application restaurée vérifiée : 95 s**, sauvegarde comprise.

| Base PostgreSQL | Archive | Sauvegarde | Restauration | Objets comparés | Empreinte identique avant/après |
| --- | ---: | ---: | ---: | ---: | --- |
| customer_intelligence | 796 874 octets | 0,48 s | 2,04 s | 119 | `729c9b6e…cf3b4` |
| keycloak | 214 936 octets | 0,46 s | 3,06 s | 181 | `5df024c4…88889` |
| airflow | 134 081 octets | 0,26 s | 1,70 s | 155 | `26141dc5…60025` |

| Élément restauré | Vérification |
| --- | --- |
| MinIO, second serveur isolé | `bronze` 1 objet, `silver` 2 objets : clés, SHA-256 et métadonnées identiques |
| MLflow | Registre de démonstration formé de deux entraînements T12. Contenu SQL identique, `integrity_check` = `ok`, champion v2, version précédente v1, 6 artefacts identiques, empreinte des modèles conforme à `model_sha256` |
| Keycloak sur sa base restaurée | connexion de l'`analyst` réussie |
| Seconde API (port 8001) | `/auth/me` 200 ; 7 043 clients Telco lus ; source `bank` 403 ; export 201, écrit seulement dans la base restaurée (6 contre 5) ; registre 200 avec champion v2 |

## Essais locaux antérieurs

Exécutés avant l'intégration de T27, sur la base `d009718`, sous Windows/WSL 2 avec
PostgreSQL 18.7 local et de petits jeux synthétiques. Ils ne portent pas sur le déploiement.

| Domaine | Résultat observé |
| --- | --- |
| Droits | Suite API exécutée avec JWT de test et JWKS simulé. Vérifications de rôle, source, audience, expiration et export. Le précontrôle CORS d'export accepte l'origine autorisée et refuse une origine tierce. |
| Budgets | T22 sur PostgreSQL : validations concurrentes du même dossier et de dossiers distincts, rejet du dépassement. T23 vérifie aussi le plafond de campagne. |
| Doublons | T06 avec PostgreSQL : 27/27 tests réussis, notamment réimport, renommage du lot, concurrence et rollback du chargement. T22/T24 : tickets uniques et clés d'idempotence testées avec concurrence PostgreSQL. |
| Rejeu Kafka | T07 : 36/36 tests réussis avec PostgreSQL et un broker Kafka 3.9.0 en mode KRaft. Le rejeu, la remise en double, l'arrêt et la reprise des producteurs et consommateurs, ainsi que la réparation de rejets, passent sur le broker isolé. |
| Erreurs et reprise | Une panne JWKS simulée donne `503 auth_service_unavailable`, puis la même API retrouve `200` après rétablissement. T21/T22 vérifient la reprise des runs et tickets après interruption. |
| Modèles | Les scénarios T25 de promotion, incompatibilité et rollback passent. La copie en ligne SQLite du registre de test restitue le même contenu SQL et passe `PRAGMA integrity_check`. |
| Supervision | T26 : 48 tests réussis, dont déclenchement de dérive et préservation de la dernière publication valide. |
| Construction | Vite 5.4.21 : build du frontend réussi, 61 modules transformés. |

Suite backend avec PostgreSQL et le compte de test du Copilot : **381
réussis, 2 ignorés** (deux scénarios Ollama réel). Les résultats de
latence ci-dessous utilisent FastAPI TestClient et DuckDB avec le lot
Telco synthétique de T17. Trois chauffes puis 30 requêtes séquentielles
par route. Ces mesures donnent un point de comparaison local.

| Route | HTTP réussis | p50 (ms) | p95 (ms) | max (ms) |
| --- | ---: | ---: | ---: | ---: |
| Santé | 30/30 | 1,08 | 1,26 | 1,50 |
| Clients Telco, page de 25 | 30/30 | 20,99 | 23,19 | 24,04 |
| Tableau de bord Telco | 30/30 | 46,23 | 91,91 | 113,76 |

### Sauvegarde PostgreSQL

Exercice sur une base réservée, alimentée par les schémas T06, T09 et
les modules applicatifs avec un lot publié, un run synthétique, une
décision avec engagement et son ticket. La restauration dans une nouvelle
base a conservé les agrégats et les droits des tables, seuls contrôlés alors. Durées des commandes sur ce
petit volume : 48 ms pour le dump et 65 ms pour la création/restauration.
Après un arrêt contrôlé de PostgreSQL, l'indisponibilité a été constatée.
Le redémarrage a permis de vérifier la même empreinte sur la base restaurée.

| Vérification | Preuve |
| --- | --- |
| Taille du dump | 68 044 octets |
| SHA-256 du dump | `de74bd7ebd9a00565cea58ea641efad35236b5fd9b58545e6509ccc5b91ce63c` |
| SHA-256 des contrôles avant/après | `fee4fe2ca75c118969b7d5badeb1f1322a76f33c253a4b6e46f8699fabb28615` |
| Contrôle métier dans la base restaurée | 1 publication, 1 décision, 1 ticket et 5 unités engagées |
| Contrôle des droits dans la base restaurée | Rôle de lecture de recette : `SELECT` autorisé, `INSERT` refusé sur la table de publication |

### Sauvegarde MinIO

Deux serveurs locaux indépendants, compilés à partir du tag MinIO
`RELEASE.2025-10-15T17-29-55Z` du Dockerfile, avec `mc` du tag
`RELEASE.2025-08-13T08-35-41Z`. Pour chaque bucket, la copie sur disque
puis la restauration vers le serveur vierge ont conservé l'unique objet
synthétique et son SHA-256.

| Bucket | Objets restaurés | SHA-256 comparé à l'original |
| --- | ---: | --- |
| bronze | 1 | `531c37d5445853407d4d32c4ecba71b3f88579720a728324350cb66b8e8ea2fa` |
| silver | 1 | `104ebbff7ceafcbd3cbdfaca58ed8b374e992aaca36c09be7fbf7596dc43cd2f` |

## Bilan des anomalies

| ID | Gravité | Observation | Correction ou condition de clôture |
| --- | --- | --- | --- |
| A28-01 | Majeure | Le précontrôle CORS refusait `Idempotency-Key` pour le frontend servi sur une origine autorisée distincte de l'API. | En-tête ajouté à la liste autorisée. Deux tests contrôlent les origines permise et interdite. |
| A28-02 | Majeure | Sous Windows, deux rejets Parquet laissaient le fichier ouvert. L'échec de nettoyage masquait l'anomalie d'ingestion et gênait la reprise. | Lecteurs fermés sur tous les chemins. Les deux scénarios et la totalité de T06 passent après correction. |
| A28-03 | Mineure | Le test de résolution d'URI MLflow imposait les séparateurs POSIX sous Windows. | Comparaison de chemins natifs. Le test T25 et la suite backend passent. |
| A28-04 | Bloquante pour la recette finale | La recette n'avait pas été exécutée sur le déploiement T27. | **Close.** Scénarios a à h passés sur le déploiement T27. |
| A28-05 | Majeure | Droits de la base perdus à la restauration : `ci_app` n'avait plus `CREATE` et l'application échouait avec `permission denied for database`, alors que le script affichait `matched: true`. | **Corrigée.** Propriétaire, droits et réglages de la base reportés et comparés. Tests automatiques et API lancée sur la base restaurée. |
| A28-06 | Majeure | Contrôle incomplet : vider des tables `staging` ou `gold` ne changeait pas l'empreinte. | **Corrigée.** Tous les schémas non système sont comparés, objet par objet, et les écarts sont nommés. Tests automatiques. |
| A28-07 | Majeure | Après une coupure de PostgreSQL, l'ordonnanceur Airflow s'arrêtait sans être relancé et le conteneur restait `healthy` : plus aucun lot traité sans redémarrage manuel. Un fichier PID résiduel pouvait aussi bloquer le serveur web au redémarrage. | **Corrigée.** `infra/scripts/airflow-standalone.sh` sort en erreur, Docker relance le conteneur. Panne rejouée et test automatique. |
| A28-08 | Mineure | La copie MinIO par un dossier local perdait les métadonnées de provenance des objets. | **Procédure corrigée** : copie directe entre les deux serveurs. |

## Limites

- Ollama n'a pas été testé en conteneur, donc ni le Copilot ni les agents : les propositions
  de la recette viennent d'un LLM scripté.
- La charge multi-utilisateur n'est pas mesurée.
- PostgreSQL est restauré sur le même serveur, dans de nouvelles bases. La recréation d'un
  serveur vierge n'a pas été exercée.
- La base Airflow est restaurée et comparée, mais Airflow n'a pas été démarré dessus.
- La perte du broker Kafka et la remise à zéro de ses positions ne sont pas testées.
- Le registre T14 n'était pas disponible sur la machine : le registre restauré est une démonstration.
- Un PostgreSQL ou un Kafka figé, joignable mais bloqué, n'a pas été testé.
