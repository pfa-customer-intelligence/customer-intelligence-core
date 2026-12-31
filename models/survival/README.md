# T12 — Modèle de survie

Kaplan-Meier (référence) et Cox (lifelines, modèle retenu) sur Telco, données fictives (`data_origin = synthetic`). Le modèle donne des probabilités de rester client à 3, 6 et 12 mois, sachant l'ancienneté actuelle ; il n'annonce jamais de date de départ. Sur KKBox, données observées, un second modèle donne les probabilités à 90, 180 et 365 jours.

[Contrat survie v2](../../docs/contracts/survival-v2.md) · [Contrat churn KKBox v1](../../docs/contracts/kkbox-churn-v1.md)

## Définitions

- **Telco** : durée = `Tenure in Months` ; événement = `Churn = 1` (départ dans le trimestre) ; tous les autres clients sont censurés à droite à leur ancienneté, y compris ceux arrivés dans le trimestre.
- **Variables** : liste versionnée `survival_features_v2` (`dataset.py`), 27 variables (23 numériques, 4 catégorielles). Exclues : identifiants et localisation, fuites de `models.churn.telco`, cumuls qui encodent l'ancienneté (`Total Charges`, `Total Revenue`, `Total Long Distance Charges`, `Total Extra Data Charges`, `Total Refunds`, `Number of Referrals`, `Referred a Friend`) et `Offer`, dont chaque modalité correspond à une plage d'ancienneté.
- **Partitions** : aléatoires 60/20/20, stratifiées sur `Churn`, graine 42. Un seul trimestre : aucune partition chronologique possible.
- **Protocole** : transformations ajustées sur l'apprentissage ; `penalizer` de Cox choisi sur la validation (C-index) ; test final utilisé une seule fois.
- **Entrée retardée** (`survival_v2`) : un client n'est à risque que pendant le trimestre observé, donc à partir de `max(ancienneté - 3, 0)`. Hypothèse : fenêtre de 3 mois. Le risque de base (Breslow) est calculé dans `train.py`, celui de lifelines ignorant l'entrée.
- **Métriques** (validation et test, deux modèles) : C-index sur les paires à risque au même moment ; probabilité de départ sur la fenêtre observée (moyenne contre taux observé, Brier, calibration par dixième de risque). Calculs vérifiés sur des exemples faits à la main.
- **Contrôle bloquant** : le total des départs prédits sur l'apprentissage doit être proche du total observé.
- **Prédiction** : P(encore client à T + h | client à T) = S(T + h) / S(T), h = 3, 6, 12 mois. Une probabilité non calculable reste nulle avec un motif (`invalid_tenure`, `no_features`, `already_churned`, `horizon_beyond_follow_up`).

- **KKBox** (`kkbox_survival_v1`) : durée en jours depuis l'inscription, entrée retardée à la première transaction observée, variables connues à l'entrée, échantillon fixe de 200 000 membres. Cox est ajusté par `fit_cox` (Newton) : avec une entrée retardée, le temps de lifelines croît avec le carré de l'effectif. Un test vérifie que les deux donnent les mêmes coefficients.

## Reproduire

Avec Python 3.12, depuis la racine du dépôt. Toutes les sorties vont hors du dépôt (`../data/survival`) ; l'entraînement et la prédiction refusent un chemin dans le dépôt.

```sh
python -m pip install -r models/survival/requirements.txt
python -m unittest models.survival.test_survival -v

# Vérifier la chaîne sur le jeu FABRIQUÉ par les tests : jamais publié, jamais nommé telco_clean.
mkdir -p ../data/survival
python -c "from models.survival.test_survival import synthetic_telco; synthetic_telco(7043, seed=42).to_parquet('../data/survival/telco_genere_tests.parquet', index=False)"

# Entraînement + MLflow (SHA Git complet), puis prédiction.
python -m models.survival.train --test-data --telco ../data/survival/telco_genere_tests.parquet --code-revision "$(git rev-parse HEAD)" --output-dir ../data/survival/experience-01
python -m models.survival.predict --telco ../data/survival/telco_genere_tests.parquet --model-dir ../data/survival/experience-01 --output ../data/survival/predictions.parquet

# KKBox : historique complet écrit par data_prep/kkbox/prepare_full.py.
python -m models.survival.kkbox_train --transactions ../data/kkbox/transactions_clean.parquet --members ../data/kkbox/members_clean.parquet --coverage-through 2017-03-31 --code-revision "$(git rev-parse HEAD)" --output-dir ../data/kkbox/survie-01
python -m models.survival.kkbox_predict --transactions ../data/kkbox/transactions_clean.parquet --members ../data/kkbox/members_clean.parquet --model-dir ../data/kkbox/survie-01 --as-of 2017-04-01 --output ../data/kkbox/survie.parquet
```

**Vrai export T01** : même commande **sans** `--test-data`. L'entraînement refuse alors tout fichier qui n'a pas 7 043 clients, 45 colonnes et 1 869 départs, ou dont un identifiant contient `SYNTH`. Résultats : [telco_survival_v2.md](reports/telco_survival_v2.md).

`train.py` écrit `model.pkl`, `model_metadata.json` (empreintes SHA-256 des entrées et du modèle, SHA Git complet, `data_origin`, variables, horizons, `penalizer`), `evaluation.json`, `tracking.db` (MLflow SQLite) et `artifacts/`. `predict.py` vérifie l'empreinte du modèle avant de le charger.

`test_churn` (T11) exige en plus `models/churn/requirements.txt` et `pipelines/feast/requirements.txt`.

## Limites

**KKBox** : résultats et limites dans [kkbox_survival_v1.md](reports/kkbox_survival_v1.md). L'export T02 seul (fichiers `_v2`) ne suffit pas : 74,8 % de ses transactions datent de mars 2017. L'entraînement lit donc l'historique complet (`transactions.csv` + `transactions_v2.csv`).

**Telco** : données fictives d'un seul trimestre.

- Pas de partition chronologique, donc aucune validation temporelle.
- Seuls les clients présents pendant le trimestre figurent dans l'extrait : les départs antérieurs manquent. L'entrée retardée en tient compte, mais les horizons de 6 et 12 mois prolongent un risque mesuré sur un seul trimestre.
- Ancienneté plafonnée à 72 mois : au-delà, les horizons restent nuls.
- Aucune métrique Telco ne vaut résultat sur données observées.
