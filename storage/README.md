# T05 — Stockage des datasets

MinIO fournit deux buckets privés sur un volume Docker local. Bronze conserve les fichiers d'origine et, lorsqu'elle existe, leur représentation Parquet. Silver reçoit les tables Parquet issues des prétraitements. Les rapports, manifestes et dictionnaires peuvent accompagner les objets de leur couche.

## Démarrer

Depuis la racine du dépôt avec Docker Compose v2 et Python 3.11 ou ultérieur.

1. Copier `.env.example` vers `.env`. Renseigner `MINIO_ROOT_USER` et `MINIO_ROOT_PASSWORD` pour l'administration, puis `MINIO_ACCESS_KEY` et `MINIO_SECRET_KEY` pour le compte de transfert. Choisir deux identifiants distincts et deux mots de passe longs distincts. Les ports hôte par défaut sont 9000 (API) et 9001 (console). Si `MINIO_API_PORT` change, adapter le port de `MINIO_ENDPOINT`.
2. Construire puis démarrer MinIO. La première compilation télécharge les sources et les dépendances Go.

```sh
docker compose --env-file .env -f storage/compose.yaml build minio
docker compose --env-file .env -f storage/compose.yaml up -d
docker compose --env-file .env -f storage/compose.yaml wait minio-init
python -m pip install -r storage/requirements.txt
```

Versions MinIO Community `RELEASE.2025-10-15T17-29-55Z`, client `mc` `RELEASE.2025-08-13T08-35-41Z`. La construction utilise les sources amont. L'API et la console écoutent sur la boucle locale. Le compte de transfert peut lister, déposer et relire dans les deux buckets. L'administration et la suppression restent réservées à l'administrateur. Un arrêt avec `docker compose --env-file .env -f storage/compose.yaml down` conserve le volume de données.

## Déposer et relire

```sh
python storage/transfer.py put bronze telco essai-01 synthetic original data/exemple.csv
python storage/transfer.py get bronze '<clé affichée après bronze/>' data/exemple-relu.csv
```

Créer un petit `data/exemple.csv` de test avant de lancer ces commandes. Le dépôt affiche une URI `s3://<couche>/<source>/<lot>/<origine>/<rôle>/<sha256>/<fichier>`. Passer uniquement la clé après le nom du bucket à `get`. La relecture vérifie le SHA-256 avant de créer ou remplacer le fichier de destination. Un nouveau contenu obtient une nouvelle clé. Relancer un dépôt interrompu permet de reprendre les fichiers manquants avec la même commande. Si les octets transférés diffèrent du SHA-256 calculé, MinIO ne finalise pas l'objet.

Utiliser un identifiant de lot commun aux objets d'une remise, en Bronze et en Silver. Les rôles `original`, `data` et `provenance` désignent les fichiers d'origine, les Parquet et les pièces d'accompagnement. Les trois origines sont `observed`, `synthetic` et `replayed`. Les identifiants de lot et les noms de fichiers acceptent lettres ASCII, chiffres, points, tirets et tirets bas. Les métadonnées d'objet enregistrent la source, le lot, l'origine, le rôle et le SHA-256. Conserver les manifestes et rapports d'origine pour les liens entre fichiers source et exports. Le lot est un regroupement de fichiers transférés individuellement. L'orchestration et la publication des lots relèvent de T06.

## Remises T01 à T04

Les chemins ci-dessous correspondent aux branches relues. Après validation et réception des fichiers, déposer les originaux en Bronze sous `original` et leurs copies Parquet disponibles sous `data`. Déposer les Parquet nettoyés en Silver sous `data` et les manifestes ou rapports sous `provenance`. Utiliser le même lot pour les données et leurs pièces d'accompagnement. Les remises KKBox, AmEx et TTRS relèvent de l'origine `observed`. Le champ `origin` de l'objet MinIO s'ajoute aux champs des producteurs. KKBox livre notamment `source_system` et `is_simulated`, AmEx `source` et `is_synthetic` selon la table, et TTRS `source`, `data_origin` et `is_simulated` selon la table. T05 conserve ces schémas. Consigner la version source et le commit producteur dans le dossier de remise si le rapport ne les indique pas.

