# -*- coding: utf-8 -*-
r"""validation/test_quantlab_api.py — ★2026-12-06 quantlab 的 deck 路由与 API 守卫

为什么有这一组
--------------
能力接进来不等于**能被人用到**。本仓的口径是：页面/客户端只能通过 HTTP API 消费，
所以 `quantlab` 必须满足三条：
  1. 路由真的挂在 `deck/deck_server.py` 里，且端点与 `quantlab.api` 的实现一一对应；
  2. 任何端点都返回**严格 JSON 安全**的 dict，且失败是 `ok:false` 而不是 500 抛栈；
  3. 体积有预算（页面里 `fetch` 一次不能拖回上百 KB 的日期轴/自助法样本）。

断言
----
  A1 deck_server 里有 `/api/quantlab/` 分支且委派给 `quantlab.api`
  A2 11 个端点齐全（status/zoos/alphas/bench/archives/deepcheck/riskxray/regime/
     strategies/decay/selftest）
  A3 `status`/`zoos`/`alphas` 严格 JSON 安全 + 体积预算（status<12KB / zoos<2KB /
     alphas(limit=5)<4KB）
  A4 反证：未知 zoo → `ok:false` 且带 error（不抛异常）
  A5 反证：不存在的归档 key → `ok:false` 且带 error
  A6 反证：空 weights → `ok:false`（不得拿全 0 权重算出一个「健康」报告）
  A7 缓存：同参数第二次调用 `cached=True`（避免页面反复触发 30s 计算）
  A8 CLI：`python -m quantlab zoos` 子进程 rc=0 且输出 478
  A9 端点只读：`output/quantlab/` 不因只读调用增加文件

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_api.py
"""
import io
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = Path(__file__).resolve().parent.parent

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def size(obj):
    return len(json.dumps(obj, ensure_ascii=False, allow_nan=False))


print("== 2026-12-06 quantlab API / deck 路由 ==")

SRC = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8").read()
ENDPOINTS = ["status", "zoos", "alphas", "bench", "archives", "deepcheck",
             "riskxray", "regime", "strategies", "decay", "selftest"]

# A1 —— 路由挂载
check("A1 deck_server 有 /api/quantlab/ 分支并委派 quantlab.api",
      'path.startswith("/api/quantlab/")' in SRC and "from quantlab import api" in SRC,
      "branch=%s import=%s" % ('path.startswith("/api/quantlab/")' in SRC,
                               "from quantlab import api" in SRC))

# A2 —— 端点齐全（源码里每个端点都有分支 + api 里真的有同名函数）
import quantlab.api as api  # noqa: E402

_missing_src = [e for e in ENDPOINTS if ('_ep == "%s"' % e) not in SRC]
_missing_api = [e for e in ENDPOINTS if not callable(getattr(api, e, None))]
check("A2 %d 个端点齐备（deck 分支 + api 函数）" % len(ENDPOINTS),
      not _missing_src and not _missing_api,
      "src_missing=%s api_missing=%s" % (_missing_src, _missing_api))

# A3 —— JSON 安全 + 体积预算
_sizes, _safe, _err = {}, True, None
try:
    _status = api.status()
    _zoos = api.zoos()
    _alphas = api.alphas("academic", 5)
    for nm, obj in (("status", _status), ("zoos", _zoos), ("alphas", _alphas)):
        _sizes[nm] = size(obj)
except Exception as exc:  # noqa: BLE001
    _safe, _err = False, "%s: %s" % (type(exc).__name__, exc)
_budget = _safe and _sizes.get("status", 1e9) < 12288 and _sizes.get("zoos", 1e9) < 2048 \
    and _sizes.get("alphas", 1e9) < 4096
check("A3 status/zoos/alphas 严格 JSON 安全 + 体积预算", bool(_budget),
      _err or "sizes=%s B" % _sizes)

# A4 —— 反证：未知 zoo
try:
    _bad_zoo = api.bench(zoo="definitely_not_a_zoo", n=20, start="2024-01-01")
    _ok4 = (_bad_zoo.get("ok") is False and bool(_bad_zoo.get("error")))
    _d4 = "ok=%s error=%s" % (_bad_zoo.get("ok"), str(_bad_zoo.get("error"))[:80])
except Exception as exc:  # noqa: BLE001
    _ok4, _d4 = False, "raised %s: %s" % (type(exc).__name__, exc)
check("A4 反证：未知 zoo → ok:false（不抛）", _ok4, _d4)

# A5 —— 反证：不存在的归档 key
try:
    _bad_key = api.deepcheck("__no_such_archive__")
    _ok5 = _bad_key.get("ok") is False and bool(_bad_key.get("error"))
    _d5 = "ok=%s error=%s" % (_bad_key.get("ok"), str(_bad_key.get("error"))[:70])
except Exception as exc:  # noqa: BLE001
    _ok5, _d5 = False, "raised %s: %s" % (type(exc).__name__, exc)
check("A5 反证：不存在归档 key → ok:false（不抛）", _ok5, _d5)

# A6 —— 反证：空 weights
try:
    _bad_w = api.riskxray("", "2024-01-01")
    _ok6 = _bad_w.get("ok") is False and bool(_bad_w.get("error"))
    _d6 = "ok=%s error=%s" % (_bad_w.get("ok"), str(_bad_w.get("error"))[:70])
except Exception as exc:  # noqa: BLE001
    _ok6, _d6 = False, "raised %s: %s" % (type(exc).__name__, exc)
check("A6 反证：空 weights → ok:false（不拿全 0 权重出健康报告）", _ok6, _d6)

# A7 —— 缓存
try:
    api.cache_clear()
    _c1 = api.regime("hs300,zz500", "2024-01-01")
    _c2 = api.regime("hs300,zz500", "2024-01-01")
    _ok7 = bool(_c1.get("ok")) and _c2.get("cached") is True
    _d7 = "first_cached=%s second_cached=%s" % (_c1.get("cached"), _c2.get("cached"))
except Exception as exc:  # noqa: BLE001
    _ok7, _d7 = False, "raised %s: %s" % (type(exc).__name__, exc)
check("A7 缓存：同参数第二次 cached=True", _ok7, _d7)

# A8 —— CLI 子进程
try:
    _p = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "quantlab", "zoos"],
                        cwd=str(BASE), capture_output=True, text=True, timeout=180)
    _cli_obj = json.loads(_p.stdout)
    _ok8 = _p.returncode == 0 and _cli_obj.get("total") == 478
    _d8 = "rc=%s total=%s" % (_p.returncode, _cli_obj.get("total"))
except Exception as exc:  # noqa: BLE001
    _ok8, _d8 = False, "%s: %s" % (type(exc).__name__, exc)
check("A8 CLI：python -m quantlab zoos rc=0 且 total=478", _ok8, _d8)

# A9 —— 只读
_qdir = BASE / "output" / "quantlab"
_before = len(list(_qdir.glob("*.json"))) if _qdir.is_dir() else 0
api.status()
api.zoos()
api.alphas("academic", 3)
api.bench(zoo="academic", n=20, start="2024-06-01", top=3, n_random_seeds=2)
_after = len(list(_qdir.glob("*.json"))) if _qdir.is_dir() else 0
check("A9 只读：API 调用不新增 output/quantlab 文件", _before == _after,
      "before=%d after=%d" % (_before, _after))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
