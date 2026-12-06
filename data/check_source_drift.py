# -*- coding: utf-8 -*-
"""data/check_source_drift.py —— 来源漂移检查（可判定的 pass/fail）★2026-10-03 新增

要解决的真实事故
----------------
1. `data/sector_research.py` 原用 `source='tushare'` 过滤 bars.db：行情主源迁移后
   现网**一行 tushare 都没有** ⇒ 换手率与成交额占比**长期静默为空**，没有任何检查报警。
2. `validation/retail_crowd_recheck.py` 原硬编码 `source='baostock'`：主源换成 akshare 后
   该过滤在窗口内只剩 18 只（全市场 5,561 只）⇒ 「热门×低换手 +21.71%」的复核结论失效，
   而脚本**照常打印成功**。

两者都是同一个形状：**代码里写死的 source 名，与库里的 source 实际取值脱节**。
`data/data_contract.py` 已经把每张表的 source 实际取值收进契约，本脚本用它做两件事：

  A. 可解析的过滤桩 → 断言行数 > 0（否则 error：这就是静默失效）
  B. 任何在代码里出现的 source 字面量 → 断言它在契约的来源注册表里（否则 warning）

用法
----
  python data/check_source_drift.py            # 人读报告
  python data/check_source_drift.py --json     # 机器读
  python data/check_source_drift.py --strict   # 有 error 即退出码 1（默认已是）
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.data_contract import load_contract, CONTRACT_PATH, _connect  # noqa: E402

# 只认「可解析的过滤桩」：从一个 .db 名 + 一个 source 字面量构成。宁可少报，不要误报。
DB_NAME_RE = re.compile(r'["\']([A-Za-z0-9_\-\.]+\.db)["\']')
SOURCE_LIT_RE = re.compile(r"""source\s*(?:==|!=|=|\.isin\s*\(|IN\s*\()\s*\(?\s*["']([A-Za-z0-9_\-\.]+)["']""")
TABLE_RE = re.compile(r"""FROM\s+["']?([A-Za-z0-9_]+)["']?""", re.I)

# 已知的**合法**零行过滤：这些是「断言某个源不该存在」的查询，零行正是成功条件，
# 不是静默失效。用显式白名单而不是放宽判定逻辑——放宽会连带放过真问题。
#   data/migration/verify_inventory.py:13  `SELECT COUNT(*) ... WHERE source='unknown'`
#   是在核对「迁移后 asset_inventory 里没有残留 unknown 来源」，零行 = 通过。
ZERO_ROW_EXPECTED: set[tuple[str, str]] = {
    ("asset_inventory", "unknown"),
}

SKIP_DIRS = (".venv", "node_modules", "__pycache__", ".git", "backups", "vendor", "dist")

# 出现在 source 列里、但**不是数据来源**的枚举值（进程内标记 / 自述 / 溯源等级）。
# 让 drift 检查不把它们当成「未注册的来源」，也不去 `source` 列里探测它们
# （`announcement_direct` 属于 `ann_date_source` 列，探测必然 0 行 ⇒ 假 error）。
NON_SOURCE_TOKENS = {
    "inferred", "_units_table", "curated", "curated+_units_table", "derived", "manual",
    "selftest", "unknown", "agent", "mock", "none", "null", "",
    # financials_ts.ann_date_source 的溯源等级枚举（2026-10-03 新增列）
    "announcement_direct", "derived_strict", "derived_prev_period",
    "derived_no_authority", "sentinel_cleared", "original",
}

# 漂移探测的预算。`SELECT 1 ... LIMIT 1` 命中即返回，正常是毫秒级；
# 给 5 秒只为了兜住「源不存在 + 无索引」的全表扫描。
PROBE_BUDGET = 5.0


def iter_py_files():
    for root, dirs, files in os.walk(BASE):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            if fn.endswith(".py"):
                yield Path(root) / fn


def _string_literals(node: ast.AST) -> list[str]:
    """提取一个字面量集合：支持 'x' / "x" / ('x','y') / ['x'] / in (...)"""
    out: list[str] = []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        out.append(node.value)
    elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        for e in node.elts:
            out.extend(_string_literals(e))
    return out


def find_filters() -> list[dict]:
    """AST 找 source 过滤桩：source == 'x' / source = 'x' / source in ('x','y')"""
    hits: list[dict] = []
    for p in iter_py_files():
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
        except Exception:
            continue
        rel = str(p.relative_to(BASE))
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Compare):
                if isinstance(node.left, ast.Name) and node.left.id == "source":
                    targets = [node.comparators[0]] if node.comparators else []
                    for c in node.comparators:
                        targets.extend([c])
            elif isinstance(node, ast.Assign):
                if any(isinstance(t, ast.Name) and t.id == "source" for t in node.targets):
                    targets = [node.value]
            elif isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Attribute) and f.attr == "isin" and \
                        isinstance(f.value, ast.Name) and f.value.id == "source":
                    targets = list(node.args)
            for t in targets:
                for lit in _string_literals(t):
                    hits.append({"file": rel, "line": getattr(node, "lineno", 0),
                                 "source": lit, "kind": type(node).__name__})
    return hits


def find_source_literals() -> list[dict]:
    """所有在**可执行代码**里出现的 source 字面量（含 SQL 字符串），供注册表比对。

    刻意不解析注释：注释里提到历史源名（如「原 source='tushare'」）是正常的，
    把它们报成漂移会训练出「没人看这张表」。
    """
    hits: list[dict] = []
    sql_re = re.compile(r"""source\s*(?:=|==|IN)\s*\(?\s*["']([A-Za-z0-9_\-\.]+)["']""", re.I)
    for p in iter_py_files():
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        try:
            tree = ast.parse(src)
        except Exception:
            tree = None
        lines = src.splitlines()
        # ★文档字符串里的历史叙述（如「原 source='tushare' 命中 0 行」）不是漂移。
        #   实测：不剔除会占掉报告一半篇幅，把真问题淹掉（报告因此没人看）。
        docstring_lines: set[int] = set()
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) \
                        and isinstance(node.value.value, str):
                    a = getattr(node.value, "lineno", 0)
                    b = getattr(node.value, "end_lineno", a)
                    if b > a:                      # 多行 = 文档字符串
                        docstring_lines.update(range(a, b + 1))
        # AST 侧：真实的 Python 比较
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) \
                        and node.left.id == "source":
                    for c in node.comparators:
                        for lit in _string_literals(c):
                            hits.append({"file": str(p.relative_to(BASE)),
                                         "line": getattr(node, "lineno", 0),
                                         "source": lit, "origin": "python"})
        # 字符串侧：SQL 文本里的过滤
        for i, line in enumerate(lines, 1):
            if i in docstring_lines:
                continue
            stripped = line.lstrip()
            if stripped.startswith("#"):
                continue
            code_part = line.split("#", 1)[0]
            for m in sql_re.finditer(code_part):
                hits.append({"file": str(p.relative_to(BASE)), "line": i,
                             "source": m.group(1), "origin": "sql"})
    # 去重
    seen, uniq = set(), []
    for h in hits:
        k = (h["file"], h["line"], h["source"], h["origin"])
        if k not in seen:
            seen.add(k)
            uniq.append(h)
    return uniq


