# -*- coding: utf-8 -*-
"""
execution/features.py — 行情特征层（ATR / 均线 / 极值 / 突破点支撑）

职责：从 data/cache/bars.db 只读地算出止损规则需要的行情量。
不做判定、不下单——只提供数字。判定仍归 risk/stop_rules.py。

为什么单独一层：
  risk/stop_rules.py 需要 atr / ma_50 / pivot_price 等入参，但它自己不做 I/O。
  这些量此前无人提供，导致 ATR/均线/支撑三类规则实际上"永不触发"（静默失效）。
  本模块把这层补齐，并**显式区分"没有数据"与"数据算出来是 0"**。

设计要点：
- 一律返回 Optional：数据不足返回 None，由规则自行跳过（绝不返回 0 假装有值）
- 只读打开（mode=ro），绝不对行情库做任何写入
- 带显式陈旧度检查：用过期行情做止损判定会让该触发的没触发
- 普通 Python 实现（窗口很小），不引入 pandas 语义依赖
- 每次 sweep 内按 code 缓存，避免同一标的重复查库
"""
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import codes

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent


def _exec_cache_dir() -> Path:
    """缓存目录：优先 data/cache.py 的 CACHE_DIR（保留 LWQUANT_CACHE_DIR 演示模式覆盖），
    不可用时回退 <repo>/data/cache。
    ★2026-09-25：原硬编码 ROOT/"data"/"cache" 使演示模式下执行层读到仓库真实库
    （其余模块已跟随 CACHE_DIR）→ 统一口径。"""
    try:
        from data.cache import CACHE_DIR as _CD
        return Path(_CD)
    except Exception:
        return ROOT / "data" / "cache"


BARS_DB = _exec_cache_dir() / "bars.db"


def _f(v) -> Optional[float]:
    """安全转 float；None/非法返回 None。"""
    try:
        if v is None:
            return None
        x = float(v)
        if x != x:                       # NaN
            return None
        return x
    except (TypeError, ValueError):
        return None


def is_stale(date_str: Optional[str], max_days: int) -> bool:
    """行情日期是否超过最大陈旧度（自然日）。date 为 None 时不判定。"""
    if not date_str or not max_days or int(max_days) <= 0:
        return False
    try:
        d = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
    except ValueError:
        return False
    return (datetime.now() - d) > timedelta(days=int(max_days))


class Bar:
    """一根日线。"""
    __slots__ = ("date", "open", "high", "low", "close", "preclose", "volume", "is_st")

    def __init__(self, date, o, h, l, c, pc, vol, is_st):
        self.date = str(date) if date is not None else ""
        self.open = _f(o)
        self.high = _f(h)
        self.low = _f(l)
        self.close = _f(c)
        self.preclose = _f(pc)
        self.volume = _f(vol)
        self.is_st = is_st


