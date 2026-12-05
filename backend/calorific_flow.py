"""热值检定采样与正式出证。"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from backend import store
from backend import calorimeter_stub
from backend import press_batch_flow
from backend.mutex import acquire, release, require_holder
from backend.policy import (
    PolicyError,
    assert_shift_batched,
    assert_mj_draft_open,
    grade_from_mj,
)


def list_samples(conn, shift_id: int) -> list[dict]:
    return store.fetchall(
        conn,
        "SELECT * FROM calorific_samples WHERE shift_id=? ORDER BY seq",
        (shift_id,),
    )


def list_draft_samples(conn, shift_id: int) -> list[dict]:
    """草稿兆焦袋：未盖章机次的预填值，禁止作正式出证依据。"""
    return store.fetchall(
        conn,
        "SELECT * FROM mj_draft_samples WHERE shift_id=? ORDER BY seq",
        (shift_id,),
    )


def draft_view(conn, shift_id: int) -> dict:
    """热值页/机次详情读口：正式兆焦栏 + 草稿袋分离呈现。"""
    shift = press_batch_flow.get_shift(conn, shift_id)
    if not shift:
        raise LookupError("机次不存在")
    formal = list_samples(conn, shift_id)
    draft = list_draft_samples(conn, shift_id)
    stamped = bool(shift.get("stamped"))
    if stamped:
        mj = sum(float(s["mj_per_kg"]) for s in formal) / len(formal) if formal else None
        moist = sum(float(s["moisture_pct"]) for s in formal) / len(formal) if formal else None
    else:
        # 未盖章：正式兆焦栏必须为空，不得把草稿值冒充正式。
        mj = None
        moist = None
    return {
        "shift_id": shift_id,
        "stamped": stamped,
        "stamp_token": shift.get("stamp_token") or "",
        "formal_mj_per_kg": round(mj, 3) if mj is not None else None,
        "formal_moisture_pct": round(moist, 2) if moist is not None else None,
        "formal_sample_count": len(formal),
        "formal_mj_editable": stamped,
        "draft": draft,
        "draft_count": len(draft),
        # 热值页据此决定兆焦栏是否可填：未盖章只能填草稿袋。
        "mj_prefill_target": "draft" if not stamped else "formal",
    }


def list_certs(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT c.*, s.shift_code, s.batched, s.batch_token
        FROM calorific_certs c
        JOIN press_shifts s ON s.id=c.shift_id
        ORDER BY c.id DESC
        """,
    )


def get_cert(conn, cert_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT c.*, s.shift_code, s.batched, s.batch_token
        FROM calorific_certs c
        JOIN press_shifts s ON s.id=c.shift_id
        WHERE c.id=?
        """,
        (cert_id,),
    )


def capture_sample(
    conn,
    *,
    shift_id: int,
    mj_per_kg: float | None,
    moisture_pct: float,
    use_stub: bool,
    actor: str,
) -> dict:
    shift = press_batch_flow.get_shift(conn, shift_id)
    if not shift:
        raise LookupError("机次不存在")
    # 未盖章：预填只进草稿兆焦袋；已盖章：正式栏已锁，禁止再预填。
    assert_mj_draft_open(shift)
    if use_stub:
        mj = calorimeter_stub.require_reading(conn)
        source = "热量计"
    else:
        if mj_per_kg is None:
            raise PolicyError("未联机时须手工录入热值")
        mj = float(mj_per_kg)
        source = "手工"
    # 预填与盖章互斥：盖章持同一把「盖章兆焦锁」，防预填在章落库后灌进正式栏。
    lock_name = f"stamp::{shift_id}"
    acquired = acquire(conn, lock_name, actor)
    try:
        require_holder(conn, lock_name, actor)
        shift = press_batch_flow.get_shift(conn, shift_id)
        assert_mj_draft_open(shift)
        rows = list_draft_samples(conn, shift_id)
        seq = len(rows) + 1
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO mj_draft_samples(shift_id, seq, mj_per_kg, moisture_pct, source, captured_at)
               VALUES (?,?,?,?,?,?)""",
            (shift_id, seq, mj, moisture_pct, source, now),
        )
        store.write_journal(
            conn,
            actor,
            "cal.draft_sample",
            f"shift:{shift_id}",
            {"seq": seq, "mj": mj},
        )
        conn.commit()
        return store.fetchone(
            conn,
            "SELECT * FROM mj_draft_samples WHERE shift_id=? AND seq=?",
            (shift_id, seq),
        )
    finally:
        release(conn, lock_name, actor, acquired["generation"])


