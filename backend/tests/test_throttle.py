from app.config import get_settings
from app.security import throttle

from .conftest import auth_headers, create_user


def test_requests_are_limited_per_person_and_per_address(client, monkeypatch):
    monkeypatch.setenv("CROSSSIGHT_API_RATE_PER_MINUTE", "5")
    get_settings.cache_clear()
    monkeypatch.setattr(throttle.time, "time", lambda: 6000.0)
    monkeypatch.setattr(throttle, "_minute", 0)
    other = auth_headers(create_user(client.tenant_id, "b@acme.example.com", "read_only_auditor"))
    assert [client.get("/api/incidents").status_code for _ in range(6)] == [200] * 5 + [429]
    r = client.get("/api/incidents", headers={"Origin": "http://localhost:3000"})
    assert r.headers["retry-after"] == "60" and "access-control-allow-origin" in r.headers  # the browser may read the message
    assert client.get("/api/incidents", headers=other).status_code == 200  # a colleague isn't affected
    # Made-up tokens don't give a fresh count each.
    assert [client.get("/api/incidents", headers={"Authorization": f"Bearer x{i}"}).status_code for i in range(6)] == [401] * 5 + [429]
    assert all(client.get("/api/health").status_code == 200 for _ in range(8))
    assert client.post("/api/ingest/v1/logs").status_code != 429
    monkeypatch.setattr(throttle.time, "time", lambda: 6060.0)
    assert client.get("/api/incidents").status_code == 200
