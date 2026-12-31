# T33 — Survie KKBox, modèle `kkbox_survival_v1`

Résultats de `models/survival/kkbox_train.py` et `kkbox_landmark.py` ([contrat](../../../docs/contracts/survival-v2.md#kkbox)). Données **observées** (`data_origin = observed`).

## Données

| Élément | Valeur |
| --- | --- |
| Source | Kaggle, compétition `kkbox-churn-prediction-challenge` : `transactions.csv`, `transactions_v2.csv`, `members_v3.csv` |
| `transactions_clean.parquet` | SHA-256 `977a0871a302de9e6af466eacf3b6bedb29d4f5c50422c10b393ea79e56d9893` |
| `members_clean.parquet` | SHA-256 `4d319b2ea2d2cec2dcbf49035dac19dbaa48b836260cb5766d71c315176d0376` |
| Code et run MLflow | `fdd15c2f040e7191b1d26428e483621f8ead93b5`, `ef23c58bee2f4dae8e201725192c6911` |
| Empreinte du modèle | `874873186463cdd014e39fb0d9181c0dae729af47f3b8a221d60954ccc341f59` |

Les CSV `_v2` et `_v3` ont l'empreinte notée par T02 (`data_prep/kkbox/reports/manifeste_sources.csv`). Celles de tous les CSV sont dans le [rapport churn](../../churn/reports/kkbox_churn_v1.md).

| Population | Membres |
| --- | ---: |
| Avec au moins une transaction non annulée | 2 409 913 |
| Échantillon fixe, graine 42 | 200 000 |
| Écartés : sans date d'inscription | 35 825 |
| Écartés : départ ou censure avant l'inscription | 1 357 |
| Écartés : aucun suivi observable après l'entrée | 1 084 |
| **Suivis** | **161 734** |

Découpage 60/20/20 par membre : 97 040, 32 347 et 32 347. Départs observés : 59,23 % sur le test. Le modèle ne représente pas les 17,9 % de membres sans date d'inscription : on ne sait pas s'ils se comportent comme les autres.

Les transactions vont de janvier 2015 à mars 2017. Un départ n'est connu que pour une expiration au plus tard le 01/03/2017.

## Méthode

- **Entrée retardée** : un membre inscrit en 2010 et vu à partir de 2015 n'est à risque qu'à partir de 2015. Ceux qui sont partis avant ne sont pas dans les fichiers.
- **Risque de base** de Breslow, ensemble à risque {entrée < t ≤ durée}, comme pour Telco.
- **Coefficients** ajustés par notre fonction `fit_cox` : avec une entrée retardée, lifelines est trop lent sur cet effectif. Un test donne les mêmes coefficients que lifelines à 1e-5 près.
- **Pénalité** choisie sur la validation, Brier moyen aux trois horizons : 0,001, la plus faible de la grille.

## Contrôle bloquant sur l'apprentissage

Risque cumulé : 57 474,0 départs attendus pour 57 474 observés.

| Horizon après l'entrée | Départs observés | Départs prédits |
| --- | ---: | ---: |
| 90 jours | 34 458 | 32 074 |
| 180 jours | 29 675 | 29 954 |
| 365 jours | 31 068 | 33 014 |

## Résultats sur le test, depuis l'entrée du membre

C-index entre membres à risque au même moment (87 665 521 paires) : **0,7989** (validation 0,8023, Kaplan-Meier 0,5).

| Horizon | Membres suivis | Départs observés | Prédits, Cox | Prédits, Kaplan-Meier | Brier, Cox | Brier, Kaplan-Meier |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 90 jours | 30 643 | 37,61 % | 34,97 % | 21,87 % | 0,1229 | 0,2680 |
| 180 jours | 26 326 | 37,80 % | 38,01 % | 35,76 % | 0,1429 | 0,2416 |
| 365 jours | 22 048 | 47,18 % | 49,97 % | 54,51 % | 0,1706 | 0,2565 |

Kaplan-Meier sous-estime les départs à 90 jours : il ne dépend que de l'ancienneté, alors que beaucoup de départs suivent de près la première transaction observée.

Calibration à 90 jours, par dixième de risque :

| Dixième | Membres | Prédit | Observé |
| ---: | ---: | ---: | ---: |
| 1 | 3 102 | 4,36 % | 2,84 % |
| 2 | 3 027 | 6,96 % | 5,68 % |
| 3 | 3 064 | 8,45 % | 12,92 % |
| 4 | 4 346 | 11,55 % | 8,47 % |
| 5 | 1 783 | 14,42 % | 44,42 % |
| 6 | 3 064 | 20,25 % | 23,40 % |
| 7 | 3 064 | 30,32 % | 39,03 % |
| 8 | 3 064 | 58,13 % | 64,56 % |
| 9 | 3 066 | 96,60 % | 91,91 % |
| 10 | 3 063 | 99,88 % | 97,91 % |

L'ordre n'est pas parfait : le 3e et surtout le 5e dixième partent plus que prévu.

## Résultats sur le test, en conditions d'usage

Le score et la CLV s'appliquent à des abonnés déjà suivis, pas à des membres qui entrent. On se place donc à une date passée, avec les seules transactions antérieures, et on compare aux départs réels. Le modèle n'est pas réajusté.

| Date | Abonnés | Horizon | Départs observés | Départs prédits | Brier | Brier d'un taux constant |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| 01/09/2015 | 10 543 | 90 jours | 12,21 % | 12,51 % | 0,1093 | 0,1072 |
| 01/09/2015 | 10 543 | 180 jours | 19,85 % | 21,70 % | 0,1615 | 0,1591 |
| 01/09/2015 | 10 543 | 365 jours | 40,76 % | 36,36 % | 0,2133 | 0,2415 |
| 01/03/2016 | 12 654 | 90 jours | 18,86 % | 12,36 % | 0,1437 | 0,1530 |
| 01/03/2016 | 12 654 | 180 jours | 24,20 % | 21,47 % | 0,1589 | 0,1834 |
| 01/03/2016 | 12 654 | 365 jours | 33,80 % | 35,82 % | 0,1961 | 0,2237 |

Le taux constant est le taux réellement observé : une référence favorable, inconnue à la date de la prédiction.

- À un an, les départs prédits sont à 2 à 4,4 points de l'observé, et le modèle fait mieux que le taux constant.
- À 90 et 180 jours, l'apport est faible. En septembre 2015, il fait même un peu moins bien que le taux constant ; en mars 2016, il sous-estime les départs à 90 jours (12,36 % contre 18,86 %).
- Pour le risque à court terme, utiliser le modèle de churn, qui lit l'activité récente.

## Recherche de fuites

Part de la durée et de l'entrée expliquée par chaque variable (R² d'une moyenne par modalité, apprentissage) :

| Variable | Modalités | R² durée | R² entrée |
| --- | ---: | ---: | ---: |
| `registered_via` | 6 | 0,274 | 0,278 |
| `payment_method_id` | 38 | 0,218 | 0,220 |
| `age` | 21 | 0,210 | 0,210 |
| `city` | 21 | 0,168 | 0,162 |
| `gender` | 3 | 0,146 | 0,156 |
| `actual_amount_paid` | 7 | 0,136 | 0,076 |
| `payment_plan_days` | 5 | 0,133 | 0,108 |
| `plan_list_price` | 7 | 0,053 | 0,016 |
| `is_auto_renew` | 2 | 0,022 | 0,002 |

Aucune variable ne découpe la durée comme `Offer` le faisait pour Telco : le maximum est 0,27, et aucune modalité d'au moins 100 membres n'est composée seulement de départs ou seulement de censures. Le lien entre `registered_via` et la durée vient peut-être de canaux d'inscription qui changent avec les années ; ce n'est pas vérifié.

Exclus, car ils fixent la durée ou sont connus après l'entrée : date d'inscription, date de première transaction, ancienneté à l'entrée, expiration, annulation, transactions suivantes, journaux d'écoute, `is_churn`.

## Limites

- Seul le **premier** départ est modélisé. Un membre parti puis revenu n'a pas de survie (`departed_before`).
- La fiche membre n'est pas datée : ville, âge et genre sont supposés inchangés depuis l'entrée.
- `transactions` commence en janvier 2015 : la première transaction observée n'est pas toujours la première du membre.
- La pénalité retenue est la plus faible de la grille : une valeur plus petite n'a pas été essayée.
- Le découpage est fait par membre, pas par date. Les conditions d'usage donnent une vérification à deux dates passées, mais sur des membres dont la période a servi à l'apprentissage du risque de base.
