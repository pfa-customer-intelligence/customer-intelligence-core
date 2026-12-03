# T03 — Rapport de qualité de l'export Silver AmEx

*Généré le 2026-12-03T15:59:56+00:00 par `data_prep/amex/preprocess_amex.py`. Durée totale : 7 min 07 s.*

> Résultat global : **tous les contrôles sont OK**.
>
> La cible `target` est un **défaut de paiement** dans les 120 jours suivant le dernier relevé (pas un churn).

## Sorties

| Fichier (hors dépôt) | Lignes | Colonnes | Taille | SHA-256 |
| :--- | ---: | ---: | ---: | :--- |
| `~/code/pfa-ci/data/amex/silver/statements.parquet` | 5 531 451 | 192 | 4.24 Go | `3c4947f76fc7f723e3388a763dab66440fb704c0ac4474f4dc3af255efb1bc36` |
| `~/code/pfa-ci/data/amex/silver/labels.parquet` | 458 913 | 3 | 15.02 Mo | `4c2181320ae4fc6bee34f4de260b3af9bfb9e1a5157dcc58297e085136e82b8e` |

Empreintes des entrées, versions et commit : voir `manifest.json` à côté des fichiers Silver.

## Contrôles bloquants

|  | Contrôle | Valeur obtenue | Statut |
| :--- | :--- | :--- | :--- |
| a | Lignes en sortie = lignes en entrée (statements) | CSV 5 531 451 → lu 5 531 451 → Silver 5 531 451 | ✅ OK |
| a | Lignes en sortie = lignes en entrée (labels) | CSV 458 913 → lu 458 913 → Silver 458 913 | ✅ OK |
| b | (customer_ID, S_2) unique et sans NULL dans statements | 0 clé(s) en double, 0 clé(s) avec NULL | ✅ OK |
| b | customer_ID unique et sans NULL dans labels | 0 doublon(s), 0 NULL | ✅ OK |
| c | S_2 valide (%Y-%m-%d) et dans [2017-03-01 ; 2018-03-31] | 0 non convertible(s), 0 hors période ; min 2017-03-01, max 2018-03-31 ; type DATE | ✅ OK |
| d | Chaque client de statements a exactement un label, et inversement | 458 913 clients ; 0 sans label, 0 avec plusieurs labels, 0 label(s) sans relevé | ✅ OK |
| e | target ne contient que 0 et 1 | 0 : 340 085 (74.11 %), 1 : 118 828 (25.89 %) ; type TINYINT | ✅ OK |
| f | Nombre de NULL identique avant / après, pour chaque colonne | 190/190 colonnes de statements et 2/2 de labels identiques ; 160 858 968 NULL au total (entrée 160 858 968) ; source/is_synthetic : 0 NULL | ✅ OK |
| g | Modalités catégorielles en bijection avec les valeurs d'origine | 11/11 variables ; 45 modalités brutes → 45 modalités Silver (hors NULL), aucune fusion ni perte | ✅ OK |
| h | Écart dû au float32 (absolu ≤ 0.0001, sinon relatif ≤ 1e-06) | écart absolu max 4.788e-04 (D_69) ; écart relatif max 5.960e-08 (D_103) ; 4 colonne(s) au-dessus de 0.0001 en absolu, toutes sous 1e-06 en relatif | ✅ OK |
| i | statements trié strictement par (customer_ID, S_2) | 0 rupture(s) d'ordre sur 5 531 451 lignes | ✅ OK |

### g. Correspondance des modalités catégorielles

