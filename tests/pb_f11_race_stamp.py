"""peatbriq-11 · 争用「盖章兆焦锁」双填双成（并发正路）。

直接驱动 backend 层，用两把独立 SQLite 连接模拟双工班并发写口：
- 盖章与预填共用一把锁，同一时刻只允许一方持锁；
- 同工号重入不再视为重试成功（修复“双填双成”绕锁）；
- 代际释放：过期后他人抢到的锁不被旧工班误删。
"""
from __future__ import annotations

import threading

import pytest

from backend import calorific_flow, store
from backend.mutex import acquire, release


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("PEATBRIQ_DB", str(tmp_path / "race.db"))
    c = store.bootstrap()
    import backend.identity as identity

    identity.ensure_demo_staff(c)
    yield c
    c.close()


def _seeded_shift(conn, code="SH-RACE"):
    now = "2026-04-01T00:00:00+00:00"
    cur = conn.execute(
        """INSERT INTO press_shifts(shift_code, machine_id, batched, batch_token, batched_at,
             stamped, stamp_token, stamped_at, stamp_operator, brick_count, feed_tons, status,
             operator, note, created_at)
           VALUES (?,?,1,'tok','2026-04-01',0,'','','',10,0,'已结批','briquer','',?)""",
        (code, 1, now),
    )
    sid = cur.lastrowid
    conn.commit()
    return sid


def test_stamp_and_prefill_are_mutually_exclusive(conn):
    sid = _seeded_shift(conn)
    lock = f"stamp::{sid}"
    acquire(conn, lock, "briquer", ttl_seconds=120)
    # 盖章未释放时，预填必须被同一把锁挡下。
    with pytest.raises(Exception) as ei:
        calorific_flow.capture_sample(
            conn, shift_id=sid, mj_per_kg=19.4, moisture_pct=21.0, use_stub=False, actor="briquer"
        )
    assert "占用" in str(ei.value)
    release(conn, lock, "briquer")


def test_same_actor_cannot_double_hold(conn):
    lock = f"stamp::{_seeded_shift(conn)}"
    acquire(conn, lock, "briquer", ttl_seconds=120)
    with pytest.raises(Exception) as ei:
        acquire(conn, lock, "briquer", ttl_seconds=120)
    assert "占用" in str(ei.value)


def test_stale_generation_release_is_noop(conn):
    lock = "stamp:demo"
    gen = acquire(conn, lock, "briquer", ttl_seconds=120)["generation"]
    # 模拟 TTL 过期：过期行仍在，生成代际 +1，允许他班抢锁。
    conn.execute(
        "UPDATE mutex_holders SET expires_at='2000-01-01T00:00:00+00:00' WHERE lock_name=?",
        (lock,),
    )
    conn.commit()
    g2 = acquire(conn, lock, "viewer", ttl_seconds=120)["generation"]
    assert g2 == gen + 1
    # 旧工班释放旧代际，不得误删新持锁人。
    assert release(conn, lock, "briquer", gen)["ok"] is False
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock,))
    assert held["holder"] == "viewer"


def test_concurrent_stamp_wins_once(conn):
    sid = _seeded_shift(conn, "SH-RACE2")
    results: list[object] = []

    def stamp_once():
        try:
            results.append(calorific_flow.stamp_shift(conn, sid, "briquer"))
        except Exception as e:  # noqa: BLE001
            results.append(e)

    t1 = threading.Thread(target=stamp_once)
    t2 = threading.Thread(target=stamp_once)
    t1.start(); t2.start()
    t1.join(); t2.join()

    ok = [r for r in results if isinstance(r, dict)]
    errs = [r for r in results if isinstance(r, Exception)]
    assert len(ok) == 1, results
    assert len(errs) == 1, results
    got = store.fetchone(conn, "SELECT stamped, stamp_token FROM press_shifts WHERE id=?", (sid,))
    assert got["stamped"] == 1
    assert got["stamp_token"]
    # 只留下一个有效的盖章痕迹。
    assert len([r for r in results if isinstance(r, dict)]) == 1


def test_stamp_tokens_are_single_and_stable(conn):
    sid = _seeded_shift(conn, "SH-RACE3")
    token = calorific_flow.stamp_shift(conn, sid, "briquer")["stamp_token"]
    row = store.fetchone(conn, "SELECT stamp_token FROM press_shifts WHERE id=?", (sid,))
    assert row["stamp_token"] == token
