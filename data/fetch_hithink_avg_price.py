# -*- coding: utf-8 -*-
"""data/fetch_hithink_avg_price.py — 用同花顺金融数据服务（hithink-finance）重建「A股平均股价」

■ 背景（2026-09-30 实证）
  同花顺 830000「A股平均股价」是客户端内部统计指数（市场 URSI），**公开数据服务不提供**：
    · hithink-finance（fuyao）：a-share-index 全集 1431 个指数、4 个同花顺指数目录（848 条）、
      标的检索、以及 830000.URSI/.TI/.SH/.SZ/.BJ/裸码 的快照与历史，全部无此码（code=1002 Unknown thscode）；
    · 远端 llms-full.txt（301 KB 契约全文）里没有「830000 / 平均股价」字样；
    · d.10jqka.com.cn 的 hs_/bk_/zs_ 命名空间亦无（见 docs/平均股价（同花顺830000）.md 的实测记录）。
  → 想拿到 830000 的**原始点位**，只能让同花顺 PC 客户端把历史落成本地文件
    （data/ingest_ths_avg_price.py 通道）。

■ 但 hithink-finance 提供了**它的构成口径**：全市场日K（Market Dumps）
  GET /api/dump/market-dumps/daily-k/download-url  → 全 A 股约 10 年、未复权日K（~1030 万行 Parquet）。
  用它对全部 A 股收盘价做**等权算术平均**，即 830000 的口径（2026-09-30 同日实证）：

      hithink-finance 全市场 dump 等权平均 = 27.5317
      同花顺客户端 830000（自选缓存实测）  = 27.4980   差 +0.12%
      本机 bars.db 全 A 等权平均            = 27.4144   差 −0.30%（口径/价格源差异）

  对照：本库原用的**流通市值加权**口径 = 13.1483，与 830000 相差 −52% —— 二者**不是同一个指标**。

■ 产物（写进 DSHQuant，供页面/接口/研究消费）
  data/cache/hithink/market-daily-k-<YYYYMMDD>.parquet   全市场日K 原始 dump（未复权）
  data/cache/ths_avg_price_rebuild.csv                   重建序列（date,n_stocks,avg_price,...）
  data/cache/avg_price.db
      ths_avg_price_rebuild(date, avg_price, n_stocks, median, avg_shsz, avg_bj, src, built_at)
      ths_avg_price_rebuild_meta(k, v)                   口径/来源/校验锚点/区间

  ★ 本表是**按 830000 口径重建**的序列（来源：hithink-finance 全市场日K dump），
    不是同花顺客户端里 830000 的原始点位；两者实测差 +0.12%（2026-09-30）。
    要原始点位请用 data/ingest_ths_avg_price.py（客户端导出文件通道），该表不受影响。

■ 用法
    python data/fetch_hithink_avg_price.py              # 增量：dump 复用本地文件，重算序列并入库
    python data/fetch_hithink_avg_price.py --refresh    # 强制重新下载 dump
    python data/fetch_hithink_avg_price.py --status     # 只看库内现状
    python data/fetch_hithink_avg_price.py --dry-run    # 只算不落库
    python data/fetch_hithink_avg_price.py --with-10d   # 额外拉近 10 日增量 dump（当日补齐）

■ 配置（config/params.yaml → hithink_avg_price，整段可省略；缺失不崩溃）
    hithink_avg_price:
      enabled: true
      dump_dir: data/cache/hithink
      series_csv: data/cache/ths_avg_price_rebuild.csv
      db: data/cache/avg_price.db
      keep_parquet: true
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)                      # 国内源直连

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

VENDOR_PY = BASE / "vendor" / "hithink-finance" / "python"
FUYAO_BASE = "https://fuyao.aicubes.cn"
ANCHOR_DATE = "2026-09-30"                        # 客户端 830000 实测锚点
ANCHOR_VALUE = 27.498
ANCHOR_SOURCE = r"C:\同花顺软件\同花顺\同花顺\阿诺酷林\SelfStockInfo.json（830000 P=27.498 T=20260930）"

DEFAULT_CONFIG = {
    "enabled": True,
    "dump_dir": "data/cache/hithink",
    "series_csv": "data/cache/ths_avg_price_rebuild.csv",
    "db": "data/cache/avg_price.db",
    "keep_parquet": True,
    "weight": "equal",                            # equal = 830000 口径（等权算术平均）
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ths_avg_price_rebuild (
    date      TEXT PRIMARY KEY,   -- 交易日 YYYY-MM-DD
    avg_price REAL NOT NULL,      -- 全 A 收盘价等权算术平均（元/股）＝ 同花顺 830000 口径
    n_stocks  INTEGER,            -- 当日纳入股票数
    median    REAL,               -- 中位数（对照）
    avg_shsz  REAL,               -- 仅沪深（对照）
    avg_bj    REAL,               -- 仅北交所（对照）
    src       TEXT,
    built_at  TEXT
);
CREATE TABLE IF NOT EXISTS ths_avg_price_rebuild_meta (k TEXT PRIMARY KEY, v TEXT);
"""


