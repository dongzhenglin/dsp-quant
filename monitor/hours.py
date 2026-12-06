# -*- coding: utf-8 -*-
"""monitor/hours.py — 交易日与交易时段判定（★2026-10-03 新增）

为什么单独放一个小模块：
  本仓已有的时段判定只有 `deck/live_api.py::_market_open_now()`（私有函数，且 import 该模块会连带
  拉起 pandas/sqlite 等重依赖）。盘中监控守护节点每 1~3 分钟唤醒一次，**不该为了问一句"现在开市吗"
  去 import 一个 238 KB 的模块**。故此处提供轻量、可单测的公共判定，并显式记录与 live_api 的关系。

与 live_api 的口径一致性（重要）：
  · 时段窗沿用同一实测值：`09:15-11:35 / 12:55-15:05`（含 09:15 集合竞价起点、收盘后 5 分钟缓冲）。
  · 差异：本模块**额外查交易日历**（`sector.db::trading_calendar`）判"今天是不是交易日"，
    节假日不再依赖"快照本身来自最近交易日"这种事后解释（live_api 的注释里明确承认它不判节假日）。

★2026-10-04 E 组：交易日判定的**兜底口径已换**（旧口径是缺陷）
  · 旧 `:78`：离线日历查不到 → `return d.weekday() < 5, "weekday_fallback"` —— **只认周内、不认节假日**。
    实测后果：2026-10-01（周四）/10-02（周五）被判成交易日 ⇒
    `data/incremental_daily_astock.py::write_guard` 放行，把国庆假期的腾讯快照写成
    10-01/10-02 的"收盘 bar"（永久假分区，AGENTS 数据边界第 7 条）。
  · 现口径（唯一实现在 `data/trade_calendar.py`）：离线日历命中 → 用它；
    未命中且**官方排定表**（深交所 `trade_calendar`，实测 2026-01-01~2026-12-31）覆盖 → 用它；
    都判不了 → **`(None, 'unknown')` 如实声明"不知道"**，绝不用「周内」冒充交易日。

交易日历口径（引用，勿猜）：
  `data/cache/sector.db::trading_calendar`，列 `(date TEXT 'YYYYMMDD', is_trading_day INTEGER)`，
  已补至 1990-12-19（见 `docs/数据补全作业_2026-10-02.md`）；★只到最近收盘日（2026-09-30），
  之后的日期由官方排定表回答，见 `data/trade_calendar.py` 模块 docstring。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

#: 中国标准时间（A 股无夏令时；不用本机时区，避免机器时区设错导致整轮监控错位）
CST = timezone(timedelta(hours=8))

#: 交易时段（HHMM 整数比较）；与 deck/live_api.py:3967-3975 同口径
SEG_AM = (915, 1135)
SEG_PM = (1255, 1505)
AUCTION = (915, 925)          # 集合竞价撮合段
CALL_AUCTION_OPEN = 925       # 开盘价确定


def now_cst() -> datetime:
    """当前中国标准时间（naive 语义但带 tzinfo，便于格式化）。"""
    return datetime.now(CST)


def _calendar_db() -> Path:
    """交易日历所在库（与 data/cache.py 同优先级的简化版：只认仓库内 cache 目录）。"""
    import os
    env = os.environ.get("LWQUANT_CACHE_DIR")
    if env:
        p = Path(env) / "sector.db"
        if p.exists():
            return p
    return BASE / "data" / "cache" / "sector.db"


def _trade_calendar():
    """惰性取公共判定模块 `data/trade_calendar.py`（★为什么惰性：本模块被 3 分钟一轮的守护导入，
    不能把重依赖拉进 import 期；且直接 `python monitor/hours.py` 时脚本目录不在 `sys.path`，
    惰性 + 补 path 才两种跑法都稳）。"""
    import sys
    if str(BASE) not in sys.path:
        sys.path.insert(0, str(BASE))
    from data import trade_calendar as _tc
    return _tc


def is_trading_day(d: date | str = None) -> tuple:
    """(是否交易日, 依据) —— 依据 ∈ {'local_calendar', 'official_schedule', 'unknown'}。

    ★返回类型向后兼容：仍是二元组，只是第一元是 `bool | None`（`None` = 判不了）。
      逐调用点已确认（`grep -rn "is_trading_day" DSHQuant/`）：
        · `session_state()`（本文件）：`if not td:` → `None` 同样落到 `closed`
          （不确定就不当开市看，方向与旧代码的保守一致）；新增 `calendar_unknown` 标记；
        · `monitor/plan_monitor.py:106` / `monitor/api.py:94`：`bool(...)` ⇒ `None` 等价 `False`；
        · `data/incremental_daily_astock.py::write_guard`：**显式区分** ——
          `None` → `refuse`（拒绝写，退出码 2），`False` → `skip`（合法 no-op，退出码 0）。
          「宁可不清也不写错」：写错分区是永久假数据，不确定就必须停。
      仅当公共模块**取不到**（import 失败）才返回 `(None,'unknown')`；非法日期仍按原样抛 ValueError。
    """
    if d is None:
        d = now_cst().date()
    try:
        tc = _trade_calendar()
    except Exception:                                                          # noqa: BLE001
        return None, "unknown"
    return tc.is_trading_day(d)


def session_state(now: datetime = None) -> dict:
    """当前处于哪个阶段。

    返回：
      {ts, hhmm, is_trading_day, calendar_ok, calendar_unknown, in_session, phase, basis}
      phase ∈ 'pre'(09:15 前) / 'auction'(09:15-09:25) / 'am' / 'noon' / 'pm' / 'closed'
      in_session = phase ∈ {auction, am, pm}（**集合竞价也算开市**：竞价异动就是这一段发生的）
    ★2026-10-04 E 组：`is_trading_day` 现在可能是 `None`（unknown）—— 此时 phase 落 `closed`、
      `calendar_ok=False`、`calendar_unknown=True`。`next_open_hint` 是**旧文档残留**（实现里没有这个键），
      本次就地删掉，避免下一个人照着写。
    """
    n = now or now_cst()
    if n.tzinfo is None:
        n = n.replace(tzinfo=CST)
    hhmm = n.hour * 100 + n.minute
    td, basis = is_trading_day(n.date())
    if not td:
        phase = "closed"
    elif hhmm < SEG_AM[0]:
        phase = "pre"
    elif AUCTION[0] <= hhmm < AUCTION[1]:
        phase = "auction"
    elif SEG_AM[0] <= hhmm <= SEG_AM[1]:
        phase = "am"
    elif SEG_AM[1] < hhmm < SEG_PM[0]:
        phase = "noon"
    elif SEG_PM[0] <= hhmm <= SEG_PM[1]:
        phase = "pm"
    else:
        phase = "closed"
    return {"ts": n.strftime("%Y-%m-%d %H:%M:%S"), "hhmm": hhmm,
            "is_trading_day": td, "calendar_ok": basis == "local_calendar",
            # ★E 组新增：`unknown`（离线日历无该日 + 官方排定表未覆盖）与"确认休市"必须可区分
            #   —— 前者是"我们不知道"，后者是"确实是休市日"。调用方（尤其守护）据此决定要不要
            #   用指数快照二次确认（plan_monitor.py:114-120 已有该路径，但它目前只在
            #   is_trading_day 为真时才走到；★建议 Lead 让它也覆盖 unknown 分支）。
            "calendar_unknown": basis == "unknown",
            "in_session": phase in ("auction", "am", "pm"), "phase": phase,
            "basis": basis}


def in_session(now: datetime = None) -> bool:
    return session_state(now)["in_session"]


if __name__ == "__main__":
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    st = session_state()
    print(f"现在(CST): {st['ts']}  阶段: {st['phase']}  开市中: {st['in_session']}")
    print(f"交易日: {st['is_trading_day']}  依据: {st['basis']}"
          f"（local_calendar=离线日历 / official_schedule=官方排定表 / unknown=判不了）")
    # ★2026-10-04 E 组：探针换成国庆档（旧 weekday_fallback 会把 10-01/10-02 判成交易日）
    for probe in ("2026-10-01", "2026-10-02", "2026-10-07", "2026-10-08", "2026-10-09",
                  "2027-01-04"):
        td, basis = is_trading_day(probe)
        print(f"  {probe}: 交易日={td}  依据={basis}")
