# Défaut de paiement AmEx v2 (T38)

Le modèle prédit un défaut de paiement dans les 120 jours suivant le dernier relevé. Ce n'est pas un churn. [Contrat v2](../../../docs/contracts/amex-default-v2.md), [configuration figée](../configs/amex_default_v2.json), [rapport v1](amex_default_v1.md).

## Résultat

**v2 est adopté.** Sur les mêmes 91 783 clients de test, la PR-AUC passe de 0,8947 à 0,9008, soit +0,0060 (intervalle à 95 % : +0,0052 à +0,0070), et le Brier baisse de 0,0694 à 0,0670.

Le gain est petit, car v1 était déjà bon. Au seuil de chaque modèle, v2 trouve 290 défauts de plus sur 23 766, avec 75 fausses alertes de moins.

## Données

| | |
| --- | --- |
| Relevés | 5 531 451, pour 458 913 clients |
| Relevés par client | de 1 à 13 ; 13 pour 386 034 clients, 1 seul pour 5 120 |
| Variables | 1 442 `amex_default_features_v2`, contre 189 en v1 |
| Partitions | apprentissage 275 347, validation 91 783, test 91 783 : identiques à v1 (graine 42) |
| Défauts | 25,89 % dans chaque partition |

Contrôles des variables, sur les données réelles :

- 458 913 lignes, une par client, les mêmes clients que v1 ;
- les 188 dernières valeurs, le nombre de relevés et la date sont identiques à v1 : 0 différence ;
- 10 clients recalculés en Python depuis le CSV brut, dont un avec un seul relevé : 14 420 valeurs, 0 écart ;
- un test modifie les relevés des autres clients et vérifie que les variables d'un client ne changent pas.

## Protocole

1. **v1 reproduit** avec le même jeu client : ROC-AUC 0,960099, contre 0,960146 dans le rapport v1 (écart 0,00005).
2. **Réglages** dans l'apprentissage seulement, par validation croisée à 3 plis : 30 essais LightGBM et 16 essais XGBoost, sur un échantillon de 40 000 clients, avec un pas de 0,1. XGBoost a eu moins d'essais, car un essai dure environ 95 s contre 20 s.
3. **Familles, algorithmes et moyenne** comparés sur les 275 347 clients d'apprentissage, mêmes 3 plis, avec un pas de 0,05. Dans chaque pli, 10 % de l'apprentissage servent à l'arrêt anticipé ; la mesure se fait sur le pli laissé de côté.
4. **Règle fixée avant les essais** : un ajout est gardé si la PR-AUC gagne au moins 0,0005 en moyenne et progresse sur les 3 plis. Sinon, le choix le plus simple reste.
5. **Configuration enregistrée dans Git** (commit `87b5340`), puis entraînement final. La validation sert à l'arrêt anticipé et au seuil.
6. **Test mesuré une seule fois.**

L'arrêt anticipé s'est déclenché partout. Modèle final : 1 264 arbres XGBoost et 1 318 arbres LightGBM, pour une limite de 6 000. v1 s'était arrêté à sa limite de 300.

## Apport de chaque famille

PR-AUC en validation croisée, avec LightGBM, en tête de la recherche.

| Variables | Nombre | PR-AUC | Gain | Gain par pli | Brier |
| --- | ---: | ---: | ---: | --- | ---: |
| Dernier relevé seul (variables de v1) | 189 | 0,8930 | – | – | 0,0699 |
| + moyennes et extrêmes | 897 | 0,8952 | +0,0022 | +0,0022 ; +0,0022 ; +0,0021 | 0,0690 |
| + évolutions | 1 442 | 0,8962 | +0,0010 | +0,0011 ; +0,0005 ; +0,0013 | 0,0687 |

« Évolutions » regroupe les premières valeurs, les écarts du dernier relevé à la moyenne et au premier, les nombres de valeurs différentes et les durées.

## Choix du modèle

| Modèle, toutes les variables | PR-AUC | Par pli | Log loss | Brier |
| --- | ---: | --- | ---: | ---: |
| LightGBM | 0,89617 | 0,89778 ; 0,89602 ; 0,89472 | 0,22065 | 0,06874 |
| XGBoost | 0,89634 | 0,89778 ; 0,89659 ; 0,89464 | 0,22044 | 0,06868 |
| **Moyenne des deux** | **0,89704** | 0,89858 ; 0,89709 ; 0,89547 | 0,21973 | 0,06843 |

Les deux algorithmes se valent. Leur moyenne gagne 0,0007 sur le meilleur des deux, et progresse sur les 3 plis : elle est gardée. Elle se fait sur les log-cotes, ce qui garde SHAP exact : la contribution d'une variable est la moyenne de ses deux contributions.

## Avant / après, sur le test

