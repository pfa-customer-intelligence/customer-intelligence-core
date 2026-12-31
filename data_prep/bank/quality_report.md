# T04 — Rapport qualité TTRS

Analyse du fichier complet de la révision `654843adb3669a2fafba1be89703b403ddea85fb`, sans échantillonnage. Contrôles effectués les 3 et 4 décembre 2026 avec Python 3.11 et DuckDB 1.4.4. Le rapport machine `quality.json` accompagne les fichiers et détaille les effectifs mensuels, les types d'opération et les empreintes des sorties.

## Résultats

| Vérification | Résultat |
| --- | ---: |
| Colonnes conformes à l'en-tête attendu | 8 |
| Lignes source / lignes exportées | 14 287 287 / 14 287 287 |
| Identifiants de transaction distincts après relecture | 14 287 287 |
| Clients distincts / lignes dans la table clients | 50 000 / 50 000 |
| Première et dernière date | 2019-01-01 / 2020-02-29 |
| Dates distinctes | 425 |
| Lignes invalides d'après les contrôles de type et de domaine | 0 |
| Clés client orphelines après relecture des Parquet | 0 |
| Opérations dont une valeur exportée diffère de la source | 0 |
| Montants bruts égaux à zéro, conservés | 6 |
| Catégories observées | 37 |
| Groupes de lignes égales sur les huit champs source | 169 654 |
| Lignes égales au-delà de la première dans chaque groupe | 238 855 |

Le script vérifie l'empreinte de l'archive, le schéma exact des deux Parquet, les clés et les valeurs de chaque opération par numéro de ligne source. Les tests couvrent une empreinte erronée, un en-tête incompatible, un identifiant fractionnaire et un montant modifié dans le Parquet. Les contrôles antérieurs par sondage ont comparé quatre opérations au CSV d'origine.

Deux exécutions complètes vers des dossiers distincts ont produit les mêmes empreintes SHA-256 pour les deux Parquet et pour le rapport JSON.

## Traitement des cas particuliers

- Les répétitions représentent 1,67 % des lignes au-delà de la première occurrence. Les huit valeurs observées peuvent coïncider pour plusieurs achats. Le traitement conserve ces lignes avec des identifiants techniques distincts.
- Les dates restent au jour. L'ordre d'origine est conservé via le numéro de ligne et l'export est trié par date, puis numéro de ligne.
- La devise reste NULL. Les codes sont conservés et les segments proposés reposent sur l'activité et les catégories observées. Les données correspondent au périmètre `bank` et les identifiants de clients sont propres à TTRS.

## Empreintes des exports contrôlés

| Fichier | Taille en octets | SHA-256 |
| --- | ---: | --- |
| `bank_transactions.parquet` | 142 863 989 | `c990c283c06bae5414bba5d2e38dcb95a5c1f455d666255bdad07effededd93b` |
| `bank_customers.parquet` | 113 694 | `9a3cf64f342f98c08d680c6ebaa457a526ff96abce7087cfba85ca5c505fc959` |

Export régénéré le 31/12/2026 à partir de l'archive TTRS vérifiée, en 37 s : les deux Parquet ont exactement ces empreintes. `quality.json` a pour SHA-256 `1d893d9bc597d64c88330c73718c96e241b22945958fc060851d2a2e307dfaeb`, et son bloc `validation` indique 14 287 287 opérations et 50 000 clients, tous uniques, 0 ligne invalide, 0 clé orpheline et 0 valeur différente de la source.

Le lot est candidat à Silver. L'intégration dans MinIO relève de T05 après la validation du contrat commun.
