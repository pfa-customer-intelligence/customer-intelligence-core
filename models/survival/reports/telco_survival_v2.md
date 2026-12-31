# T32 — Survie Telco, modèle `survival_v2`

Résultats de `models/survival/train.py` ([contrat](../../../docs/contracts/survival-v2.md)). Telco est un jeu **fictif** (`data_origin = synthetic`) : ces chiffres ne valent pas pour de vrais clients.

## Données

| Élément | Valeur |
| --- | --- |
| Source | Hugging Face `N1ckser/telco-customer-churn`, révision `5f832665189617491c0999fad32e2dc9ad343d10` |
| `telco_clean.csv` | SHA-256 `c2b4f7acccabf3aa88f9dc25e1d66748255302c341e079efb54598767033cf1c` |
| `telco_clean.parquet` (même contenu, vérifié) | SHA-256 `e055cc78211a6e2a08703ef2bf6a16f43fe39eda922c661248ba4627ca041152` |
| Contrôle bloquant | 7 043 clients, 45 colonnes, 1 869 départs, aucun identifiant `SYNTH` |
| Code et run MLflow | `a509d807c108dce2fe2c4bc1c464c10b507ad48c`, `c2bfd117834b430abc6f0716df3c116a` |
| Empreinte du modèle | `9fad1e1f9c62725a110ac510e78f9e0ac2714650fa96b364ac3b081a1390f268` |

L'empreinte CSV notée par T15 (`943f2e9c…`) est celle du même fichier avec des fins de ligne Windows (CRLF) : convertir `c2b4f7ac…` en CRLF redonne exactement `943f2e9cd5c8a41715f5d68712f29817557ccac4c3aa5165d274ec76baa6a740`. Le contenu est identique.

Découpage 60/20/20 stratifié, graine 42 : 4 225, 1 409 et 1 409 clients. Pénalité choisie sur la validation : 0,001.

## Pourquoi une nouvelle version : troncature à gauche

Les clients ne sont observés que pendant **un trimestre**. Le modèle précédent les comptait pourtant à risque depuis le mois 0 : un client de 40 mois apportait 40 mois sans départ, alors que ceux qui étaient partis avant n'apparaissent pas dans le fichier. Le risque mensuel était donc très sous-estimé.

La calibration d'alors ne le montrait pas : elle comparait le modèle à un Kaplan-Meier calculé avec le même défaut.

**Correction** : chaque client entre à risque à `max(Tenure in Months - 3, 0)`. **Hypothèse** : la fenêtre d'observation dure exactement 3 mois.

**Risque de base** : avec `entry_col`, lifelines 0.30.3 tient compte de l'entrée pour les coefficients, mais pas pour le risque de base rendu. Vérifié dans son code et par un test. Sur l'apprentissage, il prévoit 179 départs. Notre calcul de Breslow, avec l'ensemble à risque {entrée < t ≤ durée}, en prévoit 1 121,0 pour 1 121 observés. Il est vérifié sur un exemple calculé à la main.

## Avant et après, mêmes clients de test

1 409 clients, 374 départs. Les deux modèles sont mesurés avec les **mêmes** métriques, adaptées à l'entrée retardée. Les variables sont identiques.

| Test | Avant (à risque dès 0) | Après (entrée retardée) | Kaplan-Meier avec entrée |
| --- | ---: | ---: | ---: |
| C-index, paires à risque au même moment (29 273) | 0,7195 | 0,7301 | 0,5000 |
| Départs prédits sur le trimestre (observé : 26,54 %) | 5,89 % | 20,99 % | 24,94 % |
| Brier sur le trimestre | 0,2115 | 0,1324 | 0,1756 |

| Validation | Après | Kaplan-Meier avec entrée |
| --- | ---: | ---: |
| C-index | 0,7255 | 0,5000 |
| Départs prédits | 20,65 % | 24,25 % |
| Brier | 0,1349 | 0,1711 |

| Survie moyenne des clients actifs | Avant | Après |
| --- | ---: | ---: |
| 3 mois (4 546 clients) | 0,9625 | 0,8585 |
| 6 mois (4 280 clients) | 0,9289 | 0,7534 |
| 12 mois (3 860 clients) | 0,8667 | 0,6064 |

Le test avait déjà servi à mesurer le modèle précédent. La correction vient d'un défaut de méthode, pas du score : ni les variables ni la pénalité n'ont été réglées sur le test.

**Métriques retirées.** L'ancien C-index de Harrell et les anciens Brier IPCW ne sont plus valables : ils comparaient des clients qui n'étaient pas observés au même moment et supposaient un suivi depuis le mois 0.

## Contrôle bloquant : départs prédits et observés

L'entraînement s'arrête si le risque cumulé s'écarte de plus de 1 % des départs observés, ou si les probabilités s'en écartent de plus de 25 %.

