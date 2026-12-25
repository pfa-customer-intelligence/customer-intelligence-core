"""Verification en lecture seule d'une version de modele dans le registre T25.

Le registre MLflow SQLite (``models/lifecycle/registry.py``) est interroge
uniquement par ses operations de lecture (``list_models``, ``get_model``).
Aucune ecriture, aucun evenement de cycle de vie et aucune promotion ne sont
declenches par la surveillance T26.

La version attendue est designee par ``model_version`` (identifiant de run
MLflow, ``run_id``) et eventuellement par ``--registry-model``. La source, la
version des variables et l'origine des donnees sont controlees contre le lot
surveille ; un ecart bloque l'execution avec un code d'erreur explicite.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .errors import MonitoringEngineError, MonitoringInputError


def disabled_registry() -> dict[str, Any]:
    """Bloc deterministe lorsque l'option ``--registry-uri`` n'est pas fournie."""
    return {
        "enabled": False,
        "status": "non_configure",
        "reason": "registre_non_fourni",
        "backend": "mlflow_sqlite",
        "tracking_file": None,
        "resolution": None,
        "model": None,
        "compatibility": None,
    }


def _import_lifecycle():
    try:
        from models.lifecycle import (  # type: ignore
            LifecycleError,
            ModelRegistry,
            resolve_sqlite_tracking_uri,
        )
    except Exception as exc:  # pragma: no cover - module du depot toujours present
        raise MonitoringEngineError(
            "registre_indisponible",
            "Le module de registre T25 (models.lifecycle) est indisponible.",
            details={"error": type(exc).__name__},
        ) from exc
    return LifecycleError, ModelRegistry, resolve_sqlite_tracking_uri


def _registry_input_error(code: str, message: str, **details: Any) -> MonitoringInputError:
    return MonitoringInputError(code, message, details=details or None)


def _resolve_candidates(
    registry: Any,
    *,
    model_version: str,
    registry_model: str | None,
    life_cycle_error: type[Exception],
) -> tuple[str, dict[str, Any]]:
    """Retourne le couple unique (nom de modele, version) dont le run correspond."""
    if registry_model is not None:
        requested = str(registry_model).strip()
        if not requested:
            raise _registry_input_error(
                "registre_invalide",
                "Le nom de modele du registre (--registry-model) est vide.",
                reason="nom_modele_vide",
            )
        try:
            detail = registry.get_model(requested)
        except life_cycle_error as exc:
            if getattr(exc, "code", None) == "model_not_found":
                raise _registry_input_error(
                    "modele_absent_registre",
                    f"Modele {requested!r} absent du registre T25.",
                    model_name=requested,
                    model_version=model_version,
                ) from exc
            if getattr(exc, "code", None) == "invalid_model_name":
                raise _registry_input_error(
                    "registre_invalide",
                    "Nom de modele invalide pour le registre T25.",
                    reason="nom_modele_invalide",
                ) from exc
            raise _registry_input_error(
                "registre_indisponible",
                "Lecture du registre T25 impossible.",
                reason=str(getattr(exc, "code", "mlflow_unavailable")),
            ) from exc
        candidates = [
            (detail["name"], version, detail.get("aliases") or {})
            for version in detail.get("versions", [])
            if str(version.get("run_id") or "") == model_version
        ]
        if not candidates:
            raise _registry_input_error(
                "modele_absent_registre",
                f"Aucune version du modele {requested!r} n'utilise le run {model_version!r}.",
                model_name=requested,
                model_version=model_version,
            )
    else:
        try:
            listing = registry.list_models()
        except life_cycle_error as exc:
            raise _registry_input_error(
                "registre_indisponible",
                "Lecture du registre T25 impossible.",
                reason=str(getattr(exc, "code", "mlflow_unavailable")),
            ) from exc
        candidates = []
        models = listing.get("items", []) if isinstance(listing, dict) else []
        for item in models:
            name = item.get("name")
            if not name:
                continue
            try:
                detail = registry.get_model(name)
            except life_cycle_error as exc:
                raise _registry_input_error(
                    "registre_indisponible",
                    "Lecture du registre T25 impossible.",
                    reason=str(getattr(exc, "code", "mlflow_unavailable")),
                ) from exc
            for version in detail.get("versions", []):
                if str(version.get("run_id") or "") == model_version:
                    candidates.append((name, version, detail.get("aliases") or {}))
        if not candidates:
            raise _registry_input_error(
                "modele_absent_registre",
                f"Aucune version enregistree du registre T25 ne correspond au run {model_version!r}.",
                model_version=model_version,
                models_checked=len(models),
            )
    if len(candidates) > 1:
        if registry_model is not None:
            hint = "enregistrer un run distinct par version"
        else:
            hint = "preciser --registry-model ou enregistrer un run distinct par version"
        raise _registry_input_error(
            "registre_ambigu",
            f"Plusieurs versions du registre T25 correspondent au run {model_version!r} : "
            f"un run MLflow doit designer une seule version ({hint}).",
            model_version=model_version,
            candidates=[
                {"model_name": name, "version": int(version["version"])}
                for name, version, _aliases in candidates
            ],
        )
    name, version, aliases = candidates[0]
    return str(name), {"version": version, "aliases": dict(aliases)}


def verify_registry_model(
    *,
    registry_uri: str | Path | None,
    registry_model: str | None,
    model_version: str,
    source: str,
    feature_version: str,
    data_origin: str,
    decision_version: str | None,
) -> dict[str, Any]:
    """Verifie la version enregistree T25 sans jamais ecrire dans le registre.

    Sans ``registry_uri``, retourne le bloc ``non_configure``. Avec une URI,
    resout la version par ``run_id == model_version`` (et ``--registry-model``
    optionnel), controle source, ``feature_version`` et origine des donnees,
    puis retourne un resume deterministe sans horodatage.
    """
    if registry_uri is None:
        return disabled_registry()

    raw_uri = str(registry_uri).strip()
    if not raw_uri:
        raise _registry_input_error(
            "registre_invalide",
            "L'URI du registre T25 (--registry-uri) est vide.",
            reason="uri_vide",
        )
    LifecycleError, ModelRegistry, resolve_sqlite_tracking_uri = _import_lifecycle()
    try:
        db_path = Path(resolve_sqlite_tracking_uri(raw_uri))
    except LifecycleError as exc:
        raise _registry_input_error(
            "registre_invalide",
            "URI de registre T25 invalide : seules les bases MLflow SQLite locales sont acceptees.",
            reason=str(exc.code),
        ) from exc
    if not db_path.is_file():
        raise _registry_input_error(
            "registre_indisponible",
            f"Base SQLite du registre T25 introuvable : {db_path.name}.",
            reason="fichier_absent",
        )
    registry = ModelRegistry(db_path=db_path)
    model_name, selected = _resolve_candidates(
        registry,
        model_version=model_version,
        registry_model=registry_model,
        life_cycle_error=LifecycleError,
    )
    version = selected["version"]
    aliases = selected["aliases"]
    version_number = int(version["version"])
    registry_source = version.get("data_source")
    registry_feature_version = version.get("feature_version")
    registry_data_origin = version.get("data_origin")
    registry_decision_version = version.get("decision_version")
    registry_label_version = version.get("label_version")

    blocking_reasons: list[str] = []
    source_compatible = bool(registry_source and registry_source == source)
    if not registry_source:
        blocking_reasons.append("source absente de la version enregistree")
    elif registry_source != source:
        blocking_reasons.append(
            f"source incompatible : registre={registry_source!r}, lot={source!r}"
        )
    feature_compatible = bool(
        registry_feature_version and registry_feature_version == feature_version
    )
    if not registry_feature_version:
        blocking_reasons.append("feature_version absente de la version enregistree")
    elif registry_feature_version != feature_version:
        blocking_reasons.append(
            "feature_version incompatible : "
            f"registre={registry_feature_version!r}, lot={feature_version!r}"
        )
    warnings: list[str] = []
    if not registry_data_origin:
        data_origin_compatible: bool | None = None
        warnings.append("data_origin non declaree dans la version enregistree")
    else:
        data_origin_compatible = bool(registry_data_origin == data_origin)
        if not data_origin_compatible:
            blocking_reasons.append(
                "data_origin incompatible : "
                f"registre={registry_data_origin!r}, lot={data_origin!r}"
            )

    decision_compatible: bool | None
    if not registry_decision_version or not decision_version:
        decision_compatible = None
        if registry_decision_version and not decision_version:
            warnings.append("decision_version absente du lot surveille")
    else:
        decision_compatible = bool(registry_decision_version == decision_version)
        if not decision_compatible:
            warnings.append(
                "decision_version divergente entre le registre et le lot "
                f"(registre={registry_decision_version!r}, lot={decision_version!r})"
            )

    if blocking_reasons:
        raise _registry_input_error(
            "registre_incompatible",
            "La version enregistree T25 est incompatible avec le lot surveille : "
            + " ; ".join(blocking_reasons)
            + ".",
            model_name=model_name,
            version=version_number,
            run_id=model_version,
            blocking_reasons=blocking_reasons,
            expected={
                "source": source,
                "feature_version": feature_version,
                "data_origin": data_origin,
            },
            registry={
                "data_source": registry_source,
                "feature_version": registry_feature_version,
                "data_origin": registry_data_origin,
            },
        )

    champion_version = aliases.get("champion")
    return {
        "enabled": True,
        "status": "verifie",
        "reason": None,
        "backend": "mlflow_sqlite",
        "tracking_file": db_path.name,
        "resolution": "run_id_egal_model_version",
        "model": {
            "name": model_name,
            "version": version_number,
            "run_id": str(version.get("run_id") or model_version),
            "artifact_source": version.get("artifact_source"),
            "lifecycle_status": version.get("status"),
            "aliases": {str(key): int(value) for key, value in sorted(aliases.items())},
            "is_champion": champion_version == version_number,
            "champion_version": int(champion_version) if champion_version is not None else None,
            "data_source": registry_source,
            "feature_version": registry_feature_version,
            "label_version": registry_label_version,
            "decision_version": registry_decision_version,
            "data_origin": registry_data_origin,
        },
        "compatibility": {
            "compatible": True,
            "source_compatible": source_compatible,
            "feature_version_compatible": feature_compatible,
            "data_origin_compatible": data_origin_compatible,
            "decision_version_compatible": decision_compatible,
            "blocking_reasons": [],
            "warnings": warnings,
        },
    }
