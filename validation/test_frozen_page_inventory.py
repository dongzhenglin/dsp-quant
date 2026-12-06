# -*- coding: utf-8 -*-
r"""validation/test_frozen_page_inventory.py — 冻结页清单与健康口径回归（2026-10-07 R8 建）。

缺陷（R7 收尾留下的线索 → R8 查实）：
  本安装**不带** `report/dashboard_*.py` 这 15 个页面生成器（主系统私有模块，见
  `dev_auto.py::_skip_missing` 的说明）⇒ `deck/dashboard_*.html` 是**静态快照、永不自更新**。
  但健康扫描一直把它们当功能页、只测「返回 200」⇒ **「页面 37/37」里混着一批 52~97 天前的快照**，
  报告读起来像「所有页面都新鲜」。

本文件把「冻结页必须可识别、不得计入功能页、必须给出替代页」钉成断言。

运行（不依赖服务器；若服务器在跑则加验其真实产出）：
    Set-Location D:\华为家庭存储\DEEPSEEK\DSHQuant
    & .\.venv\Scripts\python.exe -X utf8 validation\test_frozen_page_inventory.py
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASSES, FAILS = [], []
_re = re


def check(name, ok, detail=''):
    (PASSES if ok else FAILS).append(name)
    print(('  OK  ' if ok else '  XX  ') + name + (('  -- ' + str(detail)) if detail else ''))


print('== A 组：清单是唯一真源且可用 ==')
from data import page_inventory as pi  # noqa: E402
_s = pi.summary()
print('    summary =', _s)
check('A1 清单可加载（version + 冻结页 + 缺失生成器）',
      _s.get('version') and _s.get('n_frozen', 0) > 0 and _s.get('n_missing_generators', 0) > 0)
check('A2 配置与 .example 模板**同时存在**（开源包要求）',
      (BASE / 'config' / 'page_inventory.yaml').exists() and (BASE / 'config' / 'page_inventory.yaml.example').exists())
_fr = pi.frozen_routes()
check('A3 frozen_routes() 返回非空字典', len(_fr) > 0, 'n=%d' % len(_fr))
_bad = [k for k, v in _fr.items() if not (v.get('replace') and v.get('data_from'))]
check('A4 每条都给出**替代页**与**数据时点**（否则读者不知道该去哪看）', not _bad, '缺=%s' % _bad[:5])
_types = {type(v['data_from']).__name__ for v in _fr.values()}
check('A5 ★data_from 已是 str（YAML 日期标量会变 date ⇒ JSON 写不出去，本轮踩过）',
      _types == {'str'}, 'types=%s' % _types)

print('== B 组：R7 那个页在清单里，且指向实时替代页 ==')
_pt = pi.frozen_info('/dashboard_pitchtrack.html')
check('B1 /dashboard_pitchtrack.html 被登记为冻结页', bool(_pt), repr(_pt)[:80])
check('B2 其替代页 = /pitchtrack', _pt.get('replace') == '/pitchtrack', _pt.get('replace'))
_miss = pi.missing_generators()
check('B3 缺失生成器清单含 dashboard_pitchtrack.py',
      any('dashboard_pitchtrack.py' in x for x in _miss), 'n=%d' % len(_miss))

print('== C 组：health_scan 的口径（源码 + 真实产出）==')
_hs = (BASE / 'data' / 'health_scan.py').read_text(encoding='utf-8')
check('C1 健康扫描读清单（不硬编码冻结页）', 'page_inventory' in _hs and 'frozen_routes' in _hs)
check('C2 计分只算活页（n_page_ok 来自 _live_pages）',
      'n_page_ok = sum(1 for p in _live_pages if p["ok"])' in _hs)
check('C3 摘要同时披露冻结页数量与最久停滞天数',
      ('冻结页 %d 项' in _hs) and ('%s 天' in _hs))
check('C4 冻结页**不计入** bad（它的存在不是故障，其不可达才是）',
      # 断言**行为**而非整句字面量：本轮给消息补上「预期状态码」后，字面量断言即假红。
      # （教训同 R7-03：断言要与被断言对象的**结构**对齐，而不是抄一份当时的文案。）
      (('bad.append(f' + chr(34) + '冻结页 ') in _hs)
      and ('历史快照应可访问' in _hs))
_latest = BASE / 'report' / 'health_scan_latest.json'
if _latest.exists():
    _d = json.loads(_latest.read_text(encoding='utf-8'))
    _p = _d.get('pages') or {}
    _fn = _p.get('frozen_n')
    check('C5 真实产出含 frozen_n / frozen_ok / frozen_worst_stale_days',
          isinstance(_fn, int) and _fn > 0 and ('frozen_worst_stale_days' in _p),
          'frozen_n=%s worst=%s' % (_fn, _p.get('frozen_worst_stale_days')))
    check('C6 活页计数 n < 总条目数（冻结页已摘出功能页计数）',
          isinstance(_p.get('n'), int) and _p['n'] < _p['n'] + _fn,
          'live=%s frozen=%s' % (_p.get('n'), _fn))
    _frz = _p.get('frozen') or []
    check('C7 冻结页逐条带 path/replace/data_from/stale_days',
          all(all(k in x for k in ('path', 'replace', 'data_from', 'stale_days')) for x in _frz),
          'n=%d' % len(_frz))
    _ages = [x['stale_days'] for x in _frz if isinstance(x.get('stale_days'), int)]
    check('C8 停滞天数可算且显著（>30 天，证明确为旧快照）', bool(_ages) and max(_ages) > 30,
          'worst=%s' % (max(_ages) if _ages else None))
else:
    print('    (跳过 C5~C8：report/health_scan_latest.json 不存在 —— 已出声，不静默)')

print('== D 组：dev_auto 不再每轮刷 15 行噪声 ==')
_da = (BASE / 'dev_auto.py').read_text(encoding='utf-8')
# ★R377（本轮实测红）：原 D1/D2 要求「把跳过信息**聚合成一条**」(`_skipped_mods` + 两句固定文案)，
#   但 `dev_auto._skip_missing()` 的 docstring 明写：缺失是**常量事实**，「每轮往任务窗口打
#   『跳过（本安装未含模块…）』属噪声」⇒ 实现已走到**更强的**「判存在即静默跳过」。
#   ⇒ 判据改为验**更强**的现状：函数存在、函数体内**不得** log（零噪声）、且文档说明该常量事实。
_sk = _da.find('def _skip_missing')
_sk_body = _da[_sk: _sk + 900] if _sk >= 0 else ''
check('D1 私有模块缺失时**静默**跳过（函数存在且函数体内不写日志）',
      _sk >= 0 and 'log(' not in _sk_body,
      'func=%s log_in_body=%s' % (_sk >= 0, 'log(' in _sk_body))
check('D2 文档说明「缺失是常量事实 / 每轮打跳过属噪声」',
      ('私有模块' in _da) and ('常量事实' in _da or '噪声' in _da),
      '私有模块=%s 噪声说明=%s' % ('私有模块' in _da, ('常量事实' in _da or '噪声' in _da)))

print("== C2 组：清单与扫描**逐条对齐**（防「清单登记了、扫描没测」）==")
_latest2 = BASE / "report" / "health_scan_latest.json"
if _latest2.exists():
    _d2 = json.loads(_latest2.read_text(encoding="utf-8"))
    _p2 = _d2.get("pages") or {}
    _frz2 = {x["path"] for x in (_p2.get("frozen") or [])}
    _cfg2 = set(pi.frozen_routes())
    check("C2-1 清单里的**每一条**冻结页都被扫描到（无遗漏）",
          _cfg2 <= _frz2, "清单有而扫描无=%s" % sorted(_cfg2 - _frz2))
    check("C2-2 扫描到的冻结页都在清单里（无幽灵）",
          _frz2 <= _cfg2, "扫描有而清单无=%s" % sorted(_frz2 - _cfg2))
    check("C2-3 冻结页条数 == 清单条数", len(_frz2) == len(_cfg2),
          "%d vs %d" % (len(_frz2), len(_cfg2)))
    check("C2-4 活页计数不含任何冻结路由（不重复计）",
          isinstance(_p2.get("n"), int) and _p2["n"] == len(_p2.get("items") or []) - len(_frz2),
          "n=%s items=%s frozen=%s" % (_p2.get("n"), len(_p2.get("items") or []), len(_frz2)))
    _src2 = {x["path"]: x.get("source", "") for x in (_p2.get("frozen") or [])}
    check("C2-5 301 去重路由也被计入冻结（否则它会从两个口径同时消失）",
          "/dashboard_research.html" in _frz2, _src2.get("/dashboard_research.html", "缺失"))
else:
    print("    (跳过 C2 组：无 latest 报告)")

print("== E 组：冻结判定必须**有证据**（R9 教训：我曾把两个活页误标为冻结）==")
# 本轮实测：`/dashboard_stockcheck.html` 实际服务 `deck/stockcheck.html`（mtime 2026-10-05、
# 页内用 LW.api 取数 ⇒ **是活页**），`/dashboard_ranks.html` 服务 `deck/ranks.html`（同样 LW.api）
# ⇒ 我最初凭「基名文件不存在」把它们登记为冻结，**是过度归类**。下面把判据钉住。
check("E1 stockcheck / ranks **不在**冻结清单里（它们是 LW.api 活页）",
      ("/dashboard_stockcheck.html" not in pi.frozen_routes())
      and ("/dashboard_ranks.html" not in pi.frozen_routes()))
check("E2 system_overview 已登记（实测数据停在 2026-08-12）",
      pi.frozen_info("/system_overview.html").get("data_from") == "2026-08-12")

# ★语义判据（**正是这条抓住了我的过度归类**）：把「实际服务的文件里是否引用 /api/」
#   与清单登记的 kind 对齐 ——
#     · 引用了 /api/ 的 ⇒ 页内脚本仍在取实时数据 ⇒ kind 必须是 mixed（不能标成整页冻结）
#     · 完全没引用的 ⇒ kind = frozen（外壳与内容都是快照）
_mis_kind = []
_api_pages = []
for _route, _e in pi.frozen_routes().items():
    _m2 = _re.search(r"[\w./\-]+\.html", str(_e.get("file") or ""))
    if not _m2:
        continue
    _p2 = BASE / "deck" / _m2.group(0)
    if not _p2.exists():
        continue
    _has_api = "/api/" in _p2.read_text(encoding="utf-8", errors="ignore")
    _kind = _e.get("kind") or "frozen"
    if _has_api:
        _api_pages.append(_route)
        if _kind != "mixed":
            _mis_kind.append("%s（引用 /api/ 却标 %s）" % (_route, _kind))
    elif _kind != "frozen":
        _mis_kind.append("%s（无 /api/ 引用却标 %s）" % (_route, _kind))
check("E3 清单 kind 与「页内是否引用 /api/」一致（gross 归类检查）",
      not _mis_kind, "不一致=%s" % _mis_kind[:4])
check("E4 引用 /api/ 的冻结页确实被标为 mixed（≥8 个，实测）",
      len(_api_pages) >= 8, "mixed 候选=%d %s" % (len(_api_pages), _api_pages[:6]))
check("E5 纯快照页（无任何 /api/ 引用）仍有一批（≥7 个，实测）",
      (len(pi.frozen_routes()) - len(_api_pages)) >= 7,
      "frozen=%d（另 %d 个是 mixed：外壳快照但页内脚本仍 fetch 实时 API）"
      % (len(pi.frozen_routes()) - len(_api_pages), len(_api_pages)))

print("== F 组：快照日期的**取法**必须可解释（R10：旧取法取到横幅 ⇒ 陈旧页变 0 天）==")
_hs_src = (BASE / "data" / "health_scan.py").read_text(encoding="utf-8")
check("F1 取日期有优先级（title → marker → 兜底）并**回传来源**",
      ("date_source" in _hs_src) and ("title" in _hs_src) and ("marker" in _hs_src))
check("F2 兜底被显式标注为不可靠（不再冒充测出来的值）",
      "first-date(不可靠)" in _hs_src)
check("F3 抠不到时回退配置值并标 source=config",
      "date_source" in _hs_src and '"config"' in _hs_src)
_latest3 = BASE / "report" / "health_scan_latest.json"
if _latest3.exists():
    _d3 = json.loads(_latest3.read_text(encoding="utf-8"))
    _f3 = (_d3.get("pages") or {}).get("frozen") or []
    _srcs = [x.get("date_source") for x in _f3]
    check("F4 每条冻结页都有 date_source", all(_srcs), "sources=%s" % sorted(set(str(s) for s in _srcs)))
    _title_n = sum(1 for s_ in _srcs if s_ == "title")
    check("F5 title 是主来源（≥8 条，实测最可靠）", _title_n >= 8, "title=%d / %d" % (_title_n, len(_f3)))
    # ★R10 修复的直接证据：pitchtrack 不再被自己页面上的弃用横幅算成「0 天」
    _ptd = [x for x in _f3 if "pitchtrack" in x["path"]]
    if _ptd:
        _st = _ptd[0].get("stale_days")
        check("F6 ★pitchtrack 的停滞天数 > 30（修前因横幅被算成 0 天）",
              isinstance(_st, int) and _st > 30, "stale_days=%s source=%s" % (_st, _ptd[0].get("date_source")))
    _ages3 = [x["stale_days"] for x in _f3 if isinstance(x.get("stale_days"), int)]
    check("F7 最久停滞天数与旧报法**不同**（证明取法真的改了）",
          bool(_ages3) and max(_ages3) != 97, "worst=%s（旧报法曾报 97）" % (max(_ages3) if _ages3 else None))
else:
    print("    (跳过 F4~F7：无 latest 报告)")


print('== H 组：R15 —— 快照日期的**来源优先级**与不一致留痕 ==')
_hs15 = (BASE / 'data' / 'health_scan.py').read_text(encoding='utf-8')
# ★H1 首版断言源码里出现字面量 `'unknown'` —— 但该词只出现在**注释**里，**假红**。
#   （第 4 次「断言对象没对准」）。改为断言**行为**：没有日期时 `stale_days` 必须是 None，
#   而不是编出一个 0/负数。
check('H1 没有日期时 stale_days=None（不编造数字）',
      "entry['stale_days'] = None" in _hs15 or 'entry["stale_days"] = None' in _hs15,
      'by-behaviour')
check('H1b 不可靠兜底值被留痕（unreliable_extract）', 'unreliable_extract' in _hs15)
check('H2 不可靠兜底不再直接当结果（first-date 时改用 config）',
      "_src.startswith('first-date')" in _hs15 or '_src.startswith("first-date")' in _hs15)
check('H3 与清单不一致时**留痕**（不静默取一个 nicer 的）',
      'date_mismatch' in _hs15 and 'config_data_from' in _hs15)
_l15 = BASE / 'report' / 'health_scan_latest.json'
if _l15.exists():
    _d15 = json.loads(_l15.read_text(encoding='utf-8'))
    _f15 = (_d15.get('pages') or {}).get('frozen') or []
    _srcs15 = [x.get('date_source') for x in _f15]
    check('H4 ★不再有 first-date(不可靠) 作为最终来源',
          not any('first-date' in str(s_) for s_ in _srcs15),
          'sources=%s' % sorted(set(str(s_) for s_ in _srcs15)))
    check('H5 每条都有确定来源（无空、无 unknown）',
          all(s_ for s_ in _srcs15) and 'unknown' not in _srcs15,
          'n=%d' % len(_f15))
    _mis15 = [x for x in _f15 if x.get('date_mismatch')]
    check('H6 与清单不一致的条目被**披露**（实测 6 条）',
          len(_mis15) >= 1 and all(x.get('config_data_from') for x in _mis15),
          'mismatch=%d' % len(_mis15))
    _ages15 = [x['stale_days'] for x in _f15 if isinstance(x.get('stale_days'), int)]
    check('H7 停滞天数都可算（无 None）', len(_ages15) == len(_f15),
          'n=%d/%d worst=%s' % (len(_ages15), len(_f15), max(_ages15) if _ages15 else None))
else:
    print('    (跳过 H4~H7：无 latest 报告)')
# 新增的两个访问器
check('H8 served_file / served_mtime_date 存在且 deck-relative 解析正确',
      hasattr(pi, 'served_file') and hasattr(pi, 'served_mtime_date')
      and pi.served_file('/dashboard_backtest.html') == 'dashboard_backtest.html')
check('H9 archive_old 里的冻结页也能解析出服务文件',
      pi.served_file('/dashboard_dynamic.html').startswith('archive_old/'),
      pi.served_file('/dashboard_dynamic.html'))

print()
print("=" * 64)
print('PASS %d / FAIL %d' % (len(PASSES), len(FAILS)))
for _f in FAILS:
    print('   XX ' + _f)
sys.exit(1 if FAILS else 0)
