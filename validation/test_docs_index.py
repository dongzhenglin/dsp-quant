# -*- coding: utf-8 -*-
r"""validation/test_docs_index.py — ★R64 组：docs/ 索引必须覆盖全部文档（「禁止孤儿文档」的载体）

为什么有这一组（R64 实测）
--------------------------
AGENTS.md《索引硬规则》写着「新增/变更知识文档必须能从本文件或改造记录索引到（**禁止孤儿文档**）」，
但**此前没有索引载体** ⇒ 实测 **26 / 67 份 docs/*.md 在索引里找不到**（含一键部署、快速开始、FAQ、
各数据源接入说明、口径实证等）。R64 建立 docs/README.md 作为那条规则的载体，并在 AGENTS.md 加指针。

断言：
  A1 反证：合成「文件集 ⊃ 索引集」必须被检出（孤儿）
  A2 反证：合成「索引里有、磁盘上没有」必须被检出（过期条目）
  B1 docs/*.md（除 README.md）**全部**出现在 docs/README.md
  B2 docs/README.md 里列的每份文档**都真实存在**（无过期条目）
  B3 docs/README.md 被 AGENTS.md 引用（索引必须可达 —— 规则的另一半）

★R350 增补（**指针漂移**：实测 AGENTS.md「★最近一次改造记录」停在 20261010，docs/ 已到 20261016）：
  A3 反证：指针解析器能正确取出指针目标
  B4 AGENTS.md「最近一次改造记录」指针必须指向 docs/ 下**日期最大**的 `改造完成记录_*.md`
  B5 反证：合成「指针落后一轮」必须被判定为不一致

★R666 增补（**当日快照缺失**：11-22~11-25 各有快照，而 11-26 有 8 轮改造却**没有**快照）：
  A4 反证：合成「有记录无快照」必须被检出；`since` 之前的日期不追溯
  B6 **自 2026-11-22 起**，每个有 `改造完成记录_YYYYMMDD.md` 的日期必须有同日 `今日状态快照_YYYYMMDD.md`
     （该惯例从 11-22 首份快照开始；要求补 10 月的历史快照是无意义的考古，故设 `since` 下界）

★R667 增补（**行动页过期**：4 件待决里 3 件其实已闭合/已恢复，业主会照旧清单白忙）：
  A5 反证：无核对日期 / 超过 14 天必须被判过期
  B7 最新 `待决清单_*.md` 必须带 `★最近核对 YYYY-MM-DD`，且距今天 **≤ 14 天**

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_docs_index.py
"""
import io
import re
import sys
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def orphans(files, index_text):
    return sorted(f for f in files if f not in index_text)


def stale(index_text, on_disk):
    lk = set(re.findall(r"\]\(([^)]+\.md)\)", index_text))
    return sorted(x for x in lk if x not in on_disk and "/" not in x)


def pointer_target(ag_text):
    """AGENTS.md「★最近一次改造记录」指针指向的文档（相对路径串）"""
    m = re.search(r"最近一次改造记录\*\*：\[`([^`]+)`\]", ag_text)
    return m.group(1) if m else None


def newest_record(files):
    """docs/ 下日期最大的改造完成记录（按文件名排序即可，YYYYMMDD 零填充）"""
    rec = sorted(f for f in files if f.startswith("改造完成记录_") and f.endswith(".md"))
    return ("docs/" + rec[-1]) if rec else None


def record_dates(files):
    """`改造完成记录_YYYYMMDD.md` ⇒ 日期集合（YYYYMMDD 字符串）。"""
    out = set()
    for f in files:
        m = re.match(r"改造完成记录_(\d{8})\.md$", f)
        if m:
            out.add(m.group(1))
    return out


def snapshot_dates(files):
    """`今日状态快照_YYYYMMDD.md` ⇒ 日期集合。"""
    out = set()
    for f in files:
        m = re.match(r"今日状态快照_(\d{8})\.md$", f)
        if m:
            out.add(m.group(1))
    return out


def missing_snapshots(records, snaps, since="20261122"):
    """纯函数：**自 `since` 起**有改造记录但没有同日状态快照的日期（升序）。

    为什么不追溯更早：`今日状态快照_*` 这个惯例从 **2026-11-22** 才开始（首份快照），
    10 月的记录本来就没有快照 —— 要求补 26 份历史快照是无意义的考古，不是纪律。
    """
    _r = [d for d in (records or ()) if str(d) >= since]
    return sorted(set(_r) - set(snaps or ()))


