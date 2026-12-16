# T15 — Segmentation client

Segmentation par **règles ordonnées, déterministes et versionnées** sur l'export Telco (`data_origin = synthetic`). Chaque client reçoit au plus un segment ; chaque segment est décrit par une définition lisible et un profil agrégé. Aucune cible n'est utilisée pour affecter un client et aucune jointure n'est faite entre sources.

> **Contrat absent** : il n'existe pas encore de contrat dédié dans `docs/contracts/` pour la segmentation. Ce README décrit la proposition `telco_segmentation_v1` (règles, motifs, schéma de sortie) ; elle doit être validée par l'équipe avant d'être considérée comme un contrat opposable.

## Périmètre

- **Source couverte** : Telco uniquement (`telco_clean.csv`, export T01 conforme à DAT-01 : `source = telco`, `customer_key = telco:<Customer ID>`, 7 043 clients, 45 colonnes).
- **Pourquoi Telco seul** : les données KKBox, banque et AmEx ne sont pas disponibles localement et aucun contrat de segmentation n'existe pour elles. Le moteur (`engine.py`) est générique (`RuleSet`, `SegmentRule`, `Condition`) pour accueillir d'autres sources quand leurs exports et un contrat seront disponibles, sans jamais joindre deux sources.
- **Règles versionnées** : `telco_segmentation_v1`, algorithme `regles_ordonnees_v1`, empreinte SHA-256 `58fd6e4a651c2504e37efc979dae10d5677a7dc82613465be1e8f3841df48b02`.

## Définitions

Chaque règle teste **ancienneté** (`Tenure in Months`, bornes incluses) **et** **contrat** (`Contract`). Les règles sont évaluées dans l'ordre ; la première qui correspond affecte le client.

| Rang | `segment_id` | Libellé | Conditions |
| ---: | --- | --- | --- |
| 1 | `telco_nouveau_flexible` | Nouveau client — sans engagement | ancienneté 1–12 mois et `Month-to-Month` |
| 2 | `telco_nouveau_un_an` | Nouveau client — engagement 1 an | ancienneté 1–12 mois et `One Year` |
| 3 | `telco_nouveau_deux_ans` | Nouveau client — engagement 2 ans | ancienneté 1–12 mois et `Two Year` |
| 4 | `telco_confirme_flexible` | Client confirmé — sans engagement | ancienneté 13–48 mois et `Month-to-Month` |
| 5 | `telco_confirme_un_an` | Client confirmé — engagement 1 an | ancienneté 13–48 mois et `One Year` |
| 6 | `telco_confirme_deux_ans` | Client confirmé — engagement 2 ans | ancienneté 13–48 mois et `Two Year` |
| 7 | `telco_fidele_flexible` | Client fidèle — sans engagement | ancienneté 49–72 mois et `Month-to-Month` |
| 8 | `telco_fidele_un_an` | Client fidèle — engagement 1 an | ancienneté 49–72 mois et `One Year` |
| 9 | `telco_fidele_deux_ans` | Client fidèle — engagement 2 ans | ancienneté 49–72 mois et `Two Year` |

Un client n'est jamais forcé dans un segment :

| `unavailable_reason` | Condition (par priorité) |
| --- | --- |
| `invalid_tenure` | ancienneté manquante, non numérique, < 1 ou > 72 |
| `invalid_contract` | contrat manquant ou hors `{Month-to-Month, One Year, Two Year}` |
| `no_matching_rule` | client valide ne correspondant à aucune règle (ne devrait pas arriver avec `v1`) |

**`Churn` n'est jamais utilisé pour l'affectation.** La colonne observée n'apparaît que dans les profils, sous `outcome`, avec la mention « descriptif uniquement ». Les colonnes de fuite de T01 (`Customer Status`, `Churn Score`, `Churn Reason`, etc.) ne sont ni lues ni utilisées par les règles. Les clés et le code postal ne sont jamais des variables de segmentation.

## Sorties

`python -m models.segmentation.telco --telco <telco_clean> --output-dir <nouveau dossier hors dépôt>` refuse tout dossier dans le dépôt ou déjà existant, puis écrit :

- `telco_segments.parquet` : une ligne par client, triée par `customer_key`, colonnes `source`, `customer_key`, `segment_id`, `segment_label`, `rule_rank`, `segmentation_version`, `rules_fingerprint`, `data_origin`, `unavailable_reason` ;
- `telco_profiles.json` : profils agrégés par segment (effectifs, parts, statistiques numériques, répartitions catégorielles, taux de churn descriptif, clients non affectés par motif) ;
- `telco_profiles.md` : mêmes profils rendus en Markdown, générés uniquement par le code.

Métadonnées de version : `segmentation_version` et `rules_fingerprint` (SHA-256 du contenu canonique des règles, de la version et des colonnes requises) sont écrites dans chaque ligne et dans les profils. Toute modification d'une condition ou de la version change l'empreinte.

## Reproduire

Avec Python 3.14.0 et les versions épinglées dans `requirements.txt` (pandas 3.0.2, numpy 2.4.4, pyarrow 24.0.0). Depuis la racine du dépôt :

