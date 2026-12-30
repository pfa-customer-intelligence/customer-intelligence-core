"""T25 - Cycle de vie des modèles MLflow : versions, compatibilité, promotion, retour arrière."""

import ast
import sqlite3
from pathlib import Path

import pytest

from app.core.config import get_settings
from models.lifecycle import LifecycleError, ModelRegistry, resolve_sqlite_tracking_uri
from tests.conftest import auth_header

RUN_REF = "1" * 32
RUN_XGB = "2" * 32
RUN_INCOMPATIBLE = "3" * 32
RUN_ONGOING = "4" * 32
RUN_INCOMPLETE = "5" * 32
RUN_OTHER_SOURCE = "6" * 32
BASE = "/api/v1/admin/models"


def create_tracking_db(path):
    """Base MLflow SQLite minimale au schéma réel MLflow 3.17.2 (sans données client)."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE experiments (
            experiment_id INTEGER PRIMARY KEY,
            name VARCHAR(256) NOT NULL,
            artifact_location VARCHAR(256),
            lifecycle_stage VARCHAR(32),
            creation_time BIGINT,
            last_update_time BIGINT
        );
        CREATE TABLE runs (
            run_uuid VARCHAR(32) PRIMARY KEY,
            name VARCHAR(250),
            source_type VARCHAR(20),
            source_name VARCHAR(500),
            entry_point_name VARCHAR(50),
            user_id VARCHAR(256),
            status VARCHAR(9),
            start_time BIGINT,
            end_time BIGINT,
            source_version VARCHAR(50),
            lifecycle_stage VARCHAR(20),
            artifact_uri VARCHAR(200),
            experiment_id INTEGER
        );
        CREATE TABLE params (
            key VARCHAR(250) NOT NULL,
            value VARCHAR(8000) NOT NULL,
            run_uuid VARCHAR(32) NOT NULL,
            PRIMARY KEY (key, run_uuid)
        );
        CREATE TABLE latest_metrics (
            key VARCHAR(250) NOT NULL,
            value FLOAT NOT NULL,
            timestamp BIGINT,
            step BIGINT NOT NULL,
            is_nan BOOLEAN NOT NULL,
            run_uuid VARCHAR(32) NOT NULL,
            PRIMARY KEY (key, run_uuid)
        );
        CREATE TABLE tags (
            key VARCHAR(250) NOT NULL,
            value VARCHAR(8000),
            run_uuid VARCHAR(32) NOT NULL,
            PRIMARY KEY (key, run_uuid)
        );
        CREATE TABLE registered_models (
            name VARCHAR(256) NOT NULL,
            creation_time BIGINT,
            last_updated_time BIGINT,
            description VARCHAR(5000),
            workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
            PRIMARY KEY (workspace, name)
        );
        CREATE TABLE model_versions (
            name VARCHAR(256) NOT NULL,
            version INTEGER NOT NULL,
            creation_time BIGINT,
            last_updated_time BIGINT,
            description VARCHAR(5000),
            user_id VARCHAR(256),
            current_stage VARCHAR(20),
            source VARCHAR(500),
            run_id VARCHAR(32),
            status VARCHAR(20),
            status_message VARCHAR(500),
            run_link VARCHAR(500),
            storage_location VARCHAR(500),
            workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
            PRIMARY KEY (workspace, name, version)
        );
        CREATE TABLE model_version_tags (
            key VARCHAR(250) NOT NULL,
            value TEXT,
            name VARCHAR(256) NOT NULL,
            version INTEGER NOT NULL,
            workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
            PRIMARY KEY (workspace, key, name, version)
        );
        CREATE TABLE registered_model_aliases (
            alias VARCHAR(256) NOT NULL,
            version INTEGER NOT NULL,
            name VARCHAR(256) NOT NULL,
            workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
            PRIMARY KEY (workspace, name, alias)
        );
        """
    )
    conn.execute(
        "INSERT INTO experiments (experiment_id, name, artifact_location, lifecycle_stage, "
        "creation_time, last_update_time) VALUES (1, 't14-amex-default', 'file:///tmp/artifacts', "
        "'active', 1, 1)"
    )
    runs = [
        (RUN_REF, "t14-reference", "FINISHED"),
        (RUN_XGB, "t14-xgboost", "FINISHED"),
        (RUN_INCOMPATIBLE, "t14-v2-incompatible", "FINISHED"),
        (RUN_ONGOING, "t14-en-cours", "RUNNING"),
        (RUN_INCOMPLETE, "t14-incomplet", "FINISHED"),
        (RUN_OTHER_SOURCE, "t14-source-autre", "FINISHED"),
    ]
    for run_id, name, status in runs:
        conn.execute(
            "INSERT INTO runs (run_uuid, name, status, lifecycle_stage, experiment_id) "
            "VALUES (?, ?, ?, 'active', 1)",
            (run_id, name, status),
        )
    params = {
        RUN_REF: {
            "source": "amex", "feature_version": "amex_default_features_v1",
            "label_version": "amex_default_label_v1", "decision_version": "amex_default_decision_v1",
            "data_origin": "observed", "threshold": "0.346925",
        },
        RUN_XGB: {
            "source": "amex", "feature_version": "amex_default_features_v1",
            "label_version": "amex_default_label_v1", "decision_version": "amex_default_decision_v1",
            "data_origin": "observed", "threshold": "0.386907",
        },
        RUN_INCOMPATIBLE: {
            "source": "amex", "feature_version": "amex_default_features_v2",
            "label_version": "amex_default_label_v1", "decision_version": "amex_default_decision_v1",
            "data_origin": "observed", "threshold": "0.386907",
        },
        RUN_ONGOING: {
            "source": "amex", "feature_version": "amex_default_features_v1",
        },
        RUN_INCOMPLETE: {"source": "amex"},
        RUN_OTHER_SOURCE: {
            "source": "kkbox", "feature_version": "amex_default_features_v1",
            "label_version": "amex_default_label_v1", "decision_version": "amex_default_decision_v1",
            "data_origin": "observed",
        },
    }
    for run_id, values in params.items():
        for key, value in values.items():
            conn.execute("INSERT INTO params (key, value, run_uuid) VALUES (?, ?, ?)", (key, value, run_id))
    metrics = {
        RUN_REF: {
            "reference_logistique_test_average_precision": 0.8879316381317123,
            "reference_logistique_validation_average_precision": 0.8834709553847075,
            "reference_logistique_test_f1": 0.8093207851150362,
            "reference_logistique_threshold": 0.346925187936754,
        },
        RUN_XGB: {
            "xgboost_test_average_precision": 0.8948391204126894,
            "xgboost_validation_average_precision": 0.8906060117237875,
            "xgboost_test_f1": 0.8134778325123153,
            "xgboost_threshold": 0.3869072198867798,
        },
        RUN_INCOMPATIBLE: {"xgboost_test_average_precision": 0.99},
        RUN_OTHER_SOURCE: {"xgboost_test_average_precision": 0.50},
    }
    for run_id, values in metrics.items():
        for key, value in values.items():
            conn.execute(
                "INSERT INTO latest_metrics (key, value, timestamp, step, is_nan, run_uuid) "
                "VALUES (?, ?, 1, 0, 0, ?)",
                (key, value, run_id),
            )
    conn.commit()
    conn.close()


