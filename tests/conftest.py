"""测试夹具：独立临时库。"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test_peatbriq.db"
    monkeypatch.setenv("PEATBRIQ_DB", str(db_path))
    import app as app_mod
    import backend.identity as identity

    app_mod._CONN = None
    identity._TOKENS.clear()
    with TestClient(app_mod.app) as c:
        yield c
    app_mod._CONN = None
    identity._TOKENS.clear()


@pytest.fixture()
def auth(client):
    r = client.post("/api/login", json={"login_name": "briquer", "password": "peat-demo"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def shift(client, auth):
    """建一个已结批、未盖章的机次，返回 (shift_id, shift_code)。"""
    client.patch("/api/stubs/moisture", headers=auth, json={"linked": True, "last_pct": 24.5})
    client.patch("/api/stubs/calorimeter", headers=auth, json={"linked": True, "last_mj_kg": 19.2})
    reg = client.post(
        "/api/ledgers",
        headers=auth,
        json={"ledger_code": "CL-STAMP", "pit_id": 2, "wet_tons": 12.0, "fibre_grade": "藓丘"},
    )
    assert reg.status_code == 200, reg.text
    rack = client.post(
        "/api/racks",
        headers=auth,
        json={
            "rack_code": "DR-STAMP",
            "drying_mode": "棚内翻晒",
            "ledger_ids": [reg.json()["id"]],
            "note": "",
        },
    )
    assert rack.status_code == 200, rack.text
    rack_id = rack.json()["id"]
    assert client.post(
        "/api/dry-readings", headers=auth, json={"rack_id": rack_id, "use_stub": True}
    ).status_code == 200
    assert client.post(f"/api/racks/{rack_id}/close", headers=auth).status_code == 200
    sh = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-STAMP",
            "machine_id": 1,
            "rack_ids": [rack_id],
            "brick_plan": 300,
            "note": "",
        },
    )
    assert sh.status_code == 200, sh.text
    sid = sh.json()["id"]
    assert client.patch(
        f"/api/shifts/{sid}/bricks", headers=auth, json={"brick_count": 320}
    ).status_code == 200
    assert client.post(f"/api/shifts/{sid}/batch", headers=auth).status_code == 200
    return sid, "SH-STAMP"