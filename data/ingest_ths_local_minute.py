# -*- coding: utf-8 -*-
r"""data/ingest_ths_local_minute.py — 用**本机同花顺客户端**的本地分钟文件补 1m/5m 缺口。

## 背景
`data/minute/backfill/{1m,5m}/YYYYMMDD.parquet` 是近期交易日的权威分钟载体；供应商年度 zip
是**窄面板**（~300 只/日），免费源（腾讯/新浪/eltdx）只覆盖最近 1~3 个交易日 ⇒ 一旦某日未及时
回填就形成**永久缺口**（2026-10-04 实测：1m 缺 34 天、5m 缺 31 天，其中 2026-08 整月 + 09-14 +
09-16/21/22）。
本机同花顺客户端 `history/` 下保存了 hd1.0 容器格式的分钟数据，可直接离线读取补数。

## 同花顺本地文件（hd1.0，见 data/ths_reader.py）
```
<THS>/history/<market>/min/<code>.min     1 分钟（241 根/日：09:30 + 09:31..11:30 + 13:01..15:00）
<THS>/history/<market>/min5/<code>.mn5    5 分钟（48 根/日：09:35..11:30 + 13:05..15:00）
market: shase(沪指数) / sznse(深指数) / stb(北交所+新三板) / newindx
```
★**能力边界（2026-10-04 实测，勿扩大假设）**：本机同花顺**只有沪深指数 + 北交所/三板个股**
的分钟数据（shase 202 / sznse 377 / stb 1916 个文件），**没有沪深个股分钟**（无 6xxxxx/00xxxx/30xxxx
的 .min/.mn5 文件）⇒ 沪深个股的分钟缺口**本工具补不了**，需用户在客户端里另行下载。

## 日期映射（★2026-10-04 破解，用真实映射 + OHLC 双向验证）
hd1.0 的 `field0 = (day_index << 11) | t`。`day_index` **按日历日递增（含周末）**，但
`toordinal - day_index` 这个偏移**按月分段为常数**，月与月交界处会跳变：

| 月份 | offset = toordinal - day_index | index 段 |
|---|---|---|
| 2026-09 | **675059** | 64801..64811+ |
| 2026-08 | 675060 | 64771..64799 |
| 2026-07 | 675061 | 64737..64767 |
| 2026-06 | 675063 | 64705..64734 |
| 2026-05 | 675064 | 64678..64701 |
| 2026-04 | 675066 | 64641..64670 |
| 2026-03 | 675067 | 64610..64639 |
| 2026-02 | 675071 | 64578..64603 |
| 2026-01 | 675072 | 64549..64574 |
| 2025-12 | 675201 | 64385..64415 |

⇒ **不能**用一个全局常数外推（本工具最初就是这样写的，被自检拦下：183/192 条不成立）。
正确做法：**取 index 最近的那个已知锚点，按「段内 1 天/索引」外推**；外推结果再由
「THS 分钟聚合日线 vs `bars.db`」逐日对拍把关（<95% 吻合则该日拒写）。

独立佐证：按 675059 外推的 2026-09-14~09-30 十二天，THS 聚合出的日 OHLCV 与
`bars.db::daily_bar(adjust='none')` 在 920971/920992/920819 三只上 **36/36 组逐位一致**。

## 字段口径（nf=34 的 stb 文件实测）
| 字段 | 含义 |
|---|---|
| 0 | 时间：`day_index << 11 \| t`，t 索引 `ths_reader.MIN1_TIMES` / `MIN5_TIMES` |
| 1..4 | open/high/low/close，`price = (u & 0x3FFFFFFF)/10000` 元 |
| 6 | volume（**股**；按日求和 == `bars.db.volume`，实测 3/3 只吻合） |
| 5,7,8 | 未定语义（**不落地**，避免猜） |

★**amount 不落地为 NULL**：ths 文件里找不到与 `bars.db.amount` 对应的字段（已逐字段求和比对），
按本仓铁律「不猜」⇒ 写 NaN，不用 `close×volume` 伪造。

## 口径对齐（必须）
* **丢弃 09:30 集合竞价根**：本仓 1m 规范是 240 根（09:31..15:00）。`auction_strength` 取「当日最早
  一根」为开盘量基准，混入 09:30 会让该日 `v30_ratio` 失真（见 docs/分钟数据接入说明.md §口径对齐）。
* **代码格式跟随目标文件**：现有载体里 `bare(000001)` 与 `suffix(000010.SZ)` 两种写法并存，
  落地时**按该文件已有格式**追加，不制造第三种写法。

## 用法
```powershell
$py = "D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe"
& $py -X utf8 data\ingest_ths_local_minute.py --scan          # 体检：覆盖/对拍/可补量（不写盘）
& $py -X utf8 data\ingest_ths_local_minute.py --apply         # 落地个股（北交所/三板）1m+5m
& $py -X utf8 data\ingest_ths_local_minute.py --apply --index # 另落地沪深指数分钟
& $py -X utf8 data\ingest_ths_local_minute.py --apply --days 20260916,20260921,20260922
```
**安全**：只**追加**；同一 code 已存在且根数 ≥ 本次时**跳过**（绝不用窄数据覆盖宽数据）；
写盘用临时文件 + 原子替换；每日实测对拍不达标（<95%）则该日拒写并报错。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.ths_reader import (MIN1_TIMES, MIN5_TIMES, UNUSED, parse_hd1,  # noqa: E402
                             price)

import pyarrow as pa                                          # noqa: E402
import pyarrow.parquet as pq                                  # noqa: E402

# ---------------- 路径 ----------------
THS_HISTORY = Path(os.environ.get("THS_HISTORY") or
                   r"C:\同花顺软件\同花顺\同花顺\history")
BF = {"1m": BASE / "data" / "minute" / "backfill" / "1m",
      "5m": BASE / "data" / "minute" / "backfill" / "5m"}
IDX_OUT = BASE / "data" / "minute" / "index"          # 指数分钟独立存放（不混入个股载体）
ZIP_DIR = BASE / "data" / "minute" / "download"       # 供应商年度包目录（1m_price_zip / 5m_price_zip）
DAY_INDEX_JSON = BASE / "data" / "ths_day_index.json"
SECTOR_DB = BASE / "data" / "cache" / "sector.db"
BARS_DB = BASE / "data" / "cache" / "bars.db"
DAY_INDEX_ANCHOR = 675059                              # day_index = toordinal - 675059

SOURCE_TAG = "ths_local"
_KNOWN: dict = {}                          # 由 main() 载入 ths_day_index.json

# 北交所 / 新三板 代码前缀（6 位）
BJ_PREFIX3 = ("920", "430", "831", "832", "833", "834", "835", "836", "837", "838",
              "839", "870", "871", "872", "873", "874", "875", "876", "877", "878",
              "879", "880", "881", "882", "883", "884", "885", "886", "887", "888",
              "889", "890", "891", "892", "893", "894", "895", "896", "897", "898",
              "899", "400", "420", "421", "422", "423", "424", "425", "426", "427")


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------- 日期映射 ----------------
def load_day_index() -> dict:
    if DAY_INDEX_JSON.exists():
        d = json.loads(DAY_INDEX_JSON.read_text(encoding="utf-8"))
        return {int(k): str(v) for k, v in d.items()}
    return {}


def selfcheck_day_index(known: dict) -> tuple[bool, list]:
    """自检：已知映射必须满足「段内每 +1 个 index == +1 个日历日」，跳变只允许出现在月界。

    返回 (是否通过, 反例列表)。反例 = 月内出现 Δindex != Δ日历日 的相邻对。
    """
    bad = []
    ks = sorted(known)
    for a, b in zip(ks, ks[1:]):
        ya, ma, da = (int(x) for x in known[a].split("-"))
        yb, mb, db_ = (int(x) for x in known[b].split("-"))
        oa = _dt.date(ya, ma, da).toordinal()
        ob = _dt.date(yb, mb, db_).toordinal()
        if (yb, mb) != (ya, ma):
            continue                       # 月界允许跳变
        if (b - a) != (ob - oa):
            bad.append((a, known[a], b, known[b]))
    return (not bad), bad


def _anchors(known: dict) -> list:
    return sorted(known.items())           # [(index, 'YYYY-MM-DD'), ...]


def idx_to_day(idx: int, known: dict) -> str:
    """index → 日期：优先查表；否则按「段内 1 天/索引」外推。

    ★必须**按段**外推（且优先用下界锚点）：偏移按月分段，月界有跳变 ⇒ 若跨越月界去用
      「index 最近的锚点」，会取到隔壁月的锚点并**整体差 1 天**。
      实测反例：index 64792 的真值 = 2026-08-24；若取最近的 64801(2026-09-01, 九月段) 会外推成
      **2026-08-23**（差 1 天），因为八月段偏移 675060 与九月段 675059 不同。
      规则：取上界锚点 a(≤idx 中最大) 与下界锚点 b(≥idx 中最小)；
        · 两者满足 Δindex == Δ日历日 ⇒ 同段，线性外推（用哪个都一样）；
        · 否则**跨段** ⇒ 用**下界锚点 a** 的段（日期 = date_a + (idx - a) 天）。
      该规则对 2026-08-24 / 09-14 / 09-16 / 09-21 / 09-22 等目标日均给出正确日期，
      并与下面「THS 分钟聚合日线 vs bars.db」的 HLCV 对拍互为验证（错一天必被对拍拦下）。
    """
    if idx in known:
        return known[idx]
    anchors = _anchors(known)
    if not anchors:
        raise RuntimeError("ths_day_index.json 为空，无法外推日期")

    def _o(iso: str) -> int:
        y, m, d = (int(x) for x in iso.split("-"))
        return _dt.date(y, m, d).toordinal()

    lower = [kv for kv in anchors if kv[0] <= idx]
    upper = [kv for kv in anchors if kv[0] >= idx]
    a = max(lower) if lower else None          # index ≤ idx 中最大
    b = min(upper) if upper else None          # index ≥ idx 中最小
    use = a
    if use is None:
        use = b
    elif b is not None and (b[0] - a[0]) == (_o(b[1]) - _o(a[1])):
        pass                                   # 同段，下界锚点即可
    return _dt.date.fromordinal(_o(use[1]) + (idx - use[0])).strftime("%Y-%m-%d")


def day_to_idx(day8: str) -> int:
    """日期 → index。优先反查表；否则按段外推（与 idx_to_day 互逆）。"""
    iso = f"{day8[:4]}-{day8[4:6]}-{day8[6:]}"
    known = _KNOWN
    inv = {v: k for k, v in known.items()}
    if iso in inv:
        return inv[iso]
    anchors = _anchors(known)
    if not anchors:
        raise RuntimeError("ths_day_index.json 为空，无法外推 index")

    def _o(s: str) -> int:
        y, m, d = (int(x) for x in s.split("-"))
        return _dt.date(y, m, d).toordinal()

    o = _o(iso)
    lower = [kv for kv in anchors if _o(kv[1]) <= o]
    upper = [kv for kv in anchors if _o(kv[1]) >= o]
    a = max(lower, key=lambda kv: _o(kv[1])) if lower else None
    b = min(upper, key=lambda kv: _o(kv[1])) if upper else None
    use = a if a is not None else b
    if a is not None and b is not None and (b[0] - a[0]) != (_o(b[1]) - _o(a[1])):
        use = a                               # 跨段 ⇒ 用下界锚点的段
    return use[0] + (o - _o(use[1]))


# ---------------- 读 THS ----------------
def ths_files(market: str, freq: str) -> list:
    sub, ext = ("min", "min") if freq == "1m" else ("min5", "mn5")
    d = THS_HISTORY / market / sub
    return sorted(d.glob(f"*.{ext}")) if d.is_dir() else []


def ths_code_to_dsh(code: str, market: str) -> tuple[str | None, str]:
    """THS 代码 → (DSHQuant 代码 or None, 类别)。

    类别: stock(北交所/三板个股) / index_sh / index_sz / unknown
    """
    if market == "stb":
        if len(code) == 6 and code.isdigit():
            return code, "stock"
        return None, "unknown"
    # shase / sznse 里全是指数/板块代码（1A0001 / 399001 / 980xxx ...）
    if market == "sznse" and code.startswith("399"):
        return code, "index_sz"
    if market == "shase":
        return code, "index_sh"
    if market == "sznse":
        return code, "index_sz"
    return None, "unknown"


def read_ths_day(path: Path, target_day8: str, freq: str, keep_0930: bool = False):
    """读一个 THS 文件里**指定交易日**的分钟。

    ★时间轴对齐约定**必须**与 data/ths_reader.py 一致：`field0` 的低 11 位**不是**分钟计数器，
      而是「组内序号」——按 `field0 >> 11` 分组后，用 `enumerate` 把组内第 i 条对齐到
      `MIN1_TIMES[i]` / `MIN5_TIMES[i]`（该约定已由 920000.BJ 对拍验证，见 ths_reader 模块自述）。
      本工具最初误用 `t = field0 & 0x7FF`（实测值 606..960，全部越界）→ 一行都读不出，已修正。

    keep_0930=False 时丢掉 09:30 集合竞价根（本仓 1m 规范 240 根，见 docs/分钟数据接入说明.md）。
    返回 (meta, records)；records = [(trade_time, o, h, l, c, vol)]
    """
    meta, rows = parse_hd1(path)
    want = day_to_idx(target_day8)
    times = MIN1_TIMES if freq == "1m" else MIN5_TIMES
    grp = [r for r in rows if (r[0] >> 11) == want]
    out = []
    for i, r in enumerate(grp):
        if i >= len(times):
            break
        if i == 0 and not keep_0930 and freq == "1m":
            continue                       # 09:30 集合竞价根 → 丢弃
        if r[1] == UNUSED or r[4] == UNUSED:
            continue
        o, h, l, c = (price(r[j]) for j in (1, 2, 3, 4))
        if not (o > 0 and c > 0):
            continue
        vol = float(r[6]) if r[6] != UNUSED else 0.0
        out.append((times[i], o, h, l, c, vol))
    return meta, out


# ---------------- 代码格式跟随 ----------------
def detect_code_style(codes: set) -> str:
    s = sum(1 for c in codes if "." in c)
    return "suffix" if s * 2 > len(codes) else "bare"


def dir_code_style(freq: str) -> str:
    """目标文件不存在时，用**同目录其它文件**推断代码写法。

    ★现有载体两种写法并存（实测 2026-10-04：`backfill/1m/*` 用后缀 `000010.SZ`，
      `backfill/5m/*` 用裸码 `000001`）⇒ 新建文件必须继承本目录的既有写法，不制造第三种。
    """
    import pyarrow.parquet as pq
    d = BF[freq]
    seen: set = set()
    for p in sorted(d.glob("*.parquet"))[-8:]:
        try:
            seen |= set(pq.read_table(p, columns=["code"]).column("code").to_pylist()[:200])
        except Exception:
            continue
    return detect_code_style(seen) if seen else "suffix"


def fmt_code(code6: str, style: str, market: str) -> str:
    if style == "bare":
        return code6
    if market == "stb" or code6.startswith(BJ_PREFIX3):
        return f"{code6}.BJ"
    return code6


# ---------------- 对拍 ----------------
def daily_from_minutes(bars) -> dict:
    """分钟序列 → (o,h,l,c,vol)（单日）"""
    if not bars:
        return {}
    o = bars[0][1]
    h = max(b[2] for b in bars)
    l = min(b[3] for b in bars)
    c = bars[-1][4]
    v = sum(b[5] for b in bars)
    return {"open": o, "high": h, "low": l, "close": c, "volume": v}


def verify_against_bars(day8: str, per_code: dict) -> dict:
    """对拍：THS 分钟聚合日线 vs `bars.db::daily_bar(adjust='none')`。

    ★逐字段统计，闸门只看 **high/low/close/volume**：
      THS 的 09:30 根「开盘价」是集合竞价撮合瞬时价，与交易所官方开盘价**本来就可能不同**
      （实测 2026-09-14 有 13/343 只不等，如 920100 THS=28.61 / bars=29.09），
      属**源差异**而非数据错误 ⇒ 不纳入闸门，但如实单独报告。
    """
    stats = {"n": 0, "open": 0, "high": 0, "low": 0, "close": 0, "volume": 0, "all_hlcv": 0}
    bad = []
    if not BARS_DB.exists():
        return stats
    iso = f"{day8[:4]}-{day8[4:6]}-{day8[6:]}"
    con = sqlite3.connect(f"file:{BARS_DB}?mode=ro", uri=True)
    for code6, bars in per_code.items():
        r = con.execute("SELECT open,high,low,close,volume FROM daily_bar "
                        "WHERE code=? AND date=? AND adjust='none'",
                        (f"{code6}.BJ", iso)).fetchone()
        if not r:
            continue
        agg = daily_from_minutes(bars)
        if not agg:
            continue
        stats["n"] += 1
        d = {"open": abs(agg["open"] - r[0]) <= 0.011,
             "high": abs(agg["high"] - r[1]) <= 0.011,
             "low": abs(agg["low"] - r[2]) <= 0.011,
             "close": abs(agg["close"] - r[3]) <= 0.011,
             "volume": abs(agg["volume"] - r[4]) <= max(1.0, r[4] * 0.005)}
        for k, v in d.items():
            stats[k] += int(v)
        if d["high"] and d["low"] and d["close"] and d["volume"]:
            stats["all_hlcv"] += 1
        elif len(bad) < 5:
            bad.append((code6, {k: round(v, 4) for k, v in agg.items()},
                        {"o": r[0], "h": r[1], "l": r[2], "c": r[3], "v": r[4]}, d))
    con.close()
    stats["bad"] = bad
    return stats


# ---------------- 落地 ----------------
def write_day(freq: str, day8: str, rows: list) -> tuple[int, int]:
    """把 rows 合并进 data/minute/backfill/<freq>/<day8>.parquet。返回 (新增只数, 总只数)。"""
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq

    out_dir = BF[freq]
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{day8}.parquet"
    cols = ["code", "trade_time", "open", "high", "low", "close", "volume", "amount", "source"]

    new = pd.DataFrame(rows, columns=["code6", "trade_time", "open", "high", "low",
                                      "close", "volume"])
    old = None
    if p.exists():
        old = pq.read_table(p).to_pandas()
    style = detect_code_style(set(old["code"])) if old is not None and len(old) else dir_code_style(freq)
    new["code"] = [fmt_code(c, style, "stb") for c in new["code6"]]
    new = new.drop(columns=["code6"])
    new["amount"] = float("nan")
    new["source"] = SOURCE_TAG
    new = new[cols]

    if old is not None and len(old):
        old_cnt = old.groupby("code").size()
        new_cnt = new.groupby("code").size()
        keep = [c for c in new_cnt.index if c not in old_cnt.index or new_cnt[c] > old_cnt[c]]
        add = new[new["code"].isin(keep)]
        merged = pd.concat([old[~old["code"].isin(keep)], add], ignore_index=True)
        merged = merged.sort_values(["code", "trade_time"]).reset_index(drop=True)
        n_add = len(keep)
    else:
        merged = new.sort_values(["code", "trade_time"]).reset_index(drop=True)
        n_add = merged["code"].nunique()

    # ★2026-10-05 入口守门：写出前一律过 schema registry（列集合/类型/列序/代码写法），
    #   避免"后续每日新下载数据"与存量产生 schema 漂移（此前实测 139 个 11 列 vs 42 个 9 列）。
    try:
        sys.path.insert(0, str(BASE))
        from data.schema_registry import load_schema, standardize, validate
        _spec = load_schema()
        _sch = _spec['schemas']['minute_bar_day']
        merged = standardize(merged, _sch, _spec)
        _bad = validate(merged, _sch, _spec)
        if _bad:
            log(f'      [守门警告] {day8} {freq}: {_bad[:3]}')
    except Exception as _e:                                          # noqa: BLE001
        log(f'      [守门跳过] {type(_e).__name__}: {str(_e)[:60]}')
    tmp = out_dir / f".{day8}.tmp.parquet"
    pq.write_table(pa.Table.from_pandas(merged, preserve_index=False), tmp)
    os.replace(tmp, p)
    return n_add, merged["code"].nunique()


def backfill_from_zip(freq: str, apply: bool) -> int:
    """把 `data/minute/download/<freq>_price_zip/YYYY.zip` 里**backfill 目录还没有**的日子物化进来。

    ★为什么需要：`backfill/{1m,5m}` 是「近期滚动抽取目录」，历史上只有被显式回填过的日子才在里面；
      2026 年的 **08-03~08-21 共 15 天** 1m 只在供应商年度 zip（与 minute.db）里存在，
      `load_day()` 靠回落到 zip 取到它们 ⇒ **功能上不缺，但目录层面一直显示"缺 15 天"**，
      容易被误读成数据缺失。本函数把 zip 的这 15 天原样物化进 backfill，使目录自洽。
      ★口径：**保留 zip 原有的 `source` 列**（不改成 ths_local），来源可追溯；
      **只补 backfill 里没有的日子**，已有文件一律不动（禁止用 zip 覆盖回填库更宽的日子）。
    返回补齐的天数。
    """
    import io
    import zipfile
    zpath = ZIP_DIR / f"{freq}_price_zip" / "2026.zip"
    if not zpath.exists():
        log(f"  [跳过] 找不到供应商年度包 {zpath}")
        return 0
    have = {p.stem for p in BF[freq].glob("*.parquet")}
    n = 0
    with zipfile.ZipFile(zpath) as z:
        names = {x[:-8] for x in z.namelist() if x.endswith(".parquet")}
        todo = sorted(names - have)
        if not todo:
            log(f"  {freq}: backfill 无缺口（已有 {len(have)} 天），无需从 zip 物化")
            return 0
        log(f"  {freq}: 待从 zip 物化 {len(todo)} 天 {todo}")
        for day8 in todo:
            nm = day8 + ".parquet"
            try:
                df = pq.read_table(io.BytesIO(z.read(nm))).to_pandas()
            except Exception as e:                                        # noqa: BLE001
                log(f"    {day8}: 读取失败 {str(e)[:60]}")
                continue
            srcs = sorted(set(map(str, df.get("source", [])))) if "source" in df else ["zip"]
            log(f"    {day8}: {len(df):,} 行 / {df['code'].nunique():,} 只 / source={srcs}")
            if not apply:
                n += 1
                continue
            out_dir = BF[freq]
            out_dir.mkdir(parents=True, exist_ok=True)
            tmp = out_dir / f".{day8}.tmp.parquet"
            pq.write_table(pa.Table.from_pandas(df, preserve_index=False), tmp)
            os.replace(tmp, out_dir / f"{day8}.parquet")
            n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="用本机同花顺本地分钟文件补 1m/5m 缺口")
    ap.add_argument("--apply", action="store_true", help="真正写盘（默认只体检）")
    ap.add_argument("--scan", action="store_true", help="只体检不写盘（默认行为，显式给出便于阅读）")
    ap.add_argument("--index", action="store_true", help="同时落地沪深指数分钟（独立目录）")
    ap.add_argument("--days", default="", help="限定交易日，逗号分隔 YYYYMMDD（默认全部）")
    ap.add_argument("--freq", default="1m,5m", help="限定频率（默认 1m,5m）")
    ap.add_argument("--ths-root", default="", help="覆盖同花顺 history 根目录")
    ap.add_argument("--min-match", type=float, default=0.95, help="对拍达标率下限（默认 0.95）")
    ap.add_argument("--from-zip", action="store_true",
                    help="把供应商年度 zip 里 backfill 尚缺的日子物化进 backfill（只补缺、不覆盖）")
    args = ap.parse_args()

    global THS_HISTORY, _KNOWN
    if args.ths_root:
        THS_HISTORY = Path(args.ths_root)

    freqs_req = [f for f in args.freq.split(",") if f in ("1m", "5m")]

    # ---- 可选：先把供应商年度 zip 里 backfill 尚缺的日子物化进来（只补缺、不覆盖）----
    if args.from_zip:
        log("=== --from-zip：把供应商年度包中 backfill 尚缺的日子物化进来 ===")
        n = sum(backfill_from_zip(f, args.apply) for f in freqs_req)
        log(f"[--from-zip] {'已补齐' if args.apply else '待补齐'} {n} 天"
            + ("" if args.apply else "（演练，未写盘）"))
        if not args.apply:
            return 0

    if not THS_HISTORY.is_dir():
        log(f"[错误] 同花顺 history 目录不存在: {THS_HISTORY}")
        return 2 if not args.from_zip else 0
    log(f"THS history = {THS_HISTORY}")

    known = load_day_index()
    _KNOWN = known
    good, bad = selfcheck_day_index(known)
    log(f"day_index 自检: 已知 {len(known)} 条；规则『段内 1 天/索引、跳变只在月界』"
        f"→ {'通过 ✓' if good else f'不成立 {len(bad)} 处 ✗ {bad[:3]}'}")
    if not good:
        log("[中止] 已知映射自相矛盾，拒绝在不可靠的日期基础上落地。")
        return 3
    mx = max(known)
    log(f"  最近锚点 index={mx} → {known[mx]}；外推示例 "
        f"64814→{idx_to_day(64814, known)}  64816→{idx_to_day(64816, known)}  "
        f"64821→{idx_to_day(64821, known)}  64822→{idx_to_day(64822, known)}")

    # 1) 扫 THS 里有哪些交易日
    freqs = [f for f in args.freq.split(",") if f in ("1m", "5m")]
    days_in_ths = set()
    for freq in freqs:
        for market in ("stb", "shase", "sznse"):
            for f in ths_files(market, freq)[:40]:
                try:
                    meta, rows = parse_hd1(f)
                except Exception:
                    continue
                days_in_ths |= {idx_to_day(r[0] >> 11, known).replace("-", "") for r in rows}
    days = sorted(days_in_ths)
    if args.days:
        want = {x.strip() for x in args.days.split(",") if x.strip()}
        days = [d for d in days if d in want]
    log(f"THS 覆盖交易日 {len(days)} 天: {days}")

    # 2) 逐频率：**每个 THS 文件只解析一次**，按 day_index 分发到各目标日
    grand = 0
    for freq in freqs:
        times = MIN1_TIMES if freq == "1m" else MIN5_TIMES
        # per_day[day8][code6] = [(time, o,h,l,c,vol), ...]   （含 09:30，校验用）
        per_day: dict[str, dict] = {d: {} for d in days}
        want_idx = {day_to_idx(d): d for d in days}
        files = ths_files("stb", freq)
        log(f"\n[读取] {freq}: {len(files)} 个 THS 文件（每文件只解析一次）")
        for n, f in enumerate(files, 1):
            try:
                meta, rows = parse_hd1(f)
            except Exception:
                continue
            if not rows:
                continue
            grp = defaultdict(list)
            for r in rows:
                grp[r[0] >> 11].append(r)
            for idx, rs in grp.items():
                day8 = want_idx.get(idx)
                if not day8:
                    continue
                recs = []
                for i, r in enumerate(rs):
                    if i >= len(times):
                        break
                    if r[1] == UNUSED or r[4] == UNUSED:
                        continue
                    o, h, l, c = (price(r[j]) for j in (1, 2, 3, 4))
                    if not (o > 0 and c > 0):
                        continue
                    vol = float(r[6]) if r[6] != UNUSED else 0.0
                    recs.append((times[i], o, h, l, c, vol))
                if recs:
                    per_day[day8][f.stem] = recs
            if n % 500 == 0:
                log(f"     … {n}/{len(files)}")

        # 3) 逐日校验 + 落地
        for day8 in days:
            per_code = per_day.get(day8) or {}
            if not per_code:
                log(f"  {day8} {freq}: THS 无个股数据，跳过")
                continue
            rows = []
            for code6, recs in per_code.items():
                land = recs if freq == "5m" else [b for b in recs if b[0] != "09:30"]
                for (tt, o, h, l, c, v) in land:
                    rows.append((code6, f"{day8[:4]}-{day8[4:6]}-{day8[6:]} {tt}:00",
                                 o, h, l, c, v))
            st = verify_against_bars(day8, per_code)
            n = st.get("n", 0)
            if n:
                rate = st["all_hlcv"] / n
                log(f"  {day8} {freq}: THS {len(per_code):,} 只 / {len(rows):,} 行"
                    f" | 对拍(HLCV) {st['all_hlcv']}/{n} = {rate:.1%}"
                    f" | 逐字段 open {st['open']}/{n}, high {st['high']}/{n},"
                    f" low {st['low']}/{n}, close {st['close']}/{n}, volume {st['volume']}/{n}")
            else:
                rate = float("nan")
                log(f"  {day8} {freq}: THS {len(per_code):,} 只 / {len(rows):,} 行"
                    f" | bars.db 无可比样本")
            for b in (st.get("bad") or [])[:3]:
                log(f"      反例 {b[0]}: THS={b[1]} bars={b[2]} 逐项={b[3]}")
            if not args.apply:
                continue
            if n and rate < args.min_match:
                log(f"      [拒写] 对拍达标率 {rate:.1%} < {args.min_match:.0%}")
                continue
            n_add, n_tot = write_day(freq, day8, rows)
            grand += n_add
            log(f"      → 写入 {BF[freq].name}/{day8}.parquet：新增 {n_add:,} 只，文件共 {n_tot:,} 只")

    # 4) 指数（可选，独立目录，不混入个股载体从而不影响分钟因子）
    if args.index and args.apply:
        for freq in freqs:
            times = MIN1_TIMES if freq == "1m" else MIN5_TIMES
            idx_day: dict[str, dict] = {d: {} for d in days}
            want_idx = {day_to_idx(d): d for d in days}
            for market in ("shase", "sznse"):
                for f in ths_files(market, freq):
                    code, kind = ths_code_to_dsh(f.stem, market)
                    if kind not in ("index_sh", "index_sz"):
                        continue
                    try:
                        meta, rows = parse_hd1(f)
                    except Exception:
                        continue
                    grp = defaultdict(list)
                    for r in rows:
                        grp[r[0] >> 11].append(r)
                    for idx, rs in grp.items():
                        day8 = want_idx.get(idx)
                        if not day8:
                            continue
                        recs = []
                        for i, r in enumerate(rs):
                            if i >= len(times) or r[1] == UNUSED or r[4] == UNUSED:
                                continue
                            o, h, l, c = (price(r[j]) for j in (1, 2, 3, 4))
                            if not (o > 0 and c > 0):
                                continue
                            vol = float(r[6]) if r[6] != UNUSED else 0.0
                            recs.append((times[i], o, h, l, c, vol))
                        if recs:
                            idx_day[day8][code] = recs
            import pandas as pd
            import pyarrow as pa
            import pyarrow.parquet as pq
            for day8, per in idx_day.items():
                if not per:
                    continue
                rr = []
                for code, recs in per.items():
                    land = recs if freq == "5m" else [b for b in recs if b[0] != "09:30"]
                    for (tt, o, h, l, c, v) in land:
                        rr.append((code, f"{day8[:4]}-{day8[4:6]}-{day8[6:]} {tt}:00",
                                   o, h, l, c, v))
                d = IDX_OUT / freq
                d.mkdir(parents=True, exist_ok=True)
                df = pd.DataFrame(rr, columns=["code", "trade_time", "open", "high",
                                               "low", "close", "volume"])
                df["amount"] = float("nan")
                df["source"] = SOURCE_TAG
                pq.write_table(pa.Table.from_pandas(df, preserve_index=False),
                               d / f"{day8}.parquet")
                log(f"      指数 {freq} → index/{freq}/{day8}.parquet：{len(per)} 个指数 / {len(df):,} 行")

    if not args.apply:
        log("\n[体检] 未写盘。加 --apply 落地（先看上面每日对拍达标率）。")
        return 0

    # 持久化外推出来的 day_index → 日期，让 data/ths_reader.py 的 iter_bars 也能读这些新日期
    extended = dict(known)
    added = 0
    for freq in freqs:
        for market in ("stb", "shase", "sznse"):
            for f in ths_files(market, freq):
                try:
                    meta, rows = parse_hd1(f)
                except Exception:
                    continue
                for r in rows:
                    k = r[0] >> 11
                    if k not in extended:
                        extended[k] = idx_to_day(k, known)
                        added += 1
    if added:
        backup = DAY_INDEX_JSON.with_suffix(".json.bak")
        if DAY_INDEX_JSON.exists() and not backup.exists():
            shutil.copy2(DAY_INDEX_JSON, backup)
        DAY_INDEX_JSON.write_text(
            json.dumps({str(k): v for k, v in sorted(extended.items())},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"[索引] ths_day_index.json 由 {len(known)} 条扩展到 {len(extended)} 条"
            f"（新增 {added} 个 day_index；备份 {backup.name}）")
    log(f"\n[完成] 累计新增个股 {grand:,} 只次。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
