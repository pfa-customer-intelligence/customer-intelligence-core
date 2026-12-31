# T19 — Dashboard décisionnel

Le dashboard React utilise `GET /api/v1/dashboard?source=kkbox&start=2017-03-01&end=2017-03-31`. Les deux dates sont facultatives ensemble ; elles représentent une fenêtre inclusive. Sans dates, toute la couverture du lot publié est consultée. Avec dates, la comparaison porte sur la période immédiatement antérieure de même durée (jours calendaires). La réponse contient `sources`, `period`, `previous_period`, `freshness_days`. Le rôle et les périmètres T17 sont contrôlés côté API, les sources autorisées sont séparées et les requêtes SQL lisent la publication T09 courante dans une transaction de lecture. La configuration de connexion et de remise des scores est celle de [T18](customers-v1.md).

## Définitions et requêtes de référence

Les titres, unités et identifiants sont issus de `gold.gold_indicator_dictionary` (T08). Les définitions de calcul sont précisées ci-dessous pour les colonnes effectivement livrées par T01–T04. Tous les calculs se limitent à la source, au `batch_id` publié et au registre de clients de la source ; les événements/labels orphelins hors registre sont écartés. La colonne `denominator` est le nombre de valeurs ou de clients effectivement utilisés. Les valeurs inconnues ou la couverture insuffisante donnent `null`. Un zéro calculé sur des données valides reste zéro.

| Indicateur | Calcul | Horizon / base temporelle |
|---|---|---|
| `telco_churn_rate` | moyenne de `Churn` (0/1) | instantané synthétique, date de publication seulement |
| `telco_average_monthly_charges` | moyenne de `Monthly Charge` non nuls, unité source | instantané ; la devise du dictionnaire n'est pas confirmée |
| `telco_senior_share` | moyenne de `Senior Citizen` (0/1) | instantané |
| `telco_tenure_months` | moyenne de `Tenure in Months` | mois, instantané |
| `telco_service_count` | moyenne de la somme des 11 indicateurs Phone Service, Multiple Lines, Internet Service, Online Security/Backup, Device Protection Plan, Premium Tech Support, Streaming TV/Movies/Music, Unlimited Data | instantané, colonne manquante invalide la somme de la ligne |
| `kkbox_churn_rate` | moyenne de `is_churn` des labels train rattachés au registre | instantané de labels, cutoff d'observation non documenté |
| `kkbox_active_days` | moyenne du nombre de dates distinctes de `user_logs`, parmi les membres avec observations | période choisie |
| `kkbox_total_secs_30d` | somme de `total_secs` par membre, puis moyenne des membres observés | 30 jours calendaires terminant à la dernière observation de logs disponible au plus tard à la fin demandée, fenêtre complète exigée |
| `kkbox_transaction_count` | moyenne du nombre de transactions par membre observé | période choisie |
| `amex_default_rate` | moyenne de `target` (0/1) | défaut à 120 jours après dernier relevé, instantané de labels |
| `amex_statement_count` | moyenne du nombre de relevés S_2 par client observé | période choisie |
| `amex_late_payment_share` | indisponible tant que le codage des variables de paiement n'est pas documenté | aucune estimation fabriquée |
| `bank_transaction_count` | moyenne du nombre d'opérations par client observé | période choisie |
| `bank_active_days` | moyenne du nombre de dates d'opération distinctes | période choisie |
| `bank_category_diversity` | moyenne du nombre de catégories marchandes distinctes par client | période choisie |
| `bank_recency_days` | moyenne de `cutoff - dernière date d'opération` parmi les clients observés jusqu'au cutoff | cutoff = fin de période sélectionnée ou dernière observation du lot ; null hors couverture |

Les mesures non datées sont rattachées à la date de publication T09 et s'affichent dans une période sélectionnée uniquement si elle contient cette publication. Aucune évolution d'un instantané de labels n'est inventée. Les mesures datées affichent les dates d'observation utilisées, les effectifs, l'unité et (si comparable) la valeur précédente et l'écart en unités ou points de pourcentage. Les périodes de référence ne sont pas des dates de collecte supposées. Si un modèle est absent, les résultats du lot restent visibles sans score fabriqué.

## Volume et graphique