@pytest.fixture()
def tracking_db(tmp_path):
    path = tmp_path / "tracking.db"
    create_tracking_db(path)
    return path


@pytest.fixture()
def registry(tracking_db):
    return ModelRegistry(db_path=tracking_db)


@pytest.fixture()
def api(client, tracking_db, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tracking_db.as_posix()}")
    get_settings.cache_clear()
    return client


def admin(token_factory, sub="admin-t25"):
    return auth_header(token_factory(roles=["admin"], scopes=["*"], sub=sub))


def other_role(token_factory, role):
    return auth_header(token_factory(roles=[role], scopes=["*"], sub=f"{role}-t25"))


def register(registry, run_id, artifact, model="amex-default"):
    return registry.register_version(
        model, run_id, actor="admin-core", artifact=artifact, description=f"Version {artifact}"
    )


def test_register_versions_idempotence_and_metadata(tracking_db, registry):
    first = register(registry, RUN_REF, "reference_logistique.joblib")
    assert first["created"] is True and first["replayed"] is False
    assert first["version"]["version"] == 1
    assert first["version"]["status"] == "READY"
    assert first["version"]["artifact_source"] == f"runs:/{RUN_REF}/reference_logistique.joblib"
    assert first["version"]["feature_version"] == "amex_default_features_v1"
    assert first["version"]["label_version"] == "amex_default_label_v1"
    assert first["version"]["decision_version"] == "amex_default_decision_v1"
    assert first["version"]["data_source"] == "amex"
    assert first["event"]["action"] == "register"

    replay = register(registry, RUN_REF, "reference_logistique.joblib")
    assert replay["created"] is False and replay["replayed"] is True
    assert replay["version"]["version"] == 1 and replay["event"] is None
    second = register(registry, RUN_XGB, "model.ubj")
    assert second["version"]["version"] == 2

    listing = registry.list_models()
    assert listing["meta"]["total"] == 1
    assert listing["items"][0]["name"] == "amex-default"
    assert listing["items"][0]["version_count"] == 2
    assert listing["items"][0]["aliases"] == {}
    assert listing["items"][0]["description"] == "Version reference_logistique.joblib"
    detail = registry.get_model("amex-default")
    assert [item["version"] for item in detail["versions"]] == [1, 2]
    assert [item["event_id"] for item in registry.events("amex-default")["items"]]
    assert registry.events("amex-default")["meta"]["total"] == 2

    with pytest.raises(LifecycleError) as running:
        register(registry, RUN_ONGOING, "model.ubj")
    assert running.value.code == "run_not_finished" and running.value.status_code == 409
    with pytest.raises(LifecycleError) as incomplete:
        register(registry, RUN_INCOMPLETE, "model.ubj")
    assert incomplete.value.code == "incomplete_metadata" and incomplete.value.status_code == 422
    with pytest.raises(LifecycleError) as missing:
        register(registry, "f" * 32, "model.ubj")
    assert missing.value.code == "run_not_found" and missing.value.status_code == 404
    with pytest.raises(LifecycleError) as bad_model:
        register(registry, RUN_REF, "model.ubj", model="AmEx Default")
    assert bad_model.value.code == "invalid_model_name" and bad_model.value.status_code == 422
    with pytest.raises(LifecycleError) as bad_artifact:
        register(registry, RUN_REF, "../secret")
    assert bad_artifact.value.code == "invalid_artifact" and bad_artifact.value.status_code == 422

    with sqlite3.connect(tracking_db) as conn:
        row = conn.execute(
            "SELECT status, source, run_id FROM model_versions WHERE name='amex-default' AND version=1"
        ).fetchone()
        assert row == ("READY", f"runs:/{RUN_REF}/reference_logistique.joblib", RUN_REF)
        count = conn.execute("SELECT count(*) FROM model_lifecycle_events").fetchone()[0]
        assert count == 2


