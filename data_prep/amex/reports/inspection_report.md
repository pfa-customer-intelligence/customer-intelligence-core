# T03 — Rapport d'inspection AmEx (American Express - Default Prediction)

*Généré le 2026-12-03T09:57:04+00:00 par `data_prep/amex/inspect_amex.py` (DuckDB 2.0.1, limite mémoire 6GB). Durée totale : 2 min 16 s.*

> **Inspection seulement.** Aucune donnée n'a été nettoyée ni transformée ; ce rapport décrit l'état brut des fichiers pour préparer les décisions du groupe.
>
> **Cible :** `target` = 1 si le client fait **défaut de paiement** dans les 120 jours suivant son dernier relevé. Ce n'est pas un churn.

## Synthèse

| Indicateur | Valeur |
| :--- | ---: |
| Relevés (lignes de train_data) | 5 531 451 |
| Colonnes de train_data | 190 |
| Clients distincts (train_data) | 458 913 |
| Clients labellisés | 458 913 |
| target = 1 (défaut) | 118 828 (25.89 %) |
| Colonnes > 50 % / > 80 % / > 95 % manquantes | 30 / 23 / 13 |
| Lignes entièrement dupliquées (en trop) | 0 |
| Doublons (customer_ID, S_2) (lignes en trop) | 0 |
| Période couverte (S_2) | 2017-03-01 → 2018-03-31 |

## a. Fichiers

| Fichier | Taille | SHA-256 | Lignes de données | Colonnes |
| :--- | ---: | :--- | ---: | ---: |
| `train_data.csv` | 15.27 Go | `172e6674965cfe187f1c533c6341c951f3682d6152ec29046bf88a739443daa5` | 5 531 451 | 190 |
| `train_labels.csv` | 29.32 Mo | `bc642fdc46fa4228cb8c428a1faa41042769d64961e3c072a67ac5d8e507b849` | 458 913 | 2 |

Copie de travail Parquet (hors dépôt) : `~/code/pfa-ci/data/amex/interim/train_data.parquet` — 5.77 Go. Contrôle : 5 531 451 lignes CSV (hors en-tête) vs 5 531 451 lignes Parquet → identique.

## b. Schéma

| Préfixe | Famille | Colonnes | dont catégorielles |
| :--- | :--- | ---: | ---: |
| D | Délinquance | 96 | 9 |
| S | Dépenses | 21 | 0 |
| P | Paiement | 3 | 0 |
| B | Solde | 40 | 2 |
| R | Risque | 28 | 0 |
| autre | Autre | 2 | 0 |

Types déduits par DuckDB sur l'échantillon CSV : DOUBLE = 185, VARCHAR = 3, DATE = 1, BIGINT = 1.

Colonnes non `DOUBLE` ou catégorielles (le détail des 190 colonnes est dans `column_profile.json`) :

| Colonne | Type déduit (CSV) | Type Parquet | Préfixe | Catégorielle |
| :--- | :--- | :--- | :--- | :--- |
| `customer_ID` | VARCHAR | VARCHAR | autre | non |
| `S_2` | DATE | VARCHAR | autre | non |
| `D_63` | VARCHAR | VARCHAR | D | oui |
| `D_64` | VARCHAR | VARCHAR | D | oui |
| `D_66` | DOUBLE | DOUBLE | D | oui |
| `D_68` | DOUBLE | DOUBLE | D | oui |
| `B_30` | DOUBLE | DOUBLE | B | oui |
| `B_31` | BIGINT | DOUBLE | B | non |
| `B_38` | DOUBLE | DOUBLE | B | oui |
| `D_114` | DOUBLE | DOUBLE | D | oui |
| `D_116` | DOUBLE | DOUBLE | D | oui |
| `D_117` | DOUBLE | DOUBLE | D | oui |
| `D_120` | DOUBLE | DOUBLE | D | oui |
| `D_126` | DOUBLE | DOUBLE | D | oui |

*Note : S_2 et les colonnes texte sont conservées en VARCHAR dans le Parquet (format brut) ; les colonnes numériques sont stockées en DOUBLE, sans autre modification.*

## c. Valeurs manquantes

