# T28 — Procès-verbal de recette

Périmètre applicatif : base `d009718` (T25 et T26 intégrées), avec les
corrections T28. Candidat de déploiement contrôlé séparément : `14eaa7c`
([T27, PR #61](https://github.com/pfa-customer-intelligence/customer-intelligence-core/pull/61)).
Essais isolés sous Windows/WSL 2, Python 3.12, PostgreSQL 18.7 local et
jeux synthétiques. Le candidat Compose vise PostgreSQL 16.4.

## Scénarios et preuves

| Domaine | Résultat observé |
| --- | --- |
| Droits | Suite API exécutée avec JWT de test et JWKS simulé. Vérifications de rôle, source, audience, expiration et export. Le précontrôle CORS d'export accepte l'origine autorisée et refuse une origine tierce. |
| Budgets | T22 sur PostgreSQL : validations concurrentes du même dossier et de dossiers distincts, rejet du dépassement. T23 vérifie aussi le plafond de campagne. |
| Doublons | T06 avec PostgreSQL : 27/27 tests réussis, notamment réimport, renommage du lot, concurrence et rollback du chargement. T22/T24 : tickets uniques et clés d'idempotence testées avec concurrence PostgreSQL. |
| Rejeu Kafka | T07 : 36/36 tests réussis avec PostgreSQL et un broker Kafka 3.9.0 en mode KRaft. Le rejeu, la remise en double, l'arrêt et la reprise des producteurs et consommateurs, ainsi que la réparation de rejets, passent sur le broker isolé. |
| Erreurs et reprise | Une panne JWKS simulée donne `503 auth_service_unavailable`, puis la même API retrouve `200` après rétablissement. T21/T22 vérifient la reprise des runs et tickets après interruption. |
| Modèles | Les scénarios T25 de promotion, incompatibilité et rollback passent. La copie en ligne SQLite du registre de test restitue le même contenu SQL et passe `PRAGMA integrity_check`. |
| Supervision | T26 : 48 tests réussis, dont déclenchement de dérive et préservation de la dernière publication valide. Candidat T27 : 4 configurations valides avec Compose 2.40.3, 7 tests de supervision et 1 test d'exposition des métriques réussis. |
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
base a conservé les agrégats et les droits. Durées des commandes sur ce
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
| A28-04 | Bloquante pour la recette finale | T27 est encore en revue. Le compte de test ne peut pas accéder au socket Docker local. | Rejouer le parcours intégré du dossier sur le déploiement final T27, avec Keycloak réel, publication Airflow, supervision en service et restauration coordonnée. |

La charge multi-utilisateur et les durées sur données représentatives,
la restauration des bases Keycloak/Airflow et des artefacts MLflow, ainsi
que le temps de reprise de la pile complète restent à mesurer sur T27.
