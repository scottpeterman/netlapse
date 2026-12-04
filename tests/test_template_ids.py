"""
Template Lab CRUD over the shipped template schema, where ``id`` is a plain
INT column that SQLite never fills. Templates created without an id used to
get NULL and could not be opened or edited ("template_id: NaN").
"""
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from netlapse.api.admin import router

BASE = "/api/v1/admin/templates"
SCHEMA = (
    'CREATE TABLE "templates"(id INT, cli_command TEXT, cli_content TEXT, '
    "textfsm_content TEXT, textfsm_hash TEXT, source TEXT, created TEXT)"
)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "tfsm_templates.db"
    conn = sqlite3.connect(path)
    conn.execute(SCHEMA)
    conn.execute("INSERT INTO templates (id, cli_command, textfsm_content) VALUES (7, 'arista_eos_show_clock', 'x')")
    # What New Template and add-scripts used to leave behind.
    conn.execute("INSERT INTO templates (cli_command, textfsm_content) VALUES ('arista_eos_show_bgp_neighbors', 'a')")
    conn.execute("INSERT INTO templates (cli_command, textfsm_content) VALUES ('arista_eos_show_bgp_summary', 'b')")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(router)
    app.state.config = {"parser": {"db_path": str(db)}}
    return TestClient(app)


def _ids(client):
    return {t["cli_command"]: t["id"] for t in client.get(BASE, params={"platform": "arista_eos"}).json()["templates"]}


def test_null_ids_repaired_and_editable(client):
    ids = _ids(client)
    assert all(isinstance(i, int) for i in ids.values())
    assert len(set(ids.values())) == 3
    assert ids["arista_eos_show_clock"] == 7
    tid = ids["arista_eos_show_bgp_neighbors"]
    assert tid > 7
    assert client.get(f"{BASE}/{tid}").json()["textfsm_content"] == "a"
    assert client.put(f"{BASE}/{tid}", json={"textfsm_content": "a2"}).json() == {"updated": True, "id": tid}
    assert client.get(f"{BASE}/{tid}").json()["textfsm_content"] == "a2"


def test_create_assigns_id_and_rejects_duplicates(client):
    r = client.post(BASE, json={"cli_command": "juniper_junos_show_bgp_neighbor", "textfsm_content": "j"})
    tid = r.json()["id"]
    assert isinstance(tid, int) and tid > 7
    assert client.get(f"{BASE}/{tid}").json()["cli_command"] == "juniper_junos_show_bgp_neighbor"
    dup = client.post(BASE, json={"cli_command": "juniper_junos_show_bgp_neighbor", "textfsm_content": "j"})
    assert dup.status_code == 409


def test_update_missing_is_404(client):
    assert client.put(f"{BASE}/99999", json={"textfsm_content": "z"}).status_code == 404