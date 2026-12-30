# T32 — CLV Telco

Résultats de `models/clv/telco.py` ([contrat](../../../docs/contracts/clv-v1.md)) avec le modèle de survie `eb2c1aaf911a446da6f7bf3925164696` ([rapport](../../survival/reports/telco_survival_v1.md)). Telco est un jeu **fictif** (`data_origin = synthetic`).

**Cette CLV n'est pas validée.** Elle n'est comparée qu'à une autre estimation, et l'accord est faible.

## Effectifs

| Résultat | Clients |
| --- | ---: |
| CLV calculée | 3 860 |
| Client déjà parti (`already_churned`) | 1 869 |
| Horizon au-delà du suivi (`horizon_beyond_follow_up`) | 1 314 |
| Total | 7 043 |

Un client sans CLV garde une valeur vide et son motif, jamais 0.

## Distribution (unité de la source, 12 mois, actualisation 10 %)

| Minimum | 5 % | 25 % | Médiane | Moyenne | 75 % | 95 % | Maximum |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 121,02 | 210,54 | 237,87 | 598,06 | 595,47 | 852,28 | 1 122,55 | 1 323,63 |

Somme : 2 298 530,69.

## Comparaison avec la CLTV d'IBM (test, 787 clients comparés)

| Mesure | Avant (v1, avec `Offer`) | Après (v2, sans `Offer`) |
| --- | ---: | ---: |
| Corrélation de Spearman | 0,0938 | 0,0910 |
| Recouvrement des 20 % du haut | 23,4 % | 22,2 % |
| CLV moyenne (tous les clients calculés) | 582,65 | 595,47 |
| CLV médiane | 580,90 | 598,06 |

Le hasard donnerait environ 20 % de recouvrement. Les deux classements n'ont donc presque rien en commun, avec ou sans la fuite.

Les deux grandeurs ne mesurent pas la même chose :

- notre CLV est un **revenu attendu sur 12 mois** : frais mensuels × probabilité de rester, actualisés. Elle suit presque entièrement les frais mensuels (Spearman 0,96) ;
- la CLTV est une **estimation d'IBM dont la formule n'est pas publiée**. Elle suit peu les frais mensuels (0,11) et un peu l'ancienneté (0,25).

La formule n'a pas été modifiée pour améliorer cette corrélation.

## Limites

- Revenu et non marge : aucun taux de marge n'est fourni.
- Les 1 314 clients les plus anciens n'ont pas de CLV : le suivi s'arrête à 72 mois.
- Aucune valeur réelle observée ne permet de vérifier la CLV.
