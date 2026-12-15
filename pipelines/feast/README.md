# T10 — Variables Feast

Le premier contrat couvre le comportement KKBox et produit une extraction Parquet par client et par instant de prédiction. Apprentissage et scoring par lot utilisent la même vue Feast hors ligne. L’instant de disponibilité du snapshot est le timestamp Feast.

[Contrat de données et de scoring v1](../../docs/contracts/kkbox-feast-v1.md)

## Variables v1

| Nom | Fenêtre et calcul |
| --- | --- |
| `transaction_count_30d` | Nombre de transactions présentes sur les 30 jours UTC entiers précédant le jour du scoring |
| `paid_amount_30d` | Somme de `actual_amount_paid` sur cette fenêtre, dans l’unité de la source |
| `listening_days_30d` | Nombre de jours avec un journal visible dans la fenêtre |
| `listening_seconds_30d` | Somme de `total_secs` sur la fenêtre |

En l’absence d’observation, la variable reste manquante. La clé `kkbox:<msno>` vient de T06. Une demande contient `customer_key` et `prediction_at`, avec fuseau. Un snapshot contient `customer_key`, `observed_through`, `available_at`, `batch_id` et les quatre variables ci-dessus. L’extraction restitue la demande, les quatre variables, le lot du snapshot et `feature_version` = `kkbox_behavior_v1`. La cible est jointe en aval. Un snapshot peut correspondre à une prédiction si `observed_through <= available_at <= prediction_at` et s’il a au plus un jour.

## Reproduire

Avec Python 3.12, depuis la racine. Utiliser des fichiers Parquet hors du dépôt.

```sh
python -m pip install -r pipelines/feast/requirements.txt
python -m unittest pipelines.feast.test_extract -v
python -m pipelines.feast.extract --requests ../data/features/requests.parquet --snapshots ../data/features/snapshots.parquet --output ../data/features/extraction.parquet
```

Pour une extraction depuis Gold, remplacer `--snapshots …` par `--gold` et renseigner les variables `POSTGRES_*` indiquées dans [T08](../dbt/README.md). La lecture utilise les vues KKBox de T08 et le lot publié dans T09, dans une transaction en lecture seule. Les labels restent dans le jeu de données de T11.

## Recette en attente

Les vues Gold ne montrent que le dernier lot publié. La lecture Gold laisse les variables manquantes pour les dates antérieures à sa publication. Le mode snapshots permet une relecture historique, à condition de disposer de snapshots dont la date de disponibilité est justifiée. Un export moderne ne constitue pas une preuve de disponibilité en 2017. Il reste à valider le raccordement au Gold partagé, les cohortes et dates de coupure KKBox, ainsi que la politique de fraîcheur avant la recette. Telco ne fournit pas d’historique prédictif daté comparable.
