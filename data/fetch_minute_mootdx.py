# -*- coding: utf-8 -*-
"""data/fetch_minute_mootdx.py — 用 mootdx「历史分时」抓取 A 股 1 分钟数据

数据源：通达信行情服务器（mootdx / tdxpy），接口 Quotes.minutes(symbol, date)
        → 每日 240 点 = 09:31..11:30(120) + 13:01..15:00(120)

★与「标准 K 线」的区别（务必知悉）：
    mootdx 的 get_security_bars（真正的 1m/5m OHLC K 线）在当前所有可达主站
    都被服务器拒绝（TdxFunctionCallError: calling function error），只有「分时」
    可用。分时每个点只有 **该分钟末的价格 + 该分钟成交量（手）**，没有分钟内的
    开/高/低。因此本脚本：
      --ohlc prev  (默认) close=价格, open=上一分钟价格, high/low=max/min(open,close)
                            → 近似 1 分钟 K（来源标记 mootdx_fenshi_prevopen）
      --ohlc flat          open=high=low=close=价格（严格等于原始分时，来源 mootdx_fenshi_flat）
    真实 OHLC 请改用逐笔(mootdx transactions)重建，或换数据源。
    若该日首点缺前值，open 用当日第一点价格（与前收可能有跳空）。

产物（与 data/minute_reader.py / data/ingest_minute.py 的布局一致）：
    data/minute/download/1m_price_zip/YYYY.zip   内含 YYYYMMDD.parquet（全市场当日 1 分钟）
    data/minute/download/5m_price_zip/YYYY.zip   内含 YYYYMMDD.parquet（由 1m 聚合的 5 分钟）
    可选 --db  同时写入 data/cache/minute.db（minute_1m / minute_5m）

用法：
    python data/fetch_minute_mootdx.py --symbols 600036,000001 --start 2026-09-08 --end 2026-09-11
    python data/fetch_minute_mootdx.py --start 2026-09-11 --end 2026-09-11 --limit-symbols 50
    python data/fetch_minute_mootdx.py --universe stock --start 2020-01-02 --end 2026-09-11 --workers 4
    python data/fetch_minute_mootdx.py --list-server          # 测速并打印可用主站
"""
from __future__ import annotations

import argparse
import io
import sys
import time
import zipfile
from datetime import date as _date, datetime, timedelta
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

# 静默 tdxpy 的 ERROR 日志（北交所等不支持时它会打印 NotImplementedError）
import logging  # noqa: E402
for _n in ("tdxpy", "tdxpy.hq", "tdxpy.base"):
    logging.getLogger(_n).setLevel(logging.CRITICAL)

DOWNLOAD_DIR = BASE / "data" / "minute" / "download"
MINUTE_DB = BASE / "data" / "cache" / "minute.db"

FREQ_ZIP = {"1m": "1m_price_zip", "5m": "5m_price_zip"}

# 分时 240 点对应的时间戳（09:31..11:30 + 13:01..15:00）
def _rng(h1: int, m1: int, h2: int, m2: int):
    t, end = h1 * 60 + m1, h2 * 60 + m2
    while t <= end:
        yield f"{t // 60:02d}:{t % 60:02d}"
        t += 1


FENSHI_TIMES = list(_rng(9, 31, 11, 30)) + list(_rng(13, 1, 15, 0))
assert len(FENSHI_TIMES) == 240, len(FENSHI_TIMES)

# 默认股票池：沪深 A 股个股前缀
STOCK_PREFIX = {
    "SH": ("600", "601", "603", "605", "688", "689"),
    "SZ": ("000", "001", "002", "003", "300", "301"),
}

SERVERS = [
    ("218.6.170.47", 7709), ("110.41.147.114", 7709),
    ("123.60.70.228", 7709), ("124.71.187.72", 7709),
    ("120.46.186.223", 7709), ("116.205.163.254", 7709),
]


# --------------------------------------------------------------------------- #
# mootdx 客户端
# --------------------------------------------------------------------------- #
def make_client(server=None, timeout=10, quiet=True, retries=4):
    """连接通达信主站；失败自动换站重试。返回 (client, (ip, port))"""
    from mootdx.quotes import Quotes

    cands = []
    for s in ([server] if server else []) + list(SERVERS):
        if s and s not in cands:
            cands.append(s)
    last = None
    for ip, port in cands[:max(1, retries)]:
        try:
            c = Quotes.factory(market="std", bestip=False, server=(ip, port),
                               timeout=timeout, quiet=quiet, heartbeat=False)
            return c, (ip, port)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.0)
    raise RuntimeError(f"所有主站连接失败: {last}")


