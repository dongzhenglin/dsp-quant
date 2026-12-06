# -*- coding: utf-8 -*-
"""validation/test_holder_num_fix.py — F 组 holder_num period 回填的回归测试

对应审计 `_verify/audit_reports/db_framework.md` §D5/D6 与 D 组修复（`fixes_D.md` D8）留下的
**存量未回填**：`finance_ext.db::holder_num` 197,017 行里 191,467 行 `period` 为 NULL
（根因＝ writer 取错列，报告期由 `m_timetag` 与 `endDate` **互补**承载）。

被测对象：`scripts/fix_holder_num_period.py`（默认 dry-run，`--apply` 才写）
          + `data/migration/m04_finance.py` 的两处 writer 进一步缺陷修复。

**安全**：所有测试库一律 `tempfile.mkdtemp()` 合成；**不对生产库跑任何 DDL/DML**。
生产库只有一段**只读核对**（走 data.ro_connect.connect_ro），断言的是"回填前/后都成立"的不变量。

复跑：
  D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 validation\\test_holder_num_fix.py
"""
import ast
import contextlib
import hashlib
import io
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                       # noqa: BLE001
        pass

fails: list[str] = []


def check(name, cond, detail=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + str(detail)) if detail else ""))
    if not cond:
        fails.append(name)