Le registre client affiche `COUNT(*)` du lot publié, indépendamment de la période et identifié comme instantané. Les volumes d'activité sont `COUNT(*)` des transactions KKBox, relevés AmEx ou opérations Bank rattachés au registre et inclus dans la période ; le nombre de clients actifs est `COUNT(DISTINCT customer_key)`. Les barres mensuelles regroupent les mêmes lignes par `date_trunc('month', date_événement)`. Leur somme est le volume. Une période sans observation ou hors couverture reste indisponible, les mois absents ne sont pas transformés en zéros. Les mois partiels contiennent uniquement les lignes incluses dans le filtre. Aucun volume ou montant n'est agrégé entre sources.

Exemple de requête de contrôle (lot courant, KKBox, fenêtre) :

```sql
SELECT count(*) AS transactions, count(DISTINCT t.customer_key) AS clients
FROM gold.gold_kkbox_transactions t
WHERE t._source = 'kkbox' AND t.batch_id = '<lot-publié>'
  AND CAST(t.transaction_date AS date) BETWEEN '2017-03-01' AND '2017-03-31'
  AND t.customer_key IN (SELECT c.customer_key FROM gold.gold_kkbox_members c
                         WHERE c._source = 'kkbox' AND c.batch_id = '<lot-publié>');
```

## Modèles et fraîcheur

Les sorties publiées par T18 sont filtrées par source, origine et lot Gold, puis par `as_of` dans la période. Pour chaque client/type d'indicateur, seule la dernière référence de cette période est utilisée. Les valeurs continues sont moyennées sur les valeurs non nulles, par version, horizon et unité ; les segments sont comptés par catégorie (y compris les populations explicitement non scorées, selon la règle). Une comparaison de modèle exige le même type, horizon, version et unité. Les sorties AmEx sont des défauts, jamais du churn. Les CLV ne sont pas agrégées entre devises et sources. La population de modèle est celle des résultats effectivement importés ; elle peut être inférieure au registre de clients.

`FRESHNESS_DAYS` (30 jours par défaut) s'applique à la publication T09 et à la fin de référence datée. Les résultats historiques restent marqués périmés avec leurs dates dans les comparaisons. Les instantanés non datés affichent uniquement la fraîcheur de publication. Les modèles d'anciens lots ne sont pas mélangés aux agrégats courants. Les données Telco synthétiques sont toujours identifiées séparément des données observées.

## Gros lots : valeurs enregistrées (T33)

Le lot KKBox a 18,4 millions de journaux : calculer ses indicateurs à chaque ouverture dépasse le délai de la page. Un lot publié ne change plus, donc ses valeurs **sans période** peuvent être calculées une fois :

```bash
cd app/backend && python -m app.dashboard_read --source kkbox   # compte d'écriture, après la publication des scores
```

Même commande avec `--source bank` et `--source amex` pour les vrais lots de ces sources (T35).

- `app_read.dashboard_values` garde une ligne par source, lue seulement si le lot et sa date de publication sont ceux du lot courant. Sinon, le calcul se fait comme avant.
- Publier des scores pour une source supprime sa ligne : relancer la commande ensuite.
- Les statuts de fraîcheur sont recalculés à chaque lecture.
- **Période (T34, T35)** : au-delà de 5 millions de lignes chargées (`PERIOD_MAX_ROWS`), une période choisie n'est pas calculée : KKBox, la banque et AmEx sont concernées avec leurs vrais lots, pas Telco. La source répond tout de suite `reason = "period_unavailable"`, sans indicateur ni activité, et la page affiche « Période non disponible pour ce volume ». Sans période, rien ne change.

## Population des taux (T34)

Un taux est toujours affiché avec le nombre de clients sur lequel il est calculé. Sur `kkbox-r1`, 9,5 % porte sur les 860 967 abonnés dont le renouvellement est connu, pas sur les 6 769 473 membres. La répartition affichée à côté indique aussi sa population. Quand le taux porte sur tout le registre (Telco), un seul nombre suffit.

## Reproduction et limites

1. Publier les données T06–T09 et importer les sorties de modèles T11–T15 comme décrit dans T18. Lancer le backend et le frontend T17.
2. Choisir une source et une période ; comparer les totaux et les moyennes aux requêtes SQL de référence sur le même lot, notamment les valeurs nulles et vrais zéros.
3. Depuis `app/backend`, lancer `python -m pytest -q`. La fixture DuckDB exécute les requêtes réelles et les compare aux agrégats de référence, en testant les scopes, les fenêtres, les horizons et les absences. Depuis `app/frontend`, `npm ci && npm run build` vérifie la compilation.

Le serveur PostgreSQL de l'équipe et les fichiers de données et de résultats réels n'étaient pas disponibles lors de cette recette locale. Le calcul est implémenté et testé sur la structure Gold, sans données du groupe ni résultats fictifs dans le dépôt.
