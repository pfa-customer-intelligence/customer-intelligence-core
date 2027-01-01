# Contrat T37 — Variables datées KKBox v2

`kkbox_behavior_v2` est la vue de variables, `kkbox_churn_v2` son service Feast hors ligne (`pipelines/feast/feature_definitions.py`). Le calcul est dans `pipelines/feast/kkbox_v2.py`. [La version 1](kkbox-feast-v1.md) reste disponible et inchangée.

Mêmes clés, mêmes instants et mêmes règles que v1 : une ligne par `customer_key, prediction_at`, tout en UTC, `observed_through = available_at = date(prediction_at) 00:00 UTC`.

## Règle de date

**Seules les lignes datées avant le jour de `prediction_at` sont lues.** Une transaction ou une écoute du jour même ou d'après ne change aucune variable : `test_kkbox_v2.py` le vérifie en ajoutant des lignes futures, puis en coupant l'historique au jour de chaque demande.

- Un départ passé n'est compté que si ses 30 jours d'attente sont entièrement observés avant `prediction_at`.
- L'expiration en cours n'est pas une variable. À l'apprentissage, elle tombe toujours le lendemain de la prédiction.
- Le fichier des membres est un état final sans date de mise à jour. Une inscription datée du jour de la demande ou d'après est ignorée.
- L'âge, le genre et la ville ne sont pas utilisés.

## Variables

Toutes sont en Float64, nulles quand la valeur est inconnue.

| Variable | Sens |
| --- | --- |
| **Paiements sur 30 jours (v1)** | |
| `transaction_count_30d`, `paid_amount_30d` | Définition de v1 |
| **Abonnement en cours** | Transaction non annulée qui porte l'expiration la plus lointaine connue |
| `plan_days` | Durée de la formule ; 0 dans la source = absente |
| `plan_list_price` | Prix affiché ; 0 avec un paiement positif = absent |
| `plan_paid_amount` | Montant payé |
| `plan_discount` | Prix affiché moins montant payé ; peut être négatif |
| `plan_price_per_day` | Montant payé divisé par la durée |
| `plan_auto_renew` | 1 si renouvellement automatique |
| `payment_method_id` | Identifiant du moyen de paiement, sans ordre |
| **Historique des transactions** | Depuis le 01/01/2015, début de la source |
| `transaction_count_total`, `cancel_count_total` | Paiements et annulations |
| `churn_count_total` | Départs passés, règle des [labels](kkbox-churn-v1.md) |
| `days_since_last_transaction`, `days_since_last_cancel` | Jours écoulés ; nul si aucun |
| `cancelled_after_last_payment` | 1 si la dernière annulation a lieu le jour du dernier paiement ou après |
| `auto_renew_share` | Part des paiements en renouvellement automatique |
| `plan_change_count`, `price_change_count` | Changements de durée et de prix affiché entre deux paiements connus |
| **Ancienneté** | |
| `days_since_registration` | Depuis l'inscription ; nul si le membre est absent du fichier des membres |
| `days_since_first_transaction` | Depuis la première transaction connue ; plafonné par le début de la source |
| **Écoute** | 7, 30 et 90 jours avant le jour de la demande |
| `listening_days_*d`, `listening_seconds_*d` | Jours actifs et secondes |
| `unique_tracks_*d` | Somme des titres différents de chaque jour ; un titre réécouté un autre jour compte à nouveau |
| `completed_share_*d` | Titres écoutés en entier (`num_100`) sur tous les titres lancés ; nul sans écoute |
| `days_since_last_listening` | Jours depuis la dernière écoute ; nul si aucune en 90 jours |
| `listening_days_change` | Jours actifs des 30 derniers jours moins ceux des 30 précédents |
| `listening_seconds_change` | Écart de secondes entre ces deux périodes, divisé par leur somme (de -1 à 1) ; nul sans écoute |
| **Canal d'inscription** | |
| `registered_via` | Identifiant du canal, sans ordre |

**0 ou nul.** Un abonné présent dans les transactions ou les journaux sans activité dans une fenêtre a 0. Une valeur inconnue reste nulle. Un abonné dont la première ligne date du jour de la demande ou d'après n'a aucune variable. L'extraction v1 lui donnait 0, car elle le reconnaissait à ses lignes futures : 0 à 11 lignes par mois, toutes les autres valeurs de v1 sont identiques. Aucun indicateur d'absence séparé n'est ajouté : les deux algorithmes traitent une valeur nulle comme un cas à part, et les compteurs à 0 portent déjà « jamais annulé » et « aucune écoute ».

## Sources

- `transactions_clean.parquet` et `members_clean.parquet` : `data_prep/kkbox/prepare_full.py` (T33).
- Journaux d'écoute : `data_prep/kkbox/prepare_log_details.py`. T33 n'avait gardé que `total_secs` ; les compteurs de titres demandent de relire l'archive. Les 16 mois produits ont les mêmes lignes et les mêmes secondes que ceux de T33.

## Limites connues

- **Trou de la source.** Le moyen de paiement 39 a environ 75 000 transactions par mois, mais moins de 2 000 en octobre 2015 et de février à juin 2016. Les renouvellements de ces mois ne sont pas observables. Ces abonnés portent ensuite un départ passé qui n'a sans doute pas eu lieu.
- Les compteurs d'historique grandissent avec le temps, car la source commence en 2015.
- La sortie a la forme de l'extraction T10 mais ne passe pas par `extract.py` : chaque demande reçoit le calcul fait à son propre jour. Un test vérifie que Feast rend les mêmes valeurs.
