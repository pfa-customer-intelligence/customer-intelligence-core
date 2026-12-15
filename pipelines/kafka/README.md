# T07 — Rejeu Kafka

Un producteur relit les tables Silver en ordre chronologique et publie des événements dans Kafka. Un consommateur les écrit dans PostgreSQL (`events.customer_events`), conserve sa progression et isole les messages invalides. Contrat : `docs/contracts/events-envelope.md`.

## Événements rejouables

| Source | Table | Type d'événement | Date d'événement |
| --- | --- | --- | --- |
| kkbox | `transactions` | `payment` | `transaction_date` |
| kkbox | `user_logs` | `activity` | `date` |
| amex | `statements` | `statement` | `S_2` |
| bank | `transactions` | `bank_transaction` | `transaction_date` |

Telco n'est pas rejouée : l'export n'a ni historique ni date par ligne. Les noms de colonnes sont dans `events.py` et suivent les Silver T02 à T04 ; ils restent provisoires tant que le contrat commun (issue #36) n'est pas arrêté.

## Démarrer

Depuis la racine du dépôt. Le consommateur écrit dans PostgreSQL : démarrer celui de T06 (son compose) ou tout PostgreSQL joignable avec `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER` et `POSTGRES_PASSWORD` du `.env`. Le schéma `events` est créé au premier lancement.

```sh
docker compose --env-file .env -f pipelines/kafka/compose.yaml up -d --wait
python -m pip install -r pipelines/kafka/requirements.txt
```

Récupérer d'abord les Parquet Silver avec `storage/transfer.py get`, dans un dossier local. Dans les exemples, `PFA_DATA_DIR` désigne ce dossier de données local : il contient les Parquet Silver récupérés (par exemple `bank/silver`) et les points de reprise du producteur.

## Rejouer et consommer

```sh
# producteur : un jour d'événements par seconde, avec point de reprise
python pipelines/kafka/producer.py bank transactions --input-dir "$PFA_DATA_DIR/bank/silver" \
  --from 2019-01-01 --to 2019-03-31 --speed 86400 --batch-id bank-r1 --checkpoint "$PFA_DATA_DIR/bank-replay.json"

# consommateur : s'arrête après 10 s sans message (--follow pour continuer)
python pipelines/kafka/consumer.py consume --sources bank
```

| Option du producteur | Effet |
| --- | --- |
| `--from`, `--to` | Plage de jours, bornes incluses |
| `--speed N` | N secondes d'événements par seconde réelle (86400 : un jour par seconde). 0 : sans limite |
| `--window-days` | Taille des fenêtres de tri (7 par défaut) |
| `--payload-columns a,b` | Limiter le contenu utile (utile pour AmEx, 190 variables) |
| `--max-events` | S'arrêter après N événements ; la relance continue |
| `--checkpoint FICHIER` | Reprise après arrêt ; `--restart` pour recommencer |

| Besoin | Commande |
| --- | --- |
| Lister les rejets non résolus | `python pipelines/kafka/consumer.py rejects` |
| Revalider les rejets avec le contrat actuel | `python pipelines/kafka/consumer.py retry-rejects` |
| Enregistrer un message corrigé | `python pipelines/kafka/consumer.py repair ID_REJET corrige.json` |

## Ce que garantit le rejeu

| Situation | Résultat |
| --- | --- |
| Arrêt du consommateur à n'importe quel moment, puis reprise | Aucun événement perdu ni doublé : effets et progression sont validés dans la même transaction. |
| Producteur arrêté puis relancé (avec ou sans point de reprise) | Les messages renvoyés ont le même `event_id` : un seul effet côté consommateur, répétitions comptées. |
| Même événement reçu deux fois | Un seul effet. |
| Message invalide | Rejeté avec sa règle, message d'origine conservé, consommation poursuivie. Un rejet est repris ou corrigé et reste tracé. |
| Événement tardif | Conservé, marqué `is_late`. |
| Événement rejoué ou synthétique | Identifiable par `origin`, `is_simulated`, `batch_id`. |
| Événement d'une source dans le sujet d'une autre | Rejeté (`source_topic_mismatch`). |

## Tests

Sans base : contrat, identifiants stables, ordre chronologique, vitesse, reprise du producteur. Avec `PFA_TEST_DSN` (base jetable, le test supprime le schéma `events`) : consommateur, avec un broker en mémoire.

```sh
PFA_TEST_DSN="host=localhost port=5432 dbname=postgres user=... password=..." \
  python -m unittest discover -s pipelines/kafka -v
```

Les mêmes scénarios tournent sur un vrai Kafka avec `T07_KAFKA_INTEGRATION=1` (broker démarré, sujets jetables supprimés à la fin).

## Limites

- **Le test sur un vrai Kafka n'a pas encore été exécuté** : le poste de développement n'avait pas Docker. Le code Kafka (`broker.py`) est vérifié seulement pour la configuration et l'assignation. Lancer `T07_KAFKA_INTEGRATION=1` avant de valider la tâche. Le compose (`apache/kafka:3.9.0`) est aussi à tester.
- La progression est conservée dans PostgreSQL, pas dans Kafka. Si Kafka supprime des messages par rétention, le consommateur ne le signale pas.
- Un tri par fenêtre charge la fenêtre en mémoire. AmEx (192 colonnes) est lourd : limiter les colonnes ou les dates.
- `kkbox_transactions` sans clé : l'identité repose sur le contenu ; deux lignes identiques deviennent deux événements.
- Livraison « au moins une fois » côté producteur.
- Pas de lecture directe depuis MinIO : utiliser `storage/transfer.py get`.
- Le contrat ajoute `origin` et `batch_id` à l'enveloppe du cahier des charges, et ne pseudonymise pas `customer_id` : à confirmer par le groupe.
