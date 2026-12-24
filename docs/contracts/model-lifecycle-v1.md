# Contrat T25 — Cycle de vie des modèles versionnés (MLflow) v1

Statut : **proposé à validation**. Implémentation : `models/lifecycle/` (cœur et CLI),
`app/backend/app/api/routes/model_lifecycle.py` (API d'administration réservée au rôle `admin`).

Le cycle de vie s'appuie sur le **registre MLflow déjà présent** dans la base SQLite de suivi
(`sqlite:///.../tracking.db`, schéma MLflow 3.17.2). Le cœur n'importe pas le paquet `mlflow` :
il lit et écrit les tables standard avec la bibliothèque standard Python, afin que le backend
reste léger et testable hors ligne. La démonstration utilise le vrai client MLflow pour vérifier
les alias.

## 1. Objets et tables MLflow

- `registered_models` : modèle enregistré (`workspace = 'default'`, `name`, `description`,
  `creation_time`, `last_updated_time`).
- `model_versions` : versions numérotées à partir de 1, `status = 'READY'`,
  `source = runs:/{run_id}[/{artifact}]`, `run_id`, `user_id` (acteur), `description`.
- `model_version_tags` : reprise des métadonnées du run (`feature_version`, `label_version`,
  `decision_version`, `source`, `data_origin`) et traces de cycle de vie
  (`lifecycle.champion_by`, `lifecycle.champion_at`, `lifecycle.promoted_from`,
  `lifecycle.rollback_from`).
- `registered_model_aliases` : alias `champion` (version en service) et `previous`
  (version précédente du champion).
- `model_lifecycle_events` : journal complémentaire créé dans la base de suivi lors de la
  première écriture (`event_id`, `registered_model`, `action`, `actor`, `from_version`,
  `to_version`, `feature_version`, `compatible`, `detail`, `created_at`).

Aucune table ne contient de données clients : uniquement des métadonnées, identifiants de runs,
chemins d'artefacts et empreintes.

## 2. Enregistrement d'une version

- `POST /api/v1/admin/models/{model_name}/versions` avec `run_id` (32 caractères hexadécimaux),
  `artifact` facultatif (chemin relatif d'artefact sans `..` ni `//`, 200 caractères maximum) et
  `description` facultative (5 000 caractères maximum).
- Le run doit exister, être `active` et `FINISHED` (`409 run_not_finished` ou `404 run_not_found`).
- Les paramètres du run doivent fournir `feature_version` et `source` non vides
  (`422 incomplete_metadata`).
- Le nom de modèle accepte `[a-z0-9][a-z0-9._-]{1,63}` (`422 invalid_model_name`).
- Rejouer exactement le même couple `run_id` + `artifact` sur le même modèle renvoie la version
  existante (`200`, `created = false`, `replayed = true`) sans nouvelle version ni nouvel
  événement. Une création renvoie `201`, `created = true`.
- Une version supprimée dans MLflow (`current_stage = 'Deleted_Internal'`) est ignorée : absente du
  détail et de `version_count`, `404 version_not_found` en promotion, retour arrière ciblé et
  comparaison. Réenregistrer son run crée une nouvelle version ; le numéro supprimé n'est jamais
  réutilisé.
- La description du modèle enregistré n'est plus modifiée par l'enregistrement d'une version
  ultérieure ; chaque version conserve sa propre description.

## 3. Comparaison et compatibilité des versions

- `GET /api/v1/admin/models/{model_name}/compare?left=1&right=2` renvoie les deux versions
  complètes (métadonnées, tags, paramètres, métriques), la compatibilité et les écarts de
  métriques.
- Les clés de métriques sont alignées entre versions en retirant un préfixe de modèle ou de
  type (`xgboost_`, `reference_logistique_`, etc.) et en normalisant `threshold`.
- **Compatibilité bloquante** pour une promotion ou un retour arrière :
  - même `feature_version` (version des variables), présente des deux côtés ;
  - même `source` de données, présente des deux côtés.
- `label_version` et `decision_version` sont comparées et exposées
  (`label_version_compatible`, `decision_version_compatible`) mais ne bloquent pas seules une
  mise en service.
- Toute incompatibilité renvoie `409 incompatible_features` avec les motifs dans le message.

## 4. Promotion et retour arrière

- `POST /api/v1/admin/models/{model_name}/promote` (`version`, `expected_champion` facultatif,
  `reason` facultatif, 500 caractères maximum) :
  - sans champion courant, la promotion initiale est autorisée et pose `champion = version` ;
  - avec un champion courant, la compatibilité des variables et de la source est exigée ;
  - `champion` passe à la version cible et `previous` reçoit l'ancien champion ;
  - promouvoir la version déjà championne est sans effet (`unchanged = true`, aucun événement) ;
  - `expected_champion` permet un contrôle de concurrence optimiste (`409 expected_champion_mismatch`).
- `POST /api/v1/admin/models/{model_name}/rollback` (`to_version` ou `previous` facultatif,
  `expected_champion` facultatif, `reason` facultatif) :
  - exige un champion courant (`409 champion_missing`) et une cible (`to_version` ou alias
    `previous`, sinon `409 no_previous_version`) ;
  - refuse une cible égale au champion courant (`409 already_champion`) ou incompatible avec
    lui (`409 incompatible_features`) ;
  - `champion` passe à la cible et `previous` reçoit l'ancien champion.
- Chaque promotion ou retour arrière effectif écrit un événement `promote` ou `rollback` dans
  `model_lifecycle_events` et les tags `lifecycle.*` correspondants, dans la même transaction
  SQLite (`BEGIN IMMEDIATE`).

## 5. Audit, rôles et API

Toutes les routes sont préfixées par `/api/v1/admin/models` et exigent le rôle **`admin`**
(`401` sans jeton, `403 forbidden_role` pour `analyst` ou `manager`). L'acteur enregistré est
le sujet du jeton (`actor`). Les réponses d'erreur suivent l'enveloppe
`{"error": {"code", "message"}}` du contrat API.

| Méthode | Chemin | Rôle | Description |
|---|---|---|---|
| GET | `/admin/models` | admin | Liste des modèles enregistrés, nombre de versions et alias |
| GET | `/admin/models/{model_name}` | admin | Modèle, versions, tags, alias |
| POST | `/admin/models/{model_name}/versions` | admin | Enregistre une version depuis un run MLflow terminé |
| GET | `/admin/models/{model_name}/compare` | admin | Compare deux versions (`left`, `right`) |
| POST | `/admin/models/{model_name}/promote` | admin | Promeut une version compatible comme `champion` |
| POST | `/admin/models/{model_name}/rollback` | admin | Retour arrière compatible vers la version précédente ou ciblée |
| GET | `/admin/models/{model_name}/events` | admin | Journal des actions de cycle de vie |

Autres codes d'erreur : `503 mlflow_unavailable` (base absente, non configurée, URI non SQLite
locale ou schéma MLflow incomplet), `422 validation_error` (requête invalide), `422 invalid_actor`
/ `invalid_reason` / `invalid_description` / `invalid_artifact` / `invalid_run_id`.

## 6. Configuration

- Variable d'environnement `MLFLOW_TRACKING_URI`, au format `sqlite:///chemin/vers/tracking.db`
  ou chemin local. Par défaut absente : l'API répond `503 mlflow_unavailable`.
- La base MLflow reste **hors du dépôt Git** (aucun `tracking.db`, artefact de modèle ou donnée
  client n'est versionné). Aucun jeton n'est demandé ni stocké.

## 7. CLI, démonstration et limites

- `python -m models.lifecycle.cli --tracking-uri sqlite:///.../tracking.db models|show|register|compare|promote|rollback|events`.
- `python -m models.lifecycle.demo` copie une base T14 existante vers un dossier de sortie vide
  hors dépôt, crée un run de référence agrégé (sans donnée client), enregistre deux versions
  compatibles, les compare, promeut la version 2 après mise en service de la version 1, revient
  à la version 1 et vérifie les alias avec le client MLflow réel. La base source n'est jamais
  modifiée (empreinte SHA-256 comparée avant/après).
- Limites connues : base MLflow **SQLite locale uniquement** (pas de serveur distant ni de
  PostgreSQL), existence du fichier d'artefact non vérifiée à l'enregistrement (seul le format du
  chemin est contrôlé), pas de suppression/archivage de version par cette API, pas de changement d'étape MLflow
  (`current_stage` reste `None`), pas de déploiement de service de scoring ni de bascule de
  trafic réelle : la mise en service est matérialisée par l'alias `champion`. Une différence de
  `label_version` ou `decision_version` est signalée sans bloquer.
- Voir la [procédure de démo T25](../../app/agents/LIVRABLE_T25.md) et le
  [README du module](../../models/lifecycle/README.md).
