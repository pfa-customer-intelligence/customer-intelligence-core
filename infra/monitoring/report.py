"""Orchestration, rapports Evidently HTML et resumes JSON de surveillance T26.

Les sorties sont toujours ecrites dans un dossier hors du depot Git :
``evidently_report.html``, ``monitoring_summary.json`` et
``monitoring_alerts.json``. Le resume JSON est deterministe et ne contient
aucun identifiant client ni ligne brute.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

from .alerts import alert_counts, build_alerts
from .config import (
    ALERTS_SCHEMA_VERSION,
    RULES,
    RULE_VERSION,
    SUMMARY_SCHEMA_VERSION,
    rule_fingerprint,
)
from .contracts import resolve_score
from .drift import evaluate_drift
from .errors import MonitoringEngineError, MonitoringInputError
from .inputs import (
    batch_metadata,
    check_population_compatibility,
    iso_utc,
    load_batch,
    parse_utc_value,
)
from .performance import evaluate_performance, evaluate_performance_degradation
from .quality import evaluate_quality_and_distributions, monitored_columns
from .registry import verify_registry_model

HTML_FILENAME = "evidently_report.html"
SUMMARY_FILENAME = "monitoring_summary.json"
ALERTS_FILENAME = "monitoring_alerts.json"
PUBLICATION_FILENAMES = (HTML_FILENAME, SUMMARY_FILENAME, ALERTS_FILENAME)
STAGING_PREFIX = ".t26-monitoring-"
LOCK_TIMEOUT_SECONDS = 300.0


def _git_root_from(start: Path) -> Path | None:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def repository_roots() -> list[Path]:
    roots: list[Path] = []
    for start in (Path(__file__).resolve(), Path.cwd().resolve()):
        root = _git_root_from(start)
        if root is not None and root not in roots:
            roots.append(root)
    return roots


def validate_output_dir(output_dir: Path) -> Path:
    """Refuse tout dossier de sortie situe dans le depot Git."""
    raw = Path(output_dir)
    resolved = raw.resolve(strict=False)
    if resolved.exists() and not resolved.is_dir():
        raise MonitoringInputError(
            "sortie_invalide",
            f"Le chemin de sortie existe et n'est pas un dossier : {raw}.",
            details={"output_dir": str(raw)},
        )
    roots = list(repository_roots())
    nested_root = _git_root_from(resolved)
    if nested_root is not None and nested_root not in roots:
        roots.append(nested_root)
    for root in roots:
        try:
            inside = resolved == root or resolved.is_relative_to(root)
        except ValueError:  # pragma: no cover - lecteurs differents
            inside = False
        if inside:
            raise MonitoringInputError(
                "sortie_dans_depot",
                "Le dossier de sortie ne doit pas se trouver dans le depot Git.",
                details={"output_dir": str(resolved), "repo_root": str(root)},
            )
    return resolved


def _serialize(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _sample_identifiers(reference: Any, current: Any) -> list[str]:
    """Retourne tous les identifiants clients uniques des deux lots."""
    keys: list[str] = []
    seen: set[str] = set()
    for batch in (reference, current):
        for key in batch.frame["customer_key"].astype(str).tolist():
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def _assert_no_identifiers(text: str, identifiers: list[str], *, target: str) -> None:
    if not identifiers or not text:
        return
    unique = list(dict.fromkeys(identifiers))
    keys = set(unique)
    lengths = sorted({len(key) for key in unique})
    prefixed = [key for key in unique if ":" in key]
    plain = [key for key in unique if ":" not in key]
    prefixes = sorted({key.split(":", 1)[0] + ":" for key in prefixed})
    found = False
    if prefixed and len(prefixes) <= 64:
        # Verification exhaustive de tous les identifiants : chaque occurrence
        # d'un prefixe source est confrontee aux cles connues de longueur fixee.
        for prefix in prefixes:
            start = 0
            while True:
                position = text.find(prefix, start)
                if position < 0:
                    break
                for length in lengths:
                    if text[position:position + length] in keys:
                        found = True
                        break
                if found:
                    break
                start = position + 1
            if found:
                break
    else:
        for identifier in prefixed:
            if identifier in text:
                found = True
                break
    if not found:
        for identifier in plain:
            if identifier in text:
                found = True
                break
    if found:
        raise MonitoringEngineError(
            "fuite_identifiant_client",
            f"Un identifiant client a ete detecte dans la sortie {target} ; ecriture refusee.",
            details={"output": target, "identifiers_checked": len(unique)},
        )


def _write_text(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise MonitoringEngineError(
            "ecriture_impossible",
            f"Impossible d'ecrire le fichier {path.name} ({type(exc).__name__}).",
            details={"file": path.name, "error": type(exc).__name__},
        ) from exc


def _replace_file(source: Path, target: Path) -> None:
    """Remplace un fichier de destination par sa version preparee dans le staging."""
    os.replace(source, target)


def _restore_previous_file(target: Path, backup: Path | None, restore_dir: Path) -> None:
    """Restaure un fichier de destination sans repasser par ``_replace_file``."""
    if backup is None:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        return
    restored = restore_dir / ("restore-" + target.name)
    shutil.copyfile(backup, restored)
    os.replace(restored, target)


@contextlib.contextmanager
def _destination_lock(out_dir: Path) -> Iterator[None]:
    """Verrou inter-processus par destination, stocke hors destination et hors depot.

    Le fichier de verrou est keye par le chemin resolu de la destination dans le
    dossier temporaire systeme : il ne laisse aucun artefact dans la destination
    ni dans son parent, et deux executions vers la meme destination publient en
    serie sans melanger leurs trois rapports.
    """
    lock_root = Path(tempfile.gettempdir()) / "t26-monitoring-locks"
    try:
        lock_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MonitoringEngineError(
            "publication_impossible",
            f"Impossible de preparer le verrou de publication ({type(exc).__name__}).",
            details={"step": "verrou", "error": type(exc).__name__},
        ) from exc
    key = hashlib.sha256(
        os.path.normcase(str(out_dir.resolve())).encode("utf-8")
    ).hexdigest()
    lock_path = lock_root / f"{key}.lock"
    try:
        handle = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise MonitoringEngineError(
            "publication_impossible",
            f"Impossible d'ouvrir le verrou de publication ({type(exc).__name__}).",
            details={"step": "verrou", "error": type(exc).__name__},
        ) from exc
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(handle).st_size == 0:
                os.write(handle, b"\0")
            deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
            while True:
                try:
                    os.lseek(handle, 0, os.SEEK_SET)
                    msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise MonitoringEngineError(
                            "publication_impossible",
                            "Delai d'attente depasse pour le verrou de publication.",
                            details={"step": "verrou", "error": type(exc).__name__},
                        ) from exc
                    time.sleep(0.05)
        else:  # pragma: no cover - chemin POSIX
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(handle, 0, os.SEEK_SET)
                    msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
                else:  # pragma: no cover - chemin POSIX
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(handle)


def _validate_staged_outputs(
    staging: Path,
    *,
    html_text: str,
    summary_text: str,
    alerts_text: str,
) -> None:
    """Relit et valide les trois fichiers prepares avant toute publication."""

    def invalid(reason: str) -> MonitoringEngineError:
        return MonitoringEngineError(
            "publication_impossible",
            "Les sorties preparees sont invalides ; publication refusee.",
            details={"step": "validation", "raison": reason},
        )

    try:
        staged_html = (staging / HTML_FILENAME).read_text(encoding="utf-8", errors="ignore")
        staged_summary = (staging / SUMMARY_FILENAME).read_text(encoding="utf-8")
        staged_alerts = (staging / ALERTS_FILENAME).read_text(encoding="utf-8")
    except OSError as exc:
        raise invalid("lecture_impossible") from exc
    if not staged_html.strip() or staged_html != html_text:
        raise invalid("html_vide_ou_incoherent")
    if not staged_html.lstrip().lower().startswith("<!doctype html>"):
        raise invalid("html_sans_doctype")
    if staged_summary != summary_text or staged_alerts != alerts_text:
        raise invalid("json_incoherent_avec_la_serialisation")
    try:
        parsed_summary = json.loads(staged_summary)
        parsed_alerts = json.loads(staged_alerts)
    except (TypeError, ValueError) as exc:
        raise invalid("json_illisible") from exc
    if parsed_summary != json.loads(summary_text) or parsed_alerts != json.loads(alerts_text):
        raise invalid("json_illisible")
    if parsed_summary.get("alerts") != parsed_alerts.get("alerts"):
        raise invalid("alertes_incoherentes")
    if parsed_summary.get("alert_counts") != parsed_alerts.get("counts"):
        raise invalid("compteurs_incoherents")
    if parsed_summary.get("status") != parsed_alerts.get("status"):
        raise invalid("statuts_incoherents")


def _publish_staged_outputs(staging: Path, out_dir: Path) -> None:
    """Publie les trois rapports sous verrou, avec sauvegarde et rollback.

    Le remplacement se fait fichier par fichier depuis le staging (meme volume).
    Une sauvegarde des trois rapports existants est prise avant le premier
    remplacement ; en cas d'erreur, tous les noms cibles sont restaures a partir
    de cette sauvegarde (ou retires s'ils n'existaient pas) avant de lever une
    erreur ``publication_impossible``. Les autres fichiers de la destination ne
    sont jamais touches.
    """
    backup_dir = staging / "backup"
    restore_dir = staging / "restore"
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        restore_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MonitoringEngineError(
            "publication_impossible",
            f"Impossible de preparer la publication ({type(exc).__name__}).",
            details={"step": "preparation", "error": type(exc).__name__},
        ) from exc

    with _destination_lock(out_dir):
        previous_exists: dict[str, bool] = {}
        backups: dict[str, Path | None] = {}
        try:
            for name in PUBLICATION_FILENAMES:
                target = out_dir / name
                exists = target.is_file()
                previous_exists[name] = exists
                if exists:
                    backup_path = backup_dir / name
                    shutil.copyfile(target, backup_path)
                    backups[name] = backup_path
                else:
                    backups[name] = None
        except OSError as exc:
            raise MonitoringEngineError(
                "publication_impossible",
                "Impossible de sauvegarder les rapports existants avant publication "
                f"({type(exc).__name__}).",
                details={"step": "sauvegarde", "error": type(exc).__name__},
            ) from exc

        published: list[str] = []
        failure: tuple[str, BaseException] | None = None
        for name in PUBLICATION_FILENAMES:
            try:
                _replace_file(staging / name, out_dir / name)
            except BaseException as exc:  # rollback aussi sur interruption
                failure = (name, exc)
                break
            published.append(name)
        if failure is not None:
            failed_name, failure_error = failure
            restore_errors: list[str] = []
            for name in PUBLICATION_FILENAMES:
                target = out_dir / name
                try:
                    if previous_exists.get(name, False):
                        _restore_previous_file(target, backups.get(name), restore_dir)
                    elif target.exists():
                        target.unlink()
                except OSError as restore_exc:
                    restore_errors.append(f"{name}:{type(restore_exc).__name__}")
            restauration_ok = not restore_errors
            if not isinstance(failure_error, Exception):
                raise failure_error
            message = (
                f"Publication interrompue lors du remplacement de {failed_name} "
                f"({type(failure_error).__name__}) ; "
                + (
                    "le dernier ensemble valide a ete restaure."
                    if restauration_ok
                    else "la restauration du dernier ensemble valide est incomplete."
                )
            )
            raise MonitoringEngineError(
                "publication_impossible",
                message,
                details={
                    "step": "publication",
                    "file": failed_name,
                    "error": type(failure_error).__name__,
                    "published_before_echec": published,
                    "restauration_ok": restauration_ok,
                    "restauration_erreurs": restore_errors,
                },
            ) from failure_error


def _rules_snapshot(rules: dict[str, Any]) -> dict[str, Any]:
    quality = rules["quality"]
    performance = rules["performance"]
    return {
        "schema_version": rules["schema_version"],
        "fingerprint": rule_fingerprint(rules),
        "drift": {
            key: {
                "method": rules["drift"][key]["method"],
                "evidently_method": rules["drift"][key]["evidently_method"],
                "threshold": rules["drift"][key]["threshold"],
                "min_samples": rules["drift"][key]["min_samples"],
                "comparison": rules["drift"][key]["comparison"],
                "metric_direction": rules["drift"][key]["metric_direction"],
            }
            for key in ("numerical", "categorical", "probability")
        },
        "quality": {
            "min_rows": quality["min_rows"],
            "min_rows_comparison": quality.get("min_rows_comparison", "<"),
            "max_missing_rate": quality["max_missing_rate"],
            "missing_rate_comparison": quality.get("missing_rate_comparison", ">"),
            "max_missing_rate_increase": quality["max_missing_rate_increase"],
            "missing_rate_increase_comparison": quality.get("missing_rate_increase_comparison", ">"),
            "all_null_rate": quality.get("all_null_rate", 1.0),
        },
        "performance": {
            "min_matured_samples": performance["min_matured_samples"],
            "default_decision_threshold": performance["default_decision_threshold"],
            "classification_min_classes": performance.get("classification_min_classes", 2),
            "degradation": {
                "rule_id": performance["degradation"]["rule_id"],
                "enabled": bool(performance["degradation"].get("enabled", True)),
                "min_matured_samples": int(performance["degradation"]["min_matured_samples"]),
                "comparison": performance["degradation"]["comparison"],
                "metric_direction": performance["degradation"]["metric_direction"],
                "severity": performance["degradation"]["severity"],
                "metrics": performance["degradation"]["metrics"],
            },
        },
    }


def run_monitoring(
    *,
    reference: Path,
    current: Path,
    source: str,
    score_kind: str,
    output_dir: Path,
    reference_scores: Path | None = None,
    current_scores: Path | None = None,
    score_column: str | None = None,
    reference_batch_id: str | None = None,
    current_batch_id: str | None = None,
    labels: Path | None = None,
    as_of: Any = None,
    data_origin: str | None = None,
    model_version: str | None = None,
    registry_uri: str | Path | None = None,
    registry_model: str | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute la surveillance complete et ecrit les trois sorties hors depot."""
    active_rules = RULES if rules is None else rules
    rules_fingerprint = rule_fingerprint(active_rules)
    rules_version = str(active_rules.get("schema_version") or RULE_VERSION)
    out_dir = validate_output_dir(output_dir)
    score = resolve_score(score_kind, source)

    as_of_timestamp: pd.Timestamp | None = None
    if as_of is not None:
        as_of_timestamp = parse_utc_value(as_of, role="surveillance", field_name="as_of")

    default_threshold = float(active_rules["performance"]["default_decision_threshold"])
    reference_batch = load_batch(
        role="reference",
        path=Path(reference),
        batch_id=reference_batch_id,
        source=source,
        score_kind=score_kind,
        score_column=score_column,
        scores_path=Path(reference_scores) if reference_scores is not None else None,
        data_origin=data_origin,
        model_version=model_version,
        default_decision_threshold=default_threshold,
    )
    current_batch = load_batch(
        role="current",
        path=Path(current),
        batch_id=current_batch_id,
        source=source,
        score_kind=score_kind,
        score_column=score_column,
        scores_path=Path(current_scores) if current_scores is not None else None,
        data_origin=data_origin,
        model_version=model_version,
        default_decision_threshold=default_threshold,
    )
    compatibility = check_population_compatibility(reference_batch, current_batch)
    registry_block = verify_registry_model(
        registry_uri=registry_uri,
        registry_model=registry_model,
        model_version=reference_batch.model_version,
        source=reference_batch.source,
        feature_version=reference_batch.feature_version,
        data_origin=reference_batch.data_origin,
        decision_version=reference_batch.decision_version,
    )

    columns = monitored_columns(reference_batch, current_batch)
    quality, distributions, quality_findings = evaluate_quality_and_distributions(
        reference_batch, current_batch, score, active_rules
    )
    drift_evaluation = evaluate_drift(
        reference_batch, current_batch, columns, score, active_rules
    )
    performance = evaluate_performance(
        reference_batch,
        current_batch,
        labels_path=Path(labels) if labels is not None else None,
        as_of=as_of_timestamp,
        score=score,
        rules=active_rules,
    )
    degradation_block, degradation_findings = evaluate_performance_degradation(
        performance,
        reference=reference_batch,
        current=current_batch,
        score=score,
        rules=active_rules,
    )
    performance["degradation"] = degradation_block
    findings = [*quality_findings, *drift_evaluation.findings, *degradation_findings]
    alerts = build_alerts(
        findings,
        reference=reference_batch,
        current=current_batch,
        score_kind=score.kind,
        source=source,
        rules=active_rules,
    )
    counts = alert_counts(alerts)
    status = "alerte" if alerts else "sans_alerte"

    summary: dict[str, Any] = {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "status": status,
        "rule_version": rules_version,
        "rule_fingerprint": rules_fingerprint,
        "source": source,
        "score_kind": score.kind,
        "data_origin": reference_batch.data_origin,
        "model_version": reference_batch.model_version,
        "feature_version": reference_batch.feature_version,
        "period": {
            "reference": {
                "batch_id": reference_batch.batch_id,
                "start": reference_batch.period_start,
                "end": reference_batch.period_end,
            },
            "current": {
                "batch_id": current_batch.batch_id,
                "start": current_batch.period_start,
                "end": current_batch.period_end,
            },
        },
        "population": compatibility,
        "batches": {
            "reference": batch_metadata(reference_batch),
            "current": batch_metadata(current_batch),
        },
        "registry": registry_block,
        "rules_snapshot": _rules_snapshot(active_rules),
        "quality": {
            **quality,
            "thresholds": {
                "min_rows": active_rules["quality"]["min_rows"],
                "max_missing_rate": active_rules["quality"]["max_missing_rate"],
                "max_missing_rate_increase": active_rules["quality"]["max_missing_rate_increase"],
                "all_null_rate": active_rules["quality"].get("all_null_rate", 1.0),
            },
        },
        "distributions": distributions,
        "drift": drift_evaluation.result,
        "performance": performance,
        "engine": {
            "name": "evidently",
            "version": drift_evaluation.evidently_version,
            "report_file": HTML_FILENAME,
            "metrics_computed": len(drift_evaluation.evaluated_columns),
            "summary_preset": True,
            "scope_note": (
                "Le rapport HTML EvidentlyAI couvre les colonnes evaluees par ValueDrift "
                "et un resume de donnees (DataSummaryPreset) par colonne. La qualite detaillee, "
                "les distributions et la performance observee figurent dans ce resume JSON."
            ),
        },
        "alerts": alerts,
        "alert_counts": counts,
        "outputs": {
            "report_html": HTML_FILENAME,
            "summary_json": SUMMARY_FILENAME,
            "alerts_json": ALERTS_FILENAME,
        },
    }
    alerts_payload = {
        "schema_version": ALERTS_SCHEMA_VERSION,
        "rule_version": rules_version,
        "rule_fingerprint": rules_fingerprint,
        "status": status,
        "source": source,
        "score_kind": score.kind,
        "counts": counts,
        "alerts": alerts,
    }

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MonitoringEngineError(
            "ecriture_impossible",
            f"Impossible de creer le dossier de sortie ({type(exc).__name__}).",
            details={"error": type(exc).__name__},
        ) from exc

    # Toutes les sorties sont preparees, controlees et validees dans un dossier
    # temporaire dedie situe dans le parent de la destination (meme volume,
    # hors depot Git) avant le moindre remplacement dans la destination.
    try:
        staging = Path(
            tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=str(out_dir.parent))
        )
    except OSError as exc:
        raise MonitoringEngineError(
            "ecriture_impossible",
            f"Impossible de creer le dossier temporaire de publication ({type(exc).__name__}).",
            details={"error": type(exc).__name__},
        ) from exc

    try:
        staged_html = staging / HTML_FILENAME
        staged_summary = staging / SUMMARY_FILENAME
        staged_alerts = staging / ALERTS_FILENAME
        snapshot = drift_evaluation.snapshot
        try:
            snapshot.save_html(str(staged_html))
        except Exception as exc:
            raise MonitoringEngineError(
                "rapport_html_impossible",
                f"Impossible d'ecrire le rapport EvidentlyAI HTML ({type(exc).__name__}).",
                details={"error": type(exc).__name__},
            ) from exc
        identifiers = _sample_identifiers(reference_batch, current_batch)
        try:
            html_text = staged_html.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            raise MonitoringEngineError(
                "ecriture_impossible",
                f"Impossible de relire le rapport HTML genere ({type(exc).__name__}).",
                details={"error": type(exc).__name__},
            ) from exc
        _assert_no_identifiers(html_text, identifiers, target=HTML_FILENAME)
        try:
            summary_text = _serialize(summary)
            alerts_text = _serialize(alerts_payload)
        except Exception as exc:
            raise MonitoringEngineError(
                "serialisation_impossible",
                f"Impossible de serialiser les resumes JSON ({type(exc).__name__}).",
                details={"error": type(exc).__name__},
            ) from exc
        _assert_no_identifiers(summary_text, identifiers, target=SUMMARY_FILENAME)
        _assert_no_identifiers(alerts_text, identifiers, target=ALERTS_FILENAME)
        _write_text(staged_summary, summary_text)
        _write_text(staged_alerts, alerts_text)
        _validate_staged_outputs(
            staging,
            html_text=html_text,
            summary_text=summary_text,
            alerts_text=alerts_text,
        )
        _publish_staged_outputs(staging, out_dir)
    finally:
        # Nettoyage limite au dossier temporaire de l'execution en cours.
        shutil.rmtree(staging, ignore_errors=True)
    return summary