def test_compare_versions_alignment_and_compatibility(registry):
    register(registry, RUN_REF, "reference_logistique.joblib")
    register(registry, RUN_XGB, "model.ubj")
    register(registry, RUN_INCOMPATIBLE, "model.ubj")
    register(registry, RUN_OTHER_SOURCE, "model.ubj")

    comparison = registry.compare_versions("amex-default", 1, 2)
    compatibility = comparison["compatibility"]
    assert compatibility["compatible"] is True
    assert compatibility["feature_version_compatible"] is True
    assert compatibility["label_version_compatible"] is True
    assert compatibility["decision_version_compatible"] is True
    assert compatibility["blocking_reasons"] == []
    delta = comparison["metric_deltas"]["test_average_precision"]
    assert delta["left_metric"] == "reference_logistique_test_average_precision"
    assert delta["right_metric"] == "xgboost_test_average_precision"
    assert delta["delta"] == pytest.approx(0.8948391204126894 - 0.8879316381317123)
    assert comparison["metric_deltas"]["threshold"]["right"] == pytest.approx(0.3869072198867798)

    incompatible = registry.compare_versions("amex-default", 1, 3)
    assert incompatible["compatibility"]["compatible"] is False
    assert incompatible["compatibility"]["feature_version_compatible"] is False
    assert "amex_default_features_v2" in incompatible["compatibility"]["blocking_reasons"][0]
    other_source = registry.compare_versions("amex-default", 1, 4)
    assert other_source["compatibility"]["compatible"] is False
    assert other_source["compatibility"]["source_compatible"] is False
    assert "source de données incompatibles" in other_source["compatibility"]["blocking_reasons"][0]

    with pytest.raises(LifecycleError) as missing:
        registry.compare_versions("amex-default", 1, 99)
    assert missing.value.code == "version_not_found" and missing.value.status_code == 404
    with pytest.raises(LifecycleError) as model_missing:
        registry.compare_versions("modele-inconnu", 1, 2)
    assert model_missing.value.code == "model_not_found" and model_missing.value.status_code == 404


