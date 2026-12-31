# T06 — Import reproductible

Importe les lots Silver déposés par T05 dans MinIO vers la zone de dépôt PostgreSQL `staging`, et trace chaque lot, chaque erreur et chaque répétition dans le registre `ingestion`. Importer deux fois le même lot ne double aucune donnée.

## Ce qui est fourni

| Fichier | Rôle |
| --- | --- |
| `ingest.py` | Ligne de commande : `import`, `status`, `errors`, `purge` |
| `importer.py` | `run_import(...)`, point d'entrée appelable par Airflow (T09) ; registre, dédoublonnage, chargement transactionnel |
| `contract.py`, `contracts/*.yaml` | Contrat de chaque source : colonnes, types, clés, valeurs autorisées, relations |
| `objectstore.py` | Lecture des lots dans MinIO (réutilise `storage/transfer.py` de T05) ou dans un dossier local pour les essais |
| `schema.sql` | Schémas `ingestion` (registre) et `staging` (zone de dépôt) |
| `compose.yaml` | PostgreSQL local |
| `test_ingest.py` | Tests, dont ceux qui démontrent le critère de la fiche |

Règles complètes : [`docs/contracts/ingestion-staging.md`](../../docs/contracts/ingestion-staging.md).

## Choix de l'adaptateur

Les quatre sources sont des fichiers Parquet produits par T01 à T04 et rangés dans MinIO par T05. Airbyte n'a pas de connecteur utile pour ces fichiers (cahier des charges, section 5.1) : l'import est donc un adaptateur fichier en Python. Le rejeu d'événements par Kafka relève de T07, les transformations dbt vers Gold de T08.

## Démarrer

Depuis la racine du dépôt, avec Docker Compose v2, Python 3.11 ou ultérieur, et le stockage T05 démarré avec des lots déposés.

1. Dans `.env`, renseigner `POSTGRES_USER`, `POSTGRES_PASSWORD` (mot de passe long) et, si besoin, `POSTGRES_DB`, en plus des variables MinIO de T05.
2. Démarrer PostgreSQL et installer les dépendances :

```sh
docker compose --env-file .env -f pipelines/ingestion/compose.yaml up -d --wait
python -m pip install -r pipelines/ingestion/requirements.txt
```

Les schémas `ingestion` et `staging` sont créés automatiquement au premier import (le script `schema.sql` est rejouable).

## Importer un lot

L'identifiant de lot est celui utilisé au dépôt avec `storage/transfer.py` (par exemple `amex-r1`, `telco-r1`).

```sh
python pipelines/ingestion/ingest.py import amex amex-r1
python pipelines/ingestion/ingest.py import telco telco-r1
```

L'import télécharge les Parquet du lot (rôle `data`), vérifie leur SHA-256 contre la clé de stockage, le manifeste du producteur (KKBox `synthese_exports.csv`, AmEx `manifest.json`, TTRS `quality.json` ; Telco n'en a pas), puis le schéma de chaque table, puis charge tout dans une seule transaction.

Chaque table de dépôt reçoit une colonne technique `customer_key` (`<source>:<identifiant client>`). Un fichier ne peut pas avoir de colonne de ce nom, sauf si son contrat déclare qu'il fournit déjà la clé (`customer_key_column`, cas de Telco depuis T01) : la valeur de chaque ligne doit alors être exactement `<source>:<identifiant client>` (`telco:<Customer ID>`), sinon la ligne est rejetée (`customer_key_mismatch`), et la valeur contrôlée est celle écrite dans `customer_key`.

| Option | Effet |
| --- | --- |
| `--max-reject-ratio 0.01` | Tolère 1 % de lignes rejetées (défaut 0 : un rejet bloque le lot) |
| `--no-manifest` | Ne vérifie pas le manifeste (déconseillé) |
| `--reject-sample-limit N` | Nombre de rejets détaillés conservés par fichier (défaut 1000 ; les compteurs restent exacts) |
| `--work-dir DOSSIER` | Dossier des téléchargements temporaires : prévoir la taille cumulée des Parquet du lot |
| `--local-store DOSSIER` | Lire `<dossier>/silver/<clé>` au lieu de MinIO (essais) |

## Suivre, relancer, consulter les erreurs

```sh
python pipelines/ingestion/ingest.py status
python pipelines/ingestion/ingest.py errors amex amex-r9
```

