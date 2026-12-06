# -*- coding: utf-8 -*-
r"""validation/test_agent_gateway.py — ★2026-11-27 P0-3：Agent/MCP 最小权限网关

为什么有这一组
--------------
Deck 42 个 `/api/live/*` 路由原先无 API 鉴权；QuantDinger 的四件套 = token+scope /
`paper_only` / 服务端总开关 / allowlist+审计。本组守 `deck/agent_gateway.py` 的判据与接线。

断言
----
  A1 网关未启用 ⇒ 直接放行（零行为变化）
  A2 无 token / 错 token ⇒ 401
  A3 reader 读放行、写 ⇒ 403（scope 不足）
  A4 `paper_only` token 调 `/api/decide` ⇒ 403 paper_only
  A5 live token 但服务端 `live_trading_enabled=false` ⇒ 403 live_disabled_server
  A6 开关打开 ⇒ live token 放行
  A7 allowlist 外 ⇒ 403 route_not_allowlisted
  A8 审计：拒绝也落 `logs/agent_audit.jsonl`（只追加、含 reason）
  B1 接线：deck_server 的 do_GET/do_POST 调 enforce；示例配置存在
  B2 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_agent_gateway.py
"""
import io
import json
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-27 Agent 网关组 ==")
from deck import agent_gateway as G                             # noqa: E402

pol = {"enabled": True, "live_trading_enabled": False,
       "tokens": [{"name": "reader", "sha256": G._sha("t-read"), "scopes": ["read"], "paper_only": True},
                  {"name": "paper", "sha256": G._sha("t-paper"),
                   "scopes": ["read", "write", "backtest"], "paper_only": True},
                  {"name": "live", "sha256": G._sha("t-live"),
                   "scopes": ["read", "write", "live"], "paper_only": False}]}
h = lambda t: {"Authorization": "Bearer " + t}

check("A1 未启用 ⇒ 放行", G.authorize({}, "/api/live/x", "GET", {"enabled": False})[0] is True)
check("A2 无/错 token ⇒ 401",
      G.authorize({}, "/api/live/x", "GET", pol)[1] == 401
      and G.authorize(h("bad"), "/api/live/x", "GET", pol)[1] == 401)
check("A3 reader 读放行 / 写 403",
      G.authorize(h("t-read"), "/api/live/x", "GET", pol)[0] is True
      and G.authorize(h("t-read"), "/api/live/x", "POST", pol)[1] == 403)
check("A4 paper_only 调 /api/decide ⇒ paper_only",
      G.authorize(h("t-paper"), "/api/decide", "POST", pol)[2] == "paper_only")
check("A5 live token + 服务端关 ⇒ live_disabled_server",
      G.authorize(h("t-live"), "/api/decide", "POST", pol)[2] == "live_disabled_server")
check("A6 服务端开 + live token ⇒ 放行",
      G.authorize(h("t-live"), "/api/decide", "POST", dict(pol, live_trading_enabled=True))[0] is True)
check("A7 allowlist 外 ⇒ 403",
      G.authorize(h("t-read"), "/api/other", "GET",
                  dict(pol, allow_routes=["/api/live/"]))[2] == "route_not_allowlisted")

# A8 审计：直接调 audit 写临时文件（不污染真实 logs）
tmp = Path(tempfile.mkdtemp(prefix="ag_guard_")) / "audit.jsonl"
_old = G.AUDIT
G.AUDIT = tmp
try:
    G.audit(False, 403, "paper_only", "/api/decide", "POST", {"name": "paper"})
    lines = [json.loads(x) for x in tmp.read_text(encoding="utf-8").splitlines() if x.strip()]
finally:
    G.AUDIT = _old
check("A8 审计落盘（拒绝也记，含 reason）",
      len(lines) == 1 and lines[0]["reason"] == "paper_only" and lines[0]["ok"] is False,
      lines[:1])

src = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8").read()
check("B1 接线：do_GET/do_POST 调 enforce；示例配置存在",
      src.count("_ag_" + "enforce(self)") >= 2 and (BASE / "config" / "agent_tokens.json.example").exists())

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_agent_gateway.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
