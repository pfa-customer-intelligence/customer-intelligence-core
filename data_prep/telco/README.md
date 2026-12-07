# T01 — Prétraitement Telco

Source : IBM Samples Team (Cognos Analytics, 2019), copie Hugging Face N1ckser/telco-customer-churn. Licence non confirmée.

## Reproduire
1. Placer train.csv, validation.csv et test.csv dans data/ (non versionné).
2. pip install -r requirements.txt
3. python telco_preprocessing.py

## Résultats
- output/telco_clean.csv : 7 043 clients x 43 colonnes (cible : Churn)
- output/telco_validation.csv : colonnes de fuite et CLTV, pour valider la CLV (T13)
- quality_report.md et dictionary.md

## Versions
Python 3.14, pandas 3.0.2.

## Hypothèses et limites
Voir quality_report.md. Les CSV ne sont pas dans Git : ils sont à déposer dans MinIO (T05).

## Visualisations

Les figures sont produites par `make_figures.py` à partir des rapports versionnés de ce dossier, sans relire les données : chaque chiffre affiché vient d'un rapport, et une figure dont la statistique manque n'est pas produite. Le style (matplotlib, 10 × 6 pouces, 120 dpi, titres en français, note du rapport d'origine sous chaque graphique) est commun aux quatre sources de la phase 1 (T01 à T04). Les PNG sont déterministes : relancer le script sur les mêmes rapports redonne des fichiers identiques octet pour octet.

Régénérer les figures, depuis la racine du dépôt :

```bash
pip install -r data_prep/telco/requirements.txt
python data_prep/telco/make_figures.py
```

### 01 — Valeurs manquantes

Aucune valeur manquante sur les 43 colonnes (source : dictionary.md).

### 02 — Lignes avant / après

![02 — Lignes avant / après](figures/02_lignes_avant_apres.png)

Les 7 043 clients d'entrée se retrouvent dans l'export (7 043 identifiants uniques) ; `quality_report.md` ne publie pas de rejets par motif.

### 03 — Types de colonnes

![03 — Types de colonnes](figures/03_types_colonnes.png)

Sur les 43 colonnes de l'export : 27 `int64`, 8 `float64` et 8 texte (`str`), d'après `dictionary.md`.

### 04 — Cible

![04 — Cible](figures/04_cible.png)

26,5 % de churn (`Churn` = 1) ; le rapport ne donne que le taux, pas les effectifs par classe. `Churn` = 0 inclut les 454 clients arrivés dans le trimestre.

### Non disponibles dans les rapports

| Figure | Raison |
| --- | --- |
| `05_couverture_temporelle.png` | aucune date ni effectif mensuel dans les rapports ; données d'un seul trimestre |