def test_api_requires_admin_and_mlflow_configuration(api, token_factory, monkeypatch):
    assert api.get(BASE).status_code == 401
    for role in ("analyst", "manager"):
        denied = api.get(BASE, headers=other_role(token_factory, role))
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "forbidden_role"
    assert api.get(BASE, headers=admin(token_factory)).json() == {"items": [], "meta": {"total": 0}}
    invalid_name = api.get(f"{BASE}/Modele_Invalide", headers=admin(token_factory))
    assert invalid_name.status_code == 422 and invalid_name.json()["error"]["code"] == "validation_error"

    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    get_settings.cache_clear()
    unavailable = api.get(BASE, headers=admin(token_factory))
    assert unavailable.status_code == 503
    assert unavailable.json()["error"]["code"] == "mlflow_unavailable"


def test_promotion_rollback_and_incompatible_versions_are_refused(api, tracking_db, token_factory):
    root = f"{BASE}/amex-default"
    actor = admin(token_factory, sub="admin-t25")
    assert api.post(f"{root}/versions", json={"run_id": RUN_REF, "artifact": "reference_logistique.joblib"},
                    headers=other_role(token_factory, "manager")).status_code == 403

    first = api.post(f"{root}/versions", json={
        "run_id": RUN_REF, "artifact": "reference_logistique.joblib",
        "description": "Référence logistique T14",
    }, headers=actor)
    assert first.status_code == 201, first.text
    assert first.json()["version"]["version"] == 1
    replay = api.post(f"{root}/versions", json={
        "run_id": RUN_REF, "artifact": "reference_logistique.joblib",
    }, headers=actor)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["version"]["version"] == 1

    assert api.post(f"{root}/versions", json={
        "run_id": RUN_XGB, "artifact": "model.ubj"}, headers=actor).json()["version"]["version"] == 2
    assert api.post(f"{root}/versions", json={
        "run_id": RUN_INCOMPATIBLE, "artifact": "model.ubj"}).status_code == 401
    assert api.post(f"{root}/versions", json={
        "run_id": RUN_INCOMPATIBLE, "artifact": "model.ubj"}, headers=actor).json()["version"]["version"] == 3
    assert api.post(f"{root}/versions", json={
        "run_id": RUN_OTHER_SOURCE, "artifact": "model.ubj"}, headers=actor).json()["version"]["version"] == 4

    comparison = api.get(f"{root}/compare", params={"left": 1, "right": 2}, headers=actor)
    assert comparison.status_code == 200
    assert comparison.json()["compatibility"]["compatible"] is True
    assert comparison.json()["metric_deltas"]["test_average_precision"]["delta"] > 0

    initial = api.post(f"{root}/promote", json={
        "version": 1, "expected_champion": None, "reason": "Mise en service initiale",
    }, headers=actor)
    assert initial.status_code == 200, initial.text
    assert initial.json()["from_version"] is None and initial.json()["to_version"] == 1
    assert initial.json()["aliases"] == {"champion": 1}
    initial_again = api.post(f"{root}/promote", json={"version": 1}, headers=actor)
    assert initial_again.status_code == 200 and initial_again.json()["unchanged"] is True
    assert initial_again.json()["event"] is None

    promote_unauth = api.post(f"{root}/promote", json={"version": 2})
    assert promote_unauth.status_code == 401
    promoted = api.post(f"{root}/promote", json={
        "version": 2, "expected_champion": 1, "reason": "Promotion XGBoost",
    }, headers=actor)
    assert promoted.status_code == 200, promoted.text
    body = promoted.json()
    assert body["from_version"] == 1 and body["to_version"] == 2
    assert body["unchanged"] is False and body["aliases"] == {"champion": 2, "previous": 1}
    assert body["event"]["action"] == "promote" and body["event"]["actor"] == "admin-t25"

    unchanged = api.post(f"{root}/promote", json={"version": 2}, headers=actor)
    assert unchanged.status_code == 200 and unchanged.json()["unchanged"] is True
    assert unchanged.json()["event"] is None

    for version, reason in ((3, "feature_version"), (4, "source")):
        refused = api.post(f"{root}/promote", json={"version": version}, headers=actor)
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "incompatible_features"
        assert reason in refused.json()["error"]["message"]
    stale = api.post(f"{root}/promote", json={"version": 2, "expected_champion": 1}, headers=actor)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "expected_champion_mismatch"

    incompatible_rollback = api.post(f"{root}/rollback", json={"to_version": 3}, headers=actor)
    assert incompatible_rollback.status_code == 409
    assert incompatible_rollback.json()["error"]["code"] == "incompatible_features"
    wrong_expected = api.post(f"{root}/rollback", json={"expected_champion": 1}, headers=actor)
    assert wrong_expected.status_code == 409 and wrong_expected.json()["error"]["code"] == "expected_champion_mismatch"

    rolled_back = api.post(f"{root}/rollback", json={
        "expected_champion": 2, "reason": "Retour arrière référence",
    }, headers=actor)
    assert rolled_back.status_code == 200, rolled_back.text
    rollback_body = rolled_back.json()
    assert rollback_body["from_version"] == 2 and rollback_body["to_version"] == 1
    assert rollback_body["compatibility"]["compatible"] is True
    assert rollback_body["aliases"] == {"champion": 1, "previous": 2}
    assert rollback_body["event"]["action"] == "rollback"

    detail = api.get(root, headers=actor).json()
    assert detail["aliases"] == {"champion": 1, "previous": 2}
    versions = {item["version"]: item for item in detail["versions"]}
    assert versions[1]["tags"]["lifecycle.champion_by"] == "admin-t25"
    assert versions[1]["tags"]["lifecycle.rollback_from"] == "2"
    assert versions[2]["tags"]["lifecycle.promoted_from"] == "1"
    events = api.get(f"{root}/events", headers=actor).json()
    assert events["meta"]["total"] == 7
    assert [item["action"] for item in events["items"][:3]] == ["rollback", "promote", "promote"]
    assert all(item["actor"] == "admin-t25" for item in events["items"])
    assert "content" not in str(events)

    with sqlite3.connect(tracking_db) as conn:
        aliases = dict(conn.execute(
            "SELECT alias, version FROM registered_model_aliases WHERE name='amex-default'"
        ).fetchall())
        assert aliases == {"champion": 1, "previous": 2}
        events_count = conn.execute(
            "SELECT count(*) FROM model_lifecycle_events WHERE registered_model='amex-default'"
        ).fetchone()[0]
        assert events_count == 7


