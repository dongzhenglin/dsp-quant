# -*- coding: utf-8 -*-
r"""validation/test_moneyflow_wal.py — ★R719 组：WAL 截断纪律 + 健康扫描探测预算

为什么有这一组（2026-11-29 晚，业主「run_update 的红色失败项」）
----------------------------------------------------------------
现场：`LWQuant-DevDriver`（dev_auto.run_update）整轮 rc=1，红色三项 =
① `API /api/live/moneyflow → 0`（健康扫描 38 个 API 里唯一红）
② `ranking_v2` 900s 超时 ③ `pitch_replay` 1800s 超时

①的根因不是钱流接口"坏了"，而是**写侧留下的垃圾由读侧付账**：
`data/build_moneyflow.py` 一次写入 12.3M 行（mf_stock_daily）后没有 checkpoint，
`moneyflow_board.db-wal` 留在磁盘上 **2.88 GB（与库同尺寸）**、从未截断；此后
**每一个**只读连接 open 都要回放它 —— 实测 open **2.2~2.8 s/次**，
`load_sectors_list(None)` 的 GROUP BY 由 0.3 s 涨到 **18 s**，
`/api/live/moneyflow` 单请求 **27 s**（库 mtime 一变缓存就失效，重建后必再慢一轮）
⇒ 健康扫描 15 s 探测超时 ⇒ 假红把整轮打成失败（后端其实 5 s 内能返回 200）。

断言
----
  A1 实测库：`moneyflow_board.db-wal` 若存在必须 < 256 MB（读侧不该回放巨型 WAL）
  A2 机制反证：临时库 WAL 写入后**不** checkpoint ⇒ wal > 0；`wal_checkpoint(TRUNCATE)`
     ⇒ wal 归零（证明"截断"这件事可判定，不是恒真断言）
  B1 接线：`build()` 收尾与 `--snapshot` 路径都调 `PRAGMA wal_checkpoint(TRUNCATE)`
  B2 接线：健康扫描对**任何非 200**都重试一次（不是只在"耗时 > 12s"时重试），
     且 moneyflow/portal_dash 这类重端点有更大的单次预算（`_SLOW`）
  B3 接线：dev_auto 的两个超时预算按实测基线放宽（ranking_v2 1800s / pitch_replay 2700s）
  C1 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_moneyflow_wal.py
"""
import io
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []
WAL_LIMIT_MB = 256


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _wal_mb(db: Path):
    p = Path(str(db) + "-wal")
    return (os.path.getsize(p) / 1e6) if p.exists() else 0.0


print("== R719 组：WAL 截断纪律 + 健康扫描探测预算 ==")

# ── A1 实测库 ──────────────────────────────────────────────
from data.build_moneyflow import BOARD_DB                           # noqa: E402

if BOARD_DB.exists():
    _mb = _wal_mb(BOARD_DB)
    _t0 = time.time()
    _c = sqlite3.connect("file:%s?mode=ro" % str(BOARD_DB).replace("\\", "/"), uri=True, timeout=30)
    _c.execute("SELECT 1").fetchone()
    _open_s = time.time() - _t0
    _c.close()
    check("A1 实测库 WAL < %dMB 且只读 open < 1.0s" % WAL_LIMIT_MB,
          _mb < WAL_LIMIT_MB and _open_s < 1.0, {"wal_mb": round(_mb, 1), "open_s": round(_open_s, 3)})
else:
    print("  ..  A1 跳过：%s 不存在（未建库）" % BOARD_DB)

# ── A2 机制反证（临时库） ───────────────────────────────────
_td = Path(tempfile.mkdtemp(prefix="wal_guard_"))
_tdb = _td / "wal.db"
_con = sqlite3.connect(str(_tdb), timeout=30)
_con.execute("PRAGMA journal_mode=WAL")
_con.execute("CREATE TABLE t(a INTEGER, b TEXT)")
_con.executemany("INSERT INTO t VALUES (?,?)", [(i, "x" * 200) for i in range(20000)])
_con.commit()
_wal_dirty = _wal_mb(_tdb)
_ck = _con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
_con.close()
_wal_clean = _wal_mb(_tdb)
check("A2 机制反证：写入后 wal>0，checkpoint(TRUNCATE) 后归零",
      _wal_dirty > 1.0 and _wal_clean < 0.1 and _ck[0] == 0,
      {"dirty_mb": round(_wal_dirty, 1), "clean_mb": round(_wal_clean, 2), "ck": _ck})

# ── B1 接线：两处收尾 ───────────────────────────────────────
_src = io.open(BASE / "data" / "build_moneyflow.py", encoding="utf-8").read()
_n_ck = len(re.findall(r"PRAGMA\s+wal_checkpoint\(TRUNCATE\)", _src))
check("B1 build_moneyflow 两处收尾都 checkpoint（build + --snapshot）",
      _n_ck >= 2, {"found": _n_ck})

# ── B2 接线：健康扫描探测 ───────────────────────────────────
_hs = io.open(BASE / "data" / "health_scan.py", encoding="utf-8").read()
_retry_any = re.search(r"if\s+code\s*!=\s*200\s*:\s*\n\s*code\s*=\s*_http\(", _hs) is not None
_slow = ("_SLOW" in _hs) and ("/api/live/moneyflow" in _hs.split("_SLOW", 1)[1][:400])
_old = "if code == 0 and time.time() - t1 > 12" in _hs
check("B2 健康扫描：非 200 一律重试 + 重端点分级预算（旧『只在慢时重试』已移除）",
      _retry_any and _slow and not _old, {"retry_any": _retry_any, "slow_map": _slow, "old_logic": _old})

# ── B3 接线：dev_auto 预算 ──────────────────────────────────
_da = io.open(BASE / "dev_auto.py", encoding="utf-8").read()


def _budget_after(anchor: str):
    """取 anchor 之后**最近一个** timeout=N（跨注释行也认，但不跨到下一个步骤）。"""
    _i = _da.find(anchor)
    if _i < 0:
        return None
    _m = re.search(r"timeout=(\d+)", _da[_i:_i + 900])
    return int(_m.group(1)) if _m else None


_rank_s = _budget_after('"ranking_v2.py"')
_pitch_s = _budget_after('"pitch_replay.py"')
_layers_s = _budget_after('"pool_layers.py"')
check("B3 dev_auto 预算：ranking_v2=1800s / pitch_replay=2700s / pool_layers=1800s",
      _rank_s == 1800 and _pitch_s == 2700 and _layers_s == 1800,
      {"ranking": _rank_s, "pitch": _pitch_s, "pool_layers": _layers_s})

# ── C1 登记 ────────────────────────────────────────────────
_rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("C1 本组已登记进 validation/README.md", "test_moneyflow_wal.py" in _rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAIL 项：")
    for _f in FAILS:
        print("  - " + _f)
sys.exit(0 if not FAILS else 1)
