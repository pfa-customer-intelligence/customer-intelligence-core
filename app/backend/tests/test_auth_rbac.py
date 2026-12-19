from tests.conftest import auth_header


def test_missing_token_is_rejected(client):
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_token"


def test_invalid_token_is_rejected(client):
    response = client.get("/api/v1/auth/me", headers=auth_header("not-a-jwt"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


def test_expired_token_is_rejected(client, token_factory):
    token = token_factory(roles=["analyst"], scopes=["source:telco"], expired=True)
    response = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "token_expired"


def test_wrong_audience_is_rejected(client, token_factory):
    token = token_factory(roles=["analyst"], scopes=["source:telco"], audience="wrong-aud")
    response = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_audience"


def test_valid_token_returns_identity(client, token_factory):
    token = token_factory(sub="alice", roles=["analyst"], scopes=["source:telco"])
    response = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert response.status_code == 200
    body = response.json()
    assert body["subject"] == "alice"
    assert body["roles"] == ["analyst"]
    assert body["scopes"] == ["source:telco"]


def test_role_forbidden_is_rejected_by_backend(client, token_factory):
    token = token_factory(roles=["analyst"], scopes=["*"])
    response = client.get("/api/v1/admin/config", headers=auth_header(token))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_role"


def test_admin_role_can_access_admin_endpoint(client, token_factory):
    token = token_factory(roles=["admin"], scopes=["*"])
    response = client.get("/api/v1/admin/config", headers=auth_header(token))
    assert response.status_code == 200


def test_scope_forbidden_is_rejected_by_backend(client, token_factory):
    # Analyst can access customers route by role, but not this source scope.
    token = token_factory(roles=["analyst"], scopes=["source:telco"])
    response = client.get("/api/v1/customers?source=kkbox", headers=auth_header(token))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_scope"


def test_scope_allowed_for_authorized_source(client, token_factory):
    token = token_factory(roles=["analyst"], scopes=["source:telco"])
    response = client.get("/api/v1/customers?source=telco", headers=auth_header(token))
    assert response.status_code == 200


def test_customer_detail_scope_is_enforced(client, token_factory):
    token = token_factory(roles=["manager"], scopes=["source:telco"])
    ok = client.get("/api/v1/customers/telco:0001", headers=auth_header(ok_token := token_factory(roles=["manager"], scopes=["source:telco"])))
    denied = client.get("/api/v1/customers/kkbox:0001", headers=auth_header(token))
    assert ok.status_code == 200
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "forbidden_scope"


def test_standard_oauth_scope_claim_is_not_read(client, token_factory):
    token = token_factory(sub="bob", roles=["analyst"], extra={"scope": "openid source:telco"})
    response = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert response.status_code == 200
    assert response.json()["scopes"] == []


def test_jwks_unavailable_returns_503(client, jwks_client, monkeypatch, token_factory):
    monkeypatch.setattr(jwks_client, "unavailable", True)
    token = token_factory(roles=["analyst"], scopes=["source:telco"])
    response = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_service_unavailable"