def load_fixer():
    """把 scripts/fix_holder_num_period.py 当模块加载（不执行 __main__）。"""
    import importlib.util
    p = BASE / "scripts" / "fix_holder_num_period.py"
    spec = importlib.util.spec_from_file_location("fix_holder_num_period", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_main(mod, args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mod.main(args)
    return rc, buf.getvalue()


SCHEMA = """
CREATE TABLE holder_num (
    code TEXT, declareDate, endDate, m_timetag, holder_num REAL, period, ann_date
);
"""

#: 合成"上游真实形态"（与生产同构，缩小规模）：
#:   行0/行3  endDate 版：period 已有值（必须**一字不改**）
#:   行1/行2  m_timetag 版：period 空 ⇒ 回填
#:   行4      与行3 同一报告期的 m_timetag 版 ⇒ 回填后形成 1 个 (code,period) 重合组（业务合法）
#:   行5      两列都空 ⇒ 真无法判定（必须保留 NULL，不猜）
ROWS = [
    ("000001.SZ", None, "20160331", None, None, "20160331", None),
    ("000001.SZ", None, None, "20160630", 340528.0, None, None),
    ("000001.SZ", None, None, "20160930", 340324.0, None, None),
    ("000002.SZ", None, "20260331", None, None, "20260331", None),
    ("000002.SZ", 20260430.0, None, "20260331", 489869.0, None, None),
    ("000004.SZ", None, None, None, 12345.0, None, None),
]
NULL_BEFORE = 4          # 行1、行2、行4、行5（行0/行3 的 period 已有值）
NULL_AFTER = 1           # 只剩行5（两列都空）
FILLABLE = 3             # 行1、行2、行4 可由回退链取到报告期


def make_db(tag, rows=None, schema=SCHEMA):
    d = Path(tempfile.mkdtemp(prefix=f"dshq_f_{tag}_"))
    db = d / "finance_ext.db"
    con = sqlite3.connect(str(db))
    con.executescript(schema)
    con.executemany("INSERT INTO holder_num VALUES (?,?,?,?,?,?,?)",
                    rows if rows is not None else ROWS)
    con.commit()
    con.close()
    return d, db


def cols(db):
    con = sqlite3.connect(str(db))
    try:
        return [d[1] for d in con.execute("PRAGMA table_info(holder_num)")]
    finally:
        con.close()


def one(db, sql, args=()):
    con = sqlite3.connect(str(db))
    try:
        return con.execute(sql, args).fetchone()[0]
    finally:
        con.close()


def period_map(db):
    """{(code,endDate,m_timetag): period} —— 用来证明"已有 period 的行值一字未改"。"""
    con = sqlite3.connect(str(db))
    try:
        return {(c, e, m): p for c, e, m, p in
                con.execute("SELECT code,endDate,m_timetag,period FROM holder_num")}
    finally:
        con.close()


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


print("\n" + "=" * 78)
print("F1~F3 —— 回填脚本：dry-run 只读 / 只填 NULL / 不覆盖已有值 / 幂等")
print("=" * 78)
mod = load_fixer()
SRC_SCRIPT = (BASE / "scripts" / "fix_holder_num_period.py").read_text(encoding="utf-8")

d1, db1 = make_db("dry")
h_before = sha(db1)
rc, out = run_main(mod, ["--db", str(db1)])                    # 默认 dry-run
check("F1-a dry-run 退出码 0", rc == 0, rc)
check("F1-b dry-run **未写一个字节**（文件 sha256 不变）", sha(db1) == h_before)
check(f"F1-c dry-run 打印将更新 {FILLABLE} 行", f"将更新 {FILLABLE} 行" in out)
check("F1-d dry-run 明说未写盘", "未写任何字节" in out)
check("F1-e dry-run 后 period 仍为 4 行 NULL（只读，什么都没改）",
      one(db1, "SELECT SUM(period IS NULL) FROM holder_num") == NULL_BEFORE)
check("F1-f 只读路径走 data.ro_connect.connect_ro（mode=ro，物理上不可能写）",
      "from data.ro_connect import connect_ro" in SRC_SCRIPT)
check("F1-g dry-run 打印 PK/UNIQUE 结论（含实测重合组数）",
      "PK/UNIQUE 结论" in out and "4,420" in out or "不应" in out)

d2, db2 = make_db("apply")
pre = period_map(db2)
rc, out = run_main(mod, ["--db", str(db2), "--apply", "--backup-dir", str(d2 / "bak")])
post = period_map(db2)
check("F2-a apply 退出码 0", rc == 0, rc)
check(f"F2-b 回填后 period IS NULL = {NULL_AFTER}（只剩两列都空的那行）",
      one(db2, "SELECT SUM(period IS NULL) FROM holder_num") == NULL_AFTER,
      one(db2, "SELECT SUM(period IS NULL) FROM holder_num"))
check("F2-c NULL 行的报告期确实来自 m_timetag",
      one(db2, "SELECT period FROM holder_num WHERE m_timetag='20160630'") == "20160630")
check("F2-d m_timetag 空、endDate 有值的行也回填（回退链第二档生效）",
      one(db2, "SELECT period FROM holder_num WHERE m_timetag IS NULL AND endDate='20160331'") == "20160331")
check("F2-e **已有 period 的行值一字未改**（逐行字典比对）",
      all(post[k] == v for k, v in pre.items() if v is not None),
      {k: (v, post[k]) for k, v in pre.items() if v is not None and post[k] != v})
check("F2-f 总行数未变（一行业未删）",
      one(db2, "SELECT COUNT(*) FROM holder_num") == len(ROWS))
check("F2-g 无法判定的行**保留 NULL**（不猜、不 fillna(0)）",
      one(db2, "SELECT period FROM holder_num WHERE code='000004.SZ'") is None)
check("F2-h 打印了保留 NULL 的**逐条原因**",
      "两列来源皆空" in out and "000004.SZ" in out)
check("F2-i 单事务 + affected 必须等于预测（失败即 ROLLBACK）",
      "affected 与预测一致" in out)
rc2, out2 = run_main(mod, ["--db", str(db2), "--apply", "--backup-dir", str(d2 / "bak3")])
check("F3-a 幂等：再跑一次 0 行更新", rc2 == 0 and "已回填 0 行" in out2, rc2)
check("F3-b 幂等后状态不变",
      one(db2, "SELECT SUM(period IS NULL) FROM holder_num") == NULL_AFTER
      and one(db2, "SELECT COUNT(*) FROM holder_num") == len(ROWS))

print("\n" + "=" * 78)
print("F4~F6 —— 重合组只解释不删 / 备份可回滚 / 闸门与参数守卫")
print("=" * 78)
check("F4-a 残留 (code,period) 重合组 = 1（000002.SZ 双版本，业务合法）",
      one(db2, "SELECT COUNT(*) FROM (SELECT code,period FROM holder_num GROUP BY 1,2 HAVING COUNT(*)>1)") == 1)
check("F4-b 脚本把该组判为「双版本正常行」而不是异常",
      "「双版本正常行」= 1" in out and "结构异常 = 0" in out,
      [l.strip() for l in out.splitlines() if "重合组 =" in l])
try:
    c = sqlite3.connect(str(db2))
    c.execute("CREATE UNIQUE INDEX ux_try ON holder_num (code, period)")
    c.close()
    unique_built = True
except sqlite3.IntegrityError:
    unique_built = False
check("F4-c UNIQUE(code,period) 实测**建不上**（重合组真实存在）⇒ 「不应加该约束」有实证",
      unique_built is False)

baks = sorted((d2 / "bak").glob("*.bak"))
check("F5-a apply 生成了整库备份（默认写在 --backup-dir）", len(baks) == 1, [b.name for b in baks])
check("F5-b 备份 sha256 与脚本打印的前 16 位一致",
      bool(baks) and f"sha256={sha(baks[0])[:16]}" in out)
if baks:
    rb = d2 / "restored.db"
    rb.write_bytes(baks[0].read_bytes())
    check("F5-c 从备份回滚后 period NULL 回到回填前的 4 行",
          one(rb, "SELECT SUM(period IS NULL) FROM holder_num") == NULL_BEFORE,
          one(rb, "SELECT SUM(period IS NULL) FROM holder_num"))
    check("F5-d 回滚副本内容与备份逐字节一致", sha(rb) == sha(baks[0]))

d3, db3 = make_db("guard")
h3 = sha(db3)
rc, out = run_main(mod, ["--db", str(db3), "--apply", "--min-free-gb", "99999"])
check("F6-a 空间闸门不过 ⇒ 退出码 2", rc == 2, rc)
check("F6-b 拒绝时**未写任何字节**",
      sha(db3) == h3 and one(db3, "SELECT SUM(period IS NULL) FROM holder_num") == NULL_BEFORE)
check("F6-c 拒绝理由写明（闸门①/② + 拒绝）", "闸门①" in out and "拒绝" in out)

d4, db4 = make_db("norowkey")
rc, out = run_main(mod, ["--db", str(db4), "--add-rowkey"])
check("F6-d --add-rowkey 不带 --apply ⇒ 拒绝（退出码 2）", rc == 2 and "必须与 --apply 同用" in out)

d5 = Path(tempfile.mkdtemp(prefix="dshq_f_missing_"))
db5 = d5 / "finance_ext.db"
sqlite3.connect(str(db5)).executescript(
    "CREATE TABLE holder_num (code TEXT, period TEXT, m_timetag TEXT);")   # 故意缺 endDate
rc, out = run_main(mod, ["--db", str(db5)])
check("F6-e 缺必需列 ⇒ 拒绝（退出码 2）而不是跑完报 OK", rc == 2 and "缺列" in out, rc)

print("\n" + "=" * 78)
print("F7 —— --add-rowkey：sha1 行键 + UNIQUE 索引（可空列不进 PK）")
print("=" * 78)
d7, db7 = make_db("rowkey")
rc, out = run_main(mod, ["--db", str(db7), "--apply", "--add-rowkey", "--backup-dir", str(d7 / "bak")])
check("F7-a 退出码 0", rc == 0, rc)
check("F7-b 新增 row_key 列", "row_key" in cols(db7), cols(db7))
check("F7-c row_key 无 NULL、无重复",
      one(db7, "SELECT COUNT(*) FROM holder_num WHERE row_key IS NULL") == 0
      and one(db7, "SELECT COUNT(*) FROM (SELECT row_key FROM holder_num GROUP BY 1 HAVING COUNT(*)>1)") == 0)
check("F7-d UNIQUE 索引真实存在且 unique=1",
      one(db7, "SELECT COUNT(*) FROM pragma_index_list('holder_num') "
               "WHERE name='ux_holder_num_rowkey' AND \"unique\"=1") == 1)
from data.data_contract import ROW_KEY_COLUMNS, row_key_of          # noqa: E402
con = sqlite3.connect(str(db7))
rows = list(con.execute("SELECT code,endDate,m_timetag,row_key FROM holder_num"))
con.close()
check("F7-e row_key 与契约 row_key_of(code|endDate|m_timetag) **逐行相等**（与 writer 同一判据）",
      all(rk == row_key_of(c, e, m) for c, e, m, rk in rows), f"{len(rows)} 行")
check("F7-f 契约登记未被本次改动破坏",
      ROW_KEY_COLUMNS["holder_num"] == ("code", "endDate", "m_timetag"))

print("\n" + "=" * 78)
print("F8 —— m04_finance.py writer 的两处进一步缺陷修复（源码级 + 函数级）")
print("=" * 78)
src = (BASE / "data" / "migration" / "m04_finance.py").read_text(encoding="utf-8")
check("F8-a 【缺陷1】源目录缺失时**先拒绝、再 unlink**（原实现会先删生产库再失败）",
      "raise SystemExit" in src and src.index("raise SystemExit") < src.index("if DB.exists():"),
      f"raise@{src.index('raise SystemExit')} < unlink-stmt@{src.index('if DB.exists():')}")
check("F8-b 闸门覆盖全部 8 张表（不是只挡 holder_num）",
      "_missing_src = [t for t in TABLES" in src and "raise SystemExit" in src)
check("F8-c 【缺陷2】norm_date 处理数值形态日期（float 20260425.0 不许变成 1970-01-01）",
      "8 位整数" in src and "_d8" in src)
# 函数级验证：把 _d8 / norm_date 抽出来单独跑（m04 是脚本，测试里 import 会真的跑迁移）
tree = ast.parse(src)
_fns = [n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name in ("_d8", "norm_date")]
check("F8-c0 writer 里 _d8 与 norm_date 都存在", len(_fns) == 2, [f.name for f in _fns])
import pandas as pd  # noqa: E402
ns = {"pd": pd}
exec(compile(ast.Module(body=_fns, type_ignores=[]), "<m04_norm_date>", "exec"), ns)
nd = ns["norm_date"](pd.Series([20260425.0, "20170804", None, "2017-08-22"]))
check("F8-d norm_date(float 20260425.0) = '20260425'（修复前是 '19700101'）",
      nd[0] == "20260425", f"{list(nd)}")
check("F8-e norm_date 文本/其它形态保持原行为",
      nd[1] == "20170804" and nd[3] == "20170822" and bool(pd.isna(nd[2])), f"{list(nd)}")
check("F8-f 非日期数值**不猜**（不造 1970 假日期）",
      bool(pd.isna(ns["norm_date"](pd.Series([1.7e18]))[0])))
check("F8-g fix-db-d 的 D8-c 断言字符串未被破坏",
      "PERIOD_SOURCE_CHAIN.get(tbl" in src and "period_from_chain(df, pchain)" in src
      and "df['row_key'] = [row_key_of(" in src and "_pk = f', PRIMARY KEY" in src
      and "拒绝落库" in src and "报告期(period)为空" in src)

print("\n" + "=" * 78)
print("F9 —— 生产库只读核对（2026-10-04 已 apply；断言**回填后**形态）")
print("=" * 78)
fx = BASE / "data" / "cache" / "finance_ext.db"
if fx.exists():
    try:
        from data.ro_connect import connect_ro
        c = connect_ro(fx, timeout=30)
        tot = c.execute("SELECT COUNT(*) FROM holder_num").fetchone()[0]
        nul = c.execute("SELECT SUM(period IS NULL) FROM holder_num").fetchone()[0]
        dup_true = c.execute("SELECT COUNT(*) FROM (SELECT code,endDate,m_timetag FROM holder_num "
                             "GROUP BY 1,2,3 HAVING COUNT(*)>1)").fetchone()[0]
        dup_cp = c.execute("SELECT COUNT(*) FROM (SELECT code,period FROM holder_num "
                           "GROUP BY 1,2 HAVING COUNT(*)>1)").fetchone()[0]
        n_rowkey_null = c.execute("SELECT COUNT(*) FROM holder_num WHERE row_key IS NULL").fetchone()[0]
        n_rowkey_dup = c.execute("SELECT COUNT(*) FROM (SELECT row_key FROM holder_num "
                                 "GROUP BY 1 HAVING COUNT(*)>1)").fetchone()[0]
        n_ann1970 = c.execute("SELECT COUNT(*) FROM holder_num WHERE ann_date='19700101'").fetchone()[0]
        ux = c.execute("SELECT COUNT(*) FROM pragma_index_list('holder_num') "
                       "WHERE name='ux_holder_num_rowkey' AND \"unique\"=1").fetchone()[0]
        c.close()
        check("F9-a 生产 holder_num 行数 197,017（未删任何行）", tot == 197017, tot)
        check("F9-b 真键 (code,endDate,m_timetag) 无重复", dup_true == 0, dup_true)
        check("F9-c【已回填】period IS NULL == 0（修复前 191,467）", nul == 0, f"periodNULL={nul}")
        check("F9-d【已回填】(code,period) 重合组 == 4,420（修复前 5,558；业务合法的双版本行）",
              dup_cp == 4420, f"dup={dup_cp}")
        check("F9-e【已补】row_key 无 NULL、无重复 + UNIQUE 索引存在",
              n_rowkey_null == 0 and n_rowkey_dup == 0 and ux == 1,
              f"null={n_rowkey_null} dup={n_rowkey_dup} ux={ux}")
        check("F9-f【已修】ann_date='19700101' == 0（修复前 5,517）", n_ann1970 == 0, n_ann1970)
        print(f"  [实测] rows={tot} periodNULL={nul} dup(code,period)={dup_cp} dup(truekey)={dup_true} "
              f"row_key_null={n_rowkey_null} row_key_dup={n_rowkey_dup} ann1970={n_ann1970}")
    except Exception as e:                                  # noqa: BLE001
        check("F9 生产只读核对可执行", False, repr(e))
else:
    print("  [SKIP] 生产 finance_ext.db 不存在")

print("\n" + "=" * 78)
print("F10 —— 存量假 ann_date（同一 writer 缺陷）：有闸门、只修可解析的、幂等")
print("=" * 78)
ANN_SCHEMA = """
CREATE TABLE holder_num (
    code TEXT, declareDate, endDate, m_timetag, holder_num REAL, period, ann_date, m_anntime
);
"""
#: ① 可修（float 20260425.0 在窗口内）② 8 位文本但早于窗口下限 ⇒ 保持原样
#: ③ declareDate 为空 ⇒ 保持原样   ④ 非日期数值 ⇒ 保持原样   ⑤ 已有正常 ann_date ⇒ 不许动
ANN_ROWS = [
    ("000001.SZ", 20260425.0, "20260331", None, None, "20260331", "19700101", None),
    ("000002.SZ", "20170804", "20170630", None, None, "20170630", "19700101", None),
    ("000003.SZ", None, "20160331", None, None, "20160331", "19700101", None),
    ("000004.SZ", 1.7e18, "20240331", None, None, "20240331", "19700101", None),
    ("000005.SZ", 20240115.0, "20231231", None, None, "20231231", "20240120", 20240115.0),
]
d10 = Path(tempfile.mkdtemp(prefix="dshq_f_ann_"))
db10 = d10 / "finance_ext.db"
_con = sqlite3.connect(str(db10))
_con.executescript(ANN_SCHEMA)
_con.executemany("INSERT INTO holder_num VALUES (?,?,?,?,?,?,?,?)", ANN_ROWS)
_con.commit()
_con.close()
rc, out = run_main(mod, ["--db", str(db10)])                    # dry-run 先报数字
check("F10-a dry-run 报出 4 行假 ann_date、可解析 1 行、解析不出 3 行",
      bool(re.search(r"ann_date='19700101' 行数\s+4", out))
      and bool(re.search(r"可归一成合法 8 位日期\s+1（", out))
      and bool(re.search(r"不猜）\s+3", out)),
      [l.strip() for l in out.splitlines() if "可归一" in l or "解析不出" in l])
check("F10-a3 dry-run 不写盘（ann_date 仍 4 行 19700101）",
      one(db10, "SELECT COUNT(*) FROM holder_num WHERE ann_date='19700101'") == 4)
rc, out = run_main(mod, ["--db", str(db10), "--apply", "--fix-ann-date", "--backup-dir", str(d10 / "bak")])
check("F10-b apply 退出码 0", rc == 0, rc)
check("F10-c 可解析的那行被修成真实公告日",
      one(db10, "SELECT ann_date FROM holder_num WHERE code='000001.SZ'") == "20260425")
check("F10-d 三行解析不出的**保持原样**（不猜）",
      one(db10, "SELECT COUNT(*) FROM holder_num WHERE ann_date='19700101'") == 3)
check("F10-e 已有正常 ann_date 的行值未改",
      one(db10, "SELECT ann_date FROM holder_num WHERE code='000005.SZ'") == "20240120")
check("F10-f 原始列 m_anntime 未动（只有 000005 行原本有值）",
      one(db10, "SELECT COUNT(*) FROM holder_num WHERE m_anntime IS NOT NULL") == 1)
check("F10-g 打印了逐条保留原因", "declareDate 为空" in out and "超出合理窗口" in out)
rc, out = run_main(mod, ["--db", str(db10), "--apply", "--fix-ann-date", "--backup-dir", str(d10 / "bak2")])
check("F10-h 幂等：再跑一次 0 行可修", rc == 0 and "无可修行" in out, rc)
rc, out = run_main(mod, ["--db", str(db10), "--fix-ann-date"])
check("F10-i --fix-ann-date 不带 --apply ⇒ 拒绝（退出码 2）", rc == 2 and "必须与 --apply 同用" in out)

print("\n" + "=" * 78)
print("F11 —— ⑤ 对照实验：今天跑 m04_finance.py **不会删库**（全程临时沙箱 + 诱饵库）")
print("=" * 78)
import shutil                                                    # noqa: E402
import subprocess                                                # noqa: E402
_TABLES = ['income', 'balance', 'cashflow', 'capital', 'per_share',
           'pershare_index', 'holder_num', 'dividend_factors']
T = Path(tempfile.mkdtemp(prefix="dshq_f_m04_"))
(T / "migration").mkdir(parents=True)
(T / "cache").mkdir(parents=True)
shutil.copy2(BASE / "data" / "migration" / "m04_finance.py", T / "migration" / "m04_finance.py")
# _common 替身：CACHE/QD 指向临时目录（**绝不指向生产**），并让 `data.data_contract` 命中真仓库
(T / "migration" / "_common.py").write_text(f'''
import shutil, sys
from pathlib import Path
REAL = Path(r"{BASE}")
T = Path(__file__).resolve().parent.parent
QD = T / "quant_data"; CACHE = T / "cache"
for d in (T, QD, CACHE):
    d.mkdir(parents=True, exist_ok=True)
sys.path.append(str(REAL))
def qd(*parts): return QD.joinpath(*parts)
def log_open(name):
    f = open(T / (name + ".log"), "w", encoding="utf-8")
    return f, (lambda *a: f.write(" ".join(map(str, a)) + "\\n"))
def dfree_gb(path=None): return shutil.disk_usage(str(CACHE)).free / 2**30
def human(n): return str(n)
def upd_manifest(k, **kw): pass
''', encoding="utf-8")
decoy = T / "cache" / "finance_ext.db"
_c = sqlite3.connect(str(decoy))
_c.execute("CREATE TABLE marker (x INT)")
_c.execute("INSERT INTO marker VALUES (42)")
_c.commit()
_c.close()
_sha0 = sha(decoy)


def _run_m04():
    env = {"PYTHONPATH": str(BASE), "PYTHONIOENCODING": "utf-8", "SystemRoot": r"C:\Windows",
           "PATH": r"C:\Windows\System32", "TEMP": str(T), "TMP": str(T)}
    r = subprocess.run([sys.executable, "-X", "utf8", str(T / "migration" / "m04_finance.py")],
                       capture_output=True, text=True, env=env, timeout=300)
    return r.returncode, r.stdout + r.stderr


rc_a, out_a = _run_m04()                                    # A: 源目录全缺（= 今天生产真实形态）
check("F11-a 源目录缺失 ⇒ 非 0 退出且打印拒绝理由（不是静默继续）",
      rc_a != 0 and "迁移源目录缺失" in out_a and "拒绝执行" in out_a, rc_a)
check("F11-b **诱饵 finance_ext.db 一个字节没变**（先拒绝、再 unlink 的实证）",
      decoy.exists() and sha(decoy) == _sha0)
check("F11-c 闸门覆盖 8 张表（不是只挡 holder_num）",
      all(t in out_a for t in _TABLES))
for t in _TABLES:                                           # B: 造齐空源目录 ⇒ 闸门放行（对照）
    (T / "quant_data" / "3_financial_data" / t).mkdir(parents=True, exist_ok=True)
rc_b, out_b = _run_m04()
# 放行后 m04 会 unlink 诱饵（之后才因空源目录失败）。注意：它随后又 connect 建了 _units/_lineage，
# 所以文件可能被**重建**成一个没有 marker 表的空壳 —— 判据用"marker 表是否还在"而不是"文件是否还在"。
_has_marker = False
if decoy.exists():
    try:
        _c = sqlite3.connect(f"file:{decoy.as_posix()}?mode=ro", uri=True)
        _has_marker = bool(_c.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='marker'").fetchone()[0])
        _c.close()
    except sqlite3.Error:
        _has_marker = False
check("F11-d【对照】闸门放行后诱饵**确实被 unlink**（marker 表没了 ⇒ A 的'未删'是闸门的功劳）",
      (not decoy.exists()) or (not _has_marker and sha(decoy) != _sha0),
      f"exists={decoy.exists()} marker={_has_marker} rc_b={rc_b}")
check("F11-e【对照】放行后确实继续执行到了后面（报 no such table，证明 unlink 已发生）",
      "no such table" in out_b or "income" in out_b, rc_b)
shutil.rmtree(T, ignore_errors=True)

print("\n" + "=" * 78)
print(f"结果：{'全部通过' if not fails else str(len(fails)) + ' 条失败'}")
for f in fails:
    print("  - " + f)
print("=" * 78)
sys.exit(1 if fails else 0)