def test_rollback_without_champion_or_previous_is_rejected(api, token_factory):
    actor = admin(token_factory)
    root = f"{BASE}/modele-neuf"
    assert api.post(f"{root}/versions", json={
        "run_id": RUN_REF, "artifact": "reference_logistique.joblib"}, headers=actor).status_code == 201
    missing_champion = api.post(f"{root}/rollback", json={}, headers=actor)
    assert missing_champion.status_code == 409
    assert missing_champion.json()["error"]["code"] == "champion_missing"
    assert api.post(f"{root}/promote", json={"version": 1}, headers=actor).status_code == 200
    no_previous = api.post(f"{root}/rollback", json={}, headers=actor)
    assert no_previous.status_code == 409
    assert no_previous.json()["error"]["code"] == "no_previous_version"
    already = api.post(f"{root}/rollback", json={"to_version": 1}, headers=actor)
    assert already.status_code == 409 and already.json()["error"]["code"] == "already_champion"


def test_tracking_uri_resolution():
    assert resolve_sqlite_tracking_uri("sqlite:///C:/tmp/tracking.db") == Path("C:/tmp/tracking.db")
    assert resolve_sqlite_tracking_uri("sqlite:////tmp/tracking.db") == Path("/tmp/tracking.db")
    assert resolve_sqlite_tracking_uri("tracking.db") == Path("tracking.db")
    with pytest.raises(LifecycleError) as postgres:
        resolve_sqlite_tracking_uri("postgresql://mlflow.example/db")
    assert postgres.value.code == "mlflow_unavailable"
    with pytest.raises(LifecycleError) as empty:
        resolve_sqlite_tracking_uri("")
    assert empty.value.code == "mlflow_unavailable"


