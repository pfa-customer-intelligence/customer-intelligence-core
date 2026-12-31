# T12 — Modèle de survie

Kaplan-Meier (référence) et Cox (lifelines, modèle retenu) sur Telco, données fictives (`data_origin = synthetic`). Le modèle donne des probabilités de rester client à 3, 6 et 12 mois, sachant l'ancienneté actuelle ; il n'annonce jamais de date de départ. Pour KKBox, le code construit les durées et un rapport d'insuffisance, sans entraînement.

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

# KKBox : durées et rapport d'insuffisance, sans entraînement.
python -m models.survival.kkbox --transactions ../data/churn/transactions_clean.parquet --members ../data/churn/members_clean.parquet --coverage-through 2017-03-31 --output ../data/survival/kkbox-durations.parquet --report ../data/survival/kkbox-report.json
```

**Vrai export T01** : même commande **sans** `--test-data`. L'entraînement refuse alors tout fichier qui n'a pas 7 043 clients, 45 colonnes et 1 869 départs, ou dont un identifiant contient `SYNTH`. Résultats : [telco_survival_v2.md](reports/telco_survival_v2.md).

`train.py` écrit `model.pkl`, `model_metadata.json` (empreintes SHA-256 des entrées et du modèle, SHA Git complet, `data_origin`, variables, horizons, `penalizer`), `evaluation.json`, `tracking.db` (MLflow SQLite) et `artifacts/`. `predict.py` vérifie l'empreinte du modèle avant de le charger.

`test_churn` (T11) exige en plus `models/churn/requirements.txt` et `pipelines/feast/requirements.txt`.

## Insuffisance des données soumise au groupe

**KKBox** : l'export T02 ne permet pas d'entraîner un modèle de survie crédible.

- 74,8 % des transactions (1 069 822 sur 1 431 009) datent de mars 2017 ; avant 2017, moins de 24 000 transactions par mois (`data_prep/kkbox/reports/activite_mensuelle.csv`), pour 970 960 membres dans `train`.
- La fenêtre de 30 jours n'est couverte que jusqu'au 31/03/2017 : les départs ne sont connus que pour les expirations au plus tard le 01/03/2017.
- 109 993 membres de `train` n'ont pas de fiche `members`, donc pas de `registration_init_time` : leur durée n'a pas d'origine.
- `kkbox.py` chiffre ces limites sur l'export réel (membres, sans date d'inscription, événements observables, part censurée, mois couverts). Un entraînement attend l'import des fichiers KKBox d'origine (`transactions.csv`, `user_logs.csv`, `train.csv`), voir `models/churn/README.md`.

**Telco** : données fictives d'un seul trimestre.

- Pas de partition chronologique, donc aucune validation temporelle.
- Seuls les clients présents pendant le trimestre figurent dans l'extrait : les départs antérieurs manquent. L'entrée retardée en tient compte, mais les horizons de 6 et 12 mois prolongent un risque mesuré sur un seul trimestre.
- Ancienneté plafonnée à 72 mois : au-delà, les horizons restent nuls.
- Aucune métrique de ce dossier ne vaut résultat sur données observées.
