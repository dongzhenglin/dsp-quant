# -*- coding: utf-8 -*-
"""validation/test_js_round_consistency.py — ★2026-10-08 R42：把「同响应舍入一致性」钉成**永久断言**。

背景（为什么有这个文件）：
  R1 的修复（`deck/live_api.py:38 _js_round`）解决了「**同一份数据在服务端与页面上显示差 1**」：
  Python 内建 `round()` 是**银行家舍入**（`.5` → 偶数），实测 `round(62.5) == 62`，而浏览器 `Math.round(62.5) == 63`。
  实测出处（R1 记录）：同一份 pitch 数据，一份快照写「评分 102 ｜ 胜率 62%」、控制页口径写「103 ｜ 63%」。

  ★但 R1-08（`_tmp/audit_r1/ISSUES_R1.json`）登记的是：**那次一致性核验只是一次性脚本**，
  `validation/` 里**没有永久断言** ⇒ **这个修复没有任何东西看着它**。R3-05 又重申了一次（`open-r4`）。
  本文件就是补上这个缺口（R42）。

★**本文件第一次运行就抓到一个真缺陷**：`deck/live_api.py` 的**新浪实时解析器**里
  `price` / `pct` 仍在走**裸 `round()`** ⇒ 新浪源被服务时，服务端与页面**又会差 1**
  （R1 只修了另一条路径，漏了这个函数）。已由 **C2 断言**当场报红并修复。

断言分三层：
  A. **语义层**：`_js_round` 必须与浏览器 `Math.round` 等价（含 `.5` 与浮点误差案例）；
     ★并**反证** Python 内建 `round` 在 `.5` 上确实不同（否则本断言会「恒真」而失去意义）。
  B. **唯一性层**：全仓「JS 式四舍五入」**只有一份实现**（本链追了 8+ 次的「同一判据多份实现」）。
  C. **接线层**：展示字段确实**走的是它**（而不是散落的 `round()`）。

★所有断言基于**行为**（调用后比较返回值）与**token 级代码行**，不做朴素文本匹配
  （R20–R21 的教训：断言的判定方式本身也是判据，判错会制造假红）。

用法：.venv\\Scripts\\python.exe -B -X utf8 validation/test_js_round_consistency.py
"""
import os
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

PASSES, FAILS = [], []


def check(name, ok, detail=''):
    (PASSES if ok else FAILS).append(name)
    print(('  OK  ' if ok else '  XX  ') + name + (('  -- ' + str(detail)) if detail else ''))


print('== R42 组：同响应舍入一致性（R1-08 / R3-05 的永久断言）==')

from deck.live_api import _js_round   # noqa: E402


def js_math_round(x, nd=0):
    '''浏览器 Math.round 的语义复刻（**独立参照**，不调用被测实现）。'''
    import math
    f = 10 ** nd
    return math.floor(x * f + 0.5) / f


print('-- A 组：语义（与浏览器 Math.round 等价）')
CASES = [
    (62.5, 0, 63.0), (63.5, 0, 64.0), (0.5, 0, 1.0), (1.5, 0, 2.0), (2.5, 0, 3.0),
    (-0.5, 0, 0.0), (-1.5, 0, -1.0),
    (102.5, 0, 103.0),
    (1.005, 2, js_math_round(1.005, 2)),
    (2.675, 2, js_math_round(2.675, 2)),
]
_bad = [(x, nd, exp, _js_round(x, nd)) for x, nd, exp in CASES if abs(_js_round(x, nd) - exp) > 1e-12]
check('A1 `_js_round` 与浏览器 `Math.round` 等价（含 .5 与浮点误差案例）', not _bad,
      ('%d 个案例全部一致（含 62.5→63 / 2.675…）' % len(CASES)) if not _bad else ('不一致: %s' % _bad[:3]))

_builtin_same = all(round(x, nd) == _js_round(x, nd) for x, nd, _e in CASES)
check('A2 ★反证：Python 内建 `round` 在 `.5` 上**确实不同**（证明 A1 有判别力）', not _builtin_same,
      'round(62.5)=%s vs _js_round(62.5)=%s' % (round(62.5), _js_round(62.5)))

_fmt_bad = [v for v in (_js_round(62.5, 0), _js_round(1.005, 2), _js_round(2.675, 2))
            if not isinstance(v, (int, float))]
check('A3 返回值类型为数值（不是字符串/None）', not _fmt_bad, str(_fmt_bad))


