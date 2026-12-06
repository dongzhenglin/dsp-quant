# -*- coding: utf-8 -*-
r"""validation/test_conn_mode_inventory.py — ★R47 组：连接模式台账（谁只读、谁在写）

为什么有这一组
--------------
R31-04 留下的题目是「data/ 下 92 处含写 SQL 的连接」——R32/R44 两次尝试都停在同一个坑：
**判据建立在「文件里出现过写 SQL」上**，于是数字随判据漂移（16 / 92 / 93 / 96 / 123 …），
而「同一文件里既有读也有写」被反复证明 ⇒ 任何**文件级**判据都不成立。

★本组的判据换成**连接级事实**：对每个 sqlite3.connect() 站点，沿 AST 找出**绑定的变量**，
  再看这个变量上实际执行过什么 SQL。于是得到四类：
    WRITER            该连接执行过写语句（INSERT/UPDATE/DELETE/CREATE/…）⇒ 不能改只读
    ALREADY-RO        已经是只读打开（mode=ro / connect_ro / ro_*）
    READ-ONLY-IN-FACT 该连接**只**执行过读语句 ⇒ 只读消费者候选
    ESCAPED           连接被传出当前作用域（静态判不出）⇒ 不动
★R47 按这张表逐处实读并修好 6 处 READ-ONLY-IN-FACT（见报告），其余「只读事实但仍读写打开」
  的站点必须**逐条写明理由**进 _KNOWN_OK（本仓既有风格：如 page_route_inventory 的 _KNOWN_OK24）。

反证项（R42 纪律）
  A1 判据有判别力：合成片段「只 SELECT」必须判 READ-ONLY-IN-FACT、「含 INSERT」必须判 WRITER。
  A2 台账非空：data/ 下必须真的扫出 WRITER 与 READ-ONLY-IN-FACT 两类，否则说明分析器失灵。

★R334 补的**反方向**判据（原组只查「只读事实却读写打开」，漏了「只读连接上做写」）
  C4 只读连接（ALREADY-RO）上不得执行写语句 —— 2026-10-09 真事故正是这一类：
     data/build_asset_inventory.py::write_table 用 _connect_ro（= mode=ro）做 DELETE/INSERT
     ⇒ 日链「统一查询库 unified.db」步必抛 attempt to write a readonly database。
  C5 反证：合成「只读连接 + DELETE」必须判 ALREADY-RO 且记录到写语句。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_conn_mode_inventory.py
"""
import ast
import io
import os
import re
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
WRITE_KW = ("INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "REPLACE", "ALTER",
            "VACUUM", "ATTACH", "DETACH", "REINDEX")
READ_KW = ("SELECT", "WITH", "PRAGMA", "EXPLAIN")
CONNECT_FUNCS = ("connect", "connect_ro", "connect_rw", "connect_readonly", "connect_ro_uri")

#: 「只读事实、但仍用读写打开」的**正当例外** —— 必须逐条写明理由，不静默放行
_KNOWN_OK = {
    "data/cache.py":
        "★分析器误报：put_daily_batch 的写连接（同族有 commit）；本模块**已有** _ro_uri 只读通道"
        "（:288/:556 调 immutable_allowed）",
    "data/ro_connect.py":
        "守卫本体（connect_ro 自己的实现就是这里）—— 它就是唯一来源",
    "data/migration/_common.py":
        "★分析器误报：connect(db, ro=False) 是**工厂**，被判只读的那行正是**写分支**"
        "（随后 PRAGMA journal_mode=WAL）",
    "data/selftest_axdata.py":
        "自测脚本，连的是自己刚建的**临时库**（tmp_db）",
    "data/migration/m06_base.py":
        "★分析器误报：newdb() 是**建库**函数（先 p.unlink() 再 connect），只见到 PRAGMA 才被判只读",
    "monitor/plan.py":
        "★已接线：mode 来自 ro_modes(db)[0]（唯一判据来源），分析器只认字面量故判成读写",
}


#: ★R334：C4 判据（只读连接上执行写语句）的**已核实例外** —— 必须逐条写明理由，不静默放行
_KNOWN_RO_WRITE = {
    # ★2026-11-07：原 ensure_indexes 条目已移除 —— 分析器现在把那条三元式判成 dup（同名变量多绑定），
    #   已不再进入 C4 判定 ⇒ 该例外「已经不需要」（C7 反证要求表里不留死条目）。
}