| Seuil | Colonnes |
| :--- | ---: |
| taux >50% | 30 |
| taux >80% | 23 |
| taux >95% | 13 |
| aucun manquant | 68 |

Colonnes triées par taux de manquants décroissant (toutes les colonnes ayant au moins un manquant) :

<details><summary>Afficher le tableau complet (122 colonnes)</summary>

| Colonne | Préfixe | Manquants | Taux |
| :--- | :--- | ---: | ---: |
| `D_87` | D | 5 527 586 | 99.93 % |
| `D_88` | D | 5 525 447 | 99.89 % |
| `D_108` | D | 5 502 513 | 99.48 % |
| `D_110` | D | 5 500 117 | 99.43 % |
| `D_111` | D | 5 500 117 | 99.43 % |
| `B_39` | B | 5 497 819 | 99.39 % |
| `D_73` | D | 5 475 595 | 98.99 % |
| `B_42` | B | 5 459 973 | 98.71 % |
| `D_134` | D | 5 336 752 | 96.48 % |
| `D_135` | D | 5 336 752 | 96.48 % |
| `D_136` | D | 5 336 752 | 96.48 % |
| `D_137` | D | 5 336 752 | 96.48 % |
| `D_138` | D | 5 336 752 | 96.48 % |
| `R_9` | R | 5 218 918 | 94.35 % |
| `B_29` | B | 5 150 035 | 93.10 % |
| `D_106` | D | 4 990 102 | 90.21 % |
| `D_132` | D | 4 988 874 | 90.19 % |
| `D_49` | D | 4 985 917 | 90.14 % |
| `R_26` | R | 4 922 146 | 88.98 % |
| `D_76` | D | 4 908 954 | 88.75 % |
| `D_66` | D | 4 908 097 | 88.73 % |
| `D_42` | D | 4 740 137 | 85.69 % |
| `D_142` | D | 4 587 043 | 82.93 % |
| `D_53` | D | 4 084 585 | 73.84 % |
| `D_82` | D | 4 058 614 | 73.37 % |
| `D_50` | D | 3 142 402 | 56.81 % |
| `B_17` | B | 3 137 598 | 56.72 % |
| `D_105` | D | 3 021 431 | 54.62 % |
| `D_56` | D | 2 990 943 | 54.07 % |
| `S_9` | S | 2 933 643 | 53.04 % |
| `D_77` | D | 2 513 912 | 45.45 % |
| `D_43` | D | 1 658 396 | 29.98 % |
| `S_27` | S | 1 400 935 | 25.33 % |
| `D_46` | D | 1 211 699 | 21.91 % |
| `S_3` | S | 1 020 544 | 18.45 % |
| `S_7` | S | 1 020 544 | 18.45 % |
| `D_62` | D | 758 161 | 13.71 % |
| `D_48` | D | 718 725 | 12.99 % |
| `D_61` | D | 598 052 | 10.81 % |
| `P_3` | P | 301 492 | 5.45 % |
| `D_44` | D | 274 319 | 4.96 % |
| `D_78` | D | 274 319 | 4.96 % |
| `D_64` | D | 217 442 | 3.93 % |
| `D_68` | D | 216 503 | 3.91 % |
| `D_69` | D | 194 473 | 3.52 % |
| `D_83` | D | 194 473 | 3.52 % |
| `D_55` | D | 184 803 | 3.34 % |
| `D_113` | D | 176 716 | 3.19 % |
| `D_114` | D | 176 716 | 3.19 % |
| `D_115` | D | 176 716 | 3.19 % |
| `D_116` | D | 176 716 | 3.19 % |
| `D_117` | D | 176 716 | 3.19 % |
| `D_118` | D | 176 716 | 3.19 % |
| `D_119` | D | 176 716 | 3.19 % |
| `D_120` | D | 176 716 | 3.19 % |
| `D_121` | D | 176 716 | 3.19 % |
| `D_122` | D | 176 716 | 3.19 % |
| `D_123` | D | 176 716 | 3.19 % |
| `D_124` | D | 176 716 | 3.19 % |
| `D_125` | D | 176 716 | 3.19 % |
| `D_91` | D | 157 216 | 2.84 % |
| `R_27` | R | 128 703 | 2.33 % |
| `D_126` | D | 116 816 | 2.11 % |
| `D_59` | D | 106 725 | 1.93 % |
| `D_103` | D | 101 548 | 1.84 % |
| `D_104` | D | 101 548 | 1.84 % |
| `D_107` | D | 101 548 | 1.84 % |
| `D_128` | D | 101 548 | 1.84 % |
| `D_129` | D | 101 548 | 1.84 % |
| `D_130` | D | 101 548 | 1.84 % |
| `D_131` | D | 101 548 | 1.84 % |
| `D_139` | D | 101 548 | 1.84 % |
| `D_141` | D | 101 548 | 1.84 % |
| `D_143` | D | 101 548 | 1.84 % |
| `D_145` | D | 101 548 | 1.84 % |
| `D_70` | D | 94 917 | 1.72 % |
| `D_79` | D | 75 939 | 1.37 % |
| `B_13` | B | 49 519 | 0.90 % |
| `P_2` | P | 45 985 | 0.83 % |
| `D_133` | D | 42 716 | 0.77 % |
| `D_144` | D | 40 727 | 0.74 % |
| `D_102` | D | 40 655 | 0.73 % |
| `D_140` | D | 40 632 | 0.73 % |
| `D_52` | D | 29 563 | 0.53 % |
| `D_84` | D | 29 563 | 0.53 % |
| `D_89` | D | 29 563 | 0.53 % |
| `D_81` | D | 25 687 | 0.46 % |
| `D_72` | D | 23 708 | 0.43 % |
| `B_8` | B | 22 268 | 0.40 % |
| `D_74` | D | 21 773 | 0.39 % |
| `D_80` | D | 21 773 | 0.39 % |
| `S_22` | S | 19 024 | 0.34 % |
| `S_24` | S | 18 593 | 0.34 % |
| `S_25` | S | 12 847 | 0.23 % |
| `B_15` | B | 6 923 | 0.13 % |
| `B_25` | B | 6 923 | 0.13 % |
| `D_112` | D | 2 650 | 0.05 % |
| `D_45` | D | 2 017 | 0.04 % |
| `B_2` | B | 2 016 | 0.04 % |
| `D_41` | D | 2 016 | 0.04 % |
| `B_3` | B | 2 016 | 0.04 % |
| `D_54` | D | 2 016 | 0.04 % |
| `B_16` | B | 2 016 | 0.04 % |
| `B_19` | B | 2 016 | 0.04 % |
| `B_20` | B | 2 016 | 0.04 % |
| `B_22` | B | 2 016 | 0.04 % |
| `B_26` | B | 2 016 | 0.04 % |
| `B_27` | B | 2 016 | 0.04 % |
| `B_30` | B | 2 016 | 0.04 % |
| `B_33` | B | 2 016 | 0.04 % |
| `B_38` | B | 2 016 | 0.04 % |
| `D_109` | D | 1 597 | 0.03 % |
| `B_41` | B | 690 | 0.01 % |
| `S_26` | S | 634 | 0.01 % |
| `S_23` | S | 445 | 0.01 % |
| `B_6` | B | 233 | 0.00 % |
| `R_20` | R | 75 | 0.00 % |
| `R_12` | R | 56 | 0.00 % |
| `B_37` | B | 56 | 0.00 % |
| `B_40` | B | 53 | 0.00 % |
| `R_7` | R | 1 | 0.00 % |
| `R_14` | R | 1 | 0.00 % |