class PriceHistory:
    """只读行情历史上游。线程安全（每次调用独立连接）。"""

    def __init__(self, db_path: Optional[str] = None, adjust: str = "none",
                 cache_ttl_sec: int = 300, max_staleness_days: int = 7,
                 fetch_limit: int = 260):
        self.db_path = str(db_path or BARS_DB)
        self.adjust = str(adjust or "none")
        self.cache_ttl = max(0, int(cache_ttl_sec))
        self.max_staleness_days = int(max_staleness_days or 0)
        self.fetch_limit = max(30, int(fetch_limit))
        self._cache: Dict[str, Tuple[float, List[Bar]]] = {}
        self.last_error: str = ""
        self.query_count = 0

    # ---------- 读取 ----------
    def _load(self, code: str) -> List[Bar]:
        """取最近 fetch_limit 根日线，按日期升序。失败返回空表并记录原因。"""
        try:
            key = codes.normalize(code)
        except codes.CodeFormatError as exc:
            self.last_error = "代码非法: %s (%s)" % (code, exc)
            return []

        now = time.time()
        hit = self._cache.get(key)
        if hit and (now - hit[0]) <= self.cache_ttl:
            return hit[1]

        if not Path(self.db_path).exists():
            self.last_error = "行情库不存在: %s" % self.db_path
            return []

        bars: List[Bar] = []
        try:
            con = sqlite3.connect("file:%s?mode=ro" % Path(self.db_path).as_posix(), uri=True)
            try:
                rows = con.execute(
                    "SELECT date, open, high, low, close, preclose, volume, is_st "
                    "FROM daily_bar WHERE code=? AND adjust=? "
                    "ORDER BY date DESC LIMIT ?",
                    (key, self.adjust, self.fetch_limit)).fetchall()
            finally:
                con.close()
            self.query_count += 1
            # 查询按日期倒序，这里反转为升序（技术指标按时间正序计算）
            for r in reversed(rows):
                bars.append(Bar(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]))
            if not bars:
                self.last_error = "%s 在 %s 口径下无行情（代码口径或标的缺失）" % (key, self.adjust)
            else:
                self.last_error = ""
        except Exception as exc:
            self.last_error = "读取行情失败 %s: %s" % (key, exc)
            logger.warning("读取 bars.db 失败 code=%s: %s", code, exc)
            return []

        self._cache[key] = (now, bars)
        return bars

    def clear_cache(self) -> None:
        self._cache.clear()

    # ---------- 基础量 ----------
    def last_bar(self, code: str) -> Optional[Bar]:
        bars = self._load(code)
        return bars[-1] if bars else None

    def last_close_with_date(self, code: str) -> Tuple[Optional[float], Optional[str]]:
        """最新收盘价与日期。取不到返回 (None, None)——**绝不返回 0**。"""
        b = self.last_bar(code)
        if b is None or b.close is None or b.close <= 0:
            return None, None
        return b.close, b.date

    def closes(self, code: str, n: int) -> List[float]:
        bars = self._load(code)
        out = [b.close for b in bars if b.close is not None]
        return out[-n:] if n > 0 else out

    def ma(self, code: str, window: int) -> Optional[float]:
        """简单移动均线（收盘价）。历史不足返回 None。"""
        window = int(window or 0)
        if window <= 0:
            return None
        vals = self.closes(code, window)
        if len(vals) < window:
            return None
        return sum(vals) / float(window)

    def ma_slope(self, code: str, window: int, lookback: int = 1) -> Optional[float]:
        """均线斜率 = (今均线 - lookback 日前均线) / lookback 日前均线。

        用于 MA60 走平/向上判据（type_stop_rules 的 ma60_gate）。
        """
        window = int(window or 0)
        lookback = max(1, int(lookback or 1))
        if window <= 0:
            return None
        need = window + lookback
        vals = self.closes(code, need)
        if len(vals) < need:
            return None
        recent = vals[-window:]
        older = vals[-(window + lookback):-lookback]
        ma_now = sum(recent) / float(window)
        ma_prev = sum(older) / float(window)
        if ma_prev == 0:
            return None
        return (ma_now - ma_prev) / abs(ma_prev)

    def tr_series(self, code: str, window: int) -> List[float]:
        """真实波幅序列 TR = max(H-L, |H-prevC|, |L-prevC|)，末 window 个。"""
        bars = self._load(code)
        trs: List[float] = []
        for i in range(1, len(bars)):
            b, p = bars[i], bars[i - 1]
            if b.high is None or b.low is None:
                continue
            prev_close = b.preclose if b.preclose is not None else p.close
            if prev_close is None:
                continue
            tr = max(b.high - b.low,
                     abs(b.high - prev_close),
                     abs(b.low - prev_close))
            if tr >= 0:
                trs.append(tr)
        return trs[-int(window):] if window else trs

    def atr(self, code: str, window: int = 14) -> Optional[float]:
        """ATR（Wilder 平滑）。历史不足 window+1 根返回 None。

        Wilder：首个 ATR = 前 window 个 TR 的均值，其后 ATR_t = (ATR_{t-1}*(n-1)+TR_t)/n。
        """
        window = int(window or 0)
        if window <= 0:
            return None
        bars = self._load(code)
        if len(bars) < window + 1:
            return None
        trs = self.tr_series(code, len(bars))
        if len(trs) < window:
            return None
        atr = sum(trs[:window]) / float(window)
        for tr in trs[window:]:
            atr = (atr * (window - 1) + tr) / float(window)
        return atr if atr > 0 else None

    def lowest_low(self, code: str, window: int) -> Optional[float]:
        """近 window 根的最低价（反转类"创新低"判据用）。"""
        window = int(window or 0)
        if window <= 0:
            return None
        bars = self._load(code)
        lows = [b.low for b in bars[-window:] if b.low is not None]
        if len(lows) < window:
            return None
        return min(lows)

    def highest_high(self, code: str, window: int) -> Optional[float]:
        window = int(window or 0)
        if window <= 0:
            return None
        bars = self._load(code)
        highs = [b.high for b in bars[-window:] if b.high is not None]
        if len(highs) < window:
            return None
        return max(highs)

    def peak_since(self, code: str, since_date: str) -> Optional[float]:
        """自 since_date（含）以来的最高价（入场后移动止损水位用）。"""
        bars = self._load(code)
        if not bars or not since_date:
            return None
        key = str(since_date)[:10]
        highs = [b.high for b in bars if b.date >= key and b.high is not None]
        return max(highs) if highs else None

    # ---------- 可量化逻辑失效规则所需的量 ----------
    def momentum(self, code: str, window: int = 20) -> Optional[float]:
        """N 日动量 = 最新收盘 / N 根前收盘 - 1。历史不足返回 None。

        用于 reversal 的「20 日动量重新 <0」判据。
        """
        window = int(window or 0)
        if window <= 0:
            return None
        vals = self.closes(code, window + 1)
        if len(vals) < window + 1:
            return None
        past = vals[-(window + 1)]
        if past is None or past <= 0:
            return None
        return vals[-1] / past - 1.0

    def lowest_low_before(self, code: str, date: str, window: int = 60) -> Optional[float]:
        """date **之前**（不含当日）window 根的最低价。

        用于 reversal 的「跌破入场前 60 日低点（创新低）」判据——
        支撑位必须取自**入场当时**可见的历史，不能用入场后的数据反推，
        否则止损位会随行情移动，失去意义。
        """
        window = int(window or 0)
        bars = self._load(code)
        if not bars or not date or window <= 0:
            return None
        key = str(date)[:10]
        prior = [b for b in bars if b.date < key and b.low is not None]
        if len(prior) < window:
            return None
        return min(b.low for b in prior[-window:])

    def volume_ratio(self, code: str, window: int = 5) -> Optional[float]:
        """最新成交量 / 前 window 根均量。用于「缩量上涨」判据。

        分母取**不含当日**的前 window 根均量（当日不能与自身比较）。
        """
        window = int(window or 0)
        bars = self._load(code)
        if not bars or window <= 0 or len(bars) < window + 1:
            return None
        last = bars[-1]
        prev = [b.volume for b in bars[-(window + 1):-1] if b.volume is not None]
        if last.volume is None or len(prev) < window:
            return None
        avg = sum(prev) / float(len(prev))
        if avg <= 0:
            return None
        return last.volume / avg

    def day_change(self, code: str) -> Optional[float]:
        """最新一根的涨跌幅（收盘 / 昨收 - 1）。"""
        b = self.last_bar(code)
        if b is None or b.close is None or not b.preclose or b.preclose <= 0:
            return None
        return b.close / b.preclose - 1.0

    def bar_count(self, code: str) -> int:
        return len(self._load(code))

    def latest_date(self, code: str) -> Optional[str]:
        b = self.last_bar(code)
        return b.date if b else None

    # ---------- 汇总 ----------
    def stale_reason(self, code: str) -> str:
        """返回陈旧度说明；不陈旧返回空串。"""
        px, dt = self.last_close_with_date(code)
        if px is None:
            return self.last_error or ("%s 取不到行情" % code)
        if is_stale(dt, self.max_staleness_days):
            return "%s 行情已过期(%s，超过 %d 天)" % (code, dt, self.max_staleness_days)
        return ""

    def stats(self) -> dict:
        return {"queried": self.query_count, "cached": len(self._cache),
                "adjust": self.adjust, "db": self.db_path, "last_error": self.last_error}


