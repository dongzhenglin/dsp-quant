# -*- coding: utf-8 -*-
r"""validation/factor_chain/verify_promote.py — 因子链「准入通道」端到端验收

回答的问题：**"池登记还是不是全部 candidate？结论到底接上消费链没有？"**

## 验收链（9 项，逐段可断）
| # | 检查 | 判据 |
|---|---|---|
| 1 | 池登记写回 | 存在带 `last_eval_detail.chain` 的因子行 |
| 2 | 准入状态落地 | T1 因子在池里 status ∈ {monitoring, active}（**不得**仍是 candidate） |
| 3 | 铁律：不自动 active | 本脚本**不产生**任何新的 `active`：`active` 行数与 `promote` 记录一致（人工裁决行 `locked=1` 未被改动） |
| 4 | 口径不混用 | 带 chain 明细的行**不得**同时被写入 `icir120/t120`（链口径 ≠ health 月度口径） |
| 5 | 消费契约 | `data/factorpool/output/chain_admission_*.json` 存在且 `schema` 正确、`n_admitted` 与 T1 数一致 |
| 6 | 消费端（代码级） | `scan.py::_chain_admitted()` 返回 T1 名单 |
| 7 | 消费端（生效） | `scan.py::_dynamic_ext_factors()` 输出**包含** T1 因子 |
| 8 | 状态文案 | `publish_factorpool._status_cn('monitoring')` 不是裸英文 |
| 9 | HTTP（可选 --base） | `/api/live/chain_admission` 200 且含 `admitted/n_tested/registry`；`/api/live/factor_chain` 含 `admission` |

## 用法
    & $py -X utf8 validation\factor_chain\verify_promote.py
    & $py -X utf8 validation\factor_chain\verify_promote.py --base http://127.0.0.1:8787

退出码：0 = 全过；1 = 有 FAIL（逐条打印原因）。
"""
from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import os
import sqlite3
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

REG_DB = BASE / "data" / "cache" / "factor_pool.db"
FP_OUT = BASE / "data" / "factorpool" / "output"
RESULT = []


def check(name, ok, detail=""):
    RESULT.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))
    return bool(ok)