# ★R667：`待决清单` 的「行动页」是业主 **30 秒决定**的入口 —— 若它半年没核对过，
#   已闭合的事项会继续占着位置、真待决的会被淹没（本轮实测：4 件里 3 件其实已闭合/已恢复）。
#   判据：最新一份 `待决清单_*.md` 必须带 `★最近核对 YYYY-MM-DD`，且不超过 `REVIEW_MAX_DAYS` 天。
REVIEW_MAX_DAYS = 14


def review_date(text):
    """纯函数：取 `★最近核对 YYYY-MM-DD`；没有/格式不对 ⇒ None。

    ★容忍 markdown 加粗（`★**最近核对：2026-11-26**` 是本轮实际写法，首版正则漏了 `**` 被判 None）。
    """
    m = re.search(r"★\*{0,2}最近核对\*{0,2}[：:]\s*(\d{4})-(\d{2})-(\d{2})", text or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def review_stale(reviewed, now=None, max_days=REVIEW_MAX_DAYS):
    """纯函数：无核对日期 ⇒ True（视为过期）；否则 超过 max_days ⇒ True。"""
    if reviewed is None:
        return True
    return ((now or date.today()) - reviewed).days > max_days


print("== R64 组：docs 索引覆盖 ==")
print("-- A 反证 --")
check("A1 合成「文件集 ⊃ 索引」必须被检出", orphans(["a.md", "b.md"], "只有 a.md") == ["b.md"])
check("A2 合成「索引有、磁盘没有」必须被检出",
      stale("见 [x.md](x.md)", {"y.md"}) == ["x.md"])
# ★★R350：指针漂移（既有实测）—— AGENTS.md 的「★最近一次改造记录」停在 20261010，
#   而 docs/ 已到 20261016（R348/R349 两轮都没回头改它）⇒ 「一轮改完要顺手把指针推前」
#   这一类纪律必须由守卫看着，否则每轮都靠人记。
check("A3 ★反证：合成「指针指向非最新记录」必须被检出",
      pointer_target("★**最近一次改造记录**：[`docs/改造完成记录_20260101.md`](x)") ==
      "docs/改造完成记录_20260101.md")

D = BASE / "docs"
IDX = D / "README.md"
files = sorted(p.name for p in D.glob("*.md") if p.name != "README.md")
idx_text = io.open(IDX, encoding="utf-8-sig", errors="ignore").read() if IDX.exists() else ""
_orph = orphans(files, idx_text)
check("B1 docs/*.md 全部出现在 docs/README.md（禁止孤儿文档）", not _orph,
      "文档 %d 份；孤儿=%s" % (len(files), _orph[:6] if _orph else "无"))
_stale = stale(idx_text, set(files) | {"README.md"})
check("B2 索引里列的每份文档都真实存在（无过期条目）", not _stale,
      "过期=%s" % (_stale[:6] if _stale else "无"))
_ag = io.open(BASE / "AGENTS.md", encoding="utf-8-sig", errors="ignore").read()
check("B3 docs/README.md 被 AGENTS.md 引用（索引可达）", "docs/README.md" in _ag)
# ★★R350：指针必须指向**最新**改造记录（实测漂移：AGENTS.md 停在 20261010，docs/ 已到 20261016）
_newest = newest_record(files)
_ptr = pointer_target(_ag)
check("B4 ★AGENTS.md「最近一次改造记录」指针指向 docs/ 下日期最大的记录（禁止漂移）",
      _newest is not None and _ptr == _newest,
      "指针=%s；最新=%s" % (_ptr, _newest))
check("B5 ★反证：合成「指针落后一轮」必须被检出",
      pointer_target("★**最近一次改造记录**：[`docs/改造完成记录_20261010.md`](x)") != "docs/改造完成记录_20261016.md")
# ★R666：**每个有改造记录的日期，都应有同日 `今日状态快照_YYYYMMDD.md`**（人读的一页当日状态）。
#   实测背景：11-22~11-25 各有快照，但 **11-26（今天，8 轮 R657–R665）没有**；
#   而 `docs/今日状态快照_*` 是「今天到底做成什么/还差什么」的唯一一页入口（新会话第一眼就看它）。
#   ⇒ 加 B6 让它不能悄悄缺；A4 为它的反证。
check("A4 ★反证：合成「有记录无快照」必须被检出；且 `since` 之前的日期不追溯",
      missing_snapshots(["20261122", "20261123"], ["20261122"]) == ["20261123"]
      and missing_snapshots(["20261122"], ["20261122"]) == []
      and missing_snapshots(["20260101"], []) == [])
_miss = missing_snapshots(record_dates(files), snapshot_dates(files))
check("B6 有改造记录的日期必须有同日「今日状态快照」（缺=红）", not _miss,
      "记录 %d 天｜缺快照 %d 天 %s｜★处置：补 docs/今日状态快照_<日期>.md"
      % (len(record_dates(files)), len(_miss), _miss[:4] if _miss else ""))
# ★R667：行动页必须**近期核对过**（否则已闭合的会继续占位、真待决的被淹没）
_cls = sorted(D.glob("待决清单_*.md"))
_cl_txt = io.open(_cls[-1], encoding="utf-8-sig", errors="ignore").read() if _cls else ""
_rd = review_date(_cl_txt)
check("A5 ★反证：无核对日期 / 超过 %d 天必须被判过期" % REVIEW_MAX_DAYS,
      review_stale(None) is True and review_stale(date(2020, 1, 1)) is True
      and review_stale(date.today()) is False)
check("B7 待决清单带 `★最近核对` 且 ≤ %d 天（行动页不能过期）" % REVIEW_MAX_DAYS,
      bool(_cls) and not review_stale(_rd),
      "文件=%s ｜ 最近核对=%s ｜ 超期阈值 %d 天"
      % (_cls[-1].name if _cls else "无", _rd, REVIEW_MAX_DAYS))


# ★R680：**快照里的套件数必须与登记一致** —— 本仓最常见的病是"文档数字与实测不符"，
#   而 `今日状态快照` 的"全量 N 条"是最容易被忘记同步的一处（本轮就手工修过一次）。
def mentions_count(text, n):
    """纯函数：文本是否写出「n 条」或「n/0」这类套件计数。"""
    t = str(text or "")
    return bool(re.search(r"(?<!\d)%d\s*条" % n, t) or re.search(r"(?<!\d)%d\s*/\s*0" % n, t))


_SUITES_N = 0
try:
    import ast as _ast
    _tsrc = io.open(BASE / "validation" / "test_stress_suites.py", encoding="utf-8-sig").read()
    for _node in _ast.parse(_tsrc).body:
        if isinstance(_node, _ast.Assign) and any(getattr(_t, "id", None) == "SUITES" for _t in _node.targets):
            _SUITES_N = len(_node.value.elts)
except Exception:                                                    # noqa: BLE001
    _SUITES_N = 0
_snaps = sorted(D.glob("今日状态快照_*.md"))
_snap_txt = io.open(_snaps[-1], encoding="utf-8-sig", errors="ignore").read() if _snaps else ""
check("A6 ★反证：套件计数识别（104 条 / 104-0 都算写出；99 条、1040 条都不算）",
      mentions_count("全量 104 条", 104) is True and mentions_count("全量 104/0", 104) is True
      and mentions_count("全量 99 条", 104) is False and mentions_count("全量 1040 条", 104) is False)
check("B8 最新快照写出当前套件数（%d）" % _SUITES_N,
      bool(_snaps) and _SUITES_N > 0 and mentions_count(_snap_txt, _SUITES_N),
      "文件=%s ｜ 登记套件=%d" % (_snaps[-1].name if _snaps else "无", _SUITES_N))


# ★R682：B4 只保证指针指向**最新那份文件**，但一天多轮时文件名不变 ⇒
#   "指针里的轮次"会悄悄落后（实测 R681 就漏滚了一轮，指针还写着 R680）。
#   判据：最新记录里 `## R数字` 的最大值，必须出现在 AGENTS 指针行里。
def max_round(text):
    """纯函数：文本里 `## R数字` 的最大轮次；没有 ⇒ None。"""
    ns = [int(x) for x in re.findall(r"^##\s*R(\d+)", str(text or ""), re.M)]
    return max(ns) if ns else None


_newest_txt = ""
if _newest:
    try:
        _newest_txt = io.open(BASE / _newest, encoding="utf-8-sig", errors="ignore").read()
    except Exception:                                                # noqa: BLE001
        _newest_txt = ""
_mr = max_round(_newest_txt)
check("A7 ★反证：轮次解析（`## R681` / `## R10` 取最大，无标题返回 None）",
      max_round("## R10\n## R681\n") == 681 and max_round("没有轮次标题") is None)
check("B9 指针里的轮次 == 最新记录的最大轮次（一天多轮也不能漏滚）",
      _mr is not None and re.search(r"R%d\b" % _mr, _ag) is not None,
      "最新记录=%s ｜ 最大轮次=R%s ｜ 指针含该轮次=%s"
      % (_newest, _mr, bool(_mr and re.search(r"R%d\b" % _mr, _ag))))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)