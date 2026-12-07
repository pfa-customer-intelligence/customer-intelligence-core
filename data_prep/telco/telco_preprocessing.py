import glob
import os
from datetime import date
import pandas as pd

os.makedirs("output", exist_ok=True)

# ===== CHARGEMENT =====
fichiers = sorted(glob.glob("data/*.csv"))
print("Fichiers trouvés :", fichiers)

df = pd.concat([pd.read_csv(f) for f in fichiers], ignore_index=True)
# Ordre déterministe : tri explicite par identifiant après l'assemblage des 3 CSV
df = df.sort_values("Customer ID", kind="stable", ignore_index=True)

print("\nForme (lignes, colonnes) :", df.shape)
print("Doublons sur Customer ID :", df["Customer ID"].duplicated().sum())
print("Taux de churn :", round(df["Churn"].mean(), 4))

# ===== NETTOYAGE =====
print("\n===== NETTOYAGE =====")

for c in df.columns:
    if pd.api.types.is_string_dtype(df[c]):
        df[c] = df[c].str.strip()

df["Internet Type"] = df["Internet Type"].fillna("No Internet")
df["Offer"] = df["Offer"].fillna("No Offer")
df["Zip Code"] = df["Zip Code"].astype(str).str.zfill(5)

const = [c for c in df.columns if df[c].nunique() == 1]
print("Colonnes constantes :", const)
print("Tenure min/max :", df["Tenure in Months"].min(), df["Tenure in Months"].max())
print("Satisfaction (valeurs) :", sorted(int(x) for x in df["Satisfaction Score"].unique()))
print("Churn Score min/max :", df["Churn Score"].min(), df["Churn Score"].max())
print("Montants négatifs :", (df[["Monthly Charge", "Total Charges"]] < 0).sum().to_dict())
print("\nCustomer Status contre Churn :")
print(pd.crosstab(df["Customer Status"], df["Churn"]))

# ===== CLÉ CLIENT (DAT-01 : périmètre source + identifiant source) =====
# Noms provisoires en attendant le contrat commun (issue #36). Customer ID d'origine conservé.
df.insert(0, "source", "telco")
df.insert(1, "customer_key", "telco:" + df["Customer ID"].astype(str))

# ===== FUITES ET EXPORT =====
print("\n===== FUITES ET EXPORT =====")

fuite = ["Customer Status", "Churn Reason", "Churn Category", "Churn Score"]
validation = ["CLTV"]
inutiles = ["Country", "Quarter", "State", "Lat Long"]

df_valid = df[["source", "customer_key", "Customer ID", "Churn"] + fuite + validation]
df_valid.to_csv("output/telco_validation.csv", index=False)

df_clean = df.drop(columns=fuite + validation + inutiles)
df_clean.to_csv("output/telco_clean.csv", index=False)

print("Fichier propre :", df_clean.shape)
print("Fichier validation :", df_valid.shape)

# ===== DICTIONNAIRE =====
print("\n===== DICTIONNAIRE ET RAPPORT =====")

desc = {
 "source": "Périmètre source, constante « telco » (DAT-01)",
 "customer_key": "Clé client : « telco: » + Customer ID (DAT-01)",
 "Age": "Âge du client (années)",
 "Avg Monthly GB Download": "Volume moyen téléchargé par mois (Go)",
 "Avg Monthly Long Distance Charges": "Frais moyens mensuels d'appels longue distance",
 "City": "Ville de résidence",
 "Contract": "Type de contrat (Month-to-Month, One Year, Two Year)",
 "Customer ID": "Identifiant unique du client",
 "Dependents": "Personnes à charge (1 = oui, 0 = non)",
 "Device Protection Plan": "Plan de protection d'équipement (1/0)",
 "Gender": "Genre déclaré",
 "Internet Service": "Abonnement internet (1/0)",
 "Internet Type": "Type de connexion (DSL, Cable, Fiber Optic, No Internet)",
 "Latitude": "Latitude de la résidence",
 "Longitude": "Longitude de la résidence",
 "Married": "Marié (1/0)",
 "Monthly Charge": "Facture mensuelle totale actuelle",
 "Multiple Lines": "Plusieurs lignes téléphoniques (1/0)",
 "Number of Dependents": "Nombre de personnes à charge",
 "Number of Referrals": "Nombre de parrainages effectués",
 "Offer": "Dernière offre marketing acceptée (No Offer si aucune)",
 "Online Backup": "Service de sauvegarde en ligne (1/0)",
 "Online Security": "Service de sécurité en ligne (1/0)",
 "Paperless Billing": "Facturation sans papier (1/0)",
 "Partner": "A un conjoint/partenaire (1/0)",
 "Payment Method": "Mode de paiement",
 "Phone Service": "Abonnement téléphone fixe (1/0)",
 "Population": "Population estimée du code postal",
 "Premium Tech Support": "Support technique premium (1/0)",
 "Referred a Friend": "A déjà parrainé un proche (1/0)",
 "Satisfaction Score": "Satisfaction de 1 à 5 (enquête de fin de trimestre)",
 "Senior Citizen": "65 ans ou plus (1/0)",
 "Streaming Movies": "Streaming de films (1/0)",
 "Streaming Music": "Streaming de musique (1/0)",
 "Streaming TV": "Streaming TV (1/0)",
 "Tenure in Months": "Ancienneté en mois (1 à 72)",
 "Total Charges": "Total facturé jusqu'à la fin du trimestre",
 "Total Extra Data Charges": "Total des frais de données supplémentaires",
 "Total Long Distance Charges": "Total des frais longue distance",
 "Total Refunds": "Total des remboursements",
 "Total Revenue": "Revenu total généré par le client",
 "Under 30": "Moins de 30 ans (1/0)",
 "Unlimited Data": "Option données illimitées (1/0)",
 "Zip Code": "Code postal (texte)",
 "Churn": "CIBLE : 1 = client parti ce trimestre, 0 = resté ou arrivé",
}

