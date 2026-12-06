# -*- coding: utf-8 -*-
r"""validation/test_source_registry_parity.py — ★R78 组：数据源注册表的**双向 + 函数级**一致性

为什么有这一组（R78 实测）
--------------------------
AGENTS.md 强制动作 #1：「新增/扩展数据资产 → 必须登记进 `数据源软件\config\dshquant_map.yaml`……
源适配器另登 `config\sources.yaml`。**只加代码不登记 = 未完成**。」

★R78 实测（同级「数据源软件」）：**72 个域 / 105 条 adapter 引用（40 个模块）/ 40 个适配器文件** ⇒
  · 引用但文件不存在 = **0**（无悬空）
  · 文件存在但未被登记 = **0**（无孤儿）
  · **函数级**：引用的 `module:function` 在模块里不存在 = **0**
⇒ 权威注册表与适配器实现**双向一致**（本轮是「干净」结论 ⇒ 落成守卫）。

断言：
  A1 反证：合成「引用多一个文件」必须被检出
  A2 反证：合成「文件多一个未被登记」必须被检出
  B1 引自（sources.yaml）的模块 ⊆ 适配器文件（0 悬空）
  B2 适配器文件 ⊆ 引用模块（0 孤儿）
  B3 函数级：每条 `module:function` 的函数在模块里存在
  B4 同级「数据源软件」不存在时**明确跳过**（开源包可能不含它，不因此报红）

★R79/R80 增补（另一半权威注册表 `dshquant_map.yaml`）：
  B5 writers 指向的脚本都存在（0 悬空）      B6 `dshquant_root` 指向真仓（deck/deck_server.py + main.py 在）
  B7 反证：合成「writers 指向不存在」必须被检出      B10 assets 存在性（库/glob/同级回退）

★R350 增补（**refill 补下载通道 ↔ 注册表对偶**）：
  背景：`config/data_coverage.yaml::refill` 是数据页「补下载 / 手动触发」的执行真源；若它指向
  `dshquant_map.yaml` 未登记的脚本，等于**有一个没人知道的生产者**（违反 AGENTS 强制动作 #1）。
  实测 2026-10-16：20 条通道（12 cmd + 4 task，去重 14 个脚本）里漏登 1 个
  （`data/fetch_quality_tushare.py`，`quality` 行在用）⇒ 已补登记，并固化本检查。
  B14 refill 通道用的每个脚本都是已登记 writers（task 通道经 `config/tasks.yaml` 解析到 script）
  B15 反证：合成「refill 通道用了未登记脚本」必须被检出

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_source_registry_parity.py
"""
import ast
import glob
import re
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SR = BASE.parent / "数据源软件"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def diffs(ref_mods, files):
    return sorted(m for m in ref_mods if m not in files), sorted(f for f in files if f not in ref_mods)


print("== R78 组：数据源注册表一致性 ==")
print("-- A 反证 --")
_miss, _orph = diffs({"a", "b", "c"}, {"a", "b"})
check("A1 合成「引用多一个文件」必须被检出", _miss == ["c"])
_miss2, _orph2 = diffs({"a"}, {"a", "b"})
check("A2 ★反证：合成「文件多一个未登记」必须被检出", _orph2 == ["b"])

SY = SR / "config" / "sources.yaml"
AD = SR / "datasource" / "adapters"
if not (SY.exists() and AD.exists()):
    # ★R78 自伤修正：这里原写 check(..., True, ...) = **恒真断言** ⇒ R49 的断言强度台账当场报红。
    #   跳过不是断言（没有可证伪的判断），改为 print（与 R50 对 verify_promote 的处置一致）。
    print("  [SKIP] 未找到同级「数据源软件」⇒ 本组跳过（开源包可能不含该软件）")
