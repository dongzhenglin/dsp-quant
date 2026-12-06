# -*- coding: utf-8 -*-
r"""data/ths_universe.py — 同花顺板块作为「股票池约束」（B 项）

把 THS 板块成分（或已导出的通达信 THS_* 板块）变成策略/简报的 universe 过滤。

■ 来源
  tdx（默认优先）：通达信自定义板块 `THS_<名称>`（由 ths_bridge export 生成）
  tree           ：远航版 block_tree.xml（1,679 个板块）

■ 用法
  python -X utf8 -m data.ths_universe --list --json
  python -X utf8 -m data.ths_universe --name 上证180 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


def from_tdx(block: str) -> List[str]:
    from data import tdx_bridge as TB
    try:
        blocks = TB.block_list().get("blocks") or []
    except Exception:
        return []
    for b in blocks:
        if b.get("name") in (block, f"THS_{block}"):
            return [c["code"] for c in (b.get("codes") or [])]
    return []


def from_tree(name: str) -> List[str]:
    from data import ths_bridge as T
    for b in T.tree_blocks(only_stocks=True):
        if b["name"] == name:
            return b["codes"]
    for b in T.tree_blocks(only_stocks=True):
        if name in b["name"]:
            return b["codes"]
    return []


def members(name: str, source: str = "auto") -> List[str]:
    if source in ("auto", "tdx"):
        codes = from_tdx(name)
        if codes:
            return codes
    if source in ("auto", "tree"):
        return from_tree(name)
    return []


def available(limit: int = 0) -> List[Dict[str, Any]]:
    """可用板块：优先通达信 THS_*，其次远航版板块树。"""
    out: List[Dict[str, Any]] = []
    try:
        from data import tdx_bridge as TB
        for b in TB.block_list().get("blocks") or []:
            if str(b.get("name", "")).startswith("THS_"):
                out.append({"name": b["name"][4:], "tdxBlock": b["name"], "count": len(b.get("codes") or []), "source": "tdx"})
    except Exception:
        pass
    seen = {o["name"] for o in out}
    try:
        from data import ths_bridge as T
        for b in T.tree_blocks(only_stocks=True):
            if b["name"] in seen:
                continue
            out.append({"name": b["name"], "tdxBlock": "", "count": b["count"], "source": "tree"})
    except Exception:
        pass
    out.sort(key=lambda x: (-x["count"], x["name"]))
    return out[:limit] if limit else out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="THS 板块股票池")
    ap.add_argument("--name", default="")
    ap.add_argument("--source", default="auto", choices=["auto", "tdx", "tree"])
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.list:
        out = {"ok": True, "blocks": available(a.limit)}
    elif a.name:
        codes = members(a.name, a.source)
        out = {"ok": bool(codes), "name": a.name, "count": len(codes), "codes": codes[:600]}
    else:
        out = {"ok": False, "error": "需要 --list 或 --name"}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
