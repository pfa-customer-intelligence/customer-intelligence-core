# Contrat proposé T11 — Churn KKBox v1

> Depuis T37, les scores publiés viennent de la [version 2](kkbox-churn-v2.md). Labels, contexte et scoring ci-dessous restent communs aux deux versions.

Le modèle de churn KKBox consomme trois entrées séparées et versionnées : les variables T10 (`kkbox_behavior_v1`, voir le [contrat Feast](kkbox-feast-v1.md)), les labels `kkbox_churn_label_v1` et, au scoring, le contexte `kkbox_churn_context_v1`. La clé est `customer_key` (`kkbox:<msno>`) ; chaque fichier a une ligne unique par couple `customer_key, prediction_at`. Tous les instants sont en UTC, avec fuseau.

## Labels `kkbox_churn_label_v1`

Produits par `models/churn/labels.py` à partir des transactions T02 (`msno`, `transaction_date`, `membership_expire_date`, `is_cancel`). La cible publiée `train_v2` (`is_churn`) sert uniquement de contrôle (`agreement_with_train`), jamais d’entrée.

| Colonne | Type et sens |
| --- | --- |
| `customer_key` | Chaîne, `kkbox:<msno>` |
| `prediction_at` | Timestamp UTC, veille de l’expiration ciblée (`expires_at - 1 jour`) |
| `expires_at` | Timestamp UTC, expiration ciblée |
| `label_known_at` | Timestamp UTC, `expires_at + 30 jours` ; nul si le suivi ne couvre pas la fenêtre |
| `is_churn` | Entier 0/1 ; nul si le suivi ne couvre pas la fenêtre |

**Règle KKBox.** Un membre est churner s’il n’a pas de nouvel abonnement valide dans les 30 jours après l’expiration de son abonnement courant.

1. Seules les transactions non annulées (`is_cancel = 0`) comptent.
2. **Cohorte.** L’expiration ciblée est la dernière `membership_expire_date` des transactions datées au plus tard à `prediction_at`. Le membre n’entre dans la cohorte d’un mois cible que si cette expiration tombe dans ce mois. Un renouvellement anticipé, daté avant `prediction_at`, repousse l’expiration connue : le membre sort de la cohorte du mois. Si plusieurs expirations du mois remplissent la condition, la plus lointaine est retenue.
3. **Renouvellement.** Transaction non annulée, datée après `prediction_at` et au plus tard à `expires_at + 30 jours`, avec une expiration plus lointaine que `expires_at`. Une transaction datée du jour même de l’expiration compte.
4. `is_churn = 1` sans renouvellement, 0 sinon.

| Cas (expiration le 31/03) | Label |
| --- | --- |
| Renouvellement daté du 31/03 | 0 |
| Renouvellement anticipé le 15/03 jusqu’au 30/04 | absent de la cohorte de mars |
| Renouvellement le 10/04 | 0 |
| Aucun renouvellement, ou renouvellement après le 30/04 | 1 |

**Date de connaissance.** Un label n’est connu que si les transactions observées couvrent `expires_at + 30 jours` (`--coverage-through`, par défaut la dernière date de transaction). Sinon `label_known_at` et `is_churn` restent nuls et la ligne est comptée dans `label_unknown_incomplete_follow_up` : jamais de valeur fabriquée.

## Contexte de scoring `kkbox_churn_context_v1`

Fourni par l’appelant pour chaque demande scorée : exactement `customer_key`, `prediction_at`, `expires_at`, avec `expires_at >= prediction_at` et une ligne par demande. Le contexte est joint aux variables par `(customer_key, prediction_at)` : son ordre et ses lignes sans demande n’ont aucun effet.

**Horizon.** `HORIZON_DAYS = 30` : une demande n’est scorée que si l’expiration tombe entre `prediction_at` et `prediction_at + 30 jours` (bornes incluses). `effective_horizon_days = (expires_at - prediction_at)` en jours.

## Partitions et dates de connaissance

Trois dates de transition avec fuseau, `validation_start < test_start < evaluation_at` :

| Partition | `prediction_at` | Label retenu si |
| --- | --- | --- |
| `train` | `< validation_start` | `label_known_at < validation_start` |
| `validation` | `[validation_start, test_start)` | `label_known_at < test_start` |
| `test` | `[test_start, evaluation_at)` | `label_known_at <= evaluation_at` |

Les labels connus trop tard et les demandes sans variable sont exclus et comptés (`exclusions`) ; les demandes sans variable sont ventilées par `unavailable_reason` T10 (`missing_features_by_reason`, `unspecified` sans motif). `model_metadata.json` enregistre le nombre de lignes retenues par `availability_basis` et par partition (`availability_basis_rows`). Chaque partition doit garder les deux classes. Les transformations (imputation, standardisation) sont ajustées sur `train` seulement ; le test final ne change ni le modèle ni le seuil.

## Sortie du scoring

Une ligne par demande de variables.

| Colonne | Sens |
| --- | --- |
| `customer_key`, `prediction_at` | Demande |
| `batch_id`, `feature_version` | Lot Gold et version des variables T10 |
| `observed_through`, `available_at`, `availability_basis`, `unavailable_reason`, `published_at`, `observation_end` | Métadonnées T10 recopiées quand l’extraction les porte |
| `model_version`, `data_origin` | Run MLflow, origine des données (`observed` ou `synthetic`) |
| `horizon_days_after_expiration` | 30 |
| `threshold`, `decision_version`, `decision_fingerprint` | Décision appliquée |
| `expires_at`, `effective_horizon_days` | Contexte joint par clé ; nuls sans contexte |
| `eligibility_reason` | Nul si scoré, sinon motif |
| `probability`, `risk_class` | Probabilité de churn et classe selon le seuil ; nulles si inéligible |
| `shap_<variable>`, `shap_base_log_odds` | TreeSHAP en log-cotes ; nulles si inéligible |

**Motifs `eligibility_reason`**, par ordre de priorité :

| Motif | Condition |
| --- | --- |
| `no_features` | Aucune variable exploitable (le motif T10 reste dans `unavailable_reason`, par exemple `customer_not_in_batch`) |
| `no_expiration_context` | Pas de ligne de contexte pour la demande |
| `expiration_outside_horizon` | `expires_at` hors de `[prediction_at, prediction_at + 30 jours]` |

Une demande inéligible garde des valeurs nulles, jamais un zéro artificiel. Les contributions SHAP locales doivent reconstituer la marge du modèle (tolérance 1e-4), sinon le scoring échoue.

**Mode replay refusé.** Le scoring courant reste en mode `publication` ([contrat T10, rejeu historique](kkbox-feast-v1.md#rejeu-historique)) : une seule ligne avec `availability_basis = replay` fait échouer le scoring (`ValueError`). Le rejeu sert à l’apprentissage et au test sur l’historique.

## Décision `kkbox_churn_decision_v1`

Le seuil est une décision distincte du modèle : pour chaque modèle, le seuil qui maximise F1 sur la validation (le plus élevé à égalité), puis figé. La configuration porte `decision_version`, `threshold` et une empreinte SHA-256 de `{decision_version, model, threshold, horizon_days, objective}`. Elle est enregistrée dans `model_metadata.json` et recopiée sur chaque ligne de score.

## Entraînement T33

`cohorts.py` applique cette règle mois par mois sur l'historique complet. Dates retenues : `validation_start` = 2016-11-30, `test_start` = 2017-01-31, `evaluation_at` = 2017-03-31 (UTC). Un label connu le jour même de `validation_start` est exclu (`label_known_at < validation_start`) et compté. Résultats : [rapport](../../models/churn/reports/kkbox_churn_v1.md).
