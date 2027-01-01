# T33 — CLV KKBox, `clv_v1` avec `kkbox_survival_v1`

Résultats de `models/clv/kkbox.py` ([contrat](../../../docs/contracts/clv-v1.md)). Données **observées** (`data_origin = observed`).

**La CLV publiée (01/04/2017) ne peut pas être vérifiée** : les données s'arrêtent le 31/03/2017. La même formule a été comparée aux paiements réels à une date passée ([vérification](#vérification-au-01032016)) : le total est presque juste, le classement des abonnés est faible.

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

**Depuis T37**, le risque vient du [churn v2](../../churn/reports/kkbox_churn_v2.md) ; CLV et règle sont les mêmes. Risque fort et valeur forte : 5 399. Risque fort et valeur faible : 6 648. Risque faible et valeur forte : 288 554. Risque faible et valeur faible : 326 325. Non classés : 549 563. Le tableau ci-dessus reste celui de v1.

Aucune offre n'en découle : les scores datent de 2017 (`stale_score`) et l'état actuel des abonnés est inconnu.

## Vérification au 01/03/2016

[`models/clv/kkbox_backtest.py`](../kkbox_backtest.py), T34. Le calcul se place au 01/03/2016 avec les seules transactions antérieures, sur la partition test du modèle, et compare la CLV sur 12 mois aux montants payés du 01/03/2016 au 28/02/2017. Les règles ont été fixées avant le premier calcul ; la formule n'a pas été modifiée ensuite.

**Revenu réel** : somme de `actual_amount_paid` des transactions non annulées, actualisée au même taux de 10 % par an, selon le nombre de jours depuis le 01/03/2016. Un abonnement de plusieurs mois compte en entier à sa date de paiement. Un abonné sans paiement compte pour 0.

Sur 22 037 membres test ayant déjà payé, **12 582 ont une CLV** et sont mesurés ; 1 210 d'entre eux n'ont plus rien payé. Écartés : 7 214 sans abonnement en cours, 2 169 déjà partis une fois, 72 sans revenu mensuel valide.

| | CLV | Revenu mensuel × 12 | Constante |
| --- | ---: | ---: | ---: |
| Moyenne prédite (réelle : 1 204,32) | 1 155,20 | 1 565,87 | 1 204,32 |
| Biais moyen | **-49,12** (-4,1 %) | +361,55 (+30,0 %) | 0 par construction |
| Erreur absolue moyenne (MAE) | **405,36** | 429,48 | 445,49 |
| RMSE | **559,96** | 678,00 | 573,60 |
| Spearman | **0,395** | 0,299 | – |
| Part des 20 % meilleurs retrouvée | **39,5 %** | 32,5 % | – |

La constante est le revenu réel moyen des membres mesurés, inconnu à l'avance : elle est donc avantagée. La MAE de la CLV est inférieure de 17,5 à 31,6 à celle du revenu × 12 (intervalle à 95 %, 1 000 tirages de membres).

| Décile de CLV | CLV moyenne | Payé en moyenne | Sans paiement |
| ---: | ---: | ---: | ---: |
| 1 | 524,43 | 861,16 | 26,5 % |
| 2 | 934,73 | 1 071,71 | 4,3 % |
| 3 | 963,43 | 1 107,71 | 0,2 % |
| 4 | 1 003,69 | 1 088,72 | 5,8 % |
| 5 | 1 126,26 | 1 123,65 | 11,0 % |
| 6 | 1 264,66 | 1 283,83 | 11,2 % |
| 7 | 1 364,95 | 1 266,77 | 16,5 % |
| 8 | 1 417,02 | 1 259,88 | 16,3 % |
| 9 | 1 451,06 | 1 486,87 | 1,7 % |
| 10 | 1 502,47 | 1 493,26 | 2,6 % |

**Lecture.** La CLV est utilisable pour un total ou une moyenne. Elle ne l'est pas pour la valeur d'un abonné : l'erreur moyenne atteint un tiers du revenu réel et ne bat une constante que de 9 %. Le premier décile est fortement sous-estimé.

**Paiements répétés.** Aucune ligne n'est identique à une autre sur toutes ses colonnes : le nettoyage de T02 les avait déjà retirées. Il reste 581 paiements non annulés faits le même jour par un même abonné (176 abonnés, sur 102 724 paiements). Ils diffèrent par le montant, la durée ou l'expiration, et rien ne dit lequel serait en trop : tous sont comptés. N'en garder qu'un par jour donne presque le même résultat (biais -44,40, MAE 402,85, Spearman 0,399).

**Abonnements longs.** Pour les 2 438 abonnés à plus de 31 jours, la CLV étale un montant payé en une fois : MAE 685,86, Spearman 0,041, biais +23,0 %. Leur classement n'a pas de valeur. Pour les 10 144 autres : MAE 337,94, Spearman 0,469, biais -9,1 %.

**Portée.** Les membres mesurés n'ont pas servi à l'apprentissage, mais le modèle a été appris sur d'autres abonnés suivis jusqu'en mars 2017 : il connaît donc la période mesurée. Une vraie prévision serait sans doute un peu moins bonne. Une seule date a été testée.

## Limites

- **La CLV Telco reste non vérifiable** : le jeu ne contient aucun paiement futur.

- Le classement dépend surtout du prix de l'abonnement : les montants mensuels de 99 et 149 couvrent à eux seuls 64 % des CLV calculées.
- La survie distingue peu les abonnés à 90 et 180 jours en conditions d'usage ; voir son rapport.
- Un abonné revenu après un départ n'a pas de valeur, alors qu'il en a une en réalité.
- Aucune comparaison avec la CLTV Telco : autre source, autre unité.
