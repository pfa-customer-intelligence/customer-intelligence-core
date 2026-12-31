# T18 — Exploration et fiche client

Le parcours React `/customers` recherche une clé client (sous-chaîne littérale, insensible à la casse), filtre les sources autorisées et l'origine (`observed`, `synthetic`, `replayed`) et pagine. La fiche `/customers/<clé encodée>` présente le profil, la publication T09, jusqu'à 50 événements datés les plus récents (avec total), les sorties des modèles, leurs horizons, motifs et explications SHAP en log-cotes. Les quatre sources restent distinctes.

## API

| GET | Paramètres | Réponse |
|---|---|---|
| `/api/v1/customers` | `source`, `q`, `origin`, `page` ≥ 1, `page_size` 1–200 | `{items, meta: {page,page_size,total}, sources}` ; chaque client porte sa clé, sa source, son lot, son origine et sa fraîcheur. |
| `/api/v1/customers/{customer_key}` | clé préfixée et encodée, y compris `bank:ttrs:…` ou les clés KKBox avec `/` | `{customer_key,source,batch_id,data_origin,published_at,status,profile,history,metrics}`. |

Le contrôle T17 s'applique avant les requêtes Gold. Sans `source`, seules les sources du token sont interrogées. Une source interdite donne 403 ; une clé invalide 422 ; une clé absente d'un lot publié 404 ; une base indisponible 503. La pagination trie par source puis par clé, dans la même transaction que le total. Les données non publiées sont signalées séparément. Les valeurs `NULL` restent nulles et les vrais zéros sont conservés. Telco est un instantané non daté, et aucun événement historique n'est inventé. L'historique AmEx affiche des dates de relevés, pas des montants interprétés à partir de variables anonymisées. La devise Bank est celle du champ `currency` s'il existe, sinon unité brute inconnue.

## Configuration et remise de modèles

Après T06–T09, renseigner `GOLD_DATABASE_URL` (PostgreSQL, DSN `postgresql://...`) dans `app/backend/.env`, avec uniquement les droits SELECT sur `gold`, `publish`, `ingestion` (registre des lots) et `app_read.model_metrics` si elle existe. La recette locale peut utiliser le fichier DuckDB de T08 via `GOLD_DUCKDB_PATH` (en dev/test seulement). `FRESHNESS_DAYS=30` fixe le seuil de publication et de référence des scores. Une date ancienne reste visible comme historique/périmée. Un score d'un ancien lot est marqué périmé et sa valeur masquée.

Les artefacts de T11–T15 sont hors du dépôt. Aucune prédiction factice n'est créée. Un compte de publication distinct (écriture limitée dans `app_read`) importe atomiquement une remise réelle à partir de `app/backend` :

```bash
python -m app.model_metrics --source kkbox --batch-id <lot-T06> --model churn --file <scores.parquet>
python -m app.model_metrics --source amex --batch-id <lot-T06> --model default --file <scores.parquet>
python -m app.model_metrics --source telco --batch-id <lot-T06> --model survival --file <predictions.parquet> --as-of <date-réelle-de-référence>
python -m app.model_metrics --source telco --batch-id <lot-T06> --model clv --file <clv.parquet> --as-of <date-réelle-de-référence>
```

Autres types : `churn` et `risk_value` (Telco ou KKBox), `clv` (KKBox ; revenu disponible/CLV nulle), `segment` (Telco ou Bank). L'horizon du churn est `trimestre observé` pour Telco et `30 jours après expiration` pour KKBox. La date de référence est lue de `prediction_at`/`as_of`, et exigée explicitement si la sortie est non datée. L'import vérifie le préfixe, l'origine, le lot déclaré et la version. Il conserve une ligne par client, lot, indicateur et date. Une nouvelle remise complète remplace atomiquement le type de modèle pour ce lot ; les anciens lots restent identifiables. La source amont doit garantir que le fichier correspond exactement au lot fourni, surtout pour les sorties sans colonne `batch_id`. Les scores inéligibles ne sont pas convertis en zéro ; le défaut AmEx reste distinct du churn et les contributions SHAP ne représentent pas des probabilités.

**Churn et survie sur la fiche client (T32).** Les deux mesures peuvent différer : le churn estime le risque de départ du
trimestre observé ; la survie à 3 mois estime la probabilité de rester pendant les 3 mois suivants. Une phrase l'explique
sur la fiche quand les deux sont présentes. Le bloc risque / valeur affiche le seuil de valeur utilisé
(`explanations.value_threshold`, médiane des CLV du lot). Pour KKBox, la phrase parle des 30 jours après l'expiration de l'abonnement, et les survies « à 3, 6 et 12 mois » sont calculées à 90, 180 et 365 jours.

## Vérification

Depuis `app/backend`, `python -m pytest -q` exerce le vrai JWT T17 et les requêtes SQL sur une fixture DuckDB reproduisant les tables Gold. Depuis `app/frontend`, `npm ci && npm run build` compile les écrans. Pour la recette réelle, publier les lots et modèles du groupe, lancer T17, se connecter avec des scopes distincts et vérifier la pagination et les fiches, les dates/units de valeur, ainsi que les refus. Les résultats réels et le serveur PostgreSQL n'ont pas été exécutés dans cette recette locale.