| Variable | Modalités brutes | Modalités Silver | Correspondance (brut → Silver : relevés) | Statut |
| :--- | ---: | ---: | :--- | :--- |
| `D_63` | 6 | 6 | `CO` → `CO` : 4 119 621, `CR` → `CR` : 930 133, `CL` → `CL` : 438 390, `XZ` → `XZ` : 25 786, `XM` → `XM` : 10 556, `XL` → `XL` : 6 965 | OK |
| `D_64` | 4 | 4 | `O` → `O` : 2 913 244, `U` → `U` : 1 523 448, `R` → `R` : 840 112, `NULL` → `NULL` : 217 442, `-1` → `-1` : 37 205 | OK |
| `D_66` | 2 | 2 | `NULL` → `NULL` : 4 908 097, `1.0` → `1` : 617 066, `0.0` → `0` : 6 288 | OK |
| `D_68` | 7 | 7 | `6.0` → `6` : 2 782 455, `5.0` → `5` : 1 201 706, `3.0` → `3` : 484 442, `4.0` → `4` : 477 187, `2.0` → `2` : 220 111, `NULL` → `NULL` : 216 503, `1.0` → `1` : 133 122, `0.0` → `0` : 15 925 | OK |
| `B_30` | 3 | 3 | `0.0` → `0` : 4 710 663, `1.0` → `1` : 763 955, `2.0` → `2` : 54 817, `NULL` → `NULL` : 2 016 | OK |
| `B_38` | 7 | 7 | `2.0` → `2` : 1 953 232, `3.0` → `3` : 1 255 315, `1.0` → `1` : 1 160 047, `5.0` → `5` : 444 856, `4.0` → `4` : 294 917, `7.0` → `7` : 259 028, `6.0` → `6` : 162 040, `NULL` → `NULL` : 2 016 | OK |
| `D_114` | 2 | 2 | `1.0` → `1` : 3 316 478, `0.0` → `0` : 2 038 257, `NULL` → `NULL` : 176 716 | OK |
| `D_116` | 2 | 2 | `0.0` → `0` : 5 348 109, `NULL` → `NULL` : 176 716, `1.0` → `1` : 6 626 | OK |
| `D_117` | 7 | 7 | `-1.0` → `-1` : 1 456 084, `3.0` → `3` : 1 166 400, `4.0` → `4` : 1 138 666, `2.0` → `2` : 666 808, `5.0` → `5` : 459 290, `6.0` → `6` : 344 520, `NULL` → `NULL` : 176 716, `1.0` → `1` : 122 967 | OK |
| `D_120` | 2 | 2 | `0.0` → `0` : 4 729 723, `1.0` → `1` : 625 012, `NULL` → `NULL` : 176 716 | OK |
| `D_126` | 3 | 3 | `1.0` → `1` : 4 262 414, `0.0` → `0` : 891 323, `-1.0` → `-1` : 260 898, `NULL` → `NULL` : 116 816 | OK |

### h. Écart dû au passage en float32, par colonne

Écart mesuré sur chaque relevé entre la valeur lue dans le CSV (float64) et la valeur Silver (float32), après jointure sur (customer_ID, S_2). Règle : écart absolu ≤ 0.0001 → OK ; au-delà, OK si l'écart relatif reste ≤ 1e-06 (précision float32 ≈ 6e-8), sinon ÉCHEC. Les colonnes au-dessus de 0.0001 en absolu sont celles dont les valeurs atteignent plusieurs milliers.

Les 15 plus grands écarts absolus :

| Colonne | Écart absolu max | Écart relatif max | NULL désalignés | Statut |
| :--- | ---: | ---: | ---: | :--- |
| `D_69` | 4.788e-04 | 5.960e-08 | 0 | OK (écart relatif) |
| `B_40` | 2.395e-04 | 5.959e-08 | 0 | OK (écart relatif) |
| `B_10` | 1.887e-04 | 5.959e-08 | 0 | OK (écart relatif) |
| `R_14` | 1.735e-04 | 5.960e-08 | 0 | OK (écart relatif) |
| `B_6` | 4.221e-05 | 5.958e-08 | 0 | OK |
| `B_26` | 3.708e-05 | 5.955e-08 | 0 | OK |
| `S_23` | 2.946e-05 | 5.954e-08 | 0 | OK |
| `D_106` | 2.889e-05 | 5.935e-08 | 0 | OK |
| `B_12` | 1.470e-05 | 5.958e-08 | 0 | OK |
| `R_7` | 1.210e-05 | 5.957e-08 | 0 | OK |
| `B_13` | 9.361e-06 | 5.958e-08 | 0 | OK |
| `B_21` | 7.488e-06 | 5.958e-08 | 0 | OK |
| `S_16` | 7.449e-06 | 5.959e-08 | 0 | OK |
| `D_65` | 7.240e-06 | 5.958e-08 | 0 | OK |
| `B_5` | 6.710e-06 | 5.957e-08 | 0 | OK |

