# T32 — CLV Telco, survie avec entrée retardée

Résultats de `models/clv/telco.py` ([contrat](../../../docs/contracts/clv-v1.md)) avec le modèle de survie `c2bfd117834b430abc6f0716df3c116a` ([rapport](../../survival/reports/telco_survival_v2.md)). Telco est un jeu **fictif** (`data_origin = synthetic`).

**Cette CLV n'est pas validée.** Elle n'est comparée qu'à une autre estimation, et l'accord est faible.

## Effectifs

| Résultat | Clients |
| --- | ---: |
| CLV calculée | 3 860 |
| Client déjà parti (`already_churned`) | 1 869 |
| Horizon au-delà du suivi (`horizon_beyond_follow_up`) | 1 314 |
| Total | 7 043 |

Un client sans CLV garde une valeur vide et son motif, jamais 0.

## Avant et après la correction de la survie

La formule n'a pas changé. Seule la survie change : le modèle précédent comptait les clients à risque depuis le mois 0 et sous-estimait les départs ([explication](../../survival/reports/telco_survival_v2.md#pourquoi-une-nouvelle-version--troncature-à-gauche)).

| CLV sur 12 mois, actualisation 10 %, unité de la source | Avant | Après |
| --- | ---: | ---: |
| Minimum | 121,02 | 81,96 |
| 5 % | 210,54 | 163,92 |
| 25 % | 237,87 | 223,05 |
| Médiane | 598,06 | 404,18 |
| Moyenne | 595,47 | 459,63 |
| 75 % | 852,28 | 652,29 |
| 95 % | 1 122,55 | 940,57 |
| Maximum | 1 323,63 | 1 298,75 |
| Somme | 2 298 530,69 | 1 774 185,31 |

La CLV moyenne baisse de 23 % : les clients risqués étaient surévalués.

La médiane (404,18) sert de seuil de valeur à la règle [`risk_value_v2`](../../../docs/contracts/segmentation-v1.md).

| Segment risque / valeur | `risk_value_v1` (seuil 0) | `risk_value_v2` (médiane) |
| --- | ---: | ---: |
| Risque fort, valeur forte | 368 | 57 |
| Risque fort, valeur faible | 0 | 311 |
| Risque faible, valeur forte | 3 492 | 1 873 |
| Risque faible, valeur faible | 0 | 1 619 |
| Non classé | 3 183 | 3 183 |

Le risque et la valeur sont liés : la CLV contient déjà la probabilité de rester. Un client très risqué a donc rarement une CLV forte.

## Comparaison avec la CLTV d'IBM (test, 787 clients comparés)

| Mesure | Avant | Après |
| --- | ---: | ---: |
| Corrélation de Spearman | 0,0910 | 0,1215 |
| Recouvrement des 20 % du haut | 22,2 % | 27,8 % |

Le hasard donnerait environ 20 % de recouvrement. L'accord reste faible.

Les deux grandeurs ne mesurent pas la même chose :

- notre CLV est un **revenu attendu sur 12 mois** : frais mensuels × probabilité de rester, actualisés. Elle suit surtout les frais mensuels (Spearman 0,81), puis l'ancienneté (0,49) ;
- la CLTV est une **estimation d'IBM dont la formule n'est pas publiée**. Elle suit peu les frais mensuels (0,11) et un peu l'ancienneté (0,25).

La formule n'a pas été modifiée pour améliorer cette corrélation.

## Limites

- La CLV prolonge sur 12 mois un risque mesuré sur un seul trimestre, et le modèle de survie sous-estime encore les départs : elle est probablement trop haute.
- Revenu et non marge : aucun taux de marge n'est fourni.
- Les 1 314 clients les plus anciens n'ont pas de CLV : le suivi s'arrête à 72 mois.
- Aucune valeur réelle observée ne permet de vérifier la CLV.
