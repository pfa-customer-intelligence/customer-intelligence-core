# Livrable T25 — Cycle de vie des modèles versionnés (MLflow)

Statut : **livré, à valider**. Le registre MLflow existant est complété par le suivi des versions,
la comparaison, le contrôle de compatibilité des variables et de la source, la promotion
autorisée et le retour arrière, journalisés dans la base de suivi. Aucune donnée client n'est
copiée dans le dépôt.

## Périmètre

- Enregistrement d'une version de modèle depuis un run MLflow terminé (paramètres, métriques,
  tags et chemin d'artefact), idempotent pour un même couple run + artefact.
- Comparaison de deux versions : métadonnées, alignement des métriques, écarts et compatibilité.
- Promotion d'une version en `champion` et retour arrière vers `previous` ou une version ciblée,
  uniquement si les versions sont compatibles : même `feature_version` (variables) et même
  `source` de données. `label_version` et `decision_version` sont comparées et exposées sans
  bloquer seules.
- Contrôle de concurrence optimiste (`expected_champion`), rôles `admin` obligatoires,
  journal d'événements `model_lifecycle_events` et traces `lifecycle.*` dans les tags MLflow.
- Aucune dépendance au paquet `mlflow` pour le backend et le cœur : lecture/écriture directes
  du schéma SQLite MLflow 3.17.2 avec `sqlite3`. `mlflow` n'est requis que pour la démo réelle.

## Fichiers

| Fichier | Rôle |
|---|---|
| `models/lifecycle/registry.py` | Cœur : registre, versions, compatibilité, promotion, retour arrière, événements |
| `models/lifecycle/cli.py` | CLI locale (`models`, `show`, `register`, `compare`, `promote`, `rollback`, `events`) |
| `models/lifecycle/demo.py` | Démonstration sur copie hors dépôt de la base T14, vérifiée avec le client MLflow |
| `models/lifecycle/README.md` | README court de reproduction |
| `models/lifecycle/requirements.txt` | `mlflow==3.17.2` (démonstration uniquement) |
| `app/backend/app/api/routes/model_lifecycle.py` | Routes admin `/api/v1/admin/models` |
| `app/backend/app/core/config.py` | `MLFLOW_TRACKING_URI` (base SQLite locale, hors dépôt) |
| `app/backend/app/main.py` | Routeur cycle de vie enregistré |
| `app/backend/tests/test_t25.py` | 9 tests T25 |
| `app/backend/Dockerfile`, `.dockerignore` | Image backend : `models/segmentation` et `models/lifecycle` ajoutés à `models/offers` |
| `docs/contracts/model-lifecycle-v1.md` | Contrat T25 |
| `docs/contracts/api-v1.md` | Renvoi vers le contrat T25 |

### Endpoints (rôle `admin` requis)

| Méthode | Chemin | Description |
|---|---|---|
| GET | `/api/v1/admin/models` | Modèles enregistrés, versions et alias |
| GET | `/api/v1/admin/models/{model_name}` | Détail du modèle, versions, tags, alias |
| POST | `/api/v1/admin/models/{model_name}/versions` | Enregistre une version (`201`) ou rejoue (`200`) |
| GET | `/api/v1/admin/models/{model_name}/compare?left=1&right=2` | Comparaison et compatibilité |
| POST | `/api/v1/admin/models/{model_name}/promote` | Promotion `champion` |
| POST | `/api/v1/admin/models/{model_name}/rollback` | Retour arrière |
| GET | `/api/v1/admin/models/{model_name}/events` | Journal des actions |

## Démonstration réelle (base T14, copie hors dépôt)

Commande exécutée depuis la racine du dépôt, avec Python Windows disposant de MLflow 3.17.2 :

```powershell
python -m models.lifecycle.demo `
  --source-tracking-db C:\Users\inssa\Documents\t14_amex\experience-01\tracking.db `
  --experience-dir C:\Users\inssa\Documents\t14_amex\experience-01 `
  --output-dir C:\Users\inssa\AppData\Local\Temp\opencode\t25_lifecycle_demo_20261224 `
  --actor demo-admin-t25 --model amex-default
```

Résultats vérifiés dans `demo_result.json`, la base copiée et avec le client MLflow réel :

- base source **non modifiée** : `source_untouched = true`, SHA-256 avant/après
  `d8321e8d49eb6c15399758b246f4e07021766743445eb2233b19cec7423aaa70` ;
- MLflow `3.17.2`, modèle enregistré `amex-default`, versions `1` et `2` au statut `READY` ;
- version 1 : run de référence logistique créé sur la copie (`9614556f75f74c8dbbe383ba7569c686`),
  artefact `reference_logistique.joblib`, métriques agrégées réelles du rapport T14 ;