else:
    import yaml
    _doc = yaml.safe_load(io.open(SY, encoding="utf-8-sig").read())
    _refs = set()

    def _walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "adapter" and isinstance(v, str):
                    _refs.add(v)
                _walk(v)
        elif isinstance(o, list):
            for x in o:
                _walk(x)

    _walk(_doc)
    _files = sorted(p.stem for p in AD.glob("*.py") if not p.stem.startswith("_"))
    _mods = {r.split(":")[0].strip() for r in _refs}
    _m, _o = diffs(_mods, _files)
    check("B1 注册表引用的适配器模块 ⊆ 适配器文件（0 悬空）", not _m,
          "引用 %d 条 / 模块 %d 个 / 文件 %d 个；悬空=%s" % (len(_refs), len(_mods), len(_files), _m[:6]))
    check("B2 适配器文件 ⊆ 注册表引用（0 孤儿）", not _o, "孤儿=%s" % (_o[:8] if _o else "无"))
    _lack = []
    for _r in sorted(_refs):
        if ":" not in _r:
            continue
        _mod, _fn = _r.split(":", 1)
        _p = AD / (_mod.strip() + ".py")
        if not _p.exists():
            continue
        try:
            _t = ast.parse(io.open(_p, encoding="utf-8-sig", errors="ignore").read())
            _names = {n.name for n in ast.walk(_t) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if _fn.strip() not in _names:
                _lack.append(_r)
        except Exception as e:
            _lack.append(_r + " (%s)" % str(e)[:30])
    check("B3 函数级：每条 module:function 的函数确实存在", not _lack,
          "核对 %d 条；缺失=%s" % (len(_refs), _lack[:5] if _lack else "无"))

print()
print("=" * 64)
# ★★R79：**对偶核对** —— 另一半权威注册表 `dshquant_map.yaml` 的 `writers` 指向的脚本是否都存在
#   （R78 查的是 sources.yaml ↔ adapters；本组补齐 map 侧：72 域 / 118 条 writers ⇒ 指向不存在 0）
_MAP = SR / "config" / "dshquant_map.yaml"
if not _MAP.exists():
    print("  [SKIP] 未找到 %s ⇒ 本组跳过" % _MAP)
else:
    _mdoc = yaml.safe_load(io.open(_MAP, encoding="utf-8-sig").read())
    _root = str(_mdoc.get("dshquant_root") or BASE).replace("/", str(Path("/")))
    _doms = _mdoc.get("domains") or []
    _w = []
    for _d in _doms:
        for _x in (_d.get("writers") or []):
            if isinstance(_x, str):
                _w.append(_x)
    _wmiss = [r for r in _w if not (Path(_root) / r).exists()]
    check("B5 dshquant_map.yaml 的 writers 指向的脚本都存在（0 悬空）", not _wmiss,
          "域 %d / writers %d 条；悬空=%s" % (len(_doms), len(_w), _wmiss[:6] if _wmiss else "无"))
    _rroot = Path(_root)
    _markers = [(_rroot / "deck" / "deck_server.py").exists(), (_rroot / "main.py").exists()]
    check("B6 ★dshquant_root 指向**真仓**（不是桩目录：deck/deck_server.py + main.py 都在）",
          _rroot.exists() and all(_markers),
          "%s ⇒ deck/deck_server.py=%s main.py=%s" % (_root, _markers[0], _markers[1]))
    check("B7 ★反证：合成「writers 指向不存在」必须被检出",
          bool([r for r in ["不存在的脚本.py"] if not (Path(_root) / r).exists()]))
    # ★★R350：**refill 通道 ↔ 注册表对偶**（R79 查 writers 是否存在；本组查「补下载通道用的脚本有没有被登记」）
    #   为什么必须有：`config/data_coverage.yaml::refill` 是数据页「补下载 / 手动触发」的执行真源，
    #   若它指向一个 dshquant_map.yaml 没登记的脚本，就等于**有一个没人知道的生产者**（AGENTS 强制动作 #1
    #   「新增数据资产必须登记注册表」）—— 页面能点、能跑、能改数，但注册表/一键更新完全看不见它。
    #   实测（2026-10-16 R350）：20 条通道里 12 条 cmd + 4 条 task（去重后 14 个脚本），曾漏登 1 个
    #   （`data/fetch_quality_tushare.py`，quality 行在用）⇒ 本检查就是那次漏登的固化。
    _cov = BASE / "config" / "data_coverage.yaml"
    _tsk = BASE / "config" / "tasks.yaml"
    if not _cov.exists():
        print("  [SKIP] 未找到 %s ⇒ B14 跳过" % _cov)
    else:
        _cv = yaml.safe_load(io.open(_cov, encoding="utf-8-sig").read()) or {}
        _rf = _cv.get("refill") or {}
        _tmap = {}
        if _tsk.exists():
            _tdoc = yaml.safe_load(io.open(_tsk, encoding="utf-8-sig").read()) or {}
            for _t in (_tdoc.get("tasks") or []):
                if _t.get("name"):
                    _tmap[_t["name"]] = _t.get("script")
        if not _rf:
            print("  [SKIP] data_coverage.yaml 没有 refill 段 ⇒ B14 跳过")
        else:
            _reg = set(_w)
            _chan, _cskip = [], []
            for _k, _v in sorted(_rf.items()):
                if not isinstance(_v, dict):
                    continue
                if _v.get("cmd"):
                    _chan.append((_k, "cmd", _v["cmd"][0] if isinstance(_v["cmd"], list) else _v["cmd"]))
                elif _v.get("task"):
                    _sc = _tmap.get(_v["task"])
                    if _sc:
                        _chan.append((_k, "task", _sc))
                    else:
                        _cskip.append("%s→%s（不在 tasks.yaml，另有守卫管）" % (_k, _v["task"]))
            _unreg = [(k, t, s) for (k, t, s) in _chan if s not in _reg]
            check("B14 ★refill 补下载通道用的每个脚本都是 dshquant_map.yaml 已登记 writers（0 未登记）",
                  not _unreg,
                  "通道 %d 条（cmd %d / task %d，去重脚本 %d 个）；未登记=%s；跳过=%s"
                  % (len(_chan), len([1 for c in _chan if c[1] == "cmd"]),
                     len([1 for c in _chan if c[1] == "task"]),
                     len({c[2] for c in _chan}), _unreg[:6] if _unreg else "无", _cskip or "无"))
            check("B15 ★反证：合成「refill 通道用了未登记脚本」必须被检出",
                  bool([s for s in ["data/不存在的新脚本.py"] if s not in _reg]))
# ★★R80：**assets 存在性**（R79 是 writers；本组补另一半）—— 判据已按实测修正三处：
#   ① 资产串常带描述后缀（`（6,482 行 / …）`）⇒ 先剥离；② glob 形态（`*.json`）要展开；
#   ③ 库路径要回退 `data/cache/` 与同级 `<SR>/`。
_ASSETS = []
for _d in _doms:
    for _x in (_d.get("assets") or []):
        if isinstance(_x, str):
            _ASSETS.append((_d.get("id"), _x))


def _clean(x):
    x = re.split(r"[（(]", x)[0]
    return x.split("——")[0].split("  ")[0].strip()


_apaths = [(i, _clean(x)) for i, x in _ASSETS if "::" not in x]
_atabs = [(i, _clean(x)) for i, x in _ASSETS if "::" in x]
_amiss = []
for _i, _r in _apaths:
    if any(ch in _r for ch in "*?["):
        if not (glob.glob(str(Path(_root) / _r)) + glob.glob(str(SR / _r))):
            _amiss.append("%s(glob)" % _r)
        continue
    if not ((Path(_root) / _r).exists() or (SR / _r).exists()):
        _amiss.append(_r)
check("B8 资产登记（路径型）全部真实存在", not _amiss,
      "路径型 %d 条；不存在=%s" % (len(_apaths), _amiss[:5] if _amiss else "无"))

import sqlite3 as _sq80
_abad = []
for _i, _r in _atabs:
    _db, _, _tb = _r.partition("::")
    _tb = _clean(_tb)
    _c = [Path(_root) / _db, Path(_root) / "data" / "cache" / _db, SR / _db, Path(_db)]
    _p = next((x for x in _c if x.exists()), None)
    if _p is None:
        _abad.append("%s(缺库)" % _r)
        continue
    try:
        _cc = _sq80.connect("file:" + _p.as_posix() + "?mode=ro", uri=True)
        _n = _cc.execute("SELECT COUNT(*) FROM sqlite_master WHERE type IN ('table','view') AND name=?", (_tb,)).fetchone()[0]
        _cc.close()
        if not _n:
            _abad.append("%s(缺表)" % _r)
    except Exception as _e:
        _abad.append("%s(%s)" % (_r, str(_e)[:20]))
check("B9 资产登记（表型）全部真实存在", not _abad,
      "表型 %d 条；缺失=%s" % (len(_atabs), _abad[:5] if _abad else "无"))
# ★★R81：**api_readers**（页面取数点）——**实测**（本地 8787 GET）：83 条引用 / 38 个去重端点 ⇒ **404 = 0**；
#   1 个 405（`/api/etf_map/refresh` 是刷新端点，非 GET）⇒ 存在但方法不同。
#   ★反证（关键）：随便编的 `/api/__definitely_missing__` 返回 **404** ⇒ 该探测**有判别力**（不是「什么都 200」）。
#   服务没起时：**print [SKIP]**（R78 纪律：跳过不是断言）。
_apirefs = []
for _d in _doms:
    for _x in (_d.get("api_readers") or []):
        if isinstance(_x, str):
            _apirefs.append(_x)
_apibad = [_x for _x in _apirefs if not _x.startswith("/")]
check("B10 api_readers 全部是路径形态（/…）", not _apibad and len(_apirefs) >= 30,
      "引用 %d 条；非路径=%s" % (len(_apirefs), _apibad[:4] if _apibad else "无"))

import socket as _sock81
_up81 = False
try:
    _s81 = _sock81.create_connection(("127.0.0.1", 8787), timeout=3)
    _s81.close()
    _up81 = True
except Exception:
    _up81 = False
if not _up81:
    print("  [SKIP] 8787 未监听 ⇒ 跳过 api_readers 实测（B11/A3）")
else:
    import urllib.request as _u81
    import urllib.error as _e81

    def _stat81(p):
        try:
            with _u81.urlopen(_u81.Request("http://127.0.0.1:8787" + p, method="GET"), timeout=15) as _r:
                return _r.status
        except _e81.HTTPError as _he:
            return _he.code
        except Exception:
            return None

    _n404 = _stat81("/api/__definitely_missing__")
    check("A3 ★反证：随机编造的 API 路径必须 404（证明探测有判别力）", _n404 == 404,
          "/api/__definitely_missing__ ⇒ %s" % _n404)
    _uniq = sorted(set(_apirefs))
    _bad = {p: _stat81(p) for p in _uniq}
    _miss = {p: c for p, c in _bad.items() if c == 404}
    _odd = {p: c for p, c in _bad.items() if c not in (200, 404, 405, 401, 403)}
    check("B11 ★实测：api_readers 每个端点都不是 404（405/401/403 算存在）", not _miss,
          "实测 %d 个端点；404=%s 其它异常=%s" % (len(_uniq), _miss if _miss else "无", _odd if _odd else "无"))
# ★★R82：交易日历的**格式陷阱**（已写进 `docs/数据边界全量明细.md` 第 53 条）——
#   `sector.db::trading_calendar.date` 是 **8 位 YYYYMMDD 字符串**；用破折号比较会**静默**少一整年：
#   `WHERE date <= '2026-10-08'` ⇒ 20251231（错）；`WHERE date <= '20261008'` ⇒ 20260930（对）。
_CAL = Path(_root) / "data" / "cache" / "sector.db"
if not _CAL.exists():
    print("  [SKIP] 未找到 %s ⇒ 跳过交易日历格式检查" % _CAL)
else:
    import sqlite3 as _sq82
    _c82 = _sq82.connect("file:" + _CAL.as_posix() + "?mode=ro", uri=True)
    _n82, _mn82, _mx82 = _c82.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM trading_calendar").fetchone()
    check("B12 交易日历 date 是 8 位 YYYYMMDD（不是破折号格式）",
          len(str(_mx82)) == 8 and len(str(_mn82)) == 8,
          "行数=%s 范围=%s~%s 长度=%s" % (_n82, _mn82, _mx82, len(str(_mx82))))
    _good82 = _c82.execute("SELECT MAX(date) FROM trading_calendar WHERE date <= '20261008'").fetchone()[0]
    _bad82 = _c82.execute("SELECT MAX(date) FROM trading_calendar WHERE date <= '2026-10-08'").fetchone()[0]
    _c82.close()
    check("B13 ★反证：破折号比较**必须**给出不同（错）答案 —— 证明该陷阱真实存在且本检查有判别力",
          str(_good82) != str(_bad82),
          "YYYYMMDD ⇒ %s ；破折号 ⇒ %s" % (_good82, _bad82))
# ★★R93：**账本写法普查** —— 权威注册表里的 `N,NNN 行` 数字有多少是「总量」而非「基数 × 周期」。
#   实测：行 122 条 / 数字 291 个，只有 7 行提到 asof、51 行提到 /日·基数·× ⇒ 多数会随时腐烂（见边界第 62 条）。
_MAP93 = SR / "config" / "dshquant_map.yaml"
if not _MAP93.exists():
    print("  [SKIP] 未找到 dshquant_map.yaml ⇒ 跳过账本普查")
else:
    import re as _re93
    _txt93 = io.open(_MAP93, encoding="utf-8-sig", errors="ignore").read()
    _nums93 = _re93.findall(r"[0-9]{1,3}(?:,[0-9]{3})+\s*行", _txt93)
    _asof93 = len([l for l in _txt93.splitlines() if "asof" in l.lower()])
    _cyc93 = len([l for l in _txt93.splitlines() if ("/日" in l or "基数" in l or "×" in l)])
    check("B16 账本写法普查：数字可复现（>100 个）且 asof/周期标注均存在",
          len(_nums93) > 100 and _asof93 > 0 and _cyc93 > 0,
          "N,NNN 行 数字 = %d；带 asof 行 = %d；带 /日·基数·× 行 = %d" % (len(_nums93), _asof93, _cyc93))
    _bd93 = io.open(BASE / "docs" / "数据边界全量明细.md", encoding="utf-8-sig", errors="ignore").read()
    _i62 = _bd93.find("## 62.")
    check("B17 ★账本写法纪律已登记（边界第 62 条，内容特征挂钩）",
          _i62 > 0 and "账本写法" in _bd93[_i62:_i62 + 200])
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)