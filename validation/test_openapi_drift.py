# -*- coding: utf-8 -*-
r"""validation/test_openapi_drift.py — ★2026-11-27 P1-2：Deck OpenAPI 漂移守卫

为什么有这一组
--------------
QuantDinger 用 OpenAPI + Spectral + CI 守接口契约；本仓 42 个 `/api/live/*` 路由没有 spec。
`data/build_openapi.py` 从源码**自动生成** spec（不手写第二份清单）——本组守：
  A1 spec 覆盖 `live_api._ENDPOINTS` 的全部 GET 路径
  A2 spec 的每个路径都真的在源码里出现（无幽灵路由）
  A3 生成确定（两次构建逐字相同）
  A4 输出文件可落盘（`output/openapi.json` 结构合法：openapi/info/paths）
  B1 接线：build_openapi 从源码提取（不是硬编码清单）；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_openapi_drift.py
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


print("== 2026-11-27 OpenAPI 漂移组 ==")
from data import build_openapi as B                             # noqa: E402

spec = B.build()
gets = B._endpoints()
paths = spec["paths"]
missing = [p for p in gets if p not in paths or "get" not in paths[p]]
check("A1 spec 覆盖全部 _ENDPOINTS（GET）", not missing,
      {"endpoints": len(gets), "spec_paths": len(paths), "missing": missing[:5]})

src = io.open(BASE / "deck" / "live_api.py", encoding="utf-8").read() + \
      io.open(BASE / "deck" / "deck_server.py", encoding="utf-8").read()
ghost = [p for p in paths if p not in src]
check("A2 spec 无幽灵路由（每个路径都在源码出现）", not ghost, ghost[:5])

spec2 = B.build()
check("A3 生成确定（两次构建逐字相同）",
      json.dumps(spec, sort_keys=True) == json.dumps(spec2, sort_keys=True))

tmp = Path(tempfile.mkdtemp(prefix="oa_")) / "openapi.json"
tmp.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
ok4 = tmp.read_text(encoding="utf-8")
d = json.loads(ok4)
check("A4 落盘结构合法（openapi/info/paths）",
      d.get("openapi", "").startswith("3.") and isinstance(d.get("info"), dict)
      and isinstance(d.get("paths"), dict) and len(d["paths"]) > 20,
      {"paths": len(d.get("paths") or {})})

gen = io.open(BASE / "data" / "build_openapi.py", encoding="utf-8").read()
check("B1 接线：自动提取（_ENDPOINTS/ast）+ 已登记 README",
      "_ENDPOINTS" in gen and "ast.parse" in gen
      and "test_openapi_drift.py" in io.open(BASE / "validation" / "README.md",
                                             encoding="utf-8-sig").read())

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
