# Contrat T38 : défaut de paiement AmEx v2

Le modèle prédit un **défaut de paiement**, jamais un churn. Ce contrat complète le [contrat v1](amex-default-v1.md), qui reste valable : même source, même clé, même date de référence, même label `amex_default_label_v1` et même découpage (graine 42).

Code : `models/default/history.py` (variables) et `models/default/model_v2.py` (modèle). Réglages : [`amex_default_v2.json`](../../models/default/configs/amex_default_v2.json). Mesures : [rapport v2](../../models/default/reports/amex_default_v2.md).

## Variables `amex_default_features_v2`

v1 lit le dernier relevé. v2 lit tous les relevés du client, de 1 à 13. Aucun label et aucun autre client n'entrent dans le calcul.

| Suffixe | Calcul sur les relevés du client |
| --- | --- |
| `_last` | valeur du dernier relevé, identique à v1 |
| `_first` | valeur du premier relevé |
| `_mean`, `_std`, `_min`, `_max` | moyenne, écart type (n − 1), minimum, maximum des valeurs présentes |
| `_last_minus_mean` | dernière valeur moins moyenne |
| `_last_minus_first` | dernière valeur moins première |
| `_distinct` | nombre de valeurs différentes, pour les 11 variables catégorielles |

| Variable d'historique | Calcul |
| --- | --- |
| `n_statements` | nombre de relevés |
| `days_covered` | jours entre le premier et le dernier relevé |
| `mean_days_between` | écart moyen entre deux relevés, en jours |
| `last_days_between` | jours entre les deux derniers relevés |

Les 177 variables numériques ont 8 mesures, les 11 catégorielles en ont 2 : avec les 4 variables d'historique, 1 442 variables en `float32`.

**Valeurs absentes.** Une valeur absente du dernier ou du premier relevé reste absente, même si un autre relevé la contient. Aucune imputation : les arbres lisent les valeurs absentes. Un client avec un seul relevé n'a ni écart type, ni évolution, ni écart entre relevés.

**Catégorielles.** Codes entiers appris sur la partition d'apprentissage. Une valeur inconnue de l'apprentissage devient absente.

**Sens des variables.** Les noms d'origine (`P_2`, `D_39`…) sont anonymes. L'application traduit la mesure, par exemple « P_2, moyenne des relevés », jamais la variable.

## Familles

Les jeux sont emboîtés, pour mesurer l'apport de chaque ajout : dernier relevé (les 189 variables de v1), puis moyennes et extrêmes, puis évolutions, avec les catégorielles et les durées.

