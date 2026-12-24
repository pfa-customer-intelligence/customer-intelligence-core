"""Cycle de vie des modèles versionnés dans MLflow (T25).

Le module lit et écrit la base SQLite de suivi MLflow 3.17.2 existante
(expériences, runs, paramètres, métriques et registre de modèles). Il n'exige
pas le paquet ``mlflow`` : seules les bibliothèques standard sont utilisées,
afin que l'API d'administration reste légère et testable hors ligne.

Les alias MLflow ``champion`` et ``previous`` portent l'état de mise en service.
Un journal complémentaire (``model_lifecycle_events``) conserve les actions.
"""

from .registry import (
    ALIAS_CHAMPION,
    ALIAS_PREVIOUS,
    LifecycleError,
    ModelRegistry,
    resolve_sqlite_tracking_uri,
)

__all__ = [
    "ALIAS_CHAMPION",
    "ALIAS_PREVIOUS",
    "LifecycleError",
    "ModelRegistry",
    "resolve_sqlite_tracking_uri",
]
