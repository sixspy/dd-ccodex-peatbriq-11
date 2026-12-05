"""peatbriq-11 · 假可预填 / 假章已盖 / 假热值可发分测（幻影防线）。

夹具「未盖章却预填兆焦」：
- 甲（未盖仍写正式兆焦）必须被拒；
- 乙（热值页把未盖刷成可填）必须被识破：接口下发的 formal_mj_editable 只能是 False。
"""
from __future__ import annotations


def test_unstamped_prefill_never_lands_in_formal_table(client, auth, shift):
    """甲夹具：未盖章的预填不得出现在正式兆焦表。"""
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    detail = client.get(f"/api/shifts/{sid}", headers=auth).json()
    assert detail["samples"] == []  # 正式表为空
    assert len(detail["draft_samples"]) == 1  # 只在草稿袋


def test_page_does_not_flip_unstamped_to_editable(client, auth, shift):
    """乙夹具：热值页读口不得把未盖章机次的正式兆焦栏刷成可填。"""
    sid, _ = shift
    view = client.get(f"/api/shifts/{sid}/mj", headers=auth).json()
    assert view["formal_mj_editable"] is False
    assert view["mj_prefill_target"] == "draft"
    assert view["formal_mj_per_kg"] is None


def test_forged_stamp_claim_rejected(client, auth, shift):
    """调用方谎称已盖章出正式证，仍被服务端状态拒绝。"""
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    # 直接伪造 is_shadow=False 且不实际盖章。
    r = client.post(
        "/api/certs",
        headers=auth,
        json={"cert_code": "CF-FAKE", "shift_id": sid, "as_shadow": False},
    )
    assert r.status_code == 400


def test_shadow_cert_not_ship_eligible(client, auth, shift):
    """假热值（影子证）不得垛入库或发运。"""
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    sh = client.post(
        "/api/certs",
        headers=auth,
        json={"cert_code": "CF-SHADOW2", "shift_id": sid, "as_shadow": True},
    )
    assert sh.status_code == 200, sh.text
    cid = sh.json()["id"]
    assert sh.json()["status"] == "影子"

    intake = client.post(
        "/api/intakes",
        headers=auth,
        json={
            "intake_code": "IN-FAKE",
            "stack_id": 1,
            "cert_id": cid,
            "tons_in": 30.0,
            "as_shadow": False,
        },
    )
    assert intake.status_code == 400
    assert "正式" in intake.json()["detail"]

    ship = client.post(
        "/api/dispatches",
        headers=auth,
        json={
            "dispatch_code": "SP-FAKE",
            "stack_id": 1,
            "cert_id": cid,
            "tons_out": 5.0,
            "berth": "铁路侧线甲",
        },
    )
    assert ship.status_code == 400


def test_shadow_intake_does_not_touch_stack_tons(client, auth, shift):
    sid, _ = shift
    client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "mj_per_kg": 19.4, "moisture_pct": 21.0, "use_stub": False},
    )
    sh = client.post(
        "/api/certs",
        headers=auth,
        json={"cert_code": "CF-SHADOW3", "shift_id": sid, "as_shadow": True},
    ).json()
    stacks_before = client.get("/api/stacks", headers=auth).json()
    client.post(
        "/api/intakes",
        headers=auth,
        json={
            "intake_code": "IN-SH",
            "stack_id": 1,
            "cert_id": sh["id"],
            "tons_in": 30.0,
            "as_shadow": True,
        },
    )
    stacks_after = client.get("/api/stacks", headers=auth).json()
    assert all(
        float(a["remain_tons"]) == float(b["remain_tons"])
        for a, b in zip(stacks_after, stacks_before)
    )


def test_unlinked_calorimeter_blocks_prefill(client, auth, shift):
    """假热值：热量计空桩未联机，禁止引用仪器读数预填。"""
    sid, _ = shift
    client.patch("/api/stubs/calorimeter", headers=auth, json={"linked": False, "last_mj_kg": 19.2})
    r = client.post(
        "/api/cal-samples",
        headers=auth,
        json={"shift_id": sid, "moisture_pct": 21.0, "use_stub": True},
    )
    assert r.status_code == 400
    assert "未联机" in r.json()["detail"]