def pick_server(timeout=6) -> tuple:
    """探测可用主站（返回第一个能连上的）"""
    import socket

    for ip, port in SERVERS:
        try:
            s = socket.create_connection((ip, port), timeout=timeout)
            s.close()
            return (ip, port)
        except Exception:  # noqa: BLE001
            continue
    return SERVERS[0]


# --------------------------------------------------------------------------- #
# 单个 (symbol, date) → DataFrame
# --------------------------------------------------------------------------- #
def fetch_symbol_day(client, symbol: str, day: str, ohlc: str = "prev") -> pd.DataFrame:
    """day: 'YYYYMMDD'。返回标准列 DataFrame（不含 code，由调用方补）。"""
    df = client.minutes(symbol=symbol, date=day)
    if df is None or len(df) == 0:
        return pd.DataFrame()
    df = df.reset_index(drop=True)
    n = min(len(df), len(FENSHI_TIMES))
    price = df["price"].astype(float).values[:n]
    vol = df["vol"].astype(float).values[:n]
    if ohlc == "flat":
        o = h = l = price
        c = price
    else:  # prev：用上一分钟价格近似本分钟开盘
        o = price.copy()
        o[1:] = price[:-1]
        h = [max(a, b) for a, b in zip(o, price)]
        l = [min(a, b) for a, b in zip(o, price)]
        c = price
    times = FENSHI_TIMES[:n]
    d = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    return pd.DataFrame({
        "trade_time": [f"{d} {t}:00" for t in times],
        "open": o, "high": h, "low": l, "close": c,
        "volume": vol * 100.0,           # 分时 vol 单位＝手(100股)，转股
        "amount": None,
    })