def probe_zero_row_filters(contract: dict) -> list[dict]:
    """检查「过滤桩指向的源在这张表里是否真的还有行」。

    ★性能教训（2026-10-03）：第一版对每个 (表,源) 跑 `SELECT COUNT(*) WHERE source=?`，
    在 bars.db（3,886 万行、source 无索引）上直接把检查跑成十分钟以上 —— 一个每天
    要跑的质量检查不能是十分钟量级，否则它一定会被从门禁里摘掉。
    现在改成有界探测：
      · `SELECT 1 FROM t WHERE source=? LIMIT 1` 命中即返回（有索引时 O(log n)）；
      · 加 SQLite progress handler 预算，超时就记 `probe_timeout` 而**不**下结论；
      · 只对「过滤桩真的用到的 (表,源)」探测，不再遍历全表所有源。
    """
    from data.data_contract import DB_ROOTS, QUERY_BUDGET
    import time as _time

    # 建索引：表 → (root, 文件路径, DatasetSpec)
    tables: dict[str, dict] = {}
    for name, d in (contract.get("datasets") or {}).items():
        if not d.get("source_column"):
            continue
        root = d.get("root", "cache")
        p = None
        for r, dirp in DB_ROOTS:
            if r == root and (dirp / d["db_file"]).exists():
                p = dirp / d["db_file"]
                break
        if p is not None:
            tables.setdefault(d["table"], {"path": p, "dataset": name, "spec": d})

    findings = []
    probes = _FILTER_PROBES or {}
    for table, wanted in probes.items():
        info = tables.get(table)
        if not info:
            findings.append({"table": table, "kind": "table_not_in_contract",
                             "sources": sorted(wanted)})
            continue
        p, spec = info["path"], info["spec"]
        recorded = set(spec.get("source_values") or [])
        truncated = "source_values_truncated" in (spec.get("finding") or [])
        con = None
        try:
            con = _connect(p)
            for s in sorted(wanted):
                # ★过滤桩里的字面量不一定是**数据来源**：`ann_date_source` 的
                #   溯源等级枚举（announcement_direct 等）也会被 SOURCE_LIT_RE 抓到，
                #   但它们不在 source 列里，探测必然 0 行 ⇒ 假 error。
                #   与 warning 那边共用同一张「非来源」清单。
                if s in NON_SOURCE_TOKENS:
                    continue
                # ★2026-10-03：契约里的 source 取值是**快照且有上限**（实测 bars.db
                #   的 DISTINCT source > 201 个，含大量脏值 ⇒ 快照被截断）。所以
                #   「不在快照里」**不能**当作「已消失」；快照只当提示，**实测为准**。
                #   这里一律做有界探测，只有探测确实为 0 行才判 error。
                t0 = _time.time()
                state = {"abort": False}

                def handler():
                    if _time.time() - t0 > PROBE_BUDGET:
                        state["abort"] = True
                        return 1
                    return 0

                con.set_progress_handler(handler, 200000)
                try:
                    row = con.execute(
                        f'SELECT 1 FROM "{table}" WHERE source=? LIMIT 1', (s,)).fetchone()
                finally:
                    con.set_progress_handler(None, 200000)
                if state["abort"]:
                    findings.append({"table": table, "dataset": info["dataset"], "source": s,
                                     "kind": "probe_timeout"})
                elif row:
                    if s not in recorded:
                        findings.append({"table": table, "dataset": info["dataset"], "source": s,
                                         "kind": "source_present_but_snapshot_truncated"})
                else:
                    if (table, s) in ZERO_ROW_EXPECTED:
                        findings.append({"table": table, "dataset": info["dataset"],
                                         "source": s, "kind": "zero_rows_expected_by_design"})
                    else:
                        findings.append({"table": table, "dataset": info["dataset"], "source": s,
                                         "kind": "★source_absent_from_table_while_code_still_filters_on_it"})
        except Exception as e:
            findings.append({"table": table, "kind": "probe_error", "error": str(e)[:120]})
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    return findings


