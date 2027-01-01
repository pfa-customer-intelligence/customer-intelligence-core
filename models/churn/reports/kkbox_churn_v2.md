# T37 — Churn KKBox v2

Résultats de `models/churn/kkbox_v2.py` ([contrat](../../../docs/contracts/kkbox-churn-v2.md), [variables](../../../docs/contracts/kkbox-feast-v2.md)). Données **observées**. [Le rapport de v1](kkbox_churn_v1.md) reste valable et inchangé.

**v2 remplace v1.** Le critère était écrit avant les tests, et v2 le remplit sur les deux.

| Test | PR-AUC v1 | PR-AUC v2 | Rappel v1 | Rappel v2 | F1 v1 | F1 v2 | Brier v1 | Brier v2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A, janvier 2017, jamais utilisé | 0,531 | 0,756 | 0,347 | 0,562 | 0,481 | 0,653 | 0,0374 | 0,0263 |
| B, février 2017, déjà consulté pour v1 | 0,475 | 0,734 | 0,430 | 0,619 | 0,494 | 0,648 | 0,0335 | 0,0234 |

En contactant les 10 % d'abonnés les plus à risque, on trouve 86 % des départs de février avec v2, contre 63 % avec v1.

## Données

- Mêmes fichiers Kaggle que v1 (empreintes dans [son rapport](kkbox_churn_v1.md#données)), mêmes labels `kkbox_churn_label_v1`, mêmes cohortes, un mois d'expiration à la fois.
- 36 variables `kkbox_behavior_v2` : les 4 de v1 et 32 nouvelles. L'âge, le genre et la ville ne sont pas utilisés.
- Les journaux d'écoute ont été relus dans l'archive pour garder les titres : 410 502 905 lignes. Les 16 mois produits ont les mêmes lignes et les mêmes secondes que ceux de v1.
- **4 mois d'apprentissage** à chaque étape, comme v1 : c'est ce qui tient dans 7,8 Go de mémoire.

## Protocole

| Étape | Apprentissage | Validation | Test |
| --- | --- | --- | --- |
| Test A | juin à septembre 2016 : 2 857 713 lignes, 8,49 % de départs | novembre 2016 : 917 698 lignes, 21,23 % de départs | janvier 2017 : 785 791 lignes, 5,92 % de départs |
| Test B | juillet à octobre 2016 : 2 858 907 lignes, 8,85 % de départs | décembre 2016 : 796 474 lignes, 9,55 % de départs | février 2017 : 798 772 lignes, 5,03 % de départs |

L'étape Développement a servi à tout choisir : apprentissage de mars à juin 2016, validation en août, mesure en octobre. Un label sert seulement s'il est connu avant l'étape suivante, comme dans `dataset.partition` ; un test compare les deux.

- 30 essais XGBoost et 30 essais LightGBM, sur 30 % des membres de l'apprentissage. Arrêt anticipé sur la log loss d'août, classement sur la PR-AUC d'octobre. Meilleur XGBoost 0,8756, meilleur LightGBM 0,8749 : **les deux algorithmes se valent**, XGBoost est retenu par la règle annoncée.
- Modèle retenu : 35 arbres de profondeur 9, pas de 0,142. Tous les réglages sont dans [`kkbox_churn_v2.json`](../configs/kkbox_churn_v2.json), enregistré dans Git avant les tests.
- Les tests ont été mesurés une fois. Un premier lancement s'est arrêté pendant l'apprentissage du test A, avant toute mesure : la référence par tranches refusait les lignes sans montant. Seule cette référence a été corrigée ; v2 et sa configuration n'ont pas changé.

**Apprentissage sans une partie du moyen de paiement 39.** La source a environ 75 000 transactions par mois avec ce moyen, mais moins de 2 000 de février à juin 2016. Leurs renouvellements n'apparaissent pas : 99 % de ces abonnés auraient le label « départ » en mars. Leurs expirations de cette période sont retirées de l'apprentissage de v1 et de v2 : 1 691 lignes au test A, aucune au test B. Validations et tests gardent toutes leurs lignes.

**v1 se reproduit.** Même code, mêmes mois : PR-AUC 0,4746, rappel 0,4299, F1 0,4936 (0,4937 publié). L'écart restant, au plus 0,0002, n'a pas été attribué précisément : l'ordre des lignes a changé, et 11 abonnés au plus par mois n'ont plus de valeur.

## Contrôle des fuites

Aucune fuite trouvée.

- **Test automatique** : ajouter des transactions et des écoutes du jour de la demande ou d'après ne change aucune variable. Couper l'historique au jour de chaque demande non plus. Un calcul indépendant, ligne par ligne, donne les mêmes valeurs.
- **10 abonnés tirés au hasard** en octobre 2016, recalculés à partir des lignes brutes : aucun écart sur les 36 variables.
- **Calcul par groupes de membres**, utilisé pour le score de 1 176 489 abonnés : octobre 2016 recalculé ainsi donne les mêmes valeurs, à 3·10⁻⁹ seconde près sur les sommes d'écoute.
- **Chaque variable seule**, petit modèle appris sur le développement :

| Variable seule | PR-AUC août 2016 | PR-AUC octobre 2016 |
| --- | ---: | ---: |
| `payment_method_id` | 0,209 | 0,630 |
| `plan_list_price` | 0,189 | 0,594 |
| `plan_paid_amount` | 0,245 | 0,592 |
| `plan_price_per_day` | 0,244 | 0,591 |
| `paid_amount_30d` | 0,377 | 0,591 |
| `days_since_last_transaction` | 0,233 | 0,582 |
| `days_since_first_transaction` | 0,184 | 0,551 |

Le moyen de paiement seul passe de 0,21 à 0,63. Ce n'est pas une fuite. Le moyen 35 est celui des essais gratuits de 7 jours : 95 % partent, et ils sont plus nombreux en octobre. Il est écrit sur la transaction, donc connu avant la prédiction.

Autre vérification sur octobre 2016 : chez les abonnés payants en renouvellement automatique sans annulation, v2 reste presque aveugle (PR-AUC 0,035 pour 0,5 % de départs). Une fuite aurait rendu ces départs faciles à prédire. Le gain vient surtout des abonnés qui renouvellent à la main (0,36 à 0,52).

## Test A : janvier 2017

785 791 abonnements, 5,92 % de départs.

| Métrique | Tranches de montant | v1 | v2 |
| --- | ---: | ---: | ---: |
| ROC-AUC | 0,8587 | 0,8892 | 0,9542 |
| PR-AUC (précision moyenne) | 0,2567 | 0,5313 | 0,7557 |
| Précision | 0,3845 | 0,7843 | 0,7770 |
| Rappel | 0,2850 | 0,3469 | 0,5625 |
| F1 | 0,3273 | 0,4811 | 0,6526 |
| Log loss | 0,1711 | 0,1424 | 0,0948 |
| Brier | 0,0490 | 0,0374 | 0,0263 |
| Écart de calibration (ECE) | 0,0145 | 0,0077 | 0,0042 |
| Départs trouvés, 5 % les plus à risque | 30,9 % | 47,2 % | 60,8 % |
| Départs trouvés, 10 % les plus à risque | 50,7 % | 66,2 % | 83,9 % |
| Seuil, pris sur la validation | 0,6356 | 0,4484 | 0,4344 |

## Test B : février 2017

798 772 abonnements, 5,03 % de départs. Ce mois avait déjà servi à juger v1 : le test A est la mesure la plus neutre.

| Métrique | Tranches de montant | v1 | v2 |
| --- | ---: | ---: | ---: |
| ROC-AUC | 0,8459 | 0,8799 | 0,9531 |
| PR-AUC (précision moyenne) | 0,2064 | 0,4746 | 0,7337 |
| Précision | 0,3310 | 0,5795 | 0,6799 |
| Rappel | 0,2330 | 0,4299 | 0,6189 |
| F1 | 0,2735 | 0,4936 | 0,6480 |
| Log loss | 0,1609 | 0,1315 | 0,0861 |
| Brier | 0,0453 | 0,0335 | 0,0234 |
| Écart de calibration (ECE) | 0,0167 | 0,0052 | 0,0031 |
| Départs trouvés, 5 % les plus à risque | 29,1 % | 48,5 % | 64,7 % |
| Départs trouvés, 10 % les plus à risque | 49,2 % | 62,6 % | 85,7 % |
| Seuil, pris sur la validation | 0,6515 | 0,2661 | 0,3612 |

## Écarts et décision

1 000 tirages des membres avec remise, mêmes lignes pour les deux modèles.

| Écart v2 moins v1 | Test A | Intervalle à 95 % | Test B | Intervalle à 95 % |
| --- | ---: | ---: | ---: | ---: |
| PR-AUC | +0,2244 | +0,2208 à +0,2282 | +0,2590 | +0,2546 à +0,2633 |
| ROC-AUC | +0,0649 | +0,0638 à +0,0661 | +0,0732 | +0,0719 à +0,0745 |
| F1 | +0,1715 | +0,1677 à +0,1754 | +0,1544 | +0,1503 à +0,1586 |
| Rappel | +0,2156 | +0,2116 à +0,2193 | +0,1890 | +0,1844 à +0,1934 |
| Brier (plus bas = mieux) | −0,0111 | −0,0113 à −0,0109 | −0,0100 | −0,0102 à −0,0099 |
| Log loss (plus bas = mieux) | −0,0476 | −0,0484 à −0,0470 | −0,0454 | −0,0461 à −0,0447 |

**Critère** : PR-AUC meilleure sur A et B avec un intervalle qui exclut 0, et Brier pas moins bon. Rempli partout : v2 est adopté. Ces intervalles mesurent le hasard des membres, pas celui des mois.

| Test | Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |
| --- | --- | ---: | ---: | ---: | ---: |
| A | v1 | 734 805 | 4 441 | 30 397 | 16 148 |
| A | v2 | 731 733 | 7 513 | 20 364 | 26 181 |
| B | v1 | 746 070 | 12 529 | 22 904 | 17 269 |
| B | v2 | 746 895 | 11 704 | 15 310 | 24 863 |

Sur la validation, la PR-AUC passe de 0,940 à 0,975 en novembre 2016 et de 0,628 à 0,723 en décembre.

### Calibration de v2

| Groupe (10 % des abonnés) | A : prédit | A : observé | B : prédit | B : observé |
| --- | ---: | ---: | ---: | ---: |
| 1 (moins à risque) | 0,10 % | 0,33 % | 0,11 % | 0,28 % |
| 2 | 0,11 % | 0,35 % | 0,11 % | 0,26 % |
| 3 | 0,11 % | 0,46 % | 0,11 % | 0,41 % |
| 4 | 0,13 % | 0,42 % | 0,12 % | 0,40 % |
| 5 | 0,17 % | 0,15 % | 0,19 % | 0,24 % |
| 6 | 0,23 % | 0,08 % | 0,29 % | 0,09 % |
| 7 | 0,58 % | 0,39 % | 0,57 % | 0,34 % |
| 8 | 1,41 % | 0,97 % | 1,28 % | 0,88 % |
| 9 | 7,18 % | 6,41 % | 4,81 % | 4,29 % |
| 10 (plus à risque) | 48,20 % | 49,68 % | 42,29 % | 43,11 % |

Les probabilités moyennes sont justes. Chez les abonnés les moins à risque, v2 annonce environ 0,1 % et on observe 0,3 à 0,5 %.

## Apport des variables

Une famille retirée à la fois, sur le développement (test d'octobre 2016), mêmes réglages.

| Famille retirée | Variables restantes | PR-AUC | Écart | Brier | Écart |
| --- | ---: | ---: | ---: | ---: | ---: |
| aucune | 36 | 0,8737 | | 0,0255 | |
| écoute | 21 | 0,8492 | −0,0245 | 0,0281 | +0,0025 |
| historique des transactions | 27 | 0,8586 | −0,0151 | 0,0275 | +0,0019 |
| abonnement en cours | 29 | 0,8718 | −0,0019 | 0,0261 | +0,0006 |
| paiements sur 30 jours | 34 | 0,8736 | −0,0001 | 0,0256 | +0,0001 |
| ancienneté | 34 | 0,8740 | +0,0003 | 0,0259 | +0,0004 |
| canal d'inscription | 35 | 0,8746 | +0,0009 | 0,0256 | +0,0001 |

L'écoute et l'historique portent l'essentiel du gain. Retirer l'ancienneté ou le canal change la PR-AUC de moins de 0,001 et dégrade un peu le Brier : les 36 variables sont gardées.

Variables qui pèsent le plus dans les scores du 01/04/2017 :

| Variable | Nom affiché | Contribution absolue moyenne (log-cotes) |
| --- | --- | ---: |
| `plan_auto_renew` | Renouvellement automatique | 1,083 |
| `payment_method_id` | Moyen de paiement | 0,659 |
| `auto_renew_share` | Part des paiements automatiques | 0,446 |
| `days_since_last_transaction` | Jours depuis la dernière transaction | 0,245 |
| `paid_amount_30d` | Montant payé sur 30 jours | 0,238 |
| `days_since_last_cancel` | Jours depuis la dernière annulation | 0,221 |
| `cancelled_after_last_payment` | Annulation après le dernier paiement | 0,203 |
| `transaction_count_total` | Transactions depuis 2015 | 0,144 |
| `listening_days_90d` | Jours d’écoute sur 90 jours | 0,115 |
| `plan_list_price` | Prix affiché de la formule | 0,105 |
| `plan_paid_amount` | Montant payé pour l’abonnement en cours | 0,097 |
| `days_since_last_listening` | Jours depuis la dernière écoute | 0,083 |

Le montant payé sur 30 jours ne domine plus. Ces contributions décrivent le modèle, pas une cause de départ.

## Dans les conditions du score

Le modèle apprend la veille de l'expiration, mais les scores publiés sont calculés 0 à 30 jours avant. Mesure au 01/10/2016, avec les modèles du développement, avant de figer la configuration :

| Jours avant l'expiration | Abonnés | Départs | PR-AUC v1 | PR-AUC v2 | Brier v1 | Brier v2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 à 30 (tous) | 835 788 | 4,29 % | 0,3269 | 0,5075 | 0,0349 | 0,0288 |
| 0 à 1 | 48 005 | 5,04 % | 0,4755 | 0,7045 | 0,0348 | 0,0260 |
| 2 à 7 | 163 951 | 4,53 % | 0,4340 | 0,6085 | 0,0330 | 0,0267 |
| 8 à 14 | 185 577 | 4,63 % | 0,3549 | 0,5402 | 0,0370 | 0,0297 |
| 15 à 22 | 211 996 | 4,45 % | 0,2945 | 0,4625 | 0,0373 | 0,0313 |
| 23 à 30 | 226 259 | 3,51 % | 0,1863 | 0,3545 | 0,0325 | 0,0279 |

v2 reste meilleur à toutes les distances, mais **les deux modèles sont nettement moins bons loin de l'expiration**. Les mesures des tests A et B valent pour la veille.

## Scores du 01/04/2017, lot `kkbox-r1`

Modèle du test B, sans nouveau réglage : `c759a6ca4e4b41ad86b835158e5b3e96`, SHA-256 `0c72356a7a167210d001ff8ef59af132663aa11260cdb271cdfb07824bb922c5`, code `98863fba67500a87291b1c98902d6c846501e6b9`.

| | v1 | v2 |
| --- | ---: | ---: |
| Abonnés avec une probabilité | 920 427 | 920 427 |
| Probabilité moyenne | 6,19 % | 4,70 % |
| Probabilité médiane | 3,13 % | 0,36 % |
| Classés à risque au seuil du modèle | 42 760 | 33 730 |
| Probabilité d'au moins 50 % | 21 480 | 20 447 |

Seulement 8 621 abonnés dépassent 50 % avec les deux modèles : la liste des abonnés à risque change beaucoup.

Segments risque / valeur, avec la même CLV et la même règle :

| Segment | v1 | v2 |
| --- | ---: | ---: |
| Risque fort, valeur forte | 5 019 | 5 399 |
| Risque fort, valeur faible | 7 807 | 6 648 |
| Risque faible, valeur forte | 288 934 | 288 554 |
| Risque faible, valeur faible | 325 166 | 326 325 |
| Non classés | 549 563 | 549 563 |

## Limites

- **Pas de comparaison avec le classement Kaggle.** Le mois et les règles sont différents : notre log loss ne se compare pas à la sienne.
- Deux mois de test, dans une seule période. Le taux de départ et la part des essais gratuits changent beaucoup d'un mois à l'autre.
- Une partie du résultat vient des essais gratuits, faciles à prédire. Parmi les payants d'octobre 2016, la PR-AUC passe de 0,49 (v1) à 0,68 (v2), contre 0,77 à 0,88 au total.
- Les mêmes membres reviennent d'un mois à l'autre : on mesure la suite dans le temps, pas de nouveaux membres.
- Les compteurs d'historique commencent en 2015 et grandissent avec le temps. Environ 74 000 abonnés au moyen de paiement 39 portent un départ passé qui n'a sans doute pas eu lieu.
- 13,7 % des abonnés sont absents du fichier des membres : canal et date d'inscription inconnus.
- Moyen de paiement et canal sont des identifiants sans ordre, lus comme des nombres par les arbres.
- Les données s'arrêtent le 31/03/2017 : les scores publiés ne peuvent pas être vérifiés.

## Reproduire

Commandes dans le [README](../README.md#version-2-t37).
