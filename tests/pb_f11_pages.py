"""peatbriq-11 · 页巡：盖章页/热值页/发运页/总览页/登录页 口径巡检。

只读校验：页面能取到、关键提示语与闸门口径一致、不得出现“未盖章也能填正式兆焦”的诱导。
"""
from __future__ import annotations

PAGES = ["/login.html", "/index.html", "/calorific.html", "/press.html", "/ship.html"]
FORBIDDEN = [
    "正式兆焦可填",
    "未盖章即可出证",
]


def test_pages_serve(client):
    for p in PAGES:
        r = client.get(p)
        assert r.status_code == 200, (p, r.status_code)


def test_calorific_page_has_stamp_gate_copy(client):
    body = client.get("/calorific.html").text
    assert "合格章" not in body  # 页面骨架，逻辑在 app.js
    # 关键 JS 契约在 app.js
    js = client.get("/assets/app.js").text
    assert "未盖合格章" in js
    assert "正式栏拒绝任何预填" in js or "正式兆焦栏拒绝" in js or "只读空" in js
    assert "/stamp" in js
    assert "兆焦栏状态" in js


def test_assets_do_not_offer_formal_prefill(client):
    js = client.get("/assets/app.js").text
    for bad in FORBIDDEN:
        assert bad not in js


def test_ship_page_mentions_formal_gate(client):
    js = client.get("/assets/app.js").text
    # 发运页只列正式且达合格档的证。
    assert "c.grade === \"优燃\"" in js or "grade === \"合格\"" in js


def test_login_page_default_account(client):
    body = client.get("/login.html").text
    assert "briquer" in body
    assert "peat-demo" in body
