# -*- coding: utf-8 -*-
r"""validation/test_stale_page_guard.py — 冻结页「可达性与误导性」回归（2026-10-07 R7 建）。

缺陷（实测）：`/dashboard_pitchtrack.html` 服务的是一个**冻结的静态快照** ——
  · 页内自称「更新于 **2026-08-13 08:37:26**」、「入池股票 **68** 只」；
  · 而**代码里已无任何生成器**（全仓 .py 只在路由里读它，从不产出）；
  · 同期真实池已有 **156 条 / 97 条决策**（`logs/pitch_track_pool_*.json`）。

危害不是磁盘占用，而是**误导**：该页自称「★本页 = Pitch 选股实盘验证（T+1/5/20/60 实际涨跌）」，
挂着 7 周前的收益数字，而三个**在用**的 dashboard 页都链向它。

本轮修法（**弃用而非改数**：没有生成器 ⇒ 改数字只会造出「看起来新鲜」的假页）：
  ① 三个入站链接改指 `/pitchtrack`（v2 实时页，同口径 5 池 + 牛散分组，由 /api/pitch_track 驱动）；
  ② 给**所有** `dashboard_pitchtrack*.html` 变体加显式弃用横幅（含被路由实际返回的那个）。

运行需 Deck 在跑。
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
HOST = 'http://127.0.0.1:8787'
PASSES, FAILS = [], []


def check(name, ok, detail=''):
    (PASSES if ok else FAILS).append(name)
    print(('  OK  ' if ok else '  XX  ') + name + (('  -- ' + str(detail)) if detail else ''))


def text_has(text, *needles):
    """纯函数：文本是否同时含全部关键词（放这里便于离线反证）。"""
    if not isinstance(text, str) or not text:
        return False
    return all(n in text for n in needles)


def get(p, timeout=60):
    return urllib.request.urlopen(HOST + p, timeout=timeout).read().decode('utf-8', errors='ignore')


print('== A0 组：判据自检（★不依赖 Deck，避免跳过即绿）==')
check('A0.1 反证：三关键词齐备必须判是', text_has('x 已弃用 y /pitchtrack z 冻结 不再更新', '已弃用', '/pitchtrack') is True)
check('A0.2 反证：缺一个关键词必须判否', text_has('只有已弃用', '已弃用', '/pitchtrack') is False)
check('A0.3 反证：空文本必须判否', text_has('', '已弃用') is False)

try:
    get('/api/live/brief', timeout=10)
except Exception as e:
    print('  !! Deck 未就绪，跳过 A 组（仅 A0 判据自检有效）：%r' % e)
    print('     已跑：A0 判据自检 %d 条 / 失败 %d 条' % (len(PASSES), len(FAILS)))
    print('     ★注意：跳过不等于验证 —— 本守卫的运行时断言此次未执行')
    sys.exit(1 if FAILS else 0)

print('== A 组：冻解页必须被显式标记（不能被当成新鲜页读）==')
_legacy = get('/dashboard_pitchtrack.html')
check('A1 旧页仍可访问（历史数据不丢）', len(_legacy) > 10000, '%d B' % len(_legacy))
check('A2 旧页带弃用横幅（含「已弃用」+ 指向实时页）',
      ('已弃用' in _legacy) and ('/pitchtrack' in _legacy))
check('A3 横幅写明「数据冻结 / 不再更新」', ('冻结' in _legacy) and ('不再更新' in _legacy))
_variants = sorted((BASE / 'deck').glob('dashboard_pitchtrack*.html'))
_missing = [p.name for p in _variants if '已弃用' not in p.read_text(encoding='utf-8', errors='ignore')]
check('A4 **所有**变体都带横幅（防路由切到未加横幅的那份）', not _missing,
      'variants=%d 缺=%s' % (len(_variants), _missing))

print('== B 组：在用的页面不得再链向冻结页 ==')
_live_pages = ['/dashboard_opp.html', '/dashboard_watch.html', '/dashboard_backtest.html']
_bad = []
for _p in _live_pages:
    _h = get(_p)
    if '/dashboard_pitchtrack.html' in _h:
        _bad.append(_p)
    check('B %s 不再链向冻结页' % _p, '/dashboard_pitchtrack.html' not in _h)
check('B4 三个在用页**全部**改指 /pitchtrack', not _bad, '仍链=%s' % _bad)

print('== C 组：实时替代页确实可用（同口径）==')
_v2 = get('/pitchtrack')
check('C1 /pitchtrack 可访问且非空', len(_v2) > 5000, '%d B' % len(_v2))
check('C2 该页由 v2 渲染器驱动（LW.render / LW.sidebar）', ('LW.' in _v2))
# 注意：该口的形状是 {ts, entries[], last_action, _entry_date_repaired} —— **没有** n_entries/summary
# （首版探针按 n_entries 取，得到 None；计数应用 len(entries)）。
try:
    _pt = json.loads(get('/api/pitch_track'))
    _es = _pt.get('entries') or []
    _codes = {e.get('code') for e in _es if isinstance(e, dict)}
    check('C3 /api/pitch_track 有数据（页面的真源）', len(_es) > 0, 'entries=%d codes=%d' % (len(_es), len(_codes)))
except Exception as e:
    check('C3 /api/pitch_track 可用', False, repr(e))

print('== D 组：冻结是可证的（**没有任何生成器在写它**）==')
# ★首版写法（断言「引用者必须是这 4 个文件之一」）**很脆**：R8 新增了一个测试文件、
#   且 dev_auto 行号漂移 ⇒ 立刻假红。改为**语义判据**：「有没有哪段代码**写**这个页」。
#   这样它不受文件名/行号变化影响，也不会因为「多了一个只读引用者」而误报。
_WRITE_VERBS = ('write_text', 'write_bytes', "open(", 'shutil.copy', 'to_html', '.save(', 'writelines')
_writers = []
for _p in BASE.rglob('*.py'):
    if any(x in str(_p) for x in ('node_modules', '.venv', 'archive_old', '_tmp')):
        continue
    try:
        _t = _p.read_text(encoding='utf-8', errors='ignore')
    except Exception:
        continue
    for _i, _ln in enumerate(_t.splitlines(), 1):
        if 'dashboard_pitchtrack' not in _ln:
            continue
        # 同一行里既提到该页、又出现写动作 ⇒ 疑似生成器（注释行排除）
        _stripped = _ln.strip()
        if _stripped.startswith('#'):
            continue
        if any(v in _ln for v in _WRITE_VERBS):
            _writers.append('%s:%d: %s' % (_p.name, _i, _stripped[:80]))
check('D1 全仓 .py 中**没有任何写该页的代码**（冻结可证）', not _writers,
      '疑似写者=%s' % _writers[:4])
_readers = []
for _p in BASE.rglob('*.py'):
    if any(x in str(_p) for x in ('node_modules', '.venv', 'archive_old', '_tmp')):
        continue
    try:
        _t = _p.read_text(encoding='utf-8', errors='ignore')
    except Exception:
        continue
    if 'dashboard_pitchtrack' in _t:
        _readers.append(_p.name)
check('D2 仍存在**只读引用者**（清单/路由/检查器/回归），说明登记链完整',
      ('deck_server.py' in _readers) and len(_readers) >= 3, 'readers=%s' % sorted(set(_readers)))

print()
print('=' * 64)
print('PASS %d / FAIL %d' % (len(PASSES), len(FAILS)))
for _f in FAILS:
    print('   XX ' + _f)
sys.exit(1 if FAILS else 0)
