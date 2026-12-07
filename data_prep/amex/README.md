# AmEx — inspection et prétraitement (T03, issue #3)

Préparation du jeu **American Express - Default Prediction** pour le PFA « Customer Intelligence » :
inspection des données brutes, puis nettoyage contrôlé et export en couche **Silver**.

> **Cible :** `target` = 1 si le client fait **défaut de paiement** dans les **120 jours** suivant son dernier
> relevé, 0 sinon. Ce n'est **pas** un churn : le client ne quitte pas forcément la banque, il ne rembourse pas.

## Contenu du dossier

| Fichier | Rôle |
| :--- | :--- |
| `inspect_amex.py` | Inspection des CSV bruts (étape 1) ; crée aussi la copie de travail `interim/train_data.parquet` |
| `reports/inspection_report.md`, `reports/column_profile.json` | Résultats de l'inspection (agrégats seulement) |
| `exploration_amex.ipynb` | Visualisation de l'inspection (exécuté, sorties enregistrées) |
| `preprocess_amex.py` | Nettoyage, contrôles bloquants et export Silver (étape 2) |
| `reports/quality_report.md` | Résultats des contrôles a à i, limites et points d'attention |
| `docs/dictionary.md` | Dictionnaire des deux tables Silver, cible et signalements par colonne |
| `requirements.txt` | Versions exactes des paquets utilisés |

## Source et conditions d'accès

- Compétition Kaggle : <https://www.kaggle.com/competitions/amex-default-prediction>.
- Les données ne sont accessibles qu'après **connexion à Kaggle et acceptation du règlement de la compétition**
  (bouton *Join Competition* / *I Understand and Accept* sur la page *Rules*). Elles **ne doivent jamais être
  commitées** (le `.gitignore` exclut `data/`, `*.csv` et `*.parquet`).
- Conditions d'usage : règlement de la compétition, <https://www.kaggle.com/competitions/amex-default-prediction/rules>.
  **Conditions à résumer** : le texte du règlement n'a pas pu être lu sans session Kaggle connectée, il n'est donc
  pas résumé ici.
- Téléchargement avec la CLI `kaggle` (à installer hors du projet, par ex. `pipx install kaggle`) et un jeton
  API placé dans `~/.kaggle/kaggle.json` (droits `600`) :

```bash
mkdir -p ~/code/pfa-ci/data/amex/raw && cd ~/code/pfa-ci/data/amex/raw
kaggle competitions download -c amex-default-prediction -f train_data.csv
kaggle competitions download -c amex-default-prediction -f train_labels.csv
unzip train_data.csv.zip && unzip train_labels.csv.zip && rm train_data.csv.zip train_labels.csv.zip
sha256sum train_data.csv train_labels.csv
```

