# -*- coding: utf-8 -*-
"""validation/test_immutable_guard_a.py — G-a 组 immutable=1 治理回归测试（task-7）

对应审计 `_verify/audit_reports/fixes_D.md` §D1（BLOCKER：`immutable=1` 静默漏读未 checkpoint 的 `-wal`）
与 task-7 的验收标准。**本文件在改造前必须失败**（当时各模块硬写 `?mode=ro&immutable=1`）。

覆盖（每个用例都注明"改造前会怎样失败"）：
  Ga-0 受控实验：临时 WAL 库（主文件 1000 行 + `-wal` 里 500 行已提交、写连接保持打开）
       · 负对照：裸 `mode=ro&immutable=1` **静默只读到 1000 行**（证明本库确实是该故障形态）
       · `data.ro_connect.connect_ro` 读到 1500 行；守卫拒绝 immutable
  Ga-1..N 逐个改造点：把各模块的库路径指向同一个临时 WAL 库，调**真实读函数**，
       断言它们都能看到只在 `-wal` 里的那一行/那 500 行（改造前全部少读）
       · deck.live_api `_trade_days()` / `_universe_codes()`
       · deck.deck_server `_stock_basic_index()`
       · deck.system_live `_probe_one()`
       · risk.take_profit_check `_latest_bars()`、risk.stop_monitor `_ro()`、risk.pitch_review 入口
       · strategy.portfolio `_entry_price_of()` / `_name_of()` / `_load_latest_trade_date()`
       · strategy.ranking_v2 `load_close_panel()`、strategy.equal_weight_timing `load_mv_map*()`
       · strategy.base_pool 入口、backtest.bt_runner `_q()`、backtest.backtest_script1 `_q()`、
         backtest.backtest_all_factors `load()`
  Ga-S 静态守卫：改造过的 13 个文件里**不再有** `mode=ro&immutable=1` 代码字面量
  Ga-B 不过度拒绝：非 WAL、无 `-wal` 的库仍允许 immutable（临时库 + 真实 `data/cache/bars_incr.db`）

**安全**（本机是 LIVE 生产系统，deck 在 :8787，库总量 47 GB）：
  · 测试库一律 `tempfile.mkdtemp()` 合成，**不对生产库跑任何 DDL/DML**（只 stat/读文件头）；
  · 写连接只存在于临时目录，测试结束随临时目录丢弃；
  · 不跑任何下载器/流水线。

复跑：
  D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 validation\\test_immutable_guard_a.py
"""
import contextlib
import ast
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                   # noqa: BLE001
        pass

from data.ro_connect import connect_ro, immutable_allowed, ro_modes   # noqa: E402

fails = []
_WRITERS = []          # 保持打开的写连接（-wal 不 checkpoint）
_TMPDIRS = []


def check(name, cond, detail=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + str(detail)) if detail else ""))
    if not cond:
        fails.append(name)


def tmpdir(tag):
    d = Path(tempfile.mkdtemp(prefix=f"dshq_ga_{tag}_"))
    _TMPDIRS.append(d)
    return d


# ══════════════════════════════════════════════════════════════════
# 受控实验库：主文件 1000 行 + -wal 500 行（写连接保持打开）
# ══════════════════════════════════════════════════════════════════
_DAILY_COLS = ("code TEXT, date TEXT, adjust TEXT, open REAL, high REAL, low REAL, "
               "close REAL, volume REAL, amount REAL, turn REAL, is_st INTEGER")