</details>

Les 30 premières :

| Colonne | Préfixe | Manquants | Taux |
| :--- | :--- | ---: | ---: |
| `D_87` | D | 5 527 586 | 99.93 % |
| `D_88` | D | 5 525 447 | 99.89 % |
| `D_108` | D | 5 502 513 | 99.48 % |
| `D_110` | D | 5 500 117 | 99.43 % |
| `D_111` | D | 5 500 117 | 99.43 % |
| `B_39` | B | 5 497 819 | 99.39 % |
| `D_73` | D | 5 475 595 | 98.99 % |
| `B_42` | B | 5 459 973 | 98.71 % |
| `D_134` | D | 5 336 752 | 96.48 % |
| `D_135` | D | 5 336 752 | 96.48 % |
| `D_136` | D | 5 336 752 | 96.48 % |
| `D_137` | D | 5 336 752 | 96.48 % |
| `D_138` | D | 5 336 752 | 96.48 % |
| `R_9` | R | 5 218 918 | 94.35 % |
| `B_29` | B | 5 150 035 | 93.10 % |
| `D_106` | D | 4 990 102 | 90.21 % |
| `D_132` | D | 4 988 874 | 90.19 % |
| `D_49` | D | 4 985 917 | 90.14 % |
| `R_26` | R | 4 922 146 | 88.98 % |
| `D_76` | D | 4 908 954 | 88.75 % |
| `D_66` | D | 4 908 097 | 88.73 % |
| `D_42` | D | 4 740 137 | 85.69 % |
| `D_142` | D | 4 587 043 | 82.93 % |
| `D_53` | D | 4 084 585 | 73.84 % |
| `D_82` | D | 4 058 614 | 73.37 % |
| `D_50` | D | 3 142 402 | 56.81 % |
| `B_17` | B | 3 137 598 | 56.72 % |
| `D_105` | D | 3 021 431 | 54.62 % |
| `D_56` | D | 2 990 943 | 54.07 % |
| `S_9` | S | 2 933 643 | 53.04 % |