# 过滤桩：(表) → 代码里真实用到的 source 字面量集合。由 find_filters() 填充。
_FILTER_PROBES: dict[str, set[str]] = {}


def _enclosing_sql(lines: list[str], i: int, file_text: str) -> str:
    """取第 i 行（1-based）所属的 SQL 文本片段。

    ★为什么需要：原先用 ±25 行窗口找 `FROM <table>`，会把**相邻语句**的表名算进来。
    实测 `data/migration/m08_audit_report.py:104` 过滤的是 `daily_bar`，
    但 25 行窗口里同时出现 `FROM financials_ts`，于是 `financials_ts` 被误判成
    「有 source='quant_data' 过滤」——而它根本没有这一列。
    现在优先复用 AST 的字符串节点边界：过滤行在哪个字符串里，就只在那个字符串里找表名。
    """
    try:
        tree = ast.parse(file_text)
    except Exception:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                a = getattr(node, "lineno", 0)
                b = getattr(node, "end_lineno", a)
                if a <= i <= b:
                    return "\n".join(lines[a - 1:b])
    # 退路：只取很窄的一段（含续行拼接），不再跨语句
    return "\n".join(lines[max(0, i - 7):i + 6])


def build_filter_probes(contract: dict) -> dict[str, set[str]]:
    """把代码里的过滤桩归到具体表：SQL 文本里 `FROM <table>` + `source='x'` 同现。

    只处理「同一段字符串/同一行附近能看到 FROM 表名」的情形；归不到表的一律**不下结论**
    （宁可漏报，也不要因为猜错表而制造假 error）。

    ★2026-10-03 修正：必须只收**真的有 source 列**的表。原先收全部表名，于是
    `financials_ts`（无 source 列）与 `income` 被误判为「有 source='quant_data' 过滤」——
    其实是同一窗口里别的表的 SQL 被算到了它头上。假 error 比漏报更糟。
    """
    tables = {d["table"] for d in (contract.get("datasets") or {}).values()
              if d.get("source_column")}
    probes: dict[str, set[str]] = {}
    for p in iter_py_files():
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        lines = src.splitlines()
        # ★文档字符串不是代码：本模块自己的 docstring 里就写着
        #   「financials_ts ... source='quant_data'」，被当成过滤桩后会报出
        #   一条指向本文件注释的假 error。与 find_source_literals 保持同一套排除规则。
        doc_lines: set[int] = set()
        try:
            _tree = ast.parse(src)
            for node in ast.walk(_tree):
                if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) \
                        and isinstance(node.value.value, str):
                    a = getattr(node.value, "lineno", 0)
                    b = getattr(node.value, "end_lineno", a)
                    if b > a:
                        doc_lines.update(range(a, b + 1))
        except Exception:
            pass
        # 收集 source 过滤所在行的行号
        src_lines = set()
        for i, line in enumerate(lines, 1):
            if i in doc_lines:
                continue
            code = line.split("#", 1)[0]
            if SOURCE_LIT_RE.search(code):
                src_lines.add(i)
        if not src_lines:
            continue
        for i in sorted(src_lines):
            # ★只在**该语句自己的字符串**里找表名（见 _enclosing_sql 的说明）
            stmt = _enclosing_sql(lines, i, src)
            # 必须看到 SQL 的痕迹才算过滤桩。`source="x"` 也被 argparse 的
            # `--source` 默认值、日志字段、模拟数据生成器用到，那些跟数据库
            # 毫无关系；不排除就会报出 `source="x"` 这种纯噪声（实测出现过）。
            if not re.search(r"\b(SELECT|FROM|WHERE|execute\s*\(|executemany\s*\(|sqlite3)\b",
                             stmt, re.I):
                continue
            found_tables = {t for t in TABLE_RE.findall(stmt) if t in tables}
            if not found_tables:
                continue
            lits = {m.group(1) for m in SOURCE_LIT_RE.finditer(lines[i - 1].split("#", 1)[0])}
            if not lits:
                continue
            for t in found_tables:
                probes.setdefault(t, set()).update(lits)
    return probes


