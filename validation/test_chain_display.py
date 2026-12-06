# -*- coding: utf-8 -*-
r"""validation/test_chain_display.py — 决策链面板排版 / 备注 / 生成戳口径回归（2026-11-21）

背景（业主截图 633×1077 ≈ CSS 316px 宽，门户「数据决策链」展开态）：
  ① 4 字环节名被同一行的长备注挤成两行（止盈引/擎、分钟数/据、远期/池、风/控），
     日期也被拆成「2026-11-/20」——列不对齐，读起来像坏了；
  ② 备注用 clipTitle(c.note, 34) 硬截 34 字，落点常在词中间
     （实测「…组合快照为成…」「…为生成…」「…2026-11…」），只剩半句话；
  ③ date_kind=generated 的环节（止盈引擎/风控/远期池/实盘裁决）把**生成时刻**当数据日期，
     显示成「2026-11-21 最新」（周六），与标题「最新交易日 2026-11-20」自相矛盾。

修法：备注改成独立第 2 行（全文可换行、title 留全文）；名称/日期/徽标 nowrap；
generated 节点显示「生成于 YYYY-MM-DD」并把口径放 date_note（后端不再塞进 note）。

本守卫三层：
  A 反证：合成「旧写法」必须被 scan 判红；合成「新写法」必须判绿（证明判据有判别力）。
  B 静态：portal.html 必须含新排版/生成戳分支，且旧写法已消失。
  C 活体：live_chain() 的字段契约（生成戳节点带 date_note、note 不再塞口径长文；汇总自洽）。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_chain_display.py
退出码：0=通过；1=有断言失败
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []

# 静态判据（名称，正则）；★都对着**现存缺陷的反面**，不是装饰性关键词
REQUIRED = [
    ("名称列 nowrap（不再被备注挤成两行）", r"\.chain-name\s*\{[^}]*white-space\s*:\s*nowrap"),
    ("日期列 nowrap（不再拆成 2026-11-/20）", r"\.chain-date\s*\{[^}]*white-space\s*:\s*nowrap"),
    ("备注独立行（.chain-note 有样式）", r"\.chain-note\s*\{"),
    ("卡片标题 nowrap（不再拆成「数据决/策链」）", r"\.card-title\s*\{[^}]*white-space\s*:\s*nowrap"),
    ("generated 分支（生成戳不写成数据日期）", r"date_kind\s*===\s*['\"]generated['\"]"),
    ("生成于标签", r"生成于\s"),
    ("互补视图按「更新中」门控", r"_hasUpdating"),
]
FORBIDDEN = [
    ("备注仍被 clipTitle(c.note, N) 硬截断", r"clipTitle\(\s*c\.note\s*,"),
    ("决策链仍把备注塞进单行 .brief-item", r"class=[\"']brief-item[\"'][^\n]*noteTxt"),
]


def scan_portal(html: str) -> list[str]:
    """返回 portal.html 的展示缺陷清单（纯函数 ⇒ A 组可离线反证）。"""
    problems = []
    for label, pat in REQUIRED:
        if not re.search(pat, html):
            problems.append("缺少：" + label)
    for label, pat in FORBIDDEN:
        if re.search(pat, html):
            problems.append("仍存在：" + label)
    return problems


def validate_nodes(nodes: list[dict]) -> list[str]:
    """决策链节点的生成戳字段契约（纯函数 ⇒ A 组可离线反证）。"""
    problems = []
    for n in nodes or []:
        name = n.get("name") or "?"
        kind = n.get("date_kind")
        if kind is None and not n.get("date"):
            continue                    # 产物缺失的环节（date/date_kind 都空）不归本契约管
        if kind not in ("data", "generated"):
            problems.append(f"{name}: date_kind={kind!r}（应为 data/generated）")
            continue
        if kind == "generated":
            if not str(n.get("date_note") or "").strip():
                problems.append(f"{name}: 生成戳节点缺 date_note")
            if "文件内无数据日期字段" in str(n.get("note") or "") \
                    or "产物内无数据日期字段" in str(n.get("note") or ""):
                problems.append(f"{name}: note 仍塞「无数据日期字段」口径长文（应移到 date_note）")
        elif n.get("date_note"):
            problems.append(f"{name}: data 节点不应带 date_note")
    return problems


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


_GOOD_HTML = """
<style>
.chain-name { color:#e4e4e7; white-space:nowrap; }
.chain-date { white-space:nowrap; }
.chain-note { color:var(--muted); }
.card-title { flex:none; white-space:nowrap; }
</style>
<script>
if (c.date_kind === 'generated') { dateTxt = '生成于 ' + c.date; }
var _hasUpdating = /更新中/.test(String(d.chain_summary || ''));
</script>
"""
_BAD_HTML = """
<style>
.brief-item { display:flex; }
</style>
<script>
var noteTxt = c.note ? '<span>' + clipTitle(c.note, 34) + '</span>' : '';
return '<div class="brief-item">' + noteTxt + '</div>';
</script>
"""


def main() -> int:
    print("== A 反证（判据有判别力） ==")
    check("A1 合成「新写法」必须判绿", scan_portal(_GOOD_HTML) == [], scan_portal(_GOOD_HTML))
    _bad = scan_portal(_BAD_HTML)
    check("A2 合成「旧写法」必须判红（clipTitle 硬截 + 单行 brief-item）",
          any("clipTitle" in x for x in _bad) and any("brief-item" in x for x in _bad), _bad)

    _ok_node = {"name": "风控", "date_kind": "generated", "date": "2026-11-21",
                "date_note": "产物内无数据日期字段；date=2026-11-21 为生成时刻", "note": ""}
    check("A3 合成「规范生成戳节点」必须判绿", validate_nodes([_ok_node]) == [], validate_nodes([_ok_node]))
    _old_node = {"name": "风控", "date_kind": "generated", "date": "2026-11-21", "note":
                 "文件内无数据日期字段，链上 date=2026-11-21 为**生成时刻**而非数据日期"}
    _old_bad = validate_nodes([_old_node])
    check("A4 合成「旧生成戳节点」必须判红（note 塞口径长文 + 缺 date_note）",
          len(_old_bad) >= 2, _old_bad)
    check("A5 合成「data 节点带 date_note」必须判红",
          bool(validate_nodes([{"name": "观察池", "date_kind": "data", "date_note": "x"}])),
          validate_nodes([{"name": "观察池", "date_kind": "data", "date_note": "x"}]))

    print("-- B 门户源码静态 --")
    _html = (BASE / "ui_v2" / "pages" / "portal.html").read_text(encoding="utf-8", errors="replace")
    _probs = scan_portal(_html)
    check("B1 决策链新排版 / 生成戳 / 覆盖视图门控均已接线", not _probs, _probs)
    _legacy = (BASE / "deck" / "chain_status.js").read_text(encoding="utf-8", errors="replace")
    check("B2 旧链状态条（system_overview 等）同口径：生成戳不写「最新」",
          "date_kind === 'generated'" in _legacy and "生成于" in _legacy)

    print("-- C 活体接口契约 --")
    import deck.live_api as la
    la._chain_cache["data"] = None
    la._chain_cache["ts"] = 0.0
    _d = la.live_chain()
    _nodes = _d.get("chain") or []
    check("C1 决策链 13 环节", len(_nodes) == 13, "n=%d" % len(_nodes))
    _np = validate_nodes(_nodes)
    check("C2 生成戳字段契约（date_note 齐备、note 不再塞口径长文）", not _np, _np)
    _gen = [n for n in _nodes if n.get("date_kind") == "generated"]
    check("C3 生成戳环节 ≥ 4（止盈引擎/风控/远期池/实盘裁决）", len(_gen) >= 4,
          [n.get("name") for n in _gen])
    _s = _d.get("summary") or {}
    _sum_ok = (_s.get("fresh", 0) + _s.get("flat", 0) + _s.get("supplier_lag", 0)
               + _s.get("updating", 0) + _s.get("stale", 0)) == _s.get("total") == len(_nodes)
    check("C4 汇总计数自洽（fresh+flat+supplier_lag+updating+stale == total == 环节数）", _sum_ok,
          "summary=%s" % {k: _s.get(k) for k in ("fresh", "flat", "supplier_lag", "updating", "stale", "total")})
    check("C5 汇总文本与计数同源（无断链 ⇒ stale=0）",
          ("无断链" in str(_s.get("text") or "")) == (_s.get("stale") == 0),
          _s.get("text"))

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
