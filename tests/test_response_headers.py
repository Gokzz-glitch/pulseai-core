"""In-process checks with synthetic requests and no external services."""
from fastapi.testclient import TestClient
from main import app


def assert_private(response):
    for key, value in {"cache-control": "no-store", "x-content-type-options": "nosniff",
                       "referrer-policy": "no-referrer", "x-frame-options": "DENY"}.items():
        assert response.headers.get_list(key) == [value]


def test_private_json_and_errors():
    client = TestClient(app)
    for path, status in [("/health", 200), ("/api/no-such-fixture", 404)]:
        response = client.get(path)
        assert response.status_code == status
        assert_private(response)
        assert "default-src 'none'" in response.headers["content-security-policy"]
        assert isinstance(response.json(), dict)