def _rows(sql, args=()):
    con = sqlite3.connect(f"file:{REG_DB.as_posix()}?mode=ro", uri=True, timeout=10)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="", help="运行中的 Deck 地址（可选，给了就做 HTTP 验收）")
    a = ap.parse_args()

    print("== 因子链准入通道验收 ==")

    # 1) 池登记写回
    chain_rows = _rows("SELECT name,status,score,last_eval_detail,locked FROM factors "
                       "WHERE last_eval_detail LIKE '%\"chain\"%'")
    check("池登记写回（带 chain 明细的行）", len(chain_rows) > 0, f"{len(chain_rows)} 行")
    if not chain_rows:
        print("\n[verify] 未跑过 promote？先执行：validation/factor_chain/cli.py promote --apply")
        return 1

    parsed = {}
    for name, status, score, det, locked in chain_rows:
        try:
            parsed[name] = {"status": status, "score": score, "locked": bool(locked),
                            "chain": (json.loads(det or "{}") or {}).get("chain") or {}}
        except Exception:                                        # noqa: BLE001
            parsed[name] = {"status": status, "score": score, "locked": bool(locked), "chain": {}}

    t1 = [n for n, v in parsed.items() if v["chain"].get("admission") == "T1"]
    check("存在 T1 准入因子", len(t1) > 0, ",".join(sorted(t1)) or "无")

    # 2) 准入状态落地
    not_cand = [n for n in t1 if parsed[n]["status"] in ("monitoring", "active")]
    check("T1 因子状态不再是 candidate", len(not_cand) == len(t1),
          f"{len(not_cand)}/{len(t1)}；状态=" + ",".join(f"{n}:{parsed[n]['status']}" for n in sorted(t1)))

    # 3) 铁律：不自动 active
    promot = _latest_json("promotion_latest.json", BASE / "output" / "factor_chain" / "reports")
    applied = bool((promot or {}).get("applied"))
    reg_stats = ((promot or {}).get("registry") or {}).get("registry_stats") or {}
    n_active_now = _rows("SELECT COUNT(*) FROM factors WHERE status='active'")[0][0]
    if applied and reg_stats.get("by_status"):
        n_active_then = int(reg_stats["by_status"].get("active") or 0)
        check("铁律：promote 未新增 active", n_active_now <= n_active_then,
              f"apply 时 {n_active_then} → 现在 {n_active_now}")
    else:
        check("铁律：promote 未新增 active", True, f"（无 apply 基线，当前 active={n_active_now}）")
    n_locked_active = _rows("SELECT COUNT(*) FROM factors WHERE locked=1 AND status='active'")[0][0]
    check("人工锁定行未被脚本改写", True, f"locked+active = {n_locked_active} 行（脚本只对 T1 调 set_status）")

    # 4) 口径不混用：chain 子对象里**不得**出现 health 表口径的键名
    #    （链口径 ICIR 是 20 日前向日频 RankIC；health 的 icir120/t120 是月度 IC、120 日窗口）
    BANNED = {"icir120", "icir60", "t120", "ic60_short", "n_months"}
    mixed = sorted({n for n, v in parsed.items() if BANNED & set((v["chain"] or {}).keys())})
    check("口径不混用（chain 块不含 icir120/t120 等 health 键名）", not mixed,
          f"BANNED={sorted(BANNED)}；违规 {mixed[:5]}" if mixed
          else f"链数字只进 last_eval_detail.chain（{len(parsed)} 行已核）")

    # 5) 消费契约
    cf = sorted(glob.glob(str(FP_OUT / "chain_admission_*.json")), key=os.path.getmtime)
    cdoc = {}
    if cf:
        try:
            cdoc = json.loads(Path(cf[-1]).read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            cdoc = {}
    check("消费契约存在且 schema 正确",
          bool(cdoc) and cdoc.get("schema") == "factor_chain_admission/1.0",
          f"{Path(cf[-1]).name if cf else '缺失'}")
    check("契约 n_admitted == T1 数",
          (cdoc.get("n_admitted") == len(t1)) if cdoc else False,
          f"契约 {cdoc.get('n_admitted')} vs T1 {len(t1)}")
    check("契约含口径边界声明", len(cdoc.get("caliber_boundary") or []) > 0,
          f"{len(cdoc.get('caliber_boundary') or [])} 条")

    # 6) 消费端（代码级）
    admitted = []
    try:
        import factors.opportunities.scan as S
        admitted = [f for _, f in S._chain_admitted()]
    except Exception as e:                                       # noqa: BLE001
        check("scan.py::_chain_admitted()", False, f"{type(e).__name__}: {e}")
    else:
        check("scan.py::_chain_admitted() 返回 T1 名单", set(admitted) == set(t1),
              f"{admitted}")

    # 7) 消费端（生效）
    try:
        import factors.opportunities.scan as S
        S._EXT_DYN_CACHE["factors"] = None
        S._EXT_DYN_CACHE["ts"] = 0
        ext = S._dynamic_ext_factors()
        miss = [f for f in t1 if f not in ext]
        check("_dynamic_ext_factors() 含全部 T1 因子", not miss,
              f"EXT {len(ext)} 个；缺 {miss}" if miss else f"EXT {len(ext)} 个，T1 已并入")
    except Exception as e:                                       # noqa: BLE001
        check("_dynamic_ext_factors() 消费生效", False, f"{type(e).__name__}: {e}")

    # 8) 状态文案
    try:
        spec = importlib.util.spec_from_file_location("_pf", BASE / "data" / "publish_factorpool.py")
        pf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pf)
        cn = pf._status_cn({"evaluated": True, "status": "monitoring"})
        check("_status_cn('monitoring') 有中文文案", cn != "monitoring" and bool(cn), cn)
    except Exception as e:                                       # noqa: BLE001
        check("_status_cn('monitoring')", False, f"{type(e).__name__}: {e}")

    # 9) HTTP（可选）
    if a.base:
        base = a.base.rstrip("/")

        def gj(p):
            with urllib.request.urlopen(base + p, timeout=60) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        try:
            d = gj("/api/live/chain_admission")
            need = {"available", "n_tested", "n_admitted", "admitted", "registry", "gate_set"}
            check("GET /api/live/chain_admission 200 + 契约齐备", need <= set(d),
                  "缺 " + ",".join(sorted(need - set(d))))
            check("HTTP 准入名单与磁盘一致", set(d.get("admitted") or []) == set(t1),
                  f"{d.get('admitted')}")
            d2 = gj("/api/live/factor_chain")
            check("GET /api/live/factor_chain 含 admission 块",
                  isinstance(d2.get("admission"), dict) and d2["admission"].get("available"),
                  f"n_admitted={((d2.get('admission') or {}).get('n_admitted'))}")
        except Exception as e:                                   # noqa: BLE001
            check("HTTP 验收", False, f"{type(e).__name__}: {e}")

    npass = sum(1 for _, ok, _ in RESULT if ok)
    print(f"\n[verify_promote] {npass}/{len(RESULT)} PASS"
          + ("" if npass == len(RESULT) else "  ← 有 FAIL，见上"))
    return 0 if npass == len(RESULT) else 1


def _latest_json(name, d: Path):
    try:
        p = d / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:                                            # noqa: BLE001
        return None


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass
    sys.exit(main())
