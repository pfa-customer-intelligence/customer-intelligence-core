# T33 — Churn KKBox v1

Résultats de `models/churn/train.py` ([contrat](../../../docs/contracts/kkbox-churn-v1.md)). Données **observées** (`data_origin = observed`).

**XGBoost fait mieux qu'une règle simple sur le montant payé.** Sur le test (5,03 % de départs), le gain est modeste pour classer les abonnés, ROC-AUC 0,8799 contre 0,8459, et net pour repérer les départs : PR-AUC 0,4746 contre 0,2064, F1 0,4937 contre 0,2735. Au seuil choisi, il trouve 43 % des départs, et 58 % de ses alertes sont justes.

## Données

Source : Kaggle, compétition `kkbox-churn-prediction-challenge`.

| Fichier | Lignes | SHA-256 | Identique à T02 |
| --- | ---: | --- | --- |
| `train.csv` | 992 931 | `14140a13139b9952686a85b70378c106da4cef43180a3cd50a2962ce64724767` | non utilisé par T02 |
| `train_v2.csv` | 970 960 | `1f7590a3467174f5a147db3fb85dd1393074b6c13da0fd6e70af31bf37dee5cc` | oui |
| `members_v3.csv` | 6 769 473 | `5bacf7d28ee97b7f017feca8650f84169cfcd97bad8995e81344c41e31989edd` | oui |
| `transactions.csv` | 21 547 746 | `537c269140742fc74b28ba83941dff7b0ca00974dd48b80994948b8917adddef` | non utilisé par T02 |
| `transactions_v2.csv` | 1 431 009 | `1d3015e32ed1661e9cfe813a9779b1b33e9d1d0829f1203633440045d4c6ea36` | oui |
| `user_logs.csv` | 392 106 543 | `32d83038c86f7974b8f346bb7da1876a186248aa42c74a432517e70cf514d729` | non utilisé par T02 |
| `user_logs_v2.csv` | 18 396 362 | `0188c4111de1c4fa4dc3fb6253542f14e142e4d05bbf2f3a4c1c345f0014bdce` | oui |

- Code `6f9b9a0fa3d1b6abdc04529ccf31aece52051ac3`, run MLflow `252441405c7444ed83c48a3629ff2054`, modèle `6ada95eca47200bc647d574125b86b1dedf9fc0b988ae4241307cdc3d9918f44`.
- Variables `kkbox_behavior_v1` : SHA-256 `940b8187be235e57bb57a87d2d69473a01ca3d6fa52c59104229795ce8326a7c`. Labels `kkbox_churn_label_v1` : `e452c5e4726e00a13fe5ede860d7d64cd3dcf73c0dcbe49c13ba4cc758befdb8`.
- 4 variables, calculées sur les 30 jours avant la prédiction.

### Journaux d'écoute

Archive `user_logs.csv.7z` lue en flux, sans écrire le CSV sur le disque, puis réunie à `user_logs_v2.csv` : 410 502 905 lignes lues, 208 686 rejetées selon les règles de T02 (147 193 durées impossibles, 61 493 valeurs négatives), 410 294 219 gardées, aucune clé membre et date en double. Rangées en un Parquet par mois.

Les 27 mois de janvier 2015 à mars 2017 ont des journaux **pour chaque jour**. Aucun mois n'est utilisé sans journaux.

## Cohortes

| Expiration | Partition | Abonnements | Départs | Part |
| --- | --- | ---: | ---: | ---: |
| 2016-07 | apprentissage | 689 906 | 58 723 | 8,51 % |
| 2016-08 | apprentissage | 719 976 | 42 447 | 5,90 % |
| 2016-09 | apprentissage | 794 644 | 94 097 | 11,84 % |
| 2016-10 | apprentissage | 778 263 | 66 074 | 8,49 % |
| 2016-12 | validation | 796 474 | 76 061 | 9,55 % |
| 2017-02 | test | 798 772 | 40 173 | 5,03 % |

Lignes utilisées : 2 858 907 (apprentissage), 796 474 (validation), 798 772 (test). 123 882 lignes d'octobre 2016 sont écartées de l'apprentissage : leur label n'est connu que le jour où la validation commence, ou après. Aucune variable manquante.

**Contrôle des labels** (jamais utilisés comme entrée) :

- Février 2017 contre `train.csv` : 798 334 membres comparés, accord 99,47 %.
- Mars 2017 contre `train_v2.csv` : contrôle **inutilisable**. Les transactions s'arrêtent au 31/03/2017 : 25 358 labels connus sur 801 880, 513 comparables, accord 42,50 %. Ce mois n'est pas utilisé.

