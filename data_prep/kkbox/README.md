# T02 — Prétraitement du dataset KKBox

Projet de fin d'année : Enterprise Revenue & Customer Intelligence Core
Phase 1 — Prétraitement des données
Tâche : T02, prétraiter KKBox

## 1. Objectif

Examiner, nettoyer et contrôler les quatre fichiers KKBox (membres, cible, transactions, journaux d'écoute), vérifier leurs relations et leur cohérence temporelle, puis exporter des tables directement utilisables par les tâches suivantes (stockage T05, imports T06, rejeu T07, tables Gold T08, variables T10, modèles T11 à T13).

Le périmètre de ce dataset reste **séparé** des autres sources (Telco, AmEx, transactions bancaires). Aucune jointure n'est faite entre sources (contrat DAT-01).

## 2. Contenu livré

| Élément | Description |
|---|---|
| `KKBox_T02_Pretraitement_Complet_v2.ipynb` | Notebook exécutable : audit, nettoyage, contrôles, exports, rapports |
| `data/processed/kkbox/*_clean.parquet` et `*_clean.csv` | Les 4 tables nettoyées (même contenu, deux formats) |
| `data/processed/kkbox/rejected/` | Lignes écartées, avec leurs colonnes d'origine |
| `data/processed/kkbox/orphelins/` | Listes des `msno` absents de `members` (identifiants : jamais versionnées) |
| `data_prep/kkbox/reports/` | Rapports agrégés, dictionnaires, contrôles, empreintes des sources, écrits directement par le notebook |

Les tables `*_clean` sont volumineuses (surtout `user_logs`) et **ne sont pas versionnées dans Git**. Elles sont transmises par le stockage commun (T05) ou par partage de fichiers.

## 3. Sources utilisées

Fichiers de la compétition KKBox Churn Prediction, version « churn_comp_refresh ».

| Table | Fichier | Rôle |
|---|---|---|
| members | `members_v3.csv` | Attributs des membres : ville, âge, genre, canal et date d'inscription |
| train | `train_v2.csv` | Cible `is_churn` (0 ou 1) |
| transactions | `transactions_v2.csv` | Paiements et abonnements |
| user_logs | `user_logs_v2.csv` | Activité d'écoute quotidienne |

Les empreintes SHA-256 et les tailles des fichiers utilisés sont dans `reports/manifeste_sources.csv`.
Provenance : compétition Kaggle « WSDM - KKBox's Churn Prediction Challenge », <https://www.kaggle.com/competitions/kkbox-churn-prediction-challenge>. Les données ne sont téléchargeables qu'après connexion à Kaggle et acceptation du règlement de la compétition.

Conditions d'usage : règlement de la compétition, <https://www.kaggle.com/competitions/kkbox-churn-prediction-challenge/rules>. **Conditions à résumer** : le texte du règlement n'a pas pu être lu sans session Kaggle connectée, il n'est donc pas résumé ici.

## 4. Comment relancer

**Prérequis** : Python 3.13.5, Jupyter, et les bibliothèques `pandas`, `numpy`, `matplotlib`, `pyarrow`.

```
pip install pandas==3.0.3 numpy==2.4.5 matplotlib==3.10.9 pyarrow==24.0.0
```

**Étapes**

1. Placer les quatre fichiers sources dans un dossier. Par défaut, le notebook attend la structure suivante :
   - `members_v3.csv` à la racine du dossier de données
   - `data/churn_comp_refresh/` contenant `train_v2.csv`, `transactions_v2.csv` et `user_logs_v2.csv`
2. Indiquer le dossier de données avec la variable d'environnement `KKBOX_DATA_ROOT` (par défaut `~/code/pfa-ci/data/kkbox`).
3. Lancer Jupyter depuis le dépôt, à la racine ou dans `data_prep/kkbox/` : les tables nettoyées sont créées dans `data/processed/kkbox/` (hors Git) et les rapports directement dans `data_prep/kkbox/reports/`, sans copie manuelle.
4. Exécuter toutes les cellules dans l'ordre.

**Mémoire** : les gros fichiers sont lus par morceaux (`CHUNK_SIZE`). Avec `GLOBAL_DEDUP = True`, le traitement de `user_logs` utilise plusieurs gigaoctets de mémoire vive. Si la machine est limitée, passer ce paramètre à `False` (les doublons entre morceaux ne sont alors plus supprimés, ce qui est à indiquer dans le rapport).

### Historique complet (T33)

Le notebook lit les fichiers `_v2` et `_v3` seulement : ses journaux d'écoute couvrent un seul mois. `prepare_full.py` ajoute `transactions.csv`, `user_logs.csv` et `train.csv`, applique les mêmes règles, fusionne chaque original avec son `_v2` et supprime les doublons exacts.

```sh
pip install duckdb==1.4.4 py7zr==1.1.5
python data_prep/kkbox/prepare_full.py --raw ../data/kkbox/raw --output ../data/kkbox/clean
python data_prep/kkbox/prepare_full.py --raw ../data/kkbox/raw --output ../data/kkbox/silver --silver
python data_prep/kkbox/test_prepare_full.py
```

- Entrée : archives `.csv.7z` de Kaggle. Elles sont lues en flux : aucun CSV n'est écrit sur le disque. Mémoire de DuckDB limitée à 4 Go.
- Contrôle bloquant : les fichiers `_v2` et `_v3` doivent avoir l'empreinte et la taille de `reports/manifeste_sources.csv`.
- `user_logs` ne garde que `msno`, `date` et `total_secs`, un Parquet par mois. `rapport_historique.json` donne empreintes, rejets, doublons et couverture par mois.
- `--silver` écrit la remise T02 à déposer dans MinIO. Les nombres de lignes doivent être ceux de `reports/synthese_exports.csv`.

### Journaux avec les compteurs de titres (T37)

`prepare_log_details.py` relit les mêmes archives et garde aussi les titres différents et les titres écoutés en entier, pour les [variables v2](../../docs/contracts/kkbox-feast-v2.md). Mêmes règles de rejet. `--reference` compare chaque mois aux journaux de `prepare_full.py` et s'arrête à la première différence.

```sh
7z x -so user_logs.csv.7z | python -m data_prep.kkbox.prepare_log_details --source user_logs=- --source user_logs_v2=user_logs_v2.csv --from-date 2015-12-01 --output ../data/kkbox/journaux --reference ../data/kkbox/clean/user_logs
python -m unittest data_prep.kkbox.test_prepare_log_details -v
```

## 5. Paramètres (cellule 1)

| Paramètre | Valeur actuelle | Sens |
|---|---|---|
| `CHUNK_SIZE` | 200 000 | Lignes lues par morceau |
| `SOURCE_SYSTEM` | `kkbox` | Périmètre source ; la clé client est (`source_system`, `msno`) |
| `IS_SIMULATED` | `False` | Données observées (DAT-02) |
| `BD_MIN`, `BD_MAX` | 10 et 100 | Bornes d'âge plausibles ; **à valider par le groupe** |
| `MAX_SECS_PER_DAY` | 86 400 | `total_secs` supérieur à 24 h par jour : rejeté |
| `GLOBAL_DEDUP` | `True` | Doublons exacts supprimés sur tout le fichier |
| `LABEL_CUTOFF` | `None` | Date de référence de la cible. **Non fixée, décision à prendre** |
| `PLOT_SAMPLE_FRAC` | 0,01 | Échantillon utilisé uniquement pour les graphiques |

## 6. Règles de nettoyage

| Table | Règle |
|---|---|
| Toutes | `msno` obligatoire, espaces retirés ; ajout de `source_system` et `is_simulated` |
| members | Doublons sur `msno` supprimés ; `bd` hors de [`BD_MIN`, `BD_MAX`] ou égal à 0 → manquant (colonne `bd_raw_invalid`) ; `gender`, `city`, `registered_via` laissés vides si absents ; date d'inscription illisible → manquante |
| train | `is_churn` doit valoir 0 ou 1 ; doublons sur `msno` supprimés |
| transactions | Dates valides ; indicateurs `is_auto_renew` et `is_cancel` valant 0 ou 1 ; montants et durées non négatifs ; doublons exacts supprimés sur tout le fichier. Expiration antérieure à la transaction : **conservée et signalée** (`flag_expire_before_tx`) |
| user_logs | Date valide ; mesures présentes et non négatives ; `total_secs` ≤ 86 400 ; doublons exacts supprimés ; unicité de (`msno`, `date`) contrôlée |

Aucune valeur manquante n'est remplacée (ni zéro, ni moyenne). Le choix d'un remplacement appartient à T11, à partir des données d'entraînement seulement.

## 7. Résultats obtenus (exécution sur les fichiers réels)

| Table | Lignes source | Lignes exportées | Écartées |
|---|---|---|---|
| members | 6 769 473 | 6 769 473 | 0 |
| train | 970 960 | 970 960 | 0 |
| transactions | 1 431 009 | 1 431 009 | 0 |
| user_logs | 18 396 362 | 18 392 162 | 4 200 |

- Aucun échantillonnage dans les exports. Le volume retenu est le volume source moins les lignes rejetées.
- Cible : 87 330 membres churners sur 970 960, soit environ 9,0 %.
- Rejets `user_logs` : 4 200 lignes avec `total_secs` impossible.
- Transactions : 5 106 lignes à expiration antérieure à la transaction, signalées et conservées.
- Période des transactions : du 2015-01-01 au 2017-03-31. Période des journaux : du 2017-03-01 au 2017-03-31.

## 8. Relations entre tables

`msno` est la clé de liaison. `members` et `train` ont une ligne par membre ; `transactions` et `user_logs` en ont plusieurs.

| Relation | Lignes enfant | Lignes orphelines | Clés distinctes absentes de members | Couverture |
|---|---|---|---|---|
| train → members | 970 960 | 109 993 | 109 993 | 88,67 % |
| transactions → members | 1 431 009 | 127 853 | 119 616 | 90,01 % |
| user_logs → members | 18 392 162 | 412 | 40 | 100,00 % |

Couverture des membres de `train` : 96,15 % ont des transactions, 77,71 % ont des journaux, 8 567 n'ont aucun historique.

Parmi les 109 993 membres de `train` absents de `members`, 108 210 (98,4 %) ont des transactions : ce sont de vrais membres dont les attributs sont absents de `members_v3`.

## 9. Décisions et limites à connaître

1. **Population d'entraînement du churn** : les 970 960 membres de `train`. `members_clean` conserve les 6 769 473 membres comme table de référence ; les membres sans cible ne servent pas à entraîner.
2. **Orphelins conservés** : les 109 993 membres de `train` absents de `members` sont gardés avec leurs attributs vides. Dans les tâches suivantes, partir de `train` avec des jointures à gauche vers `members`.
3. **Journaux sur un seul mois** (mars 2017) : l'historique d'écoute est court. Cela limite les variables d'activité (T10) et la survie (T12), à signaler au groupe si nécessaire.
   - **Origine de la limite.** Le notebook ne lit que les fichiers `*_v2` du dossier `churn_comp_refresh` (`train_v2.csv`, `transactions_v2.csv`, `user_logs_v2.csv`) et `members_v3.csv`. Aucun filtre de date n'est appliqué (`LABEL_CUTOFF = None`) : la période vient donc des fichiers choisis, pas du nettoyage.
   - **Ce que montrent les sorties enregistrées.** Journaux retenus du 2017-03-01 au 2017-03-31 ; transactions retenues du 2015-01-01 au 2017-03-31, dont 1 069 822 sur 1 431 009 (74,8 %) en mars 2017 (`reports/activite_mensuelle.csv`).
   - **Non documenté.** Les fichiers de la compétition sans suffixe `_v2` (`train.csv`, `transactions.csv`, `user_logs.csv`) ne sont pas lus par le notebook ; leur période n'est pas mesurée ici et la raison de leur exclusion reste à justifier par le groupe.
4. **`LABEL_CUTOFF` non fixée** : les transactions et les journaux vont jusqu'au 2017-03-31. Tant que la fenêtre de la cible n'est pas documentée, le contrôle de fuite temporelle n'est pas actif. À décider avant T10 et T11.
5. **Âge peu exploitable** : 4 546 765 valeurs de `bd` (environ 67 %) sont devenues manquantes, la plupart valant 0 (« non renseigné »). Le genre est lui aussi très incomplet.
6. **Indicateur informatif** : dans `controle_temporel.csv`, `transactions_duree_incoherente_avec_forfait` n'est pas une anomalie. Dans KKBox, la date d'expiration cumule les renouvellements et ne vaut pas toujours « transaction + durée du forfait ».
7. **Dédoublonnage** : fondé sur un hash 64 bits de la ligne ; une collision est théoriquement possible mais négligeable.
8. **Doublons de clé** (`msno`, `date`) dans `user_logs` : contrôlés (aucun détecté) mais non fusionnés.
9. **Rejets de lignes** : conservés dans `rejected/` pour inspection ; ils ne sont pas transmis aux tâches suivantes.

## 10. Description des rapports (`data_prep/kkbox/reports/`)

| Fichier | Contenu |
|---|---|
| `manifeste_sources.csv` | Taille et SHA-256 des fichiers source |
| `audit_initial.csv`, `valeurs_manquantes.json` | État initial : lignes, valeurs manquantes par colonne |
| `controle_relations.csv` | Couverture des clés entre tables |
| `orphelins_*.csv` | Clés absentes de `members` ; écrites dans `data/processed/kkbox/orphelins/`, hors Git, car elles contiennent des identifiants |
| `couverture_historique_train.csv` | Part des membres de `train` avec transactions ou journaux |
| `controle_temporel.csv`, `activite_mensuelle.csv` | Cohérence des dates et volumes par mois |
| `dictionnaire_donnees.csv`, `dictionnaire_relations.csv` | Colonnes, règles, relations |
| `synthese_exports.csv` | Lignes source, exportées, non retenues |
| `rapport_qualite.json` et `rapport_qualite.md` | Synthèse finale avec paramètres et limites |

## 11. Ce que les tâches suivantes utilisent

| Tâche | Fichiers |
|---|---|
| T05 (stockage) | Les 4 fichiers `*_clean.parquet` (Silver), les sources d'origine (Bronze), `manifeste_sources.csv` |
| T06 (import) | Les mêmes fichiers ; l'identifiant de lot est créé par T06 |
| T07 (rejeu) | `transactions_clean` et `user_logs_clean` (dates comme temps d'événement), dictionnaire de données |
| T08 (Gold) | Les 4 tables, les deux dictionnaires, la décision sur les orphelins |
| T10 (variables) | Dates de chaque table et `LABEL_CUTOFF` |
| T11 (churn) | `train_clean`, règle de résiliation documentée, `LABEL_CUTOFF` |
| T12 (survie) | `registration_init_time`, dates de transaction et d'expiration |
| T13 (CLV) | `actual_amount_paid`, `plan_list_price` (coûts et marges absents : hypothèses à déclarer) |
| T15 (segmentation) | `members_clean` et agrégats des transactions et journaux |

## 12. Validation de T02

Critères de la fiche : les tables se relient par des clés documentées ; le volume retenu et les limites d'échantillonnage sont explicites.

- [ ] Notebook exécuté sur les fichiers réels, rapports relus
- [ ] `LABEL_CUTOFF` et bornes d'âge validées par le groupe
- [ ] Provenance et conditions d'usage du dataset renseignées
- [ ] Compatibilité avec le contrat commun (noms de colonnes, formats de date, clé) vérifiée avec T01, T03 et T04
- [ ] Relecture et validation par un autre membre

Responsable de la tâche : à compléter
Validé par : à compléter

## Export à régénérer

Les corrections après relecture changent l'emplacement de certaines sorties du notebook. Le notebook n'a pas été réexécuté (pas de données sur le poste de correction) : ses sorties enregistrées et les fichiers de `reports/` restent ceux de la dernière exécution de l'autrice.

| Fichier | Changement | Raison |
| --- | --- | --- |
| `data_prep/kkbox/reports/*.csv`, `valeurs_manquantes.json`, `rapport_qualite.md` | écrits directement par le notebook dans `data_prep/kkbox/reports/` | suppression de la copie manuelle depuis `data/processed/kkbox/reports/` |
| `data_prep/kkbox/reports/rapport_qualite.json` | nouveau fichier versionné ; chemins `sources` et `output` relatifs au lieu de chemins absolus | il était écrit hors dépôt et contenait des chemins du poste |
| `data/processed/kkbox/orphelins/orphelins_*.csv` | nouvel emplacement, hors Git | ces listes contiennent des `msno` |
| Sorties enregistrées du notebook | chemins relatifs au lieu de `C:\...` ; exécution dans l'ordre (trou actuel entre 8 et 10) | cellule 2 modifiée |
| `reports/figures/*.png` | à relancer si un rapport change | figures relues dans `reports/` |

Commandes, depuis la racine du dépôt, avec les fichiers sources dans `KKBOX_DATA_ROOT` :

```bash
export KKBOX_DATA_ROOT=~/code/pfa-ci/data/kkbox
jupyter nbconvert --to notebook --execute --inplace data_prep/kkbox/KKBox_T02_Pretraitement_Complet_v2.ipynb
python data_prep/kkbox/make_figures.py
sha256sum data/processed/kkbox/*_clean.parquet
git status --short data_prep/kkbox
```

Joindre les empreintes SHA-256 des 4 Parquet et vérifier qu'aucun fichier `orphelins_*.csv` n'apparaît dans `git status`.

## Visualisations

Les figures sont produites par `make_figures.py` à partir des rapports versionnés de ce dossier, sans relire les données : chaque chiffre affiché vient d'un rapport, et une figure dont la statistique manque n'est pas produite. Le style (matplotlib, 10 × 6 pouces, 120 dpi, titres en français, note du rapport d'origine sous chaque graphique) est commun aux quatre sources de la phase 1 (T01 à T04). Les PNG sont déterministes : relancer le script sur les mêmes rapports redonne des fichiers identiques octet pour octet.

Régénérer les figures, depuis la racine du dépôt :

```bash
pip install -r data_prep/kkbox/requirements.txt
python data_prep/kkbox/make_figures.py
```

### 01 — Valeurs manquantes

![01 — Valeurs manquantes](reports/figures/01_valeurs_manquantes.png)

À l'état initial (avant nettoyage), seule `members.gender` a des valeurs manquantes : 65,4 % des 6 769 473 lignes de `members`. Les 25 autres colonnes sont complètes (`valeurs_manquantes.json`, `audit_initial.csv`).

### 02 — Lignes avant / après

![02 — Lignes avant / après](reports/figures/02_lignes_avant_apres.png)

Lignes source et exportées par table : seules 4 200 lignes de `user_logs` ne sont pas retenues. Les rapports donnent ce nombre par table, sans motif (`synthese_exports.csv`).

### 05 — Couverture temporelle

![05 — Couverture temporelle](reports/figures/05_couverture_temporelle.png)

Transactions de janvier 2015 à mars 2017, journaux d'écoute uniquement en mars 2017, en échelle logarithmique (`activite_mensuelle.csv`).

### Non disponibles dans les rapports

| Figure | Raison |
| --- | --- |
| `03_types_colonnes.png` | `dictionnaire_donnees.csv` ne donne pas de type par colonne |
| `04_cible.png` | les effectifs de `is_churn` par classe ne figurent pas dans `reports/` |
