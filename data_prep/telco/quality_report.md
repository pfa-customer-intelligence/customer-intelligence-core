# Rapport de qualité T01 — Telco

Auteure : Insaf Saouiki — 06/12/2026

## Source
IBM Samples Team (Cognos Analytics, 2019). Copie utilisée : Hugging Face N1ckser/telco-customer-churn (copie communautaire, dupliquée depuis aai510-group1).
Téléchargée le 2 décembre 2026. Licence : non confirmée sur la page de la copie.

## Données
- 7043 clients, 52 colonnes en entrée (3 fichiers train, validation, test rassemblés).
- Doublons sur Customer ID : 0.
- Taux de churn : 26.5%.

## Traitements
- Espaces parasites retirés des textes.
- Vides par construction remplacés : Internet Type -> "No Internet", Offer -> "No Offer".
- Zip Code converti en texte sur 5 caractères.
- Colonnes constantes ou redondantes retirées : Country, Quarter, State, Lat Long.
- Les colonnes Oui/Non étaient déjà codées en 0/1 dans la source.

## Fuites de la cible
Mises de côté dans telco_validation.csv : Customer Status, Churn Reason, Churn Category, Churn Score.
CLTV gardée à part pour valider la CLV (T13).

## Limites
- Données fictives, un seul trimestre, uniquement en Californie.
- Churn = 0 inclut 454 clients nouvellement arrivés.
- CLTV est une estimation IBM, pas une valeur mesurée : référence de cohérence uniquement.
- Satisfaction Score vient d'une enquête de fin de trimestre : possible influence du départ.
- Copie communautaire, avec 52 colonnes au lieu des 49 annoncées sur sa page.

## Livrables
telco_clean.csv (7043 x 43), telco_validation.csv, dictionnaire_donnees.csv (dans output, non versionnés), quality_report.md, dictionary.md, telco_preprocessing.py.
