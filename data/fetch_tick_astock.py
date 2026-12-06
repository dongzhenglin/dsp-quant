# -*- coding: utf-8 -*-
"""data/fetch_tick_astock.py — 逐笔（分笔）日更收集器 ★2026-10-01（修 五.2）

背景：`data/cache/tick.db` 里的逐笔是 quant_data 迁移的**单日快照**（仅 2026-07-20，
5,529 只 / 2,236 万行 / 3.4 GB），之后没有任何逐日更新通道 —— 多源都没有长历史 tick。
本脚本补上「往后累积」的那一半：每日收盘后拉**最近一个交易日**的分笔，追加进同一张表。

数据源：a-stock-data skill §1.4 `tencent_ticks(code)`（腾讯分笔，约 3 秒一笔，零鉴权、不封 IP）。
        只有最近一个交易日，**不含北交所**；历史 tick 无法回补（源不提供）。

口径对齐（与迁移表一致，见 tick.db::_units）：
    volume/amount        = **当日累计**（股 / 元）—— 由每笔增量累加而来
    volume_delta/amount_delta = 每笔增量
    价格字段             = 元；open/high/low/last_close 由当日分笔推算（last_close=首笔价-首笔涨跌）
    本脚本不写 side（主动买卖）：迁移表没有该列，为不改动既有 schema 而丢弃；
    同理 pvolume/open_int/last_settlement/settlement/stock_status/transaction_num 写 **NULL**
    （★2026-10-04 B5 修复：上游腾讯分笔不提供这些字段 ⇒ 必须 NULL；原写 0.0/0 属造数，
     与同批的 open_int/transaction_num=NULL 自相矛盾，且 0 与"上游真的给了 0"不可区分）。

容量与保留（实测口径）：
    约 4,000 笔/只/交易日、~150 B/行 → ≈0.6 MB/只/日。默认 universe 20 只 ≈ 12 MB/日 ≈ 4.4 GB/年。
    `max_mb_per_day` 是硬闸：单次写入预估超限即拒绝并在日志里说明（宁可不写也不无声爆盘）。

配置（config/params.yaml → data.tick_collect，缺省见 DEFAULT_CONFIG，缺失不崩溃）：
    enabled 总开关；db 目标库；universe 标的清单（带市场后缀，如 600519.SH）；
    max_mb_per_day 单日写入上限（MB）

用法：
    python data/fetch_tick_astock.py --status        # 只看现有覆盖，不取数
    python data/fetch_tick_astock.py                 # 按配置拉最近交易日的分笔
    python data/fetch_tick_astock.py --dry-run       # 只取数不落盘（★零副作用：不建库/不建表/不改 schema）
    python data/fetch_tick_astock.py --codes 600519.SH,000001.SZ

退出码：0 = 成功（含"部分成功"与"上游当天没数据"）；2 = 未预期；3 = 磁盘余量不足；
        4 = **全部代码取数失败（0 只入库）**
        ★2026-10-14 R345：必须把 4 与 0 分开 —— 2026-10-13/14 实测本脚本 10 只全部
        `[FAIL] ModuleNotFoundError: No module named 'datasource_fallback'`（根因见
        data/astock_skill.py::_ensure_skill_importable），却因为收尾无条件 `return 0`，
        台账/计划任务/页面全都记成"成功"，取数链坏了整整一夜没人发现。
        `[EMPTY]`（上游按规矩没有数据，属边界 73）与 `[STOP]`（磁盘闸）**不**算失败。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  库路径统一走 data.cache 规范解析器
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

DEFAULT_CONFIG = {
    "enabled": True,
    "db": "tick.db",
    # 默认只收一个「关注集」：全市场逐日逐笔约 3.4 GB/日，磁盘与耗时都不可持续
    "universe": ["600519.SH", "000001.SZ", "300750.SZ", "601318.SH", "000858.SZ",
                 "002594.SZ", "688981.SH", "600036.SH", "601899.SH", "000333.SZ"],
    "max_mb_per_day": 200.0,
}

COLS = ["code", "trade_time", "last_price", "open", "high", "low", "last_close",
        "volume", "amount", "volume_delta", "amount_delta", "pvolume", "stock_status",
        "open_int", "last_settlement", "settlement", "transaction_num", "source"]


def load_config() -> dict:
    """Read data.tick_collect from params.yaml; fall back to defaults on any error."""
    config = dict(DEFAULT_CONFIG)
    try:
        import yaml

        params = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        section = (params.get("data") or {}).get("tick_collect") or {}
        for key, value in section.items():
            if value is not None:
                config[key] = value
    except Exception as exc:                       # 缺配置不崩溃
        print(f"[warn] 读取 params.yaml 失败，用缺省配置: {str(exc)[:80]}")
    return config


def to_ths_code(code: str) -> str:
    """sh600519 / 600519 / 600519.SH → 600519.SH（迁移表用的带后缀写法）。"""
    c = str(code).strip().upper()
    if "." in c:
        num, suf = c.split(".", 1)
        if suf in ("SH", "SZ", "BJ"):
            return f"{num}.{suf}"
    if c.startswith(("SH", "SZ", "BJ")):
        return f"{c[2:]}.{c[:2]}"
    if c.startswith(("92", "4", "8")):
        return f"{c}.BJ"               # ★R797：92x 北交所必须先判，否则被 9→沪吞掉
    if c.startswith(("6", "9", "5")):
        return f"{c}.SH"
    return f"{c}.SZ"


def ensure_schema(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS tick (code TEXT, trade_time TEXT, last_price REAL,
        open REAL, high REAL, low REAL, last_close REAL, volume REAL, amount REAL,
        volume_delta REAL, amount_delta REAL, pvolume REAL, stock_status INTEGER, open_int REAL,
        last_settlement REAL, settlement REAL, transaction_num REAL, source TEXT)""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_tick ON tick(code, trade_time)")
    con.commit()


def status(config: dict) -> int:
    db = CACHE_DIR / config.get("db", DEFAULT_CONFIG["db"])
    if not db.is_file():
        print(f"库不存在: {db}")
        return 2
    con = connect_ro(db.as_posix())
    rows = con.execute("select count(*) from tick").fetchone()[0]
    codes = con.execute("select count(distinct code) from tick").fetchone()[0]
    lo, hi = con.execute("select min(trade_time), max(trade_time) from tick").fetchone()
    days = [r[0] for r in con.execute("select distinct substr(trade_time,1,10) d from tick order by d")]
    src = [r[0] for r in con.execute("select source, count(*) from tick group by source")]
    con.close()
    print(f"库   : {db}（{db.stat().st_size/1024**3:.2f} GB）")
    print(f"规模 : {rows:,} 行 / {codes:,} 只")
    print(f"区间 : {lo} ~ {hi}")
    print(f"天数 : {len(days)} 天 {days[:5]}{' ...' if len(days) > 5 else ''}")
    print(f"来源 : {src}")
    return 0


def fetch_one(sk, code: str) -> "object":
    """a-stock-data §1.4；返回带 date/time/price/change/volume/amount 的 DataFrame。"""
    return sk.tencent_ticks(code)


def build_rows(code_out: str, df, day: str) -> list:
    """把分笔转成迁移表口径的行（累计量 + 每笔增量）。"""
    rows = []
    vol_cum = amt_cum = 0.0
    first_price = float(df["price"].iloc[0])
    first_change = float(df["change"].iloc[0]) if "change" in df.columns else 0.0
    last_close = round(first_price - first_change, 4)
    open_px = first_price
    high = low = first_price
    for r in df.itertuples(index=False):
        px = float(r.price)
        v_share = float(r.volume) * 100.0                 # 手 → 股
        a_yuan = float(r.amount)                          # 元
        vol_cum += v_share
        amt_cum += a_yuan
        high = max(high, px)
        low = min(low, px)
        # ★★2026-10-04 B5 修复（MEDIUM·AGENTS 数据边界第 5 条「禁止 fillna(0)」）★
        #   原文（旧 :147）尾段写死：`0.0, 0, None, 0.0, 0.0, None`
        #     ⇒ pvolume=0.0 / stock_status=0 / last_settlement=0.0 / settlement=0.0。
        #   为什么是造数：这 5 个字段**腾讯分笔上游根本不提供**（`fetch_one()` = `sk.tencent_ticks(code)`，
        #     返回列只有 date/time/price/change/volume/amount，见 `build_rows` 用到的字段），
        #     而同一批"上游未提供"的字段里 open_int / transaction_num 写的是 NULL。
        #     0.0 在数值列里**与"上游真的给了 0"不可区分** —— tick.db 是 quant_data 迁移来的表
        #     （单日 2,236 万行快照），同列在期货/历史口径下可能有真实值，本脚本的 0 会与它们
        #     混成一条序列；任何 `AVG/SUM/NULL 率` 统计都会把"缺失"算成"零值"、把缺失率做成 0%。
        #     stock_status=0 更糟：把"未知状态"表达成某个具体枚举值（0 的含义要查 tick.db::_units 才知道）。
        #   修法：一律 NULL（SQLite 该列可空；DDL 见 `ensure_schema`，未声明 NOT NULL，无需改列定义）。
        rows.append((code_out, f"{day} {r.time}", px, open_px, high, low, last_close,
                     vol_cum, amt_cum, v_share, a_yuan,
                     None,   # pvolume        — 上游未给（腾讯分笔无此字段）⇒ NULL，不得填 0
                     None,   # stock_status   — 上游未给 ⇒ NULL（"未知"≠某个具体枚举值）
                     None,   # open_int       — 上游未给（本文件迁移表口径）⇒ NULL
                     None,   # last_settlement— 上游未给 ⇒ NULL
                     None,   # settlement     — 上游未给 ⇒ NULL
                     None,   # transaction_num— 上游未给 ⇒ NULL
                     "tencent_ticks"))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="逐笔（分笔）日更收集器")
    ap.add_argument("--status", action="store_true", help="只看覆盖，不取数")
    ap.add_argument("--codes", help="逗号分隔的标的（覆盖配置 universe）")
    ap.add_argument("--dry-run", action="store_true", help="只取数不落盘")
    args = ap.parse_args()

    config = load_config()
    if args.status:
        return status(config)

    if not config.get("enabled", True):
        print("data.tick_collect.enabled=false，跳过")
        return 0

    codes = [c.strip() for c in args.codes.split(",")] if args.codes else list(config["universe"])
    codes = [to_ths_code(c) for c in codes if c.strip()]
    if not codes:
        print("universe 为空，跳过")
        return 0

    from data import astock_skill as sk

    db = CACHE_DIR / config.get("db", DEFAULT_CONFIG["db"])
    # ★★2026-10-04 B5 修复（同项第 2 半：`--dry-run` 不得有 DDL/写入）★
    #   原文（旧 :176-178）无条件 `db.parent.mkdir(...)` + `sqlite3.connect` + `ensure_schema(con)`
    #   ⇒ "只取数不落盘"实际会**建库文件 + 建表 + 建索引 + commit**，即改动了**生产库 schema**
    #     （`tick.db` 3.6 GB / 2,241 万行，是 deck :8787 在读的活库）。dry-run 的语义是零副作用。
    #   现：dry-run 完全不碰库（不 mkdir、不 connect、不 DDL），写分支才建库/建表。
    con = None
    if not args.dry_run:
        db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db), timeout=60)
        ensure_schema(con)

    started = time.time()
    written = skipped = failed = 0
    failed_codes: list = []                              # ★R345：失败也要点名（供收尾结论与页面原因）
    first_error = ""                                     # ★R345：首个错误原文（结论行自带原因，不靠截断）
    total_rows = 0
    budget_mb = float(config.get("max_mb_per_day", DEFAULT_CONFIG["max_mb_per_day"]))
    if not args.dry_run:
        # 磁盘闸只在真写入时才有意义（dry-run 不落盘，且 dry-run 下 db.parent 可能都还没建）
        free_mb = shutil.disk_usage(str(db.parent)).free / 1024 ** 2
        if free_mb < 2048:
            print(f"磁盘余量不足（{free_mb:.0f} MB < 2048 MB），拒绝写入")
            con.close()
            return 3

    for code in codes:
        out_code = code
        try:
            df = fetch_one(sk, code)
        except Exception as exc:                        # noqa: BLE001
            print(f"  [FAIL] {code:12s} {type(exc).__name__}: {str(exc)[:80]}")
            failed += 1
            failed_codes.append(code)
            if not first_error:
                first_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            continue
        if df is None or len(df) == 0:
            print(f"  [EMPTY] {code:12s}")
            skipped += 1
            continue
        day = str(df["date"].iloc[0])
        rows = build_rows(out_code, df, day)
        est_mb = len(rows) * 150 / 1024 ** 2
        if (total_rows + len(rows)) * 150 / 1024 ** 2 > budget_mb:
            print(f"  [STOP] 单日写入预估超过 max_mb_per_day={budget_mb:.0f} MB，停止收数"
                  f"（已处理 {written} 只）")
            break
        if args.dry_run:
            print(f"  [DRY]  {code:12s} {day} {len(rows):6d} 笔 ≈ {est_mb:.1f} MB")
            total_rows += len(rows)
            continue
        con.execute("DELETE FROM tick WHERE code=? AND substr(trade_time,1,10)=?", (out_code, day))
        con.executemany(f"INSERT INTO tick ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})", rows)
        con.commit()
        print(f"  [OK]   {code:12s} {day} {len(rows):6d} 笔 ≈ {est_mb:.1f} MB")
        written += 1
        total_rows += len(rows)

    if con is not None:
        con.close()
    print(f"\n完成：写入 {written} 只 / 跳过 {skipped} / 失败 {failed}，"
          f"共 {total_rows:,} 行，用时 {time.time() - started:.1f}s")
    print(f"库：{db}" + ("（★dry-run：未建库/未改 schema/未写入）" if args.dry_run else ""))
    # ★2026-11-17：把「覆盖范围」写进结论，避免把"只有关注集"误读成"全市场都在这里"。
    print("覆盖范围：本次 %d 只（%s）；全市场逐笔约 3.4 GB/日，设计上只收关注集"
          % (len(codes), "--codes 指定" if args.codes else "params.yaml → data.tick_collect.universe"))
    if failed_codes:
        print("失败代码：" + ",".join(failed_codes[:20]) + ("…" if len(failed_codes) > 20 else ""))
    # ★2026-10-14 R345：结果码语义 —— 「一只都没写进去、而且有代码失败」不是成功。
    #   判据只用两件事（有产出 / 有失败）：
    #     · 全部失败且 0 只入库 ⇒ rc=4（取数链故障，不是边界 73 的「上游按规矩没数据」）
    #     · 部分成功（written>0）⇒ 仍 rc=0，由控制台 last_result.degraded 显示「成功（部分失败）」
    #     · `[EMPTY]`/`[STOP]` 不计失败 ⇒ 不受影响；dry-run 不判（它本来就不写）
    if not args.dry_run and written == 0 and failed > 0:
        print(f"结论：{failed} 只全部取数失败（0 只入库）—— 这是取数链故障，不是「上游没有数据」；"
              f"首个错误：{first_error}")
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
