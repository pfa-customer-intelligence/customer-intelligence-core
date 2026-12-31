# T13 — Estimation de CLV

CLV de revenu à horizon fini sur Telco, à partir de la survie conditionnelle T12, données fictives (`data_origin = synthetic`). Même calcul sur KKBox, données observées (`data_origin = observed`), avec la survie `kkbox_survival_v1`.

[Contrat CLV v1](../../docs/contracts/clv-v1.md) · [Contrat survie v2](../../docs/contracts/survival-v2.md)

## Définitions

- **CLV de revenu** : `revenue_clv = monthly_revenue × Σ S(T + m) / S(T) × (1 + r)^(-m/12)`, m = 1..H ; T = ancienneté actuelle, S = survie du modèle de Cox T12.
- **Revenu** : `Monthly Charge`, supposée constante et encaissée en fin de mois ; frais longue distance et données supplémentaires exclus.
- **Paramètres** : horizon H = 12 mois, actualisation r = 10 % par an par défaut ; `margin_clv` seulement avec `--margin-rate` (aucun coût dans la source).
- **Unité** : unité monétaire de la source, non déclarée (`amount_unit = source`).
- **Motifs** : `invalid_tenure`, `no_features`, `already_churned`, `invalid_revenue`, `horizon_beyond_follow_up`. Une CLV non calculable reste nulle, jamais 0.
- **Évaluation** : Spearman et recouvrement des 20 % du haut contre la `CLTV` d'IBM, sur la partition test de T12 seulement. La CLTV est une référence de cohérence, pas une vérité, et n'est jamais une entrée.
- **KKBox** : `monthly_revenue = actual_amount_paid × 30 / payment_plan_days`, dernière transaction non annulée avant `as_of` ; mois de 30 jours ; motifs `no_current_subscription`, `invalid_tenure`, `departed_before`, `invalid_revenue`, `horizon_beyond_follow_up`.

## Reproduire

Avec Python 3.12, depuis la racine du dépôt, dans un venv hors du dépôt. Toutes les sorties vont hors du dépôt (`../data/clv`) ; les commandes refusent un chemin dans le dépôt et un fichier existant.

```sh
python -m pip install -r models/clv/requirements.txt -r models/churn/requirements.txt -r pipelines/feast/requirements.txt
python -m unittest models.survival.test_survival models.clv.test_clv models.churn.test_churn -v

# Vérifier la chaîne sur des fichiers FABRIQUÉS par les tests : jamais publiés, jamais nommés telco_clean.
mkdir -p ../data/clv
python -c "from models.survival.test_survival import synthetic_telco; synthetic_telco(7043, seed=42).to_parquet('../data/clv/telco_genere_tests.parquet', index=False)"
python -c "import numpy as np, pandas as pd; t = pd.read_parquet('../data/clv/telco_genere_tests.parquet'); t[['source', 'customer_key', 'Customer ID', 'Churn']].assign(CLTV=np.random.default_rng(42).integers(2003, 6501, len(t))).to_csv('../data/clv/cltv_generee_tests.csv', index=False)"

# Modèle de survie T12, puis CLV Telco avec évaluation contre la CLTV.
python -m models.survival.train --test-data --telco ../data/clv/telco_genere_tests.parquet --code-revision "$(git rev-parse HEAD)" --output-dir ../data/clv/survival-01
python -m models.clv.telco --telco ../data/clv/telco_genere_tests.parquet --model-dir ../data/clv/survival-01 --output ../data/clv/clv.parquet --validation ../data/clv/cltv_generee_tests.csv --evaluation ../data/clv/evaluation.json

# KKBox : historique complet (data_prep/kkbox/prepare_full.py) et modèle de survie KKBox.
python -m models.clv.kkbox --transactions ../data/kkbox/transactions_clean.parquet --members ../data/kkbox/members_clean.parquet --model-dir ../data/kkbox/survie-01 --as-of 2017-04-01 --output ../data/kkbox/clv.parquet --report ../data/kkbox/clv.json
```

Le vrai `telco_clean.parquet` et le vrai `telco_validation.csv` (T01, T05) se passent à `--telco` et `--validation`, avec un modèle entraîné **sans** `--test-data`. Résultats : [telco_clv_v2.md](reports/telco_clv_v2.md). Options : `--horizon-months`, `--discount-rate`, `--margin-rate` ; `--validation` et `--evaluation` vont ensemble.

`models.clv.telco` vérifie l'empreinte du modèle T12 avant de le charger et écrit `clv.parquet` et, avec `--validation`, `evaluation.json`.

## Limites

- **Telco** : données fictives d'un seul trimestre ; CLV et CLTV sont toutes deux synthétiques, leur accord ne vaut pas résultat sur données observées. Ancienneté plafonnée à 72 mois : avec H = 12, la CLV n'est calculée que pour T ≤ 60 mois. La survie corrige la troncature à gauche (entrée retardée), mais prolonge sur 12 mois un risque mesuré sur un seul trimestre.
- **Revenu** : `Monthly Charge` constante, sans coût ni marge déclarés ; unité monétaire inconnue.
- **KKBox** : revenu du dernier paiement supposé constant ; unité monétaire non déclarée ; aucune CLV pour un membre déjà parti puis revenu. Résultats : [kkbox_clv_v1.md](reports/kkbox_clv_v1.md).
- **Banque et AmEx** : aucune CLV (TTRS sans revenu, marge ni devise ; AmEx = défaut de paiement, jamais churn). Aucune jointure entre sources.
