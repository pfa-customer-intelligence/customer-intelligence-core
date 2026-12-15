# T11 — Premier modèle de churn KKBox

Cette version exécute le protocole sur des données de recette synthétiques. Elle compare une régression logistique à XGBoost et conserve les scores, leurs explications et les expériences MLflow hors du dépôt.

## Contrat et partitions

- Entrée variables T10, contrat `kkbox_behavior_v1`, avec la clé source, la date de référence et le lot Gold.
- Entrée labels séparée, Parquet avec `customer_key`, `prediction_at`, `expires_at`, `label_known_at`, `is_churn`. Les dates portent un fuseau. La cible vaut 1 si l’abonnement n’a pas été renouvelé dans les 30 jours suivant l’expiration, selon la définition KKBox. La date de prédiction précède ou coïncide avec l’expiration. Tous les labels attendent la fin de la fenêtre de 30 jours.
- Les dates de transition sont explicites. Les données d’entraînement sont antérieures à la validation, qui est antérieure au test final. Les labels qui ne sont pas connus à temps pour l’étape suivante sont écartés et comptés. Les transformations de la référence sont ajustées sur l’apprentissage. Le seuil de chaque modèle maximise F1 sur la validation, puis reste fixe sur le test.
- Le rapport contient PR-AUC, précision, rappel, prévalence, matrice de confusion et calibration (Brier et valeurs par intervalle). Le score porte la version du modèle, des variables, le lot, l’instant de prédiction, l’horizon et le seuil. Une ligne sans variable exploitable reste sans score.
- TreeSHAP fournit des contributions locales en log-cotes, avec une valeur de base, et des moyennes absolues par variable sur le test. Les contributions décrivent le modèle.

## Exécuter

Avec Python 3.12, depuis la racine. Les dates ci-dessous illustrent uniquement la recette synthétique.

```sh
python -m pip install -r models/churn/requirements.txt
python -m unittest models.churn.test_churn -v
python -m models.churn.train --features ../data/churn/features.parquet --labels ../data/churn/labels.parquet --validation-start 2017-02-15T00:00:00Z --test-start 2017-04-01T00:00:00Z --evaluation-at 2017-05-10T00:00:00Z --data-origin synthetic --code-revision <SHA Git complet> --output-dir ../data/churn/experience-01
python -m models.churn.score --features ../data/churn/features.parquet --model-dir ../data/churn/experience-01 --output ../data/churn/scores-01.parquet
```

La commande d’entraînement écrit le modèle XGBoost, son manifeste, les métriques et une base MLflow SQLite. Le manifeste référence les empreintes des entrées et du modèle. La commande de scoring vérifie l’empreinte avant chargement.

## Recette en attente

Le producteur de labels réels reste à raccorder. La table `gold_kkbox_train` contient `is_churn` mais ne documente ni la date de référence de chaque cohorte, ni la date de connaissance des labels, ni une partition finale hors période. Valider ces éléments avec T02/T08 et disposer de l’historique utile avant de publier des métriques sur KKBox. Le parcours Telco prévu au cahier des charges reste un sujet distinct, avec un export trimestriel dont les variables disponibles avant la cible doivent être vérifiées.
