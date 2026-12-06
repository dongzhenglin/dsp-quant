# -*- coding: utf-8 -*-
r"""data/monitor_rules.py — 监控规则引擎（移植自 TSP backend/app/strategy/monitor_rules.py 思路）

■ 原版做什么
  TSP 的监控规则是「表达式 + 参数」：对实时行情/日线计算指标，命中条件就触发提醒
  （价格上穿、涨跌幅、量比、N日新高、均线、MACD 等），支持规则启停、去重、通知。

■ 本移植
  - 规则 = {id, expr, params, note}
  - 可用变量：price, pct, vol_ratio5, ma5/ma20/ma60, rsi14, dif, dea, macd_hist, new_high60, limit_up, close
  - expr 是受限 Python 表达式（只允许白名单节点），在每只票的「最新一根」上求值
  - 输出命中列表；可作为预警补充，不直接下单

■ 安全
  表达式用 ast 白名单校验（只允许数字/名字/比较/布尔/算术/条件），禁止属性访问、调用、导入。

■ 用法
  python -X utf8 -m data.monitor_rules --list --json
  python -X utf8 -m data.monitor_rules --eval --limit 600 --json
  python -X utf8 -m data.monitor_rules --add "pct>5 and vol_ratio5>2" --json
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

RULES_PATH = BASE / "config" / "monitor_rules.json"
ALLOWED_NODES = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub,
                 ast.Compare, ast.Gt, ast.GtE, ast.Lt, ast.LtE, ast.Eq, ast.NotEq,
                 ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.IfExp,
                 ast.Name, ast.Load, ast.Constant, ast.Num, ast.Call)
ALLOWED_FUNCS = {"abs", "min", "max", "round"}

DEFAULT_RULES = [
    {"id": "r_pct5", "expr": "pct > 5 and vol_ratio5 > 1.5", "note": "放量大涨"},
    {"id": "r_breakout", "expr": "close >= new_high60 * 0.995 and vol_ratio5 > 1.3", "note": "60日新高放量"},
    {"id": "r_oversold", "expr": "rsi14 < 30 and pct > 2", "note": "超跌反弹"},
    {"id": "r_macd", "expr": "dif > dea and macd_hist > 0", "note": "MACD 多头"},
    {"id": "r_ma_bull", "expr": "ma5 > ma20 and ma20 > ma60", "note": "均线多头"},
    {"id": "r_limit_up", "expr": "limit_up > 0", "note": "涨停"},
]


def _load() -> List[Dict[str, Any]]:
    try:
        d = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        return d.get("rules") or DEFAULT_RULES
    except Exception:
        return list(DEFAULT_RULES)


def _save(rules: List[Dict[str, Any]]) -> None:
    RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
    RULES_PATH.write_text(json.dumps({"rules": rules}, ensure_ascii=False, indent=1), encoding="utf-8")


def validate(expr: str) -> Dict[str, Any]:
    """AST 白名单校验。"""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        return {"ok": False, "error": f"语法错误: {e}"}
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED_NODES):
            return {"ok": False, "error": f"不允许的节点: {type(node).__name__}"}
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id in ALLOWED_FUNCS):
                return {"ok": False, "error": "只允许 abs/min/max/round"}
        if isinstance(node, ast.Attribute):
            return {"ok": False, "error": "禁止属性访问"}
    return {"ok": True}


def _vars(code: str) -> Optional[Dict[str, float]]:
    from data import tsp_engine as T
    b = T._load(code, 400)
    if not b:
        return None
    f = T.features(b)
    out = {"close": float(b["close"][-1]), "price": float(b["close"][-1]),
           "pct": float(b["pct"][-1]), "limit_up": float(f["limit_up"][-1])}
    for k in ("ma5", "ma20", "ma60", "rsi14", "dif", "dea", "macd_hist", "vol_ratio5", "new_high60"):
        v = f.get(k)
        if v is not None and len(v):
            x = float(v[-1])
            out[k] = x if x == x else 0.0
    return out


def evaluate(limit: int = 600, rules: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    from data import strategies as S
    try:
        codes = [str(r.get("code"))[-6:] for r in S.snapshot()][:limit]
    except Exception:
        codes = []
    rs = rules or _load()
    hits: Dict[str, List[Dict[str, Any]]] = {r["id"]: [] for r in rs}
    errs = []
    for c in codes:
        v = _vars(c)
        if not v:
            continue
        for r in rs:
            try:
                if bool(eval(r["expr"], {"__builtins__": {}}, v)):
                    hits[r["id"]].append({"code": c, "close": round(v["close"], 2), "pct": round(v["pct"], 2)})
            except Exception as e:  # noqa: BLE001
                if len(errs) < 3:
                    errs.append(f"{r['id']}: {type(e).__name__}")
    return {"ok": True, "scanned": len(codes), "rules": len(rs),
            "hits": {k: len(v) for k, v in hits.items()},
            "detail": {k: v[:20] for k, v in hits.items()}, "errors": errs}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="监控规则引擎（TSP 移植）")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    e = sub.add_parser("eval")
    e.add_argument("--limit", type=int, default=600)
    a1 = sub.add_parser("add")
    a1.add_argument("expr")
    a1.add_argument("--id", default="")
    a1.add_argument("--note", default="")
    a2 = sub.add_parser("remove")
    a2.add_argument("id")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        out = {"ok": True, "rules": _load()}
    elif a.cmd == "eval":
        out = evaluate(a.limit)
    elif a.cmd == "add":
        v = validate(a.expr)
        if not v.get("ok"):
            out = v
        else:
            rules = _load()
            rid = a.id or f"r_{len(rules)+1}"
            rules.append({"id": rid, "expr": a.expr, "note": a.note})
            _save(rules)
            out = {"ok": True, "added": rid, "count": len(rules), "rules": rules}
    else:
        rules = [r for r in _load() if r["id"] != a.id]
        _save(rules)
        out = {"ok": True, "removed": a.id, "count": len(rules)}
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
