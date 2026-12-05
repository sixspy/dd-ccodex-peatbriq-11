"""压砖结批与热值出证写口互斥。"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend import store

# 同一进程内共享 sqlite 连接：写口判重必须串行，否则“双填双成”可绕过锁。
_WRITE_LOCK = threading.RLock()


def acquire(conn, lock_name: str, actor: str, ttl_seconds: int = 120) -> dict:
    with _WRITE_LOCK:
        now = datetime.now(timezone.utc)
        held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
        if held:
            exp = held.get("expires_at")
            # 同工号重入也算占用：否则“双填双成”可绕锁写第二份正式行。
            if exp and datetime.fromisoformat(exp) > now:
                conn.execute(
                    "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
                    (lock_name, actor, "lost", now.isoformat()),
                )
                conn.commit()
                raise HTTPException(status_code=409, detail="互斥锁被占用")
        gen = (int(held["generation"]) + 1) if held else 1
        expires = (now + timedelta(seconds=ttl_seconds)).isoformat()
        conn.execute(
            """
            INSERT INTO mutex_holders(lock_name, holder, generation, expires_at)
            VALUES (?,?,?,?)
            ON CONFLICT(lock_name) DO UPDATE SET
              holder=excluded.holder,
              generation=excluded.generation,
              expires_at=excluded.expires_at
            """,
            (lock_name, actor, gen, expires),
        )
        conn.execute(
            "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
            (lock_name, actor, "won", now.isoformat()),
        )
        conn.commit()
        return {"lock_name": lock_name, "holder": actor, "generation": gen, "expires_at": expires}


def release(conn, lock_name: str, actor: str, generation: int | None = None) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held:
        return {"ok": True}
    # 代际校验先于持锁人校验：本工班过期后他班抢锁，旧释放只作废不报错。
    if generation is not None and int(held["generation"]) != int(generation):
        return {"ok": False, "reason": "generation-stale"}
    if held["holder"] != actor:
        raise HTTPException(status_code=403, detail="非持锁人")
    conn.execute("DELETE FROM mutex_holders WHERE lock_name=?", (lock_name,))
    conn.commit()
    return {"ok": True}


def require_holder(conn, lock_name: str, actor: str) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held or held["holder"] != actor:
        raise HTTPException(status_code=409, detail="未持锁不得写正式行")
    return held


def list_state(conn) -> dict:
    return {
        "holders": store.fetchall(conn, "SELECT * FROM mutex_holders"),
        "traces": store.fetchall(
            conn, "SELECT * FROM mutex_traces ORDER BY id DESC LIMIT 80"
        ),
    }