def classify_sql(s):
    if not isinstance(s, str):
        return "dynamic"
    up = s.strip().upper()
    for kw in WRITE_KW:
        if up.startswith(kw):
            return "write"
    for kw in READ_KW:
        if up.startswith(kw):
            return "read"
    return "other"


def _strings(node):
    return [a.value for a in ast.walk(node)
            if isinstance(a, ast.Constant) and isinstance(a.value, str)]


class _Scanner(ast.NodeVisitor):
    """按**函数作用域**找连接绑定，再在同一作用域里找该绑定上的 execute。"""

    def __init__(self, rel, lines):
        self.rel, self.lines, self.sites = rel, lines, []

    def visit_FunctionDef(self, node):
        self._block(node.body)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Module(self, node):
        self._block(node.body)

    @staticmethod
    def _is_connect(node):
        if not isinstance(node, ast.Call):
            return False
        f = node.func
        if isinstance(f, ast.Attribute):
            return f.attr in CONNECT_FUNCS
        if isinstance(f, ast.Name):
            return f.id in CONNECT_FUNCS
        return False

    @classmethod
    def _connect_branches(cls, node):
        # node 自身或三元式两分支里的 connect 调用（★R373）。
        # 为什么需要：`con = sqlite3.connect(p) if args.apply else connect_ro(p)` 的 value 是 ast.IfExp，
        # 原来的 `_is_connect(st.value)` 认不出 ⇒ 该变量只被记到别处的 ro 绑定 ⇒ 误报「只读连接上有写」。
        # 2026-11-07 的注释声称此文件已被判 dup —— 实测 2026-11-21 C4 又红 ⇒ 判据回退，此处补回。
        out = []
        if isinstance(node, ast.IfExp):
            out += cls._connect_branches(node.body)
            out += cls._connect_branches(node.orelse)
        elif cls._is_connect(node):
            out.append(node)
        return out

    def _block(self, body):
        mod = ast.Module(body=body, type_ignores=[])
        binds, cursors = {}, {}
        nbind = {}          # ★R334：同一作用域里同名变量被 connect 绑定过几次
        for st in ast.walk(mod):
            if isinstance(st, ast.Assign):
                # ★R373：value 可能是**三元式**（`x = connect(a) if c else connect_ro(b)`）。
                #   这时**只计入 nbind（让他判成 dup、从 C4 里排除）**，**不覆盖 binds 的判定** ——
                #   否则会把「条件可写」当成确定可写，反而在 C1 上制造新误报（实测 verify_ths_avg_price.py:54）。
                _cs = self._connect_branches(st.value)
                if _cs:
                    _ternary = isinstance(st.value, ast.IfExp)
                    for t in st.targets:
                        if isinstance(t, ast.Name):
                            nbind[t.id] = nbind.get(t.id, 0) + 1
                            if not _ternary:
                                binds[t.id] = self._mk(_cs[0], t.id)
            if isinstance(st, ast.With):
                for it in st.items:
                    if self._is_connect(it.context_expr) and isinstance(it.optional_vars, ast.Name):
                        nbind[it.optional_vars.id] = nbind.get(it.optional_vars.id, 0) + 1
                        binds[it.optional_vars.id] = self._mk(it.context_expr, it.optional_vars.id)
            if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call):
                f = st.value.func
                if isinstance(f, ast.Attribute) and f.attr == "cursor" and isinstance(f.value, ast.Name):
                    for t in st.targets:
                        if isinstance(t, ast.Name):
                            cursors[t.id] = f.value.id
        if not binds:
            return
        for st in ast.walk(mod):
            if not isinstance(st, ast.Call) or not isinstance(st.func, ast.Attribute):
                continue
            if st.func.attr not in ("execute", "executemany", "executescript"):
                continue
            owner = st.func.value
            name = owner.id if isinstance(owner, ast.Name) else None
            tgt = name if name in binds else (cursors.get(name) if name in cursors else None)
            if tgt is None or tgt not in binds:
                continue
            ss = _strings(st)
            kind = classify_sql("".join(ss)[:400])
            rec = {"line": st.lineno, "kind": kind, "sql": (ss[0] if ss else "")[:80].replace("\n", " ")}
            binds[tgt]["reads" if kind == "read" else ("writes" if kind == "write" else "other")].append(rec)
        # 逃逸：连接名作为**实参**传出去
        for st in ast.walk(mod):
            if isinstance(st, ast.Call) and isinstance(st.func, ast.Name):
                for a in st.args:
                    if isinstance(a, ast.Name) and a.id in binds:
                        binds[a.id]["escaped"].append(st.func.id)
        for v, s in binds.items():
            s["var"] = v
            # ★R334：同名变量在同一作用域被**绑定过多次**（如先连日历库只读、后连目标库可写，
            #   两次都叫 con）⇒ 保留的是最后一次 connect，写语句却来自两者 ⇒ 归属不可判，
            #   判据**刻意不判**这一类（否则全仓几十处假阳性把真事故淹掉）。
            s["dup"] = nbind.get(v, 0) > 1
            self.sites.append(s)

    def _mk(self, call, var):
        src = ""
        try:
            src = ast.get_source_segment("\n".join(self.lines), call) or ""
        except Exception:
            pass
        return {"file": self.rel, "line": call.lineno, "var": var,
                "ro": ("mode=ro" in src) or ("connect_ro" in src) or ("connect_readonly" in src)
                      or ("ro_modes" in src) or ("immutable_allowed" in src),
                "writes": [], "reads": [], "other": [], "escaped": []}


