"""Registre et cycle de vie des modèles MLflow sur base SQLite.

Le format ciblé est celui produit par MLflow 3.17.2 (``sqlite:///.../tracking.db``) :
tables standard ``runs``, ``params``, ``latest_metrics``, ``tags``,
``registered_models``, ``model_versions``, ``model_version_tags`` et
``registered_model_aliases``. Les opérations d'écriture sont transactionnelles.

Règles de compatibilité pour une promotion ou un retour arrière :
- même version de variables (``feature_version``) ;
- même source de données (``source``), lorsqu'elle est renseignée dans les deux
  versions (elle est obligatoire à l'enregistrement) ;
- les versions de label et de décision sont comparées et exposées, sans bloquer
  à elles seules une mise en service.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

ALIAS_CHAMPION = "champion"
ALIAS_PREVIOUS = "previous"
WORKSPACE = "default"

MODEL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
ARTIFACT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")

REQUIRED_TABLES = {
    "experiments",
    "runs",
    "params",
    "latest_metrics",
    "tags",
    "registered_models",
    "model_versions",
    "model_version_tags",
    "registered_model_aliases",
}
EVENTS_TABLE = "model_lifecycle_events"
#: MLflow conserve les versions supprimées avec cette étape ; elles sont ignorées ici.
DELETED_STAGE = "Deleted_Internal"
NOT_DELETED = f"coalesce(current_stage, 'None') <> '{DELETED_STAGE}'"


class LifecycleError(Exception):
    """Erreur métier du cycle de vie, traduite en erreur API par le backend."""

    def __init__(self, code: str, message: str, *, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def resolve_sqlite_tracking_uri(uri: str | Path) -> Path:
    """Convertit ``sqlite:///chemin`` ou un chemin de fichier en ``Path``."""
    raw = str(uri).strip()
    if not raw:
        raise LifecycleError(
            "mlflow_unavailable",
            "Aucune base MLflow SQLite n'est configurée.",
            status_code=503,
        )
    if raw.startswith("sqlite:///"):
        raw = raw[len("sqlite:///") :]
        # Chemin Windows éventuellement préfixé par un slash : /C:/...
        if len(raw) >= 4 and raw[0] == "/" and raw[2] == ":":
            raw = raw[1:]
    elif raw.startswith("sqlite://") or "://" in raw:
        raise LifecycleError(
            "mlflow_unavailable",
            "Seules les bases MLflow SQLite locales sont prises en charge.",
            status_code=503,
        )
    return Path(unquote(raw))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _ms_to_iso(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return (
            datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    except (TypeError, ValueError, OSError):
        return None


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_metric_key(key: str) -> str:
    """Retire un préfixe de modèle pour aligner les métriques entre versions."""
    match = re.search(r"(?:^|_)(validation|test)_(.+)$", key)
    if match:
        return f"{match.group(1)}_{match.group(2)}"
    if key == "threshold" or key.endswith("_threshold"):
        return "threshold"
    return key


def _event_payload(row: sqlite3.Row) -> dict[str, Any]:
    try:
        detail = json.loads(row["detail"]) if row["detail"] else {}
    except (TypeError, ValueError):
        detail = {}
    return {
        "event_id": row["event_id"],
        "registered_model": row["registered_model"],
        "action": row["action"],
        "actor": row["actor"],
        "from_version": row["from_version"],
        "to_version": row["to_version"],
        "feature_version": row["feature_version"],
        "compatible": None if row["compatible"] is None else bool(row["compatible"]),
        "detail": detail,
        "created_at": row["created_at"],
    }


class ModelRegistry:
    """Accès au registre MLflow SQLite et au journal de cycle de vie."""

    def __init__(self, tracking_uri: str | Path | None = None, *, db_path: str | Path | None = None):
        raw = db_path if db_path is not None else tracking_uri
        self.db_path = resolve_sqlite_tracking_uri(raw) if raw is not None else None

    # ------------------------------------------------------------------ SQLite
    def _require_path(self) -> Path:
        if self.db_path is None:
            raise LifecycleError(
                "mlflow_unavailable",
                "Aucune base MLflow SQLite n'est configurée.",
                status_code=503,
            )
        try:
            if not self.db_path.is_file():
                raise LifecycleError(
                    "mlflow_unavailable",
                    "Base MLflow SQLite introuvable.",
                    status_code=503,
                )
        except OSError as exc:
            raise LifecycleError(
                "mlflow_unavailable",
                "Base MLflow SQLite inaccessible.",
                status_code=503,
            ) from exc
        return self.db_path

    def _open(self) -> sqlite3.Connection:
        path = self._require_path()
        try:
            conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            raise LifecycleError(
                "mlflow_unavailable",
                "Base MLflow SQLite inaccessible.",
                status_code=503,
            ) from exc
        try:
            self._check_schema(conn)
        except Exception:
            conn.close()
            raise
        return conn

    @staticmethod
    def _check_schema(conn: sqlite3.Connection) -> None:
        try:
            present = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        except sqlite3.Error as exc:
            raise LifecycleError(
                "mlflow_unavailable",
                "Base MLflow SQLite illisible.",
                status_code=503,
            ) from exc
        missing = sorted(REQUIRED_TABLES - present)
        if missing:
            raise LifecycleError(
                "mlflow_unavailable",
                "Schéma MLflow incomplet : " + ", ".join(missing) + ".",
                status_code=503,
            )

    @contextmanager
    def _read(self):
        conn = self._open()
        try:
            yield conn
        except sqlite3.Error as exc:
            raise LifecycleError(
                "mlflow_unavailable",
                "Lecture de la base MLflow impossible.",
                status_code=503,
            ) from exc
        finally:
            conn.close()

    @contextmanager
    def _write(self):
        conn = self._open()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._ensure_events_table(conn)
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        except LifecycleError:
            raise
        except sqlite3.Error as exc:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise LifecycleError(
                "mlflow_unavailable",
                "Écriture dans la base MLflow impossible.",
                status_code=503,
            ) from exc
        finally:
            conn.close()

    @staticmethod
    def _ensure_events_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            f"""CREATE TABLE IF NOT EXISTS {EVENTS_TABLE} (
                event_id varchar PRIMARY KEY,
                registered_model varchar NOT NULL,
                action varchar NOT NULL,
                actor varchar NOT NULL,
                from_version integer,
                to_version integer,
                feature_version varchar,
                compatible boolean,
                detail varchar NOT NULL,
                created_at varchar NOT NULL
            )"""
        )

    # ------------------------------------------------------------------ lectures
    @staticmethod
    def _run_params(conn: sqlite3.Connection, run_id: str) -> dict[str, str]:
        return {
            row["key"]: row["value"]
            for row in conn.execute("SELECT key, value FROM params WHERE run_uuid=?", (run_id,))
        }

    @staticmethod
    def _run_tags(conn: sqlite3.Connection, run_id: str) -> dict[str, str]:
        return {
            row["key"]: row["value"]
            for row in conn.execute("SELECT key, value FROM tags WHERE run_uuid=?", (run_id,))
        }

    @staticmethod
    def _run_metrics(conn: sqlite3.Connection, run_id: str) -> dict[str, float]:
        return {
            row["key"]: float(row["value"])
            for row in conn.execute(
                "SELECT key, value FROM latest_metrics WHERE run_uuid=? AND is_nan=0", (run_id,)
            )
        }

    @staticmethod
    def _version_tags(conn: sqlite3.Connection, name: str, version: int) -> dict[str, str]:
        return {
            row["key"]: row["value"]
            for row in conn.execute(
                "SELECT key, value FROM model_version_tags "
                "WHERE workspace=? AND name=? AND version=?",
                (WORKSPACE, name, version),
            )
        }

    @staticmethod
    def _aliases(conn: sqlite3.Connection, name: str) -> dict[str, int]:
        return {
            row["alias"]: int(row["version"])
            for row in conn.execute(
                "SELECT alias, version FROM registered_model_aliases "
                "WHERE workspace=? AND name=? ORDER BY alias",
                (WORKSPACE, name),
            )
        }

    @staticmethod
    def _require_model(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM registered_models WHERE workspace=? AND name=?",
            (WORKSPACE, name),
        ).fetchone()
        if row is None:
            raise LifecycleError("model_not_found", "Modèle enregistré introuvable.", status_code=404)
        return row

    @staticmethod
    def _version_row(conn: sqlite3.Connection, name: str, version: int) -> sqlite3.Row:
        row = conn.execute(
            f"SELECT * FROM model_versions WHERE workspace=? AND name=? AND version=? AND {NOT_DELETED}",
            (WORKSPACE, name, version),
        ).fetchone()
        if row is None:
            raise LifecycleError("version_not_found", "Version de modèle introuvable.", status_code=404)
        return row

    def _version_record(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        tags = self._version_tags(conn, row["name"], int(row["version"]))
        params = self._run_params(conn, row["run_id"]) if row["run_id"] else {}
        metrics = self._run_metrics(conn, row["run_id"]) if row["run_id"] else {}
        return {
            "version": int(row["version"]),
            "run_id": row["run_id"],
            "artifact_source": row["source"],
            "status": row["status"],
            "description": row["description"],
            "created_at": _ms_to_iso(row["creation_time"]),
            "updated_at": _ms_to_iso(row["last_updated_time"]),
            "registered_by": row["user_id"],
            "feature_version": tags.get("feature_version") or params.get("feature_version"),
            "label_version": tags.get("label_version") or params.get("label_version"),
            "decision_version": tags.get("decision_version") or params.get("decision_version"),
            "data_source": tags.get("source") or params.get("source"),
            "data_origin": tags.get("data_origin") or params.get("data_origin"),
            "tags": tags,
            "params": params,
            "metrics": metrics,
        }

    @staticmethod
    def _version_summary(record: dict[str, Any]) -> dict[str, Any]:
        return {
            key: record[key]
            for key in (
                "version",
                "run_id",
                "artifact_source",
                "status",
                "description",
                "created_at",
                "updated_at",
                "registered_by",
                "feature_version",
                "label_version",
                "decision_version",
                "data_source",
                "data_origin",
                "tags",
            )
        }

    @staticmethod
    def _compatibility(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
        reasons: list[str] = []
        feature_match = bool(
            left.get("feature_version")
            and right.get("feature_version")
            and left["feature_version"] == right["feature_version"]
        )
        source_match = bool(
            left.get("data_source")
            and right.get("data_source")
            and left["data_source"] == right["data_source"]
        )
        if not left.get("feature_version") or not right.get("feature_version"):
            reasons.append("feature_version absente sur au moins une version")
        elif left["feature_version"] != right["feature_version"]:
            reasons.append(
                "feature_version incompatibles : "
                f"{left['feature_version']} != {right['feature_version']}"
            )
        if not left.get("data_source") or not right.get("data_source"):
            reasons.append("source de données absente sur au moins une version")
        elif left["data_source"] != right["data_source"]:
            reasons.append(
                f"source de données incompatibles : {left['data_source']} != {right['data_source']}"
            )
        return {
            "compatible": not reasons,
            "blocking_reasons": reasons,
            "feature_version_compatible": feature_match,
            "source_compatible": source_match,
            "label_version_compatible": bool(
                left.get("label_version")
                and left.get("label_version") == right.get("label_version")
            ),
            "decision_version_compatible": bool(
                left.get("decision_version")
                and left.get("decision_version") == right.get("decision_version")
            ),
            "left_feature_version": left.get("feature_version"),
            "right_feature_version": right.get("feature_version"),
        }

    @staticmethod
    def _metric_deltas(
        left_metrics: dict[str, float], right_metrics: dict[str, float]
    ) -> dict[str, dict[str, Any]]:
        left_norm: dict[str, tuple[str, float]] = {}
        for key, value in left_metrics.items():
            left_norm.setdefault(_normalize_metric_key(key), (key, value))
        right_norm: dict[str, tuple[str, float]] = {}
        for key, value in right_metrics.items():
            right_norm.setdefault(_normalize_metric_key(key), (key, value))
        deltas: dict[str, dict[str, Any]] = {}
        for normalized in sorted(set(left_norm) & set(right_norm)):
            left_key, left_value = left_norm[normalized]
            right_key, right_value = right_norm[normalized]
            deltas[normalized] = {
                "left_metric": left_key,
                "right_metric": right_key,
                "left": left_value,
                "right": right_value,
                "delta": right_value - left_value,
            }
        return deltas

    # ------------------------------------------------------------------ validation
    @staticmethod
    def _validate_actor(actor: str) -> str:
        value = _clean_text(actor)
        if not value or len(value) > 200:
            raise LifecycleError("invalid_actor", "Acteur obligatoire (200 caractères maximum).", status_code=422)
        return value

    @staticmethod
    def _validate_model_name(name: str) -> str:
        value = _clean_text(name) or ""
        if not MODEL_NAME_RE.fullmatch(value):
            raise LifecycleError(
                "invalid_model_name",
                "Nom de modèle invalide (minuscules, chiffres, '.', '_' ou '-', 2 à 64 caractères).",
                status_code=422,
            )
        return value

    @staticmethod
    def _validate_run_id(run_id: str) -> str:
        value = _clean_text(run_id) or ""
        if not RUN_ID_RE.fullmatch(value):
            raise LifecycleError(
                "invalid_run_id", "Identifiant de run MLflow invalide.", status_code=422
            )
        return value

    @staticmethod
    def _validate_artifact(artifact: str | None) -> str | None:
        value = _clean_text(artifact)
        if value is None:
            return None
        if not ARTIFACT_RE.fullmatch(value) or ".." in value.split("/") or "//" in value:
            raise LifecycleError(
                "invalid_artifact", "Chemin d'artefact invalide.", status_code=422
            )
        return value

    # ------------------------------------------------------------------ écritures internes
    @staticmethod
    def _set_tag(conn: sqlite3.Connection, name: str, version: int, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO model_version_tags (key, value, name, version, workspace) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(workspace, key, name, version) DO UPDATE SET value=excluded.value",
            (key, str(value), name, version, WORKSPACE),
        )

    @staticmethod
    def _set_alias(conn: sqlite3.Connection, name: str, alias: str, version: int) -> None:
        conn.execute(
            "INSERT INTO registered_model_aliases (alias, version, name, workspace) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(workspace, name, alias) DO UPDATE SET version=excluded.version",
            (alias, version, name, WORKSPACE),
        )

    @staticmethod
    def _delete_alias(conn: sqlite3.Connection, name: str, alias: str) -> None:
        conn.execute(
            "DELETE FROM registered_model_aliases WHERE workspace=? AND name=? AND alias=?",
            (WORKSPACE, name, alias),
        )

    @staticmethod
    def _insert_event(
        conn: sqlite3.Connection,
        *,
        model: str,
        action: str,
        actor: str,
        from_version: int | None,
        to_version: int | None,
        feature_version: str | None,
        compatible: bool | None,
        detail: dict[str, Any],
    ) -> dict[str, Any]:
        event_id = str(uuid.uuid4())
        created_at = _now_iso()
        conn.execute(
            f"INSERT INTO {EVENTS_TABLE} (event_id, registered_model, action, actor, "
            "from_version, to_version, feature_version, compatible, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                model,
                action,
                actor,
                from_version,
                to_version,
                feature_version,
                None if compatible is None else int(compatible),
                json.dumps(detail, ensure_ascii=False, sort_keys=True),
                created_at,
            ),
        )
        return {
            "event_id": event_id,
            "registered_model": model,
            "action": action,
            "actor": actor,
            "from_version": from_version,
            "to_version": to_version,
            "feature_version": feature_version,
            "compatible": compatible,
            "detail": detail,
            "created_at": created_at,
        }

    @staticmethod
    def _touch_model(conn: sqlite3.Connection, name: str, description: str | None) -> None:
        now_ms = _now_ms()
        if description is None:
            conn.execute(
                "UPDATE registered_models SET last_updated_time=? WHERE workspace=? AND name=?",
                (now_ms, WORKSPACE, name),
            )
        else:
            conn.execute(
                "UPDATE registered_models SET last_updated_time=?, description=? "
                "WHERE workspace=? AND name=?",
                (now_ms, description, WORKSPACE, name),
            )

    # ------------------------------------------------------------------ API publique
    def list_models(self) -> dict[str, Any]:
        with self._read() as conn:
            models = conn.execute(
                "SELECT * FROM registered_models WHERE workspace=? ORDER BY name", (WORKSPACE,)
            ).fetchall()
            items = []
            for model in models:
                count = conn.execute(
                    f"SELECT count(*) AS n FROM model_versions WHERE workspace=? AND name=? AND {NOT_DELETED}",
                    (WORKSPACE, model["name"]),
                ).fetchone()["n"]
                items.append(
                    {
                        "name": model["name"],
                        "description": model["description"],
                        "created_at": _ms_to_iso(model["creation_time"]),
                        "updated_at": _ms_to_iso(model["last_updated_time"]),
                        "version_count": int(count),
                        "aliases": self._aliases(conn, model["name"]),
                    }
                )
            return {"items": items, "meta": {"total": len(items)}}

    def get_model(self, name: str) -> dict[str, Any]:
        name = self._validate_model_name(name)
        with self._read() as conn:
            model = self._require_model(conn, name)
            rows = conn.execute(
                f"SELECT * FROM model_versions WHERE workspace=? AND name=? AND {NOT_DELETED} ORDER BY version",
                (WORKSPACE, name),
            ).fetchall()
            versions = [self._version_summary(self._version_record(conn, row)) for row in rows]
            return {
                "name": model["name"],
                "description": model["description"],
                "created_at": _ms_to_iso(model["creation_time"]),
                "updated_at": _ms_to_iso(model["last_updated_time"]),
                "aliases": self._aliases(conn, name),
                "versions": versions,
            }

    def register_version(
        self,
        model_name: str,
        run_id: str,
        *,
        actor: str,
        artifact: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        name = self._validate_model_name(model_name)
        run = self._validate_run_id(run_id)
        actor = self._validate_actor(actor)
        artifact = self._validate_artifact(artifact)
        description = _clean_text(description)
        if description is not None and len(description) > 5000:
            raise LifecycleError("invalid_description", "Description trop longue.", status_code=422)
        artifact_source = f"runs:/{run}" + (f"/{artifact}" if artifact else "")
        with self._write() as conn:
            run_row = conn.execute(
                "SELECT * FROM runs WHERE run_uuid=? AND lifecycle_stage='active'", (run,)
            ).fetchone()
            if run_row is None:
                raise LifecycleError("run_not_found", "Run MLflow introuvable.", status_code=404)
            if run_row["status"] != "FINISHED":
                raise LifecycleError(
                    "run_not_finished",
                    f"Le run MLflow n'est pas terminé (statut {run_row['status']}).",
                    status_code=409,
                )
            params = self._run_params(conn, run)
            missing = [key for key in ("feature_version", "source") if not _clean_text(params.get(key))]
            if missing:
                raise LifecycleError(
                    "incomplete_metadata",
                    "Métadonnées du run incomplètes : " + ", ".join(missing) + ".",
                    status_code=422,
                )
            model = conn.execute(
                "SELECT * FROM registered_models WHERE workspace=? AND name=?",
                (WORKSPACE, name),
            ).fetchone()
            if model is None:
                now_ms = _now_ms()
                conn.execute(
                    "INSERT INTO registered_models (name, creation_time, last_updated_time, "
                    "description, workspace) VALUES (?, ?, ?, ?, ?)",
                    (name, now_ms, now_ms, description or f"Modèle versionné {name}", WORKSPACE),
                )
            else:
                self._touch_model(conn, name, None)
            existing = conn.execute(
                "SELECT * FROM model_versions WHERE workspace=? AND name=? AND run_id=? AND source=? "
                f"AND {NOT_DELETED} ORDER BY version LIMIT 1",
                (WORKSPACE, name, run, artifact_source),
            ).fetchone()
            if existing is not None:
                record = self._version_record(conn, existing)
                return {
                    "registered_model": name,
                    "action": "register",
                    "created": False,
                    "replayed": True,
                    "version": self._version_summary(record),
                    "event": None,
                }
            # Les versions supprimées comptent ici : un numéro n'est jamais réutilisé.
            max_version = conn.execute(
                "SELECT coalesce(max(version), 0) AS v FROM model_versions WHERE workspace=? AND name=?",
                (WORKSPACE, name),
            ).fetchone()["v"]
            version = int(max_version) + 1
            now_ms = _now_ms()
            conn.execute(
                "INSERT INTO model_versions (name, version, creation_time, last_updated_time, "
                "description, user_id, current_stage, source, run_id, status, status_message, "
                "run_link, storage_location, workspace) "
                "VALUES (?, ?, ?, ?, ?, ?, 'None', ?, ?, 'READY', NULL, NULL, ?, ?)",
                (
                    name,
                    version,
                    now_ms,
                    now_ms,
                    description,
                    actor,
                    artifact_source,
                    run,
                    artifact_source,
                    WORKSPACE,
                ),
            )
            tags = {
                "feature_version": params.get("feature_version"),
                "label_version": params.get("label_version"),
                "decision_version": params.get("decision_version"),
                "source": params.get("source"),
                "data_origin": params.get("data_origin"),
            }
            for key, value in tags.items():
                if _clean_text(value):
                    self._set_tag(conn, name, version, key, str(value))
            event = self._insert_event(
                conn,
                model=name,
                action="register",
                actor=actor,
                from_version=None,
                to_version=version,
                feature_version=params.get("feature_version"),
                compatible=True,
                detail={
                    "run_id": run,
                    "artifact_source": artifact_source,
                    "description": description,
                },
            )
            row = self._version_row(conn, name, version)
            record = self._version_record(conn, row)
            return {
                "registered_model": name,
                "action": "register",
                "created": True,
                "replayed": False,
                "version": self._version_summary(record),
                "event": event,
            }

    def compare_versions(self, model_name: str, left_version: int, right_version: int) -> dict[str, Any]:
        name = self._validate_model_name(model_name)
        with self._read() as conn:
            self._require_model(conn, name)
            left_row = self._version_row(conn, name, int(left_version))
            right_row = self._version_row(conn, name, int(right_version))
            left = self._version_record(conn, left_row)
            right = self._version_record(conn, right_row)
            return {
                "registered_model": name,
                "left": left,
                "right": right,
                "compatibility": self._compatibility(left, right),
                "metric_deltas": self._metric_deltas(left["metrics"], right["metrics"]),
            }

    def promote(
        self,
        model_name: str,
        version: int,
        *,
        actor: str,
        expected_champion: int | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        name = self._validate_model_name(model_name)
        actor = self._validate_actor(actor)
        reason = _clean_text(reason)
        if reason is not None and len(reason) > 500:
            raise LifecycleError("invalid_reason", "Motif trop long (500 caractères maximum).", status_code=422)
        target_version = int(version)
        with self._write() as conn:
            self._require_model(conn, name)
            target_row = self._version_row(conn, name, target_version)
            target = self._version_record(conn, target_row)
            aliases = self._aliases(conn, name)
            current_version = aliases.get(ALIAS_CHAMPION)
            if expected_champion is not None and current_version != int(expected_champion):
                raise LifecycleError(
                    "expected_champion_mismatch",
                    "Le champion courant ne correspond pas à la version attendue.",
                    status_code=409,
                )
            if current_version == target_version:
                return {
                    "registered_model": name,
                    "action": "promote",
                    "actor": actor,
                    "from_version": current_version,
                    "to_version": target_version,
                    "unchanged": True,
                    "compatibility": None,
                    "aliases": aliases,
                    "event": None,
                }
            compatibility = None
            if current_version is not None:
                current = self._version_record(conn, self._version_row(conn, name, current_version))
                compatibility = self._compatibility(current, target)
                if not compatibility["compatible"]:
                    raise LifecycleError(
                        "incompatible_features",
                        "Promotion refusée : " + "; ".join(compatibility["blocking_reasons"]) + ".",
                        status_code=409,
                    )
            now_ms = _now_ms()
            now_iso = _now_iso()
            self._set_alias(conn, name, ALIAS_CHAMPION, target_version)
            if current_version is not None:
                self._set_alias(conn, name, ALIAS_PREVIOUS, current_version)
            else:
                self._delete_alias(conn, name, ALIAS_PREVIOUS)
            conn.execute(
                "UPDATE model_versions SET last_updated_time=? WHERE workspace=? AND name=? AND version=?",
                (now_ms, WORKSPACE, name, target_version),
            )
            self._set_tag(conn, name, target_version, "lifecycle.champion_by", actor)
            self._set_tag(conn, name, target_version, "lifecycle.champion_at", now_iso)
            if current_version is not None:
                self._set_tag(conn, name, target_version, "lifecycle.promoted_from", str(current_version))
            event = self._insert_event(
                conn,
                model=name,
                action="promote",
                actor=actor,
                from_version=current_version,
                to_version=target_version,
                feature_version=target.get("feature_version"),
                compatible=True if compatibility is None else compatibility["compatible"],
                detail={
                    "reason": reason,
                    "compatibility": compatibility,
                    "previous_champion": current_version,
                },
            )
            return {
                "registered_model": name,
                "action": "promote",
                "actor": actor,
                "from_version": current_version,
                "to_version": target_version,
                "unchanged": False,
                "compatibility": compatibility,
                "aliases": self._aliases(conn, name),
                "event": event,
            }

    def rollback(
        self,
        model_name: str,
        *,
        actor: str,
        to_version: int | None = None,
        expected_champion: int | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        name = self._validate_model_name(model_name)
        actor = self._validate_actor(actor)
        reason = _clean_text(reason)
        if reason is not None and len(reason) > 500:
            raise LifecycleError("invalid_reason", "Motif trop long (500 caractères maximum).", status_code=422)
        with self._write() as conn:
            self._require_model(conn, name)
            aliases = self._aliases(conn, name)
            current_version = aliases.get(ALIAS_CHAMPION)
            if current_version is None:
                raise LifecycleError(
                    "champion_missing",
                    "Aucune version championne à remplacer.",
                    status_code=409,
                )
            if expected_champion is not None and current_version != int(expected_champion):
                raise LifecycleError(
                    "expected_champion_mismatch",
                    "Le champion courant ne correspond pas à la version attendue.",
                    status_code=409,
                )
            target_version = int(to_version) if to_version is not None else aliases.get(ALIAS_PREVIOUS)
            if target_version is None:
                raise LifecycleError(
                    "no_previous_version",
                    "Aucune version précédente n'est enregistrée pour ce modèle.",
                    status_code=409,
                )
            if target_version == current_version:
                raise LifecycleError(
                    "already_champion",
                    "La version demandée est déjà la version championne.",
                    status_code=409,
                )
            current = self._version_record(conn, self._version_row(conn, name, current_version))
            target_row = self._version_row(conn, name, target_version)
            target = self._version_record(conn, target_row)
            compatibility = self._compatibility(current, target)
            if not compatibility["compatible"]:
                raise LifecycleError(
                    "incompatible_features",
                    "Retour arrière refusé : " + "; ".join(compatibility["blocking_reasons"]) + ".",
                    status_code=409,
                )
            now_ms = _now_ms()
            now_iso = _now_iso()
            self._set_alias(conn, name, ALIAS_CHAMPION, target_version)
            self._set_alias(conn, name, ALIAS_PREVIOUS, current_version)
            conn.execute(
                "UPDATE model_versions SET last_updated_time=? WHERE workspace=? AND name=? AND version=?",
                (now_ms, WORKSPACE, name, target_version),
            )
            self._set_tag(conn, name, target_version, "lifecycle.champion_by", actor)
            self._set_tag(conn, name, target_version, "lifecycle.champion_at", now_iso)
            self._set_tag(conn, name, target_version, "lifecycle.rollback_from", str(current_version))
            event = self._insert_event(
                conn,
                model=name,
                action="rollback",
                actor=actor,
                from_version=current_version,
                to_version=target_version,
                feature_version=target.get("feature_version"),
                compatible=True,
                detail={
                    "reason": reason,
                    "compatibility": compatibility,
                    "previous_champion": current_version,
                },
            )
            return {
                "registered_model": name,
                "action": "rollback",
                "actor": actor,
                "from_version": current_version,
                "to_version": target_version,
                "compatibility": compatibility,
                "aliases": self._aliases(conn, name),
                "event": event,
            }

    def events(self, model_name: str | None = None) -> dict[str, Any]:
        with self._read() as conn:
            if model_name is not None:
                model_name = self._validate_model_name(model_name)
                self._require_model(conn, model_name)
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (EVENTS_TABLE,)
            ).fetchone()
            if exists is None:
                return {"items": [], "meta": {"total": 0}}
            if model_name is None:
                rows = conn.execute(
                    f"SELECT * FROM {EVENTS_TABLE} ORDER BY created_at DESC, event_id DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM {EVENTS_TABLE} WHERE registered_model=? "
                    "ORDER BY created_at DESC, event_id DESC",
                    (model_name,),
                ).fetchall()
            items = [_event_payload(row) for row in rows]
            return {"items": items, "meta": {"total": len(items)}}