def delete_version(tracking_db, version, model="amex-default"):
    """Même effet que ``MlflowClient.delete_model_version`` : la ligne reste, seule l'étape change ici.

    Le client masque aussi ``run_id`` et ``source`` ; ils sont gardés pour éprouver la recherche de rejeu.
    """
    with sqlite3.connect(tracking_db) as conn:
        conn.execute("UPDATE model_versions SET current_stage='Deleted_Internal' WHERE name=? AND version=?",
                     (model, version))
        conn.execute("DELETE FROM registered_model_aliases WHERE name=? AND version=?", (model, version))


def test_deleted_versions_are_ignored(api, tracking_db, registry, token_factory):
    root, actor = f"{BASE}/amex-default", admin(token_factory)
    register(registry, RUN_REF, "reference_logistique.joblib")
    register(registry, RUN_XGB, "model.ubj")
    registry.promote("amex-default", 1, actor="admin-core")
    delete_version(tracking_db, 2)

    assert [item["version"] for item in api.get(root, headers=actor).json()["versions"]] == [1]
    assert api.get(BASE, headers=actor).json()["items"][0]["version_count"] == 1
    refused = [
        api.post(f"{root}/promote", json={"version": 2}, headers=actor),
        api.post(f"{root}/rollback", json={"to_version": 2}, headers=actor),
        api.get(f"{root}/compare", params={"left": 1, "right": 2}, headers=actor),
        api.get(f"{root}/compare", params={"left": 2, "right": 1}, headers=actor),
    ]
    assert [item.status_code for item in refused] == [404] * 4
    assert {item.json()["error"]["code"] for item in refused} == {"version_not_found"}
    assert registry.get_model("amex-default")["aliases"] == {"champion": 1}
    assert registry.events("amex-default")["meta"]["total"] == 3


def test_reregistering_a_deleted_run_creates_a_new_number(api, tracking_db, registry, token_factory):
    root, actor = f"{BASE}/amex-default", admin(token_factory)
    register(registry, RUN_REF, "reference_logistique.joblib")
    register(registry, RUN_XGB, "model.ubj")
    delete_version(tracking_db, 2)

    body = {"run_id": RUN_XGB, "artifact": "model.ubj"}
    created = api.post(f"{root}/versions", json=body, headers=actor)
    assert created.status_code == 201, created.text
    assert created.json()["replayed"] is False and created.json()["version"]["version"] == 3
    replay = api.post(f"{root}/versions", json=body, headers=actor)
    assert replay.status_code == 200 and replay.json()["version"]["version"] == 3
    assert [item["version"] for item in registry.get_model("amex-default")["versions"]] == [1, 3]
    assert registry.list_models()["items"][0]["version_count"] == 2


def test_docker_image_embeds_every_imported_models_package():
    root = Path(__file__).resolve().parents[3]
    packages = set()
    for folder in ("app/backend/app", "app/agents"):
        for path in (root / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [f"models.{item.name}" for item in node.names] if node.module == "models" else [node.module]
                elif isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                else:
                    continue
                packages |= {name.split(".")[1] for name in names if name.startswith("models.")}
    assert {"offers", "segmentation", "lifecycle"} <= packages
    dockerfile = (root / "app/backend/Dockerfile").read_text(encoding="utf-8").splitlines()
    dockerignore = (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for package in sorted(packages):
        assert f"COPY models/{package} /repo/models/{package}" in dockerfile, package
        assert f"!models/{package}/**" in dockerignore, package