def classify_source(src, rel):
    lines = src.splitlines()
    tree = ast.parse(src)
    sc = _Scanner(rel, lines)
    sc.visit(tree)
    out = []
    for s in sc.sites:
        if s["ro"]:
            v = "ALREADY-RO"
        elif s["writes"]:
            v = "WRITER"
        elif s["escaped"]:
            v = "ESCAPED"
        elif s["reads"] or s["other"]:
            v = "READ-ONLY-IN-FACT"
        else:
            v = "NO-SQL"
        s["verdict"] = v
        out.append(s)
    return out


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R47 组：连接模式台账 ==")
print("-- A 判据有判别力（反证）--")
_syn_ro = "import sqlite3\n\ndef f(p):\n    c = sqlite3.connect(p)\n    return c.execute('SELECT 1').fetchone()\n"
_syn_wr = "import sqlite3\n\ndef f(p):\n    c = sqlite3.connect(p)\n    c.execute('INSERT INTO t VALUES (1)')\n    c.commit()\n"
v_ro = [s["verdict"] for s in classify_source(_syn_ro, "_syn_ro.py")]
v_wr = [s["verdict"] for s in classify_source(_syn_wr, "_syn_wr.py")]
check("A1 合成「只 SELECT」判 READ-ONLY-IN-FACT", v_ro == ["READ-ONLY-IN-FACT"], v_ro)
check("A2 ★反证：合成「含 INSERT」判 WRITER", v_wr == ["WRITER"], v_wr)

print("-- B 全量扫描（★R48：data/ 与全部活跃目录，剔下划线目录与证据快照）--")
#: ★R48：扫描面从 data/ 扩到全部活跃目录（原来只扫 data/ ⇒ deck/strategy/factors/risk/monitor/scripts
#   里的同类站点从未进入台账；实测扩面后立刻抓到 5 处）
SCAN_DIRS = ["data", "deck", "strategy", "factors", "risk", "etf", "execution",
             "monitor", "report", "backtest", "scripts", "pattern"]
sites = []
for _d in SCAN_DIRS:
    root = BASE / _d
    if not root.exists():
        continue
    for dp, dn, fns in os.walk(root):
        dn[:] = [d for d in dn if not d.startswith("_") and d != "__pycache__" and d != "evidence"]
        for fn in fns:
            if not fn.endswith(".py"):
                continue
            p = Path(dp) / fn
            rel = str(p.relative_to(BASE)).replace("\\", "/")
            if "/evidence" in rel:
                continue
            try:
                src = io.open(p, encoding="utf-8-sig", errors="ignore").read()   # ★BOM 安全
                sites += classify_source(src, rel)
            except SyntaxError as e:
                print("  --  跳过（解析失败）%s: %s" % (rel, str(e)[:60]))
from collections import Counter
dist = Counter(s["verdict"] for s in sites)
print("     站点 %d：%s" % (len(sites), dict(dist)))
check("B1 判据非空：扫出 WRITER 与 READ-ONLY-IN-FACT 两类",
      dist.get("WRITER", 0) > 0 and dist.get("READ-ONLY-IN-FACT", 0) > 0, dict(dist))

print("-- C 「只读事实」站点必须已接线，或在例外表里写明理由 --")
bad = []
for s in sites:
    if s["verdict"] != "READ-ONLY-IN-FACT":
        continue
    if s["file"] in _KNOWN_OK:
        continue
    bad.append("%s:%d(var=%s)" % (s["file"], s["line"], s["var"]))
