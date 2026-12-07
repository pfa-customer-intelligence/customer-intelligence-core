# Dictionnaire des données Silver AmEx

*Généré par `data_prep/amex/preprocess_amex.py` le 2026-12-07T13:08:53+00:00. Taux de manquants calculés sur l'export Silver ; signalements issus de `reports/column_profile.json` et des décisions proposées (issue #36).*

## Tables

| Table | Fichier | Grain | Clé | Lignes | Colonnes | Tri |
| :--- | :--- | :--- | ---: | ---: | ---: | :--- |
| `statements` | `statements.parquet` | un relevé mensuel d'un client | (customer_ID, S_2) | 5 531 451 | 192 | customer_ID, S_2 |
| `labels` | `labels.parquet` | un client | customer_ID | 458 913 | 3 | customer_ID |

Les deux tables sont reliées par `customer_ID` (chaque client de `statements` a exactement un label et inversement). Elles sont écrites hors dépôt, dans `~/code/pfa-ci/data/amex/silver/` par défaut, en Parquet compressé zstd.

## La cible : `target` (défaut de paiement)

- **Définition :** `target` = 1 si le client **fait défaut de paiement**, c'est-à-dire ne rembourse pas le montant dû, dans les **120 jours** qui suivent la date de son **dernier relevé** ; 0 sinon.
- **Horizon :** 120 jours après le dernier relevé. Tous les clients ont leur dernier relevé en 2018-03.
- **Prévalence :** 25.89 % de clients en défaut (118 828 sur 458 913). Classes conservées telles quelles (aucun rééquilibrage).
- **Ce n'est pas un churn.** Le churn désigne l'arrêt de la relation par le client (résiliation, départ vers un concurrent). Ici, le client peut rester client : l'événement est un **incident de crédit** (non-remboursement). Les deux notions ne doivent pas être confondues ni comparées directement.
- **Type :** entier 8 bits (`TINYINT`), valeurs 0 et 1 uniquement.

## Signalements

| Signalement | Signification | Colonnes |
| :--- | :--- | ---: |
| manquants > 95 % | plus de 95 % de NULL (conservées, NULL non imputés) | 13 |
| bloc de manquants Mx | même nombre exact de NULL que les autres colonnes du bloc (aucun traitement) | 61 |
| faible cardinalité | 1 à 2 valeurs distinctes ; type d'origine conservé (décision 11) | 2 |
| valeurs extrêmes | parmi les 20 colonnes les plus extrêmes ou asymétriques de l'inspection ; non écrêtées | 20 |
| bruit suspecté [0 ; 0,01] | ≥ 50 % des valeurs dans [0 ; 0,01), min ≥ 0, < 0,1 % de zéros exacts ; suspicion non vérifiée, valeurs conservées | 90 |

Colonnes à plus de 95 % de manquants : `D_73`, `D_87`, `D_88`, `D_108`, `D_110`, `D_111`, `B_39`, `B_42`, `D_134`, `D_135`, `D_136`, `D_137`, `D_138`.

### Blocs de manquants

| Bloc | NULL | Taux | Colonnes |
| :--- | ---: | ---: | :--- |
| M1 | 176 716 | 3.19 % | `D_113`, `D_114`, `D_115`, `D_116`, `D_117`, `D_118`, `D_119`, `D_120`, `D_121`, `D_122`, `D_123`, `D_124`, `D_125` |
| M2 | 2 016 | 0.04 % | `B_2`, `D_41`, `B_3`, `D_54`, `B_16`, `B_19`, `B_20`, `B_22`, `B_26`, `B_27`, `B_30`, `B_33`, `B_38` |
| M3 | 101 548 | 1.84 % | `D_103`, `D_104`, `D_107`, `D_128`, `D_129`, `D_130`, `D_131`, `D_139`, `D_141`, `D_143`, `D_145` |
| M4 | 5 336 752 | 96.48 % | `D_134`, `D_135`, `D_136`, `D_137`, `D_138` |
| M5 | 29 563 | 0.53 % | `D_52`, `D_84`, `D_89` |
| M6 | 5 500 117 | 99.43 % | `D_110`, `D_111` |
| M7 | 1 020 544 | 18.45 % | `S_3`, `S_7` |
| M8 | 274 319 | 4.96 % | `D_44`, `D_78` |
| M9 | 194 473 | 3.52 % | `D_69`, `D_83` |
| M10 | 21 773 | 0.39 % | `D_74`, `D_80` |
| M11 | 6 923 | 0.13 % | `B_15`, `B_25` |
| M12 | 56 | 0.00 % | `R_12`, `B_37` |
| M13 | 1 | 0.00 % | `R_7`, `R_14` |