## Validation

796 474 abonnements, 9,55 % de départs.

| Métrique | Régression logistique | Tranches de montant | XGBoost |
| --- | ---: | ---: | ---: |
| ROC-AUC | 0,6230 | 0,7908 | 0,8091 |
| PR-AUC (précision moyenne) | 0,4283 | 0,4014 | 0,6278 |
| PR-AUC (trapèzes) | 0,4095 | 0,5327 | 0,6338 |
| Précision | 0,9010 | 0,6349 | 0,7768 |
| Rappel | 0,3701 | 0,4331 | 0,5358 |
| F1 | 0,5246 | 0,5149 | 0,6341 |
| Brier | 0,0685 | 0,0640 | 0,0504 |
| Seuil (F1 maximal sur la validation) | 0,1170 | 0,6515 | 0,2668 |

## Test

798 772 abonnements, 5,03 % de départs.

| Métrique | Régression logistique | Tranches de montant | XGBoost |
| --- | ---: | ---: | ---: |
| ROC-AUC | 0,3965 | 0,8459 | 0,8799 |
| PR-AUC (précision moyenne) | 0,1403 | 0,2064 | 0,4746 |
| PR-AUC (trapèzes) | 0,1341 | 0,3278 | 0,4775 |
| Précision | 0,6639 | 0,3310 | 0,5797 |
| Rappel | 0,1725 | 0,2330 | 0,4299 |
| F1 | 0,2739 | 0,2735 | 0,4937 |
| Brier | 0,0504 | 0,0453 | 0,0335 |
| Seuil (F1 maximal sur la validation) | 0,1170 | 0,6515 | 0,2668 |

### Référence par tranches de montant payé

`models/churn/amount_reference.py`, code `a9854b85be2337070b049d13b49494503d3fb2fe`. **Elle a été ajoutée après lecture du test, comme point de comparaison seulement** : le modèle, son seuil et les scores publiés ne changent pas. Un seul essai, aucun réglage.

La probabilité d'un abonnement est le taux de départ de sa tranche dans l'apprentissage. Montant nul à part, puis déciles des montants positifs de l'apprentissage. Les abonnements ont peu de prix différents : les dix déciles se réduisent à 3 tranches.

| `paid_amount_30d` | Départs, apprentissage | Départs, validation | Départs, test | Abonnements, test |
| --- | ---: | ---: | ---: | ---: |
| 0 | 65,15 % | 63,49 % | 33,10 % | 28 277 |
| plus de 0, jusqu'à 99 | 0,11 % | 3,76 % | 0,35 % | 367 924 |
| plus de 99, jusqu'à 149 | 3,99 % | 4,22 % | 3,89 % | 317 280 |
| plus de 149 | 23,87 % | 22,15 % | 20,14 % | 85 291 |

Le montant payé seul classe donc déjà bien les abonnés. XGBoost ajoute 0,034 de ROC-AUC sur le test (0,018 sur la validation). Au seuil choisi, la référence n'alerte que sur les montants nuls, avec 33,10 % d'alertes justes et 23,30 % des départs trouvés, contre 57,97 % et 42,99 % pour XGBoost.

Ce gain ne vient pas forcément des autres variables : la dernière tranche mélange des montants de 161 à 200 et de 201 à 400, dont les taux de départ sont très différents (voir plus bas), et XGBoost peut les séparer. La comparaison ne permet pas de distinguer les deux effets, et l'incertitude des écarts n'a pas été mesurée.

### Pourquoi la régression logistique échoue

Sa ROC-AUC de 0,3965 est pire que le hasard. Cause vérifiée sur les données : le lien entre montant payé en 30 jours et départ n'est pas linéaire.

| Montant payé en 30 jours | Part des départs, décembre 2016 | Part des départs, février 2017 |
| --- | ---: | ---: |
| 0 | 63,49 % (51 891 abonnements) | 33,10 % (28 277) |
| 1 à 110 | 3,77 % | 0,41 % |
| 111 à 160 | 4,88 % | 4,05 % |
| 161 à 200 | 14,57 % | 16,53 % |
| 201 à 400 | 51,73 % | 46,80 % |

La régression logistique apprend surtout « montant faible, donc départ ». En février 2017, les montants nuls sont plus rares et partent deux fois moins, et l'abonnement le moins cher ne part presque plus : son ordre s'inverse. La battre ne prouve pas l'apport de XGBoost, d'où la référence par tranches.