if __name__ == "__main__":
    import sys
    import os

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    print("=== 行情特征层自测（真实 bars.db）===")
    ph = PriceHistory(adjust="none")

    px, dt = ph.last_close_with_date("600519.SH")
    print("茅台最新收盘   :", px, dt)
    assert px and px > 0, "应取到茅台价格"

    for w in (14, 20):
        a = ph.atr("600519.SH", w)
        print("ATR(%d)        : %.4f" % (w, a) if a else "ATR(%d)        : None" % w)
    assert ph.atr("600519.SH", 14) and ph.atr("600519.SH", 14) > 0

    for w in (10, 20, 50, 60):
        m = ph.ma("600519.SH", w)
        print("MA(%d)         : %.2f" % (w, m) if m else "MA(%d)         : None" % w)
    assert ph.ma("600519.SH", 60) and ph.ma("600519.SH", 60) > 0

    sl = ph.ma_slope("600519.SH", 60, lookback=5)
    print("MA60 斜率(5日) : %s" % ("%.4f" % sl if sl is not None else None))
    assert sl is not None

    print("近60日最低     :", ph.lowest_low("600519.SH", 60))
    print("近60日最高     :", ph.highest_high("600519.SH", 60))
    assert ph.lowest_low("600519.SH", 60) < ph.highest_high("600519.SH", 60)

    # 关键：取不到必须返回 None，绝不返回 0
    assert ph.last_close_with_date("999999.SZ") == (None, None)
    assert ph.atr("999999.SZ", 14) is None
    assert ph.ma("999999.SZ", 60) is None
    print("无数据返回 None: PASS（不返回 0 假装有值）")

    # 历史不足也要 None（不给一个看似合理的错值）
    assert ph.ma("600519.SH", 5000) is None, "历史不足必须 None"
    print("历史不足返回 None: PASS")
    print("统计           :", ph.stats())
    print("\n自测 PASS ✅")
