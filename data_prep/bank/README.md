# T04 — Prétraitement des transactions TTRS

TTRS fournit des transactions bancaires réelles anonymisées, avec un historique par client et des catégories de commerçants. La source est retenue pour la segmentation comportementale, l'historique client et les indicateurs d'activité. Le présent export est candidat à Silver. La validation du contrat commun est attendue avant l'intégration par T05.

## Fiche source

| Champ | Valeur |
| --- | --- |
| Source | TTRS, distribution `pytorch-lifestream/ttrs` sur Hugging Face |
| Révision | `654843adb3669a2fafba1be89703b403ddea85fb` |
| Fichier | `ttrs.csv.gz`, 125 446 605 octets, téléchargement public |
| SHA-256 du fichier compressé | `3bd97b192998e62a21aaa329af8e41dda2b1a355e92698012c455d3f8b0cca25` |
| Licence | CC BY-NC-SA 4.0. Citer la source et signaler les transformations. En cas de partage de données adaptées, appliquer les conditions de partage à l'identique. |
| Population et période | 50 000 clients anonymisés, 14 287 287 opérations du 1er janvier 2019 au 29 février 2020 d'après le CSV distribué |
| Granularité et cible | Une ligne par opération, datée au jour. Segmentation descriptive à partir des comportements observés. |
| Limites | Devise et unité monétaire inconnues. Les codes sont conservés tels que distribués. La source décrit l'activité observée sur la période et fournit le montant brut, sans solde, revenu bancaire, marge ou label de churn. |