dico = pd.DataFrame({
    "colonne": df_clean.columns,
    "type": [str(t) for t in df_clean.dtypes],
    "valeurs_uniques": [df_clean[c].nunique() for c in df_clean.columns],
    "manquants": [int(df_clean[c].isna().sum()) for c in df_clean.columns],
    "description": [desc.get(c, "A COMPLETER") for c in df_clean.columns],
})
dico.to_csv("output/dictionnaire_donnees.csv", index=False, encoding="utf-8-sig")
print("A compléter :", list(dico[dico["description"] == "A COMPLETER"]["colonne"]))

lignes = ["# Dictionnaire de données — telco_clean.csv", "",
          "| colonne | type | valeurs_uniques | manquants | description |",
          "|---|---|---|---|---|"]
for _, r in dico.iterrows():
    lignes.append(f"| {r['colonne']} | {r['type']} | {r['valeurs_uniques']} | {r['manquants']} | {r['description']} |")
with open("dictionary.md", "w", encoding="utf-8") as f:
    f.write("\n".join(lignes) + "\n")

# ===== RAPPORT DE QUALITÉ =====
rapport = f"""# Rapport de qualité T01 — Telco

Auteure : Insaf Saouiki — {date.today().strftime('%d/%m/%Y')}

## Source
IBM Samples Team (Cognos Analytics, 2019). Copie utilisée : Hugging Face N1ckser/telco-customer-churn (copie communautaire, dupliquée depuis aai510-group1).
Téléchargée le 2 décembre 2026. Licence : non confirmée sur la page de la copie.

## Données
- {df.shape[0]} clients, {df.shape[1]} colonnes en entrée (3 fichiers train, validation, test rassemblés).
- Doublons sur Customer ID : {int(df['Customer ID'].duplicated().sum())}.
- Taux de churn : {df['Churn'].mean():.1%}.

## Traitements
- Espaces parasites retirés des textes.
- Vides par construction remplacés : Internet Type -> "No Internet", Offer -> "No Offer".
- Zip Code converti en texte sur 5 caractères.
- Colonnes constantes ou redondantes retirées : {', '.join(inutiles)}.
- Les colonnes Oui/Non étaient déjà codées en 0/1 dans la source.

## Fuites de la cible
Mises de côté dans telco_validation.csv : {', '.join(fuite)}.
CLTV gardée à part pour valider la CLV (T13).

## Limites
- Données fictives, un seul trimestre, uniquement en Californie.
- Churn = 0 inclut {int((df['Customer Status'] == 'Joined').sum())} clients nouvellement arrivés.
- CLTV est une estimation IBM, pas une valeur mesurée : référence de cohérence uniquement.
- Satisfaction Score vient d'une enquête de fin de trimestre : possible influence du départ.
- Copie communautaire, avec {df.shape[1]} colonnes au lieu des 49 annoncées sur sa page.

## Livrables
telco_clean.csv ({df_clean.shape[0]} x {df_clean.shape[1]}), telco_validation.csv, dictionnaire_donnees.csv (dans output, non versionnés), quality_report.md, dictionary.md, telco_preprocessing.py.
"""
with open("quality_report.md", "w", encoding="utf-8") as f:
    f.write(rapport)
print("Rapport écrit dans quality_report.md et dictionary.md")