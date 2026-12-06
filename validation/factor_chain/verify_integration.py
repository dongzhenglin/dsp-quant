# -*- coding: utf-8 -*-
r"""validation/factor_chain/verify_integration.py — 因子页 ↔ 工厂页 整合关联验收

## 验收项（对**运行中的 Deck** 发 HTTP，或用 --base 指定临时实例端口）
1. 菜单同时含「因子」与「工厂」（config/ui_menu.yaml 驱动）
2. `GET /factors` → 200 且含互链按钮 `href="/factory"`
3. `GET /factory` → 200 且含互链按钮 `href="/factors"`
4. `GET /api/live/factor_chain` → 200 且含 `available/stages/summary/chain/links`
5. `GET /api/live/factory` → 200 且 `chain` 块存在（工厂页成绩单的数据源）
6. `GET /api/live/factor_dash` → 200 且 `chain` 块存在（因子页「当前因子」侧）
7. `GET /api/live/factors` → 200 且 `chain` 块存在
8. 页面含新页签挂载点：factors.html 的 `{ id: 'chain'` 与 factory.html 的 `ff-chain`

## 用法
    & $py -X utf8 validation\factor_chain\verify_integration.py --base http://127.0.0.1:8791
    & $py -X utf8 validation\factor_chain\verify_integration.py            # 默认 8787
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
RESULT = []


def check(name, ok, detail=""):
    RESULT.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))
    return bool(ok)


def get(base: str, path: str, timeout: int = 60):
    req = urllib.request.Request(base.rstrip("/") + path,
                                 headers={"User-Agent": "factor-chain-verify"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return r.status, body


def get_json(base: str, path: str, timeout: int = 90):
    st, body = get(base, path, timeout=timeout)
    return st, json.loads(body.decode("utf-8", "replace"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8787")
    a = ap.parse_args()
    base = a.base
    print(f"== 整合关联验收 @ {base} ==")

    try:
        st, d = get_json(base, "/api/ui/menu")
        # ★真实响应结构是 {"ok":true,"menu":{"main":[...]}}（不是裸的 main 列表）——
        #   首版验收脚本按裸结构取，把所有实例都判成 FAIL（假阴性）。
        ids = {m.get("id") for m in (((d or {}).get("menu") or {}).get("main") or [])}
        check("菜单含 factors 与 factory", {"factors", "factory"} <= ids,
              "ids=" + ",".join(sorted(x for x in ids if x)))
    except Exception as e:                                       # noqa: BLE001
        check("菜单接口", False, f"{type(e).__name__}: {e}")

    try:
        st, body = get(base, "/factors")
        t = body.decode("utf-8", "replace")
        check("GET /factors 200", st == 200, f"status={st} bytes={len(body)}")
        check("/factors 含互链 /factory", 'href="/factory"' in t)
        check("/factors 含「因子链」页签挂载", "id: 'chain'" in t or 'id: "chain"' in t)
    except Exception as e:                                       # noqa: BLE001
        check("GET /factors", False, f"{type(e).__name__}: {e}")

    try:
        st, body = get(base, "/factory")
        t = body.decode("utf-8", "replace")
        check("GET /factory 200", st == 200, f"status={st} bytes={len(body)}")
        check("/factory 含互链 /factors", 'href="/factors"' in t)
        check("/factory 含成绩单卡挂载", "ff-chain" in t)
    except Exception as e:                                       # noqa: BLE001
        check("GET /factory", False, f"{type(e).__name__}: {e}")

    try:
        st, d = get_json(base, "/api/live/factor_chain")
        ok = st == 200 and isinstance(d, dict)
        need = {"available", "stages", "summary", "chain", "links", "run_cmd"}
        check("GET /api/live/factor_chain 200 + 契约齐备", ok and need <= set(d),
              "缺 " + ",".join(sorted(need - set(d or {}))) if ok else f"status={st}")
        c = (d or {}).get("chain") or {}
        check("chain 含 factory/factors/walk_forward/independent",
              {"factory", "factors", "walk_forward", "independent"} <= set(c),
              f"factory={len(c.get('factory') or [])} factors={len(c.get('factors') or [])}")
    except Exception as e:                                       # noqa: BLE001
        check("GET /api/live/factor_chain", False, f"{type(e).__name__}: {e}")

    for path, key in (("/api/live/factory", "chain"),
                      ("/api/live/factor_dash", "chain"),
                      ("/api/live/factors", "chain")):
        try:
            st, d = get_json(base, path)
            blk = (d or {}).get(key)
            check(f"{path} 含 {key} 互链块", st == 200 and isinstance(blk, dict) and "available" in blk,
                  f"available={(blk or {}).get('available')}")
        except Exception as e:                                   # noqa: BLE001
            check(f"{path} 含 {key}", False, f"{type(e).__name__}: {e}")

    npass = sum(1 for _, ok, _ in RESULT if ok)
    print(f"\n[verify] {npass}/{len(RESULT)} PASS")
    return 0 if npass == len(RESULT) else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass
    sys.exit(main())