Taux moyen de manquants par préfixe :

| Préfixe | Famille | Colonnes | Taux moyen | Colonnes > 50 % |
| :--- | :--- | ---: | ---: | ---: |
| D | Délinquance | 96 | 23.44 % | 23 |
| S | Dépenses | 21 | 5.53 % | 1 |
| P | Paiement | 3 | 2.09 % | 0 |
| B | Solde | 40 | 8.75 % | 4 |
| R | Risque | 28 | 6.63 % | 2 |

Groupes de colonnes ayant **exactement le même nombre** de manquants (≥ 3 colonnes) — indice possible de blocs manquants ensemble :

| Manquants | Taux | Colonnes |
| ---: | ---: | :--- |
| 2 016 | 0.04 % | `B_2`, `D_41`, `B_3`, `D_54`, `B_16`, `B_19`, `B_20`, `B_22`, `B_26`, `B_27`, `B_30`, `B_33`, `B_38` |
| 176 716 | 3.19 % | `D_113`, `D_114`, `D_115`, `D_116`, `D_117`, `D_118`, `D_119`, `D_120`, `D_121`, `D_122`, `D_123`, `D_124`, `D_125` |
| 101 548 | 1.84 % | `D_103`, `D_104`, `D_107`, `D_128`, `D_129`, `D_130`, `D_131`, `D_139`, `D_141`, `D_143`, `D_145` |
| 5 336 752 | 96.48 % | `D_134`, `D_135`, `D_136`, `D_137`, `D_138` |
| 29 563 | 0.53 % | `D_52`, `D_84`, `D_89` |

## d. Doublons

| Contrôle | Groupes | Lignes en trop |
| :--- | ---: | ---: |
| Lignes entièrement identiques (190 colonnes) | 0 | 0 |
| Clé (customer_ID, S_2) | 0 | 0 |

customer_ID nul : 0 ; S_2 nul : 0. (Lignes identiques : hachage des 190 colonnes, puis vérification exacte des candidats.)

## e. Date S_2

| Motif du format brut (9 = chiffre) | Lignes | Part |
| :--- | ---: | ---: |
| `9999-99-99` | 5 531 451 | 100.00 % |

Exemple de valeur : `2017-03-09`. Valeurs nulles : 0. Non convertibles en date : 0 (0.0000 %). Date min : **2017-03-01**, date max : **2018-03-31**, 396 jours distincts.

Relevés par mois :

| Mois | Relevés | Part |
| :--- | ---: | ---: |
| 2017-03 | 395 630 | 7.15 % |
| 2017-04 | 401 556 | 7.26 % |
| 2017-05 | 400 306 | 7.24 % |
| 2017-06 | 410 384 | 7.42 % |
| 2017-07 | 415 602 | 7.51 % |
| 2017-08 | 421 099 | 7.61 % |
| 2017-09 | 425 455 | 7.69 % |
| 2017-10 | 430 292 | 7.78 % |
| 2017-11 | 434 268 | 7.85 % |
| 2017-12 | 438 910 | 7.93 % |
| 2018-01 | 446 255 | 8.07 % |
| 2018-02 | 452 781 | 8.19 % |
| 2018-03 | 458 913 | 8.30 % |