| Apprentissage (4 225 clients, 1 121 départs observés) | Avant | Après |
| --- | ---: | ---: |
| Somme des risques cumulés | 266,9 | 1 121,0 |
| Somme des probabilités de départ | 237,6 | 849,1 |
| Taux de départ prédit (observé : 26,53 %) | 5,62 % | 20,10 % |

**Écart restant.** Le total des risques est exact, mais une probabilité vaut `1 − exp(−risque)`, toujours inférieure au risque. La différence vient surtout des clients à risque très élevé : 136 ont un risque cumulé supérieur à 1. Un calcul en temps discret (essayé pour comprendre, non retenu) donnerait 949,7 départs : le reste vient de l'ajustement du modèle. L'écart de 24,3 % est **juste sous** la tolérance de 25 %, fixée avant l'entraînement. Le modèle sous-estime encore les départs, surtout chez les nouveaux clients :

| Ancienneté | Taux observé | Probabilité prédite | Risque cumulé moyen |
| --- | ---: | ---: | ---: |
| 1 à 3 mois | 0,587 | 0,357 | 0,505 |
| 4 à 12 mois | 0,392 | 0,312 | 0,430 |
| 13 à 24 mois | 0,292 | 0,242 | 0,316 |
| 25 à 48 mois | 0,197 | 0,164 | 0,201 |
| 49 à 72 mois | 0,094 | 0,083 | 0,098 |

## Calibration sur le test, par tranche de risque

| Dixième | Prédit | Observé |
| --- | ---: | ---: |
| 1 (risque le plus bas) | 0,007 | 0,007 |
| 2 | 0,019 | 0,028 |
| 3 | 0,036 | 0,014 |
| 4 | 0,064 | 0,099 |
| 5 | 0,101 | 0,113 |
| 6 | 0,155 | 0,243 |
| 7 | 0,241 | 0,262 |
| 8 | 0,351 | 0,461 |
| 9 | 0,468 | 0,631 |
| 10 (risque le plus haut) | 0,656 | 0,794 |

L'ordre est presque toujours respecté. Les tranches hautes sont sous-estimées de 11 à 16 points.

## Cohérence avec le modèle de churn

Probabilité de churn contre `1 − survie à 3 mois`, sur les 4 546 clients actifs qui ont les deux :

| Mesure | Avant | Après |
| --- | ---: | ---: |
| Corrélation de Pearson / Spearman | 0,598 / 0,789 | 0,940 / 0,950 |
| Moyenne churn / moyenne départ à 3 mois | 18,40 % / 3,75 % | 18,40 % / 14,15 % |
| Écart moyen / écart absolu moyen | 14,65 / 14,98 points | 4,24 / 5,34 points |
| Clients avec plus de 50 points d'écart | 169 | 0 |

Exemple, `telco:5937-EORGB` (15 mois) : churn 82,74 % ; survie à 3 mois 96,7 % avant, **40,3 %** après.

Un écart reste normal. Le churn estime le risque du trimestre **observé** ; la survie prolonge vers les 3 mois **suivants**, sachant que le client est encore là.

## Fuite corrigée auparavant : `Offer`

`Offer` révélait la durée à prédire : Offer E = 1 à 10 mois, D = 10 à 23, C = 24 à 39, B = 40 à 65, A = 66 à 72. Elle est exclue depuis `survival_features_v2`. 

| Avant, métriques retirées depuis (non comparables à celles d'aujourd'hui) | Avec `Offer` | Sans `Offer` |
| --- | ---: | ---: |
| C-index de Harrell | 0,9098 | 0,8818 |
| Brier intégré IPCW | 0,0558 | 0,0704 |

## Recherche d'autres fuites

Les 45 colonnes ont été examinées une à une, puis ensemble.

- Aucune autre variable conservée ne découpe l'ancienneté en tranches disjointes.
- `Contract` est liée à l'ancienneté (R² 0,43 à elle seule), mais chaque contrat couvre 1 à 72 mois : c'est une association, pas un codage.
- `Total Revenue`, `Total Charges` et `Total Long Distance Charges` cumulent l'ancienneté. Elles étaient déjà exclues.
- `Married` et `Partner` ont la même valeur pour tous les clients : doublon sans fuite.
- Retrouver l'ancienneté à partir des variables conservées (5 plis) donne un R² de 0,60 sans `Offer`, contre 0,76 avec. Le lien restant vient surtout du contrat et de l'abonnement.

## Limites

- **On prolonge sur 12 mois un risque mesuré sur un seul trimestre.** Rien ne permet de vérifier la survie à 6 et 12 mois.
- Données fictives, un seul trimestre : découpage aléatoire, sans validation temporelle.
- La fenêtre de 3 mois est une hypothèse. La date exacte de départ dans le trimestre n'est pas connue.
- Le modèle sous-estime encore les départs (20,99 % prédits pour 26,54 % observés sur le test).
- Les variables sont celles du trimestre observé, pas celles de l'entrée du client.
- Au-delà de 72 mois, aucune survie n'est calculée.
