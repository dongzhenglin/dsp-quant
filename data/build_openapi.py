# -*- coding: utf-8 -*-
r"""data/build_openapi.py — 从 Deck 路由源码生成 OpenAPI 3.0 规范（漂移守卫的基线）

═══ 为什么（2026-11-27，QuantDinger 评审 P1-2）═══
QuantDinger 用 `app/openapi/` + Spectral + `openapi-ci` 守契约；本仓 Deck 有 42 个 `/api/live/*`
路由，但没有 spec。本脚本**从源码提取**（不手写第二份清单）：
  · `deck/live_api.py` 的 `_ENDPOINTS`（GET 探针清单）→ `get`；
  · `deck/deck_server.py` 里出现的 `/api/...` 字面量（POST/其它）→ `post`（若不在 GET 清单里）。
输出 `output/openapi.json`；`validation/test_openapi_drift.py` 用同一函数做**漂移**检查。

用法：python data/build_openapi.py [--out output/openapi.json]
"""
from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LIVE = BASE / "deck" / "live_api.py"
SERVER = BASE / "deck" / "deck_server.py"
OUT = BASE / "output" / "openapi.json"

_PAT = re.compile(r'"(/api/[A-Za-z0-9_\-/]+)"')


def _endpoints() -> list:
    src = LIVE.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_ENDPOINTS" for t in node.targets):
            return [x.value for x in node.value.elts if isinstance(x, ast.Constant)
                    and isinstance(x.value, str)]
    return []


def _server_paths() -> list:
    return sorted(set(_PAT.findall(SERVER.read_text(encoding="utf-8"))))


def build() -> dict:
    gets = _endpoints()
    others = [p for p in _server_paths() if p not in gets and p.startswith("/api/")]
    paths = {}
    for p in gets:
        paths.setdefault(p, {})["get"] = {"summary": "Deck live GET", "responses": {"200": {"description": "OK"}}}
    for p in others:
        paths.setdefault(p, {}).setdefault("post", {
            "summary": "Deck POST", "responses": {"200": {"description": "OK"}}})
    return {
        "openapi": "3.0.3",
        "info": {"title": "DSHQuant Deck API", "version": "1.0.0",
                 "description": "从 deck/live_api.py::_ENDPOINTS 与 deck/deck_server.py 字面量提取（自动生成，勿手改）"},
        "paths": dict(sorted(paths.items())),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    spec = build()
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[openapi] %d paths → %s" % (len(spec["paths"]), out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