Relevés par jour de la semaine : lun. 14.2 %, mar. 14.3 %, mer. 14.4 %, jeu. 14.4 %, ven. 14.8 %, sam. 19.3 %, dim. 8.7 %.

## f. Clients

**458 913** customer_ID distincts dans train_data.

| min | Q1 | médiane | Q3 | max | moyenne |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 13 | 13 | 13 | 13 | 12.05 |

Effectif de clients par nombre de relevés :

| Relevés | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Clients | 5 120 | 6 098 | 5 778 | 4 673 | 4 671 | 5 515 | 5 198 | 6 110 | 6 411 | 6 721 | 5 961 | 10 623 | 386 034 |
| Part | 1.1 % | 1.3 % | 1.3 % | 1.0 % | 1.0 % | 1.2 % | 1.1 % | 1.3 % | 1.4 % | 1.5 % | 1.3 % | 2.3 % | 84.1 % |

| Contrôle d'ordre | Résultat |
| :--- | ---: |
| Clients dont les relevés ne sont pas dans l'ordre chronologique du fichier | 0 |
| Clients avec deux relevés consécutifs à la même date | 0 |
| Clients dont les relevés ne sont pas contigus dans le fichier | 0 |
| Fichier trié par customer_ID | oui |
| Écart entre relevés consécutifs (jours) : q01 / q25 / médiane / q75 / q99 | 5 / 25 / 31 / 36 / 57 |
| Écart min / max (jours) | 1 / 392 |

Mois du dernier relevé de chaque client :

| Mois | Clients |
| :--- | ---: |
| 2018-03 | 458 913 |

## g. Variables catégorielles

Modalités et effectifs sur l'ensemble des relevés (NULL = valeur manquante).

**`B_30`** — 3 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `0.0` | 4 710 663 | 85.16 % |
| `1.0` | 763 955 | 13.81 % |
| `2.0` | 54 817 | 0.99 % |
| *NULL* | 2 016 | 0.04 % |

**`B_38`** — 7 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `2.0` | 1 953 232 | 35.31 % |
| `3.0` | 1 255 315 | 22.69 % |
| `1.0` | 1 160 047 | 20.97 % |
| `5.0` | 444 856 | 8.04 % |
| `4.0` | 294 917 | 5.33 % |
| `7.0` | 259 028 | 4.68 % |
| `6.0` | 162 040 | 2.93 % |
| *NULL* | 2 016 | 0.04 % |

**`D_114`** — 2 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `1.0` | 3 316 478 | 59.96 % |
| `0.0` | 2 038 257 | 36.85 % |
| *NULL* | 176 716 | 3.19 % |

**`D_116`** — 2 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `0.0` | 5 348 109 | 96.69 % |
| `1.0` | 6 626 | 0.12 % |
| *NULL* | 176 716 | 3.19 % |

**`D_117`** — 7 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `-1.0` | 1 456 084 | 26.32 % |
| `3.0` | 1 166 400 | 21.09 % |
| `4.0` | 1 138 666 | 20.59 % |
| `2.0` | 666 808 | 12.05 % |
| `5.0` | 459 290 | 8.30 % |
| `6.0` | 344 520 | 6.23 % |
| `1.0` | 122 967 | 2.22 % |
| *NULL* | 176 716 | 3.19 % |

**`D_120`** — 2 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `0.0` | 4 729 723 | 85.51 % |
| `1.0` | 625 012 | 11.30 % |
| *NULL* | 176 716 | 3.19 % |

**`D_126`** — 3 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `1.0` | 4 262 414 | 77.06 % |
| `0.0` | 891 323 | 16.11 % |
| `-1.0` | 260 898 | 4.72 % |
| *NULL* | 116 816 | 2.11 % |

**`D_63`** — 6 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `CO` | 4 119 621 | 74.48 % |
| `CR` | 930 133 | 16.82 % |
| `CL` | 438 390 | 7.93 % |
| `XZ` | 25 786 | 0.47 % |
| `XM` | 10 556 | 0.19 % |
| `XL` | 6 965 | 0.13 % |

