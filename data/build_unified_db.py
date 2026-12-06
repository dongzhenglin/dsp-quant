"""data/build_unified_db.py — ★运行数据整合库（用户需求 #273 落地，2026-08-13）

data/cache/unified.db —— 统一查询入口 + 数据资产管理：
  1. asset_inventory  数据资产清单（审计快照：文件/库/表/大小/最新日）
  2. data_lineage     数据链路映射（db → 消费代码 → 更新频率）——防删错的关键
  3. factor_pitch_perf 因子归因业绩（从 factor_pitch_perf.db 迁移，统一查询）
  ★2026-08-14 Phase2 扩展（自有数据库蓝图 v1）：
  4. macro_series     宏观序列统一表（社融/国债利率/EPU——替代散落 macro.db/CSV）
  5. event_series     事件数据统一索引（龙虎榜/两融/社保/股东户数——跨库目录）
  6. minute_factors   分钟因子产物索引（intraday/kline5m parquet 元数据）
  7. dual_source      双源对照表（finance.db vs finance_ts.db 等，口径/最新日/健康）

用法：python data/build_unified_db.py   （幂等：重建全部表，保留 factor 数据并 upsert）
"""
import glob
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

CACHE = CACHE_DIR   # ★2026-09-17 路径锚定：原为 Path("data/cache")（依赖 CWD）
UNIFIED = CACHE / "unified.db"
OLD_FP = CACHE / "factor_pitch_perf.db"
REPORT = BASE / "report"


def _con(db):
    # ★2026-11-19：并发写锁 —— 日链的「统一查询库」步骤与其它任务（资金看板/unified 读取方）同时写时，
    #   原实现 `sqlite3.connect(str(db))` 默认 timeout=5s、无 busy_timeout ⇒
    #   `DELETE FROM data_lineage` 抛 `database is locked` 把整步判失败（11-18 22:13 实证）。
    #   现在：timeout=180 + PRAGMA busy_timeout=180000 + WAL（与其它库同口径）。
    con = sqlite3.connect(str(db), timeout=180)
    try:
        con.execute("PRAGMA busy_timeout=180000")
        con.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass
    return con


# ★2026-09-17 逐源失败**显式化**：原实现多处 `except Exception: pass` 把「某个数据源写入失败」
#   静默吞掉，主流程仍然打印 [OK] unified.db 建成 —— 等于**假装成功**。
#   现在：每次失败记录 (阶段, 源, 异常) 并在 stderr 打一条 [WARN]（含源与原因），
#   失败源总数由 main() 收尾汇总如实报告（不改变既有打印行）。
SRC_FAILURES: list = []


def _src_fail(stage: str, source: str, exc: BaseException) -> None:
    """记录并显式告警一次源级失败（不静默、不发明数据）。"""
    msg = f"{type(exc).__name__}: {str(exc)[:160]}"
    SRC_FAILURES.append((stage, source, msg))
    print(f"  [WARN] {stage} 源失败 | {source} | {msg}", file=sys.stderr, flush=True)


def source_failures() -> list:
    """本次进程内发生过的源级失败 [(stage, source, msg), ...]（供巡检/测试查询）。"""
    return list(SRC_FAILURES)


def build_inventory(con):
    """数据资产清单 —— ★2026-09-18 改为委托 data/build_asset_inventory.py

    为什么换：旧实现只扫 `data/cache/*` **顶层**（约 67 文件 / 14.3 GB），
    而真实数据面是 `data/**` 共 2.3 万文件 / 46 GB（含 lake / minute / 子目录）。
    且旧实现没有「源 / 冗余组 / 核心资产」三个维度，写的是 5 列固定结构。

    新实现（`data/build_asset_inventory.py`）：
      · 全 `data/**` 扫描
      · 从 `config/data_provenance.yaml` 注入 source / tier / updater / freq
      · 按**可替换性**给冗余组（rg_*）并标出权威成员
      · 表结构扩到 13 列（向后兼容：deck/live_api.py 按列名映射）

    ⚠ 旧实现在这里 `INSERT ... VALUES (?,?,?,?,?)` 固定 5 值，
      扩表后会因列数不符直接报错 —— 故必须改为委托，不能再保留旧插入逻辑。
    """
    import importlib
    if str(BASE) not in sys.path:          # 以脚本方式运行时仓库根不在 sys.path
        sys.path.insert(0, str(BASE))
    mod = importlib.import_module("data.build_asset_inventory")
    prov = mod.load_prov()
    rows = mod.scan(prov, budget_s=180.0)
    n = mod.write_table(rows)
    return n