```powershell
python -m pip install -r models/segmentation/requirements.txt
python -m unittest models.segmentation.test_segmentation -v

# 1. Régénérer telco_clean hors du dépôt avec le script T01 de main.
#    Depuis un dossier de travail hors dépôt contenant data\train.csv,
#    data\validation.csv et data\test.csv (le script écrit dans .\output) :
python "<chemin-du-depot>\data_prep\telco\telco_preprocessing.py"

# 2. Segmentation depuis la racine du dépôt, vers un nouveau dossier hors du dépôt.
python -m models.segmentation.telco `
  --telco "..\data\segmentation\telco_clean.csv" `
  --output-dir "..\data\segmentation\recette"
```

Remplacer `<chemin-du-depot>` et les chemins `..\data\segmentation\...` par les emplacements réels (ou passer `telco_clean.parquet`) ; aucun chemin personnel n'est codé dans le code.

## Vérifications

`python -m unittest models.segmentation.test_segmentation -v` exécute 12 tests sur des données fabriquées en mémoire : affectation unique et reproductible, couverture des 9 segments et de leurs bornes, ordre des règles (première correspondance), motifs d'indisponibilité et priorité, invariance de l'affectation quand `Churn` change ou disparaît, contrôle des clés (`source`, `customer_key`, préfixe, doublons, cohérence avec `Customer ID`), cohérence des profils et du Markdown, changement d'empreinte avec la version ou une règle, refus des sorties dans le dépôt ou déjà existantes, et déterminisme octet pour octet de la chaîne complète sur deux exécutions.

Résultat attendu de la recette sur les 7 043 clients Telco : 7 043 affectés, 0 non affecté, 9 segments non vides.

## Limites

- **Données Telco synthétiques** : aucun résultat ne vaut mesure sur des clients observés ; `data_origin = synthetic`.
- **Segments descriptifs** : cycle de vie × contrat, sans modèle de risque ni score de valeur. Les segments fondés sur le risque ou la valeur (`T11`/`T13`) restent à construire dans une version ultérieure ; en attendant, les sorties T11/T13 ne sont pas utilisées.
- **Pas de validation temporelle** : Telco couvre un seul trimestre (hérité de T01/T12).
- **Ancienneté plafonnée à 72 mois** et contrats limités aux trois valeurs de la source ; toute autre valeur est signalée par un motif, pas reclassée.
- **Pas de contrat dans `docs/contracts/`** : voir l'encadré en tête.
- **Autres sources non couvertes** : KKBox, banque, AmEx absentes localement ; aucune règle inventée pour elles.

## Recette locale

Exécutée depuis le commit de code `91dd43d06bbe33beee8be807549ce82529be9e6c` de la branche `t15-segmentation`, hors du dépôt :

- entrée : `telco_clean.csv` régénéré par `data_prep/telco/telco_preprocessing.py` de `main` (7 043 lignes × 45 colonnes, SHA-256 `943f2e9cd5c8a41715f5d68712f29817557ccac4c3aa5165d274ec76baa6a740`) ;
- 7 043 clients, 7 043 affectés, 0 non affecté, 9 segments non vides ;
- empreinte des règles : `58fd6e4a651c2504e37efc979dae10d5677a7dc82613465be1e8f3841df48b02` ;
- 12 tests unitaires réussis (`python -m unittest models.segmentation.test_segmentation -v`) ;
- sorties (hors dépôt, dans un nouveau dossier de recette) :

| Fichier | SHA-256 | Taille |
| --- | --- | ---: |
| `telco_segments.parquet` | `a6db4d646437791490429aa0e79011a833846855df7d842af7685f8e833a3ae1` | 104 090 octets |
| `telco_profiles.json` | `affba9852ce778e3cd2f5990668b3f7d920c6064411a734b252123cf907d0372` | 41 865 octets |
| `telco_profiles.md` | `47af451cebd3e9acc3fe1981989c9c692e2c8f4bdedc33fb21ced75f69bf1b0d` | 11 302 octets |

Effectifs et taux de churn observé (descriptif, jamais utilisé pour l'affectation) :

| Segment | Effectif | Part | Churn observé |
| --- | ---: | ---: | ---: |
| `telco_nouveau_flexible` | 1 913 | 27,2 % | 53,5 % |
| `telco_nouveau_un_an` | 146 | 2,1 % | 8,9 % |
| `telco_nouveau_deux_ans` | 127 | 1,8 % | 0,0 % |
| `telco_confirme_flexible` | 1 401 | 19,9 % | 38,7 % |
| `telco_confirme_un_an` | 761 | 10,8 % | 9,3 % |
| `telco_confirme_deux_ans` | 456 | 6,5 % | 1,3 % |
| `telco_fidele_flexible` | 296 | 4,2 % | 30,1 % |
| `telco_fidele_un_an` | 643 | 9,1 % | 12,8 % |
| `telco_fidele_deux_ans` | 1 300 | 18,5 % | 3,2 % |
