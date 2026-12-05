"""peatbriq-11 · 争用「盖章兆焦锁」复现脚本（独核本切口）。

跑法：
    python scripts/race_pb_f11_stamp.py            # 起临时库 + 并发双工班
    python scripts/race_pb_f11_stamp.py --db PATH  # 指定库（默认临时库，不动 data/）

脚本演示三件事：
1. 未盖章时预填只进草稿兆焦袋，正式兆焦栏仍为空；
2. 盖章与预填互斥：一方持「盖章兆焦锁」时另一方 409；
3. 两次盖章并发，只有一次成功；草稿袋一次性原子灌入正式栏。
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _bootstrap(db_path: Path):
    os.environ["PEATBRIQ_DB"] = str(db_path)
    from backend import store
    from backend import identity

    conn = store.bootstrap()
    identity.ensure_demo_staff(conn)
    return conn


def _seed_shift(conn, *, batched=1):
    now = "2026-04-01T00:00:00+00:00"
    cur = conn.execute(
        """INSERT INTO press_shifts(shift_code, machine_id, batched, batch_token, batched_at,
             stamped, stamp_token, stamped_at, stamp_operator, brick_count, feed_tons, status,
             operator, note, created_at)
           VALUES (?,?,?,'tok','2026-04-01',0,'','','',10,0,'已结批','briquer','',?)""",
        (f"SH-AUDIT-{conn.total_changes}", 1, batched, now),
    )
    conn.commit()
    return cur.lastrowid


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="", help="SQLite 路径，默认临时文件")
    args = ap.parse_args()

    tmp = None
    if args.db:
        db_path = Path(args.db)
    else:
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        db_path = Path(tmp.name)

    conn = _bootstrap(db_path)
    from backend import calorific_flow
    from backend.mutex import acquire, release

    print(f"[db] {db_path}")
    sid = _seed_shift(conn)
    print(f"[seed] shift {sid} 已结批、未盖章")

    # 1) 未盖章预填 → 草稿袋
    calorific_flow.capture_sample(
        conn, shift_id=sid, mj_per_kg=19.4, moisture_pct=21.0, use_stub=False, actor="briquer"
    )
    view = calorific_flow.draft_view(conn, sid)
    assert view["formal_mj_per_kg"] is None, view
    assert view["draft_count"] == 1, view
    print(f"[ok1] 未盖章: 正式兆焦={view['formal_mj_per_kg']} 草稿袋={view['draft_count']}")

    # 2) 互相排斥
    lock = f"stamp::{sid}"
    acquire(conn, lock, "briquer")
    try:
        calorific_flow.capture_sample(
            conn, shift_id=sid, mj_per_kg=20.0, moisture_pct=21.0, use_stub=False, actor="briquer"
        )
        print("[FAIL2] 持锁期间预填竟然成功")
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"[ok2] 持锁期间预填被挡: {e}")
    finally:
        release(conn, lock, "briquer")

    # 3) 双盖章并发 → 一次成功
    results: list[object] = []

    def stamp_once():
        try:
            results.append(calorific_flow.stamp_shift(conn, sid, "briquer"))
        except Exception as e:  # noqa: BLE001
            results.append(e)

    threads = [threading.Thread(target=stamp_once) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ok = [r for r in results if isinstance(r, dict)]
    bad = [r for r in results if isinstance(r, Exception)]
    assert len(ok) == 1 and len(bad) == 1, results
    print(f"[ok3] 双盖章: 成功={len(ok)} 落败={len(bad)}; 灌入草稿={ok[0]['promoted_drafts']}")

    post = calorific_flow.draft_view(conn, sid)
    assert post["stamped"] and post["formal_sample_count"] == 1 and post["draft_count"] == 0, post
    print(f"[ok4] 盖章后: 正式兆焦={post['formal_mj_per_kg']} 草稿袋={post['draft_count']}")

    conn.close()
    if tmp is not None:
        Path(tmp.name).unlink(missing_ok=True)
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
