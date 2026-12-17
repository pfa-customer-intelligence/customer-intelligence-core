# T14 — Défaut AmEx

Le premier adaptateur lit `statements.parquet` de T03 et produit une ligne par client avec son dernier relevé connu à la date de référence, le nombre de relevés et trois variables anonymisées. Le jeu produit porte la version `amex_statements_v0`. Une valeur nulle au dernier relevé reste nulle. La cible reste dans `labels.parquet`.

```sh
python -m pip install -r models/default/requirements.txt
python -m unittest models.default.test_features -v
python -m models.default.features --statements ../data/amex/silver/statements.parquet --as-of 2018-03-31 --output ../data/amex/amex-features.parquet
```

La date ci-dessus filtre les variables. Chaque client conserve sa date de dernier relevé. Le label T03 est rattaché au dernier relevé de la remise complète du client. Avant de joindre la cible, vérifier que cette date correspond exactement à la ligne du modèle. Le rapport T03 place tous les derniers relevés en mars 2018. Un découpage par client permet une évaluation interne sur cette cohorte. Une validation hors période exige une autre cohorte étiquetée.

Le modèle de référence, le candidat, le scoring, les explications et l’évaluation AmEx restent à implémenter.
