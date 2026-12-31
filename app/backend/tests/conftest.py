import os
import time
from pathlib import Path
import duckdb
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

# Configure test settings before importing the app.
os.environ.setdefault("AUTH_DISABLED", "false")
os.environ.setdefault("OIDC_ISSUER_URL", "http://keycloak.test/realms/customer-intelligence")
os.environ.setdefault("OIDC_AUDIENCE", "customer-intelligence-api")
os.environ.setdefault("OIDC_JWKS_URL", "http://keycloak.test/realms/customer-intelligence/protocol/openid-connect/certs")
os.environ.setdefault("OIDC_CLIENT_ID", "customer-intelligence-app")

from app.core.config import get_settings  # noqa: E402
from app.core import security  # noqa: E402
from app.main import app  # noqa: E402


def pytest_configure(config):
    config.addinivalue_line("markers", "ollama: test réel contre Ollama local, ignoré sauf RUN_OLLAMA=1")


@pytest.fixture(scope="session")
def rsa_keys():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    return private_key, public_key


@pytest.fixture(autouse=True)
def clear_settings_cache():
    get_settings.cache_clear()
    security._verifier = None
    yield
    get_settings.cache_clear()
    security._verifier = None


class StubPyJWKClient:
    """Stands in for jwt.PyJWKClient: serves the test RSA public key without any network call."""

    public_jwk: dict[str, Any] = {}
    unavailable = False

    def __init__(self, uri: str, *args: Any, **kwargs: Any):
        self.uri = uri

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        # Same header parsing as the real client, so malformed tokens fail the same way.
        jwt.get_unverified_header(token)
        if self.unavailable:
            raise jwt.PyJWKClientConnectionError(f'Fail to fetch data from the url, err: "{self.uri}"')
        return jwt.PyJWK(self.public_jwk)


@pytest.fixture()
def jwks_client(rsa_keys, monkeypatch):
    _, public_key = rsa_keys
    public_jwk = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    public_jwk.update({"alg": "RS256", "use": "sig"})
    monkeypatch.setattr(StubPyJWKClient, "public_jwk", public_jwk)
    monkeypatch.setattr(StubPyJWKClient, "unavailable", False)
    # Only the JWKS client is replaced: security.JWKSVerifier itself runs unchanged.
    monkeypatch.setattr(security.jwt, "PyJWKClient", StubPyJWKClient)
    return StubPyJWKClient