**`D_64`** — 4 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `O` | 2 913 244 | 52.67 % |
| `U` | 1 523 448 | 27.54 % |
| `R` | 840 112 | 15.19 % |
| `-1` | 37 205 | 0.67 % |
| *NULL* | 217 442 | 3.93 % |

**`D_66`** — 2 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `1.0` | 617 066 | 11.16 % |
| `0.0` | 6 288 | 0.11 % |
| *NULL* | 4 908 097 | 88.73 % |

**`D_68`** — 7 modalités non nulles

| Modalité | Relevés | Part |
| :--- | ---: | ---: |
| `6.0` | 2 782 455 | 50.30 % |
| `5.0` | 1 201 706 | 21.72 % |
| `3.0` | 484 442 | 8.76 % |
| `4.0` | 477 187 | 8.63 % |
| `2.0` | 220 111 | 3.98 % |
| `1.0` | 133 122 | 2.41 % |
| `0.0` | 15 925 | 0.29 % |
| *NULL* | 216 503 | 3.91 % |

## h. Variables numériques (20 colonnes remarquables)

177 colonnes numériques (hors identifiant, date et catégorielles) ; le détail complet est dans `column_profile.json`. Sélection : moyenne du rang d'**extrémité** (`max(max − q99, q01 − min) / (q99 − q01)`, valeurs très éloignées du cœur de la distribution) et du rang d'**asymétrie** absolue (skewness).

| Colonne | min | q01 | médiane | moyenne | q99 | max | écart-type | asymétrie | extrémité |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `D_69` | 6.052e-09 | 1.028e-04 | 0.0052 | 0.1540 | 1.0057 | 13000.9093 | 16.0097 | 714.6624 | 12927.2 |
| `B_40` | 1.201e-08 | 7.085e-04 | 0.0583 | 0.2033 | 1.0052 | 5755.0760 | 8.0813 | 475.8815 | 5728.6 |
| `D_61` | -0.0093 | 5.983e-04 | 0.3723 | 0.4296 | 1.0051 | 868.5154 | 0.5245 | 920.5195 | 863.6 |
| `B_10` | -0.0030 | 0.0046 | 0.1106 | 0.2316 | 1.0049 | 4097.4407 | 4.7998 | 376.0101 | 4095.2 |
| `S_23` | -206.0855 | 0.0050 | 0.1362 | 0.1797 | 1.0051 | 885.3349 | 0.8520 | 571.8074 | 884.2 |
| `B_6` | -0.0052 | 0.0025 | 0.0834 | 0.1521 | 1.0049 | 1214.5169 | 1.4768 | 395.8206 | 1210.6 |
| `B_26` | 1.692e-09 | 1.044e-04 | 0.0052 | 0.0906 | 1.0042 | 1499.2203 | 2.5882 | 210.3452 | 1492.0 |
| `R_14` | 6.702e-10 | 1.011e-04 | 0.0051 | 0.2414 | 1.0056 | 4837.3049 | 8.3565 | 135.1335 | 4809.8 |
| `D_106` | 7.533e-08 | 6.311e-04 | 0.1363 | 0.2052 | 1.0086 | 626.8292 | 1.2576 | 333.4926 | 620.9 |
| `B_12` | 3.344e-08 | 0.0026 | 0.0194 | 0.0937 | 1.0051 | 420.7490 | 0.8204 | 318.7443 | 418.7 |
| `D_65` | 3.539e-09 | 1.044e-04 | 0.0052 | 0.0398 | 1.0096 | 385.9016 | 0.4731 | 259.7273 | 381.3 |
| `B_13` | 1.906e-08 | 5.734e-04 | 0.0293 | 0.1007 | 1.0053 | 276.1778 | 0.5594 | 177.8152 | 273.9 |
| `S_5` | 8.168e-09 | 2.446e-04 | 0.0135 | 0.0881 | 1.0050 | 206.8753 | 0.4074 | 102.2198 | 204.9 |
| `S_12` | -0.4041 | 0.0048 | 0.1908 | 0.2405 | 1.0049 | 175.3314 | 0.2507 | 118.6077 | 174.3 |
| `R_7` | 8.676e-10 | 1.027e-04 | 0.0051 | 0.0881 | 1.0052 | 449.9889 | 1.5509 | 59.3149 | 446.7 |
| `S_16` | 5.083e-09 | 1.027e-04 | 0.0051 | 0.0508 | 1.0057 | 231.7589 | 0.7725 | 73.4635 | 229.5 |
| `B_5` | 2.805e-11 | 3.968e-04 | 0.0154 | 0.0831 | 1.0053 | 144.2070 | 0.3970 | 83.5776 | 142.5 |
| `B_21` | 4.427e-09 | 1.021e-04 | 0.0051 | 0.0532 | 1.0017 | 288.2943 | 0.7196 | 56.6510 | 286.8 |
| `D_123` | 8.579e-10 | 1.048e-04 | 0.0052 | 0.0505 | 1.0078 | 104.0062 | 0.2456 | 100.1866 | 102.2 |
| `S_26` | 5.137e-09 | 1.386e-04 | 0.0068 | 0.0668 | 1.0053 | 136.6660 | 0.4638 | 78.9412 | 135.0 |

