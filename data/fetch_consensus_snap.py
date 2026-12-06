# -*- coding: utf-8 -*-
"""data/fetch_consensus_snap.py — 一致预期月度快照积累（2026-08-14 基本面研究员 P0 需求）

数据源：akshare `stock_profit_forecast_em`（免费，东方财富卖方盈利预测快照，~2800 只）
用途：按月积累一致预期快照（研报数/买入/增持/中性/减持/卖出 + 2025-2028 预测 EPS），
      积累 12+ 月后供「一致预期修正」（评级上调 + EPS 上修）因子回测。

入库：data/cache/consensus_snap.db 表 consensus_snap
      (snap_date PK, code, 研报数, 买入, 增持, 中性, 减持, 卖出, eps_y2025, eps_y2026, ...)
幂等：同 snap_date 已存在则跳过（月度任务，每天跑也只在当月末入库一次可改参数）。
用法：python data/fetch_consensus_snap.py [--date 20260814] [--force]

★snap_date 口径（2026-10-04 B2 修复）：不传 `--date` → **最近已收盘交易日**
  （`sector.db::trading_calendar`，复用 `data/cnequity_source.py:latest_closed_trade_date()`），
  **不是系统日期**；日历取不到即 return 1（不兜底）。显式 `--date` 会先校验该日是交易日，
  非交易日**拒绝落库**（修复前库内已留下 20260912 周六 / 20261004 周日 两个假分区）。
  ★2026-10-04 E 组：`_assert_trading_day` 的判据升级为 `data/trade_calendar.py`
    （离线日历 → 深交所官方排定表 → unknown），`unknown` 也**拒绝落库**。
"""
import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
DB = CACHE_DIR / "consensus_snap.db"
# akshare stock_profit_forecast_em 返回列（东方财富口径，按列名前缀取）
KEEP_PREFIX = ("代码", "名称", "最新评级", "目标均价", "预测年报每股收益")

# ★2026-10-04 B2：本脚本原入口是裸 `main()` —— **return 1/2 完全不影响进程退出码**（永远 0）。
#   「非交易日拒绝落库」如果退出码仍是 0，"失败必须如实失败"就没落地（runner 会记成功）。
#   这里用模块级标记把"拒绝"传到入口，`sys.exit(main())` 后由 main 末尾转成非 0 退出码。
_REJECTED = {"flag": False}


def _assert_trading_day(day: str) -> bool:
    """`day`(**YYYYMMDD**) 是否**确实是**交易日 —— ★2026-10-04 E 组：判据改走
    `data/trade_calendar.py::is_trading_day`（离线 `sector.db::trading_calendar` →
    深交所**官方排定表** → `unknown`），不再只查离线日历。

    ★与 `data/fetch_index_valuation.py::_assert_trading_day` 同一判据来源（同一个公共模块），
      两处只保留"取判据 + 拒绝落库"的 20 行外壳（各自的退出码/打印风格是既有约定）。
      `unknown`（离线日历无该日 + 官方排定表未覆盖/不可达）→ **False（拒绝落库）**：
      快照域 snap_date 写错 = 永久假分区（AGENTS 数据边界第 7 条），证不出就不写。
    """
    try:
        from data.trade_calendar import is_trading_day as _itd
    except Exception as e:                                                      # noqa: BLE001
        print(f"[失败] 交易日判定模块不可用（{type(e).__name__}: {str(e)[:80]}）"
              f"→ 无法证明 {day} 是交易日，拒绝落库")
        return False
    try:
        td, basis = _itd(day)
    except Exception as e:                                                      # noqa: BLE001
        print(f"[失败] 交易日判定异常（{type(e).__name__}: {str(e)[:80]}）"
              f"→ 无法证明 {day} 是交易日，拒绝落库")
        return False
    if td is None:
        print(f"[失败] {day} 无法判定是否交易日（依据 {basis}：离线日历无该日 + 官方排定表"
              f"未覆盖/不可达）→ 拒绝落库：证不出是交易日就不写（宁可不清也不写错）")
        return False
    if not td:
        print(f"[失败] {day} 不是交易日（依据 {basis}）→ 拒绝落库："
              f"快照域 snap_date 写错 = 永久假数据（AGENTS 数据边界第 7 条）")
        return False
    return True


