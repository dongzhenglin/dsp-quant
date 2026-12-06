# -*- coding: utf-8 -*-
r"""validation/test_gm_source.py — ★2026-12-01 R733：东财掘金终端（GM3）接入守卫

断言
----
A 配置：params/`.example` 有 data.gm；config() 默认合理；GM_DISABLED=1 生效
B 代码映射：to_gm/from_gm（SHSE/SZSE/BJSE）、is_stock_code 排除指数
C 契约：history/current/instruments 在不可用时返回 None/空且**不抛**（侧车缺失也不崩）
D 活体（终端可用时）：probe ok、history 1 只 1 日 >0 行、instruments >5000 行、与 bars.db 零偏差；不可用 SKIP 不红
E 接线：incremental 有 _gm_fill + --no-gm-fallback + GM_SOURCE；backfill --from gm；worker/bench 存在
F 侧车：data.gm.python 指向的解释器存在且能 import gm（不存在 SKIP 不红）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_gm_source.py
"""
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def skip(name, why):
    SKIPS.append(name)
    print("  --  " + name + "（SKIP: " + str(why) + "）")


import yaml  # noqa: E402

from data import gm_source as gm  # noqa: E402

print("== GM3 接入守卫 ==")

print("-- A 配置 --")
_p = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
_blk = ((_p.get("data") or {}).get("gm") or {})
_pe = yaml.safe_load((BASE / "config" / "params.yaml.example").read_text(encoding="utf-8")) or {}
_blke = ((_pe.get("data") or {}).get("gm") or {})
check("A1 params/example 均有 data.gm", bool(_blk) and bool(_blke), _blk)
_cfg = gm.config()
check("A2 config() 默认合理（timeout≥30 / serv_addr 7001）",
      _cfg["timeout"] >= 30 and "7001" in _cfg["serv_addr"], _cfg)
_old = os.environ.get("GM_DISABLED")
os.environ["GM_DISABLED"] = "1"
check("A3 GM_DISABLED=1 ⇒ enabled=False", gm.config()["enabled"] is False)
if _old is None:
    os.environ.pop("GM_DISABLED", None)
else:
    os.environ["GM_DISABLED"] = _old

print("-- B 代码映射 --")
_m = [gm.to_gm(x) for x in ("600519.SH", "000001.SZ", "920000.BJ", "SH.000001", "sh600519")]
check("B1 to_gm 五种写法",
      _m == ["SHSE.600519", "SZSE.000001", "BJSE.920000", "SHSE.000001", "SHSE.600519"], _m)
check("B2 from_gm 往返", gm.from_gm("SHSE.600519") == "600519.SH"
      and gm.from_gm("SZSE.000001") == "000001.SZ" and gm.from_gm("BJSE.920000") == "920000.BJ")
check("B3 is_stock_code 排除指数",
      gm.is_stock_code("600519.SH") and not gm.is_stock_code("SH.000001")
      and not gm.is_stock_code("SZ.399001"))

print("-- C 契约（不抛异常） --")
_ok = True
try:
    gm.history(["600519.SH"], "2026-12-01", "2026-12-01")
    gm.current(["600519.SH"])
    gm.instruments()
except Exception as e:                                  # noqa: BLE001
    _ok = False
    print("      异常:", type(e).__name__, str(e)[:120])
check("C1 三个公开函数不抛异常", _ok)

print("-- D 活体（可用时才验） --")
_live = False
try:
    _live = gm.available(force=True)
except Exception:
    _live = False
if not _live:
    skip("D1 history 1 只", gm.state().get("why", "GM 不可用"))
    skip("D2 instruments", "同上")
    skip("D3 与 bars.db 精度", "同上")
else:
    h = gm.history(["600519.SH"], "2026-12-01", "2026-12-01")
    check("D1 history 1 只 1 日 >0 行", h is not None and len(h) > 0,
          None if h is None else len(h))
    ins = gm.instruments()
    check("D2 instruments >5000 行", ins is not None and len(ins) > 5000,
          None if ins is None else len(ins))
    import sqlite3
    db = BASE / "data" / "cache" / "bars.db"
    bad = checked = 0
    if h is not None and db.exists():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        for r in h.itertuples(index=False):
            row = con.execute("SELECT close,volume,amount FROM daily_bar WHERE code=? AND date=? "
                              "AND adjust='none'", (r.symbol, r.date)).fetchone()
            if not row:
                continue
            checked += 1
            if (abs(float(r.close) - row[0]) > 0.011
                    or (row[1] and abs(float(r.volume) / row[1] - 1) > 0.005)
                    or (row[2] and abs(float(r.amount) / row[2] - 1) > 0.01)):
                bad += 1
        con.close()
    check("D3 与 bars.db 零偏差", checked > 0 and bad == 0, "checked=%d bad=%d" % (checked, bad))

print("-- E 接线 --")
_inc = (BASE / "data" / "incremental_daily_astock.py").read_text(encoding="utf-8", errors="ignore")
check("E1 incremental 接了 GM 兜底（_gm_fill + --no-gm-fallback + GM_SOURCE）",
      "_gm_fill(" in _inc and "--no-gm-fallback" in _inc and 'GM_SOURCE = "gm"' in _inc)
_bk = (BASE / "data" / "backfill_none_bars.py").read_text(encoding="utf-8", errors="ignore")
check("E2 backfill 支持 --from gm（fetch_gm + 写库）",
      "fetch_gm(" in _bk and '"gm"' in _bk and "GM3 写库" in _bk)
check("E3 worker / bench 存在",
      (BASE / "data" / "gm_worker.py").exists() and (BASE / "tools" / "bench_gm.py").exists())

print("-- F 侧车 venv --")
_py = gm.config()["python"]
if not Path(_py).exists():
    skip("F1 侧车 python 存在", _py)
else:
    check("F1 侧车 python 存在", True, _py)
    try:
        _probe = BASE / "data" / "cache" / "_gm_guard_probe.py"
        _probe.parent.mkdir(parents=True, exist_ok=True)
        _probe.write_text("import gm.api\nprint('ok')\n", encoding="utf-8")
        p = subprocess.run([_py, "-B", "-X", "utf8", str(_probe)],
                           capture_output=True, text=True, timeout=120)
        try:
            _probe.unlink()
        except Exception:
            pass
        check("F2 侧车能 import gm.api", (p.stdout or "").strip().endswith("ok"),
              (p.stdout or "")[-40:] + (p.stderr or "")[-80:])
    except Exception as e:                              # noqa: BLE001
        check("F2 侧车能 import gm.api", False, str(e)[:120])

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
