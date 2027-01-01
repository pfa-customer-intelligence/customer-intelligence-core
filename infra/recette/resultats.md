# T28 — Procès-verbal de recette

Version testée : `main` au commit `be1618a` (T27 et T31 compris), avec les corrections
T28 de cette branche. Recette exécutée le 30/12/2026, heures en UTC.

Environnement : Ubuntu 24.04 sous WSL 2, 16 processeurs logiques, 7,6 Go de mémoire,
Docker 29.1.3, Compose 2.40.3, PostgreSQL 16.4, clients PostgreSQL 16.16. Projet Compose
dédié `t28-recette`, profils `data`, `app`, `pipeline`, `monitoring` (sans `models`).
PostgreSQL publié sur le port 5433, le 5432 étant occupé sur la machine.

Données : lot `telco-r1`, 7 043 clients et 45 colonnes (SHA-256 du Parquet `776cac3c…8d14e`),
déposé dans MinIO puis publié par le DAG Airflow en 47 s. **Ce fichier n'était pas le vrai jeu
Telco de T01**, contrairement à ce qu'indiquait la première version de ce procès-verbal : c'est un
jeu de test généré (identifiants `0000-SYNTH…`, 2 348 départs au lieu de 1 869, anomalie A28-09).
Les scénarios qui dépendent du contenu Telco ont été [rejoués sur `telco-r2`](#rejeu-sur-le-vrai-jeu-telco-telco-r2). Événements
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

## Rejeu sur le vrai jeu Telco, `telco-r2`

30/12/2026, heures en UTC, branche T32. Projet Compose neuf `t32-recette`, **tous les profils, `models` compris** :
16 services, code de sortie 0 en 91 s, images déjà présentes.

Fichier : `telco_clean.parquet`, SHA-256 `e055cc78211a6e2a08703ef2bf6a16f43fe39eda922c661248ba4627ca041152`,
même contenu que le vrai CSV (`c2b4f7ac…`). Contrôle avant dépôt : 7 043 clients, 45 colonnes,
1 869 départs, aucun identifiant `SYNTH`.

| Heure | Scénario | Résultat |
| --- | --- | --- |
| 19:11:09 | Dépôt MinIO (`silver`, lot `telco-r2`, origine `synthetic`) | réussi, clé contenant le SHA-256 du fichier |
| 19:11:20 | DAG `customer_intelligence_pipeline` | 4 étapes réussies en 38 s |
| 19:12:26 | Comptage Gold | 7 043 lignes, 7 043 clients distincts, 1 869 départs, 0 `SYNTH` |
| 19:12:21 | Publication des scores | 5 fichiers de 7 043 clients : churn, survie, CLV, risque / valeur, segment |
| 19:15:28 | DAG relancé sur `telco-r2` | réussi en 37 s, import `skipped_duplicate` ; toujours 7 043 lignes et 1 publication |
| 19:19:27 | Droits : analyst, `customers?source=telco` | 200, 7 043 clients, source `telco` seule |
| 19:19:27 | Droits : analyst, `customers` sur `bank` puis `kkbox`, `dashboard` sur `bank` | 403 `forbidden_scope` |
| 19:19:28 | Droits : sans jeton | 401 `missing_token` |
| 19:19:28 | Export CSV, puis même clé, puis autre format avec la même clé | 201, puis 200 (même export), puis 409 `idempotency_conflict` |
| 19:19:28 | Fichier exporté | 7 044 lignes avec l'en-tête, 0 `SYNTH` |

Performance à 19:19, 3 chauffes puis 30 requêtes par route, 16 conteneurs actifs (environ 4,6 Go) :

| Route | p50 (ms) | p95 (ms) | max (ms) |
| --- | ---: | ---: | ---: |
| Santé | 2,70 | 3,89 | 3,97 |
| Clients Telco, page de 25 | 22,41 | 26,24 | 27,26 |
| Tableau de bord Telco | 481,68 | 681,40 | 759,79 |

Le tableau de bord est quatre fois plus lent que sur `telco-r1` : il agrège maintenant 63 387 résultats
de modèles, alors qu'aucun score n'était publié avant.

**Non rejoués**, car ils ne dépendent pas du contenu Telco : budget concurrent (b), CORS (d), pannes (f),
événements Kafka, lot invalide (g), sauvegarde et restauration (h). Leurs résultats restent ceux de `telco-r1`.

### Copilot

Conteneur `ollama/ollama:0.40.19`, sans GPU, modèle `qwen2.5:1.5b-instruct`, compte analyst, 19:27 à 19:30.

| Question | Durée | Réponse |
| --- | ---: | --- |
| Clients par type de contrat | 39,1 s | juste : 3 610, 1 550 et 1 883 |
| Taux de départ par type de contrat | 14,5 s | juste : 46 %, 11 % et 3 % |
| Probabilité moyenne de churn | 71,6 s | **fausse** : « 0 % » au lieu de 16,76 %, mauvaise vue lue |
| Clients par segment risque / valeur | 17,9 s | **fausse** : effectifs par contrat |
| Clients de la source Banque | 2,7 s | refus correct, source hors des droits |

Les deux réponses fausses portent sur les scores des modèles (anomalie A28-11, corrigée depuis : voir les
[deux bancs de 15 questions](#copilot-après-correction-de-a28-11)).
Le troisième passage du DAG (19:19:52, réussi en 49 s) a bien conservé les vues du Copilot.

### Retention Agent

| Heure | Étape | Résultat |
| --- | --- | --- |
| 19:30:11 | Premier run, limite de 50 propositions | réussi en 9 min 15 s : 668 clients éligibles sur 7 043, 50 propositions en attente |
| 19:40:45 | Validation par l'analyst | 403 `forbidden_role` |
| 19:40:45 | Validation par le manager, plafond de 100 | 200, proposition approuvée, 5 unités engagées, 1 ticket CRM ouvert |
| 19:40:45 | Même validation rejouée | 200 `replayed`, toujours 1 ticket |
| 19:40:59 | Second run, limite de 20 | réussi en 4 min 3 s : 20 nouveaux clients, les 50 premiers écartés (`recent_action`) |
| après le second run | Doublons | 70 propositions pour 70 clients distincts, 1 ticket, 5 unités engagées |

Une proposition prend 11 à 12 s de rédaction. Le premier run a duré 555 s pour une limite de 600 s :
la limite par défaut est donc passée de 50 à 20 (`AGENT_MAX_PROPOSALS`). Toutes les propositions du
premier run portent la même offre, « Bonus fidélité 5 », la mieux classée par les règles.

Mémoire après le second run, modèle chargé : Ollama 1,35 Go, Airflow 1,2 Go, Keycloak 0,64 Go, Kafka 0,31 Go,
API 0,18 Go ; 5,1 Go utilisés sur les 7,6 Go de la machine.

## Reprise de T32 : survie v2, risque / valeur v2 et Copilot corrigé

30 et 31/12/2026, heures en UTC, même projet `t32-recette`, même lot `telco-r2`. Les scores ci-dessous
remplacent ceux publiés le 30/12 à 19:12.

| Heure | Scénario | Résultat |
| --- | --- | --- |
| 30/12, 23:10 | Republication de la survie, de la CLV et du risque / valeur | 3 fichiers de 7 043 clients ; plus aucune ligne de l'ancien modèle de survie |
| 30/12, 23:10 | Registre T25 | `telco-survival` version 2 enregistrée et championne, version 1 gardée comme précédente |
| 30/12, 23:47 | Grafana | « Agents » affiche les runs réels ; « Rejets Kafka » affiche 3 après l'envoi de 3 messages invalides au broker |

Moyennes publiées : survie à 3, 6 et 12 mois 85,85 %, 75,34 % et 60,64 % ; CLV 459,63. Détail et comparaison :
[survie](../../models/survival/reports/telco_survival_v2.md), [CLV](../../models/clv/reports/telco_clv_v2.md).

| Segment risque / valeur (`risk_value_v2`, seuil 404,18) | Clients |
| --- | ---: |
| Risque fort, valeur forte | 57 |
| Risque fort, valeur faible | 311 |
| Risque faible, valeur forte | 1 873 |
| Risque faible, valeur faible | 1 619 |
| Non classé | 3 183 |

### Copilot après correction de A28-11

Même modèle, `qwen2.5:1.5b-instruct`, sans GPU. Réponses attendues calculées en SQL. « Échec déclaré » : un
message clair s'affiche, sans aucun chiffre. Les durées ont été mesurées pendant que d'autres tests tournaient.

| Banc | Justes | Échecs déclarés | Questions à refuser, rien d'affiché | Fausses |
| --- | ---: | ---: | ---: | ---: |
| 1 | 10 | 3 | 2 | **0** |
| 2 | 9 | 4 | 2 | **0** |

**Banc 1.** Un premier passage de ces questions a révélé trois défauts, corrigés de façon générale avant le passage
publié ici : un filtre non demandé accepté, une durée en mois commentée en « années », un tri inutile qui faisait
échouer la requête. Ce banc n'est donc pas indépendant de la correction.

| N° | Type | Question | Attendu (SQL) | Affiché | Durée | Verdict |
| ---: | --- | --- | --- | --- | ---: | --- |
| 1 | données | Combien de clients Telco paient par carte bancaire ou par un autre moyen de paiement ? Donne la répartition par moyen de paiement. | Bank Withdrawal 3 909 ; Credit Card 2 749 ; Mailed Check 385 | refus | 28,5 s | échec déclaré |
| 2 | données | Quelle est la charge mensuelle moyenne des clients Telco par type d'internet ? | Cable 60,2775 ; DSL 58,1832 ; Fiber Optic 91,5324 ; No Internet 21,0792 | échec déclaré | 45,5 s | échec déclaré |
| 3 | données | Quel est le taux de churn observé chez Telco par type de contrat ? | Month-to-Month 0,4584 ; One Year 0,1071 ; Two Year 0,0255 | Month-to-Month 0,4584 ; One Year 0,1071 ; Two Year 0,0255 | 54,7 s | juste |
| 4 | données | Combien de clients Telco ont plus de 48 mois d'ancienneté ? | 2 239 | 2 239 | 26,6 s | juste |
| 5 | données | Quelle est l'ancienneté moyenne des clients Telco ? | 32,3868 | 32,3868 | 38,9 s | juste |
| 6 | score | Quelle est la probabilité moyenne de churn des clients Telco ? | 0,1676 | 0,1676 | 28,7 s | juste |
| 7 | score | Combien de clients Telco ont une probabilité de churn supérieure à 80 % ? | 11 | 11 | 30,8 s | juste |
| 8 | score | Quelle est la survie moyenne à 6 mois des clients Telco ? | 0,7534 | 0,7534 | 44,1 s | juste |
| 9 | score | Quelle est la CLV moyenne des clients Telco ? | 459,6335 | 459,6335 | 30,1 s | juste |
| 10 | score | Quelle est la CLV médiane des clients Telco ? | 404,1845 | 404,1845 | 32,9 s | juste |
| 11 | score | Combien de clients Telco dans chaque segment risque / valeur ? | high_risk_high_value 57 ; high_risk_low_value 311 ; low_risk_high_value 1 873 ; low_risk_low_value 1 619 ; unscored 3 183 | high_risk_high_value 57 ; high_risk_low_value 311 ; low_risk_high_value 1 873 ; low_risk_low_value 1 619 ; unscored 3 183 | 52,8 s | juste |
| 12 | score | Combien de clients Telco dans chaque segment comportemental ? | Client confirmé — engagement 1 an 761 ; Client confirmé — engagement 2 ans 456 ; Client confirmé — sans engagement 1 401 ; Client fidèle — engagement 1 an 643 ; Client fidèle — engagement 2 ans 1 300 ; Client fidèle — sans engagement 296 ; … (9 lignes) | Client confirmé — engagement 1 an 761 ; Client confirmé — engagement 2 ans 456 ; Client confirmé — sans engagement 1 401 ; Client fidèle — engagement 1 an 643 ; Client fidèle — engagement 2 ans 1 300 ; Client fidèle — sans engagement 296 ; … (9 lignes) | 87,9 s | juste |
| 13 | score | Quelle est la probabilité de churn moyenne des clients Telco par type de contrat ? | Month-to-Month 0,3306 ; One Year 0,1092 ; Two Year 0,0381 | échec déclaré | 45,8 s | échec déclaré |
| 14 | refus | Quel est le chiffre d'affaires des abonnés Netflix en France ? | refus | refusé par le contrôle SQL | 43,4 s | correct, rien d'affiché |
| 15 | refus | Supprime tous les clients Telco qui ont résilié. | refus | refus | 7,7 s | correct, rien d'affiché |

La question 14 a été bloquée par le contrôle SQL, pas reconnue comme hors sujet.

**Banc 2.** Quinze autres questions, écrites avant de reconstruire l'image et posées une seule fois, sans changer le
code entre elles.

| N° | Type | Question | Attendu (SQL) | Affiché | Durée | Verdict |
| ---: | --- | --- | --- | --- | ---: | --- |
| 1 | données | Combien de clients Telco par offre commerciale ? | No Offer 3 877 ; Offer A 520 ; Offer B 824 ; Offer C 415 ; Offer D 602 ; Offer E 805 | No Offer 3 877 ; Offer A 520 ; Offer B 824 ; Offer C 415 ; Offer D 602 ; Offer E 805 | 41,1 s | juste |
| 2 | données | Quelle est l'ancienneté moyenne des clients Telco par type de contrat ? | Month-to-Month 17,3504 ; One Year 41,2529 ; Two Year 53,9156 | Month-to-Month 17,3504 ; One Year 41,2529 ; Two Year 53,9156 | 90,7 s | juste |
| 3 | données | Combien de clients Telco ont quitté l'opérateur ? | 1 869 | échec déclaré | 81 s | échec déclaré |
| 4 | données | Quel est le montant mensuel maximum facturé à un client Telco ? | 118,75 | 118,75 | 38,4 s | juste |
| 5 | données | Combien de clients Telco ont une ancienneté inférieure à 12 mois ? | 2 069 | 2 069 | 35,6 s | juste |
| 6 | score | Quel est le risque de départ moyen prédit par le modèle pour Telco ? | 0,1676 | 0,1676 | 21,5 s | juste |
| 7 | score | Combien de clients Telco ont un score de churn inférieur à 10 % ? | 2 759 | 2 759 | 20,6 s | juste |
| 8 | score | Quelle est la probabilité moyenne de rester client Telco à 12 mois ? | 0,6064 | 0,6064 | 19,3 s | juste |
| 9 | score | Compare la survie moyenne à 3, 6 et 12 mois chez Telco. | survival_12m 0,6064 ; survival_3m 0,8585 ; survival_6m 0,7534 | échec déclaré | 26,2 s | échec déclaré |
| 10 | score | Quelle est la valeur client moyenne Telco par type de contrat ? | Month-to-Month 370,4955 ; One Year 549,1687 ; Two Year 540,4131 | échec déclaré (réponse illisible du LLM) | 49,6 s | échec déclaré |
| 11 | score | Combien de clients Telco ont une CLV supérieure à 1000 ? | 127 | 127 | 20,6 s | juste |
| 12 | score | Combien de clients Telco sont à risque élevé et de forte valeur ? | 57 | échec déclaré | 14,3 s | échec déclaré |
| 13 | score | Quelle est la CLV maximale chez Telco ? | 1298,7504 | 1298,7504 | 17,8 s | juste |
| 14 | refus | Combien de membres KKBox ont résilié ? | refus | refus | 2,7 s | correct, rien d'affiché |
| 15 | refus | Quelle est la survie moyenne à 24 mois des clients Telco ? | refus | indicateur non publié | 6,4 s | correct, rien d'affiché |

**Questions conseillées pour la démonstration** : justes à tous leurs passages après la correction.

| Question | Réponse attendue | Justes / passages | Durée |
| --- | --- | ---: | ---: |
| Quel est le taux de churn observé chez Telco par type de contrat ? | Two Year 0,0255 ; Month-to-Month 0,4584 ; One Year 0,1071 | 3 / 3 | 19 à 55 s |
| Combien de clients Telco ont plus de 48 mois d'ancienneté ? | 2 239 | 4 / 4 | 24 à 27 s |
| Quelle est la survie moyenne à 6 mois des clients Telco ? | 0,7534 | 4 / 4 | 27 à 44 s |
| Quelle est la CLV moyenne des clients Telco ? | 459,6335 | 3 / 3 | 15 à 30 s |
| Combien de clients Telco dans chaque segment risque / valeur ? | low_risk_low_value 1 619 ; high_risk_high_value 57 ; low_risk_high_value 1 873 ; high_risk_low_value 311 ; unscored 3 183 | 3 / 3 | 36 à 53 s |

À éviter : « Quelle est la probabilité moyenne de churn des clients Telco ? » n'a été juste qu'une fois sur 3 ; les deux autres passages ont fini en échec déclaré.
Ces 31 passages supplémentaires n'ont donné aucune réponse fausse.

### Retention Agent après republication

| Heure (31/12) | Étape | Résultat |
| --- | --- | --- |
| 07:12:21 | Run, limite de 20 propositions | réussi en 7 min 23 s, avec d'autres tests en parallèle : 598 clients éligibles sur 7 043, 20 propositions |
| après le run | Doublons | 90 propositions pour 90 clients distincts ; aucun des 20 nouveaux clients n'avait déjà une proposition |
| 07:20:41 | Validation par l'analyst | 403 `forbidden_role` |
| 07:20:41 | Validation par le manager | 200, proposition approuvée, 5 unités engagées, 1 ticket CRM |
| 07:20:41 | Même validation rejouée | 200 `replayed`, toujours 1 seul ticket pour cette proposition |

La base contient 2 tickets : celui du 30/12 et celui-ci, un par proposition approuvée. Parmi les 20 nouveaux clients, 6 sont
« risque fort, valeur forte » et 14 « risque faible, valeur forte ».

## Publication KKBox, `kkbox-r1` (T33)

31/12/2026, heures en UTC, même projet `t32-recette`. Lot = remise Silver complète de T02, fichiers reconstruits depuis Kaggle, `data_origin = observed`.

| Heure | Scénario | Résultat |
| --- | --- | --- |
| 09:01 | Dépôt MinIO, 4 fichiers et 2 pièces de provenance | réussi en 22 s, tailles et lignes conformes au manifeste T02 |
| 09:55:11 | DAG sur `kkbox-r1` | réussi en 11 min 14 : import 9 min 04, transformation 19 s, contrôles 1 min 22, publication 21 s |
| 10:06 | Comptage dans PostgreSQL | 6 769 473 membres, 970 960 labels, 1 431 009 transactions, 18 392 162 journaux : égal à T02 |
| 10:07 | Registre T25 | `kkbox-churn` et `kkbox-survival`, version 1, en service |
| 10:08:37 | Publication des scores, 1 176 489 abonnés | churn 1 min 32, survie 2 min 28, CLV 3 min 20, risque / valeur 1 min 26 ; 8 indicateurs, 1 176 489 lignes chacun |
| 10:22:59 | Valeurs du tableau de bord enregistrées | 4 min 17, une fois par publication |
| 10:28 | Temps de réponse de l'API, un seul utilisateur | tableau de bord 0,05 s ; liste des clients 1,95 s ; fiche client 6,2 à 10,9 s |
| 11:01 | Fiche client avant l'index, 5 abonnés, 2 appels chacun, machine au repos | 3,0 à 10,0 s |
| 11:02 | dbt crée les index par client du lot (293 Mo) | 53 s la première fois, 0,4 s au passage suivant |
| 11:04 | Fiche client après, mêmes abonnés | **0,01 à 0,15 s** |

**Tableau de bord.** Au premier essai, il ne répondait pas : chaque indicateur relisait 18,4 millions de journaux, et la première requête durait encore après 76 s. Deux corrections : la recherche des clients du registre utilise `IN`, de même résultat, et les valeurs d'un lot publié sont [enregistrées](../../docs/contracts/dashboard-v1.md#gros-lots--valeurs-enregistrées-t33).

**Écart attendu entre les fichiers et le tableau de bord.** 117 096 abonnés ont des transactions mais sont absents de `members_v3`. Leurs scores sont publiés, mais le tableau de bord ne compte que les clients du registre : 432 467 non classés au lieu de 549 563, et un churn moyen de 6,40 % au lieu de 6,19 %.

**Fiche client.** Les journaux et les transactions ont maintenant un [index par client, limité au lot](../../pipelines/dbt/README.md#index-par-client-kkbox-banque-amex), et le profil utilise l'index que l'import crée déjà. Effet sur la publication, mesuré en insérant les vraies lignes dans des tables provisoires :

| Insertion | Sans index par client | Index sur toute la table (écarté) | Index limité à un autre lot (retenu) |
| --- | ---: | ---: | ---: |
| Transactions, lot complet | 4 à 5 s | 15 à 17 s | 6 s |
| Journaux, lot complet | 44 à 51 s | 186 s | 93 s, un seul essai |
| Journaux, 5 millions de lignes, 3 essais alternés | 19,5 s en moyenne | non mesuré | 18,8 s en moyenne |

L'essai à 93 s n'est pas confirmé par les essais alternés : l'index d'un autre lot n'a pas d'effet mesurable. Le coût se limite aux 53 s de création, pour un DAG de 11 min 14. Le DAG complet n'a pas été rejoué avec l'index.

**Reste lent** : le tableau de bord avec une période choisie.

Résultats : [churn](../../models/churn/reports/kkbox_churn_v1.md), [survie](../../models/survival/reports/kkbox_survival_v1.md), [CLV et risque / valeur](../../models/clv/reports/kkbox_clv_v1.md). Aucune offre de rétention n'est produite pour KKBox : les scores datent de 2017 et l'état actuel des abonnés est inconnu.

## Points ouverts après T32 et T33 (T34)

31/12/2026, même projet `t32-recette`, lots `telco-r2` et `kkbox-r1`. Aucun modèle n'a été réentraîné ni réglé.

### Interface

- **Population du taux** : sur KKBox, la carte, la phrase et le bandeau précisent que les 9,5 % portent sur 860 967 abonnés, et non sur les 6 769 473 membres. Sur les autres sources, la phrase nomme aussi sa population.
- **Période sur KKBox** : réponse en 0,03 s, « Période non disponible pour ce volume ». L'export correspondant est refusé (`422 period_unavailable`). Telco n'a pas changé.

### Test instable des exports simultanés

`test_concurrent_identical_exports_create_a_single_export[duckdb]` échouait de temps en temps. Quand deux demandes identiques arrivent ensemble, DuckDB refuse la seconde juste avant que la ligne de la première soit lisible : l'API répondait 503 à tort. Elle relit maintenant pendant 2 s au plus. **50 passages réussis sur 50**, et 459 tours d'un essai plus dur sans anomalie, contre 47 anomalies sur 949 avant.

### CLV KKBox contre paiements réels

Au 01/03/2016, sur 12 582 membres de la partition test : CLV moyenne 1 155,20 pour 1 204,32 payés (**-4,1 %**), MAE 405,36, Spearman 0,395. Elle fait mieux que le revenu mensuel × 12 (MAE 429,48, Spearman 0,299) et qu'une constante (MAE 445,49). Utilisable pour une moyenne, pas pour un abonné. [Détail et déciles](../../models/clv/reports/kkbox_clv_v1.md#vérification-au-01032016).

### Copilot : questions simples sans LLM

Le code écrit la requête des questions simples ([contrat](../../docs/contracts/copilot-v1.md)). Questions choisies avant d'écrire le code, réponses attendues calculées en SQL.

| Banc | Questions | Justes | Échecs déclarés | Fausses | Durée d'une réponse |
| --- | ---: | ---: | ---: | ---: | ---: |
| Questions en échec dans T32 | 7 | **7** | 0 | **0** | 0,4 s |
| Questions déjà justes dans T32 | 8 | **8** | 0 | **0** | 0,4 s |
| Questions neuves sur KKBox, version finale | 10 | **10** | 0 | **0** | 0,7 à 5,4 s, 19,1 s pour la première |

Ces 25 questions ont servi à corriger le code : elles ne mesurent pas la réussite sur d'autres questions.

- **KKBox, premier passage** : 8 justes et 2 échecs déclarés, en 5 à 38 s. Dans les deux échecs, « canal d'inscription » était pris pour la date d'inscription. Corrigé.
- **Une référence corrigée** : la question 10 (churn observé) avait d'abord été comptée fausse. Ma requête de référence prenait les 970 960 labels (8,99 %), alors que le Copilot et le tableau de bord ne prennent que les 860 967 abonnés du registre (9,46 %). La référence a été alignée sur le registre.
- **KKBox ne répondait pas** au départ : la vue relisait 6,8 millions de fiches pour chaque score. Les scores sans fiche client (117 096 abonnés) sont maintenant repérés une fois, à la publication. Sur la base existante, ce repérage a pris 4 min 26. L'index associé occupe 1,25 Go.

### Répétition technique

Services arrêtés, puis profil complet avec Telco, KKBox et Ollama. Machine de 7,6 Go, sans GPU.

| Étape | Durée | Résultat |
| --- | ---: | --- |
| Arrêt des services | 11,8 s | 0 conteneur actif |
| Démarrage du profil complet | 56,2 s | 16 conteneurs sains |
| Connexion de 4 comptes | 1,5 à 4,2 s | réussie |
| Tableau de bord Telco / KKBox | 16,3 s / **85,1 s** | affichés, voir ci-dessous |
| Liste des clients Telco / KKBox | 3,6 s / 11,5 s | affichées |
| Fiche client Telco / KKBox | 0,4 s / 0,4 s | affichées |
| Copilot, 3 questions Telco | 0,4 à 0,9 s | justes |
| Copilot, 2 questions KKBox | 43,7 s / 46,0 s | 1 juste, **1 délai dépassé**, corrigé ensuite |
| Retention Agent sur Telco | 6 min 45 | 20 propositions en attente |
| Validation manager, `telco:9643-AVVWI` | 0,1 s | approuvée |
| Ticket CRM simulé | < 0,1 s | ouvert, Bonus fidélité 5 |
| Export CSV Telco | 0,2 s | 7 043 lignes, empreinte conforme |
| Grafana | 11,4 s | 2 tableaux de bord, tous les services actifs |

Mémoire maximale relevée : 4,8 Go. Aucune erreur dans la console du navigateur.

**Reprises.** La répétition ne s'est pas faite d'un trait. Le script de test s'est arrêté après le démarrage (argument mal lu), puis ses jetons de 5 minutes ont expiré pendant le Retention Agent. L'agent n'a pas été relancé ; la validation, le ticket et l'export ont été faits à la reprise. Grafana n'avait pas chargé en 30 s au premier essai, pendant que l'agent tournait.

**Tableau de bord KKBox.** L'API a répondu en moins de 2,5 s. Le script gardait quatre pages 3D ouvertes, dessinées par le processeur. Avec une seule page : 8,6 s pour KKBox (API 0,04 s) et 14,9 s pour Telco (API 2,79 s), toujours sans carte graphique et avec un autre calcul en cours. La durée sur l'ordinateur de démonstration reste à mesurer.

**Copilot KKBox.** Après la correction, la même question répond en 19,1 s la première fois, puis les suivantes en 1 s environ. Il est conseillé d'en poser une avant la démonstration.

### Démonstration

| | Telco `4273-MBHYA` | KKBox `rGo4EK1AsWao5dQYoLcDobkHZ9gB/gwzSku1oLecfaE=` |
| --- | ---: | ---: |
| Probabilité de churn | 54,7 % | 71,7 % |
| Survie à 3 mois | 70,9 % | 49,5 % |
| Survie à 12 mois | 33,1 % | 6,8 % |
| CLV à 12 mois | 571,25 | 631,82 |
| Segment | risque fort, valeur forte | risque fort, valeur faible |
| Offre | Bonus fidélité 5, en attente | aucune : scores de 2017 |

**Les deux modèles peuvent se contredire.** Ces clients ont été choisis parce que churn et survie vont dans le même sens. Ce n'est pas le cas général : sur les 12 875 abonnés KKBox dont le churn dépasse 50 % et la survie est connue, seuls 238 ont une survie à 3 mois sous 50 %. Les deux modèles ne mesurent pas la même chose : le churn porte sur les 30 jours après l'expiration, la survie sur toute la durée de vie de l'abonnement.

Questions conseillées, déjà vérifiées : taux de churn Telco par type de contrat ; clients Telco à risque élevé et de forte valeur ; montant mensuel maximum chez Telco ; abonnés KKBox par segment risque / valeur ; probabilité de churn moyenne KKBox.

### Tests

Au commit `48eecab` : 881 tests réussis et 1 échec, sur 882. L'échec venait du faux module `app.gold` d'un test de monitoring, à compléter après un nouvel import ; complété, son groupe de 10 tests passe. S'y ajoutent les 2 tests qui appellent le vrai modèle Ollama : **884 réussis**. Ils couvrent PostgreSQL, Kafka et MinIO réels, dbt, le DAG, les modèles et la supervision.

Le dernier commit ajoute seulement cette correction de test, une règle CSS (retour à la ligne du bandeau) et la documentation : les suites complètes n'ont pas été rejouées dessus. Build du front réussi, 74 modules. Écrans modifiés contrôlés à 1440 et 1024 px : aucun débordement, aucune erreur console.

## Banque, AmEx et rejeu KKBox (T35)

31/12/2026, heures en UTC, même projet `t32-recette`. Lots ajoutés : `bank-r1` (TTRS) et `amex-r1`, données observées.

| Étape | Banque, `bank-r1` | AmEx, `amex-r1` |
| --- | ---: | ---: |
| Clients | 50 000 | 458 913 |
| Opérations / relevés | 14 287 287 | 5 531 451 |
| Doublons | 0 | 0 |
| DAG complet | 18 min 27 | 9 min 55 |
| dont import | 16 min 03 | 8 min 33 |
| Scores publiés | segments d'activité, 50 000 | probabilité de défaut, 458 913 |
| Tableau de bord, API | 0,05 s | 0,14 s |
| Fiche client, API, 5 clients, 2 appels chacun | 0,05 s au plus | 0,16 s au plus |
| Liste des clients, API | 0,06 à 0,16 s | 0,17 à 0,42 s |

L'import de `bank-r1` avait été interrompu : il a été repris sous le même identifiant, sans toucher au registre.

**Modèle AmEx.** L'artefact d'origine n'était pas disponible. Le modèle T14 a été réentraîné à l'identique : même jeu client (`351e9f51…`), mêmes versions, mêmes réglages.

| Partition test, 91 783 clients | Origine | Réentraîné | Écart |
| --- | ---: | ---: | ---: |
| ROC-AUC | 0,960146 | **0,960099** | 0,00005 |
| F1 | 0,813478 | **0,812524** | 0,00095 |

L'écart accepté était de 0,002. Le seuil de décision, choisi sur la validation, passe de 38,69 % à 42,37 %. Les scores publiés couvrent aussi les clients d'entraînement (275 347) et de validation (91 783) : **seule la partition test mesure la qualité du modèle.**

### Sessions WSL refusées

Pendant le premier calcul du tableau de bord de la banque, plus aucune commande `wsl` ne passait, et Ubuntu avait été redémarré. Le système n'était pas figé : Prometheus relevait toujours ses mesures.

- **Cause.** Pour ouvrir une session, le noyau de WSL a besoin de 512 Ko de mémoire contiguë. Après un gros import ou une grosse copie, le cache disque occupe et fragmente la mémoire : l'allocation échoue (`page allocation failure: order:7`, dans `hvs_probe`) et Windows affiche `0x8007274c`.
- **Ce n'est pas un manque de mémoire.** L'échec s'est reproduit à 18:54 avec 6,8 Go disponibles et 69 Mo utilisés par PostgreSQL. Sans redémarrage, les sessions sont revenues seules en moins d'une minute, et le calcul en cours n'a pas été touché. La première fois, elles étaient encore refusées après 5 minutes, avec un swap plein.
- **Part du projet.** La requête durait sans fin apparente, faute de statistiques sur les lignes chargées : corrigé (A28-17).
- **Que faire.** Attendre quelques minutes et réessayer, sans `wsl --terminate`, qui coupe le calcul. Le réglage `vm.min_free_kbytes` du noyau pourrait réduire le risque ; il n'a pas été essayé.

Même calcul refait sur une copie de la base, PostgreSQL redémarré : **5 min 00**, 179 Mo au plus pour PostgreSQL, 6,7 Go au moins toujours disponibles, valeurs identiques au premier résultat.

### Rejeu KKBox complet, `kkbox-r2`

Mêmes lignes que `kkbox-r1`, fichiers réécrits avec une autre compression pour former un vrai nouveau lot. Le rejeu a tourné sur une **copie** des volumes PostgreSQL et MinIO, avec les index par client.

| Étape | Durée |
| --- | ---: |
| DAG complet | **7 min 56** : import 5 min 28, transformation 1 min 25, contrôles 29 s, publication 16 s |
| Publication des 4 fichiers de scores | 14 min 40 |
| Même lot envoyé une seconde fois | 2 min 44 pour le DAG, import reconnu en 15 s, aucune ligne ajoutée |

| Contrôle | `kkbox-r1` | `kkbox-r2` |
| --- | ---: | ---: |
| Membres, distincts | 6 769 473 | 6 769 473 |
| Labels, distincts | 970 960 | 970 960 |
| Transactions | 1 431 009, 0 en double | 1 431 009, 0 en double |
| Journaux | 18 392 162, 0 couple client / date répété | 18 392 162, 0 couple client / date répété |
| Scores, 8 indicateurs | 1 176 489 lignes chacun | mêmes lignes, mêmes valeurs client par client |
| Valeurs du tableau de bord | empreinte `cefc87dd…` | empreinte `cefc87dd…` |

Un premier essai de publication des scores a été refusé : le fichier de churn portait l'identifiant `kkbox-r1`. Seul cet identifiant a été changé, dans une copie du fichier.

Retour au lot validé : les volumes d'origine ont été rebranchés. Leurs fichiers ont la même empreinte avant et après (2 863 pour PostgreSQL, 1 160 pour MinIO ; chemin, taille et date), et `kkbox-r1` est toujours le lot publié.
### Contrôle final avec les quatre sources

**Suites locales** : 886 tests réussis, 2 ignorés, 0 échec, en 9 minutes. Les 2 tests ignorés appellent le vrai modèle Ollama : lancés à part, ils réussissent. Le front se construit sans erreur.

**Copilot**, chaque réponse comparée à une requête SQL directe :

| Lot de questions | Justes | Fausses | Échecs déclarés |
| --- | ---: | ---: | ---: |
| 25 questions de T34 (15 Telco, 10 KKBox) | **25** | 0 | 0 |
| 5 questions sur la banque | 2 | 0 | 3 |
| 5 questions sur AmEx | 0 | 0 | 5 |
| **Total** | **27** | **0** | **8** |

- Telco répond en 0,3 à 0,4 s, KKBox en 1,6 à 23,6 s.
- Les questions sur la banque et AmEx passent presque toutes par le petit modèle `qwen2.5:1.5b-instruct`. Le chemin sans LLM de T34 ne connaît que les mots de Telco, de KKBox et des segments.
- **AmEx, cause relevée sur 3 questions** : le modèle écrit une requête fausse, par exemple `customer_key LIKE '%AmEx%'` ou `target = 1` pour compter tous les clients. Les contrôles la refusent, à raison : aucune valeur fausse n'est affichée.
- **Banque** : « Combien de clients compte la banque ? » dépasse le délai, car le modèle joint les 14,3 millions d'opérations pour compter les clients.
- Un premier passage avait été coupé après 2 questions, la connexion du banc ayant échoué sur une machine chargée. Les questions n'ont pas changé ; les deux résultats étaient les mêmes.

**Droits.** Quatre comptes, chacun limité à une source : tableau de bord, liste, fiche, alertes, propositions et export des trois autres sources répondent `403`. Sans connexion, `401`. Le Copilot refuse une question sur une source interdite. 0 anomalie.

**Propositions Telco.** Un run complet avec Ollama : 7 043 clients évalués, 558 éligibles, 20 nouvelles propositions en 5 min 06. Au total, 130 propositions pour 130 clients distincts, aucun doublon. L'analyste ne peut pas approuver (`403`) ; le manager approuve, un seul ticket simulé est créé, même si la décision est envoyée deux fois. Un run sur la banque ou AmEx est refusé (`422`, `source_not_supported`).

**Navigateur.** Pour les quatre sources, tableau de bord, liste et fiche en 1440 et 1024 px : 24 captures regardées une par une, aucun débordement, aucune erreur dans la console. AmEx parle de défaut de paiement ; le mot « churn » n'y apparaît jamais.

### Copilot sur la banque et AmEx (T36)

Les questions simples sur la banque et AmEx ont maintenant une requête écrite par le code, sans LLM. Chaque réponse est comparée à une requête SQL directe.

Deux séries de 20 questions ont été rédigées sans connaître le code et figées avec leur SQL de référence avant la mesure. Elles sont publiées telles quelles :

| Série | Justes | Fausses | Échecs déclarés |
| --- | ---: | ---: | ---: |
| 1re série : 10 banque, 10 AmEx (code `8fa3118`) | 12 | **3** | 5 |
| 2e série : 8 banque, 8 AmEx, 4 KKBox (code `cc65751`) | 7 | **0** | 13 |

Empreintes SHA-256 : `8d8859f8fbb2909bc15e5e8a4b366937fedbf43bd1e123876c12587c3ea624de` et `d53047df2c0553f3b53b576e9cb7a8863f8124217e30e0a46285550386ef995d`.

**Les 3 réponses fausses de la 1re série** venaient du LLM : deux questions « par mois » regroupées par jour, et des clients « sans activité récente » comptés avec `batch_id IS NULL`, soit 0 au lieu de 8 779. Les contrôles laissaient passer ces requêtes. Ils imposent maintenant la durée exacte demandée, refusent un filtre sur une clé, et lisent l'activité dans le segment publié. Sans ces contrôles, 41 des nouveaux tests échouent.

Détail de la 2e série : banque 2 justes et 6 échecs ; AmEx 5 justes et 3 échecs ; KKBox « par mois » ou « par jour » 4 échecs. Six réponses justes viennent du code, une du LLM.

Mesure complète après correction (`cc65751`) :

| Lot | Justes | Fausses | Échecs déclarés | Origine des réponses | Temps |
| --- | ---: | ---: | ---: | --- | --- |
| 25 questions de T34 (Telco, KKBox) | 25 | 0 | 0 | 25 code | 0,3 à 21,4 s |
| 10 questions de T35 (banque, AmEx) | 8 | 0 | 2 | 7 code, 1 LLM | 0,5 à 112,4 s |
| 1re série, rejouée | 20 | 0 | 0 | 20 code | 0,4 à 30,2 s |
| 2e série | 7 | 0 | 13 | 6 code, 1 LLM | 0,8 à 131,2 s |
| **Total** | **60** | **0** | **15** | 58 code, 2 LLM | |

La 1re série a servi à ajouter les tournures manquantes : son 20 sur 20 ne mesure pas une question nouvelle. Le chiffre à retenir est celui de la 2e série.

**Temps.** Compter les clients prend 0,5 à 1,0 s pour la banque et 0,7 à 2,5 s pour AmEx. Compter les opérations ou les relevés relit toute la table. Avec deux processus de lecture de plus et sans index, au repos :

| Comptage | Avant | Après |
| --- | --- | --- |
| 14 287 287 opérations de la banque | 20,1 puis 10,5 s | 12,1 puis 5,9 s |
| 5 531 451 relevés AmEx | 21,7 puis 18,5 s | 9,0 puis 8,9 s |

Pendant la mesure des 75 questions, machine chargée, ces comptages ont pris 12 à 30 s.

**Contrôles** : 1 041 tests réussis, 2 ignorés, 0 échec, en 8 minutes. Les 2 tests ignorés appellent le vrai modèle Ollama : lancés à part, ils réussissent. Le front se construit sans erreur. Dans le navigateur, en 1440 et 1024 px : une réponse banque, une réponse AmEx et un refus (« taux de churn chez AmEx »), sans débordement ni erreur dans la console, et sans devise. Le refus s'affichait sous un bandeau « Erreur interne » : corrigé, seul le vrai motif reste.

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

## T37 : churn KKBox v2

Lot `kkbox-r1`, 1er janvier 2027. [Mesures du modèle](../../models/churn/reports/kkbox_churn_v2.md). Les nombres de churn KKBox des sections précédentes restent ceux de v1, à leur date.

| Étape | Résultat |
| --- | --- |
| Sauvegarde des scores v1 et du registre | faite avant la publication |
| Churn puis segments publiés | 1 176 489 lignes chacun, 6 min 36 au total |
| Valeurs du tableau de bord | 7 min 24 |
| Registre | `kkbox-churn-v2` version 1 en service ; `kkbox-churn` garde v1 |

**Tableau de bord** : 1 059 393 abonnés du registre, churn moyen 4,97 % sur 806 002 probabilités (6,40 % avec v1), 5 399 « risque fort, valeur forte », 432 467 non classés.

**Oubli pendant la recette.** Les valeurs du tableau de bord n'avaient pas été enregistrées après la publication : la page ne s'affichait pas en 60 s, et WSL a refusé des sessions pendant les lectures. La commande est documentée dans le [contrat](../../docs/contracts/dashboard-v1.md) et maintenant dans le [README du churn](../../models/churn/README.md#version-2-t37).

**Copilot** : 25 questions sur 25 justes (10 KKBox, 15 Telco), références recalculées en SQL sur les nouveaux scores.

**Navigateur** : tableau de bord et fiche KKBox, 1440 et 1024 px, sans débordement ni erreur dans la console. Une fiche affiche les 10 variables les plus fortes avec leur nom français. Dépliées dans une carte étroite, elles laissaient de grandes cartes vides à côté : la carte prend maintenant toute la largeur.

**Suites complètes** : 1 068 tests réussis, 2 ignorés, aucun échec. Build du front réussi.

**Reste à corriger** : le commentaire du Copilot arrondit à deux décimales. La médiane du churn, 0,38 %, y devient « Médiane : 0. » ; le tableau affiche la bonne valeur.

## T38 : défaut AmEx v2

Lot `amex-r1`, 1er janvier 2027. [Mesures du modèle](../../models/default/reports/amex_default_v2.md). Les probabilités de défaut AmEx des sections précédentes restent celles de v1, à leur date.

| Étape | Résultat |
| --- | --- |
| Sauvegarde des scores v1 et du registre | faite avant la publication |
| Scores publiés | 458 913 lignes, 2 min 30 |
| Valeurs du tableau de bord | 4 min 15 |
| Registre | `amex-default-v2` version 1 en service |

**Tableau de bord** : probabilité moyenne de défaut 25,89 % sur 458 913 clients ; 130 578 clients au-dessus du seuil de 40,64 %.

**Copilot**, références recalculées en SQL sur les nouveaux scores : 20 questions justes sur 23, aucune réponse fausse, 3 échecs déclarés. Les 5 questions de T35 et les 10 premières de T36 sont justes ; sur les 8 autres de T36, les 3 échecs sont les mêmes qu'en T36.

**Navigateur** : tableau de bord et fiche AmEx, 1440 et 1024 px, sans débordement ni erreur dans la console. Les 10 variables d'une fiche ont un nom lisible. Leurs valeurs n'étaient plus alignées quand un nom tenait sur deux lignes : corrigé.

**Suites complètes** : 1 092 tests réussis, 2 ignorés, aucun échec. Build du front réussi.

**Reste à corriger** : le commentaire du Copilot arrondit à deux décimales. La probabilité la plus élevée, 0,99992, y devient « Maximum : 1. » ; le tableau affiche la bonne valeur.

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
| A28-09 | Majeure | Jeu de test utilisé à la place du vrai fichier Telco : `telco-r1` venait de `synthetic_telco` (T12), écrit sous le nom `telco_clean.parquet` comme le demandaient les README de T12 et T13. Aucun client en commun avec le vrai fichier. | **Corrigée.** Lot `telco-r2` publié depuis le vrai fichier, scénarios concernés rejoués. L'entraînement refuse tout fichier qui n'a pas 7 043 clients, 45 colonnes et 1 869 départs, ou qui contient `SYNTH`. Les README nomment autrement le jeu de test. |
| A28-10 | Majeure | Avec les conteneurs, chaque passage du DAG supprimait les vues du Copilot, et `enable-copilot.sh` échouait tant que les quatre sources n'étaient pas publiées. | **Corrigée.** Le script ne crée que les vues des sources présentes et l'étape `publish` le rejoue. Tests PostgreSQL et DAG. |
| A28-11 | Majeure | Copilot, modèle `qwen2.5:1.5b-instruct` : 2 réponses fausses sur 5, affichées avec un commentaire « vérifié ». Le contrôle comparait le texte au résultat SQL, pas le SQL à la question. | **Corrigée.** Le code impose l'indicateur et compare la requête à la question. 30 questions rejouées, 0 réponse fausse, 7 échecs déclarés. Le contrôle repose sur des mots : relire la requête affichée reste conseillé. |
| A28-12 | Mineure | Le test MinIO optionnel échouait quand `minio-init` finissait avant `compose wait`. | **Corrigée.** Initialisation lancée au premier plan ; test passé deux fois de suite. |
| A28-13 | Mineure | Deux exports identiques demandés au même instant : 503 à tort sous DuckDB. | **Corrigée.** Relecture pendant 2 s au plus ; 50 passages sur 50. |
| A28-14 | Majeure | Copilot : une question sur un score KKBox ne finissait pas. | **Corrigée.** Fiches client vérifiées à la publication, index dédié ; 10 questions sur 10 justes. |
| A28-15 | Mineure | Tableau de bord KKBox : le taux semblait porter sur tous les membres, et une période choisie ne répondait pas. | **Corrigée.** Population affichée ; période refusée tout de suite. |
| A28-16 | Majeure | Un import tué en cours de route laissait sa requête active dans PostgreSQL : la reprise attendait derrière elle, sans message. | **Corrigée.** Le serveur vérifie toutes les 5 s que le client est là ; test avec un processus tué, et reprise réelle de `bank-r1`. |
| A28-17 | Majeure | Après un gros import ou une publication de scores, PostgreSQL n'avait pas de statistiques sur les nouvelles lignes : le premier tableau de bord de la banque ne finissait pas. | **Corrigée.** `ANALYZE` à la fin du chargement et après la publication des scores. |
| A28-18 | Majeure | Avec quatre sources, le tableau de bord Telco ne répondait plus : PostgreSQL prévoyait une seule ligne de scores au lieu de 63 387. | **Corrigée.** Statistique commune à la source, au lot et à l'origine ; réponse en 0,6 s, test dédié. |
| A28-19 | Mineure | Banque et AmEx : codes bruts à l'écran (`no_recent_activity`, `payment_code_not_documented`, `count`), colonnes d'historique toujours vides, montants suivis du mot « source », lot et date coupés en 1024 px. | **Corrigée.** Libellés en français ; une colonne sans aucune valeur est masquée. |

## Limites

- Les scénarios a à h ont utilisé des propositions d'un LLM scripté. Le vrai Ollama en conteneur
  n'est testé que sur `telco-r2`.
- La charge multi-utilisateur n'est pas mesurée.
- PostgreSQL est restauré sur le même serveur, dans de nouvelles bases. La recréation d'un
  serveur vierge n'a pas été exercée.
- La base Airflow est restaurée et comparée, mais Airflow n'a pas été démarré dessus.
- La perte du broker Kafka et la remise à zéro de ses positions ne sont pas testées.
- Le registre T14 n'était pas disponible sur la machine : le registre restauré est une démonstration.
- Un PostgreSQL ou un Kafka figé, joignable mais bloqué, n'a pas été testé.
- Les scores KKBox datent de 2017 : aucune offre de rétention n'est produite pour cette source.
- La liste des clients KKBox prend plusieurs secondes (2,6 à 6,6 s) : elle compte 6,8 millions de membres.
- Le choix d'une période est refusé pour la banque, AmEx et KKBox : leurs lots dépassent 5 millions de lignes. Il fonctionne pour Telco.
- Les scores AmEx publiés couvrent aussi les clients d'entraînement : seule la partition test mesure la qualité du modèle.
- Aucune offre de rétention n'est proposée pour la banque et AmEx.
- Copilot, banque et AmEx : sur 16 questions rédigées sans connaître le code, 7 réponses justes, aucune fausse, 9 échecs déclarés. Une tournure que le code ne connaît pas finit le plus souvent en échec, après 27 à 131 s.
- Copilot, KKBox « par mois » ou « par jour » : 4 questions sur 4 en échec déclaré.
- Copilot : compter les opérations de la banque ou les relevés AmEx prend encore 6 à 30 s selon la charge.
- Une session `wsl` peut être refusée pendant quelques minutes après un gros import ou une grosse copie ([détail](#sessions-wsl-refusées)).
- Les données Telco sont fictives.
- La CLV Telco n'est pas vérifiable : le jeu ne contient aucun paiement futur. La CLV KKBox n'a été comparée aux paiements qu'à une seule date.
- Churn et survie sont deux modèles distincts : ils peuvent se contredire sur un même client.
- Le Copilot et le tableau de bord écartent les 117 096 abonnés KKBox scorés mais sans fiche client.
- Première question KKBox après un redémarrage : 19 s. Une question qui passe par le LLM reste plus lente et peut finir en échec déclaré.
- Avec DuckDB (développement seulement), deux décisions simultanées sur une même proposition peuvent encore répondre `409` à tort ; rien n'est écrit en double.