- version 2 : run XGBoost réel T14 (`97d6ff57618440a98ed5f57606d7b2f5`), artefact `model.ubj` ;
- compatibilité : `feature_version = amex_default_features_v1` de part et d'autre,
  `source = amex`, `label_version = amex_default_label_v1`,
  `decision_version = amex_default_decision_v1`, `compatible = true`, aucun motif bloquant ;
- mise en service initiale : `champion = 1` (aucun champion précédent) ;
- promotion : `champion 1 -> 2`, alias `{champion: 2, previous: 1}` ;
- retour arrière : `champion 2 -> 1`, alias `{champion: 1, previous: 2}` ;
- vérification client MLflow : `champion = 1`, `previous = 2` ;
- 5 événements journalisés : `register 1`, `register 2`, `promote -> 1`, `promote 1 -> 2`,
  `rollback 2 -> 1`, tous avec l'acteur `demo-admin-t25`.

## Corrections après relecture

- **Image Docker** : seul `models/offers` était copié ; `import app.main` échouait sur
  `models.segmentation` (depuis T23), puis sur `models.lifecycle`. Les deux paquets sont ajoutés au
  `Dockerfile` et à `.dockerignore`, sans leurs fichiers `test_*.py`. Un test vérifie que chaque
  paquet `models.*` importé par le backend figure dans ces deux fichiers.
- **Versions supprimées dans MLflow** : MLflow garde la ligne avec
  `current_stage = 'Deleted_Internal'`. Ces versions sont désormais absentes du détail et du
  compteur ; promotion, retour arrière ciblé et comparaison répondent `404 version_not_found`.
  Réenregistrer le même run crée une nouvelle version, dont le numéro n'est jamais réutilisé.

## Vérifications

- `tests/test_t25.py` (WSL Ubuntu, Python 3.12) : **9 passed**. Les 3 tests ajoutés échouent sur
  l'ancien code.
  Couvre : enregistrement/idempotence/métadonnées/refus des runs non terminés ou incomplets,
  comparaison et alignement des métriques, compatibilité et incompatibilité `feature_version`
  et `source`, rôles `admin`/`analyst`/`manager` et configuration absente (`503`), promotion,
  retour arrière, refus des versions incompatibles, `expected_champion`, `already_champion`,
  `no_previous_version`, absence de fuite de contenu dans l'audit, résolution d'URI SQLite.
- Suite backend complète (WSL Ubuntu, PostgreSQL 16.4 jetable, `TEST_APP_DATABASE_URL`) :
  **366 passed, 3 skipped** (test Copilot PostgreSQL sans
  `TEST_COPILOT_ADMIN_URL`, 2 tests Ollama sans `RUN_OLLAMA=1`).
- Image Docker construite depuis la racine : `python -c "import app.main"` réussit dans l'image,
  qui ne contient aucun fichier `test_*.py`. Image de test supprimée ensuite.
- Client MLflow 3.17.2 réel, base temporaire hors dépôt : après `delete_model_version` sur la
  version 2, l'ancien code la listait et la promouvait ; le code corrigé renvoie `404` pour la
  promotion, le retour arrière et la comparaison. Le réenregistrement du run donne la version 3,
  promue puis relue par le client via l'alias `champion`.
- CLI vérifiée sur la copie de démonstration : `models` et `show --model amex-default`
  renvoient le modèle, les versions et les alias `champion: 1`, `previous: 2`.

```bash
cd app/backend
python -m pytest -q tests/test_t25.py
python -m pytest -q
cd ../..
python -m models.lifecycle.demo --source-tracking-db ../t14_amex/experience-01/tracking.db \
  --experience-dir ../t14_amex/experience-01 --output-dir ../t25_lifecycle_demo --actor demo-admin-t25
```

## Limites

- Base MLflow **SQLite locale uniquement** : pas de serveur MLflow distant ni de backend
  PostgreSQL. Une URI non SQLite renvoie `503 mlflow_unavailable`.
- L'existence du fichier d'artefact n'est **pas vérifiée à l'enregistrement** : seul le format du
  chemin est contrôlé, une version peut donc pointer vers un artefact absent.
- Pas de suppression/archivage de version par T25 (une suppression faite avec MLflow est prise en compte) ni de changement d'étape MLflow (`current_stage`
  reste `None`). La mise en service est matérialisée par l'alias `champion` ; aucun service de
  scoring ni bascule de trafic réelle n'est déployé.
- Une différence de `label_version` ou `decision_version` est signalée dans la comparaison
  sans bloquer la promotion ou le retour arrière (seules les variables et la source bloquent).
- La démonstration crée un run de référence agrégé (sans donnée client) pour la version 1 et
  exige le paquet `mlflow` côté Python de démonstration ; le cœur et l'API n'en dépendent pas.
- Aucune interface graphique T25 : le cycle de vie est exposé par l'API admin et la CLI.