def _promote_drafts(conn, shift_id: int, actor: str) -> int:
    """盖章时把草稿兆焦袋原子灌入正式兆焦栏。调用方须持「盖章兆焦锁」且机次已盖。"""
    join_drafts = list_draft_samples(conn, shift_id)
    if not join_drafts:
        return 0
    existing = list_samples(conn, shift_id)
    base = len(existing)
    now = datetime.now(timezone.utc).isoformat()
    for i, d in enumerate(join_drafts, start=1):
        conn.execute(
            """INSERT INTO calorific_samples(shift_id, seq, mj_per_kg, moisture_pct, source, captured_at)
               VALUES (?,?,?,?,?,?)""",
            (shift_id, base + i, d["mj_per_kg"], d["moisture_pct"], "盖章灌入", now),
        )
    conn.execute("DELETE FROM mj_draft_samples WHERE shift_id=?", (shift_id,))
    store.write_journal(
        conn,
        actor,
        "cal.promote_draft",
        f"shift:{shift_id}",
        {"promoted": len(join_drafts)},
    )
    return len(join_drafts)


def issue_cert(
    conn,
    *,
    cert_code: str,
    shift_id: int,
    as_shadow: bool,
    actor: str,
) -> dict:
    shift = press_batch_flow.get_shift(conn, shift_id)
    if not shift:
        raise LookupError("机次不存在")
    if as_shadow:
        # 影子证可试算，但只能吃草稿兆焦袋；不得盖正式章的号，也不进正式栏。
        drafts = list_draft_samples(conn, shift_id)
        formal = list_samples(conn, shift_id)
        if not drafts and not formal:
            raise PolicyError("尚无热值样，禁止出证")
        pool = drafts if drafts else formal
    else:
        assert_shift_batched(shift)
        if not shift.get("stamped"):
            raise PolicyError("压砖机次未盖合格章，禁止出具正式热值证")
        pool = list_samples(conn, shift_id)
        if not pool:
            raise PolicyError("尚无热值样，禁止出证")

    mj = sum(float(s["mj_per_kg"]) for s in pool) / len(pool)
    moist = sum(float(s["moisture_pct"]) for s in pool) / len(pool)
    grade = grade_from_mj(mj, moist)
    now = datetime.now(timezone.utc).isoformat()
    status = "影子" if as_shadow else "正式"
    lock_name = f"cert:{shift_id}"
    gen = None

    if not as_shadow:
        acquired = acquire(conn, lock_name, actor)
        gen = acquired["generation"]
    try:
        if not as_shadow:
            require_holder(conn, lock_name, actor)
        cur = conn.execute(
            """INSERT INTO calorific_certs(
                 cert_code, shift_id, grade, mj_per_kg, moisture_pct,
                 is_shadow, status, operator, created_at
               ) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                cert_code,
                shift_id,
                grade,
                round(mj, 3),
                round(moist, 2),
                1 if as_shadow else 0,
                status,
                actor,
                now,
            ),
        )
        cid = cur.lastrowid
        store.write_journal(
            conn,
            actor,
            "cal.cert",
            f"cert:{cid}",
            {"grade": grade, "shadow": as_shadow},
        )
        conn.commit()
        return get_cert(conn, cid)
    finally:
        if not as_shadow:
            release(conn, lock_name, actor, gen)


def stamp_shift(conn, shift_id: int, actor: str) -> dict:
    """盖合格章：盖章事件与兆焦正式栏灌入同事务。未盖章不得走正式兆焦。"""
    shift = press_batch_flow.get_shift(conn, shift_id)
    if not shift:
        raise LookupError("机次不存在")
    if not shift.get("batched"):
        raise PolicyError("压砖机次未结批，禁止盖合格章")
    lock_name = f"stamp::{shift_id}"
    acquired = acquire(conn, lock_name, actor)
    gen = acquired["generation"]
    try:
        require_holder(conn, lock_name, actor)
        # 锁内重读：防“热值页刷成可填”与盖章并发时的双写。
        shift = press_batch_flow.get_shift(conn, shift_id)
        if shift.get("stamped"):
            raise PolicyError("合格章已盖，禁止重复盖章")
        now = datetime.now(timezone.utc).isoformat()
        token = secrets.token_hex(8)
        drafted = _promote_drafts(conn, shift_id, actor)
        conn.execute(
            """UPDATE press_shifts
               SET stamped=1, stamp_token=?, stamped_at=?, stamp_operator=?, status='已盖章'
               WHERE id=?""",
            (token, now, actor, shift_id),
        )
        store.write_journal(
            conn,
            actor,
            "shift.stamp",
            f"shift:{shift_id}",
            {"token": token, "promoted_drafts": drafted},
        )
        conn.commit()
        return {
            "shift_id": shift_id,
            "stamped": True,
            "stamp_token": token,
            "stamped_at": now,
            "promoted_drafts": drafted,
            "formal_sample_count": len(list_samples(conn, shift_id)),
        }
    finally:
        release(conn, lock_name, actor, gen)


def calorific_board(conn) -> dict:
    certs = list_certs(conn)[:12]
    formal = sum(
        1
        for c in store.fetchall(conn, "SELECT is_shadow, status FROM calorific_certs")
        if not c.get("is_shadow") and c.get("status") == "正式"
    )
    return {"cert_recent": certs, "formal_count": formal}