<details><summary>Toutes les colonnes float32 (176)</summary>

| Colonne | Écart absolu max | Écart relatif max | NULL désalignés | Statut |
| :--- | ---: | ---: | ---: | :--- |
| `D_69` | 4.788e-04 | 5.960e-08 | 0 | OK (écart relatif) |
| `B_40` | 2.395e-04 | 5.959e-08 | 0 | OK (écart relatif) |
| `B_10` | 1.887e-04 | 5.959e-08 | 0 | OK (écart relatif) |
| `R_14` | 1.735e-04 | 5.960e-08 | 0 | OK (écart relatif) |
| `B_6` | 4.221e-05 | 5.958e-08 | 0 | OK |
| `B_26` | 3.708e-05 | 5.955e-08 | 0 | OK |
| `S_23` | 2.946e-05 | 5.954e-08 | 0 | OK |
| `D_106` | 2.889e-05 | 5.935e-08 | 0 | OK |
| `B_12` | 1.470e-05 | 5.958e-08 | 0 | OK |
| `R_7` | 1.210e-05 | 5.957e-08 | 0 | OK |
| `B_13` | 9.361e-06 | 5.958e-08 | 0 | OK |
| `B_21` | 7.488e-06 | 5.958e-08 | 0 | OK |
| `S_16` | 7.449e-06 | 5.959e-08 | 0 | OK |
| `D_65` | 7.240e-06 | 5.958e-08 | 0 | OK |
| `B_5` | 6.710e-06 | 5.957e-08 | 0 | OK |
| `D_50` | 6.089e-06 | 5.957e-08 | 0 | OK |
| `S_5` | 6.029e-06 | 5.957e-08 | 0 | OK |
| `D_61` | 6.013e-06 | 5.959e-08 | 0 | OK |
| `S_26` | 5.778e-06 | 5.955e-08 | 0 | OK |
| `S_24` | 3.798e-06 | 5.959e-08 | 0 | OK |
| `S_22` | 3.782e-06 | 5.958e-08 | 0 | OK |
| `D_123` | 3.746e-06 | 5.960e-08 | 0 | OK |
| `D_71` | 3.485e-06 | 5.960e-08 | 0 | OK |
| `S_12` | 3.228e-06 | 5.957e-08 | 0 | OK |
| `B_15` | 2.318e-06 | 5.958e-08 | 0 | OK |
| `B_24` | 1.906e-06 | 5.958e-08 | 0 | OK |
| `B_14` | 1.898e-06 | 5.959e-08 | 0 | OK |
| `R_20` | 1.817e-06 | 5.959e-08 | 0 | OK |
| `R_8` | 1.607e-06 | 5.960e-08 | 0 | OK |
| `D_83` | 1.605e-06 | 5.960e-08 | 0 | OK |
| `R_5` | 1.407e-06 | 5.959e-08 | 0 | OK |
| `D_49` | 1.303e-06 | 5.947e-08 | 0 | OK |
| `B_41` | 9.521e-07 | 5.958e-08 | 0 | OK |
| `B_28` | 9.391e-07 | 5.959e-08 | 0 | OK |
| `B_9` | 8.903e-07 | 5.957e-08 | 0 | OK |
| `D_113` | 8.580e-07 | 5.959e-08 | 0 | OK |
| `R_16` | 7.691e-07 | 5.959e-08 | 0 | OK |
| `R_10` | 7.666e-07 | 5.959e-08 | 0 | OK |
| `D_79` | 6.676e-07 | 5.959e-08 | 0 | OK |
| `D_84` | 5.947e-07 | 5.959e-08 | 0 | OK |
| `R_6` | 4.768e-07 | 5.957e-08 | 0 | OK |
| `D_81` | 4.767e-07 | 5.959e-08 | 0 | OK |
| `R_26` | 4.743e-07 | 5.949e-08 | 0 | OK |
| `D_76` | 4.732e-07 | 5.951e-08 | 0 | OK |
| `D_125` | 4.727e-07 | 5.959e-08 | 0 | OK |
| `D_56` | 4.705e-07 | 5.958e-08 | 0 | OK |
| `D_43` | 4.676e-07 | 5.956e-08 | 0 | OK |
| `D_62` | 4.648e-07 | 5.959e-08 | 0 | OK |
| `D_46` | 4.644e-07 | 5.959e-08 | 0 | OK |
| `B_29` | 4.641e-07 | 5.954e-08 | 0 | OK |
| `D_48` | 4.593e-07 | 5.957e-08 | 0 | OK |
| `D_78` | 4.568e-07 | 5.959e-08 | 0 | OK |
| `D_77` | 4.555e-07 | 5.958e-08 | 0 | OK |
| `B_25` | 4.436e-07 | 5.956e-08 | 0 | OK |
| `R_3` | 4.402e-07 | 5.957e-08 | 0 | OK |
| `B_42` | 4.168e-07 | 5.915e-08 | 0 | OK |
| `D_41` | 3.086e-07 | 5.959e-08 | 0 | OK |
| `D_124` | 2.709e-07 | 5.958e-08 | 0 | OK |
| `D_39` | 2.384e-07 | 5.958e-08 | 0 | OK |
| `S_27` | 2.384e-07 | 5.958e-08 | 0 | OK |
| `S_17` | 2.384e-07 | 5.958e-08 | 0 | OK |
| `D_107` | 2.381e-07 | 5.959e-08 | 0 | OK |
| `R_11` | 2.381e-07 | 5.959e-08 | 0 | OK |
| `D_132` | 2.378e-07 | 5.953e-08 | 0 | OK |
| `D_80` | 2.377e-07 | 5.958e-08 | 0 | OK |
| `D_145` | 2.376e-07 | 5.959e-08 | 0 | OK |
| `S_15` | 2.372e-07 | 5.960e-08 | 0 | OK |
| `B_37` | 2.369e-07 | 5.960e-08 | 0 | OK |
| `D_74` | 2.366e-07 | 5.957e-08 | 0 | OK |
| `D_42` | 2.364e-07 | 5.951e-08 | 0 | OK |
| `D_70` | 2.361e-07 | 5.960e-08 | 0 | OK |
| `D_105` | 2.355e-07 | 5.956e-08 | 0 | OK |
| `D_75` | 2.350e-07 | 5.959e-08 | 0 | OK |
| `D_44` | 2.330e-07 | 5.959e-08 | 0 | OK |
| `D_108` | 2.321e-07 | 5.956e-08 | 0 | OK |
| `D_53` | 2.290e-07 | 5.956e-08 | 0 | OK |
| `S_3` | 2.261e-07 | 5.957e-08 | 0 | OK |
| `B_4` | 2.225e-07 | 5.958e-08 | 0 | OK |
| `R_1` | 1.192e-07 | 5.958e-08 | 0 | OK |
| `D_72` | 1.192e-07 | 5.958e-08 | 0 | OK |
| `S_25` | 1.192e-07 | 5.956e-08 | 0 | OK |
| `D_92` | 1.192e-07 | 5.959e-08 | 0 | OK |
| `S_9` | 1.192e-07 | 5.956e-08 | 0 | OK |
| `D_91` | 1.192e-07 | 5.959e-08 | 0 | OK |
| `B_22` | 1.192e-07 | 5.959e-08 | 0 | OK |
| `D_51` | 1.191e-07 | 5.957e-08 | 0 | OK |
| `S_11` | 1.191e-07 | 5.954e-08 | 0 | OK |
| `S_7` | 1.190e-07 | 5.957e-08 | 0 | OK |
| `D_82` | 1.189e-07 | 5.960e-08 | 0 | OK |
| `D_73` | 1.180e-07 | 5.922e-08 | 0 | OK |
| `D_138` | 1.178e-07 | 5.956e-08 | 0 | OK |
| `D_122` | 1.118e-07 | 5.960e-08 | 0 | OK |
| `B_7` | 1.078e-07 | 5.957e-08 | 0 | OK |
| `D_142` | 1.061e-07 | 5.952e-08 | 0 | OK |
| `P_3` | 1.048e-07 | 5.957e-08 | 0 | OK |
| `B_1` | 9.852e-08 | 5.960e-08 | 0 | OK |
| `D_59` | 9.261e-08 | 5.959e-08 | 0 | OK |
| `D_88` | 8.199e-08 | 5.787e-08 | 0 | OK |
| `D_55` | 7.910e-08 | 5.958e-08 | 0 | OK |
| `B_39` | 6.253e-08 | 5.946e-08 | 0 | OK |
| `D_103` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `R_27` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_127` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `R_4` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_112` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `B_8` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `B_2` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_139` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_128` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_115` | 5.960e-08 | 5.956e-08 | 0 | OK |
| `D_54` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `B_17` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `S_8` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_130` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `B_18` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_104` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `R_12` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_129` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `B_33` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `B_20` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `B_16` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_60` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `P_2` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `S_6` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_86` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_135` | 5.960e-08 | 5.955e-08 | 0 | OK |
| `R_2` | 5.960e-08 | 5.957e-08 | 0 | OK |
| `D_143` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `S_18` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `B_32` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `S_20` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `B_19` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `B_11` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_94` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `D_58` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `B_3` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_121` | 5.960e-08 | 5.956e-08 | 0 | OK |
| `P_4` | 5.960e-08 | 5.956e-08 | 0 | OK |
| `D_47` | 5.960e-08 | 5.957e-08 | 0 | OK |
| `R_19` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `R_24` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `S_13` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `R_21` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `D_133` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `B_23` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_109` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `D_52` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_119` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `R_15` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_96` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `R_22` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `D_140` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_131` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `D_45` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `D_111` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `D_134` | 5.960e-08 | 5.957e-08 | 0 | OK |
| `D_93` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_118` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_144` | 5.960e-08 | 5.957e-08 | 0 | OK |
| `R_25` | 5.960e-08 | 5.959e-08 | 0 | OK |
| `D_102` | 5.960e-08 | 5.960e-08 | 0 | OK |
| `D_110` | 5.960e-08 | 5.955e-08 | 0 | OK |
| `R_9` | 5.960e-08 | 5.956e-08 | 0 | OK |
| `D_141` | 5.960e-08 | 5.958e-08 | 0 | OK |
| `R_28` | 5.959e-08 | 5.958e-08 | 0 | OK |
| `R_23` | 5.959e-08 | 5.956e-08 | 0 | OK |
| `D_137` | 5.958e-08 | 5.940e-08 | 0 | OK |
| `D_136` | 5.956e-08 | 5.956e-08 | 0 | OK |
| `D_89` | 5.891e-08 | 5.958e-08 | 0 | OK |
| `B_27` | 4.909e-08 | 5.959e-08 | 0 | OK |
| `B_36` | 4.887e-08 | 5.958e-08 | 0 | OK |
| `R_18` | 4.315e-08 | 5.960e-08 | 0 | OK |
| `R_17` | 3.511e-08 | 5.960e-08 | 0 | OK |
| `R_13` | 2.842e-08 | 5.960e-08 | 0 | OK |
| `S_19` | 2.374e-08 | 5.959e-08 | 0 | OK |
| `D_87` | 0.000e+00 | 0.000e+00 | 0 | OK |

</details>

## Limites et points d'attention

- **Décision 1 — déséquilibre de la cible conservé.** Aucun rééquilibrage ni échantillonnage : les 5 531 451 relevés et 458 913 clients sont tous conservés. Prévalence du défaut de paiement (`target` = 1) : **25.89 %**. Les modèles et métriques devront en tenir compte.
- **Décision 6 — export au niveau du relevé.** Aucune agrégation par client. Le taux de défaut diffère selon la longueur de l'historique : **40.3 %** pour les 72 879 clients ayant moins de 13 relevés, contre **23.2 %** pour les 386 034 clients à 13 relevés.
- **Décision 8 — période couverte limitée.** S_2 va du 2017-03-01 au 2018-03-31 ; dernier relevé de chaque client par mois : 2018-03 : 458 913 clients. La fenêtre de 120 jours de la cible couvre donc la même période calendaire pour tous les clients : rien ne garantit la validité sur d'autres périodes.
- **Décision 10 — valeurs extrêmes conservées.** Aucun écrêtage ni transformation. 20 colonnes signalées « valeurs extrêmes » dans le dictionnaire (valeurs très au-delà de leur plage q01–q99, par ex. `D_69` max 13 001, `B_40` max 5 755, `R_14` max 4 837, `B_10` max 4 097, `B_26` max 1 499).
- **Décision 12 — bruit non retiré.** Les valeurs d'origine sont conservées. **Suspicion** (non vérifiée) d'un bruit ajouté dans [0 ; 0,01] : 90 colonnes numériques ont au moins la moitié de leurs valeurs dans [0 ; 0,01), un minimum ≥ 0 et moins de 0,1 % de valeurs exactement nulles. Elles sont signalées « bruit suspecté » dans le dictionnaire.

## Reproductibilité et ressources

- **Export reproductible : vérifié.** Deux exécutions complètes et indépendantes de `preprocess_amex.py` sur les mêmes CSV ont produit des fichiers Silver **identiques octet pour octet** :

| Fichier | Passage 1 (`--memory-limit 6GB`) | Passage 2 (`--memory-limit 4GB`) | Identique |
| :--- | :--- | :--- | :--- |
| `statements.parquet` | `3c4947f76fc7f723e3388a763dab66440fb704c0ac4474f4dc3af255efb1bc36` | `3c4947f76fc7f723e3388a763dab66440fb704c0ac4474f4dc3af255efb1bc36` | ✅ oui |
| `labels.parquet` | `4c2181320ae4fc6bee34f4de260b3af9bfb9e1a5157dcc58297e085136e82b8e` | `4c2181320ae4fc6bee34f4de260b3af9bfb9e1a5157dcc58297e085136e82b8e` | ✅ oui |

- **Limite mémoire utilisée pour ce rapport : `--memory-limit 4GB`** (DuckDB), sur une machine de 7 Go de RAM ; pic mémoire du processus ≈ 3,7 Go. Le passage à 6 Go a été interrompu une fois faute de mémoire système et n'est plus recommandé sur ce type de machine.
- **Export par tranches.** Un tri global de 5,5 M lignes × 190 colonnes dépassant la limite mémoire, `statements.parquet` est écrit en 16 tranches consécutives de `customer_ID` (bornes déterministes), chacune triée par DuckDB puis ajoutée dans l'ordre au même fichier par pyarrow. Le contrôle i confirme le tri global ; les empreintes ne dépendent pas de la limite mémoire. Si la mémoire manque, augmenter `N_RANGES` dans le script plutôt que la limite.
- La table de travail `~/code/pfa-ci/data/amex/tmp/stage_statements.parquet` est supprimée en fin d'exécution.

## Durées des étapes

| Étape | Durée |
| :--- | ---: |
| 0. Empreintes des CSV d'entrée (SHA-256) | 2 min 27 s |
| 1. Lecture de train_data.csv (DuckDB) vers la table de travail | 1 min 19 s |
| 2. Profil d'entrée (lignes, NULL, modalités brutes) | 3.4 s |
| 3a. Export statements.parquet (trié customer_ID, S_2) | 1 min 43 s |
| 3b. Export labels.parquet (trié customer_ID) | 0.5 s |
| 4a. Contrôle a — nombre de lignes | 0.1 s |
| 4b. Contrôle b — unicité des clés | 0.6 s |
| 4c. Contrôle c — dates S_2 | 0.3 s |
| 4d. Contrôle d — correspondance statements ↔ labels | 0.3 s |
| 4e. Contrôle e — valeurs de target | 0.0 s |
| 4f. Contrôle f — NULL par colonne avant / après | 9.8 s |
| 4g. Contrôle g — modalités catégorielles (bijection brut ↔ canonique) | 0.8 s |
| 4h. Contrôle h — écart float32 (176 colonnes) | 1 min 05 s |
| 4i. Contrôle i — tri de statements | 0.4 s |
| 5. Informations complémentaires et rapports | 0.4 s |
| 6. Empreintes des sorties et manifest | 14.6 s |
| **Total** | **7 min 07 s** |