*Un bloc indique un même nombre de NULL ; que ces NULL tombent sur les mêmes lignes n'a pas été vérifié.*

## Colonnes de `labels`

| Colonne | Type Silver | Rôle | Manquants | Description |
| :--- | :--- | :--- | ---: | :--- |
| `source` | VARCHAR | provenance | 0 % | constante `'amex'` (isolation des populations) |
| `customer_ID` | VARCHAR | clé | 0 % | identifiant anonymisé du client |
| `target` | TINYINT | cible | 0 % | défaut de paiement à 120 jours (1) ou non (0) |

## Colonnes de `statements`

Familles : D délinquance, S dépenses, P paiement, B solde, R risque. Les variables sont anonymisées par AmEx ; seul leur préfixe indique la famille. Catégorielles : texte canonique (« 2.0 » → « 2 », « -1 » conservé, NULL conservé), sans encodage.

| Colonne | Table | Type Silver | Préfixe | Famille | Rôle | Manquants | Signalements |
| :--- | :--- | :--- | :--- | :--- | :--- | ---: | :--- |
| `source` | statements | VARCHAR | — | — | provenance | 0.00 % | constante `'amex'` (isolation des populations) |
| `is_synthetic` | statements | BOOLEAN | — | — | provenance | 0.00 % | constante `false` : données observées, non synthétiques |
| `customer_ID` | statements | VARCHAR | — | — | clé | 0.00 % | identifiant anonymisé du client |
| `S_2` | statements | DATE | — | — | clé, date | 0.00 % | date du relevé mensuel |
| `P_2` | statements | FLOAT | P | Paiement | numérique | 0.83 % |  |
| `D_39` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_1` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `B_2` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2 |
| `R_1` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `S_3` | statements | FLOAT | S | Dépenses | numérique | 18.45 % | bloc de manquants M7 |
| `D_41` | statements | FLOAT | D | Délinquance | numérique | 0.04 % | bloc de manquants M2; bruit suspecté [0 ; 0,01] |
| `B_3` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2; bruit suspecté [0 ; 0,01] |
| `D_42` | statements | FLOAT | D | Délinquance | numérique | 85.69 % |  |
| `D_43` | statements | FLOAT | D | Délinquance | numérique | 29.98 % |  |
| `D_44` | statements | FLOAT | D | Délinquance | numérique | 4.96 % | bloc de manquants M8; bruit suspecté [0 ; 0,01] |
| `B_4` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `D_45` | statements | FLOAT | D | Délinquance | numérique | 0.04 % |  |
| `B_5` | statements | FLOAT | B | Solde | numérique | 0.00 % | valeurs extrêmes |
| `R_2` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_46` | statements | FLOAT | D | Délinquance | numérique | 21.91 % |  |
| `D_47` | statements | FLOAT | D | Délinquance | numérique | 0.00 % |  |
| `D_48` | statements | FLOAT | D | Délinquance | numérique | 12.99 % |  |
| `D_49` | statements | FLOAT | D | Délinquance | numérique | 90.14 % |  |
| `B_6` | statements | FLOAT | B | Solde | numérique | 0.00 % | valeurs extrêmes |
| `B_7` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `B_8` | statements | FLOAT | B | Solde | numérique | 0.40 % | bruit suspecté [0 ; 0,01] |
| `D_50` | statements | FLOAT | D | Délinquance | numérique | 56.81 % |  |
| `D_51` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_9` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `R_3` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_52` | statements | FLOAT | D | Délinquance | numérique | 0.53 % | bloc de manquants M5 |
| `P_3` | statements | FLOAT | P | Paiement | numérique | 5.45 % |  |
| `B_10` | statements | FLOAT | B | Solde | numérique | 0.00 % | valeurs extrêmes |
| `D_53` | statements | FLOAT | D | Délinquance | numérique | 73.84 % |  |
| `S_5` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | valeurs extrêmes |
| `B_11` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `S_6` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_54` | statements | FLOAT | D | Délinquance | numérique | 0.04 % | bloc de manquants M2 |
| `R_4` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `S_7` | statements | FLOAT | S | Dépenses | numérique | 18.45 % | bloc de manquants M7 |
| `B_12` | statements | FLOAT | B | Solde | numérique | 0.00 % | valeurs extrêmes |
| `S_8` | statements | FLOAT | S | Dépenses | numérique | 0.00 % |  |
| `D_55` | statements | FLOAT | D | Délinquance | numérique | 3.34 % |  |
| `D_56` | statements | FLOAT | D | Délinquance | numérique | 54.07 % |  |
| `B_13` | statements | FLOAT | B | Solde | numérique | 0.90 % | valeurs extrêmes |
| `R_5` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_58` | statements | FLOAT | D | Délinquance | numérique | 0.00 % |  |
| `S_9` | statements | FLOAT | S | Dépenses | numérique | 53.04 % |  |
| `B_14` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `D_59` | statements | FLOAT | D | Délinquance | numérique | 1.93 % |  |
| `D_60` | statements | FLOAT | D | Délinquance | numérique | 0.00 % |  |
| `D_61` | statements | FLOAT | D | Délinquance | numérique | 10.81 % | valeurs extrêmes |
| `B_15` | statements | FLOAT | B | Solde | numérique | 0.13 % | bloc de manquants M11 |
| `S_11` | statements | FLOAT | S | Dépenses | numérique | 0.00 % |  |
| `D_62` | statements | FLOAT | D | Délinquance | numérique | 13.71 % |  |
| `D_63` | statements | VARCHAR | D | Délinquance | catégorielle | 0.00 % |  |
| `D_64` | statements | VARCHAR | D | Délinquance | catégorielle | 3.93 % |  |
| `D_65` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `B_16` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2 |
| `B_17` | statements | FLOAT | B | Solde | numérique | 56.72 % |  |
| `B_18` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `B_19` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2; bruit suspecté [0 ; 0,01] |
| `D_66` | statements | VARCHAR | D | Délinquance | catégorielle | 88.73 % |  |
| `B_20` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2; bruit suspecté [0 ; 0,01] |
| `D_68` | statements | VARCHAR | D | Délinquance | catégorielle | 3.91 % |  |
| `S_12` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | valeurs extrêmes |
| `R_6` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `S_13` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_21` | statements | FLOAT | B | Solde | numérique | 0.00 % | valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `D_69` | statements | FLOAT | D | Délinquance | numérique | 3.52 % | bloc de manquants M9; valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `B_22` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2; bruit suspecté [0 ; 0,01] |
| `D_70` | statements | FLOAT | D | Délinquance | numérique | 1.72 % | bruit suspecté [0 ; 0,01] |
| `D_71` | statements | FLOAT | D | Délinquance | numérique | 0.00 % |  |
| `D_72` | statements | FLOAT | D | Délinquance | numérique | 0.43 % | bruit suspecté [0 ; 0,01] |
| `S_15` | statements | FLOAT | S | Dépenses | numérique | 0.00 % |  |
| `B_23` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `D_73` | statements | FLOAT | D | Délinquance | numérique | 98.99 % | manquants > 95 % |
| `P_4` | statements | FLOAT | P | Paiement | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_74` | statements | FLOAT | D | Délinquance | numérique | 0.39 % | bloc de manquants M10 |
| `D_75` | statements | FLOAT | D | Délinquance | numérique | 0.00 % |  |
| `D_76` | statements | FLOAT | D | Délinquance | numérique | 88.75 % |  |
| `B_24` | statements | FLOAT | B | Solde | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_7` | statements | FLOAT | R | Risque | numérique | 0.00 % | bloc de manquants M13; valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `D_77` | statements | FLOAT | D | Délinquance | numérique | 45.45 % |  |
| `B_25` | statements | FLOAT | B | Solde | numérique | 0.13 % | bloc de manquants M11 |
| `B_26` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2; valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `D_78` | statements | FLOAT | D | Délinquance | numérique | 4.96 % | bloc de manquants M8; bruit suspecté [0 ; 0,01] |
| `D_79` | statements | FLOAT | D | Délinquance | numérique | 1.37 % | bruit suspecté [0 ; 0,01] |
| `R_8` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_9` | statements | FLOAT | R | Risque | numérique | 94.35 % |  |
| `S_16` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `D_80` | statements | FLOAT | D | Délinquance | numérique | 0.39 % | bloc de manquants M10; bruit suspecté [0 ; 0,01] |
| `R_10` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_11` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_27` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2; bruit suspecté [0 ; 0,01] |
| `D_81` | statements | FLOAT | D | Délinquance | numérique | 0.46 % | bruit suspecté [0 ; 0,01] |
| `D_82` | statements | FLOAT | D | Délinquance | numérique | 73.37 % |  |
| `S_17` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_12` | statements | FLOAT | R | Risque | numérique | 0.00 % | bloc de manquants M12 |
| `B_28` | statements | FLOAT | B | Solde | numérique | 0.00 % |  |
| `R_13` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_83` | statements | FLOAT | D | Délinquance | numérique | 3.52 % | bloc de manquants M9; bruit suspecté [0 ; 0,01] |
| `R_14` | statements | FLOAT | R | Risque | numérique | 0.00 % | bloc de manquants M13; valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `R_15` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_84` | statements | FLOAT | D | Délinquance | numérique | 0.53 % | bloc de manquants M5; bruit suspecté [0 ; 0,01] |
| `R_16` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_29` | statements | FLOAT | B | Solde | numérique | 93.10 % | bruit suspecté [0 ; 0,01] |
| `B_30` | statements | VARCHAR | B | Solde | catégorielle | 0.04 % | bloc de manquants M2 |
| `S_18` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_86` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_87` | statements | FLOAT | D | Délinquance | numérique | 99.93 % | manquants > 95 %; faible cardinalité (1 valeur distincte) |
| `R_17` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_18` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_88` | statements | FLOAT | D | Délinquance | numérique | 99.89 % | manquants > 95 % |
| `B_31` | statements | BIGINT | B | Solde | numérique | 0.00 % | faible cardinalité (2 valeurs distinctes) |
| `S_19` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_19` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_32` | statements | FLOAT | B | Solde | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `S_20` | statements | FLOAT | S | Dépenses | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_20` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_21` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_33` | statements | FLOAT | B | Solde | numérique | 0.04 % | bloc de manquants M2 |
| `D_89` | statements | FLOAT | D | Délinquance | numérique | 0.53 % | bloc de manquants M5; bruit suspecté [0 ; 0,01] |
| `R_22` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_23` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_91` | statements | FLOAT | D | Délinquance | numérique | 2.84 % | bruit suspecté [0 ; 0,01] |
| `D_92` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_93` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_94` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_24` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `R_25` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_96` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `S_22` | statements | FLOAT | S | Dépenses | numérique | 0.34 % |  |
| `S_23` | statements | FLOAT | S | Dépenses | numérique | 0.01 % | valeurs extrêmes |
| `S_24` | statements | FLOAT | S | Dépenses | numérique | 0.34 % |  |
| `S_25` | statements | FLOAT | S | Dépenses | numérique | 0.23 % |  |
| `S_26` | statements | FLOAT | S | Dépenses | numérique | 0.01 % | valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `D_102` | statements | FLOAT | D | Délinquance | numérique | 0.73 % | bruit suspecté [0 ; 0,01] |
| `D_103` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `D_104` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `D_105` | statements | FLOAT | D | Délinquance | numérique | 54.62 % |  |
| `D_106` | statements | FLOAT | D | Délinquance | numérique | 90.21 % | valeurs extrêmes |
| `D_107` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `B_36` | statements | FLOAT | B | Solde | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `B_37` | statements | FLOAT | B | Solde | numérique | 0.00 % | bloc de manquants M12 |
| `R_26` | statements | FLOAT | R | Risque | numérique | 88.98 % |  |
| `R_27` | statements | FLOAT | R | Risque | numérique | 2.33 % |  |
| `B_38` | statements | VARCHAR | B | Solde | catégorielle | 0.04 % | bloc de manquants M2 |
| `D_108` | statements | FLOAT | D | Délinquance | numérique | 99.48 % | manquants > 95 %; bruit suspecté [0 ; 0,01] |
| `D_109` | statements | FLOAT | D | Délinquance | numérique | 0.03 % | bruit suspecté [0 ; 0,01] |
| `D_110` | statements | FLOAT | D | Délinquance | numérique | 99.43 % | manquants > 95 %; bloc de manquants M6 |
| `D_111` | statements | FLOAT | D | Délinquance | numérique | 99.43 % | manquants > 95 %; bloc de manquants M6 |
| `B_39` | statements | FLOAT | B | Solde | numérique | 99.39 % | manquants > 95 % |
| `D_112` | statements | FLOAT | D | Délinquance | numérique | 0.05 % |  |
| `B_40` | statements | FLOAT | B | Solde | numérique | 0.00 % | valeurs extrêmes |
| `S_27` | statements | FLOAT | S | Dépenses | numérique | 25.33 % |  |
| `D_113` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1; bruit suspecté [0 ; 0,01] |
| `D_114` | statements | VARCHAR | D | Délinquance | catégorielle | 3.19 % | bloc de manquants M1 |
| `D_115` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1 |
| `D_116` | statements | VARCHAR | D | Délinquance | catégorielle | 3.19 % | bloc de manquants M1 |
| `D_117` | statements | VARCHAR | D | Délinquance | catégorielle | 3.19 % | bloc de manquants M1 |
| `D_118` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1 |
| `D_119` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1 |
| `D_120` | statements | VARCHAR | D | Délinquance | catégorielle | 3.19 % | bloc de manquants M1 |
| `D_121` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1 |
| `D_122` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1 |
| `D_123` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1; valeurs extrêmes; bruit suspecté [0 ; 0,01] |
| `D_124` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1 |
| `D_125` | statements | FLOAT | D | Délinquance | numérique | 3.19 % | bloc de manquants M1; bruit suspecté [0 ; 0,01] |
| `D_126` | statements | VARCHAR | D | Délinquance | catégorielle | 2.11 % |  |
| `D_127` | statements | FLOAT | D | Délinquance | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_128` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3 |
| `D_129` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `B_41` | statements | FLOAT | B | Solde | numérique | 0.01 % | bruit suspecté [0 ; 0,01] |
| `B_42` | statements | FLOAT | B | Solde | numérique | 98.71 % | manquants > 95 % |
| `D_130` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `D_131` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `D_132` | statements | FLOAT | D | Délinquance | numérique | 90.19 % |  |
| `D_133` | statements | FLOAT | D | Délinquance | numérique | 0.77 % | bruit suspecté [0 ; 0,01] |
| `R_28` | statements | FLOAT | R | Risque | numérique | 0.00 % | bruit suspecté [0 ; 0,01] |
| `D_134` | statements | FLOAT | D | Délinquance | numérique | 96.48 % | manquants > 95 %; bloc de manquants M4 |
| `D_135` | statements | FLOAT | D | Délinquance | numérique | 96.48 % | manquants > 95 %; bloc de manquants M4; bruit suspecté [0 ; 0,01] |
| `D_136` | statements | FLOAT | D | Délinquance | numérique | 96.48 % | manquants > 95 %; bloc de manquants M4 |
| `D_137` | statements | FLOAT | D | Délinquance | numérique | 96.48 % | manquants > 95 %; bloc de manquants M4; bruit suspecté [0 ; 0,01] |
| `D_138` | statements | FLOAT | D | Délinquance | numérique | 96.48 % | manquants > 95 %; bloc de manquants M4; bruit suspecté [0 ; 0,01] |
| `D_139` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `D_140` | statements | FLOAT | D | Délinquance | numérique | 0.73 % | bruit suspecté [0 ; 0,01] |
| `D_141` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `D_142` | statements | FLOAT | D | Délinquance | numérique | 82.93 % |  |
| `D_143` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
| `D_144` | statements | FLOAT | D | Délinquance | numérique | 0.74 % | bruit suspecté [0 ; 0,01] |
| `D_145` | statements | FLOAT | D | Délinquance | numérique | 1.84 % | bloc de manquants M3; bruit suspecté [0 ; 0,01] |
