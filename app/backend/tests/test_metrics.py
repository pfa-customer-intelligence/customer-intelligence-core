from fastapi.testclient import TestClient

from app.main import app


def test_metrics_use_route_template():
    client = TestClient(app)
    client.get("/api/v1/health")
    client.get("/api/v1/customers/secret-id-123")
    body = client.get("/metrics").text
    assert 'ci_api_requests_total{method="GET",route="/api/v1/health",status="200"}' in body
    assert "secret-id-123" not in body
