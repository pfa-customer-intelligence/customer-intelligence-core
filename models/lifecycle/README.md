# T25 — Cycle de vie des modèles versionnés (MLflow)

Registre MLflow SQLite existant, comparaison de versions, contrôle de compatibilité des
variables et de la source, promotion autorisée (`champion`) et retour arrière (`previous`),
journalisés dans la base de suivi. Contrat :
[Cycle de vie des modèles v1](../../docs/contracts/model-lifecycle-v1.md).

## Fichiers

| Fichier | Rôle |
|---|---|
| `models/lifecycle/registry.py` | Cœur stdlib (sqlite3) : lecture/écriture du registre MLflow, compatibilité, promotion, retour arrière, événements |
| `models/lifecycle/cli.py` | CLI locale (`models`, `show`, `register`, `compare`, `promote`, `rollback`, `events`) |
| `models/lifecycle/demo.py` | Démonstration réelle sur copie de `tracking.db` T14 (hors dépôt), vérifiée avec le client MLflow |
| `models/lifecycle/requirements.txt` | `mlflow==3.17.2` pour la seule démonstration (le backend n'en a pas besoin) |
| `app/backend/app/api/routes/model_lifecycle.py` | Routes admin `/api/v1/admin/models` |
| `app/backend/app/core/config.py` | `MLFLOW_TRACKING_URI` (base SQLite locale, hors dépôt) |
| `app/backend/tests/test_t25.py` | 6 tests : versionnement, compatibilité, rôles, promotion, retour arrière, refus |

## Tests

```bash
cd app/backend
python -m pytest -q tests/test_t25.py      # 6 passed
python -m pytest -q                        # suite backend complète
```

Sous WSL Ubuntu avec le venv `~/.venvs/ci` (voir le livrable T25 pour le détail des résultats) :

```bash
wsl -d Ubuntu -- bash -lc "cd /mnt/c/.../app/backend && ~/.venvs/ci/bin/python -m pytest -q -p no:cacheprovider --basetemp=/tmp/pytest-t25 tests/test_t25.py"
```

## Démonstration (hors dépôt, sans modifier la base T14)

Prérequis : paquet `mlflow` installé côté Python Windows (déjà présent pour T14), dossier de
sortie **nouveau ou vide** et **hors du dépôt**. Exemple depuis la racine du dépôt :

```bash
python -m models.lifecycle.demo ^
  --source-tracking-db ..\t14_amex\experience-01\tracking.db ^
  --experience-dir ..\t14_amex\experience-01 ^
  --output-dir ..\t25_lifecycle_demo ^
  --actor demo-admin-t25 --model amex-default
```

La démo copie `tracking.db`, crée un run de référence agrégé (sans données clients), enregistre
les versions 1 (référence logistique T14) et 2 (run XGBoost T14 `97d6ff57…`), compare leurs
métriques, met en service la v1, promeut la v2, revient à la v1, puis vérifie les alias
`champion`/`previous` avec le client MLflow réel. Le résultat est écrit dans
`<output-dir>/demo_result.json` et la base copiée reste dans `<output-dir>/tracking.db`.

## CLI

```bash
python -m models.lifecycle.cli --tracking-uri sqlite:///chemin/tracking.db models
python -m models.lifecycle.cli --tracking-uri sqlite:///chemin/tracking.db compare --model amex-default --left 1 --right 2
python -m models.lifecycle.cli --tracking-uri sqlite:///chemin/tracking.db promote --model amex-default --version 2 --actor admin --expected-champion 1
python -m models.lifecycle.cli --tracking-uri sqlite:///chemin/tracking.db rollback --model amex-default --actor admin --expected-champion 2
```

## Limites

- SQLite local uniquement, pas de serveur MLflow distant ni PostgreSQL.
- Pas de suppression/archivage de version, pas de changement d'étape (`current_stage` reste
  `None`), pas de bascule de trafic réelle : l'alias `champion` matérialise la mise en service.
- La démonstration exige le paquet `mlflow` ; l'API et le cœur n'en dépendent pas.
