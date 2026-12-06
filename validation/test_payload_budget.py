# -*- coding: utf-8 -*-
r"""validation/test_payload_budget.py — API 响应体积预算回归（2026-10-07 R6 建）。

背景：同型缺陷已经出现过三次，每次都是「一个高频端点把一个只需要几 KB 的消费方绑上 1 MB+ 载荷」：
  · `/api/pool` 整包 **1,338,620 B**（973 条 × factors/factor_eff/…）→ 已加 `?lite=1` 与
    `/api/live/opportunities_brief`（**3,537 B**，−99.7%）；
  · `/api/live/factory` **588,465 B** → `registry` 只发页面用的 6 字段 ⇒ **82,235 B（7.2×）**；
  · `/api/live/opp` **1,409,871 B** 被**全站导航**（`deck/nav_common.js`，约 25 个 dashboard 页加载）
    用来只读**一个 `date`** ⇒ 每开一页下 1.4 MB（本次 R6 修）。

本文件把「**小消费方不得被大载荷绑架**」钉成断言。运行需 Deck 在跑（读 127.0.0.1:8787）。

运行：
    Set-Location D:\华为家庭存储\DEEPSEEK\DSHQuant
    & .\.venv\Scripts\python.exe -X utf8 validation\test_payload_budget.py

退出码：全绿 0；任一条失败非 0。
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
HOST = 'http://127.0.0.1:8787'
PASSES, FAILS = [], []


def budget_ok(size, limit):
    """纯函数：体积是否在预算内（放这里便于离线反证）。"""
    try:
        return int(size) <= int(limit)
    except Exception:
        return False


def check(name, ok, detail=''):
    (PASSES if ok else FAILS).append(name)
    print(('  OK  ' if ok else '  XX  ') + name + (('  -- ' + str(detail)) if detail else ''))


def fetch(path_, timeout=90):
    raw = urllib.request.urlopen(HOST + path_, timeout=timeout).read()
    return len(raw), raw


print('== A0 组：判据自检（★不依赖 Deck，避免"跳过即绿"）==')
check('A0.1 反证：超预算 5000 > 4096 必须判否', budget_ok(5000, 4096) is False)
check('A0.2 反证：未超 100 <= 4096 必须判是', budget_ok(100, 4096) is True)
check('A0.3 反证：边界相等 4096 <= 4096 必须判是', budget_ok(4096, 4096) is True)

try:
    fetch('/api/live/brief', timeout=10)
except Exception as e:
    print('  !! Deck 未就绪，跳过 A/B 组（仅 A0 判据自检有效）：%r' % e)
    print('     已跑：A0 判据自检 %d 条 / 失败 %d 条' % (len(PASSES), len(FAILS)))
    print('     ★注意：跳过不等于验证 —— 本守卫的运行时断言此次未执行')
    sys.exit(0)

print('== A 组：导航「只要一个 date」不得再下整包 ==')
_nav = (BASE / 'deck' / 'nav_common.js').read_text(encoding='utf-8')
check('A1 nav_common.js 不再 fetch 全量 /api/live/opp',
      "fetch('/api/live/opp'" not in _nav)
check('A2 nav_common.js 改走轻量机会池口',
      '/api/live/opportunities_brief' in _nav)
_nb, _rb = fetch('/api/live/opportunities_brief?limit=1', timeout=30)
_nd = json.loads(_rb.decode('utf-8'))
check('A3 轻量口带 date（导航的**唯一**依赖）', bool(_nd.get('date')), 'date=%r' % _nd.get('date'))
check('A4 轻量口体积 < 4 KB（导航每页都要下）', budget_ok(_nb, 4096), '%d B' % _nb)

print('== B 组：/api/live/opp 的 lite 投影（opt-in，默认不变）==')
_fb, _fraw = fetch('/api/live/opp')            # ★R49：取**全量**做相对比较（原来只比一个写死的 1.2 MB 阈值）
_lb, _lraw = fetch('/api/live/opp?lite=1')
_ld = json.loads(_lraw.decode('utf-8'))
check('B1 lite 响应显式自述被裁剪（lite/dropped_fields）',
      _ld.get('lite') is True and bool(_ld.get('dropped_fields')))
_lrow = (_ld.get('opportunities') or [{}])[0]
check('B2 lite 行去掉重字段 factor_eff/evidence/factors',
      all(k not in _lrow for k in ('factor_eff', 'evidence', 'factors')),
      'row keys=%d' % len(_lrow))
check('B3 lite 行保留列表渲染必需字段',
      all(k in _lrow for k in ('code', 'name', 'otype', 'otype_name', 'signal_family',
                               'signal_score', 'score', 'in_pitch', 'track', 'rank_signal')),
      '缺=%s' % [k for k in ('code', 'name', 'otype', 'signal_family', 'score') if k not in _lrow])
check('B4 lite 顶层去掉统计块 thresholds/stats/pitch',
      all(k not in _ld for k in ('thresholds', 'stats', 'pitch')))
check('B5 lite 仍带 date/n（导航与计数可用）',
      bool(_ld.get('date')) and isinstance(_ld.get('n'), int), 'date=%r n=%r' % (_ld.get('date'), _ld.get('n')))
check('B6 ★lite 相对全量显著变小（<60%）', _lb < 0.6 * _fb, 'lite=%d B / 全量=%d B = %.1f%%'
      % (_lb, _fb, 100.0 * _lb / max(_fb, 1)))
print('    lite = %d B (%.0f KB)' % (_lb, _lb / 1024.0))

print('== C 组：默认（不带 lite）行为保持向后兼容 ==')
# ★★R49：C1/C2 原为**子串断言**（源码里出现该串即通过 —— 与 R48 抓到的 Y8 同类，且注释里出现同名串也能让它变绿）。
#   ⇒ 升级为**真签名**与**真行为**：C1 读函数签名默认值；C2b 用 HTTP 实测「非 opp 路由带 ?lite=1 必须逐字节一致」。
import inspect as _inspect                                                     # noqa: E402
sys.path.insert(0, str(BASE))
import deck.live_api as _la                                                    # noqa: E402
_sig = _inspect.signature(_la.live_opp)
check('C1 ★真签名：live_opp 的 lite 默认值必须是 False（opt-in）',
      'lite' in _sig.parameters and _sig.parameters['lite'].default is False, str(_sig))
check('C2 路由只在 _fn==opp 时解析 lite 参数（源码证据，与 C2b 互为补充）',
      'if _fn == "opp":' in (BASE / 'deck' / 'deck_server.py').read_text(encoding='utf-8'))
_a, _b = fetch('/api/live/portal_dash')[1], fetch('/api/live/portal_dash?lite=1')[1]
check('C2b ★真行为：非 opp 路由带 ?lite=1 与不带**逐字节一致**（lite 不被别处解析）',
      _a == _b, '%d vs %d B' % (len(_a), len(_b)))

print()
print('=' * 64)
print('PASS %d / FAIL %d' % (len(PASSES), len(FAILS)))
for _f in FAILS:
    print('   XX ' + _f)
sys.exit(1 if FAILS else 0)
