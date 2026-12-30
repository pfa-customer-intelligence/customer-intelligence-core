# Contrat T12 / T32 — Survie v2

Le modèle de survie donne, pour chaque client, des **probabilités** de rester client à des horizons explicites. Il n'annonce jamais de date de départ certaine ni de durée « restante » ponctuelle. Code : `models/survival/`.

**Changement de v1 à v2 (T32)** : les clients ne sont plus comptés à risque depuis le mois 0, mais depuis leur entrée dans la fenêtre observée. Un modèle v1 est refusé par `predict.py` (`survival_version` attendue : `survival_v2`). Résultats et comparaison : [rapport](../../models/survival/reports/telco_survival_v2.md).

## Telco (apprentissage et évaluation)

**Entrée** : `telco_clean` (T01, Parquet ou CSV), une ligne par client. Clé `customer_key` = `telco:<Customer ID>` ; si la colonne manque, elle est reconstruite depuis `Customer ID`.

| Élément | Définition |
| --- | --- |
| Durée | `Tenure in Months`, ancienneté en mois à la fin du trimestre observé (strictement positive) |
| Entrée | `max(Tenure in Months - 3, 0)` : le client n'est à risque que pendant le trimestre observé. **Hypothèse : fenêtre d'observation de 3 mois** |
| Événement | `Churn = 1` : départ pendant le trimestre |
| Censure | À droite, à l'ancienneté, pour tous les autres clients (`Churn = 0`), y compris les 454 clients arrivés dans le trimestre |
| Origine | `synthetic`, imposée par la source (jeu fictif IBM) |

**Variables `survival_features_v2`** (liste explicite dans `models/survival/dataset.py`) : 23 numériques (imputation médiane puis standardisation) et 4 catégorielles (`Contract`, `Gender`, `Internet Type`, `Payment Method` ; modalité la plus fréquente, puis encodage 0/1 sans la première modalité). Toutes les transformations sont ajustées sur l'apprentissage seulement.

| Exclusion | Colonnes |
| --- | --- |
| Identifiants et localisation | `customer_key`, `source`, `Customer ID`, `City`, `Zip Code`, `Latitude`, `Longitude` |
| Fuites (`models.churn.telco`) | `Satisfaction Score`, `Churn`, `Customer Status`, `Churn Reason`, `Churn Category`, `Churn Score`, `CLTV` |
| Cumuls qui encodent l'ancienneté | `Total Charges`, `Total Revenue`, `Total Long Distance Charges`, `Total Extra Data Charges`, `Total Refunds`, `Number of Referrals`, `Referred a Friend` |
| Modalités qui découpent l'ancienneté | `Offer` |
| Durée | `Tenure in Months` |

**Passage de v1 à v2** : `survival_features_v1` contenait `Offer`. Sur les 7 043 clients, chaque offre correspond à une plage d'ancienneté : Offer E = 1 à 10 mois, D = 10 à 23, C = 24 à 39, B = 40 à 65, A = 66 à 72. La variable donnait donc la durée au modèle. Elle est exclue pour cette raison, et non à cause d'un score. `predict.py` refuse un modèle entraîné avec la v1.

**Partitions** : aléatoires 60/20/20, stratifiées sur `Churn`, graine 42. Telco ne couvre qu'un trimestre : aucune partition chronologique n'est possible, c'est une limite.

**Modèles**, tous deux avec entrée retardée (ensemble à risque {entrée < t ≤ durée}) : Kaplan-Meier (référence, sans variable) et Cox à pénalité ridge (coefficients lifelines, `entry_col`). Le risque de base est calculé par notre fonction `breslow_cumulative_hazard`, car celui de lifelines 0.30.3 ignore l'entrée. Le `penalizer` est choisi parmi 0,001, 0,01, 0,1 et 1 sur la validation (C-index tronqué maximal, le plus fort à égalité). Le test final n'est utilisé qu'une fois, après ce choix.

**Évaluation** (validation et test, pour les deux modèles) :

- C-index limité aux paires où les deux clients sont à risque au même moment ;
- probabilité de départ sur la fenêtre observée, `1 − S(durée) / S(entrée)` : moyenne prédite contre taux observé, score de Brier et calibration par dixième de risque ;
- effectifs, événements et part censurée par partition.