| Mesure | Référence logistique | v1 | v2 | v2 − v1 | Intervalle à 95 % |
| --- | ---: | ---: | ---: | ---: | --- |
| **PR-AUC** | 0,8879 | 0,8947 | **0,9008** | +0,0060 | +0,0052 à +0,0070 |
| ROC-AUC | 0,9577 | 0,9601 | 0,9628 | +0,0027 | +0,0024 à +0,0030 |
| Précision | 0,7591 | 0,7786 | 0,7833 | +0,0047 | non calculé |
| Rappel | 0,8666 | 0,8495 | 0,8617 | +0,0122 | +0,0093 à +0,0149 |
| F1 | 0,8093 | 0,8125 | 0,8206 | +0,0081 | +0,0061 à +0,0101 |
| Log loss | 0,2299 | 0,2219 | 0,2146 | −0,0073 | −0,0081 à −0,0064 |
| **Brier** | 0,0715 | 0,0694 | **0,0670** | −0,0024 | −0,0027 à −0,0021 |
| Écart de calibration (ECE) | 0,0103 | 0,0032 | 0,0026 | −0,0007 | non calculé |
| Défauts trouvés dans les 5 % les plus à risque | 19,04 % | 19,11 % | 19,12 % | +0,01 point | non calculé |
| Défauts trouvés dans les 10 % les plus à risque | 36,94 % | 37,07 % | 37,26 % | +0,20 point | non calculé |
| Métrique du concours AmEx | 0,7765 | 0,7869 | 0,7942 | +0,0073 | +0,0044 à +0,0103 |
| Seuil, choisi sur la validation | 0,3469 | 0,4237 | 0,4064 | | |

Intervalles : 1 000 rééchantillonnages des clients avec remise, les deux modèles étant mesurés sur le même tirage.

Dans les 5 % et 10 % les plus à risque, les trois modèles sont près du maximum possible (19,3 % et 38,6 %, car un quart des clients fait défaut). Le gain de v2 vient des clients moins tranchés.

**v1 mesuré ici** est le modèle publié par T35, réentraîné avec le même jeu et les mêmes réglages. Le modèle d'origine, dont le fichier manquait, donnait PR-AUC 0,8948, F1 0,8135 et Brier 0,0693.

**Métrique du concours AmEx** : moyenne du Gini normalisé et de la part des défauts trouvés dans les 4 % les plus à risque, un client sans défaut comptant 20 fois. Un test la compare à un exemple calculé à la main. Elle n'est **pas comparable au classement officiel** : le jeu de test est différent.

| Matrice de confusion | Vrais négatifs | Fausses alertes | Défauts manqués | Défauts trouvés |
| --- | ---: | ---: | ---: | ---: |
| Référence logistique | 61 482 | 6 535 | 3 170 | 20 596 |
| v1 | 62 276 | 5 741 | 3 576 | 20 190 |
| v2 | 62 351 | 5 666 | 3 286 | 20 480 |

### Calibration

Dix groupes de même taille, du moins au plus risqué.

| Groupe | v1 prédit | v1 observé | v2 prédit | v2 observé |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 0,13 % | 0,07 % | 0,08 % | 0,03 % |
| 2 | 0,23 % | 0,07 % | 0,17 % | 0,07 % |
| 3 | 0,39 % | 0,14 % | 0,33 % | 0,14 % |
| 4 | 0,76 % | 0,52 % | 0,66 % | 0,35 % |
| 5 | 1,83 % | 1,70 % | 1,65 % | 1,37 % |
| 6 | 6,04 % | 6,26 % | 5,68 % | 5,97 % |
| 7 | 22,55 % | 23,06 % | 21,59 % | 22,35 % |
| 8 | 52,27 % | 51,62 % | 52,00 % | 52,28 % |
| 9 | 78,75 % | 79,53 % | 80,10 % | 79,90 % |
| 10 | 95,74 % | 95,98 % | 96,40 % | 96,49 % |

## Scores publiés

458 913 clients scorés par lots de 20 000, en 13 min. 130 578 sont au-dessus du seuil ; la probabilité moyenne est de 25,89 %, comme le taux de défaut observé. La somme des contributions SHAP reconstitue la marge à 0,000013 près pour tous les clients. Seules les 10 plus fortes sont gardées par client.

| Partition | Clients | ROC-AUC | PR-AUC | F1 |
| --- | ---: | ---: | ---: | ---: |
| Apprentissage | 275 347 | 0,9721 | 0,9274 | 0,8462 |
| Validation | 91 783 | 0,9610 | 0,8969 | 0,8192 |
| **Test** | 91 783 | **0,9628** | **0,9008** | **0,8206** |

Variables les plus fortes, en contribution absolue moyenne (log-cotes) : `P_2` au dernier relevé 0,326, minimum 0,156 et moyenne 0,124 ; puis `D_44` 0,088, `B_5` 0,086, `D_39` 0,077 et `B_3` 0,076, au dernier relevé.

## Limites

- **Pas de période future.** Tous les derniers relevés sont en mars 2018. Le test mesure d'autres clients du même mois, pas une autre période.
- **Test déjà vu.** Ces 91 783 clients ont servi à mesurer v1. Aucun choix de v2 n'a utilisé leurs labels, mais ce n'est pas un jeu neuf.
- **Scores publiés.** Ils couvrent aussi les clients d'apprentissage et de validation, sur lesquels le modèle paraît meilleur. Seul le test mesure la qualité.
- **Part des réglages.** L'écart avec v1 vient des nouvelles variables, des réglages et de la moyenne des deux modèles. Le tableau des familles isole les variables ; l'effet des réglages seuls sur v1 n'a pas été mesuré.
- **Réglages cherchés sur un échantillon** de 40 000 clients, pas sur tout l'apprentissage.
- **Coût.** L'entraînement final dure 40 min et demande environ 6 Go de mémoire : sur cette machine, il faut arrêter les services de la recette.
- **Variables anonymes.** SHAP montre quelles mesures comptent, sans en donner le sens ni une cause.