check("C1 未接线的「只读事实」站点 0 处", not bad, ("  ".join(bad[:6]) if bad else ""))
unused = [f for f in _KNOWN_OK if not any(s["verdict"] == "READ-ONLY-IN-FACT" and s["file"] == f for s in sites)]
check("C2 ★反证：例外表里没有「已经不需要」的条目（防表越用越宽）", not unused, unused)
check("C3 R47/R48 修过的处已成 ALREADY-RO",
      not any(s["file"] in ("data/bulk_loader.py", "data/bulk_loader_astock.py", "data/fetcher_hist_mv.py",
                            "data/fix_st_flags.py", "data/publish_factorpool.py", "data/bulk_loader_akshare.py")
              and s["verdict"] == "READ-ONLY-IN-FACT" for s in sites), "")
# ★★R334 补的判据缺口：本组原来只看「只读事实却读写打开」，**漏了反方向**——
#   「已经是只读连接、却往上执行写语句」原先**无人检查**（C1 只挑 READ-ONLY-IN-FACT）。
#   而 2026-10-09 的真事故正是这一类：data/build_asset_inventory.py::write_table 用
#   `_connect_ro` 这个只读连接（mode=ro）做 DELETE/INSERT ⇒ 日链「统一查询库 unified.db」步必抛
#   `sqlite3.OperationalError: attempt to write a readonly database`，且白烧完 180s 扫描预算才死。
_ro_write = ["%s:%d(var=%s)" % (s["file"], s["line"], s["var"])
             for s in sites if s["verdict"] == "ALREADY-RO" and s["writes"] and not s.get("dup")
             and s["file"] not in _KNOWN_RO_WRITE]
_ro_write_amb = [s for s in sites if s["verdict"] == "ALREADY-RO" and s["writes"] and s.get("dup")]
check("C4 ★只读连接上不得执行写语句（R334：mode=ro 连接做 DELETE/INSERT ⇒ 写只读库）",
      not _ro_write, ("  ".join(_ro_write[:6]) if _ro_write else "0 处"))
print("  --  披露：%d 处「同名变量多次绑定（读写两连接重名）⇒ 写语句归属不可判」"
      "，判据刻意不判（否则淹没真事故）" % len(_ro_write_amb))
for _s in _ro_write_amb[:5]:
    print("       %s:%d(var=%s)" % (_s["file"], _s["line"], _s["var"]))
_syn_ro_write = ("import sqlite3\n\ndef f(p):\n"
                 "    c = sqlite3.connect('file:x?mode=ro', uri=True)\n"
                 "    c.execute('DELETE FROM t')\n")
_v_rw = classify_source(_syn_ro_write, "_syn_ro_write.py")
check("C5 ★反证：合成「只读连接 + DELETE」必须判 ALREADY-RO 且记录到写语句（C4 判据有判别力）",
      len(_v_rw) == 1 and _v_rw[0]["verdict"] == "ALREADY-RO" and bool(_v_rw[0]["writes"])
      and not _v_rw[0]["dup"],
      [(s["verdict"], len(s["writes"]), s["dup"]) for s in _v_rw])
_syn_dup = ("import sqlite3\n\ndef f(p):\n"
            "    c = sqlite3.connect(p)\n"
            "    c.execute('INSERT INTO t VALUES (1)')\n"
            "    c = sqlite3.connect('file:x?mode=ro', uri=True)\n"
            "    return c.execute('SELECT 1')\n")
_v_d = classify_source(_syn_dup, "_syn_dup.py")
check("C6 ★反证：合成「同名变量两次绑定（可写→只读）」必须标 dup（判据不得误报成写只读库）",
      len(_v_d) == 1 and _v_d[0]["dup"] is True, [(s["verdict"], s["dup"]) for s in _v_d])
_unused_w = [f for f in _KNOWN_RO_WRITE
             if not any(s["file"] == f and s["verdict"] == "ALREADY-RO" and s["writes"]
                        and not s.get("dup") for s in sites)]
check("C7 ★反证：C4 例外表里没有「已经不需要」的条目（防表越用越宽）", not _unused_w, _unused_w)