def build_lineage(con):
    """扫描代码库 .db 引用 → 数据链路映射 —— ★2026-09-18 改为委托同一模块。

    旧实现全仓扫 `.db` 字符串，会把**迁移留档脚本**（data/migration/evidence*/）
    与**测试脚本**也算成"真实消费方"，污染血缘（"防删错的关键"被噪音淹没）。
    新实现统一排除：migration / evidence / __pycache__ / selftest 相关；
    并排除审计脚本自身。
    """
    import importlib
    if str(BASE) not in sys.path:
        sys.path.insert(0, str(BASE))
    mod = importlib.import_module("data.build_asset_inventory")
    return mod.build_lineage(con)


# ════════════════════════════════════════════════════════════
# ★2026-08-14 Phase2：基础数据整合层
# ════════════════════════════════════════════════════════════

def build_macro_series(con):
    """宏观序列统一表：从 macro.db 迁移（社融/国债利率），EPU 从 epu.db（若存在）
    ——替代散落多源，unified.db 成为宏观唯一查询入口。"""
    con.execute("""CREATE TABLE IF NOT EXISTS macro_series (
        series TEXT, period TEXT, value REAL,
        PRIMARY KEY (series, period))""")
    con.execute("DELETE FROM macro_series")
    n = 0
    for dbn, tbl, series_map in [
        # ★2026-09-18 修复：series_map 由 {series: 值列} 改为 {series: (期列, 值列)}。
        #   原实现只 SELECT 值列，然后写成 (series, row[0], row[0])——period 列被塞进数值，
        #   真实期次（201501 等）丢失，消费端按 period 排序/取数全错。
        ("macro.db", "social_finance", {"social_finance": ("month", "sf_increment")}),
        # bond_yield 的 y10/y2 由下方「按列展开」写入（原 {series:'bond_yield'} 是错的名字+错的口径）
        ("macro.db", "bond_yield", {}),
    ]:
        p = CACHE / dbn
        if not p.exists():
            continue
        try:
            src = connect_ro(p)
            for series, (pcol, col) in series_map.items():
                for prow, vrow in src.execute(f"SELECT {pcol}, {col} FROM {tbl}").fetchall():
                    if vrow is not None:
                        con.execute("INSERT OR REPLACE INTO macro_series VALUES (?,?,?)",
                                    (series, prow, vrow))
                        n += 1
            # bond_yield 存 y10+y2 两列 → 按列展开
            if tbl == "bond_yield":
                for r in src.execute("SELECT * FROM bond_yield").fetchall():
                    if r[1] is not None:
                        con.execute("INSERT OR REPLACE INTO macro_series VALUES (?,?,?)",
                                    ("y10", r[0], r[1]))
                        n += 1
                    if r[2] is not None:
                        con.execute("INSERT OR REPLACE INTO macro_series VALUES (?,?,?)",
                                    ("y2", r[0], r[2]))
                        n += 1
            src.close()
        except Exception as e:                # noqa: BLE001
            _src_fail("macro_series", f"{dbn}:{tbl}", e)
    return n


