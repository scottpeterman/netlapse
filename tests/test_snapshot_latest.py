"""GET /devices/{id}/snapshots/latest: include=raw|parsed, gzip for big bodies."""

from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.testclient import TestClient

from netlapse.api.native import router
from netlapse.storage.backend import Snapshot
from netlapse.storage.file_backend import FileBackend

DEV = {"id": 7, "name": "qfx.iad1", "site_slug": "iad1"}


class _DB:
    def get_device_by_id(self, i):
        return DEV if i == 7 else None


@pytest.fixture
def client(tmp_path):
    s = FileBackend(tmp_path / "data")
    s.initialize()
    recs = [{"PREFIX": f"10.{i // 256}.{i % 256}.0/24", "NEXT_HOP": ["209.50.158.160", "209.50.158.162"]}
            for i in range(3000)]
    s.store(Snapshot(device="qfx.iad1", site="iad1", capture_type="routes", command="show route",
                     raw_text="10.7.6.0/24 *[BGP/170]\n" * 5000, parsed_data={"records": recs},
                     collected_at=datetime(2026, 12, 9, 16, 58)))
    app = FastAPI()
    app.add_middleware(GZipMiddleware, minimum_size=64 * 1024, compresslevel=5)
    app.include_router(router)
    app.state.db = _DB()
    app.state.storage = s
    return TestClient(app)


def test_include_parts(client):
    url = "/api/v1/devices/7/snapshots/latest"
    both = client.get(url, params={"capture_type": "routes"}).json()
    assert both["raw_text"] and len(both["parsed_data"]["records"]) == 3000 and both["has_parsed"]
    parsed = client.get(url, params={"capture_type": "routes", "include": "parsed"}).json()
    assert parsed["raw_text"] is None and len(parsed["parsed_data"]["records"]) == 3000
    assert parsed["command"] == "show route" and parsed["collected_at"].startswith("2026-12-09")
    raw = client.get(url, params={"capture_type": "routes", "include": "raw"}).json()
    assert raw["parsed_data"] is None and raw["raw_text"].startswith("10.7.6.0/24") and raw["has_parsed"]
    assert client.get(url, params={"capture_type": "routes", "include": "bogus"}).status_code == 400
    assert client.get("/api/v1/devices/8/snapshots/latest").status_code == 404


def test_big_bodies_are_gzipped_when_asked(client):
    url = "/api/v1/devices/7/snapshots/latest?capture_type=routes"
    r = client.get(url, headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    r = client.get(url, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in r.headers and r.json()["parsed_data"]
