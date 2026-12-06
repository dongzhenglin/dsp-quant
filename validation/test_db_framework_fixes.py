# -*- coding: utf-8 -*-
"""validation/test_db_framework_fixes.py — D 组数据库框架缺陷回归测试（D1~D10）

对应审计 `D:\\DEEPSEEK\\_verify\\audit_reports\\db_framework.md` 与 Lead 独立复现
`_lead_db_verify.py`。每条断言都写清"修复前会怎样失败"。

  D1【BLOCKER】immutable=1 静默漏读未 checkpoint 的 WAL（受控实验 + 守卫 + DailyCache 读路径）
  D2【HIGH】`DailyCache._writable()` 真写探针 `_wprobe` 污染生产库（改 BEGIN IMMEDIATE;ROLLBACK）
  D3【HIGH】`with self._conn() as con:` 不关闭连接 ⇒ 句柄泄漏；读路径默认开读写连接
  D4【HIGH】`health_check` 用 glob('bars_incr_*.db') 漏掉规范名 bars_incr.db（假绿灯）
  D5【HIGH】moneyflow 双源比率差 100×（口径常量 + 归一 helper + 东财分支换算）
  D6【HIGH】`amount == close*volume` 只对 adjust='none' 成立（契约按复权分档 + 取数守卫）
  D7【MEDIUM】`audit_data_assets` 无超时全表 COUNT(*) + 无条件写盘（有界估算 + 默认 dry-run）
  D8【MEDIUM】`holder_num` period 取错列 ⇒ 97% 空 + 无 PK/UNIQUE ⇒ 5,558 个重复键组
  D9【MEDIUM】冗余索引（1 组完全相同 + 13 组严格前缀）→ 通用自检，只出清单不 DROP
  D10【MEDIUM】`data_contract.py` 两处已过期描述（trading_calendar / income）

**安全**（本机是 LIVE 生产系统，deck 在 :8787 读这些库，库总量 47 GB）：
  · 测试库一律 `tempfile.mkdtemp()` 合成；**不对生产库跑任何 DDL/DML**；
  · 对生产库只有"存在则只读核对"（D8-d），且全部走 `mode=ro` 守卫入口；
  · 不跑任何下载器/流水线；`scripts/cleanup_wprobe_tables.py` 只做 dry-run 语义检查。

复跑（本文件在**修复前**必须失败）：
  D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 validation\\test_db_framework_fixes.py
"""
import contextlib
import gc
import io
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                   # noqa: BLE001
        pass

fails = []


def check(name, cond, detail=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + str(detail)) if detail else ""))
    if not cond:
        fails.append(name)


def tmpdir(tag):
    return Path(tempfile.mkdtemp(prefix=f"dshq_d_{tag}_"))


CACHE = BASE / "data" / "cache"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_bar (
    code TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL, low REAL, close REAL,
    preclose REAL, volume REAL, amount REAL, turn REAL, pct_chg REAL, is_st INTEGER,
    adjust TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (code, date, adjust));
CREATE TABLE IF NOT EXISTS bar_meta (code TEXT NOT NULL, adjust TEXT NOT NULL,
    start_date TEXT, end_date TEXT, rows INTEGER, updated_at TEXT, PRIMARY KEY (code, adjust));
