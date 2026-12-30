# T32 — Survie Telco, variables `survival_features_v2`

Résultats de `models/survival/train.py` ([contrat](../../../docs/contracts/survival-v1.md)). Telco est un jeu **fictif** (`data_origin = synthetic`) : ces chiffres ne valent pas pour de vrais clients.

## Données

| Élément | Valeur |
| --- | --- |
| Source | Hugging Face `N1ckser/telco-customer-churn`, révision `5f832665189617491c0999fad32e2dc9ad343d10` |
| `telco_clean.csv` | SHA-256 `c2b4f7acccabf3aa88f9dc25e1d66748255302c341e079efb54598767033cf1c` |
| `telco_clean.parquet` (même contenu, vérifié) | SHA-256 `e055cc78211a6e2a08703ef2bf6a16f43fe39eda922c661248ba4627ca041152` |
| Contrôle bloquant | 7 043 clients, 45 colonnes, 1 869 départs, aucun identifiant `SYNTH` |
| Code et run MLflow | `5056cba307d9bb65a4948a94473b48d74ab5bd7b`, `eb2c1aaf911a446da6f7bf3925164696` |

L'empreinte CSV notée par T15 (`943f2e9c…`) est celle du même fichier avec des fins de ligne Windows (CRLF) : convertir `c2b4f7ac…` en CRLF redonne exactement `943f2e9cd5c8a41715f5d68712f29817557ccac4c3aa5165d274ec76baa6a740`. Le contenu est identique.

Découpage 60/20/20 stratifié, graine 42 : 4 225, 1 409 et 1 409 clients. Pénalité choisie sur la validation : 0,001. Test utilisé une fois.

## Résultats sur le test (1 409 clients, 374 départs)

| Métrique | Kaplan-Meier | Cox |
| --- | ---: | ---: |
| C-index | 0,5000 | 0,8818 |
| Brier à 3 mois | 0,0771 | 0,0592 |
| Brier à 6 mois | 0,1051 | 0,0746 |
| Brier à 12 mois | 0,1283 | 0,0814 |
| Brier intégré (1 à 12 mois) | 0,1013 | 0,0704 |

Kaplan-Meier donne la même courbe à tous les clients : son C-index vaut 0,5 par construction.

| Calibration de Cox | 3 mois | 6 mois | 12 mois |
| --- | ---: | ---: | ---: |
| Survie moyenne prédite | 0,9137 | 0,8836 | 0,8307 |
| Survie observée (Kaplan-Meier) | 0,9152 | 0,8791 | 0,8456 |

## Fuite corrigée : `Offer`

`Offer` révélait la durée que le modèle doit prédire :

| Offre | Ancienneté observée (mois) |
| --- | ---: |
| Offer E | 1 à 10 |
| Offer D | 10 à 23 |
| Offer C | 24 à 39 |
| Offer B | 40 à 65 |
| Offer A | 66 à 72 |

Elle est retirée pour cette raison, pas à cause du score. Rien d'autre n'a changé après lecture du test.

| Test | Avant (v1, avec `Offer`) | Après (v2, sans `Offer`) |
| --- | ---: | ---: |
| C-index | 0,9098 | 0,8818 |
| Brier à 3 mois | 0,0521 | 0,0592 |
| Brier à 6 mois | 0,0599 | 0,0746 |
| Brier à 12 mois | 0,0589 | 0,0814 |
| Brier intégré | 0,0558 | 0,0704 |

Les scores baissent : une partie de la performance de la v1 venait de la fuite.

## Recherche d'autres fuites

Les 45 colonnes ont été examinées une à une, puis ensemble.

- Aucune autre variable conservée ne découpe l'ancienneté en tranches disjointes.
- `Contract` est liée à l'ancienneté (R² 0,43 à elle seule), mais chaque contrat couvre 1 à 72 mois : c'est une association, pas un codage.
- `Total Revenue`, `Total Charges` et `Total Long Distance Charges` cumulent l'ancienneté. Elles étaient déjà exclues.
- `Married` et `Partner` ont la même valeur pour tous les clients : doublon sans fuite.
- Retrouver l'ancienneté à partir des variables conservées (5 plis) donne un R² de 0,60 sans `Offer`, contre 0,76 avec. Le lien restant vient surtout du contrat et de l'abonnement.

## Limites

- Données fictives, un seul trimestre : découpage aléatoire, sans validation temporelle.
- Les variables sont celles du trimestre observé, pas celles de l'entrée du client.
- Au-delà de 72 mois, aucune survie n'est calculée.