Colonnes numériques avec des valeurs négatives : 43 sur 177. Colonnes dont q01 = q99 (quasi constantes sur 98 % des valeurs non nulles) : `D_87`, `B_31`.

Colonnes numériques non déclarées catégorielles mais avec ≤ 30 valeurs distinctes (approx.) : `D_87` (1), `B_31` (2).

## i. Labels (`train_labels.csv`)

| Contrôle | Valeur |
| :--- | ---: |
| Lignes | 458 913 |
| Colonnes | `customer_ID` (VARCHAR), `target` (BIGINT) |
| customer_ID uniques | 458 913 |
| Doublons de customer_ID (lignes en trop) | 0 |
| Clients de train_data sans label | 0 |
| Clients labellisés absents de train_data | 0 |

Répartition de `target` (défaut de paiement) :

| target | Signification | Clients | Part |
| :--- | :--- | ---: | ---: |
| 0 | pas de défaut | 340 085 | 74.11 % |
| 1 | défaut de paiement | 118 828 | 25.89 % |

Taux de défaut selon le nombre de relevés du client (constat descriptif) :

| Relevés | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Clients | 5 120 | 6 098 | 5 778 | 4 673 | 4 671 | 5 515 | 5 198 | 6 110 | 6 411 | 6 721 | 5 961 | 10 623 | 386 034 |
| Taux de défaut | 33.6 % | 31.8 % | 35.9 % | 41.6 % | 39.3 % | 38.8 % | 41.8 % | 44.7 % | 45.0 % | 46.2 % | 44.7 % | 38.9 % | 23.2 % |

## Observations et questions ouvertes

*Constats factuels issus des sections ci-dessus. Aucune décision n'est prise ici : chaque point est une question à trancher par le groupe.*

1. **Constat :** `target` = 1 (défaut de paiement) concerne 25.89 % des 458 913 clients labellisés : les classes sont déséquilibrées.  
   **Question :** Faut-il rééquilibrer (pondération, échantillonnage) ou garder la distribution d'origine, et quelle métrique d'évaluation retenir ?
2. **Constat :** 13 colonnes ont plus de 95 % de valeurs manquantes (`D_87`, `D_88`, `D_108`, `D_110`, `D_111`, `B_39`, `D_73`, `B_42`, `D_134`, `D_135`, `D_136`, `D_137`, `D_138`), 23 plus de 80 % et 30 plus de 50 %.  
   **Question :** Quel seuil de manquants justifie d'écarter une colonne ? Le fait d'être manquant porte-t-il une information (à vérifier en croisant avec `target`) ?
3. **Constat :** 5 groupes d'au moins 3 colonnes partagent exactement le même nombre de manquants (le plus grand : 13 colonnes à 0.04 %).  
   **Question :** Ces colonnes sont-elles manquantes sur les mêmes lignes (même source ou même période) ? Faut-il les traiter comme un bloc ?
4. **Constat :** Lignes entièrement identiques : 0 en trop ; doublons sur (customer_ID, S_2) : 0 en trop.  
   **Question :** La clé (customer_ID, S_2) peut-elle être considérée comme identifiant unique d'un relevé ?
