# -*- coding: utf-8 -*-
r"""deck/agent_gateway.py — Agent/MCP 最小权限网关（借鉴 QuantDinger `/api/agent/v1` + `mcp_server`）

═══ 为什么（2026-11-27，QuantDinger 评审 P0-3）═══
Deck 是本地 `ThreadingHTTPServer`，42 个 `/api/live/*` 路由**没有任何 API 鉴权**；
HARNESS/Agent 一旦能发 HTTP，就能调任何接口（包括写决策/下单/改数据）。QuantDinger 的四件套是：
  ① **token + scope**（read / backtest / paper / live）；② **token 级 `paper_only`**；
  ③ **服务端总开关**（默认关）；④ **allowlist + 每次调用审计**。

本模块是**库**（不启动服务）：
  · `load_policy()` 读 `config/agent_tokens.json`（**只存 sha256，不存明文**；缺失 ⇒ 关）；
  · `authorize(headers, path, method)` → `(ok, code, reason, ctx)`；
  · `audit(...)` 追加 `logs/agent_audit.jsonl`（谁/何时/路由/结果，只追加）。
`deck/deck_server.py` 在 `do_GET/do_POST` 入口调用 `enforce()`；**默认 `enabled=false` ⇒ 零行为变化**。

生成 token 哈希：`python deck/agent_gateway.py --hash <token>`。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
POLICY = BASE / "config" / "agent_tokens.json"
AUDIT = BASE / "logs" / "agent_audit.jsonl"

READ_PREFIXES = ("/api/live/", "/api/portfolio", "/api/health", "/api/data", "/api/task")
#: 需要 `live` scope 且 `paper_only=false` 的“真钱/写决策”路由（保守列法，新增请补这里）
LIVE_PREFIXES = ("/api/decide", "/api/exec", "/api/live/paper_order", "/api/live/live_order",
                 "/api/order", "/api/trade", "/api/live/refill")


def _sha(tok: str) -> str:
    return hashlib.sha256(str(tok).encode("utf-8")).hexdigest()


def load_policy(path: Path = POLICY) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:                                            # noqa: BLE001
        return {}


def _tokens(policy: dict) -> dict:
    out = {}
    for t in policy.get("tokens") or []:
        if not isinstance(t, dict):
            continue
        h = str(t.get("sha256") or "").lower()
        if len(h) == 64:
            out[h] = t
    return out


def _route_allowed(policy: dict, path: str) -> bool:
    allow = policy.get("allow_routes")
    if not allow:
        return True
    return any(str(path).startswith(str(p)) for p in allow)


def authorize(headers, path: str, method: str = "GET", policy: dict | None = None):
    """返回 (ok, http_code, reason, ctx)。`policy=None` 时读文件。"""
    pol = load_policy() if policy is None else policy
    if not pol.get("enabled"):
        return True, 200, "disabled", {"mode": "disabled"}

    def h(name: str) -> str:
        try:
            for k, v in (headers or {}).items():
                if str(k).lower() == name.lower():
                    return str(v)
        except Exception:                                        # noqa: BLE001
            pass
        return ""

    tok = ""
    auth = h("Authorization")
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
    tok = tok or h("X-Agent-Token")
    if not tok:
        return False, 401, "missing_token", {}
    meta = _tokens(pol).get(_sha(tok))
    if not meta:
        return False, 401, "bad_token", {}

    scopes = {str(x).lower() for x in (meta.get("scopes") or [])}
    method = str(method or "GET").upper()
    if not _route_allowed(pol, path):
        return False, 403, "route_not_allowlisted", {"name": meta.get("name")}
    live_route = any(str(path).startswith(p) for p in LIVE_PREFIXES)
    if live_route:
        if bool(meta.get("paper_only", True)):
            return False, 403, "paper_only", {"name": meta.get("name")}
        if "live" not in scopes:
            return False, 403, "scope_live_required", {"name": meta.get("name")}
        if not bool(pol.get("live_trading_enabled")):
            return False, 403, "live_disabled_server", {"name": meta.get("name")}
    if method in ("POST", "PUT", "PATCH", "DELETE") and "write" not in scopes and "live" not in scopes:
        return False, 403, "scope_write_required", {"name": meta.get("name")}
    if "read" not in scopes and "backtest" not in scopes and "write" not in scopes and "live" not in scopes:
        return False, 403, "no_scope", {"name": meta.get("name")}
    return True, 200, "ok", {"name": meta.get("name"), "scopes": sorted(scopes),
                             "paper_only": bool(meta.get("paper_only", True))}


def audit(ok: bool, code: int, reason: str, path: str, method: str, ctx: dict | None = None) -> None:
    try:
        AUDIT.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ok": bool(ok),
               "code": int(code), "reason": reason, "path": str(path)[:200],
               "method": str(method), "ctx": ctx or {}}
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:                                            # noqa: BLE001
        pass


def enforce(handler) -> bool:
    """在 BaseHTTPRequestHandler 入口调用；返回 True=放行。拒绝时直接写响应。"""
    try:
        ok, code, reason, ctx = authorize(handler.headers, handler.path.split("?")[0],
                                          getattr(handler, "command", "GET"))
    except Exception as e:                                       # noqa: BLE001
        ok, code, reason, ctx = False, 500, "gateway_error:%s" % e, {}
    audit(ok, code, reason, handler.path.split("?")[0], getattr(handler, "command", "GET"), ctx)
    if ok:
        return True
    try:
        body = json.dumps({"ok": False, "error": reason}, ensure_ascii=False).encode("utf-8")
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    except Exception:                                            # noqa: BLE001
        pass
    return False


def _selftest() -> int:
    pol = {"enabled": True, "live_trading_enabled": False,
           "tokens": [{"name": "reader", "sha256": _sha("t-read"),
                       "scopes": ["read"], "paper_only": True},
                      {"name": "paper", "sha256": _sha("t-paper"),
                       "scopes": ["read", "write", "backtest"], "paper_only": True},
                      {"name": "live", "sha256": _sha("t-live"),
                       "scopes": ["read", "write", "live"], "paper_only": False}]}
    tests = []

    def chk(n, ok, d=""):
        tests.append((n, bool(ok), d))

    h = lambda t: {"Authorization": "Bearer " + t}
    chk("A1 无 token ⇒ 401", authorize({}, "/api/live/data", "GET", pol)[1] == 401)
    chk("A2 错 token ⇒ 401", authorize(h("nope"), "/api/live/data", "GET", pol)[1] == 401)
    chk("A3 reader 读 OK", authorize(h("t-read"), "/api/live/data", "GET", pol)[0] is True)
    chk("A4 reader 写 ⇒ 403", authorize(h("t-read"), "/api/live/data", "POST", pol)[1] == 403)
    chk("A5 paper token 调 decide ⇒ paper_only 403",
        authorize(h("t-paper"), "/api/decide", "POST", pol)[2] == "paper_only")
    chk("A6 live token 但服务端关 ⇒ live_disabled_server",
        authorize(h("t-live"), "/api/decide", "POST", pol)[2] == "live_disabled_server")
    pol2 = dict(pol, live_trading_enabled=True)
    chk("A7 开关打开 + live scope ⇒ 放行",
        authorize(h("t-live"), "/api/decide", "POST", pol2)[0] is True)
    pol3 = dict(pol, allow_routes=["/api/live/data"])
    chk("A8 allowlist 外 ⇒ 403",
        authorize(h("t-read"), "/api/other", "GET", pol3)[2] == "route_not_allowlisted")
    bad = sum(1 for _, ok, _ in tests if not ok)
    for n, ok, d in tests:
        print(("  OK  " if ok else "  XX  ") + n + (("  -- " + str(d)) if d else ""))
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 0 if bad == 0 else 1


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Agent 网关（token/scope/paper_only/allowlist/审计）")
    ap.add_argument("--hash", default="", help="打印 token 的 sha256（填进 config/agent_tokens.json）")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.hash:
        print(_sha(a.hash))
        return 0
    return _selftest()


if __name__ == "__main__":
    raise SystemExit(main())