"""

from data.ro_connect import connect_ro, immutable_allowed, ro_modes  # noqa: E402
from data import data_contract as dc  # noqa: E402
from data import health_check  # noqa: E402
from data import audit_data_assets as audit  # noqa: E402
from data import ensure_indexes  # noqa: E402
from data.cache import DailyCache  # noqa: E402

print("\n" + "=" * 78)
print("D1 —— immutable=1 静默漏读未 checkpoint 的 WAL")
print("=" * 78)


def build_two_phase_wal(path: Path, n_main: int = 1000, n_wal: int = 500):
    """造「表与 n_main 行已进主文件、n_wal 行只在未 checkpoint 的 -wal 里」的库。

    ★为什么必须两阶段：一次性把表和 1500 行都只写进 WAL，immutable 会**报错**
    （`no such table`）→ 调用方的重试分支反而救了它，测不出"静默少读"。
    B1 的真实故障形态是：主文件里有表和 1000 行 ⇒ immutable 不报错、**只返回 1000 行**。
    返回保持打开的写连接（不要 close，否则 -wal 会被 checkpoint 掉）。
    """
    w = sqlite3.connect(str(path))
    w.execute("PRAGMA journal_mode=WAL")
    w.executescript(_SCHEMA)
    w.executemany("INSERT INTO daily_bar (code,date,close,adjust,source) VALUES (?,?,?,?,?)",
                  [("000001.SZ", f"2015-{1 + i // 28:02d}-{1 + i % 28:02d}", float(i), "qfq", "syn")
                   for i in range(n_main)])
    w.commit()
    w.execute("PRAGMA wal_checkpoint(FULL)")          # 阶段①：主文件里有表 + n_main 行
    w.executemany("INSERT INTO daily_bar (code,date,close,adjust,source) VALUES (?,?,?,?,?)",
                  [("000001.SZ", f"2016-{1 + i // 28:02d}-{1 + i % 28:02d}", float(i), "qfq", "syn")
                   for i in range(n_wal)])
    w.commit()                                        # 阶段②：n_wal 行只在 -wal 里
    return w


d1 = tmpdir("d1")
db1 = d1 / "wal_exp.db"
_wconn = build_two_phase_wal(db1)
_wal_bytes = (d1 / "wal_exp.db-wal").stat().st_size
print(f"  [前置] journal_mode=WAL，主文件已含表+1000 行，-wal={_wal_bytes} B（另 500 行已提交未 checkpoint）")
_n_imm = None
_c = sqlite3.connect(f"file:{db1.as_posix()}?mode=ro&immutable=1", uri=True, timeout=5)
_n_imm = _c.execute("SELECT COUNT(*) FROM daily_bar").fetchone()[0]
_c.close()
_c = sqlite3.connect(f"file:{db1.as_posix()}?mode=ro", uri=True, timeout=5)
_n_ro = _c.execute("SELECT COUNT(*) FROM daily_bar").fetchone()[0]
_c.close()
check("D1-a 机制：immutable **静默**只读到 1000 行（不报错）", _n_imm == 1000, f"immutable={_n_imm}")
check("D1-a 机制：mode=ro 读到全部 1500 行", _n_ro == 1500, f"mode=ro={_n_ro}")

# D1-b 守卫判据：纯文件系统（-wal 非空 / 文件头 WAL）
_ok1, _why1 = immutable_allowed(db1)
check("D1-b 守卫拒绝 immutable（有未 checkpoint 的 -wal）", _ok1 is False, _why1)
_modes1, _why1b = ro_modes(db1)
check("D1-b 回退到 mode=ro（不再尝试 immutable）", _modes1 == ["mode=ro"], _why1b)
db1b = d1 / "rollback.db"
_r = sqlite3.connect(str(db1b))
_r.execute("CREATE TABLE t (x INT)")
_r.execute("INSERT INTO t VALUES (1)")
_r.commit()
_r.close()
_ok2, _why2 = immutable_allowed(db1b)
check("D1-b 非 WAL 且无 -wal/-journal 时**允许** immutable（不过度拒绝）", _ok2 is True, _why2)
db1c = d1 / "wal_empty.db"
_w2 = sqlite3.connect(str(db1c))
_w2.execute("PRAGMA journal_mode=WAL")
_w2.execute("CREATE TABLE t (x INT)")
_w2.commit()
_w2.close()                                    # 关闭后 -wal 被 checkpoint，但文件头仍是 WAL
_ok4, _why4 = immutable_allowed(db1c)
check("D1-b WAL 库（-wal 已 checkpoint）仍拒绝 immutable（任务口径：journal_mode != 'delete' 即拒）",
      _ok4 is False, _why4)

# D1-c 连接入口：connect_ro 必须读到全部 1500 行
_c = connect_ro(db1, timeout=5)
_n = _c.execute("SELECT COUNT(*) FROM daily_bar").fetchone()[0]
_c.close()
check("D1-c connect_ro 读到全部 1500 行（旧实现若走 immutable 会静默少 500 行）", _n == 1500, f"count={_n}")

# D1-d【头号验收】DailyCache.get_daily 必须读到全部 1500 行
d1c = tmpdir("d1c")
dbd = d1c / "bars.db"
_w3 = build_two_phase_wal(dbd)
print(f"  [前置] DailyCache 用例：-wal={(d1c / 'bars.db-wal').stat().st_size} B，"
      f"主文件 1000 行 + WAL 500 行（写连接保持打开）")
_cache = DailyCache(db_path=dbd)
_df = _cache.get_daily("000001.SZ", adjust="qfq")
_n_got = 0 if _df is None else len(_df)
check("D1-d【头号验收】DailyCache.get_daily 读到全部 1500 行（旧实现静默返回 1000）",
      _n_got == 1500, f"rows={_n_got}")
_uri = DailyCache._ro_uri(dbd)
check("D1-e _ro_uri 在 -wal 非空时不使用 immutable", "immutable" not in _uri, _uri)
_w3.close()
_wconn.close()

print("\n" + "=" * 78)
print("D2 —— _writable() 真写探针污染生产库")
print("=" * 78)
d2 = tmpdir("d2")
db2 = d2 / "probe.db"
_c2 = DailyCache(db_path=db2)
_before_objs = [r[0] for r in sqlite3.connect(str(db2)).execute(
    "SELECT name FROM sqlite_master WHERE type='table'")]
_before_m = db2.stat().st_mtime
time.sleep(1.1)
_ok = _c2._writable()
_after_objs = [r[0] for r in sqlite3.connect(str(db2)).execute(
    "SELECT name FROM sqlite_master WHERE type='table'")]
_after_m = db2.stat().st_mtime
check("D2-a _writable() 仍能正确判定可写", _ok is True, f"-> {_ok}")
check("D2-a 探测后 sqlite_master 不变（不留对象）", _before_objs == _after_objs, _after_objs)
check("D2-a 探测后 mtime 不变（不再刷新新鲜度判断）", _before_m == _after_m,
      f"{_before_m} -> {_after_m}")
check("D2-a 库内不存在 _wprobe", "_wprobe" not in _after_objs, _after_objs)
_okn = _c2._writable(d2 / "not_exists.db")
check("D2-b 不可写时返回 False 且**记录原因**（不再被 except Exception 吞掉）",
      _okn is False and _c2._last_probe_error is not None,
      f"err={type(_c2._last_probe_error).__name__}: {_c2._last_probe_error}")

sys.path.insert(0, str(BASE / "scripts"))
import cleanup_wprobe_tables as cw  # noqa: E402
_d2b = d2 / "polluted.db"
_p = sqlite3.connect(str(_d2b))
_p.execute("CREATE TABLE keep(x)")
_p.execute("CREATE TABLE _wprobe (x INT)")
_p.commit()
_p.close()
check("D2-c 清理脚本只认精确白名单表名", cw.PROBE_TABLES == ("_wprobe",), cw.PROBE_TABLES)
check("D2-c 清理脚本能发现残留探针表", cw._probe_present(_d2b) == ["_wprobe"], cw._probe_present(_d2b))
check("D2-c 清理脚本能读到行数（0 行才允许删）", cw._row_count(_d2b, "_wprobe") == 0)
check("D2-c 清理脚本不会误删普通表（白名单外不列出）",
      "keep" not in cw._probe_present(_d2b))
check("D2-c cleanup_wprobe_tables 源码中不含无条件 DROP（只在 --apply 分支内）",
      "if not args.apply" in Path(cw.__file__).read_text(encoding="utf-8"))

print("\n" + "=" * 78)
print("D3 —— 连接句柄泄漏 + 读路径开读写连接")
print("=" * 78)
d3 = tmpdir("d3")
db3 = d3 / "c3.db"
_c3 = DailyCache(db_path=db3)
_leaked = None
with _c3._closing(db3, readonly=True) as _con:
    _leaked = _con
    check("D3-a 作用域内连接可用", _con.execute("SELECT 1").fetchone()[0] == 1)
try:
    _leaked.execute("SELECT 1").fetchone()
    check("D3-a 作用域结束后连接**已关闭**（再 execute 应抛 ProgrammingError）", False,
          "仍可执行 ⇒ 未关闭")
except sqlite3.ProgrammingError as e:
    check("D3-a 作用域结束后连接已关闭（ProgrammingError）", True, str(e)[:40])

gc.disable()
_n0 = sum(1 for o in gc.get_objects() if isinstance(o, sqlite3.Connection))
try:
    for _ in range(20):
        DailyCache(db_path=db3)
except Exception as e:                                    # noqa: BLE001
    check("D3-b 反复构造 DailyCache 不抛错", False, repr(e))
_n1 = sum(1 for o in gc.get_objects() if isinstance(o, sqlite3.Connection))
gc.enable()
# 修复前实测：每构造 1 次留下 2 个存活连接（20 次 → +40）
check("D3-b 构造 20 次不泄漏连接（修复前 +40）", _n1 - _n0 == 0, f"delta={_n1 - _n0}")

_con_ro = _c3._open(db3, readonly=True)
try:
    _con_ro.execute("CREATE TABLE nope(x)")
    check("D3-c 读路径连接拒绝写入（mode=ro）", False, "居然写成功了")
except sqlite3.OperationalError as e:
    check("D3-c 读路径连接拒绝写入（attempt to write a readonly database）",
          "readonly" in str(e).lower(), str(e)[:60])
finally:
    _con_ro.close()

print("\n" + "=" * 78)
print("D4 —— health_check 增量库 glob 漏掉规范名 bars_incr.db")
print("=" * 78)
d4 = tmpdir("d4")
(d4 / "bars_incr.db").write_bytes(b"x")
(d4 / "bars_incr_20260101_000000.db").write_bytes(b"x")
other = tmpdir("d4b")
(other / "bars.db").write_bytes(b"x")
_r4 = health_check.count_inc_dbs(d4)
_r4b = health_check.count_inc_dbs(other)
check("D4-a 规范名 bars_incr.db 被计入（修复前 glob 恒 0）", _r4["n_inc_db"] == 2, _r4)
check("D4-a 清单含两个真实文件名", set(_r4["inc_dbs"]) ==
      {"bars_incr.db", "bars_incr_20260101_000000.db"}, _r4["inc_dbs"])
check("D4-b 无增量库时如实报 0（不误报）", _r4b["n_inc_db"] == 0, _r4b)

print("\n" + "=" * 78)
print("D5 —— moneyflow 双源比率差 100×")
print("=" * 78)
check("D5-a percent → fraction（4.53 → 0.0453）", abs(dc.ratio_to_fraction(4.53, "percent") - 0.0453) < 1e-12)
check("D5-a fraction 原样（-0.1755）", dc.ratio_to_fraction(-0.1755) == -0.1755)
check("D5-a None 原样（不造数）", dc.ratio_to_fraction(None, "percent") is None)
try:
    dc.ratio_to_fraction(1.0, "ppm")
    check("D5-a 未知口径必须抛错（不许猜默认值）", False)
except ValueError:
    check("D5-a 未知口径必须抛错（不许猜默认值）", True)
check("D5-a 契约登记两张表口径",
      dc.ratio_unit_of("moneyflow.db::moneyflow_daily", "main_ratio") == "fraction"
      and dc.ratio_unit_of("moneyflow_board.db::mf_stock_daily", "net_ratio") == "percent")
try:
    dc.ratio_unit_of("a.db::b", "x")
    check("D5-a 未登记列必须抛错", False)
except KeyError:
    check("D5-a 未登记列必须抛错", True)

import data.build_moneyflow as bmf  # noqa: E402
import data.sync_astock_data as sad  # noqa: E402
check("D5-b build_moneyflow.RATIO_UNIT 与契约一致",
      bmf.RATIO_UNIT == dc.ratio_unit_of("moneyflow_board.db::mf_stock_daily", "net_ratio"),
      bmf.RATIO_UNIT)
check("D5-b sync_astock_data.MAIN_RATIO_UNIT 与契约一致",
      sad.MAIN_RATIO_UNIT == dc.ratio_unit_of("moneyflow.db::moneyflow_daily", "main_ratio"),
      sad.MAIN_RATIO_UNIT)
check("D5-c 东财分支把百分数换算成声明口径（4.53 → 0.0453）",
      abs(sad._ratio_em(4.53) - 0.0453) < 1e-12, sad._ratio_em(4.53))
check("D5-c 东财分支缺值仍为 None", sad._ratio_em(None) is None)
check("D5-c 两表口径确实不同（100× 关系的来源）",
      dc.ratio_to_fraction(1.0, dc.ratio_unit_of("moneyflow_board.db::mf_stock_daily", "net_ratio"))
      != dc.ratio_to_fraction(1.0, dc.ratio_unit_of("moneyflow.db::moneyflow_daily", "main_ratio")))

print("\n" + "=" * 78)
print("D6/D10 —— 复权恒等式分档 + 两处过期描述")
print("=" * 78)
check("D6-a adjust=none 恒等式成立", dc.amount_identity_holds("none") is True)
check("D6-a adjust=qfq/hfq 不成立", dc.amount_identity_holds("qfq") is False
      and dc.amount_identity_holds("hfq") is False)
try:
    dc.amount_identity_holds("adjusted")
    check("D6-a 未知 adjust 必须抛错", False)
except ValueError:
    check("D6-a 未知 adjust 必须抛错", True)
try:
    dc.assert_unit_combination("qfq")
    check("D6-a 取数守卫拦截 adjust=qfq 混算 close×volume", False)
except ValueError as e:
    check("D6-a 取数守卫拦截 adjust=qfq 混算 close×volume", "复权" in str(e), str(e)[:40])
check("D6-a adjust=none 放行", dc.assert_unit_combination("none") is None)
_dbar = dc.CURATED["bars.db::daily_bar"]
check("D6-b 契约按 adjust 分档", set(_dbar.get("caliber_by_adjust", {})) == {"none", "qfq", "hfq"})
check("D6-b 恒等式不再对全部面板声明成立",
      "adjust-dependent" in str(_dbar["unit_contract"].get("close"))
      and "raw" in str(_dbar["unit_contract"].get("amount")))
_note_cal = dc.CURATED["sector.db::trading_calendar"]["note"]
check("D10-a trading_calendar 描述已更新（13,070 行 / UNIQUE 索引）",
      "13,070" in _note_cal and "ux_trading_calendar_date" in _note_cal, _note_cal[:80])
_note_inc = dc.CURATED["finance_ext.db::income"]["note"]
check("D10-b income 描述已更新（实测重复组 = 0，旧的“无 PK ⇒ 已有 3 行重复”明确标为过期）",
      "重复组 = **0**" in _note_inc and "已过期" in _note_inc, _note_inc[:90])

print("\n" + "=" * 78)
print("D7 —— audit_data_assets 无超时 COUNT(*) + 无条件写盘")
print("=" * 78)
d7 = tmpdir("d7")
db7 = d7 / "small.db"
_c7 = sqlite3.connect(str(db7))
_c7.execute("CREATE TABLE t (date TEXT, v INT)")
_c7.executemany("INSERT INTO t VALUES (?,?)", [("2026-09-30", i) for i in range(20)])
_c7.commit()
_orig_max = audit.EXACT_MAX_ROWS
audit.EXACT_MAX_ROWS = 10                                  # 逼它走"大表"分支（合成库即可）
_info = audit.bounded_row_count(_c7, "t", ["date", "v"], 2.0)
audit.EXACT_MAX_ROWS = _orig_max
check("D7-a 大表走 MAX(rowid) 上界（不做无边 COUNT(*)）",
      _info["row_count_method"] == "max_rowid_upper_bound" and _info["rows"] is None
      and _info["rows_upper_bound"] == 20, _info)
check("D7-a 给出最新一日计数（有 WHERE，可被预算中断）",
      _info["rows_latest_day"] == 20 and _info["latest_day"] == "2026-09-30", _info)
_info_small = audit.bounded_row_count(_c7, "t", ["date", "v"], 2.0)
check("D7-a 小表才做精确 COUNT(*)", _info_small["row_count_method"] == "exact"
      and _info_small["rows"] == 20, _info_small)
_c7.close()

_rep = tmpdir("d7rep")
_orig_rep = audit.REPORT
audit.REPORT = _rep
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    _rc = audit.main(["--dbs", "definitely_missing.db"])
_n_written = list(_rep.iterdir())
check("D7-b 默认 dry-run：退出 0 且**不写任何文件**", _rc == 0 and not _n_written, _n_written)
check("D7-b dry-run 明确提示未写盘", "dry-run" in _buf.getvalue().lower(), _buf.getvalue()[-80:])
_buf2 = io.StringIO()
with contextlib.redirect_stdout(_buf2):
    _rc2 = audit.main(["--write", "--dbs", "definitely_missing.db"])
_n_written2 = sorted(p.name for p in _rep.iterdir())
audit.REPORT = _orig_rep
check("D7-b --write 才落盘（json+md）", _rc2 == 0 and len(_n_written2) == 2, _n_written2)

print("\n" + "=" * 78)
print("D8 —— holder_num period 取错列 / 无自然键")
print("=" * 78)
check("D8-a 契约登记报告期回退链", dc.PERIOD_SOURCE_CHAIN.get("holder_num") == ("m_timetag", "endDate"),
      dc.PERIOD_SOURCE_CHAIN.get("holder_num"))
check("D8-a 契约登记 sha1 行键列",
      dc.ROW_KEY_COLUMNS.get("holder_num") == ("code", "endDate", "m_timetag"),
      dc.ROW_KEY_COLUMNS.get("holder_num"))
# 合成"上游真实形态"：m_timetag 版 191,467 行 / endDate 版 5,550 行 / 两列同时非空 = 0
import pandas as pd  # noqa: E402
n_m, n_e = 60, 20                                          # 缩小比例，结构同构
_codes = [f"{i:06d}.SZ" for i in range(5)]
_rows = []
for j, c in enumerate(_codes):
    for k in range(n_m // len(_codes)):
        _rows.append({"code": c, "m_timetag": f"20{10 + k:02d}0331", "endDate": None})
    for k in range(n_e // len(_codes)):
        _rows.append({"code": c, "m_timetag": None, "endDate": f"20{30 + k:02d}0630"})
_df8 = pd.DataFrame(_rows)
_per_old = pd.to_datetime(_df8["endDate"].astype(str), format="%Y%m%d", errors="coerce")
check(f"D8-b 复现原 bug：只取 endDate ⇒ {int(_per_old.isna().sum())}/{len(_df8)} 行报告期为空",
      int(_per_old.isna().sum()) == n_m, f"{int(_per_old.isna().sum())}/{len(_df8)}")
_per_new = dc.period_from_chain(_df8, ("m_timetag", "endDate"))
check("D8-a 回退链取到的报告期 **0 行为空**",
      int(pd.isna(_per_new).sum()) == 0,
      f"null={int(pd.isna(_per_new).sum())}")
_keys = [dc.row_key_of(r.code, r.endDate, r.m_timetag) for r in _df8.itertuples()]
check("D8-a sha1 row_key 无重复（(code,endDate,m_timetag) 唯一）",
      len(set(_keys)) == len(_keys), f"{len(set(_keys))}/{len(_keys)}")
_keys_bad = [dc.row_key_of(r.code, "", r.m_timetag) for r in _df8.itertuples()]
check("D8-a 若漏掉 endDate 列则出现重复（证明必须三列参与）",
      len(set(_keys_bad)) < len(_keys_bad))
_src8 = (BASE / "data" / "migration" / "m04_finance.py").read_text(encoding="utf-8")
check("D8-c writer 使用契约的回退链（不再单列 endDate）",
      "PERIOD_SOURCE_CHAIN.get(tbl" in _src8 and "period_from_chain(df, pchain)" in _src8)
check("D8-c writer 写 sha1 row_key", "df['row_key'] = [row_key_of(" in _src8)
check("D8-c writer 建表带 PRIMARY KEY(row_key)（可空列不进 PK）",
      "PRIMARY KEY (" in _src8 and "_pk = f', PRIMARY KEY" in _src8)
check("D8-c writer 有 period 空值闸门（失败如实失败）",
      "拒绝落库" in _src8 and "报告期(period)为空" in _src8)

_fx = CACHE / "finance_ext.db"
if _fx.exists():
    try:
        _f = connect_ro(_fx, timeout=30)
        _tot, _nul = _f.execute("SELECT COUNT(*), SUM(period IS NULL) FROM holder_num").fetchone()
        _dup = _f.execute("SELECT COUNT(*) FROM (SELECT code,endDate,m_timetag FROM holder_num "
                          "GROUP BY 1,2,3 HAVING COUNT(*)>1)").fetchone()[0]
        _f.close()
        check("D8-d【生产只读核对】holder_num 现状 = **已回填**形态（2026-10-04 F 组已回填 191,467 行，"
              "故此处断言新形态：period 已无 NULL）",
              # ★R658：原来钉的是 `_tot == 197017`，而这张表**每期披露都在长**
              #   （实测 2026-11-26 = 202,436 行）⇒ 数据一长就红，是"把会变的值写死进断言"的假红。
              #   保留真正的语义判据（已回填 ⇒ period 无 NULL）+ 行数**下界**。
              _tot >= 197017 and _nul == 0, f"rows={_tot} periodNULL={_nul}")
        check("D8-d【生产只读核对】真行标识 (code,endDate,m_timetag) 无重复",
              _dup == 0, f"dup={_dup}")
    except Exception as e:                                # noqa: BLE001
        check("D8-d 生产核对可执行", False, repr(e))
else:
    print("  [SKIP] D8-d 生产 finance_ext.db 不存在")

print("\n" + "=" * 78)
print("D9 —— 冗余索引自检（只出清单，不 DROP）")
print("=" * 78)
d9 = tmpdir("d9")
db9 = d9 / "idx.db"
_c9 = sqlite3.connect(str(db9))
_c9.executescript("""
CREATE TABLE t1 (a TEXT, b TEXT, c TEXT, PRIMARY KEY (a, b, c));
CREATE INDEX idx_t1_a ON t1 (a);                 -- 严格前缀冗余
CREATE INDEX idx_t1_ab ON t1 (a, b);             -- 严格前缀冗余 + 与 idx_t1_ab2 完全相同
CREATE INDEX idx_t1_ab2 ON t1 (a, b);            -- 列完全相同
""")
_c9.commit()
_found = ensure_indexes.analyze_indexes(_c9, "tmp/idx.db")
_c9.close()
_kinds = {f["kind"] for f in _found}
_names = {f["redundant_index"] for f in _found}
check("D9-a 检测到「列完全相同」", "exact_duplicate" in _kinds, _kinds)
check("D9-a 检测到「严格前缀冗余」", "prefix_redundant" in _kinds, _kinds)
check("D9-a 短前缀索引被列出", {"idx_t1_a", "idx_t1_ab", "idx_t1_ab2"} & _names == _names, _names)
check("D9-a 普通索引标记为可删", all(f["droppable"] for f in _found), _found)
_src9 = Path(ensure_indexes.__file__).read_text(encoding="utf-8")
check("D9-b 自检脚本**不会**执行 DROP INDEX",
      not re.search(r'execute\(\s*f?["\']DROP', _src9),
      "未发现 execute(DROP ...)" if not re.search(r'execute\(\s*f?["\']DROP', _src9)
      else "源码里出现 execute(DROP ...)")
# ★R377（本轮实测红）：原判据是**字面串** `_connect_ro(BARS)` + `if args.apply else _connect_ro(BARS)`，
#   而实现早已把辅助函数从 `_connect_ro` 改名为导入的 `connect_ro`，后来又改成**显式 if/else** ——
#   ⇒ 该断言自改名起就红（典型的「对着重构前的代码做字符串挂钩」）。改为**形态鲁棒**三条等价形态：
_ro_shapes = (
    "if args.apply else _connect_ro(BARS)",   # 旧：三元 + 私有辅助函数
    "if args.apply else connect_ro(BARS)",    # 中：三元 + 导入函数
) 
_ro_ok = (any(x in _src9 for x in _ro_shapes)
          or ("if args.apply:" in _src9 and "connect_ro(BARS)" in _src9))  # 新：显式 if/else
check("D9-b 演练（不加 --apply）用只读连接", _ro_ok,
      "演练分支取只读连接（三元式或显式 if/else 均可）") 

print("\n" + "=" * 78)
if fails:
    print(f"结果：{len(fails)} 项失败")
    for f in fails:
        print("  ✗ " + f)
    sys.exit(1)
print("结果：全部通过")
sys.exit(0)
