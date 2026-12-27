"""Surveillance des donnees et des modeles avec EvidentlyAI (T26).

Le module est volontairement isole du backend : il ne depend ni de FastAPI,
ni de DuckDB, ni de MLflow. Les rapports et resumes sont ecrits hors du depot.
"""

from .config import RULES, RULES_FINGERPRINT, RULE_VERSION

__all__ = ["RULES", "RULES_FINGERPRINT", "RULE_VERSION"]
__version__ = "1.0.0"
