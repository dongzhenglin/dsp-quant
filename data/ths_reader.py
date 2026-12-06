# -*- coding: utf-8 -*-
"""data/ths_reader.py — 同花顺(THS)本地行情文件 "hd1.0" 读取器

同花顺本地历史行情文件（history/<market>/{day,min,min5}/*）统一为 "hd1.0" 容器：

    偏移 0    6 字节魔数        b"hd1.0\\x00"
    偏移 6    uint32  记录条数   count
    偏移 10   uint16  头部长度   hdr  （字节，含 16 字节固定头 + nf*4 字段表）
    偏移 12   uint16  记录长度   rec  （字节，== nf*4）
    偏移 14   uint16  字段个数   nf
    偏移 16   nf × uint32         字段/索引表
    偏移 hdr  count × rec 字节    记录区（未用槽位以 0xFFFFFFFF 填充）

三类文件：
    .day  日线     field0 = 日期 YYYYMMDD（int，已验证）
    .min  1 分钟   field0 = 分钟计数器 (day_index << 11) | t
    .mn5  5 分钟   同上（t 轴与 1 分钟一致，步长 5）

数值编码（已实测校验）：
    价格   value = (u & 0x3FFFFFFF) / 10000          # 元
    成交量  记录内某一 uint32 字段，按“日内求和”== 日成交量（实测 = 字段 6）

已用真实数据校验：
    * 600000.SH 日线：逐日 OHLC / 成交量与 bars.db 完全一致（含除权前原始价）
    * 920000.BJ 1 分钟：35/35 个交易日的日级 OHLC 与 bars.db 完全一致
    * 920000.BJ 5 分钟：日级 OHLC 一致（较早日期存在 0.10 元的除权基准差异）

交易日映射：
    .min/.mn5 的 field0 高 11 位是 THS 全局“日序号”，各文件共用。
    data/ths_day_index.json 保存了 day_index -> 日期 的映射表
    （由 920000.BJ 分钟成交量/OHLC 与 bars.db 对齐得到）。
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterator, Optional

HERE = Path(__file__).resolve().parent
DAY_INDEX_FILE = HERE / "ths_day_index.json"

MAGIC = b"hd1.0\x00"
UNUSED = 0xFFFFFFFF
PRICE_MASK = 0x3FFFFFFF
PRICE_DIV = 10000.0

# 字段偏移（实测）
F_TIME = 0        # 日序号/日期
F_OPEN, F_HIGH, F_LOW, F_CLOSE = 1, 2, 3, 4
F_VOLUME = 6      # 实测：按日求和 == 日成交量

def _rng(h1: int, m1: int, h2: int, m2: int, step: int = 1):
    """生成 (h, m) 分钟序列，含首尾。"""
    t = h1 * 60 + m1
    end = h2 * 60 + m2
    while t <= end:
        yield t // 60, t % 60
        t += step


# A 股一分钟：
#   09:30(开盘) + 09:31..11:30(120) + 13:01..15:00(120) = 241 根
# 5 分钟：
#   09:35..11:30(24) + 13:05..15:00(24) = 48 根
# 该分段与 THS 分钟计数器 t 轴的分段边界（30/60/31 | 59/60/1）完全吻合。
MIN1_TIMES = (
    ["09:30"]
    + [f"{h:02d}:{m:02d}" for h, m in _rng(9, 31, 11, 30)]
    + [f"{h:02d}:{m:02d}" for h, m in _rng(13, 1, 15, 0)]
)
MIN5_TIMES = [f"{h:02d}:{m:02d}" for h, m in _rng(9, 35, 11, 30, 5)] + [
    f"{h:02d}:{m:02d}" for h, m in _rng(13, 5, 15, 0, 5)
]


@dataclass
class Hd1Meta:
    path: Path
    count: int
    hdr: int
    rec: int
    nfields: int
    fields: tuple  # nf × uint32 字段表

    @property
    def freq(self) -> str:
        s = self.path.suffix.lower()
        if s == ".min":
            return "1m"
        if s == ".mn5":
            return "5m"
        if s == ".day":
            return "1d"
        return s.lstrip(".")


def parse_hd1(path: Path | str):
    """解析 hd1.0 文件 → (Hd1Meta, list[tuple[int, ...]])"""
    path = Path(path)
    b = path.read_bytes()
    if b[:6] != MAGIC:
        raise ValueError(f"不是 hd1.0 文件: {path}")
    count, hdr, rec, nfields = struct.unpack_from("<IHHH", b, 6)
    if hdr < 16 or rec < nfields * 4 or len(b) < hdr:
        raise ValueError(f"头部异常: {path} hdr={hdr} rec={rec} nf={nfields}")
    fields = struct.unpack_from(f"<{nfields}I", b, 16)
    avail = (len(b) - hdr) // rec
    count = min(count, avail)
    fmt = f"<{nfields}I"
    rows = [
        struct.unpack_from(fmt, b, hdr + rec * k) for k in range(count)
    ]
    return Hd1Meta(path, count, hdr, rec, nfields, fields), rows


def price(u: int) -> float:
    """THS 价格字段 → 元。"""
    return (u & PRICE_MASK) / PRICE_DIV


def _ohlc(r: tuple):
    """记录 → (open, high, low, close)；任一字段为未用槽位 → None（视为无成交）。

    ★2026-09-17：模块自述「未用槽位以 0xFFFFFFFF 填充」，但原实现只判 `r[F_TIME]`，
    未判 OHLC —— `price(0xFFFFFFFF)` = 0x3FFFFFFF/10000 = **107374.1823 元** 会被当成
    真实价格写入。此处在取值前先判槽位，未用槽位一律不产出价格。
    """
    vals = []
    for i in (F_OPEN, F_HIGH, F_LOW, F_CLOSE):
        u = r[i]
        if u == UNUSED:
            return None
        vals.append(price(u))
    return tuple(vals)


def _volume(r: tuple) -> Optional[float]:
    """成交量字段 → 股；未用槽位 → None（避免 4294967295 股假量）。"""
    u = r[F_VOLUME]
    return None if u == UNUSED else float(u)


def _load_day_index() -> dict:
    if not DAY_INDEX_FILE.exists():
        return {}
    raw = json.loads(DAY_INDEX_FILE.read_text(encoding="utf-8"))
    return {int(k): v for k, v in raw.items()}


DAY_INDEX: dict = _load_day_index()


def field0_to_date(u: int, freq: str) -> Optional[str]:
    """field0 → 'YYYY-MM-DD'。

    .day  : 直接是 YYYYMMDD
    .min/.mn5 : (u >> 11) 查 day_index 映射表
    """
    if freq == "1d":
        s = str(u)
        if len(s) == 8 and s.isdigit():
            return f"{s[:4]}-{s[4:6]}-{s[6:]}"
        return None
    return DAY_INDEX.get(u >> 11)


def session_times(freq: str) -> list:
    if freq == "1m":
        return list(MIN1_TIMES)
    if freq == "5m":
        return list(MIN5_TIMES)
    return []


def market_suffix(market: str) -> str:
    """THS market 目录名 → DSHQuant 代码后缀"""
    if market in ("shase", "newindx"):
        return "SH"
    if market in ("sznse", "swindx", "zzindx", "blockindex", "index"):
        return "SZ"
    if market == "stb":
        return "BJ"
    return market.upper()


def normalize_code(stem: str, market: str) -> str:
    """THS 文件名主干 → DSHQuant 代码。

    * 6 位数字代码直接加市场后缀（600519 -> 600519.SH，920000 -> 920000.BJ）
    * 1A0001/1B0001/1C0002 等 THS 内部指数代码 → <code>.THS
    """
    if stem.isdigit() and len(stem) == 6:
        return f"{stem}.{market_suffix(market)}"
    return f"{stem}.THS"


def iter_bars(path: Path | str, market: str = "shase"):
    """逐条产出分钟/日线记录（dict）。

    yield: code, trade_time/date, open, high, low, close, volume, amount
    amount 暂为 None（THS 未可靠识别成交额字段，见文档）。
    """
    path = Path(path)
    meta, rows = parse_hd1(path)
    code = normalize_code(path.stem, market)
    freq = meta.freq
    times = session_times(freq)
    if freq == "1d":
        for r in rows:
            if r[F_TIME] == UNUSED:
                continue
            d = field0_to_date(r[F_TIME], freq)
            if d is None:
                continue
            px = _ohlc(r)
            if px is None:
                continue          # 未用槽位（无成交/填充记录）→ 不产出假价
            yield {
                "code": code, "trade_time": d,
                "open": px[0], "high": px[1],
                "low": px[2], "close": px[3],
                "volume": _volume(r), "amount": None,
            }
        return
    # 分钟：先按日序号分组，再按文件内顺序对齐到交易时段
    groups: dict[int, list] = {}
    order: list[int] = []
    for r in rows:
        k = r[F_TIME] >> 11
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(r)
    for k in order:
        d = DAY_INDEX.get(k)
        if d is None:
            continue
        grp = groups[k]
        for i, r in enumerate(grp):
            hhmm = times[i] if i < len(times) else None
            if hhmm is None:
                break
            px = _ohlc(r)
            if px is None:
                # 未用槽位（该分钟无成交）→ 跳过，不产出 107374.1823 元假价。
                # continue 不破坏时间对齐：i 仍取自文件内记录序号（enumerate(grp)）。
                continue
            yield {
                "code": code, "trade_time": f"{d} {hhmm}:00",
                "open": px[0], "high": px[1],
                "low": px[2], "close": px[3],
                "volume": _volume(r), "amount": None,
            }


def probe(path: Path | str) -> dict:
    """快速查看文件概况（调试用）"""
    meta, rows = parse_hd1(path)
    days = sorted({r[F_TIME] >> 11 for r in rows}) if meta.freq != "1d" else []
    return {
        "path": str(path), "freq": meta.freq, "count": meta.count,
        "hdr": meta.hdr, "rec": meta.rec, "nfields": meta.nfields,
        "days": len(days),
        "day0": (DAY_INDEX.get(days[0]) if days else None),
        "dayN": (DAY_INDEX.get(days[-1]) if days else None),
    }


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        print(probe(p))