def build_wal_db(path: Path, *, daily: bool = False, basic: bool = False, mv: bool = False):
    """造「表 + 1000 行已进主文件、另 500 行只在未 checkpoint 的 -wal 里」的库。

    ★为什么必须两阶段（照 validation/test_db_framework_fixes.py::build_two_phase_wal 的口径）：
      一次性把表和 1500 行都只写进 WAL，immutable 会**报错**（no such table）⇒ 反而测不出
      "静默少读"这一真实故障形态。这里先 checkpoint 再写，immutable 不报错、只返回 1000 行。
    返回保持打开的写连接（close 会把 -wal checkpoint 掉）。
    """
    w = sqlite3.connect(str(path))
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    if daily:
        w.execute(f"CREATE TABLE daily_bar ({_DAILY_COLS})")
    if basic:
        w.execute("CREATE TABLE stock_basic (code TEXT, name TEXT, industry TEXT, status TEXT)")
    if mv:
        w.execute("CREATE TABLE hist_mv (month TEXT, code TEXT, circ_mv REAL)")
    # ① 主文件：1000 行（历史日/历史月）
    w.executemany("INSERT INTO t VALUES (?,?)", [(i, f"m{i}") for i in range(1, 1001)])
    if daily:
        w.executemany("INSERT INTO daily_bar VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      [("T000001", "2025-01-01", "qfq", 1.0, 1.0, 1.0, 10.0, 100.0, 1000.0, 1.0, 0)] * 1000)
    if basic:
        w.executemany("INSERT INTO stock_basic VALUES (?,?,?,?)",
                      [(f"S{i:06d}", f"主板{i}", "行业", "1") for i in range(1, 1001)])
    if mv:
        w.executemany("INSERT INTO hist_mv VALUES (?,?,?)",
                      [("2026-08", f"M{i:06d}", 100.0 + i) for i in range(1, 1001)])
    w.commit()
    w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    # ② -wal：500 行已提交、未 checkpoint（最新日/最新月只在这里）
    w.executemany("INSERT INTO t VALUES (?,?)", [(i, f"w{i}") for i in range(1001, 1501)])
    if daily:
        w.executemany("INSERT INTO daily_bar VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      [("T000001", "2026-09-30", "qfq", 2.0, 2.0, 2.0, 20.0, 200.0, 2000.0, 2.0, 0)] * 500)
    if basic:
        w.executemany("INSERT INTO stock_basic VALUES (?,?,?,?)",
                      [(f"S{i:06d}", f"WAL名{i}", "行业", "1") for i in range(1001, 1501)])
    if mv:
        w.executemany("INSERT INTO hist_mv VALUES (?,?,?)",
                      [("2026-09", f"M{i:06d}", 200.0 + i) for i in range(1001, 1501)])
    w.commit()
    _WRITERS.append(w)
    return w


@contextlib.contextmanager
def cache_dir(path: Path):
    """把 data.cache.CACHE_DIR 临时指向测试目录（模块内 `from data.cache import CACHE_DIR` 在调用时取属性）。"""
    import data.cache as _dc
    old = _dc.CACHE_DIR
    _dc.CACHE_DIR = path
    try:
        yield path
    finally:
        _dc.CACHE_DIR = old


print("=" * 78)
print("Ga-0 —— 受控实验：immutable 静默漏读未 checkpoint 的 -wal（临时库）")
print("=" * 78)
d0 = tmpdir("exp")
db0 = d0 / "wal_exp.db"
build_wal_db(db0, daily=True, basic=True, mv=True)
_wal_b = (d0 / "wal_exp.db-wal").stat().st_size
print(f"  [前置] journal_mode=WAL，主文件含表+1000 行，-wal={_wal_b} B（另 500 行已提交、未 checkpoint）")

_c = sqlite3.connect(f"file:{db0.as_posix()}?mode=ro&immutable=1", uri=True, timeout=5)
_n_imm = _c.execute("SELECT COUNT(*) FROM t").fetchone()[0]
_c.close()
check("Ga-0 负对照：裸 immutable=1 **静默**只读到 1000 行（不报错 ⇒ 本库是该故障形态）",
      _n_imm == 1000, f"immutable={_n_imm}")
_ok, _why = immutable_allowed(db0)
check("Ga-0 守卫拒绝 immutable（-wal 非空 + 文件头=WAL）", _ok is False, _why)
check("Ga-0 回退链只剩 mode=ro", ro_modes(db0)[0] == ["mode=ro"])
_c = connect_ro(db0, timeout=5)
_n = _c.execute("SELECT COUNT(*) FROM t").fetchone()[0]
_c.close()
check("Ga-0 connect_ro 读到全部 1500 行", _n == 1500, f"count={_n}")

print()
print("=" * 78)
print("Ga-B —— 只读副本仍允许 immutable（能力没丢）")
print("=" * 78)
inc_tmp = d0 / "bars_incr.db"
_w = sqlite3.connect(str(inc_tmp))
_w.execute(f"CREATE TABLE daily_bar ({_DAILY_COLS})")
_w.executemany("INSERT INTO daily_bar VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               [("T000001", "2025-01-01", "qfq", 1.0, 1.0, 1.0, 10.0, 100.0, 1000.0, 1.0, 0)] * 1000)
_w.commit()
_w.close()                                    # 关闭 → 无 -wal；journal_mode=delete（非 WAL）
_ok2, _why2 = immutable_allowed(inc_tmp)
check("Ga-B 临时非 WAL 库（无 -wal）允许 immutable", _ok2 is True, _why2)
check("Ga-B 其回退链仍含 immutable", "mode=ro&immutable=1" in ro_modes(inc_tmp)[0])
_c = connect_ro(inc_tmp, timeout=5)
_n_inc = _c.execute("SELECT COUNT(*) FROM daily_bar").fetchone()[0]
_c.close()
check("Ga-B connect_ro 在该非 WAL 库读到 1000 行", _n_inc == 1000, f"count={_n_inc}")
_real_inc = BASE / "data" / "cache" / "bars_incr.db"
if _real_inc.exists():
    _ok3, _why3 = immutable_allowed(_real_inc)
    check("Ga-B【生产只读核对】真实 data/cache/bars_incr.db 仍允许 immutable", _ok3 is True, _why3)
else:
    print("  [SKIP] 真实 data/cache/bars_incr.db 不存在（不阻断；临时库用例已覆盖）")

print()
print("=" * 78)
print("Ga-1 —— deck/live_api.py：_trade_days() / _universe_codes()")
print("=" * 78)
import deck.live_api as la                                                    # noqa: E402
d1 = tmpdir("live_api")
db1 = d1 / "bars.db"
build_wal_db(db1, daily=True)
build_wal_db(d1 / "stock_basic.db", basic=True)      # _universe_codes 首选名表
la._trade_days_cache.update({"ts": 0.0, "ver": None, "days": None})
with cache_dir(d1):
    _days = la._trade_days()
check("Ga-1 _trade_days() 含只在 -wal 里的最新交易日 2026-09-30（旧实现漏这一天）",
      "2026-09-30" in _days, f"days={_days}")
la._cache_dirs = lambda: [d1]                 # 只让 _universe_codes 看测试目录
_codes = la._universe_codes()
check("Ga-1 _universe_codes() 读到 1500 只（旧实现只 1000）", len(_codes) == 1500, f"n={len(_codes)}")
check("Ga-1 _bars_version() 用主库+增量库 mtime（不回归）", la._bars_version() > 0)

print()
print("=" * 78)
print("Ga-2 —— deck/deck_server.py：_stock_basic_index()")
print("=" * 78)
import deck.deck_server as ds                                                  # noqa: E402
d2 = tmpdir("deck_server")
db2 = d2 / "stock_basic.db"
build_wal_db(db2, basic=True)
ds._SB_CACHE.update({"ts": 0.0, "rows": []})
with cache_dir(d2):
    _rows = ds._stock_basic_index()
check("Ga-2 _stock_basic_index() 读到 1500 只（旧实现静默只 1000）", len(_rows) == 1500, f"n={len(_rows)}")

print()
print("=" * 78)
print("Ga-3 —— deck/system_live.py：_probe_one()")
print("=" * 78)
import deck.system_live as sl                                                 # noqa: E402
d3 = tmpdir("system_live")
d3sub = d3 / "sub"
d3sub.mkdir()
build_wal_db(d3sub / "bars.db")
_old_base = sl.BASE
sl.BASE = d3
try:
    _probe = sl._probe_one("bars", "sub/bars.db")
finally:
    sl.BASE = _old_base
check("Ga-3 _probe_one 在线且 MAX(rowid)=1500（旧实现只探到 1000）",
      _probe["bars"].get("online") is True and _probe["bars"].get("rows") == 1500, str(_probe["bars"]))

print()
print("=" * 78)
print("Ga-4 —— risk/take_profit_check.py、stop_monitor.py、pitch_review.py")
print("=" * 78)
import risk.take_profit_check as tp                                           # noqa: E402
import risk.stop_monitor as sm                                                # noqa: E402
import risk.pitch_review as pr                                                # noqa: E402
d4 = tmpdir("risk")
db4 = d4 / "bars.db"
build_wal_db(db4, daily=True)
_old_bars = tp.BARS_DB
tp.BARS_DB = db4
try:
    _df = tp._latest_bars("T000001", n=120)
finally:
    tp.BARS_DB = _old_bars
check("Ga-4 take_profit_check._latest_bars 最后一根是 -wal 里的 2026-09-30（旧实现停在 2025-01-01）",
      len(_df) > 0 and str(_df["date"].iloc[-1]) == "2026-09-30",
      f"rows={len(_df)} last={None if not len(_df) else _df['date'].iloc[-1]}")
_c = sm._ro(str(db4))
check("Ga-4 stop_monitor._ro 读到 1500 行", _c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1500)
_c.close()
_c = pr._connect_ro(db4, timeout=5)
check("Ga-4 pitch_review 入口 _connect_ro 读到 1500 行", _c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1500)
_c.close()

print()
print("=" * 78)
print("Ga-5 —— strategy/portfolio.py：买入价 / 名称 / 最新交易日")
print("=" * 78)
import strategy.portfolio as pf                                               # noqa: E402
d5 = tmpdir("portfolio")
db5 = d5 / "bars.db"
db5b = d5 / "stock_basic.db"
build_wal_db(db5, daily=True)
build_wal_db(db5b, basic=True)
_old_cache = pf._CACHE_DIR
pf._CACHE_DIR = d5
try:
    with cache_dir(d5):
        _px = pf._entry_price_of("T000001", "2026-09-30")
        _nm = pf._name_of("S001500")
        _ltd = pf._load_latest_trade_date()
finally:
    pf._CACHE_DIR = _old_cache
check("Ga-5 _entry_price_of 取到只在 -wal 里的当日收盘价 20.0（旧实现返回 None）",
      _px == 20.0, f"price={_px}")
check("Ga-5 _name_of 取到只在 -wal 里的名称 WAL名1500（旧实现返回 None）", _nm == "WAL名1500", f"name={_nm}")
check("Ga-5 _load_latest_trade_date()=2026-09-30（旧实现 2025-01-01）", _ltd == "2026-09-30", f"date={_ltd}")

print()
print("=" * 78)
print("Ga-6 —— strategy/ranking_v2.py / equal_weight_timing.py / base_pool.py")
print("=" * 78)
import strategy.ranking_v2 as rk                                              # noqa: E402
import strategy.equal_weight_timing as ew                                     # noqa: E402
import strategy.base_pool as bp                                               # noqa: E402
d6 = tmpdir("strategy")
db6 = d6 / "bars.db"
db6mv = d6 / "hist_mv.db"
build_wal_db(db6, daily=True)
build_wal_db(db6mv, mv=True)
_old_rk = rk.BARS_DB
rk.BARS_DB = db6
try:
    _p, _v, _h, _l = rk.load_close_panel(days=10)
finally:
    rk.BARS_DB = _old_rk
check("Ga-6 ranking_v2.load_close_panel 面板含 -wal 里的 2026-09-30（旧实现只到 2025-01-01）",
      "2026-09-30" in [str(x) for x in _p.index], f"index={[str(x) for x in _p.index][:4]}")
ew._MV_MAP = None
with cache_dir(d6):
    _mv_all = ew.load_mv_map()
check("Ga-6 equal_weight_timing.load_mv_map() 用 -wal 里的最新月 2026-09 → 500 个 code"
      "（旧实现 MAX(month)=2026-08 → 1000 个 M000001..M001000）",
      len(_mv_all) == 500 and "M001500" in _mv_all, f"n={len(_mv_all)}")
ew._MV_MAP = None
with cache_dir(d6):
    _mv_pit = ew.load_mv_map_asof("2026-10")
check("Ga-6 load_mv_map_asof() 用到只在 -wal 里的最新月 2026-09（旧实现回退 2026-08）",
      len(_mv_pit) == 500, f"n={len(_mv_pit)}")
_c = bp._connect_ro(db6mv, timeout=5)
check("Ga-6 base_pool 入口 _connect_ro 读到 1500 行", _c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1500)
_c.close()

print()
print("=" * 78)
print("Ga-7 —— backtest/：bt_runner._q / backtest_script1._q / backtest_all_factors.load")
print("=" * 78)
import backtest.bt_runner as btr                                              # noqa: E402
import backtest.backtest_script1 as bs1                                       # noqa: E402
import backtest.backtest_all_factors as baf                                   # noqa: E402
d7 = tmpdir("backtest")
db7 = d7 / "bars.db"
db7mv = d7 / "hist_mv.db"
build_wal_db(db7, daily=True)
# hist_mv 与被测 daily 的 code/月必须对得上，才能证明"合并后仍是 1500 行"
_w7 = sqlite3.connect(str(db7mv))
_w7.execute("PRAGMA journal_mode=WAL")
_w7.execute("CREATE TABLE hist_mv (month TEXT, code TEXT, circ_mv REAL)")
_w7.execute("INSERT INTO hist_mv VALUES ('2025-01','T000001',100.0)")
_w7.commit()
_w7.execute("PRAGMA wal_checkpoint(TRUNCATE)")
_w7.execute("INSERT INTO hist_mv VALUES ('2026-09','T000001',200.0)")
_w7.commit()
_WRITERS.append(_w7)
check("Ga-7 bt_runner._q 读到 1500 行（旧实现 1000）",
      btr._q("SELECT COUNT(*) FROM t", db7)[0][0] == 1500)
check("Ga-7 backtest_script1._q 读到 1500 行（旧实现 1000）",
      bs1._q("SELECT COUNT(*) FROM t", db7)[0][0] == 1500)
_old_b, _old_m = baf.BARS, baf.MV
baf.BARS, baf.MV = str(db7), str(db7mv)
try:
    _bars = baf.load()
finally:
    baf.BARS, baf.MV = _old_b, _old_m
check("Ga-7 backtest_all_factors.load() 面板 1500 行（旧实现静默 1000）", len(_bars) == 1500, f"rows={len(_bars)}")

print()
print("=" * 78)
print("Ga-S —— 静态守卫：改造过的文件里不再有 immutable 代码字面量")
print("=" * 78)
_CHANGED = [
    "deck/live_api.py", "deck/deck_server.py", "deck/system_live.py",
    "risk/take_profit_check.py", "risk/stop_monitor.py", "risk/pitch_review.py",
    "strategy/portfolio.py", "strategy/ranking_v2.py", "strategy/equal_weight_timing.py",
    "strategy/base_pool.py",
    "backtest/bt_runner.py", "backtest/backtest_script1.py", "backtest/backtest_all_factors.py",
    # ★2026-10-06 新增（circ_mv_map → hist_mv.db 收敛）：流通市值唯一取数入口，
    #   `equal_weight_timing` 的 2 处 + `base_pool` 的 1 处 `_connect_ro(` 已收敛进本模块
    #   （base_pool 现在自身 0 处、经本模块取数）⇒ 必须一并纳入白名单，否则计数失真。
    "strategy/mv_source.py",
]
def _code_lines(path: Path):
    """返回 [(行号, 行文本)]，**剔除纯注释行与 docstring**（它们是"为什么不能用 immutable"的正确记录）。

    用 ast 定位 docstring 的行范围（不能用"去掉所有字符串"的粗暴做法——URI 字面量就在 f-string 里）。
    """
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines()
    doc_lines = set()
    try:
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.body and isinstance(node.body[0], ast.Expr) \
                        and isinstance(node.body[0].value, ast.Constant) \
                        and isinstance(node.body[0].value.value, str):
                    _b = node.body[0]
                    for _ln in range(_b.lineno, (getattr(_b, "end_lineno", _b.lineno) or _b.lineno) + 1):
                        doc_lines.add(_ln)
    except SyntaxError:
        pass
    out = []
    for _i, _ln in enumerate(lines, 1):
        if _i in doc_lines or _ln.strip().startswith("#"):
            continue
        out.append((_i, _ln))
    return out


_bad = []
for _rel in _CHANGED:
    for _i, _ln in _code_lines(BASE / _rel):
        if "immutable=1" in _ln and "connect_ro" not in _ln:
            _bad.append(f"{_rel}:{_i}")
check("Ga-S 13 个文件无 `?mode=ro&immutable=1` 代码字面量（注释/docstring 里的记录不算）",
      not _bad, str(_bad))
_n_hits = sum((BASE / _r).read_text(encoding="utf-8").count("_connect_ro(") for _r in _CHANGED)
# risk/stop_monitor.py 的 `_ro()` 用实名 `return connect_ro(db, timeout=3)`（不另起别名）
_n_hits += (BASE / "risk/stop_monitor.py").read_text(encoding="utf-8").count("return connect_ro(")
# ★2026-10-06 判据更新（circ_mv_map → hist_mv.db 收敛，父代理窄例外授权改这一处）：
#   原为纯魔数 `>= 38`（当时实测 40）。因 3 处 `_connect_ro(` 已收敛进统一入口
#   `strategy/mv_source.py`（equal_weight_timing ×2 / base_pool ×1 → mv_source ×1），
#   纯计数会随"搬家"失真 ⇒ 改为「**逐文件接入**（自身含 `_connect_ro(` **或**经 mv_source）
#   + 总数下限」：既能拦住"某文件又回去自写 immutable 连接"，也不会因再搬家而假 FAIL。
#   ★2026-10-06 接任回合补：下限由 `>= 38` 放宽到 `>= 37`（任务书原定的阈值）——
#   实测 14 文件合计正好 **38**（见 `_tmp/circmv2/probe_gas_count.py` 逐文件复算），
#   `>= 38` 是**零余量**：任何一处调用再被合法收敛进 `mv_source`（例如把 `ranking_v2` 的 4 处
#   合并）都会掉到 37 并**假 FAIL**。真正的语义护栏是下面的 `_entry_ok` 逐文件白名单
#   （它才拦得住"某文件回去自写 immutable"）；计数只作**粗下限**，故留 1 点余量。
def _entry_ok(_rel):
    _t = (BASE / _rel).read_text(encoding="utf-8")
    # `connect_ro(` 同时覆盖别名 `_connect_ro(` 与 risk/stop_monitor.py 的实名写法
    # `return connect_ro(db, timeout=3)`；`mv_source` 覆盖"经统一取数入口"的间接接入。
    return "connect_ro(" in _t or "mv_source" in _t
_offenders = [_r for _r in _CHANGED if not _entry_ok(_r)]
check(f"Ga-S {len(_CHANGED)} 个改造点全部接入统一只读入口（自身 `_connect_ro(` 或经 strategy/mv_source）"
      f"——实测 {_n_hits} 处调用（含 risk/stop_monitor 实名 connect_ro 1 处）",
      not _offenders and _n_hits >= 37, f"命中={_n_hits}, 未接入={_offenders or '无'}")

for _w in _WRITERS:
    try:
        _w.close()
    except Exception:                                   # noqa: BLE001
        pass

print()
print("=" * 78)
if fails:
    print(f"结果：**{len(fails)} 项失败**")
    for _f in fails:
        print("  - " + _f)
    sys.exit(1)
print("结果：全部通过   (exit=0)")
