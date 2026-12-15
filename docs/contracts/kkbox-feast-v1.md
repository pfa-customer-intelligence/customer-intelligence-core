# Contrat proposé T10/T11 — Variables datées KKBox v1

`kkbox_behavior_v1` est la vue de variables Feast, et `kkbox_churn_v1` son service hors ligne. La clé `customer_key` est une chaîne de la forme `kkbox:<msno>`, produite par T06. La demande et la sortie ont une ligne unique par couple `customer_key, prediction_at`.

| Colonne de sortie | Type et sens |
| --- | --- |
| `customer_key` | Chaîne, clé source |
| `prediction_at` | Timestamp UTC, instant auquel la décision est prise |
| `transaction_count_30d` | Float64 nullable, nombre de transactions |
| `paid_amount_30d` | Float64 nullable, somme dans l’unité de la source |
| `listening_days_30d` | Float64 nullable, jours avec activité enregistrée |
| `listening_seconds_30d` | Float64 nullable, somme en secondes |
| `batch_id` | Chaîne nullable, lot Gold du snapshot retenu |
| `feature_version` | Chaîne, `kkbox_behavior_v1` |

Un snapshot a deux dates UTC. `observed_through` marque la fin exclusive de l’observation et `available_at` l’instant où ses valeurs étaient connues. Feast recherche le dernier snapshot avec `available_at <= prediction_at`, sur une durée d’un jour pour cet essai. Une correction tardive conserve son instant réel de disponibilité. Le calcul Gold prend les 30 jours UTC entiers précédant la date de prédiction et vérifie la publication du lot avant de l’utiliser. Une demande sans correspondance conserve sa clé et sa date, avec des variables nulles.

Les cibles, les expirations et les instants où les labels deviennent connus sont fournis à T11 dans un fichier indépendant de l’extraction. La date de coupe KKBox, les cohortes, la fraîcheur acceptable et la relecture historique Gold sont à valider avant la recette.
