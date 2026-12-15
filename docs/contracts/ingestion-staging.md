# T06 — Proposition de contrat d'import et de zone de dépôt

Version proposée `staging-0.1`. Le groupe la valide avec T08 (modèle Gold et chargement de préparation) avant le gel de la phase 2. Les contrats lisibles par la machine sont dans `pipelines/ingestion/contracts/*.yaml` ; ce document décrit les règles communes.

## Unité d'import : le lot

Un lot est l'ensemble des Parquet Silver (rôle `data`) déposés par T05 sous `silver/<source>/<lot>/<origine>/data/…`. Le manifeste du producteur (rôle `provenance`) est vérifié lorsque la source en fournit un.

| Notion | Règle |
| --- | --- |
| Identité | `(source, batch_id)`, identifiant de lot de T05 |
| Empreinte d'entrée | SHA-256 de la liste triée `(table, fichier, SHA-256)` et de l'origine. Elle ne dépend ni de l'identifiant de lot ni du code |
| Version de traitement | `ingest-0.1.0` (constante du code), enregistrée avec la version du contrat |
| Statuts | `running`, `succeeded`, `failed`, `purged` |
| Répétition | Même lot, même empreinte, déjà réussi : aucune ligne rechargée, tentative `skipped_duplicate` |
| Doublon | Autre identifiant de lot, mêmes fichiers déjà importés : aucune ligne rechargée, tentative `skipped_duplicate` |
| Conflit | Même identifiant de lot, contenu différent : refus (`conflict`), rien n'est modifié |
| Atomicité | Toutes les tables d'un lot sont chargées dans une seule transaction ; un échec n'en laisse aucune ligne |

## Zone de dépôt `staging`

Une table par fichier Silver : `staging.telco_customers`, `kkbox_members`, `kkbox_train`, `kkbox_transactions`, `kkbox_user_logs`, `amex_statements`, `amex_labels`, `bank_customers`, `bank_transactions`. Les colonnes du fichier sont conservées avec leur nom converti en minuscules (`Customer ID` devient `customer_id`, `customer_ID` devient `customer_id`, `S_2` devient `s_2`) et le type PostgreSQL correspondant au type Parquet. Aucune valeur n'est modifiée ni imputée.

Colonnes techniques ajoutées à chaque table :

| Colonne | Contenu |
| --- | --- |
| `_batch_pk` | Lot interne (`ingestion.batches.batch_pk`) |
| `_source` | `telco`, `kkbox`, `amex` ou `bank` |
| `_origin` | `observed`, `synthetic` ou `replayed` (origine du dépôt T05) |
| `_row_number` | Position de la ligne dans le fichier Parquet, à partir de 1 |
| `customer_key` | Clé client `<source>:<identifiant>` (DAT-01). Pour TTRS, l'identifiant `bank:ttrs:<party_rk>` est déjà préfixé et sert de clé. Pour Telco, la clé est fournie par le fichier (voir ci-dessous) |

Le nom `customer_key` est réservé : une colonne du fichier de ce nom bloque le lot, sauf si le contrat de la table la déclare avec `customer_key_column` (aujourd'hui Telco, dont l'export T01 contient `source` et `customer_key`). Dans ce cas, la colonne du fichier n'est pas ajoutée en double : chaque valeur est contrôlée ligne à ligne puis écrite dans la colonne technique `customer_key`.

Les tables accumulent les lots : chaque ligne porte son `_batch_pk`. T08 lit le dernier lot réussi de chaque source par `ingestion.v_current_batches`. Il n'y a aucune jointure entre sources : les clés clients de deux sources ne se rencontrent jamais.

## Contrôles

| Contrôle | Gravité | Effet |
| --- | --- | --- |
| Colonne obligatoire absente, type hors contrat, colonne non prévue (si interdite) | Bloquant | Aucun fichier du lot n'est chargé |
| Type d'une colonne différent de la table `staging` existante | Bloquant | Évolution de schéma à valider (migration) |
| Empreinte, taille ou nombre de lignes différents du manifeste | Bloquant | Lot refusé |
| Valeur nulle interdite, valeur hors liste autorisée, hors bornes, `source` différente du périmètre, clé TTRS non préfixée, clé client fournie différente de `<source>:<identifiant client>` (`customer_key_mismatch`), clé dupliquée | Rejet de ligne | Compté et listé ; le lot est refusé si la part rejetée dépasse `--max-reject-ratio` (défaut 0) |
| Relation entre tables (ex. `bank_transactions.customer_id` vers `bank_customers`) | Bloquant ou avertissement selon le contrat | Compté dans `ingestion.batch_checks` |

Les clés des tables (donc l'unicité) : Telco `Customer ID` ; KKBox `msno` pour `members` et `train`, aucune clé imposée pour `transactions` et `user_logs` (T02 conserve les doublons `(msno, date)`) ; AmEx `(customer_ID, S_2)` et `customer_ID` ; TTRS `transaction_id` et `customer_id`.

Les orphelins KKBox (`msno` absent de `members`) sont mesurés par T02 : leur contrôle est un avertissement. Les relations AmEx et TTRS sont bloquantes.

## Registre `ingestion`

| Objet | Rôle |
| --- | --- |
| `batches` | Un lot : statut, empreinte, versions, compteurs, erreur |
| `batch_files` | Un fichier : clé de stockage, SHA-256, lignes attendues, lues, chargées, rejetées, résumé des rejets |
| `rejects` | Échantillon borné des lignes rejetées (numéro de ligne, raison, colonne, valeur) |
| `batch_checks` | Résultat des contrôles de relation |
| `attempts` | Toutes les exécutions : `loaded`, `skipped_duplicate`, `conflict`, `blocked`, `failed` |
| `v_current_batches` | Dernier lot réussi par source |
| `v_errors` | Lots et fichiers en échec, contrôles non nuls, refus |

La colonne `rejects.value` peut contenir des valeurs de clients : elle reste dans la base et n'est jamais exportée dans Git.

## Points à décider par le groupe

| Point | Proposition actuelle |
| --- | --- |
| Part de lignes rejetées tolérée | 0 : tout rejet bloque le lot (seuil à fixer après les premiers essais, cahier 20.1) |
| Types des colonnes KKBox et AmEx | Catégories (`integer`, `number`, …), à confirmer sur les vrais Parquet T02 et T03 |
| Échantillonnage par client pour les petites machines | Non fourni : un échantillon cohérent exige une règle commune (volumes à fixer, cahier 15.1) |
| Propriétaire du service PostgreSQL | T06 fournit un Compose minimal ; T08 et T27 le reprennent |
