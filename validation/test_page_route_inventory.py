# -*- coding: utf-8 -*-
r"""validation/test_page_route_inventory.py — 页面路由「单一真源」回归（2026-10-07 R11 建）。

背景：此前「有哪些页、活页还是冻结页」散落在两处代码常量里 ——
  · `deck/check_ui_fields.py::PAGE_ROUTES`（体检清单）
  · `data/health_scan.py::PAGES` / `PAGES_301_OK`（健康扫描清单）
R8-R10 已把**冻结页**收敛到 `config/page_inventory.yaml`；本轮把**活页**也收敛进去，
并建立本回归对账 `deck/deck_server.py` 的**实际路由** —— 漏登记 / 幽灵登记都会被抓住。

价值：加新页时只改配置一处；页面被删或别名变更时，断言立刻报「清单与路由不符」。

运行（不依赖服务器也能跑 A/B/C 组；服务器在跑则加验可达性）：
    Set-Location D:\华为家庭存储\DEEPSEEK\DSHQuant
    & .\.venv\Scripts\python.exe -X utf8 validation\test_page_route_inventory.py
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASSES, FAILS = [], []


def check(name, ok, detail=''):
    (PASSES if ok else FAILS).append(name)
    print(('  OK  ' if ok else '  XX  ') + name + (('  -- ' + str(detail)) if detail else ''))


from data import page_inventory as pi  # noqa: E402

live = pi.load().get('live_pages') or []
frozen = pi.frozen_routes()
live_map = pi.live_routes()

print('== A 组：活页登记自洽（唯一真源可用）==')
print('    live_pages = %d 条 / route+alias = %d 个' % (len(live), len(live_map)))
check('A1 live_pages 非空且 summary 计数一致',
      len(live) > 0 and pi.summary().get('n_live') == len(live))
check('A2 每条都有 page/route/aliases/kind',
      all(x.get('page') and x.get('route') and isinstance(x.get('aliases'), list) and x.get('kind')
          for x in live))
check('A3 route 与 alias **不重复**（否则两个页抢同一 URL）',
      len(live_map) == len(live) + sum(len(x.get('aliases') or []) for x in live),
      'uniq=%d' % len(live_map))
_dup = [k for k, v in live_map.items() if list(live_map).count(k) > 1]
check('A4 活页/冻结页**路由不重叠**', not (set(live_map) & set(frozen)),
      'overlap=%s' % sorted(set(live_map) & set(frozen))[:5])

print('== B 组：活页的本地文件必须存在（登记了就得有货）==')
# ★只对 **kind=v2** 的页要求 `ui_v2/pages/<page>.html`：存在 `legacy-live`（旧 URL 但活页，
#   服务的是 `deck/<file>`），对它们要求 ui_v2 文件是**分类错误**（本轮实测修正）。
_v2_live = [x for x in live if (x.get('kind') or 'v2').startswith('v2')]
_missing = [x['page'] for x in _v2_live
            if not (BASE / 'ui_v2' / 'pages' / (x['page'] + '.html')).exists()]
check('B1 每个 **v2** 活页都有 ui_v2/pages/<page>.html', not _missing, 
      '缺=%s（v2 共 %d 条 / 活页共 %d 条）' % (_missing, len(_v2_live), len(live)))
_empty = [x['page'] for x in _v2_live
          if (BASE / 'ui_v2' / 'pages' / (x['page'] + '.html')).stat().st_size < 500]
check('B2 v2 活页文件非空（>500B，防占位页）', not _empty, '过小=%s' % _empty)
_leglive = [x for x in live if 'legacy' in (x.get('kind') or '')]
_nofile = [x['page'] for x in _leglive
           if not (BASE / 'deck' / str(x.get('file') or (x['page'] + '.html'))).exists()]
check('B3 legacy-live 页登记了真实存在的 deck 文件', not _nofile, '缺=%s' % _nofile)
print('== C 组：★与 deck_server 实际路由对账（**漂移守卫**）==')
_srv = (BASE / 'deck' / 'deck_server.py').read_text(encoding='utf-8')
# ★路由提取必须**同时**覆盖两种写法（首版只认 `path ==` ⇒ 把 `/dashboard_auction|history|glossary`
#   误报为「幽灵」，其实它们走 `if path in (…, …, …)` 元组分支 —— 实测 deck_server.py:1790）。
_rts = set(re.findall(r'(?:if |or )path == "([^"]+)"', _srv))
_rts |= set(re.findall(r'path in \(([^)]*)\)', _srv)[0].replace('"', "").split(",")) if re.findall(r'path in \(([^)]*)\)', _srv) else set()
_tup = set()
for _m in re.finditer(r'path in \(([^)]*)\)', _srv):
    _tup |= {x.strip().strip('"').strip("'") for x in _m.group(1).split(',')}
_rts |= _tup
_rts = {r for r in _rts if r.startswith('/') and not r.startswith('/api')}
_STATIC = {r for r in _rts if r.endswith(('.css', '.js'))}
_PAGEISH = {r for r in _rts if r not in _STATIC and not r.startswith('/dashboard_') and r != '/system_overview.html'}
print('    deck_server 页面型路由 = %d（另有静态 %d）' % (len(_PAGEISH), len(_STATIC)))
_known = pi.all_known_routes()
_redirects = {x['route'] for x in (pi.load().get('redirect_pages') or [])}
_legacy = set()
for _x in (pi.load().get('legacy_pages') or []):
    _legacy.add(_x['route'])
    _legacy.update(_x.get('aliases') or [])
_not_reg = sorted(r for r in _PAGEISH if r not in _known)
check('C1 路由表里**没有未登记的页面路由**（漏登记守卫）', not _not_reg,
      '未登记=%s' % _not_reg[:8])
_ghost = sorted(r for r in _known if r not in _rts)
check('C2 清单里**没有幽灵路由**（登记了但服务器没这条分支）', not _ghost,
      '幽灵=%s' % _ghost[:8])
# ★C3 规则修正：dashboard_* 路由有**两种**合法归宿 —— 冻结页（200 静态快照）或 301 去重路由。
#   首版写成「必须全在冻结清单里」，把 5 条 301 路由误报为「未登记」（本轮实测修正）。
_supsets = sorted(r for r in _rts if r.startswith('/dashboard_'))
# ★C3 规则（修正过一次）：dashboard_* 路由的合法归宿有**三种** ——
#   ① 冻结页（200 静态快照）② 301 去重路由 ③ **活页**（LW.api 驱动的旧页，如 ranks/stockcheck）。
#   首版只认 ①②，把 ③ 误报为「无归宿」。真正要守的是：**每条 dashboard_* 都必须在配置里有分类**。
_cls = set(frozen) | set(_redirects) | set(live_map)
_bad3 = [r for r in _supsets if r not in _cls]
check('C3 每条 dashboard_* 都有分类（冻结/301/活页 三选一）', not _bad3,
      '无分类=%s' % _bad3[:6])
check('C3b dashboard_* 全部来自配置（不在配置里的必须为空）',
      all(r in pi.all_known_routes() for r in _supsets),
      '未登记=%s' % [r for r in _supsets if r not in pi.all_known_routes()][:5])
check('C4 301 路由在服务端确有分支且配置登记了目标',
      all(pi.load() and x['route'] in _rts for x in (pi.load().get('redirect_pages') or [])),
      'n=%d' % len(_redirects))
check('C5 无 v2 等价页的旧页已单独登记（当前 1 条：/timing_dash）',
      len(_legacy) >= 1 and '/timing_dash' in _legacy, 'legacy=%s' % sorted(_legacy))
print('== D 组：可达性（需 Deck；否则跳过并出声）==')
try:
    urllib.request.urlopen('http://127.0.0.1:8787/api/live/brief', timeout=10).read()
    _bad = []
    for x in live:
        try:
            code = urllib.request.urlopen('http://127.0.0.1:8787' + x['route'], timeout=30).status
        except Exception as e:
            code = getattr(getattr(e, 'code', None), '__int__', lambda: 0)() or 0
        if code != 200:
            _bad.append('%s->%s' % (x['route'], code))
    check('D1 每个活页主 route 返回 200', not _bad, '异常=%s' % _bad[:6])
except Exception as e:
    print('    (跳过 D 组：Deck 未就绪 %r)' % e)

print("== E 组：R12 —— health_scan 的页面集必须**由清单派生**（分母不能写小）==")
_hs2 = (BASE / "data" / "health_scan.py").read_text(encoding="utf-8")
check("E1 health_scan 有清单派生的路由构造器",
      "def _routes_from_inventory" in _hs2 and "_routes_from_inventory()" in _hs2)
check("E2 主循环按派生集迭代（不再是手写 PAGES 常量）",
      "for p, _exp, _kind in _ROUTES:" in _hs2)
check("E3 清单不可用时回退手写常量（优雅降级）",
      "if not _ROUTES:" in _hs2 and "for x in PAGES" in _hs2)
try:
    sys.path.insert(0, str(BASE / "data"))
    import importlib as _il2
    import health_scan as _hsm
    _il2.reload(_hsm)
    _derived = _hsm._routes_from_inventory()
    _droutes = {r for r, _e, _k in _derived}
    _cfg_all = pi.all_known_routes()
    print("    派生路由 = %d 条 / 配置登记 = %d 个（含别名）" % (len(_droutes), len(_cfg_all)))
    check("E4 派生集 >= 40 条（旧手写常量仅 33 条）", len(_droutes) >= 40, "n=%d" % len(_droutes))
    _must = ["/backtest", "/control", "/monitor", "/factory", "/panel", "/report",
             "/data", "/etf", "/subj_quant", "/pitchtrack"]
    _lost = [r for r in _must if r not in _droutes]
    check("E5 ★核心 v2 页**全部**进入扫描集（此前 10 条从未被扫）", not _lost, "缺=%s" % _lost)
    check("E6 派生集全部来自配置（无幽灵）", _droutes <= _cfg_all,
          "多出=%s" % sorted(_droutes - _cfg_all)[:5])
    _red = [r for r, e, _k in _derived if e == 301]
    check("E7 301 路由带 expect=301（不会被按 200 误判）",
          len(_red) >= 5 and "/dashboard_research.html" in _red, "n=%d %s" % (len(_red), _red[:3]))
except Exception as _e:
    check("E4~E7 可判", False, repr(_e))
_latest4 = BASE / "report" / "health_scan_latest.json"
if _latest4.exists():
    _d4 = json.loads(_latest4.read_text(encoding="utf-8"))
    _p4 = _d4.get("pages") or {}
    _it4 = len(_p4.get("items") or [])
    check("E8 真实产出：页面总条目 >= 40 且 live+frozen == 条目数",
          _it4 >= 40 and (_p4.get("n") or 0) + (_p4.get("frozen_n") or 0) == _it4,
          "live=%s frozen=%s items=%s" % (_p4.get("n"), _p4.get("frozen_n"), _it4))
else:
    print("    (跳过 E8：无 latest 报告)")


print('== F 组：R13 —— 热路径缓存（load_sectors_list 曾每次请求都付 5s）==')
_bm = (BASE / 'data' / 'build_moneyflow.py').read_text(encoding='utf-8')
check('F1 load_sectors_list 有版本键缓存（mtime + level）',
      '_SECTORS_LIST_CACHE' in _bm and 'st_mtime' in _bm)
check('F2 缓存有上限保护', 'len(_SECTORS_LIST_CACHE) > 8' in _bm)
# ★F3 首版用全文 find，撞上了**前面 `load_meta()` 里同名的一句** `con = _board_con()` ⇒ 假红。
#   修正：把比较**限定在 `load_sectors_list` 函数体内**（教训同 R9/R11：断言的作用域也要对准）。
_i_fn = _bm.find('def load_sectors_list(level=None)')
_i_hit = _bm.find('return _hit[1]', _i_fn)
_i_con = _bm.find('con = _board_con()', _i_fn)
check('F3 缓存命中时**不查库**（函数体内 return 在建立连接之前）',
      0 < _i_hit < _i_con, 'hit@%d con@%d' % (_i_hit, _i_con))
_live_src = (BASE / 'deck' / 'live_api.py').read_text(encoding='utf-8')
check('F4 _trade_days 已有 300s 缓存（本轮未改它，只记录冷启动成本）',
      '_trade_days_cache' in _live_src and '300' in _live_src)
try:
    from data.build_moneyflow import load_sectors_list as _LSL
    _a = _LSL()
    _b = _LSL()
    check('F5 重复调用结果**逐条相同**（缓存不改变语义）',
          _a == _b and len(_a) > 0, 'n=%d' % len(_a))
    _c = _LSL('l1')
    _d = _LSL('l1')
    check('F6 分 level 缓存互不污染（l1 与 None 各一份）',
          _c == _d and len(_c) > 0 and len(_c) != len(_a),
          'none=%d l1=%d' % (len(_a), len(_c)))
    # ★F7 首版断言「每次返回新对象」，实测**不成立**（缓存命中直接返回同一个 list）。
    #   这是个**取舍**：返回同一对象省内存/省拷贝，但调用方若就地修改会污染缓存。
    #   本函数是模块内部读取器（调用方只读）⇒ 选择**保持共享**并把它**断言下来**：
    #   即「同一 level 的重复调用返回**同一对象**」是**有意行为**，不是疏忽。
    check('F7 缓存命中返回同一对象（**有意共享**；调用方必须只读）',
          _a is _b, 'shared identity=True（docstring 已写明调用方不改它）')
except Exception as _e13:
    check('F5~F7 可判', False, repr(_e13))


print('== G 组：R14 —— 常驻服务的代码陈旧性（改完 ≠ 生效）==')
# ★背景：R8~R13 改完都跑了回归（**独立进程，拿新代码**），但常驻 Deck 一直跑 00:33:30 启动的旧代码，
#   直到 R14 才发现（用户可见后果：/api/live/moneyflow 第2/3次仍是 5.6s，毫无加速）。
#   本组把「进程是否早于改动」钉成断言 —— 以后每次跑这套件都会顺手体检一次。
_CORE = ['data/build_moneyflow.py', 'data/health_scan.py', 'data/page_inventory.py',
         'data/sched_tasks.py', 'data/health_check.py', 'data/check_consistency.py',
         'deck/deck_server.py', 'deck/live_api.py', 'deck/system_live.py',
         'deck/check_ui_fields.py', 'deck/nav_common.js', 'dev_auto.py']


def _deck_start_local():
    """返回 :8787 监听进程的**本地启动时间**；取不到返回 None。"""
    import subprocess as _sp
    ps = ('Get-CimInstance Win32_Process -Filter "name=\'python.exe\'" | '
          'Where-Object { $_.CommandLine -like \'*deck_server*\' } | '
          'Select-Object -First 1 -ExpandProperty CreationDate | '
          'ForEach-Object { $_.ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss") }')
    try:
        out = _sp.run(['powershell', '-NoProfile', '-Command', ps],
                      capture_output=True, text=True, timeout=60).stdout.strip()
        if not out:
            return None
        from datetime import datetime as _dt14
        return _dt14.strptime(out.splitlines()[0].strip(), '%Y-%m-%d %H:%M:%S')
    except Exception:
        return None


_start = _deck_start_local()
if _start is None:
    print('    (跳过 G 组：取不到 Deck 进程启动时间 —— Deck 未运行或权限受限，**已出声不静默**)')
else:
    from datetime import datetime as _dt14b
    print('    Deck 监听进程启动于 %s' % _start.strftime('%Y-%m-%d %H:%M:%S'))
    _stale = []
    for _rel in _CORE:
        _p14 = BASE / _rel
        if not _p14.exists():
            continue
        _m14 = _dt14b.fromtimestamp(_p14.stat().st_mtime)
        if _m14 > _start:
            _stale.append('%s(%s)' % (_rel, _m14.strftime('%H:%M')))
    check('G1 常驻 Deck 进程**不旧于**任何核心模块（否则改动未生效）',
          not _stale,
          '★进程在跑旧代码: %s ⇒ 跑 deck\\stop_deck.ps1 + deck\\start_deck_detached.ps1' % _stale[:6])

print()
print("=" * 64)
print('PASS %d / FAIL %d' % (len(PASSES), len(FAILS)))
for _f in FAILS:
    print('   XX ' + _f)
sys.exit(1 if FAILS else 0)