| Source | Fichiers Bronze | Fichiers Silver et provenance |
| --- | --- | --- |
| Telco ([T01](https://github.com/pfa-customer-intelligence/customer-intelligence-core/pull/34)) | `train.csv`, `validation.csv`, `test.csv`, classés `synthetic` selon le rapport T01 | Convertir `output/telco_clean.csv` en `telco_clean.parquet` avec `output/dictionnaire_donnees.csv`. Conserver le CSV nettoyé, le dictionnaire et le rapport comme pièces d'accompagnement. Déposer `telco_validation.csv` sous `provenance` pour la validation CLV (T13), en dehors des tables Silver `data` utilisées pour l'entraînement. |
| KKBox ([T02](https://github.com/pfa-customer-intelligence/customer-intelligence-core/pull/33)) | `members_v3.csv`, `train_v2.csv`, `transactions_v2.csv`, `user_logs_v2.csv` | `members_clean.parquet`, `train_clean.parquet`, `transactions_clean.parquet`, `user_logs_clean.parquet`. Conserver `reports/manifeste_sources.csv` et les rapports de qualité. |
| AmEx ([T03](https://github.com/pfa-customer-intelligence/customer-intelligence-core/pull/32)) | `raw/train_data.csv`, `raw/train_labels.csv` et la copie `interim/train_data.parquet` si fournie | `silver/statements.parquet`, `silver/labels.parquet` et `silver/manifest.json`. |
| Transactions bancaires TTRS ([T04](https://github.com/pfa-customer-intelligence/customer-intelligence-core/pull/31)) | `ttrs.csv.gz` de la révision documentée | `bank_transactions.parquet`, `bank_customers.parquet` et `quality.json`, avec l'attribution et la licence TTRS. |

### Vérifier les fichiers de remise

Passer le rapport du producteur à `put --manifest` pour vérifier les fichiers locaux avant leur dépôt.

| Remise | Bronze, rôle `original` | Silver, rôle `data` |
| --- | --- | --- |
| KKBox | `manifeste_sources.csv`, SHA-256 et tailles | `synthese_exports.csv`, nombre de lignes de chaque Parquet |
| AmEx | `manifest.json`, section `entrees`, SHA-256 et tailles | Le même rapport, section `sorties`, SHA-256 et tailles |
| TTRS | `quality.json`, SHA-256 et taille de l'archive | Le même rapport, section `exports`, SHA-256 et tailles |

Exemple pour le lot AmEx. Adapter les chemins au dossier de remise.

```sh
python storage/transfer.py put bronze amex amex-r1 observed original data/amex/raw/train_data.csv data/amex/raw/train_labels.csv --manifest data/amex/silver/manifest.json
python storage/transfer.py put silver amex amex-r1 observed data data/amex/silver/statements.parquet data/amex/silver/labels.parquet --manifest data/amex/silver/manifest.json
python storage/transfer.py put silver amex amex-r1 observed provenance data/amex/silver/manifest.json
```

La copie Parquet intermédiaire AmEx suit le rôle Bronze `data`. Le rapport déclare les empreintes des CSV bruts et des deux Parquet Silver. Le rapport Silver KKBox déclare uniquement les nombres de lignes. Vérifier que les quatre Parquet KKBox ont bien été générés par l'exécution du notebook livrée par T02.

Pour Telco, depuis la racine, adapter le chemin `data/telco` au dossier de remise. Le convertisseur reprend les types de T01, notamment le code postal et l'identifiant au format texte. Il utilise uniquement le CSV nettoyé, affiche son nombre de lignes et son SHA-256, et refuse l'écriture si `--lignes-attendues` ne correspond pas au rapport T01 (7 043 lignes dans `quality_report.md`). T01 ne publie aucun manifeste d'empreintes : la provenance Telco repose donc sur l'empreinte calculée par T05 au moment de la conversion et du dépôt. Les types du dictionnaire (`str`, `int64`, `float64`) sont ceux écrits par pandas 3, fixé par T01 ; un dictionnaire produit avec pandas 2 (`object`) est refusé.

```sh
python storage/convert_telco.py data/telco/output/telco_clean.csv data/telco/output/dictionnaire_donnees.csv data/telco/telco_clean.parquet --lignes-attendues 7043
python storage/transfer.py put silver telco telco-r1 synthetic data data/telco/telco_clean.parquet
python storage/transfer.py put silver telco telco-r1 synthetic provenance data/telco/output/telco_clean.csv data/telco/output/dictionnaire_donnees.csv data/telco/output/telco_validation.csv data/telco/quality_report.md
```

Exécuter les vérifications de compatibilité des rapports et de la conversion Telco avec `python -m unittest discover -s storage -v`.

## Test d'intégration MinIO

`storage/test_integration.py` démarre MinIO avec `storage/compose.yaml` dans un projet Compose isolé (ports hôte 19000 et 19001, volume dédié), dépose un petit CSV synthétique en Bronze avec `transfer.py put`, vérifie l'idempotence, la taille et les métadonnées de provenance (`sha256`, `source`, `batch`, `origin`, `role`), le relit avec `transfer.py get` et compare contenu et SHA-256. Il arrête ensuite MinIO, le redémarre, rejoue `minio-init` et relit l'objet pour vérifier la persistance. Les conteneurs et le volume du test sont supprimés à la fin, même en cas d'échec. Il lit les identifiants dans le `.env` de la racine, créé à partir de `.env.example` et jamais commité. Sans `T05_MINIO_INTEGRATION=1`, il est ignoré.

Depuis la racine, avec Docker démarré et les dépendances installées :

```sh
T05_MINIO_INTEGRATION=1 python -m unittest discover -s storage -v
```

`T05_TEST_API_PORT` et `T05_TEST_CONSOLE_PORT` changent les ports du test, `T05_ENV_FILE` le fichier d'identifiants.

Les exports réels restent hors Git. Vérifier les conditions d'accès et la validation du groupe avant leur mise à disposition. Le test de dépôt et de relecture peut être exécuté avec des fixtures synthétiques jusqu'à réception des quatre remises validées.