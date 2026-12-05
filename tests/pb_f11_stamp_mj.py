"""peatbriq-11 · 合格章未盖前兆焦栏禁预填（正路）。"""
from __future__ import annotations


def _mj(client, auth, sid):
    r = client.get(f"/api/shifts/{sid}/mj", headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def test_prefill_goes_to_draft_not_formal(client, auth, shift):
    sid, _ = shift
    before = _mj(client, auth, sid)
    assert before["stamped"] is False
    assert before["formal_mj_editable"] is False
    assert before["formal_mj_per_kg"] is None
    assert before["mj_prefill_target"] == "draft"

    r = client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "手工"

    after = _mj(client, auth, sid)
    # 草稿袋有值，正式栏仍为空。
    assert after["draft_count"] == 1
    assert after["draft"][0]["mj_per_kg"] == 19.4
    assert after["formal_sample_count"] == 0
    assert after["formal_mj_per_kg"] is None
    assert after["formal_mj_editable"] is False


def test_no_formal_cert_while_unstamped(client, auth, shift):
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    r = client.post(
        "/api/certs",
        headers=auth,
        json={"cert_code": "CF-NOSTAMP", "shift_id": sid, "as_shadow": False},
    )
    assert r.status_code == 400
    assert "未盖" in r.json()["detail"]


def test_shadow_cert_uses_draft_pouch(client, auth, shift):
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    r = client.post(
        "/api/certs",
        headers=auth,
        json={"cert_code": "CF-SHADOW", "shift_id": sid, "as_shadow": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "影子"
    assert r.json()["is_shadow"] == 1


def test_stamp_promotes_draft_atomically(client, auth, shift):
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.8, "moisture_pct": 21.5, "use_stub": False},
    )
    pre = _mj(client, auth, sid)
    assert pre["formal_sample_count"] == 0 and pre["draft_count"] == 2

    st = client.post(f"/api/shifts/{sid}/stamp", headers=auth)
    assert st.status_code == 200, st.text
    assert st.json()["promoted_drafts"] == 2

    post = _mj(client, auth, sid)
    assert post["stamped"] is True
    assert post["formal_sample_count"] == 2
    assert post["draft_count"] == 0  # 草稿袋已清空，无残留
    assert post["formal_mj_editable"] is True
    # 正式均值为两条草稿的均值，来源标“盖章灌入”。
    assert abs(post["formal_mj_per_kg"] - (19.4 + 19.8) / 2) < 1e-6
    samples = client.get(f"/api/shifts/{sid}", headers=auth).json()["samples"]
    assert all(s["source"] == "盖章灌入" for s in samples)


def test_formal_cert_after_stamp(client, auth, shift):
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.5, "moisture_pct": 21.0, "use_stub": False},
    )
    assert client.post(f"/api/shifts/{sid}/stamp", headers=auth).status_code == 200
    r = client.post(
        "/api/certs",
        headers=auth,
        json={"cert_code": "CF-FORMAL", "shift_id": sid, "as_shadow": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "正式"


def test_cannot_prefill_after_stamp(client, auth, shift):
    sid, _ = shift
    assert client.post(f"/api/shifts/{sid}/stamp", headers=auth).status_code == 200
    r = client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 20.0, "moisture_pct": 21.0, "use_stub": False},
    )
    assert r.status_code == 400
    assert "草稿" in r.json()["detail"]


def test_double_stamp_rejected(client, auth, shift):
    sid, _ = shift
    assert client.post(f"/api/shifts/{sid}/stamp", headers=auth).status_code == 200
    r = client.post(f"/api/shifts/{sid}/stamp", headers=auth)
    assert r.status_code == 400
    assert "重复" in r.json()["detail"]
