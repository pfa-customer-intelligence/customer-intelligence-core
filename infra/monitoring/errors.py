"""Erreurs techniques de la surveillance T26.

Une erreur technique (entree invalide, incompatibilite de population, fichier
illisible, moteur Evidently indisponible) produit un statut ``invalide`` et un
code de sortie 2, distinct d'une execution reussie avec alerte metier
(statut ``alerte``, code 1).
"""

from __future__ import annotations

from typing import Any


class MonitoringInputError(Exception):
    """Entree invalide ou population incompatible (erreur technique, code 2)."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


class MonitoringEngineError(Exception):
    """Echec du moteur de calcul (EvidentlyAI) ou de l'ecriture des sorties."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload
