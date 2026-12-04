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

Le traitement vérifie l'empreinte et le schéma avant de produire `bank_transactions.parquet`, `bank_customers.parquet` et `quality.json`. Le script relit les Parquet, vérifie leurs types et leurs clés, puis compare chaque opération à la source avant publication du dossier. Le rapport JSON contient la provenance, l'attribution, la licence et les transformations. Pour vérifier la reproductibilité, relancer vers un nouveau dossier puis comparer les empreintes des Parquet et le rapport JSON.

## Exécuter les tests

```bash
.venv/bin/python -m unittest discover -s data_prep/bank -p 'test_*.py' -v
```

Les tests utilisent trois opérations synthétiques pour vérifier la reproductibilité, la traçabilité des lignes après le tri, le rejet des entrées invalides et la détection d'un écart dans le Parquet.

[Dictionnaire et proposition de contrat](../../docs/contracts/bank-ttrs.md) · [Rapport qualité](quality_report.md)