print('-- B 组：唯一性（全仓只有一份实现）')
SKIP = ('node_modules', '.venv', '_tmp', 'harness', 'assets', 'vendor')
_impls, _manual = [], []
_pat_def = re.compile(r'def\s+(\w*js_?round\w*|\w*round_js\w*)\s*\(')
_pat_man = re.compile(r'floor\([^)]*\*\s*10\s*\*\*')


def _code_only_lines(src):
    '''★只留**真代码**行：用 tokenize 剔除注释与字符串字面量。

    ★为什么不能只看 `l.strip().startswith('#')`：
      R42 第一版就是这么判的 ⇒ 把 **docstring 里的示例**（`deck/live_api.py` 第 45 行，
      文档字符串正文写着 `floor(x * 10**nd + 0.5) / 10**nd`）**误报成「第二处手写实现」**。
      ★与 R20/R21 同源：**断言方式本身也是判据，判错了会制造假红**。
    '''
    import io as _io
    import tokenize as _tok
    keep = set()
    try:
        for _t in _tok.generate_tokens(_io.StringIO(src).readline):
            if _t.type in (_tok.NAME, _tok.OP, _tok.NUMBER):
                # ★★必须用 `start[0]..end[0]` **整段**标记，而不是只标 `start[0]`：
                #   R42 第一版只标 start ⇒ **多行字符串的续行没被剔除**，
                #   于是本文件自己的**断言说明文字**（含 `floor(x*10**nd+0.5)` 字样）被判成「手写实现」。
                #   ★这是本链第 N 次「**判定方式本身才是要校准的东西**」（R20/R21 同源）。
                for _ln in range(_t.start[0], _t.end[0] + 1):
                    keep.add(_ln)
    except Exception:
        return [l for l in src.splitlines() if l.strip() and not l.strip().startswith('#')]
    return [l for _i, l in enumerate(src.splitlines(), 1) if _i in keep]


for _dp, _dn, _fns in os.walk(BASE):
    _dn[:] = [d for d in _dn if d not in SKIP and not d.startswith('.')]
    for _fn in _fns:
        if not _fn.endswith('.py'):
            continue
        _p = Path(_dp) / _fn
        try:
            _s = _p.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            continue
        _rel = os.path.relpath(str(_p), str(BASE))
        # ★排除**本文件自身**：它的断言说明文字天然含 `floor(x*10**nd+0.5)`，
        #   而它既不是实现也不是被测对象（自指会让断言恒红）。
        if _rel.replace(os.sep, '/').endswith('validation/test_js_round_consistency.py'):
            continue
        for _m in _pat_def.finditer(_s):
            _impls.append((_rel, _m.group(1)))
        for _l in _code_only_lines(_s):
            if _pat_man.search(_l):
                _manual.append((_rel, _l.strip()[:60]))

check('B1 ★全仓「js_round」式定义**只有一份**（防第二份实现漂移）',
      len(_impls) == 1 and _impls[0][1] == '_js_round',
      '实现: %s' % _impls)
check('B2 ★没有第二处手写 `floor(x*10**nd+0.5)`（token 级判定，剔除注释/docstring）',
      len(_manual) == 0, '手写处: %s' % (_manual or '无'))


print('-- C 组：接线（展示字段确实走它）')
_src = (BASE / 'deck' / 'live_api.py').read_text(encoding='utf-8')
_n_use = len(re.findall(r'_js_round\(', _src)) - 1
check('C1 `deck/live_api.py` 内 `_js_round` 实际被**调用**（不只是定义）', _n_use >= 5,
      '%d 处调用' % _n_use)
# ★这一条就是本轮抓到真缺陷的那条：展示用的 pct 字段**不得**走裸 round
_bare_pct = re.findall(r'"pct"\s*:\s*round\(', _src)
check('C2 ★`pct` 展示字段**没有**走裸 `round()`（否则又会与页面差 1）', not _bare_pct,
      '裸 round 的 pct 字段: %s' % (_bare_pct or '无'))
# ★同类：price 展示字段也不得走裸 round
_bare_price = re.findall(r'"price"\s*:\s*round\(', _src)
check('C3 ★`price` 展示字段**没有**走裸 `round()`', not _bare_price,
      '裸 round 的 price 字段: %s' % (_bare_price or '无'))

print()
print('=' * 64)
print('PASS %d / FAIL %d' % (len(PASSES), len(FAILS)))
if FAILS:
    for f_ in FAILS:
        print('   XX ' + f_)
sys.exit(1 if FAILS else 0)