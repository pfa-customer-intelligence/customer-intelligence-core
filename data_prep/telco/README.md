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