# ══════════════════════════════════════════════════════════════════
# 配置 / 凭据
# ══════════════════════════════════════════════════════════════════
def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            blk = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("hithink_avg_price") or {}
            for k, v in blk.items():
                if v is not None:
                    cfg[k] = v
    except Exception as exc:                      # noqa: BLE001
        print(f"[warn] 读取 hithink_avg_price 配置失败（用缺省）: {str(exc)[:80]}")
    return cfg


def api_key() -> str | None:
    if str(VENDOR_PY) not in sys.path:
        sys.path.insert(0, str(VENDOR_PY))
    try:
        from marketdb.credentials import resolve_api_key
        return resolve_api_key()
    except Exception as exc:                      # noqa: BLE001
        print(f"[warn] 凭据解析失败: {str(exc)[:80]}")
        return None


def _get(url_path: str, key: str, params: dict | None = None, timeout: int = 60) -> dict:
    import requests
    r = requests.get(FUYAO_BASE + url_path, headers={"X-api-key": key},
                     params=params or {}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def download_dump(dump: str, out_dir: Path, key: str, refresh: bool = False) -> Path:
    """拉全市场日K dump；同名文件 24h 内且非 refresh 时直接复用。预签名 URL 只走内存。"""
    out = out_dir / f"market-{dump}-{datetime.now():%Y%m%d}.parquet"
    if out.exists() and not refresh and (time.time() - out.stat().st_mtime) < 24 * 3600:
        print(f"[dump] 复用 {out}（{out.stat().st_size / 1e6:.1f} MB）")
        return out
    body = _get(f"/api/dump/market-dumps/{dump}/download-url", key)
    if body.get("code") != 0:
        raise RuntimeError(f"签名失败 code={body.get('code')} message={body.get('message')}")
    signed = (body.get("data") or {}).get("presigned_url")
    if not signed:
        raise RuntimeError("签名响应里没有 presigned_url")
    import requests
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.part")
    total, t0 = 0, time.time()
    with requests.get(signed, stream=True, timeout=600) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                total += len(chunk)
    tmp.replace(out)
    print(f"[dump] 下载完成 {out}  {total / 1e6:.1f} MB  {time.time() - t0:.0f}s")
    return out


# ══════════════════════════════════════════════════════════════════
# 计算
# ══════════════════════════════════════════════════════════════════
def build_series(parquet: Path, extra: list[Path] | None = None) -> pd.DataFrame:
    """全市场日K → 逐日「A股平均股价」（等权算术平均，830000 口径）

    ★ date_ms 是 Asia/Shanghai 零点，必须按上海时区取日期，否则整体差一天。
    """
    frames = [pd.read_parquet(parquet)]
    for p in extra or []:
        if p and Path(p).exists() and Path(p) != Path(parquet):
            frames.append(pd.read_parquet(p))
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates(subset=["thscode", "date_ms"], keep="last")
    # date_ms 是 Asia/Shanghai 零点（epoch 毫秒）→ 直接加 8 小时再取日期，比 tz_convert 快一个量级
    df["date"] = pd.to_datetime(df["date_ms"] + 8 * 3600 * 1000, unit="ms").dt.strftime("%Y-%m-%d")
    px = df[["date", "thscode", "close_price"]].dropna()
    px = px[px["close_price"] > 0]
    g = px.groupby("date")["close_price"]
    out = pd.DataFrame({
        "avg_price": g.mean(),
        "n_stocks": g.size(),
        "median": g.median(),
    })
    shsz = px[px["thscode"].str.contains(r"\.(?:SH|SZ)$", regex=True)].groupby("date")["close_price"].mean()
    bj = px[px["thscode"].str.contains(r"\.BJ$", regex=True)].groupby("date")["close_price"].mean()
    out["avg_shsz"] = out.index.map(shsz)
    out["avg_bj"] = out.index.map(bj)
    out = out.reset_index().sort_values("date").reset_index(drop=True)
    out["src"] = f"hithink-finance dump({parquet.name})"
    out["built_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return out


def summarize(df: pd.DataFrame) -> dict:
    last = df.iloc[-1]
    info = {
        "rows": int(len(df)),
        "start": str(df["date"].iloc[0]),
        "end": str(df["date"].iloc[-1]),
        "last_avg": round(float(last["avg_price"]), 4),
        "last_n": int(last["n_stocks"]),
    }
    row = df[df["date"] == ANCHOR_DATE]
    if len(row):
        v = float(row.iloc[0]["avg_price"])
        info["anchor"] = {"date": ANCHOR_DATE, "ths_830000": ANCHOR_VALUE,
                          "rebuild": round(v, 4), "diff": round(v - ANCHOR_VALUE, 4),
                          "diff_pct": round((v / ANCHOR_VALUE - 1) * 100, 3)}
    return info


# ══════════════════════════════════════════════════════════════════
# 落库
# ══════════════════════════════════════════════════════════════════
def write_db(df: pd.DataFrame, db: Path, info: dict) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db), timeout=60)
    try:
        con.executescript(_SCHEMA)
        rows = df[["date", "avg_price", "n_stocks", "median", "avg_shsz", "avg_bj",
                   "src", "built_at"]].itertuples(index=False, name=None)
        con.execute("DELETE FROM ths_avg_price_rebuild")
        con.executemany("INSERT OR REPLACE INTO ths_avg_price_rebuild VALUES (?,?,?,?,?,?,?,?)", rows)
        meta = {
            "ths_code": "830000",
            "ths_name": "A股平均股价（等权口径重建）",
            "ths_market": "URSI",
            "derivation": "全 A 股未复权收盘价的等权算术平均（= 同花顺 830000 口径，实测差 +0.12%）",
            "source": "hithink-finance Market Dumps · /api/dump/market-dumps/daily-k（未复权日K）",
            "not_the_index": "本表为按 830000 口径重建的序列，非同花顺客户端 830000 原始点位；原始点位走 data/ingest_ths_avg_price.py",
            "anchor_date": ANCHOR_DATE,
            "anchor_value": str(ANCHOR_VALUE),
            "anchor_rebuild": str(info.get("anchor", {}).get("rebuild")),
            "anchor_diff_pct": str(info.get("anchor", {}).get("diff_pct")),
            "anchor_source": ANCHOR_SOURCE,
            "rows": str(info["rows"]),
            "range_start": info["start"],
            "range_end": info["end"],
            "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        con.executemany("INSERT OR REPLACE INTO ths_avg_price_rebuild_meta VALUES (?,?)", list(meta.items()))
        con.commit()
    finally:
        con.close()


def load_rebuild_series(db: Path | None = None) -> list[dict]:
    """读侧：给页面/接口用。返回 [{"d","v","n","median","src"}]（升序），库/表缺失 → []

    形状对齐 data/build_avg_price.py::load_ths_series 的 series 元素（d/v/n/src），
    因此调用方可以「同一条装配线」消费本序列，只在标签里区分口径名。
    """
    db = Path(db) if db else (BASE / DEFAULT_CONFIG["db"])
    try:
        con = sqlite3.connect(str(db), timeout=30)
        try:
            rows = con.execute(
                "select date, avg_price, n_stocks, median, src from ths_avg_price_rebuild order by date"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [{"d": d, "v": v, "n": n, "median": med, "src": src} for d, v, n, med, src in rows]


def status(cfg: dict) -> int:
    db = BASE / cfg["db"]
    if not db.exists():
        print(f"[status] 库不存在: {db}")
        return 0
    con = sqlite3.connect(str(db), timeout=30)
    tabs = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
    if "ths_avg_price_rebuild" not in tabs:
        print("[status] 库里还没有 ths_avg_price_rebuild 表（先跑一次本脚本）")
        con.close()
        return 0
    n, a, b, avg = con.execute(
        "select count(*), min(date), max(date), round(avg(avg_price),4) from ths_avg_price_rebuild").fetchone()
    print(f"[status] ths_avg_price_rebuild: {n} 行  {a} ~ {b}  均值 {avg}")
    print("         最近 5 日:")
    for r in con.execute("select date, round(avg_price,4), n_stocks from ths_avg_price_rebuild order by date desc limit 5"):
        print("           ", r)
    if "ths_avg_price" in tabs:
        k = con.execute("select count(*) from ths_avg_price").fetchone()[0]
        print(f"[status] ths_avg_price（客户端原始点位通道）: {k} 行")
    con.close()
    return 0


# ══════════════════════════════════════════════════════════════════
def main() -> int:
    ap = argparse.ArgumentParser(description="用 hithink-finance 全市场日K重建 A股平均股价（830000 口径）")
    ap.add_argument("--refresh", action="store_true", help="强制重新下载 dump")
    ap.add_argument("--status", action="store_true", help="只看库内现状")
    ap.add_argument("--dry-run", action="store_true", help="只算不落库")
    ap.add_argument("--with-10d", action="store_true", help="额外拉近 10 日增量 dump 并合并")
    args = ap.parse_args()

    cfg = load_config()
    if not cfg.get("enabled", True):
        print("hithink_avg_price.enabled=false，跳过")
        return 0
    if args.status:
        return status(cfg)

    key = api_key()
    if not key:
        print("缺少 API Key —— 配置见 docs/hithink-finance接入说明.md")
        return 2

    dump_dir = BASE / cfg["dump_dir"]
    parquet = download_dump("daily-k", dump_dir, key, refresh=args.refresh)
    extra = []
    if args.with_10d:
        try:
            extra.append(download_dump("daily-k-10d", dump_dir, key, refresh=args.refresh))
        except Exception as exc:                  # noqa: BLE001
            print(f"[warn] 10 日增量 dump 失败（忽略）: {str(exc)[:100]}")

    t0 = time.time()
    df = build_series(parquet, extra)
    info = summarize(df)
    print(f"[build] 序列 {info['rows']} 行  {info['start']} ~ {info['end']}  "
          f"最新 {info['last_avg']}（{info['last_n']} 只）  {time.time() - t0:.1f}s")
    if "anchor" in info:
        a = info["anchor"]
        print(f"[校验] {a['date']}：重建 {a['rebuild']} vs 同花顺 830000 {a['ths_830000']}  "
              f"差 {a['diff']:+.4f} ({a['diff_pct']:+.3f}%)")

    csv_path = BASE / cfg["series_csv"]
    if not args.dry_run:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(csv_path, index=False, encoding="utf-8")
        print(f"[csv]   {csv_path}")
        write_db(df, BASE / cfg["db"], info)
        print(f"[db]    {BASE / cfg['db']}::ths_avg_price_rebuild")
        if not cfg.get("keep_parquet", True):
            for p in [parquet] + extra:
                try:
                    p.unlink()
                    print(f"[clean] 已删除 {p}")
                except OSError:
                    pass
    else:
        print("[dry-run] 不落盘；样例：")
        print(df.tail(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