def derive_5m(df1: pd.DataFrame) -> pd.DataFrame:
    """1 分钟 → 5 分钟（每 5 点聚合；240 恰好 = 48×5）。"""
    if df1 is None or df1.empty:
        return pd.DataFrame()
    df = df1.reset_index(drop=True)
    g = df.groupby(df.index // 5)
    out = pd.DataFrame({
        "trade_time": g["trade_time"].last(),
        "open": g["open"].first(),
        "high": g["high"].max(),
        "low": g["low"].min(),
        "close": g["close"].last(),
        "volume": g["volume"].sum(),
        "amount": None,
    }).reset_index(drop=True)
    return out


# --------------------------------------------------------------------------- #
# 落盘：按日 parquet 追加进 YYYY.zip（与已有数据合并）
# --------------------------------------------------------------------------- #
def read_day_zip(out_dir: Path, freq: str, day: str) -> pd.DataFrame:
    zp = out_dir / FREQ_ZIP[freq] / f"{day[:4]}.zip"
    if not zp.exists():
        return pd.DataFrame()
    name = f"{day}.parquet"
    with zipfile.ZipFile(zp) as zf:
        if name not in zf.namelist():
            return pd.DataFrame()
        with zf.open(name) as f:
            return pd.read_parquet(io.BytesIO(f.read()))


def _zip_write(zp: Path, name: str, data: bytes) -> None:
    """写入 zip 条目。

    新条目 → 以 append 方式写入（O(1)，不重写整个 zip）；
    已存在同名条目 → 才走整体重写（合并已有数据时才发生）。
    """
    zp.parent.mkdir(parents=True, exist_ok=True)
    if zp.exists():
        try:
            with zipfile.ZipFile(zp) as zf:
                exists = name in zf.namelist()
        except zipfile.BadZipFile:
            zp.unlink(missing_ok=True)
            exists = False
        if not exists:
            with zipfile.ZipFile(zp, "a", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(name, data)
            return
    _zip_replace(zp, name, data)


def _zip_replace(zp: Path, name: str, data: bytes) -> None:
    """把 zip 里的 name 条目替换为 data（其余条目原样保留）。"""
    zp.parent.mkdir(parents=True, exist_ok=True)
    if not zp.exists():
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(name, data)
        return
    tmp = zp.with_suffix(".tmp")
    with zipfile.ZipFile(zp) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename == name:
                continue
            zout.writestr(item, zin.read(item.filename))
        zout.writestr(name, data)
    tmp.replace(zp)


def write_day_zip(out_dir: Path, freq: str, day: str, df: pd.DataFrame,
                  source: str) -> int:
    """把 df 合并进 YYYY.zip 里的 YYYYMMDD.parquet（新的覆盖旧的同键行）。"""
    if df is None or df.empty:
        return 0
    df = df.copy()
    df["source"] = source
    old = read_day_zip(out_dir, freq, day)
    if not old.empty:
        old = old[[c for c in df.columns if c in old.columns]]
        df = pd.concat([old, df], ignore_index=True)
    df = (df.drop_duplicates(subset=["code", "trade_time"], keep="last")
            .sort_values(["code", "trade_time"]).reset_index(drop=True))
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    _zip_write(out_dir / FREQ_ZIP[freq] / f"{day[:4]}.zip", f"{day}.parquet",
               buf.getvalue())
    return len(df)


def to_db(freq: str, df: pd.DataFrame) -> int:
    """写入 minute.db（minute_1m / minute_5m），与 data/ingest_minute.py 同构。"""
    import sqlite3

    if df is None or df.empty:
        return 0
    table = "minute_1m" if freq == "1m" else "minute_5m"
    MINUTE_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(MINUTE_DB)
    con.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
        code TEXT, trade_time TEXT, open REAL, high REAL, low REAL, close REAL,
        volume REAL, amount REAL, source TEXT, PRIMARY KEY (code, trade_time))""")
    rows = [(r.code, r.trade_time, r.open, r.high, r.low, r.close,
             r.volume, r.amount, r.source) for r in df.itertuples(index=False)]
    con.executemany(
        f"INSERT OR REPLACE INTO {table} "
        "(code, trade_time, open, high, low, close, volume, amount, source) "
        "VALUES (?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return len(rows)


# --------------------------------------------------------------------------- #
# 股票池
# --------------------------------------------------------------------------- #
def load_universe(client, universe: str) -> list[tuple[str, str]]:
    """返回 [(symbol, dshquant_code), ...]"""
    from mootdx import consts
    import mootdx.quotes as _mq

    _orig_tqdm = getattr(_mq, "tqdm", None)
    if _orig_tqdm is not None:  # 静音 mootdx 内部的 tqdm 进度条
        _mq.tqdm = lambda it=None, **kw: it if it is not None else []

    out: list[tuple[str, str]] = []
    for market, mk in ((consts.MARKET_SH, "SH"), (consts.MARKET_SZ, "SZ")):
        df = None
        for attempt in range(3):
            try:
                df = client.stocks(market=market)
                break
            except Exception:  # noqa: BLE001
                time.sleep(1.5)
        if df is None or df.empty:
            continue
        for code in df["code"].astype(str):
            if universe == "all":
                out.append((code, f"{code}.{mk}"))
            elif universe == "index":
                if code.startswith("399") or code.startswith("999") or code.startswith("000"):
                    out.append((code, f"{code}.{mk}"))
            else:  # stock
                if code.startswith(STOCK_PREFIX[mk]):
                    out.append((code, f"{code}.{mk}"))
    if _orig_tqdm is not None:
        _mq.tqdm = _orig_tqdm
    # 去重保序
    seen, uniq = set(), []
    for s, c in out:
        if c not in seen:
            seen.add(c)
            uniq.append((s, c))
    return uniq


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def daterange(a: str, b: str):
    d0 = datetime.strptime(a, "%Y-%m-%d").date()
    d1 = datetime.strptime(b, "%Y-%m-%d").date()
    d = d0
    while d <= d1:
        yield d
        d += timedelta(days=1)


def agg_1m_to_5m(out_dir: Path, dates=None) -> dict:
    """把已落盘的 1m 数据（只取 source 以 mootdx 开头的行）本地聚合成 5m。

    省掉第二次全量抓取：240 点/日恰好 = 48×5。
    THS 来源的行（指数/北交所，241 点结构不同）不参与聚合。
    """
    stats = {"days": 0, "codes": 0, "rows": 0}
    zdir = out_dir / FREQ_ZIP["1m"]
    if not zdir.exists():
        return stats
    for zp in sorted(zdir.glob("*.zip")):
        with zipfile.ZipFile(zp) as zf:
            for name in sorted(zf.namelist()):
                if not name.endswith(".parquet"):
                    continue
                day = Path(name).stem
                if dates and day not in dates:
                    continue
                df = pd.read_parquet(io.BytesIO(zf.read(name)))
                if "source" not in df.columns:
                    continue
                m = df[df["source"].astype(str).str.startswith("mootdx")]
                if m.empty:
                    continue
                parts = []
                for code, g in m.groupby("code"):
                    g = g.sort_values("trade_time").reset_index(drop=True)
                    keep = len(g) // 5 * 5
                    if keep < 5:
                        continue
                    g = g.iloc[:keep]
                    gg = g.groupby(g.index // 5)
                    parts.append(pd.DataFrame({
                        "code": code,
                        "trade_time": gg["trade_time"].last(),
                        "open": gg["open"].first(),
                        "high": gg["high"].max(),
                        "low": gg["low"].min(),
                        "close": gg["close"].last(),
                        "volume": gg["volume"].sum(),
                        "amount": None,
                    }))
                if not parts:
                    continue
                five = pd.concat(parts, ignore_index=True)
                n = write_day_zip(out_dir, "5m", day, five, "mootdx_fenshi_prev_agg5m")
                stats["days"] += 1
                stats["codes"] += five["code"].nunique()
                stats["rows"] += n
    return stats


def run(args) -> None:
    out_dir = Path(args.out)
    freq = args.freq
    raw_syms = args.symbols
    if args.symbols_file:
        txt = Path(args.symbols_file).read_text(encoding="utf-8")
        raw_syms = ",".join([raw_syms, txt] if raw_syms else [txt])
    symbols = []
    if raw_syms:
        # 支持逗号/空格/换行分隔；并补零到 6 位（PowerShell 逗号会把 000001 变成整数 1）
        import re

        toks = [t for t in re.split(r"[,\s]+", raw_syms) if t.strip()]
        for t in toks:
            t = t.strip().zfill(6) if t.strip().isdigit() else t.strip()
            if len(t) != 6:
                print(f"  [警告] 代码 '{t}' 不是 6 位，已跳过")
                continue
            mkt = "SH" if t.startswith(("6", "9", "5")) else ("BJ" if t.startswith("92") else "SZ")
            symbols.append((t, f"{t}.{mkt}"))
        # 去重保序
        _seen, _uniq = set(), []
        for s, c in symbols:
            if c not in _seen:
                _seen.add(c)
                _uniq.append((s, c))
        symbols = _uniq
    dates = list(daterange(args.start, args.end))
    src_tag = f"mootdx_fenshi_{args.ohlc}" if freq == "1m" else f"mootdx_fenshi_{args.ohlc}_agg5m"

    client, server = make_client(timeout=args.timeout)
    print(f"服务器: {server}  频率: {freq}  日期: {args.start}..{args.end}"
          f" ({len(dates)} 天)  ohlc={args.ohlc}  workers={args.workers}")
    if not symbols:
        symbols = load_universe(client, args.universe)
        print(f"股票池: {args.universe} → {len(symbols)} 只")
    if args.limit_symbols:
        symbols = symbols[:args.limit_symbols]

    def _fetch_chunk(chunk, day, cli=None):
        c = cli or make_client(server=server, timeout=args.timeout)[0]
        out = []
        for sym, code in chunk:
            try:
                df1 = fetch_symbol_day(c, sym, day, ohlc=args.ohlc)
            except Exception:  # noqa: BLE001
                continue
            if df1.empty:
                continue
            if freq == "1m":
                df1.insert(0, "code", code)
                out.append(df1)
            else:
                df5 = derive_5m(df1)
                if not df5.empty:
                    df5.insert(0, "code", code)
                    out.append(df5)
            if args.sleep:
                time.sleep(args.sleep)
        return out

    workers = max(1, args.workers)
    total = 0
    errors = 0
    for d in dates:
        day = d.strftime("%Y%m%d")
        try:
            existing = read_day_zip(out_dir, freq, day)
            done = set(existing["code"].unique()) if not existing.empty else set()
            todo = [(s, c) for s, c in symbols if c not in done]
            if not todo:
                print(f"  {day}: 无新增（已存在 {len(done)} 只）")
                continue
            # 先用 1 个请求探路：非交易日/整日无数据直接跳过（省掉几百次请求）
            probe = None
            try:
                probe = fetch_symbol_day(client, todo[0][0], day, ohlc=args.ohlc)
            except Exception:  # noqa: BLE001
                client, server = make_client(timeout=args.timeout)
                probe = fetch_symbol_day(client, todo[0][0], day, ohlc=args.ohlc)
            if probe is None or probe.empty:
                print(f"  {day}: 非交易日/无数据，跳过（共 {len(todo)} 只待取）")
                continue
            if workers > 1:
                from concurrent.futures import ThreadPoolExecutor

                chunks = [todo[i::workers] for i in range(workers) if todo[i::workers]]
                srvs = [SERVERS[i % len(SERVERS)] for i in range(len(chunks))]

                def _one(t):
                    ch, srv = t
                    cli = None
                    for _ in range(3):
                        try:
                            cli = make_client(server=srv, timeout=args.timeout)[0]
                            break
                        except Exception:  # noqa: BLE001
                            srv = SERVERS[(SERVERS.index(srv) + 1) % len(SERVERS)]
                    if cli is None:
                        return []
                    return _fetch_chunk(ch, day, cli)

                with ThreadPoolExecutor(max_workers=len(chunks)) as ex:
                    results = list(ex.map(_one, zip(chunks, srvs)))
                rows = [x for r in results for x in r]
            else:
                rows = _fetch_chunk(todo, day, client)
            batch = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
            if batch.empty:
                print(f"  {day}: 无新增（已存在 {len(done)} 只，请求 {len(todo)} 只均无数据）")
                continue
            batch["source"] = src_tag
            n = write_day_zip(out_dir, freq, day, batch, src_tag)
            total += n
            if args.db:
                to_db(freq, batch)
            print(f"  {day}: 新增 {batch['code'].nunique()} 只 / 写入后 {n:,} 行"
                  f"（累计新增 {total:,}）")
        except Exception as e:  # noqa: BLE001
            errors += 1
            print(f"  [跳过] {day}: {type(e).__name__} {str(e)[:80]}")
            try:
                client, server = make_client(timeout=args.timeout)
            except Exception:  # noqa: BLE001
                pass
            continue
    print(f"完成：{freq} 新增 {total:,} 行 / 失败日 {errors} → {out_dir / FREQ_ZIP[freq]}")
    if args.then_agg_5m and freq == "1m":
        print("── 接着本地聚合 5m ──")
        st = agg_1m_to_5m(out_dir)
        print(f"5m 聚合完成：{st['days']} 天 / {st['codes']} 只码次 / {st['rows']:,} 行 "
              f"→ {out_dir / FREQ_ZIP['5m']}")
    return errors


def main() -> None:
    ap = argparse.ArgumentParser(description="mootdx 历史分时 → DSHQuant 分钟数据")
    ap.add_argument("--start", required=False, default=None, help="开始日期 YYYY-MM-DD")
    ap.add_argument("--end", required=False, default=None, help="结束日期 YYYY-MM-DD")
    ap.add_argument("--symbols", default=None, help="逗号分隔代码，如 600036,000001")
    ap.add_argument("--symbols-file", default=None, help="代码文件（逗号/空格/换行分隔）")
    ap.add_argument("--universe", choices=["stock", "index", "all"], default="stock")
    ap.add_argument("--freq", choices=["1m", "5m"], default="1m")
    ap.add_argument("--ohlc", choices=["prev", "flat"], default="prev",
                    help="prev=用上一分钟价近似开盘(默认)；flat=开高低收全等于分时价")
    ap.add_argument("--out", default=str(DOWNLOAD_DIR))
    ap.add_argument("--db", action="store_true", help="同时写入 minute.db")
    ap.add_argument("--agg-5m", action="store_true",
                    help="不发请求：把已落盘 1m 本地聚合成 5m（只处理 mootdx 来源）")
    ap.add_argument("--then-agg-5m", action="store_true",
                    help="抓完 1m 后自动接着本地聚合成 5m（供监管循环串起来用）")
    ap.add_argument("--limit-symbols", type=int, default=None)
    ap.add_argument("--workers", type=int, default=1, help="并行线程数（每线程一个连接，建议≤8）")
    ap.add_argument("--sleep", type=float, default=0.0, help="每只间隔秒数（限速）")
    ap.add_argument("--timeout", type=int, default=10)
    ap.add_argument("--list-server", action="store_true")
    args = ap.parse_args()

    if args.list_server:
        import socket
        for ip, port in SERVERS:
            t0 = time.time()
            try:
                s = socket.create_connection((ip, port), timeout=4)
                s.close()
                print(f"OK   {ip}:{port}  {(time.time()-t0)*1000:.0f}ms")
            except Exception as e:  # noqa: BLE001
                print(f"FAIL {ip}:{port}  {type(e).__name__}")
        return
    if args.agg_5m:
        st = agg_1m_to_5m(Path(args.out))
        print(f"本地聚合 5m：{st['days']} 天 / {st['codes']} 只码次 / {st['rows']:,} 行 "
              f"→ {Path(args.out) / FREQ_ZIP['5m']}")
        return
    if not args.start or not args.end:
        args.start = args.start or args.end or _date.today().isoformat()
        args.end = args.end or args.start
    errors = run(args)
    # 有失败日 → 非 0 退出，交给上层监管循环重试（断点续跑，安全）
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