def build_event_series(con):
    """事件数据统一索引：盘点各事件库的最新日/行数（目录层，不拷贝数据）
    ——让"事件数据在哪、多新"一眼可见（跨 lhb/gdhs/shebao/rzrq/dzjy）。"""
    con.execute("""CREATE TABLE IF NOT EXISTS event_series (
        source TEXT PRIMARY KEY, rows INTEGER, max_date TEXT, updated TEXT)""")
    con.execute("DELETE FROM event_series")
    # ★R334：日期列候选表（按此顺序取第一个在该表真实存在的列）—— 同库不同表列名不统一
    _DATE_CANDS = ("date", "trade_date", "ann_date", "end_date", "report_date")
    checks = [
        ("lhb_full.db", "lhb_detail", "date"),
        ("gdhs_full.db", None, None),
        ("shebao.db", None, None),
        ("rzrq_full.db", None, None),
        ("stock_dividend.db", None, None),
    ]
    n = 0
    for dbn, tbl, date_col in checks:
        p = CACHE / dbn
        if not p.exists():
            continue
        try:
            src = connect_ro(p)
            tbs = [r[0] for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            total = 0
            mx = None
            for t in tbs[:3]:
                try:
                    cnt = src.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0]
                    total += cnt
                except Exception as e:        # noqa: BLE001
                    _src_fail("event_series.表行数", f"{dbn}:{t}", e)
                    continue
                # ★2026-10-09（R334）：日期列**不能写死** —— 同一库里的表列名并不一致
                #   （实测 lhb_full.db：lhb_detail.date，但 lhb_org_daily/lhb_dept_daily.trade_date；
                #    gdhs_full.db::gdhs.ann_date）⇒ 原实现逐表 `SELECT MAX(date)` 必抛
                #   OperationalError: no such column: date，被 _src_fail 记成「源级失败 2 个」，
                #   让日链摘要看起来有失败（实际只是列名口径不同）。现按表实际列自动挑；
                #   确无日期列的表如实打印 INFO（**不算失败**，也不静默写进 max_date）。
                _cands = ((date_col,) if date_col else ()) + _DATE_CANDS
                _cols = {r[1].lower() for r in src.execute(f"PRAGMA table_info([{t}])").fetchall()}
                _dc = next((c for c in _cands if c in _cols), None)
                if not _dc:
                    print(f"  [INFO] event_series 无日期列 | {dbn}:{t}"
                          f"（列={sorted(_cols)[:6]}…）", flush=True)
                    continue
                try:
                    _m = src.execute(f"SELECT MAX([{_dc}]) FROM [{t}]").fetchone()[0]
                    if _m is not None and (mx is None or str(_m) > str(mx)):
                        mx = _m
                except Exception as e:        # noqa: BLE001
                    _src_fail("event_series.最新日", f"{dbn}:{t}", e)
            con.execute("INSERT OR REPLACE INTO event_series VALUES (?,?,?,?)",
                        (dbn, total, mx, datetime.now().strftime("%Y-%m-%d")))
            n += 1
            src.close()
        except Exception as e:                # noqa: BLE001
            _src_fail("event_series", dbn, e)
    return n


def build_minute_factors(con):
    """分钟因子产物索引：intraday/kline5m parquet 元数据（大小/更新日）
    ——让分钟数据形态（zip 原始/parquet 因子/增量）一目了然。"""
    con.execute("""CREATE TABLE IF NOT EXISTS minute_factors (
        name TEXT PRIMARY KEY, size_bytes INTEGER, mtime TEXT, note TEXT)""")
    con.execute("DELETE FROM minute_factors")
    root = BASE / "data" / "minute"
    n = 0
    for f in root.glob("*.parquet"):
        try:
            con.execute("INSERT OR REPLACE INTO minute_factors VALUES (?,?,?,?)",
                        (f.name, f.stat().st_size,
                         datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d"),
                         "分钟因子产物"))
            n += 1
        except Exception as e:                # noqa: BLE001
            _src_fail("minute_factors", f.name, e)
    # 增量 parquet 统计
    ip = root / "incr_parquet"
    if ip.exists():
        try:
            fs = list(ip.glob("*.parquet"))
            total = sum(f.stat().st_size for f in fs)
            mx = max((datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d")
                      for f in fs), default="—")
            con.execute("INSERT OR REPLACE INTO minute_factors VALUES (?,?,?,?)",
                        ("incr_parquet/", total, mx, f"7z 增量 parquet {len(fs)} 个"))
            n += 1
        except Exception as e:                # noqa: BLE001
            _src_fail("minute_factors", "incr_parquet/", e)
    return n