[Fiche du jeu de données](https://huggingface.co/datasets/pytorch-lifestream/ttrs) · [Licence de la révision](https://huggingface.co/datasets/pytorch-lifestream/ttrs/blob/654843adb3669a2fafba1be89703b403ddea85fb/LICENSE.txt) · [Article et dictionnaire des auteurs](https://arxiv.org/html/2110.05589#A1)

Attribution du jeu TTRS à Sergey Kolesnikov, Oleg Lashinin, Michail Pechatov et Alexander Kosov, auteurs de [Next Period Recommendation Reality Check](https://arxiv.org/abs/2110.05589). Le prétraitement met les champs au type attendu, ajoute des identifiants techniques et ordonne les lignes.

## Reproduire l'export

Depuis la racine du dépôt, avec Python 3.11 ou ultérieur. Le CSV compressé, les fichiers temporaires et les résultats sont conservés dans le dossier `data/bank` à côté du dépôt.

```bash
mkdir -p ../data/bank/raw
curl --fail --location --output ../data/bank/raw/ttrs.csv.gz \
  https://huggingface.co/datasets/pytorch-lifestream/ttrs/resolve/654843adb3669a2fafba1be89703b403ddea85fb/ttrs.csv.gz
python3 -m venv .venv
.venv/bin/python -m pip install -r data_prep/bank/requirements.txt
.venv/bin/python data_prep/bank/prepare_ttrs.py \
  --input ../data/bank/raw/ttrs.csv.gz \
  --output-dir ../data/bank/silver/ttrs-654843a
```

Sous Windows, créer l'environnement avec `python -m venv .venv` et lancer les deux commandes Python avec `./.venv/Scripts/python.exe`. L'exécution complète utilise DuckDB avec quatre threads et une limite mémoire de 2 Go. `--threads` et `--memory-limit` permettent d'ajuster cette configuration.

Le traitement vérifie l'empreinte et le schéma avant de produire `bank_transactions.parquet`, `bank_customers.parquet` et `quality.json`. Le script relit les Parquet, vérifie leurs types et leurs clés, puis compare chaque opération à la table DuckDB intermédiaire chargée depuis l'archive, par numéro de ligne source, avant publication du dossier. Cette comparaison ne relit pas le CSV : le lien avec le fichier d'origine repose sur la lecture séquentielle de l'archive (numéro de ligne attribué avant le tri) et sur un sondage dont la trace reste à joindre (voir « Export à régénérer »). Le rapport JSON contient la provenance, l'attribution, la licence et les transformations. Pour vérifier la reproductibilité, relancer vers un nouveau dossier puis comparer les empreintes des Parquet et le rapport JSON.

## Exécuter les tests

```bash
.venv/bin/python -m unittest discover -s data_prep/bank -p 'test_*.py' -v
```

Les tests utilisent trois opérations synthétiques pour vérifier la reproductibilité, la traçabilité des lignes après le tri, le rejet des entrées invalides et la détection d'un écart dans le Parquet.

[Dictionnaire et proposition de contrat](../../docs/contracts/bank-ttrs.md) · [Rapport qualité](quality_report.md)

## Export à régénérer

Les corrections après relecture ne changent pas ce que produit `prepare_ttrs.py`. Les preuves ci-dessous exigent l'archive TTRS, absente du poste de correction ; elles sont à produire par la personne qui a les données, puis à reporter dans `quality_report.md`.

| Élément | Raison | Où le reporter |
| --- | --- | --- |
| SHA-256 de `quality.json` | `quality_report.md` affirme qu'il est identique sur deux exécutions sans le publier | `quality_report.md`, section des contrôles |
| Bloc `validation` de `quality.json`, ou journal de la console (les trois messages et « Export candidat validé localement ») | preuve d'une exécution complète | `quality_report.md` |
| Commande et sortie du sondage des quatre opérations comparées au CSV | la phrase de `quality_report.md` n'a aucune trace | `quality_report.md` |

Commandes, depuis la racine du dépôt, avec l'archive hors du dépôt :

```bash
python data_prep/bank/prepare_ttrs.py --input ../data/bank/raw/ttrs.csv.gz --output-dir ../data/bank/silver/ttrs-654843a-run2
sha256sum ../data/bank/silver/ttrs-654843a-run2/*
python -c "import json; print(json.dumps(json.load(open('../data/bank/silver/ttrs-654843a-run2/quality.json'))['validation'], indent=2))"
# Sondage : pour un numéro de ligne source n, comparer la ligne n+1 du CSV et la ligne Parquet de même source_row_number
zcat ../data/bank/raw/ttrs.csv.gz | sed -n '<n+1>p'
python -c "import duckdb; print(duckdb.sql(\"SELECT * FROM read_parquet('../data/bank/silver/ttrs-654843a-run2/bank_transactions.parquet') WHERE source_row_number = <n>\"))"
```

## Visualisations

Les figures sont produites par `make_figures.py` à partir des rapports versionnés de ce dossier, sans relire les données : chaque chiffre affiché vient d'un rapport, et une figure dont la statistique manque n'est pas produite. Le style (matplotlib, 10 × 6 pouces, 120 dpi, titres en français, note du rapport d'origine sous chaque graphique) est commun aux quatre sources de la phase 1 (T01 à T04). Les PNG sont déterministes : relancer le script sur les mêmes rapports redonne des fichiers identiques octet pour octet.

Régénérer les figures, depuis la racine du dépôt :

```bash
pip install -r data_prep/bank/requirements.txt
python data_prep/bank/make_figures.py
```

### 02 — Lignes avant / après

![02 — Lignes avant / après](figures/02_lignes_avant_apres.png)

14 287 287 opérations en entrée comme en sortie, 50 000 clients distincts pour 50 000 lignes dans la table clients, 0 ligne invalide aux contrôles de type et de domaine (`quality_report.md`).

### 03 — Types de colonnes

![03 — Types de colonnes](figures/03_types_colonnes.png)

Types déclarés dans le contrat : 14 champs pour `bank_transactions.parquet` et 3 pour `bank_customers.parquet` (`docs/contracts/bank-ttrs.md`).

### 05 — Couverture temporelle

![05 — Couverture temporelle](figures/05_couverture_temporelle.png)

Période du 2019-01-01 au 2020-02-29, avec 425 dates distinctes. Les effectifs mensuels sont dans `quality.json`, qui n'est pas versionné.

### Non disponibles dans les rapports

| Figure | Raison |
| --- | --- |
| `01_valeurs_manquantes.png` | aucun nombre de valeurs manquantes par colonne dans les rapports ; `quality.json` n'est pas versionné |
| `04_cible.png` | sans objet : la source n'a pas de cible (segmentation descriptive) |