| Situation | Résultat |
| --- | --- |
| Même lot relancé | « Ignoré (déjà importé) », code de sortie 0, aucune ligne ajoutée, tentative `skipped_duplicate` |
| Mêmes fichiers sous un autre identifiant de lot | Ignoré, la tentative renvoie au lot d'origine |
| Même identifiant de lot, contenu différent | Refus, code de sortie 1 ; utiliser un nouvel identifiant |
| Gros lot | Les statistiques des tables chargées sont calculées (`ANALYZE`) avant les contrôles : sans elles, les requêtes suivantes peuvent partir sur un plan qui ne finit pas |
| Import interrompu (processus tué, statut resté `running`) | Aucune ligne publiée ; relancer la même commande. PostgreSQL abandonne l'ancienne requête en 5 s environ ; juste après l'arrêt, un refus « déjà en cours » demande seulement de relancer |
| Lot en échec (statut `failed`) | Aucune ligne publiée ; corriger puis relancer la même commande |
| Besoin de recharger un lot déjà réussi (nouveau code de traitement) | `ingest.py purge <source> <lot>` puis `import` : le lot repasse par le registre |

En SQL : `ingestion.v_errors` (lots, fichiers et contrôles en échec, refus), `ingestion.rejects` (lignes rejetées), `ingestion.attempts` (toutes les exécutions), `ingestion.v_current_batches` (dernier lot réussi par source, point d'entrée de T08).

## Depuis Airflow (T09)

```python
from importer import run_import, dsn_from_environment
from objectstore import MinioStore

result = run_import(MinioStore(), dsn_from_environment(), "amex", "amex-r1")
# result.status : "loaded" ou "skipped_duplicate" ; ImportBlocked / ImportConflict en cas de refus
```

## Tests

```sh
python -m unittest discover -s pipelines/ingestion -v
```

Sans base, seuls les tests de contrat, de règles, d'empreinte et de lecture du stockage tournent (les autres sont ignorés). Pour les 18 tests qui utilisent PostgreSQL, fournir un rôle autorisé à créer une base ; chaque exécution crée puis supprime sa propre base :

```sh
T06_POSTGRES_ADMIN_DSN="host=localhost port=5432 user=<rôle> password=<mot de passe> dbname=postgres" \
  python -m unittest discover -s pipelines/ingestion -v
```

## Critères de la fiche T06

| Critère | Preuve |
| --- | --- |
| Importer deux fois le même lot ne double pas les données | `test_same_batch_twice_does_not_duplicate`, `test_same_files_under_another_batch_id_are_not_loaded_again`, `test_two_concurrent_imports_of_the_same_batch_load_once` |
| Les lots sont tracés | `test_lineage_and_current_batch_view` (lot, origine, version dans chaque ligne et dans le registre) |
| Les erreurs sont consultables | `test_schema_violation_blocks_everything_and_is_consultable`, `test_row_rejects_are_counted_listed_and_block_by_default`, `test_corrupted_object_is_detected`, `test_manifest_mismatch_and_missing_manifest_block` |
| Un échec ne laisse pas de données partielles et se reprend | `test_failure_in_second_file_leaves_no_row_from_first_file`, `test_blocking_relation_check_rolls_back` |
| Populations séparées (DAT-01) | `test_homonymous_customers_stay_distinct_between_sources` |

## Hypothèses et limites

- **Vérifié** avec des fichiers Parquet synthétiques, un stockage dans un dossier local, un client MinIO simulé, PostgreSQL 16.16 installé directement et l'image `postgres:16.4` du `compose.yaml` (suite complète : 27 tests, dont 18 sur la base). **Non vérifié** : contre un vrai MinIO de T05 et sur les vrais exports.
- Les contrats Telco, KKBox, AmEx et TTRS sont écrits d'après les dictionnaires et contrats de T01 à T04, sans les vrais Parquet. Lancer un premier import de chaque source et corriger les contrats si un type ou une colonne diffère. Les clés de `exports` du manifeste TTRS sont supposées être les noms de fichiers, comme le suppose `storage/handoff.py`.
- Les types sont contrôlés par catégorie (entier, nombre, texte, date, booléen), pas à la largeur exacte. Les tables `staging` reprennent le type exact du fichier ; un changement de type ou de colonnes entre deux lots est bloqué.
- Mesure sur un fichier synthétique de 100 000 relevés de 193 colonnes : environ 12 s, pic mémoire environ 700 Mo. Le volume complet (AmEx 5,5 millions de relevés, KKBox 18 millions de journaux) n'a pas été essayé : prévoir de l'espace disque pour les téléchargements et pour la table temporaire, et ajuster `--work-dir`.
- Le seuil de rejet par défaut (0) n'est pas une valeur validée. Il reste à fixer par le groupe.
- Les lots s'accumulent dans `staging` (un `_batch_pk` par lot) ; le choix du lot lu par Gold revient à T08.
- Visualisations et export à régénérer : sans objet, T06 ne produit ni figure ni jeu de données.