**Au seuil choisi, le F1 baisse entre la validation et le test**, de 0,6341 à 0,4937, alors que la ROC-AUC monte de 0,8091 à 0,8799. La part de départs passe de 9,55 % à 5,03 %, et le seuil a été choisi sur décembre 2016. La référence par tranches baisse aussi, de 0,5149 à 0,2735. Seuil et modèle n'ont pas été modifiés ensuite.

### Matrices de confusion (test)

| Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |
| --- | ---: | ---: | ---: | ---: |
| Régression logistique | 755 090 | 3 509 | 33 242 | 6 931 |
| Tranches de montant | 739 681 | 18 918 | 30 814 | 9 359 |
| XGBoost | 746 077 | 12 522 | 22 904 | 17 269 |

### Calibration (test, 5 intervalles)

| Modèle | Probabilité moyenne prédite | Départs observés |
| --- | ---: | ---: |
| Régression logistique | 0,068 | 0,048 |
| Régression logistique | 0,333 | 0,904 |
| Régression logistique | 0,552 | 0,390 |
| Régression logistique | 0,687 | 0,111 |
| Régression logistique | 0,987 | 0,281 |
| Tranches de montant | 0,019 | 0,020 |
| Tranches de montant | 0,239 | 0,201 |
| Tranches de montant | 0,652 | 0,331 |
| XGBoost | 0,031 | 0,026 |
| XGBoost | 0,265 | 0,242 |
| XGBoost | 0,492 | 0,483 |
| XGBoost | 0,716 | 0,855 |
| XGBoost | 0,897 | 0,803 |

## Stabilité

5 plis groupés par membre, apprentissage et validation seulement (3 655 381 lignes). Les plis mélangent les mois : cette mesure est plus optimiste qu'un test dans le temps.

| Métrique | Régression logistique | XGBoost |
| --- | ---: | ---: |
| ROC-AUC | 0,6300 ± 0,0033 | 0,9072 ± 0,0013 |
| PR-AUC | 0,4926 ± 0,0042 | 0,7301 ± 0,0034 |
| Brier | 0,0601 ± 0,0003 | 0,0385 ± 0,0003 |

## SHAP (XGBoost, test)

Les contributions reconstituent la marge sur 798 772 lignes : oui (écart maximal 1.4e-06). Elles décrivent le modèle, pas une cause de départ.

| Variable | Contribution absolue moyenne (log-cotes) |
| --- | ---: |
| `paid_amount_30d` | 1,8905 |
| `listening_days_30d` | 0,1774 |
| `transaction_count_30d` | 0,0911 |
| `listening_seconds_30d` | 0,0333 |

## Scores du 01/04/2017, lot `kkbox-r1`

| Abonnés au 01/04/2017 | 1 176 489 |
| --- | ---: |
| Avec une probabilité (expiration dans les 30 jours) | 920 427 |
| Sans probabilité (`expiration_outside_horizon`) | 256 062 |
| Classés à risque au seuil de 0,2668 | 42 760 |

Probabilité moyenne 6,19 %, médiane 3,13 %. Le nom du lot désigne la publication : les variables viennent de l'historique complet, comme à l'apprentissage, et non du seul export T02.

**Churn et survie** : sur 629 314 abonnés qui ont les deux, la corrélation entre la probabilité de churn et le risque de départ à 90 jours est faible (Pearson 0,16). Moyennes : 6,02 % et 11,59 %. Les questions sont différentes : départ dans les 30 jours après la prochaine expiration, selon l'activité récente ; premier départ en 90 jours, selon l'ancienneté et les données d'entrée. Pour cibler à court terme, utiliser le churn.

## Limites

- Quatre variables seulement, et le montant payé domine : le modèle voit surtout le type d'abonnement et l'absence de paiement récent.
- Un seul mois de test, un seul mois de validation. Le taux de départ varie de 5 % à 12 % selon le mois.
- Fenêtre de 30 jours, mois de 28 à 31 jours : un paiement mensuel peut tomber juste avant la fenêtre. L'effet n'a pas été mesuré.
- Les membres présents dans plusieurs mois comptent plusieurs fois, y compris entre apprentissage et test : le test mesure la suite dans le temps, pas de nouveaux membres.
- Les données s'arrêtent le 31/03/2017. Les scores publiés portent sur le 01/04/2017 et ne peuvent pas être vérifiés.
