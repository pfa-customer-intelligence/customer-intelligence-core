# T08 — Construction des tables Gold

Le projet dbt transforme les tables Silver de T02, T03 et T04 en tables Gold, en respectant les règles de la phase 1 : les sources ne sont jamais fusionnées, et une valeur absente reste absente.

## Modèle des tables Gold

| Vue | Grain | Contenu |
| --- | --- | --- |
| `gold_customer_key` | client | Clé client Gold, groupe et cohorte d'affectation |
| `gold_segment_size` | groupe × cohorte | Effectif publié |
| `gold_group_coverage` | groupe × cohorte | Effectif figé d'un groupe verrouillé |
| `gold_indicator_value` | groupe × indicateur | Valeur d'indicateur (`NULL` tant que non calculée) |
| `gold_matrix` | grain × indicateur | Liste attendue, lue depuis le dictionnaire |

`gold_customer_key.gold_customer_id` vaut `<couverture>:<clé Silver>`, par exemple `telco-r1:telco:telco:C1`. La couverture nomme la révision de la source : une clé ne correspond donc jamais à deux extractions différentes du même client.

## Colonnes Silver attendues

| Source | Table Silver | Colonne de clé |
| --- | --- | --- |
| Telco | `telco_clean` | `customer_key` = `telco:<Customer ID>` |
| KKBox | `kkbox_members_clean` | `members_key` = `kkbox:<msno>` |
| AmEx | `amex_labels` | `customer_id` = `amex:<customer_ID>` |
| Banque TTRS | `bank_customers` | `customer_id` = `bank:ttrs:<party_rk>` |

Les quatre clés respectent déjà DAT-01 : **le préfixe de la source est posé par le producteur, T01 à T04, et n'est pas réajouté par dbt**. Un test le vérifie, parce qu'un double préfixe produit des clés qui ne se rattachent plus à rien.

Le Gold lit aussi `publish.customer_assignment` (`gold_customer_id`, `group_id`, `cohort_start_date`, `locked_at`), l'affectation produite par T09. Un client sans affectation n'est pas publié : la jointure est interne.

## Schémas

Comme les tables de T02 à T05 occupent déjà un schéma unique par couche, et que dbt réserve les schémas personnalisés aux dossiers déclarés, tout est matérialisé dans le schéma du profil (`silver`). Les couches se distinguent par le préfixe du nom de vue.

| Schéma | Contenu | Écrit par |
| --- | --- | --- |
| `silver` | Tables Silver de T02, T03 et T04, puis les vues de staging et de Gold | T05, l'import de T06, puis dbt |
| `publish` | `customer_assignment` (affectation proposée par T09) et `published_batch` (journal des lots publiés) | T09 |
| `reference` | `indicator_dictionary`, lu depuis `seeds/indicator_dictionary.csv` | dbt seed |

En production, le schéma `gold` porte les tables Gold écrites par T05 pour les phases 3 et 4 ; le renommage relève du contrat commun.

## Dictionnaire des indicateurs

`seeds/indicator_dictionary.csv` déclare 17 indicateurs (5 Telco, 4 KKBox, 4 AmEx, 4 banque) avec leur grain, leur tâche propriétaire, leur unité et une note de définition. C'est la **source unique** de la liste : `gold_matrix` et `gold_indicator_value` en dérivent, donc un indicateur déclaré apparaît même si sa valeur n'est pas encore calculée. Le dictionnaire ne contient aucune valeur calculée.

## Contrôles de qualité

Les tests s'exécutent avec `dbt build` et bloquent la publication en cas d'échec.

| Contrôle | Règle |
| --- | --- |
| `not_null`, `unique` sur `gold_customer_id` | Une clé Gold par client, jamais nulle |
| `accepted_values` sur `source` | Seules les quatre sources du contrat apparaissent |
| `relationships` vers `indicator_dictionary` | Aucune valeur pour un indicateur non déclaré |
| `no_rows` sur `check_assignment_orphans` | Toute clé affectée correspond à un client d'une source |
| `no_rows` sur `check_segment_size_locked` | Un groupe verrouillé ne change plus d'effectif |

## Reproduire

```sh
python -m venv .venv
.venv/bin/python -m pip install -r pipelines/dbt/requirements.txt
```

Les tests construisent un schéma Silver synthétique sur DuckDB : aucun serveur n'est requis.

```sh
.venv/bin/python -m unittest pipelines.dbt.test_gold -v
```

Sur une cible PostgreSQL, après avoir renseigné `POSTGRES_*` :

```sh
cd pipelines/dbt
DBT_TARGET=postgres dbt build --profiles-dir .
```

## Tests

Les cinq tests démontrent les critères de la fiche : construction complète sans erreur, deux sources portant le même identifiant restant deux clients, client non affecté absent du Gold, valeur absente restant `NULL`, et règle de qualité bloquante arrêtant la construction.

## Hypothèses et limites

- **La cible PostgreSQL n'a pas été exécutée** : aucun serveur n'est disponible sur le poste de correction, et `dbt-postgres` n'est donc pas installé. Le modèle et les profils sont écrits pour PostgreSQL, mais la recette a eu lieu sur DuckDB.
- Les valeurs d'indicateurs restent `NULL` : le calcul relève des phases suivantes, et T08 livre le modèle et le dictionnaire, pas les formules.
- Les couvertures (`telco-r1`, `kkbox-r1`, `amex-r1`, `ttrs-654843a`) sont posées en dur dans `gold_customer_key` : elles doivent passer dans le contrat commun quand T06 fixera les révisions importées.
