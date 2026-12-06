# -*- coding: utf-8 -*-
r"""tools/strategy_builder.py — LLM 能力驱使的策略定制（TSP strategy-builder 思路移植，R790）

■ 原版流程（TSP backend/app/strategy/prompts/*）
  自然语言策略想法 → LLM 按 schema 产出策略配置（特征/条件/打分/风控）→ 校验 → 落库 → 回测/监控。

■ 本移植
  1) `--prompt` 打印「给 LLM 的规格说明」（schema + 可用变量 + 示例），交给任意 LLM 生成 JSON
  2) `--spec '<json>'` 接收 LLM 产出的 JSON，校验表达式（AST 白名单），写 config/strategies_dsl.yaml
  3) `--list` 查看已保存策略；`--backtest id` 用 TSP 引擎回测该策略（若条件可映射）

■ 规格（schema）
  {
    "id": "低波动银行",
    "name": "低波银行轮动",
    "description": "...",
    "entry": "ma5 > ma20 and rsi14 < 70 and pct > 0",
    "exit": "close < ma20 * 0.95",
    "top_n": 10,
    "note": "..."
  }
  可用变量：close price pct vol_ratio5 ma5 ma20 ma60 rsi14 dif dea macd_hist new_high60 limit_up
  允许函数：abs/min/max/round；禁止属性访问、导入、调用其他函数。

■ 用法
  python -X utf8 tools/strategy_builder.py --prompt
  python -X utf8 tools/strategy_builder.py --spec '{"id":"x","name":"X","entry":"pct>5 and vol_ratio5>2"}'
  python -X utf8 tools/strategy_builder.py --list --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

OUT = BASE / "config" / "strategies_dsl.yaml"
REQUIRED = ("id", "name", "entry")


def _yaml_dump(data: Any) -> str:
    try:
        import yaml
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    except Exception:
        return json.dumps(data, ensure_ascii=False, indent=1)


def prompt() -> str:
    return """你是 A 股策略配置生成器。请只输出 JSON，不要解释。

Schema:
{
  "id": "英文短 id",
  "name": "中文策略名",
  "description": "一句话说明",
  "entry": "入场条件表达式",
  "exit": "出场条件表达式（可空）",
  "top_n": 10,
  "note": "可选"
}

可用变量（都是最新一根 K 线/指标）:
  close, price, pct（当日涨跌幅%）, vol_ratio5（量比=量/5日均量）,
  ma5, ma20, ma60, rsi14, dif, dea, macd_hist, new_high60（60日最高）, limit_up（涨停标记 0/1）

允许:
  - 比较：>, >=, <, <=, ==, !=
  - 布尔：and, or, not
  - 算术：+ - * / %
  - 函数：abs/min/max/round
禁止:
  - 属性访问（如 .x）、函数调用（除上面四个）、import、lambda、列表/字典

示例:
{"id":"vol_breakout","name":"放量突破","entry":"pct > 3 and vol_ratio5 > 1.8 and close >= new_high60 * 0.99","exit":"close < ma20","top_n":10}
"""


def validate_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    from data import monitor_rules as MR
    for k in REQUIRED:
        if not spec.get(k):
            return {"ok": False, "error": f"缺少字段 {k}"}
    for key in ("entry", "exit"):
        expr = spec.get(key)
        if expr:
            v = MR.validate(str(expr))
            if not v.get("ok"):
                return {"ok": False, "error": f"{key}: {v['error']}"}
    return {"ok": True}


def save_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    v = validate_spec(spec)
    if not v.get("ok"):
        return v
    cur: List[Dict[str, Any]] = []
    if OUT.exists():
        try:
            import yaml
            d = yaml.safe_load(OUT.read_text(encoding="utf-8")) or {}
            cur = d.get("strategies") or []
        except Exception:
            cur = []
    cur = [x for x in cur if x.get("id") != spec["id"]]
    cur.append(spec)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(_yaml_dump({"version": 1, "strategies": cur}), encoding="utf-8")
    return {"ok": True, "saved": spec["id"], "path": str(OUT), "count": len(cur)}


def list_specs() -> Dict[str, Any]:
    if not OUT.exists():
        return {"ok": True, "strategies": []}
    try:
        import yaml
        d = yaml.safe_load(OUT.read_text(encoding="utf-8")) or {}
        return {"ok": True, "strategies": d.get("strategies") or []}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def backtest_spec(strategy_id: str, limit: int = 200) -> Dict[str, Any]:
    """把用户 DSL 条件转成 TSP 引擎的临时策略并回测（同一表达式引擎）。"""
    from data import tsp_engine as T
    d = list_specs()
    spec = next((x for x in d.get("strategies") or [] if x.get("id") == strategy_id), None)
    if not spec:
        return {"ok": False, "error": f"未找到策略 {strategy_id}"}

    def mk(expr: str):
        def fn(f, b):
            import numpy as np
            close = b["close"]
            arr = np.zeros_like(close, dtype=bool)
            # 逐日求值（表达式只依赖当日值）
            for i in range(60, len(close)):
                env = {"close": float(close[i]), "price": float(close[i]), "pct": float(b["pct"][i]),
                       "limit_up": float(f["limit_up"][i])}
                for k in ("ma5", "ma20", "ma60", "rsi14", "dif", "dea", "macd_hist", "vol_ratio5", "new_high60"):
                    v = f.get(k)
                    if v is not None and i < len(v):
                        x = float(v[i])
                        env[k] = x if x == x else 0.0
                try:
                    arr[i] = bool(eval(expr, {"__builtins__": {}, "abs": abs, "min": min, "max": max, "round": round}, env))
                except Exception:
                    arr[i] = False
            return arr
        return fn

    T.STRATEGIES["__user__"] = {"name": spec.get("name") or strategy_id,
                                "entry": mk(str(spec["entry"])),
                                "exit": mk(str(spec.get("exit") or "close < 0")) if spec.get("exit") else (lambda f, b: b["close"] < 0)}
    try:
        return T.backtest("__user__", limit)
    finally:
        T.STRATEGIES.pop("__user__", None)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="LLM 策略定制器")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prompt")
    sp = sub.add_parser("spec")
    sp.add_argument("json_str", nargs="?", default="")
    sp.add_argument("--spec-file", default="")
    sub.add_parser("list")
    bt = sub.add_parser("backtest")
    bt.add_argument("id")
    bt.add_argument("--limit", type=int, default=200)
    a = ap.parse_args(argv)
    if a.cmd == "prompt":
        out = {"ok": True, "prompt": prompt()}
    elif a.cmd == "spec":
        try:
            raw = a.json_str
            if a.spec_file:
                from pathlib import Path as _P
                raw = _P(a.spec_file).read_text(encoding="utf-8-sig")
            spec = json.loads(raw)
        except Exception as e:  # noqa: BLE001
            out = {"ok": False, "error": f"JSON 解析失败: {e}"}
        else:
            out = save_spec(spec)
    elif a.cmd == "backtest":
        out = backtest_spec(a.id, a.limit)
    else:
        out = list_specs()
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