print("-- D SQL 卫生：取值字面量不得写成裸标识符（★R48 的真缺陷类别）--")
# ★为什么有这一组：deck/ensure_deck.py 的 SQL 写成 \`adjust = q" + "fq\`（**漏引号**）⇒ SQLite 把 qfq
#   当**列名** ⇒ OperationalError ⇒ 被 except 吞掉 ⇒ _bars_latest() **恒返回空** ⇒ 兜底层从未生效。
#   判据：①词汇表 = **仓库自身**在 SQL 里用引号写过的取值（'qfq'/'none'/...）；
#         ②列名表 = 真实 schema（daily_bar 的全部列）+ SQL 关键字 ⇒ 命中词汇表但**不是**列名/关键字 = 违规。
_VAL_RE = re.compile(r"'([A-Za-z_][A-Za-z0-9_]*)'")
_EQ_RE = re.compile(r"=\s*([A-Za-z_][A-Za-z0-9_]*)(?=\s*(?:\)|$|AND|OR|GROUP|ORDER|LIMIT|;))", re.I)
_SQLISH = re.compile(r"\b(SELECT|UPDATE|INSERT|DELETE|WHERE)\b", re.I)
_KEYWORDS = {"null", "true", "false", "and", "or", "not", "in", "is", "like", "between",
             "select", "from", "where", "order", "group", "by", "limit", "having", "as",
             "asc", "desc", "on", "join", "left", "inner", "outer", "case", "when", "then",
             "else", "end", "distinct", "count", "sum", "max", "min", "avg", "current_date",
             "current_timestamp", "excluded", "values", "set", "into", "union", "all"}
_cols = set()
try:
    _c = sqlite3.connect("file:%s?mode=ro" % (BASE / "data" / "cache" / "bars.db").as_posix(), uri=True, timeout=10)
    _cols = {r[1].lower() for r in _c.execute("PRAGMA table_info(daily_bar)")}
    _c.close()
except Exception as _e:
    print("  --  提示：拿不到 daily_bar 列名（%s）⇒ 本组只用关键字判据" % str(_e)[:40])

vocab = set()
sources = {}
for _d in SCAN_DIRS:
    _root = BASE / _d
    if not _root.exists():
        continue
    for _dp, _dn, _fns in os.walk(_root):
        _dn[:] = [x for x in _dn if not x.startswith("_") and x != "__pycache__" and x != "evidence"]
        for _fn in _fns:
            if not _fn.endswith(".py"):
                continue
            _p = Path(_dp) / _fn
            _rel = str(_p.relative_to(BASE)).replace("\\", "/")
            if "/evidence" in _rel:
                continue
            try:
                _src = io.open(_p, encoding="utf-8-sig", errors="ignore").read()
                _tree = ast.parse(_src)
            except Exception:
                continue
            sources[_rel] = (_src, _tree)
            for _n in ast.walk(_tree):
                if isinstance(_n, ast.Constant) and isinstance(_n.value, str) and _SQLISH.search(_n.value):
                    vocab |= {m.group(1).lower() for m in _VAL_RE.finditer(_n.value)}
# 反证①：词汇表必须来自仓库自身且非空
check("D1 词汇表来自仓库自身 SQL（非空）", len(vocab) > 3, "%d 个取值：%s" % (len(vocab), sorted(vocab)[:8]))


def _sql_of(call):
    """把 execute() 的 SQL 参数拼回文本（含 "a" + "b" 与 f-string 的常量段）。"""
    out = []
    for a in call.args[:1]:
        for sub in ast.walk(a):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                out.append(sub.value)
    return "".join(out)


bad_sql = []
for rel, (src, tree) in sources.items():
    lines = src.splitlines()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or not isinstance(n.func, ast.Attribute):
            continue
        if n.func.attr not in ("execute", "executemany", "executescript"):
            continue
        s = _sql_of(n)
        if not s or not _SQLISH.search(s):
            continue
        for m in _EQ_RE.finditer(s):
            tok = m.group(1).lower()
            if tok in _KEYWORDS or tok in _cols:
                continue
            if tok in vocab:
                bad_sql.append("%s:%d (=%s)" % (rel, n.lineno, m.group(1)))
check("D2 取值字面量写成裸标识符 0 处", not bad_sql, "  ".join(bad_sql[:6]))
check("D3 ★反证：合成缺陷样本必须被同一判据捕获",
      bool([1 for m in _EQ_RE.finditer("SELECT MAX(date) FROM daily_bar WHERE adjust = qfq")
            if m.group(1).lower() in vocab and m.group(1).lower() not in _cols]),
      "adjust = qfq")
check("D4 ★反证：列名对列名的合法比较**不得**误报",
      not [1 for m in _EQ_RE.finditer("SELECT * FROM daily_bar WHERE close = high")
           if m.group(1).lower() in vocab and m.group(1).lower() not in _cols],
      "close = high")

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)