def build_dual_source(con):
    """双源对照表：finance.db vs finance_ts.db（口径/最新日/行数）——双源统一决策依据"""
    con.execute("""CREATE TABLE IF NOT EXISTS dual_source (
        group_name TEXT, source TEXT, rows INTEGER, max_date TEXT, note TEXT,
        PRIMARY KEY (group_name, source))""")
    con.execute("DELETE FROM dual_source")
    n = 0
    for grp, dbn, tbl, date_col, note in [
        ("finance", "finance.db", "finance_report", "period", "baostock 单季（旧）"),
        ("finance", "finance_ts.db", "financials_ts", "ann_date", "Tushare 三表 PIT（新）"),
        ("quality", "finance_quality.db", "quality", None, "质量表（baostock/tushare 双源写入）"),
    ]:
        p = CACHE / dbn
        if not p.exists():
            continue
        try:
            src = connect_ro(p)
            cnt = src.execute(f"SELECT COUNT(*) FROM [{tbl}]").fetchone()[0]
            mx = None
            if date_col:
                try:
                    mx = src.execute(f"SELECT MAX({date_col}) FROM [{tbl}]").fetchone()[0]
                except Exception:
                    pass
            con.execute("INSERT OR REPLACE INTO dual_source VALUES (?,?,?,?,?)",
                        (grp, dbn, cnt, mx, note))
            n += 1
            src.close()
        except Exception as e:                # noqa: BLE001
            _src_fail("dual_source", dbn, e)
    return n


def main():
    SRC_FAILURES.clear()                      # 本次运行的失败清单（逐次运行独立报告）
    con = _con(UNIFIED)
    n_inv = build_inventory(con)
    n_line = build_lineage(con)
    # 迁移 factor 数据（factor_pitch_perf.db → unified.db）
    if OLD_FP.exists():
        old = connect_ro(OLD_FP)
        for tbl in ("factor_pitch", "factor_agg"):
            cols = [r[1] for r in old.execute(f"PRAGMA table_info({tbl})").fetchall()]
            con.execute(f"CREATE TABLE IF NOT EXISTS {tbl} ({', '.join(cols)})")
            con.execute(f"DELETE FROM {tbl}")
            for row in old.execute(f"SELECT * FROM {tbl}"):
                con.execute(f"INSERT INTO {tbl} VALUES ({','.join('?'*len(cols))})", row)
        old.close()
    # ★干净环境兜底：OLD_FP 缺失时上面整块不执行，unified.db 里也就没有 factor_pitch 表，
    #   原写法直接 OperationalError: no such table → 整个 build 崩溃（本机两库都在所以没暴露）
    try:
        n_fp = con.execute("SELECT COUNT(*) FROM factor_pitch").fetchone()[0]
    except sqlite3.OperationalError:
        n_fp = 0
    # ★2026-08-14 Phase2：基础整合层
    n_macro = build_macro_series(con)
    n_event = build_event_series(con)
    n_min = build_minute_factors(con)
    n_dual = build_dual_source(con)
    con.commit()
    con.close()
    print(f"[OK] unified.db 建成: {UNIFIED}")
    print(f"  asset_inventory {n_inv} 行 | data_lineage {n_line} 库 | factor_pitch {n_fp} 行")
    print(f"  ★Phase2: macro_series {n_macro} | event_series {n_event} | minute_factors {n_min} | dual_source {n_dual}")
    # ★2026-09-17 追加一行如实报告源级失败数（既有行格式不变；明细在 stderr 的 [WARN] 行）
    n_fail = len(SRC_FAILURES)
    detail = "; ".join(f"{st}/{s}" for st, s, _ in SRC_FAILURES[:5]) + ("…" if n_fail > 5 else "")
    print(f"  ★源级失败 {n_fail} 个" + (f"：{detail}（明细见 stderr [WARN]）" if n_fail else ""))


if __name__ == "__main__":
    main()