Empreintes attendues (relevées lors de l'inspection) :

| Fichier | Taille | SHA-256 |
| :--- | ---: | :--- |
| `train_data.csv` | 15,27 Go (5 531 451 relevés, 190 colonnes) | `172e6674965cfe187f1c533c6341c951f3682d6152ec29046bf88a739443daa5` |
| `train_labels.csv` | 29,3 Mo (458 913 clients) | `bc642fdc46fa4228cb8c428a1faa41042769d64961e3c072a67ac5d8e507b849` |

## Reproduire

Depuis la racine du dépôt, avec l'environnement `.venv` :

```bash
.venv/bin/pip install -r data_prep/amex/requirements.txt

# 1. Inspection (≈ 3 min) → reports/inspection_report.md, reports/column_profile.json
.venv/bin/python data_prep/amex/inspect_amex.py --data-dir ~/code/pfa-ci/data/amex/raw --memory-limit 6GB

# 2. Visualisation de l'inspection (optionnel)
cd data_prep/amex && ../../.venv/bin/jupyter nbconvert --to notebook --execute --inplace exploration_amex.ipynb && cd -

# 3. Prétraitement et export Silver → ~/code/pfa-ci/data/amex/silver/
.venv/bin/python data_prep/amex/preprocess_amex.py --data-dir ~/code/pfa-ci/data/amex/raw \
    --out-dir ~/code/pfa-ci/data/amex/silver --memory-limit 4GB
echo $?   # 0 = tous les contrôles OK ; 1 = au moins un échec, aucun manifest écrit
```

`preprocess_amex.py` lit les CSV bruts avec DuckDB (jamais de pandas sur 16 Go), avec une limite mémoire
(`--memory-limit`) et un dossier temporaire `~/code/pfa-ci/data/amex/tmp` (sa table de travail y est supprimée
en fin d'exécution). **Utiliser `--memory-limit 4GB`** sur une machine de 7–8 Go de RAM (valeur par défaut du
script : 6GB, trop juste avec le reste du système). Durée ≈ 7 min, pic mémoire ≈ 3,7 Go.

**Export par tranches.** Trier les 5,5 M relevés × 190 colonnes d'un seul bloc dépasse la limite mémoire :
`statements.parquet` est donc écrit en 16 tranches consécutives de `customer_ID` (bornes calculées sur la liste
triée des clients, donc déterministes), chacune triée par `customer_ID`, `S_2` par DuckDB puis ajoutée dans
l'ordre au même fichier Parquet par pyarrow. Le résultat est globalement trié (contrôle i). Si la mémoire manque
encore, augmenter `N_RANGES` en tête du script plutôt que la limite mémoire. Il réutilise la configuration et les fonctions de `inspect_amex.py` et a besoin de
`reports/column_profile.json` (produit par l'inspection) pour les signalements du dictionnaire.
Reproductibilité : à chaque exécution, le script compare les empreintes SHA-256 des Parquet à celles du
`manifest.json` précédent et l'écrit dans `reports/quality_report.md`, section « Reproductibilité et ressources »
(générée par le script, comme tout le rapport). Le dossier temporaire se change avec `--tmp-dir`
(défaut `~/code/pfa-ci/data/amex/tmp`). `docs/dictionary.md` n'est réécrit que si tous les contrôles passent.

## Preuve d'exécution de l'export actuel

Exécution complète du 2026-12-07T13:08:53+00:00 avec le script commité, commande :
`.venv/bin/python data_prep/amex/preprocess_amex.py --data-dir ~/code/pfa-ci/data/amex/raw --out-dir ~/code/pfa-ci/data/amex/silver --memory-limit 4GB`.
Tous les contrôles a à i sont OK ; 5 531 451 relevés et 458 913 clients.

Bloc `git` de `manifest.json` :

```json
{
  "commit_head": "d7f95f8343e9d387b1c1240b0d642ffaf8685198",
  "commit_script": "d7f95f8343e9d387b1c1240b0d642ffaf8685198",
  "script_modifie_ou_non_commite": false
}
```

`sha256sum` des deux Parquet (dans `~/code/pfa-ci/data/amex/silver`) :

```
3c4947f76fc7f723e3388a763dab66440fb704c0ac4474f4dc3af255efb1bc36  statements.parquet
4c2181320ae4fc6bee34f4de260b3af9bfb9e1a5157dcc58297e085136e82b8e  labels.parquet
```

## Sorties (hors dépôt)

Toutes les données sont écrites dans `~/code/pfa-ci/data/amex/` (en dehors du dépôt) :

| Chemin | Contenu |
| :--- | :--- |
| `raw/` | CSV Kaggle d'origine, jamais modifiés |
| `interim/train_data.parquet` | Copie brute de travail créée par l'inspection (valeurs inchangées) |
| `silver/statements.parquet` | Un relevé par ligne : `source`, `is_synthetic`, `customer_ID`, `S_2`, puis les 188 variables dans l'ordre d'origine ; trié par `customer_ID`, `S_2` (écrit par tranches) ; zstd ; ≈ 4,24 Go |
| `silver/labels.parquet` | Un client par ligne : `source`, `customer_ID`, `target` ; trié par `customer_ID` ; ≈ 15 Mo |
| `silver/manifest.json` | SHA-256 des entrées et sorties, lignes et colonnes, schémas, commit Git du script, date d'exécution, versions de Python, DuckDB et pyarrow, résultats des contrôles |
| `tmp/` | Fichiers temporaires de DuckDB |

Typage Silver : `customer_ID` texte, `S_2` `DATE`, variables numériques `FLOAT` (float32), `B_31` entier
(`BIGINT`, type d'origine, décision 11), variables catégorielles texte canonique, `target` `TINYINT`
(entier 8 bits), `source` texte (`'amex'`), `is_synthetic` booléen (`false`). Détail : `docs/dictionary.md`.

## Décisions proposées

13 décisions proposées, à confirmer dans docs/contracts/ (issue #36).

Le script applique exactement ces décisions, sans en ajouter.

| # | Décision | Mise en œuvre |
| ---: | :--- | :--- |
| 1 | Aucun rééquilibrage, aucun échantillonnage | Toutes les lignes conservées ; prévalence de 25,89 % documentée |
| 2 | Aucune colonne supprimée, aucune imputation | Les NULL restent NULL (contrôle f) ; les 13 colonnes à plus de 95 % de manquants sont signalées dans le dictionnaire |
| 3 | Blocs de manquants identifiés, sans traitement | Groupes de colonnes au même nombre exact de NULL documentés (blocs M1, M2…) |
| 4 | Clé (customer_ID, S_2) ; provenance | Clé unique contrôlée (b) ; colonnes `source = 'amex'` et `is_synthetic = false` |
| 5 | Aucun découpage entraînement / validation | Aucun |
| 6 | Export au niveau du relevé, sans agrégation | Écart de taux de défaut (40,3 % historiques courts vs 23,2 % à 13 relevés) documenté |
| 7 | Tri explicite par customer_ID puis S_2 | `ORDER BY` explicite dans chaque tranche de clients, contrôlé (i) |
| 8 | Période couverte documentée comme limite | 2017-03-01 → 2018-03-31, dernier relevé de chaque client en mars 2018 |
| 9 | Catégorielles en texte canonique, sans encodage | « 2.0 » → « 2 », « -1 » conservé, NULL conservé ; bijection contrôlée (g) |
| 10 | Aucun écrêtage des valeurs extrêmes | Valeurs conservées, signalées dans le dictionnaire |
| 11 | B_31 et D_87 gardent leur type d'origine | B_31 reste entier, D_87 reste numérique (float) ; signalées « faible cardinalité » |
| 12 | Aucune suppression du bruit | Valeurs d'origine conservées ; bruit probable dans [0 ; 0,01] documenté comme suspicion |
| 13 | Deux tables séparées reliées par customer_ID | `statements` et `labels` ; correspondance 1 ↔ 1 contrôlée (d) |

Précision du contrôle h (proposée, à confirmer dans docs/contracts/, issue #36) : l'écart dû au float32 est mesuré par colonne ; il est OK
s'il reste ≤ 1e-4 en absolu, ou à défaut ≤ 1e-6 en relatif (seules les colonnes dont les valeurs atteignent
plusieurs milliers dépassent 1e-4 en absolu, avec un écart relatif ≈ 6e-8 inhérent au float32).

## Limites

- **Classes déséquilibrées** (25,89 % de défauts), conservées telles quelles.
- **Période courte et commune** : relevés du 2017-03-01 au 2018-03-31, dernier relevé de tous les clients en
  mars 2018 ; la validité sur d'autres périodes n'est pas garantie.
- **Historiques courts** : 15,9 % des clients ont moins de 13 relevés et un taux de défaut plus élevé.
- **Valeurs extrêmes et bruit suspecté** conservés ; variables anonymisées, sans sémantique connue au-delà
  du préfixe.
- **Précision float32** : écart relatif ≈ 6e-8 par rapport au CSV (détail par colonne dans
  `reports/quality_report.md`).

Le détail chiffré est dans `reports/quality_report.md` (section « Limites et points d'attention »).

## Versions

Versions exactes dans [`requirements.txt`](requirements.txt) (Python 3.12, DuckDB, Polars, pyarrow,
matplotlib, Jupyter). Le `manifest.json` de chaque export enregistre les versions effectivement utilisées.

## Visualisations

Les figures sont produites par `make_figures.py` à partir des rapports versionnés de ce dossier, sans relire les données : chaque chiffre affiché vient d'un rapport, et une figure dont la statistique manque n'est pas produite. Le style (matplotlib, 10 × 6 pouces, 120 dpi, titres en français, note du rapport d'origine sous chaque graphique) est commun aux quatre sources de la phase 1 (T01 à T04). Les PNG sont déterministes : relancer le script sur les mêmes rapports redonne des fichiers identiques octet pour octet.

Pour AmEx, les figures 06, 08 et 10 viennent en plus des exports Silver hors dépôt (`<data-root>/silver/statements.parquet` et `labels.parquet`, `--data-root` valant `~/code/pfa-ci/data/amex` par défaut). Ils sont lus colonne par colonne et par lots avec pyarrow, sur toutes les lignes, sans échantillonnage. Aucune figure ne montre un client individuel ni un `customer_ID`. Sans les exports, le script produit seulement les figures 01 à 05.

Régénérer les figures, depuis la racine du dépôt :

```bash
pip install -r data_prep/amex/requirements.txt
python data_prep/amex/make_figures.py --data-root ~/code/pfa-ci/data/amex
```

### 01 — Valeurs manquantes

![01 — Valeurs manquantes](reports/figures/01_valeurs_manquantes.png)

Les 30 colonnes de `statements.parquet` les plus incomplètes, sur 192 ; 13 dépassent 95 % de valeurs manquantes (`docs/dictionary.md`, taux calculés sur l'export Silver).

### 02 — Lignes avant / après

![02 — Lignes avant / après](reports/figures/02_lignes_avant_apres.png)

5 531 451 relevés, 458 913 labels et 458 913 clients avant et après : aucune ligne retirée (contrôles a et d de `quality_report.md`, clients bruts de `column_profile.json`).

### 03 — Types de colonnes

![03 — Types de colonnes](reports/figures/03_types_colonnes.png)

`statements` : 176 FLOAT, 13 VARCHAR, 1 BIGINT (`B_31`), 1 BOOLEAN et 1 DATE ; `labels` : 2 VARCHAR et 1 TINYINT (`docs/dictionary.md`).

### 04 — Cible

![04 — Cible](reports/figures/04_cible.png)

25,89 % de clients en défaut de paiement (118 828 sur 458 913). La cible est un défaut à 120 jours après le dernier relevé, pas un churn (contrôle e).

### 05 — Couverture temporelle

![05 — Couverture temporelle](reports/figures/05_couverture_temporelle.png)

Relevés de mars 2017 à mars 2018, de 395 630 à 458 913 par mois (`column_profile.json`).

### 06 — Relevés par client

![06 — Relevés par client](reports/figures/06_releves_par_client.png)

84,1 % des clients ont 13 relevés et 72 879 en ont moins ; la distribution calculée sur l'export Silver est identique au profil d'inspection.

### 08 — Manquants par famille

![08 — Manquants par famille](reports/figures/08_manquants_par_famille.png)

Les variables D_ (délinquance) sont les plus incomplètes, avec 23,4 % de cellules manquantes contre 2,1 % à 8,7 % pour les autres familles (comptes de NULL des métadonnées Parquet).

### 09 — Défaut par mois du dernier relevé

Pas de figure : tous les 458 913 clients ont leur dernier relevé en mars 2018, avec un taux de défaut de 25,89 %, donc aucune comparaison par mois n'est possible.

### 10 — Variables selon la cible

![10 — Variables selon la cible](reports/figures/10_variables_selon_cible.png)

Distribution de `D_39`, `B_1`, `R_1`, `B_4`, `B_5` et `R_2`, sans valeur manquante, entre leurs quantiles q01 et q99, comparée entre défaut et non-défaut.

### Non disponibles dans les rapports

Aucune : les cinq figures communes sont produites.