@pytest.fixture(scope="session")
def gold_fixture(tmp_path_factory):
    path = tmp_path_factory.mktemp("gold") / "fixture.duckdb"
    with duckdb.connect(str(path)) as db:
        for schema in ("gold", "publish", "ingestion", "app_read"):
            db.execute(f"CREATE SCHEMA {schema}")
        db.execute("CREATE TABLE ingestion.batches (batch_pk bigint, source varchar, batch_id varchar, origin varchar, status varchar, rows_loaded bigint)")
        db.execute("CREATE TABLE publish.published_batch (source varchar, batch_id varchar, batch_pk bigint, published_at timestamptz)")
        for index, source in enumerate(("telco", "kkbox", "amex", "bank"), 1):
            origin = "synthetic" if source == "telco" else "observed"
            db.execute("INSERT INTO ingestion.batches VALUES (?, ?, ?, ?, 'succeeded', 10)", [index, source, f"{source}-r1", origin])
            db.execute("INSERT INTO publish.published_batch VALUES (?, ?, ?, CURRENT_TIMESTAMP)", [source, f"{source}-r1", index])
        db.execute("CREATE VIEW publish.v_published_batches AS SELECT source,batch_id,batch_pk FROM publish.published_batch")
        common = "customer_key varchar, batch_id varchar, _source varchar, _row_number bigint"
        services = ["phone_service", "multiple_lines", "internet_service", "online_security", "online_backup", "device_protection_plan", "premium_tech_support", "streaming_tv", "streaming_movies", "streaming_music", "unlimited_data"]
        db.execute(f"""CREATE TABLE gold.gold_telco_customers ({common}, contract varchar, tenure_in_months integer,
            monthly_charge double, churn integer, senior_citizen integer, {','.join(f'{s} integer' for s in services)})""")
        for idx, key, charge, churn in [(1, "0001", 50, 1), (2, "0002", None, 0), (3, "zero", 0, 0)]:
            db.execute(f"INSERT INTO gold.gold_telco_customers VALUES ({','.join('?' for _ in range(20))})", [f"telco:{key}", "telco-r1", "telco", idx, "One Year", idx*12, charge, churn, 0, *([1]*11)])
        db.execute(f"CREATE TABLE gold.gold_kkbox_members ({common}, registration_init_time timestamp, registered_via integer, msno varchar)")
        db.execute("INSERT INTO gold.gold_kkbox_members VALUES ('kkbox:0001','kkbox-r1','kkbox',1,'2016-01-01',9,'0001'), ('kkbox:with/slash','kkbox-r1','kkbox',2,NULL,NULL,'with/slash')")
        db.execute(f"CREATE TABLE gold.gold_kkbox_train ({common}, is_churn integer)")
        db.execute("INSERT INTO gold.gold_kkbox_train VALUES ('kkbox:0001','kkbox-r1','kkbox',1,1), ('kkbox:with/slash','kkbox-r1','kkbox',2,0)")
        db.execute(f"CREATE TABLE gold.gold_kkbox_transactions ({common}, transaction_date timestamp, membership_expire_date timestamp, actual_amount_paid double, _batch_pk bigint DEFAULT 2)")
        db.execute("INSERT INTO gold.gold_kkbox_transactions (customer_key, batch_id, _source, _row_number, transaction_date, membership_expire_date, actual_amount_paid) VALUES ('kkbox:0001','kkbox-r1','kkbox',1,'2017-02-01','2017-03-01',100), ('kkbox:0001','kkbox-r1','kkbox',2,'2017-03-01','2017-04-01',110)")
        db.execute(f"CREATE TABLE gold.gold_kkbox_user_logs ({common}, date timestamp, total_secs double, _batch_pk bigint DEFAULT 2)")
        db.execute("INSERT INTO gold.gold_kkbox_user_logs (customer_key, batch_id, _source, _row_number, date, total_secs) VALUES ('kkbox:0001','kkbox-r1','kkbox',1,'2017-02-01',30), ('kkbox:0001','kkbox-r1','kkbox',2,'2017-03-01',60), ('kkbox:0001','kkbox-r1','kkbox',3,'2017-03-03',90)")
        db.execute(f"CREATE TABLE gold.gold_amex_labels ({common}, target integer)")
        db.execute("INSERT INTO gold.gold_amex_labels VALUES ('amex:0001','amex-r1','amex',1,1)")
        db.execute(f"CREATE TABLE gold.gold_amex_statements ({common}, s_2 timestamp, _batch_pk bigint DEFAULT 3)")
        db.execute("INSERT INTO gold.gold_amex_statements (customer_key, batch_id, _source, _row_number, s_2) VALUES ('amex:0001','amex-r1','amex',1,'2018-02-01'), ('amex:0001','amex-r1','amex',2,'2018-03-01')")
        db.execute(f"CREATE TABLE gold.gold_bank_customers ({common})")
        db.execute("INSERT INTO gold.gold_bank_customers VALUES ('bank:ttrs:0001','bank-r1','bank',1)")
        db.execute(f"CREATE TABLE gold.gold_bank_transactions ({common}, transaction_date timestamp, amount_raw integer, currency varchar, merchant_category_code integer, _batch_pk bigint DEFAULT 4)")
        db.execute("INSERT INTO gold.gold_bank_transactions (customer_key, batch_id, _source, _row_number, transaction_date, amount_raw, currency, merchant_category_code) VALUES ('bank:ttrs:0001','bank-r1','bank',1,'2020-01-01',100,NULL,1), ('bank:ttrs:0001','bank-r1','bank',2,'2020-02-01',0,NULL,2)")
        dictionary = Path(__file__).resolve().parents[3] / "pipelines/dbt/seeds/indicator_dictionary.csv"
        db.execute("CREATE TABLE gold.gold_indicator_dictionary AS SELECT * FROM read_csv_auto(?)", [str(dictionary)])
        from app.model_metrics import SCHEMA
        db.execute(SCHEMA)
        db.execute("""INSERT INTO app_read.model_metrics VALUES
            ('telco:0001','telco','telco-r1','revenue_clv','2020-01-01',120.5,NULL,'source','12 mois','v1','synthetic',NULL,'{}'),
            ('telco:0001','telco','telco-old','survival_3m','2020-01-01',0.5,NULL,'ratio','3 mois','v1','synthetic',NULL,'{}'),
            ('kkbox:0001','kkbox','kkbox-r1','churn_probability','2017-03-01',0.8,'1','ratio','30 jours après expiration','v1','observed',NULL,'{"shap_log_odds":{"usage":0.5}}'),
            ('kkbox:0001','kkbox','kkbox-r1','revenue_clv','2017-03-01',NULL,NULL,'source',NULL,'v1','observed','no_current_subscription','{}')""")
    return path


@pytest.fixture()
def client(jwks_client, gold_fixture, monkeypatch):
    monkeypatch.setenv("GOLD_DUCKDB_PATH", str(gold_fixture))
    monkeypatch.delenv("GOLD_DATABASE_URL", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "test")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c


def make_token(rsa_keys, *, sub="user-1", roles=None, scopes=None, audience=None, issuer=None, expired=False, extra=None):
    private_key, _ = rsa_keys
    now = int(time.time())
    payload = {
        "sub": sub,
        "preferred_username": sub,
        "email": f"{sub}@example.test",
        "iss": issuer or "http://keycloak.test/realms/customer-intelligence",
        "aud": audience or "customer-intelligence-api",
        "iat": now - 60,
        "exp": now - 10 if expired else now + 300,
        "realm_access": {"roles": roles or []},
        "data_scopes": scopes or [],
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, private_key, algorithm="RS256")


@pytest.fixture()
def token_factory(rsa_keys):
    def _factory(**kwargs):
        return make_token(rsa_keys, **kwargs)
    return _factory


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
