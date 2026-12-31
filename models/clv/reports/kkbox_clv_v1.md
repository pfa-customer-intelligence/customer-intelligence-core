# T33 — CLV KKBox, `clv_v1` avec `kkbox_survival_v1`

Résultats de `models/clv/kkbox.py` ([contrat](../../../docs/contracts/clv-v1.md)). Données **observées** (`data_origin = observed`).

**Cette CLV n'est pas validée** : aucune valeur client de référence n'existe dans KKBox, et les données s'arrêtent le 31/03/2017, donc le revenu des 12 mois suivants n'est pas observable.

## Calcul

`CLV = revenu mensuel × Σ S(T + 30 m) / S(T) × 1,10^(-m/12)`, pour m = 1 à 12, où T est l'ancienneté en jours.

- **Revenu mensuel** : dernière transaction non annulée, `actual_amount_paid × 30 / payment_plan_days`, supposé constant.
- **Survie** : [modèle KKBox](../../survival/reports/kkbox_survival_v1.md), empreinte `874873186463cdd014e39fb0d9181c0dae729af47f3b8a221d60954ccc341f59`.
- **Date** : 01/04/2017, juste après la fin des données. **Actualisation** : 10 % par an.
- **Unité** : celle de la source, non déclarée. La marge reste nulle : aucun coût n'est fourni.

Entrées : `transactions_clean.parquet` (SHA-256 `977a0871a302de9e6af466eacf3b6bedb29d4f5c50422c10b393ea79e56d9893`) et `members_clean.parquet` (`4d319b2ea2d2cec2dcbf49035dac19dbaa48b836260cb5766d71c315176d0376`).

## Effectifs et motifs

| Abonnés au 01/04/2017 | 1 176 489 |
| --- | ---: |
| **CLV calculée** | **783 534** (66,6 %) |
| Déjà partis une fois, puis revenus (`departed_before`) | 269 783 |
| Date d'inscription inconnue ou invalide (`invalid_tenure`) | 117 097 |
| 12 mois de plus dépassent la durée vue à l'apprentissage (`horizon_beyond_follow_up`) | 6 057 |
| Durée d'abonnement ou montant invalide (`invalid_revenue`) | 18 |

Un tiers des abonnés n'a donc pas de CLV. Ils ne sont pas répartis au hasard : la moyenne ci-dessous ne vaut pas pour tous les abonnés.

## Distribution

| | CLV sur 12 mois |
| --- | ---: |
| Moyenne | 1 114,99 |
| 5 % | 673,03 |
| 25 % | 962,94 |
| Médiane | 1 008,74 |
| 75 % | 1 391,88 |
| 95 % | 1 519,35 |
| Revenu nul, donc CLV nulle | 8 317 abonnés |

Survie moyenne des abonnés où elle est calculée : 87,81 % à 90 jours, 79,10 % à 180 jours, 65,17 % à 365 jours.

## Croisement risque / valeur

`risk_value_v2`, sur les mêmes abonnés et la même date : risque fort si la probabilité de churn atteint 0,5, valeur forte si la CLV dépasse la médiane du lot, **1 008,74**.

| Segment | Abonnés | Part |
| --- | ---: | ---: |
| Risque fort, valeur forte | 5 019 | 0,4 % |
| Risque fort, valeur faible | 7 807 | 0,7 % |
| Risque faible, valeur forte | 288 934 | 24,6 % |
| Risque faible, valeur faible | 325 166 | 27,6 % |
| Non classé | 549 563 | 46,7 % |

Non classés : 293 501 sans CLV, 256 062 sans probabilité de churn (expiration à plus de 30 jours). Le seuil de risque de 0,5 est plus strict que le seuil de décision du modèle de churn (0,2668).

Aucune offre n'en découle : les scores datent de 2017 (`stale_score`) et l'état actuel des abonnés est inconnu.

## Limites

- Le classement dépend surtout du prix de l'abonnement : les montants mensuels de 99 et 149 couvrent à eux seuls 64 % des CLV calculées.
- La survie distingue peu les abonnés à 90 et 180 jours en conditions d'usage ; voir son rapport.
- Un abonné revenu après un départ n'a pas de valeur, alors qu'il en a une en réalité.
- Aucune comparaison avec la CLTV Telco : autre source, autre unité.
