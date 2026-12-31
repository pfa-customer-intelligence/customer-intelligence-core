# Contrat proposé T13 — CLV v1

La CLV (valeur client) estime le revenu attendu d'un client sur un horizon **fini**, à partir des probabilités de survie conditionnelles de T12. C'est une estimation, pas un montant promis. Code : `models/clv/`.

## Formule (Telco)

Pour un client d'ancienneté actuelle T (mois), de revenu mensuel `Monthly Charge`, sur un horizon de H mois et avec un taux d'actualisation annuel r :

revenue_clv = monthly_revenue × Σ_{m = 1..H} S(T + m) / S(T) × (1 + r)^(-m/12)

S(T + m) / S(T) est la probabilité d'être encore client à T + m sachant qu'il l'est à T, donnée par le modèle de Cox T12 (`conditional_survival` dans `models/survival/predict.py`).

| Paramètre | Valeur par défaut | Règle |
| --- | --- | --- |
| Horizon H | 12 mois (`--horizon-months`) | Entier ≥ 1 ; `horizon_unit = months` |
| Actualisation r | 10 % par an (`--discount-rate`) | r ≥ 0 ; facteur (1 + r)^(-m/12), paiement en fin de mois m |
| Taux de marge | aucun (`--margin-rate`) | Dans ]0, 1] ; `margin_clv` = `revenue_clv` × taux, nulle sans taux |
| Unité | `amount_unit = source` | Unité monétaire de la source, non déclarée par T01 ni T02 |

**Hypothèses** :

- `Monthly Charge` est constante sur l'horizon et encaissée en fin de mois ;
- elle exclut les frais longue distance et de données supplémentaires (`Total Long Distance Charges`, `Total Extra Data Charges` sont comptés à part dans la source) ;
- aucun coût ni taux de marge n'existe dans les données : aucun taux par défaut, `margin_clv` n'est calculée qu'avec `--margin-rate`.

## Survie conditionnelle et limites

La CLV hérite des limites du modèle T12 ([contrat survie v2](survival-v2.md)) :

- ancienneté plafonnée à 72 mois : si T + H dépasse l'ancienneté maximale vue à l'apprentissage, la CLV n'est pas calculée (`horizon_beyond_follow_up`) plutôt que tronquée ;
- la survie corrige la troncature à gauche (modèle `survival_v2`, entrée retardée) : un modèle plus ancien est refusé. Elle prolonge sur 12 mois un risque mesuré sur un seul trimestre ;
- un seul trimestre, données fictives (`data_origin = synthetic`).

## Sortie Telco

Une ligne par client de l'entrée, **sans aucune colonne de date**. L'entrée ne doit pas contenir `CLTV` : elle est refusée.

| Colonne | Sens |
| --- | --- |
| `customer_key` | `telco:<Customer ID>` |
| `tenure_months` | Ancienneté actuelle T, en mois |
| `monthly_revenue` | `Monthly Charge` lue dans l'entrée |
| `horizon_months` | H |
| `horizon_unit` | `months` |
| `discount_rate_annual` | r |
| `margin_rate` | Taux de marge, nul s'il n'est pas fourni |
| `revenue_clv` | CLV de revenu ; nulle si non calculable |
| `margin_clv` | CLV de marge ; nulle sans taux de marge ou si non calculable |
| `amount_unit` | `source` |
| `clv_version` | `clv_v1` |
| `model_version` | Run MLflow du modèle de survie T12 |
| `data_origin` | `synthetic` (Telco) ou `observed` |
| `model_sha256` | Empreinte du modèle T12, vérifiée avant chargement |
| `unavailable_reason` | Nul si la CLV est calculée, sinon motif |

**Motifs `unavailable_reason`**, par ordre de priorité :

| Motif | Condition |
| --- | --- |
| `invalid_tenure` | Ancienneté manquante ou négative |
| `no_features` | Aucune variable `survival_features_v2` renseignée |
| `already_churned` | `Churn = 1` dans l'entrée : le client est déjà parti |
| `invalid_revenue` | `Monthly Charge` manquante, non numérique ou négative |
| `horizon_beyond_follow_up` | T + H dépasse l'ancienneté maximale de l'apprentissage |

**Jamais de zéro artificiel** : pour toute ligne avec un motif, `revenue_clv` et `margin_clv` restent nulles, jamais 0 ni une somme tronquée. `Monthly Charge = 0` est un revenu valide : la CLV vaut alors 0, sans motif.

## Évaluation contre la CLTV

`telco_validation.csv` (T01) contient la `CLTV` d'IBM. Elle n'est **jamais une entrée** : c'est une référence de cohérence, pas une vérité, calculée par IBM sur des données synthétiques.

- Seuls les clients de la partition **test** de T12 (`split(survival_frame(telco))["test"]`, graine 42) sont comparés.
- Jointure sur `customer_key`, dans Telco seulement (clé reconstruite depuis `Customer ID` si besoin).
- Clients comparés : `revenue_clv` et `CLTV` toutes deux non nulles. Les autres sont comptés par motif, plus `cltv_missing`.
- **Spearman** : corrélation de Pearson des rangs moyens.
- **Recouvrement des 20 % du haut** : k = ⌈0,20 × n⌉ ; chaque classement est trié par valeur décroissante puis `customer_key` croissant ; recouvrement = |intersection des k premiers| / k.

Rapport `evaluation.json` : `clv_version`, `data_origin`, paramètres (horizon, taux, marge), `model_version`, `rows_test`, `rows_compared`, `exclusions`, `spearman`, `top_20_overlap` et la note « CLTV : estimation IBM, référence de cohérence, pas une vérité ; données synthétiques ».

## KKBox (revenu seulement, aucune CLV)

`models/clv/kkbox.py` calcule un revenu mensuel depuis `transactions_clean` (T02) à une date `as_of` (défaut : dernière date de transaction) :

- seules les transactions `is_cancel = 0` datées au plus tard à `as_of` comptent ;
- par membre, la dernière transaction (tri par `transaction_date` puis `membership_expire_date`) donne `monthly_revenue = actual_amount_paid × 30 / payment_plan_days`, dans l'unité de la source.

Aucune CLV n'est calculée : aucun modèle de survie KKBox n'est entraîné (rapport d'insuffisance T12, `models/survival/README.md`). `revenue_clv` et `margin_clv` restent nulles avec le motif `no_survival_model`, ou `invalid_revenue` si `payment_plan_days` est manquant ou ≤ 0, ou le montant manquant ou négatif.

Sortie : `customer_key` (`kkbox:<msno>`), `as_of`, `last_transaction_at`, `monthly_revenue`, `revenue_clv`, `margin_clv`, `amount_unit`, `data_origin` (`observed`), `clv_version`, `unavailable_reason`. Rapport : `as_of`, membres retenus, avec revenu, `invalid_revenue`, membres écartés (seulement des transactions annulées ou postérieures à `as_of`).

## Séparation des sources

`data_origin` est écrit sur chaque ligne et dans le rapport. Telco est toujours `synthetic`, KKBox `observed` ; aucun chiffre synthétique ne vaut résultat sur données observées.

- **Aucune CLV bancaire** : TTRS ne fournit ni revenu, ni marge, ni devise.
- **Aucune CLV AmEx** : la cible AmEx est un défaut de paiement, jamais un churn.
- **Aucune jointure entre sources** : chaque calcul reste dans sa source.