def main():
    ap = argparse.ArgumentParser()
    # ★2026-10-04 B2 修复（HIGH·数据边界 7）：原 `default=datetime.now().strftime("%Y%m%d")`
    #   把**系统日期**当 snap_date ⇒ 库内已留下 20260912（周六）与 20261004（周日，审计当天）
    #   两个非交易日分区、共 4,847 行（Lead 复核 findings_lead2.md V2）。
    #   consensus_snap 是"按日快照 + 同日先删后插、无历史回补"的结构 ⇒ 写错日即永久假分区。
    #   现默认改为"最近已收盘交易日"（下一步推导），--date 仍可显式覆盖但必须先证明是交易日。
    ap.add_argument("--date", default="", help="快照日期 YYYYMMDD（默认取最近已收盘交易日；"
                                               "显式覆盖会校验该日确实是交易日）")
    ap.add_argument("--force", action="store_true", help="同日期强制覆盖")
    args = ap.parse_args()

    if not args.date:
        # 复用同仓**已有**的"最近已收盘交易日"实现（读 sector.db::trading_calendar，
        # 读不到返回 None 而**不是**回退系统日期）；`fetch_block_trade.py:244` 等已在用。
        try:
            sys.path.insert(0, str(BASE))
            from data.cnequity_source import latest_closed_trade_date as _lctd
            _d = _lctd()
        except Exception as e:                                                  # noqa: BLE001
            print(f"[失败] 交易日历入口不可用（{type(e).__name__}: {str(e)[:80]}）→ 拒绝用系统日期兜底")
            return 1
        if not _d:
            print("[失败] 交易日历取不到（sector.db::trading_calendar）→ 拒绝用系统日期兜底；"
                  "如需强写请显式 --date YYYYMMDD（快照域写错日 = 永久假数据）")
            return 1
        args.date = str(_d).replace("-", "")[:8]
        print(f"[as_of] 最近已收盘交易日 = {args.date}"
              f"（★不用系统日期 {datetime.now().strftime('%Y%m%d')}：休市日/节假日会写错分区）")
    else:
        args.date = str(args.date).replace("-", "")[:8]
        print(f"[警告] --date 显式覆盖 = {args.date}（非从交易日历推导；按同仓 fetch_hot_rank 口径自证）")
        if not _assert_trading_day(args.date):
            # ★不 return 1：见文件头 `_REJECTED` 注释（裸 main() 时 return 值不成为退出码）。
            #   置标记 → 直接结束 main（**绝不碰库/网络**）→ 入口按标记给非 0 退出码。
            _REJECTED["flag"] = True
            return 0

    con = sqlite3.connect(str(DB))
    cur = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='consensus_snap'")
    if cur.fetchone()[0] == 0:
        con.execute("""CREATE TABLE consensus_snap (
            snap_date TEXT, code TEXT, name TEXT,
            n_report INTEGER, n_buy INTEGER, n_add INTEGER, n_neutral INTEGER, n_reduce INTEGER, n_sell INTEGER,
            eps_y2025 REAL, eps_y2026 REAL, eps_y2027 REAL, eps_y2028 REAL,
            PRIMARY KEY (snap_date, code))""")
        con.commit()

    exists = con.execute("SELECT COUNT(*) FROM consensus_snap WHERE snap_date=?", (args.date,)).fetchone()[0]
    if exists and not args.force:
        print(f"[consensus] {args.date} 快照已存在（{exists} 行）→ 跳过（--force 覆盖）")
        con.close()
        return

    print(f"[consensus] 拉取 {args.date} 一致预期快照（akshare stock_profit_forecast_em）...")
    df = ak_stock_profit_forecast()

    # 列名映射（akshare 实际列名：机构投资评级(近六个月)-买入 / 2025预测每股收益）
    def col(name, *keys):
        for k in keys:
            if k in df.columns:
                return r.get(k)
        return None
    rows = []
    for _, r in df.iterrows():
        code = str(r.get("代码", "")).zfill(6)
        if not code or code == "000000":
            continue
        rows.append((args.date, code, str(r.get("名称", "")),
                     _int(col("研报数", "研报数")),
                     _int(col("买入", "机构投资评级(近六个月)-买入", "买入")),
                     _int(col("增持", "机构投资评级(近六个月)-增持", "增持")),
                     _int(col("中性", "机构投资评级(近六个月)-中性", "中性")),
                     _int(col("减持", "机构投资评级(近六个月)-减持", "减持")),
                     _int(col("卖出", "机构投资评级(近六个月)-卖出", "卖出")),
                     _num(col("e25", "2025预测每股收益", "预测年报每股收益-2025")),
                     _num(col("e26", "2026预测每股收益", "预测年报每股收益-2026")),
                     _num(col("e27", "2027预测每股收益", "预测年报每股收益-2027")),
                     _num(col("e28", "2028预测每股收益", "预测年报每股收益-2028"))))
    if args.force:
        con.execute("DELETE FROM consensus_snap WHERE snap_date=?", (args.date,))
    con.executemany("INSERT OR REPLACE INTO consensus_snap VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM consensus_snap WHERE snap_date=?", (args.date,)).fetchone()[0]
    con.close()
    print(f"[consensus] ✅ {args.date} 入库 {len(rows)} 行（累计表内 {n} 行该日）→ {DB}")


def ak_stock_profit_forecast():
    """akshare 接口（symbol='' 默认全部，列名动态，容错：缺列填空）"""
    import akshare as ak
    df = ak.stock_profit_forecast_em()   # symbol='' = 全部（勿传"全部"，会返回空）
    for col in ("代码", "名称"):
        if col not in df.columns:
            df[col] = ""
    for col in df.columns:
        if col not in ("代码", "名称"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _num(v):
    try:
        f = float(v)
        return None if f != f else f
    except Exception:
        return None


def _int(v):
    n = _num(v)
    return int(n) if n is not None else None


if __name__ == "__main__":
    # ★2026-10-04 B2：必须 `sys.exit(main())` —— 裸 `main()` 会让 return 值变成"丢弃的返回值"，
    #   进程退出码恒为 0（修复前就是这个形态）。拒绝非交易日时用 2（区别于 1=取数/写入失败）。
    _rc = main()
    sys.exit(2 if _REJECTED["flag"] else _rc)