**Contrôle bloquant** : sur l'apprentissage, la somme des risques cumulés doit être à moins de 1 % des départs observés, et la somme des probabilités à moins de 25 %. Sinon l'entraînement s'arrête sans écrire de modèle.

Les Brier IPCW et le C-index de Harrell de la v1 sont retirés : ils supposaient un suivi depuis le mois 0.

**Limites connues** : les horizons de 6 et 12 mois prolongent un risque mesuré sur un seul trimestre, sans vérification possible ; jeu fictif d'un seul trimestre, en Californie. L'extrait ne contient que les clients présents pendant le trimestre : les clients partis avant n'y figurent pas, d'où l'entrée retardée. Le mois exact du départ dans le trimestre n'est pas connu. L'ancienneté est plafonnée à 72 mois.

## Horizons et unité

`h` ∈ {3, 6, 12}, en **mois** (`horizon_unit = months`). Pour un client d'ancienneté actuelle T :

P(encore client à T + h | client à T) = S(T + h | x) / S(T | x)

## Sortie de la prédiction

Une ligne par client de l'entrée, **sans aucune colonne de date**.

| Colonne | Sens |
| --- | --- |
| `customer_key` | `telco:<Customer ID>` |
| `tenure_months` | Ancienneté actuelle T, en mois |
| `survival_3m`, `survival_6m`, `survival_12m` | Probabilité conditionnelle de rester client à T + h ; dans [0, 1], décroissante avec h ; nulle si non calculable |
| `horizon_unit` | `months` |
| `model_version` | Identifiant du run MLflow |
| `data_origin` | `synthetic` (Telco) ou `observed` |
| `model_sha256` | Empreinte du modèle, vérifiée avant chargement |
| `unavailable_reason` | Nul si tout est calculé, sinon motif |

**Motifs `unavailable_reason`**, par ordre de priorité :

| Motif | Condition | Effet |
| --- | --- | --- |
| `invalid_tenure` | Ancienneté manquante ou négative | Trois probabilités nulles |
| `no_features` | Aucune variable `survival_features_v2` renseignée | Trois probabilités nulles |
| `already_churned` | `Churn = 1` dans l'entrée | Trois probabilités nulles |
| `horizon_beyond_follow_up` | T + h dépasse l'ancienneté maximale de l'apprentissage | Seuls les horizons concernés sont nuls |

Une probabilité non calculable reste nulle, jamais un zéro artificiel. Une ligne dont seules certaines variables manquent est imputée avec les valeurs de l'apprentissage.

## KKBox (durées seulement, aucun apprentissage)

`models/survival/kkbox.py` construit les durées depuis `transactions_clean` et `members_clean` (T02) et écrit un rapport chiffré. Il n'entraîne rien.

| Élément | Définition |
| --- | --- |
| Population | Membres ayant au moins une transaction non annulée |
| Origine | `registration_init_time` ; sans date d'inscription, le membre est écarté et compté |
| Événement | Premier départ selon la règle de `models/churn/labels.py` : aucun renouvellement non annulé dans les 30 jours après l'expiration (voir le [contrat churn](kkbox-churn-v1.md)) ; date = expiration non renouvelée |
| Censure | Départ observable seulement pour une expiration au plus tard à `fin de couverture - 30 jours` ; sinon censure à cette date |
| Durée | Jours entre l'inscription et le départ ou la censure ; durées négatives écartées et comptées |

Sortie : `customer_key` (`kkbox:<msno>`), `registration_at`, `end_at`, `duration_days`, `event`. Rapport : membres, membres sans date d'inscription, durées négatives, événements observables, part censurée, mois couverts, mois d'expiration à départ observable.

## Séparation `observed` / `synthetic`

`data_origin` est écrit dans `model_metadata.json`, dans MLflow et sur chaque ligne de prédiction. Telco est toujours `synthetic`. Aucune métrique obtenue sur des données `synthetic` ne vaut résultat sur données observées. Un modèle `observed` exigera un historique réel adapté, ce que l'export KKBox actuel ne fournit pas (voir `models/survival/README.md`).