5. **Constat :** S_2 a 1 format(s) brut(s) observé(s) (`9999-99-99` majoritaire), 0 valeur(s) non convertible(s) et 0 nulle(s) ; période 2017-03-01 → 2018-03-31 (13 mois).  
   **Question :** Comment découper train / validation dans le temps (ou par client) compte tenu de cette période ?
6. **Constat :** 84.1 % des clients ont 13 relevés ; les autres en ont entre 1 et 12 (72 879 clients). Taux de défaut : 23.2 % chez les clients à 13 relevés contre 40.3 % chez les autres (section i).  
   **Question :** Faut-il agréger l'historique par client (dernier relevé, moyennes, tendances…) et comment traiter les clients à historique court ?
7. **Constat :** Ordre du fichier : 0 client(s) avec relevés non chronologiques, 0 client(s) aux relevés non contigus ; fichier trié par customer_ID.  
   **Question :** Peut-on s'appuyer sur l'ordre du fichier, ou faut-il toujours trier explicitement par (customer_ID, S_2) dans les traitements ?
8. **Constat :** Tous les clients (458 913) ont leur dernier relevé en 2018-03, y compris ceux qui ont peu de relevés : la fenêtre de 120 jours de la cible couvre donc la même période calendaire pour tous.  
   **Question :** Comment interpréter les clients à historique court (entrée récente ?) et le modèle devra-t-il être appliqué à d'autres périodes que celle-ci ?
9. **Constat :** Variables catégorielles : taux de NULL de 0.0 % à 88.7 % (max pour `D_66`) ; 3 ont une modalité négative (`D_117`, `D_126`, `D_64`) ; certaines sont codées en nombres décimaux, D_63 et D_64 en texte.  
   **Question :** NULL et une éventuelle modalité « -1 » sont-ils des catégories à part entière ? Quel encodage adopter (one-hot, ordinal, target encoding) ?
10. **Constat :** Plusieurs variables numériques ont des valeurs très éloignées de leur plage q01–q99 (ex. `B_31`, `D_69`, `B_40`, `R_14`, `B_10`) et/ou une forte asymétrie (voir section h).  
   **Question :** Ces valeurs extrêmes sont-elles des erreurs, des codes spéciaux ou de vraies valeurs ? Faut-il écrêter, transformer (log, rang) ou laisser tel quel selon le modèle choisi ?
11. **Constat :** 2 variables numériques non déclarées catégorielles ont au plus ~30 valeurs distinctes (`D_87`, `B_31`).  
   **Question :** Faut-il les considérer comme catégorielles / ordinales plutôt que continues ?
12. **Constat :** 90 variables numériques ont une médiane et un q01 dans [0 ; 0,01) avec un minimum ≥ 0 : au moins la moitié des valeurs est dans [0 ; 0,01), alors que moins de 0,1 % des valeurs renseignées valent exactement 0.  
   **Question :** Ces petites valeurs non nulles traduisent-elles un bruit ajouté sur des valeurs entières ou nulles (à vérifier), et faut-il en tenir compte ?
13. **Constat :** 0 client(s) de train_data sans label et 0 client(s) labellisé(s) sans relevé ; 0 doublon(s) dans les labels.  
   **Question :** La jointure relevés ↔ labels peut-elle se faire en inner join sans perte, ou faut-il prévoir un traitement des clients orphelins ?

## Durées des étapes

| Étape | Durée |
| :--- | ---: |
| a. Empreinte des fichiers (taille, SHA-256) | 57.5 s |
| b0. Détection des types (échantillon CSV) | 0.7 s |
| 1. Conversion CSV → Parquet (si absent) | 0.0 s |
| b. Schéma | 0.0 s |
| c. Valeurs manquantes | 25.9 s |
| d. Doublons | 13.1 s |
| e. Date S_2 | 0.3 s |
| f. Clients (relevés par client, ordre chronologique) | 1.5 s |
| g. Variables catégorielles | 0.3 s |
| h. Variables numériques (177 colonnes) | 36.3 s |
| i. Labels | 0.4 s |
| **Total** | **2 min 16 s** |