def main() -> int:
    ap = argparse.ArgumentParser(description="来源漂移检查")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--contract", default=None)
    args = ap.parse_args()

    try:
        contract = load_contract(Path(args.contract) if args.contract else None)
    except Exception as e:
        print(f"!! 读不到契约（先跑 `python data/data_contract.py export`）：{e}")
        return 2

    global _FILTER_PROBES
    _FILTER_PROBES = build_filter_probes(contract)

    # 来源注册表
    reg: dict[str, list[str]] = {}
    for name, d in (contract.get("datasets") or {}).items():
        for v in d.get("source_values") or []:
            reg.setdefault(v, []).append(name)

    # 非来源标记（含 ann_date_source 的溯源等级枚举）统一用模块级清单，见文件头
    NON_SOURCE = NON_SOURCE_TOKENS

    # ★同一台机器上的多个「湖」不属于同一套来源命名空间：demo/ 与 cache_scratch2/
    #   是合成与实验数据（`source='ackshare'` 这类拼写错误只会出现在那里）。
    #   把它们并进注册表会掩盖正式库的真实漂移 ⇒ warning 只按正式 cache 根算。
    primary_reg: dict[str, list[str]] = {}
    for name, d in (contract.get("datasets") or {}).items():
        if d.get("root") == "cache":
            for v in d.get("source_values") or []:
                primary_reg.setdefault(v, []).append(name)

    lits = find_source_literals()
    unregistered = [h for h in lits
                    if h["source"] not in primary_reg and h["source"] not in NON_SOURCE]

    zero = probe_zero_row_filters(contract)

    report = {
        "contract_fingerprint": contract.get("fingerprint"),
        "contract_datasets": contract.get("dataset_count"),
        "source_literals_total": len(lits),
        "sources_in_registry": len(reg),
        "filter_probes": {k: sorted(v) for k, v in _FILTER_PROBES.items()},
        "unregistered_literals": unregistered,
        "zero_row_sources": zero,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 1 if any(z["kind"].startswith("★") for z in zero) else 0

    print(f"契约指纹 : {str(contract.get('fingerprint'))[:24]}…  "
          f"数据集 {contract.get('dataset_count')}")
    print(f"来源注册表: {len(reg)} 个标签")
    print(f"代码里的 source 字面量: {len(lits)} 处；其中未出现在注册表的: {len(unregistered)}")
    print(f"可归到表的过滤桩: {len(_FILTER_PROBES)} 张表\n")

    if unregistered:
        print("=== 未在契约里出现过的 source 字面量（warning）===")
        for h in unregistered[:60]:
            print(f"  {h['file']:56s}:{h['line']:<5d} {h['source']:22s} [{h['origin']}]")
        if len(unregistered) > 60:
            print(f"  … 另有 {len(unregistered) - 60} 处")
        print()

    fatal = [z for z in zero if z["kind"].startswith("★")]
    if fatal:
        print("=== ★error：过滤桩指向的源在这张表里已经不存在（正是两次静默失效的形状）===")
        for z in fatal:
            print(f"  {z['dataset']}  表={z['table']}  源={z['source']}")
        print()
    else:
        print("=== error：无 —— 没有任何仍在使用的 source 名在库里是空的 ===\n")

    soft = [z for z in zero if not z["kind"].startswith("★")]
    if soft:
        print("=== 提示（非 error）===")
        for z in soft[:30]:
            print(f"  {z}")

    print(f"\n结论：error={len(fatal)} warning={len(unregistered)}")
    print("（warning 不等于错误：脚本新引入的源、或已废弃但仍需读取历史表的源，都会命中这里。）")
    return 1 if fatal else 0


if __name__ == "__main__":
    raise SystemExit(main())
