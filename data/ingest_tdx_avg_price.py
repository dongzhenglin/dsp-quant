# -*- coding: utf-8 -*-
r"""data/ingest_tdx_avg_price.py — 通达信 880003「平均股价」日线入库

■ 为什么需要这个脚本（2026-11-28 业主指令）
  业主：「通过通达信金融终端下载 880003 平均股价数据到 dsh quant，替换掉原来的
  A股平均股价（本地自算·等权算术平均），不需要本地自己计算。」
  ⇒ 全A 平均股价的唯一展示口径改为**通达信金融终端 880003「平均股价」**原始收盘，
    不再由 data/build_avg_price.py 本地自算（本地 4 条候选规则只保留给行业板块维度与对照）。

■ 口径实证（2026-11-28 本机实测，脚本 --verify 可复跑）
  880003 是通达信内置的「平均股价」板块指数，数值≈全A 个股收盘价的**等权算术平均**：
    2026-11-27 880003 收盘 = 22.13
    同日 bars.db 全部 A 股（含北交所，证券代码 6 位数字+.SH/.SZ/.BJ）不复权收盘价均值 = 22.1317
    ⇒ 偏差 0.002%（金额 0.0017 元）。同日本地 avg_price_daily.avg_price_simple = 21.60，
      偏差 2.4% 来自「本地自算要求当日有已知流通股本」（5,518 只）而 880003 纳入全部有价
      A 股（5,562 只）——不是行情差异。
  历史起点：880003 在本机终端里**只到 2011-10-19**（指数发布日；再早的日线终端不提供）。

■ 数据来源（唯一）
  通达信金融终端安装目录：`<TDX>/vipdoc/sh/lday/sh880003.day`
    · `.day` 记录 32 字节：date(u32 YYYYMMDD), open/high/low/close(u32, 价格×100),
      amount(f32), volume(u32), reserved(u32)（与 data/backfill_valuation_derived.py 同一格式）
    · 终端「盘后数据下载」或打开 880003 K 线后落盘；本脚本只读，不启动/不修改终端。
    · 路径候选见 config/params.yaml::tdx_avg_price.files（缺省见 DEFAULT_CONFIG），
      支持 %ENV% 与 * 通配；同时认环境变量 DSHQ_TDX_VIPDOC（vipdoc 根目录）。

■ 产物（写进 data/cache/avg_price.db，与本地口径同库，便于逐日对照）
    tdx_avg_price(date TEXT PK, close REAL NOT NULL, open, high, low, volume, amount,
                  src, built_at)
    tdx_avg_price_meta(k, v) —— tdx_code / tdx_name / tdx_market / tdx_source_file /
                                tdx_source_sha1 / tdx_source_mtime / tdx_parser /
                                tdx_rows / tdx_range_start / tdx_range_end / tdx_built_at / tdx_note
  读侧（页面/接口）：data/build_avg_price.py::load_tdx_series / tdx_status / load_pack
    → /api/live/avg_price（data_source='tdx'）。

■ 用法
    python data/ingest_tdx_avg_price.py                  # 自动找候选文件（取 mtime 最新）
    python data/ingest_tdx_avg_price.py --file <路径>     # 指定 .day 文件
    python data/ingest_tdx_avg_price.py --status          # 只看库内现状（不入库）
    python data/ingest_tdx_avg_price.py --candidates      # 打印候选路径与是否存在
    python data/ingest_tdx_avg_price.py --dry-run         # 解析并校验，不写库
    python data/ingest_tdx_avg_price.py --replace         # 先清空 tdx_avg_price 再写入
    python data/ingest_tdx_avg_price.py --verify          # 与本地等权/市值加权逐日对照
    python data/ingest_tdx_avg_price.py --allow-missing   # 日链用：找不到文件按成功退出
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sqlite3
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  库路径统一走规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）

OUT_DB = CACHE_DIR / "avg_price.db"
BARS_DB = CACHE_DIR / "bars.db"

# 缺省配置（可被 config/params.yaml::tdx_avg_price 覆盖；缺失不崩溃）
DEFAULT_CONFIG = {
    "enabled": True,
    "code": "880003",
    "name": "A股平均股价",
    "market": "SH",
    "files": [
        "C:/new_tdx64/vipdoc/sh/lday/sh880003.day",
        "C:/new_tdx/vipdoc/sh/lday/sh880003.day",
        "%DSHQ_TDX_VIPDOC%/sh/lday/sh880003.day",
        "D:/DEEPSEEK/datatool/data/vipdoc/sh/lday/sh880003.day",
    ],
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tdx_avg_price (
    date   TEXT PRIMARY KEY,   -- 交易日 YYYY-MM-DD
    close  REAL NOT NULL,      -- 通达信 880003 收盘（A股平均股价，元/股）
    open   REAL, high REAL, low REAL,
    volume REAL,               -- 终端原始成交量字段（880003 为全A汇总，单位=手，未换算）
    amount REAL,               -- 终端原始成交额（元）
    src    TEXT,               -- 来源文件（文件名），便于回溯
    built_at TEXT
);
CREATE TABLE IF NOT EXISTS tdx_avg_price_meta (k TEXT PRIMARY KEY, v TEXT);
"""


# ══════════════════════════════════════════════════════════════════
# 配置 / 候选文件
# ══════════════════════════════════════════════════════════════════
def load_config() -> dict:
    """读 config/params.yaml::tdx_avg_price（缺席 → DEFAULT_CONFIG，不崩）"""
    cfg = dict(DEFAULT_CONFIG)
    cfg["files"] = list(DEFAULT_CONFIG["files"])
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            blk = d.get("tdx_avg_price")
            if not isinstance(blk, dict):
                blk = ((d.get("data") or {}) if isinstance(d.get("data"), dict) else {}).get(
                    "tdx_avg_price") or {}
            for k in ("enabled", "code", "name", "market"):
                if blk.get(k) is not None:
                    cfg[k] = blk[k]
            if isinstance(blk.get("files"), list) and blk["files"]:
                cfg["files"] = [str(x) for x in blk["files"]]
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 读取 tdx_avg_price 配置失败（用缺省）: {str(e)[:80]}")
    return cfg


def _expand(pattern: str) -> str:
    """展开 %VAR% / $VAR 环境变量（Windows）"""
    return os.path.expandvars(str(pattern))


def candidates(cfg: dict = None) -> list:
    """候选文件（存在且非空），按修改时间降序 —— 终端与 datatool 归档同时存在时取最新。"""
    cfg = cfg or load_config()
    hits = []
    seen = set()
    for pat in cfg.get("files") or []:
        for h in sorted(glob.glob(_expand(pat))):
            try:
                st = Path(h).stat()
            except OSError:
                continue
            if not Path(h).is_file() or st.st_size < 32:
                continue
            key = str(Path(h).resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            hits.append((str(Path(h)), st.st_mtime, st.st_size))
    hits.sort(key=lambda x: x[1], reverse=True)
    return hits


# ══════════════════════════════════════════════════════════════════
# 解析 / 清洗
# ══════════════════════════════════════════════════════════════════
def parse_day_file(path: Path) -> dict:
    """解析通达信 .day（32 字节/条）→ {rows, dropped, bytes, parser}

    rows = [{"date","open","high","low","close","volume","amount"}]（按日升序、同日取后者）
    ★价格字段是 uint32（×100），不是 float —— 用错格式会得到 0 或天文数字。
    """
    raw = Path(path).read_bytes()
    n = len(raw) // 32
    tail = len(raw) % 32
    rows, dropped = {}, 0
    for i in range(n):
        d, o, h, l, c, amt, vol, _res = struct.unpack(
            "<IIIIIfII", raw[i * 32:(i + 1) * 32])
        if not (19900101 <= d <= 21001231):
            dropped += 1
            continue
        ds = str(d)
        iso = "%s-%s-%s" % (ds[:4], ds[4:6], ds[6:8])
        # 价格字段 ×100；0 价视为坏记录（停牌日终端一般不写 0，写了就不纳入均值）
        if c <= 0:
            dropped += 1
            continue
        rows[iso] = {
            "date": iso,
            "open": o / 100.0 if o > 0 else None,
            "high": h / 100.0 if h > 0 else None,
            "low": l / 100.0 if l > 0 else None,
            "close": c / 100.0,
            "volume": float(vol) if vol else None,
            "amount": float(amt) if amt == amt else None,
        }
    out = [rows[k] for k in sorted(rows)]
    return {"rows": out, "dropped": dropped, "tail_bytes": tail,
            "file_bytes": len(raw), "parser": "tdx-lday-v1"}


def _sha1(path: Path) -> str:
    h = hashlib.sha1()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate(parsed: dict) -> dict:
    """结构校验：非空、日期升序、末日不晚于今天、收盘价量级合理（0.1~10000 元）。"""
    rows = parsed.get("rows") or []
    if not rows:
        return {"ok": False, "error": "解析后 0 条有效记录（不是通达信 .day 或文件损坏）"}
    dates = [r["date"] for r in rows]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        return {"ok": False, "error": "日期非严格升序或存在重复"}
    today = datetime.now().strftime("%Y-%m-%d")
    if dates[-1] > today:
        return {"ok": False, "error": f"末日 {dates[-1]} 晚于今天 {today}（文件被篡改/格式不符）"}
    closes = [r["close"] for r in rows]
    if not all(0.1 <= c <= 10000 for c in closes):
        return {"ok": False, "error": "收盘价量级异常（不在 0.1~10000 元），疑似价格字段格式不符"}
    return {"ok": True, "rows": len(rows), "range_start": dates[0], "range_end": dates[-1],
            "close_last": closes[-1], "dropped": int(parsed.get("dropped") or 0),
            "tail_bytes": int(parsed.get("tail_bytes") or 0)}


# ══════════════════════════════════════════════════════════════════
# 入库 / 读取
# ══════════════════════════════════════════════════════════════════
def _open() -> sqlite3.Connection:
    OUT_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(OUT_DB), timeout=120)
    con.executescript(_SCHEMA)
    return con


# ★与 data/ingest_ths_avg_price.py 同口径：只读连接走 data/ro_connect.py 守卫
#   （云盘占位/immutable 候选），import 失败时保守地只试 mode=ro。
try:
    from data.ro_connect import ro_suffixes as _ro_suffixes
except Exception:                                            # pragma: no cover
    def _ro_suffixes(_db, **_kw):
        return ("?mode=ro", ""), "ro_connect 不可用 ⇒ 只试 mode=ro"


def _ro(db: Path) -> sqlite3.Connection:
    uri = Path(db).resolve().as_uri()
    last = None
    for suffix in _ro_suffixes(db)[0]:
        con = None
        try:
            con = sqlite3.connect(uri + suffix, uri=True, timeout=30) if suffix \
                else sqlite3.connect(str(db), timeout=30)
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return con
        except Exception as e:  # noqa: BLE001
            last = e
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    raise last


def load_status() -> dict:
    """库里现有 880003 序列概况（无库/无表 → available=False）"""
    out = {"available": False, "rows": 0, "range_start": None, "range_end": None,
           "meta": {}, "db": str(OUT_DB)}
    if not OUT_DB.exists():
        return out
    try:
        con = _ro(OUT_DB)
    except Exception:
        return out
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "tdx_avg_price" not in tabs:
            return out
        n, d0, d1 = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM tdx_avg_price").fetchone()
        out.update({"available": bool(n), "rows": int(n or 0),
                    "range_start": d0, "range_end": d1})
        if "tdx_avg_price_meta" in tabs:
            out["meta"] = {str(k): str(v) for k, v in
                           con.execute("SELECT k, v FROM tdx_avg_price_meta").fetchall()}
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


def ingest(path: Path, replace: bool = False, dry_run: bool = False, cfg: dict = None) -> dict:
    """解析并写库（幂等：INSERT OR REPLACE；--replace 先清表）。"""
    cfg = cfg or load_config()
    t0 = time.time()
    parsed = parse_day_file(Path(path))
    chk = validate(parsed)
    if not chk.get("ok"):
        return {"ok": False, "error": chk.get("error"), "file": str(path)}
    rows = parsed["rows"]
    built_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    info = {
        "ok": True, "file": str(path), "parser": parsed["parser"],
        "rows": chk["rows"], "range_start": chk["range_start"], "range_end": chk["range_end"],
        "close_last": chk["close_last"], "dropped": chk["dropped"],
        "tail_bytes": chk["tail_bytes"], "sha1": _sha1(Path(path)),
        "file_mtime": datetime.fromtimestamp(
            Path(path).stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed": round(time.time() - t0, 2),
    }
    if dry_run:
        info["dry_run"] = True
        return info

    con = _open()
    try:
        if replace:
            con.execute("DELETE FROM tdx_avg_price")
        con.executemany(
            "INSERT OR REPLACE INTO tdx_avg_price "
            "(date,close,open,high,low,volume,amount,src,built_at) VALUES (?,?,?,?,?,?,?,?,?)",
            [(r["date"], r["close"], r["open"], r["high"], r["low"],
              r["volume"], r["amount"], Path(path).name, built_at) for r in rows])
        n, d0, d1 = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM tdx_avg_price").fetchone()
        meta = {
            "tdx_code": str(cfg.get("code") or DEFAULT_CONFIG["code"]),
            "tdx_name": str(cfg.get("name") or DEFAULT_CONFIG["name"]),
            "tdx_market": str(cfg.get("market") or DEFAULT_CONFIG["market"]),
            "tdx_source_file": str(path),
            "tdx_source_sha1": info["sha1"],
            "tdx_source_mtime": info["file_mtime"],
            "tdx_parser": parsed["parser"],
            "tdx_rows": str(int(n or 0)),
            "tdx_range_start": str(d0), "tdx_range_end": str(d1),
            "tdx_built_at": built_at,
            "tdx_note": ("通达信金融终端内置板块指数 880003「平均股价」，由终端本地日线文件 "
                         "vipdoc/sh/lday/sh880003.day 解析入库；数值≈全A个股不复权收盘价的等权"
                         "算术平均（含北交所，仅要求当日有价），替代原「本地自算·等权算术平均」"
                         "展示口径。"),
        }
        con.executemany("INSERT OR REPLACE INTO tdx_avg_price_meta VALUES (?,?)", list(meta.items()))
        con.commit()
    finally:
        con.close()

    info.update({"db_rows": int(n or 0), "db_range_start": str(d0), "db_range_end": str(d1)})
    return info


# ══════════════════════════════════════════════════════════════════
# 校验（与本地口径 / bars.db 逐日对照）
# ══════════════════════════════════════════════════════════════════
def _local_series() -> dict:
    """avg_price_daily → {date: (avg_price, avg_price_simple, n_stocks)}"""
    out = {}
    if not OUT_DB.exists():
        return out
    try:
        con = _ro(OUT_DB)
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "avg_price_daily" not in tabs:
            return {}
        cols = {r[1] for r in con.execute("PRAGMA table_info(avg_price_daily)").fetchall()}
        simple = "avg_price_simple" if "avg_price_simple" in cols else "avg_price"
        for d, f, s, n in con.execute(
                f"SELECT date, avg_price, {simple}, n_stocks FROM avg_price_daily ORDER BY date"):
            out[str(d)] = (float(f) if f is not None else None,
                           float(s) if s is not None else None, int(n or 0))
    except Exception:
        return out
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


def verify(tail: int = 10) -> dict:
    """880003 vs 本地等权（simple）/流通加权（float）逐日对照 + bars.db 末日横截面复算。"""
    st = load_status()
    if not st.get("available"):
        return {"ok": False, "error": "tdx_avg_price 为空（先运行本脚本入库）"}
    con = _ro(OUT_DB)
    try:
        tdx = con.execute(
            "SELECT date, close FROM tdx_avg_price ORDER BY date").fetchall()
    finally:
        con.close()
    local = _local_series()
    pairs = [(str(d), float(c), local[str(d)]) for d, c in tdx if str(d) in local]
    diffs = [(t - l[1]) for _, t, l in pairs if l[1] is not None]          # noqa: E741
    pcts = [(t / l[1] - 1) * 100 for _, t, l in pairs if l[1]]
    ad = sorted(abs(x) for x in diffs)
    ap = sorted(abs(x) for x in pcts)
    n = len(diffs)
    out = {
        "ok": True, "code": st["meta"].get("tdx_code") or "880003",
        "rows": st["rows"], "range_start": st["range_start"], "range_end": st["range_end"],
        "overlap_n": n,
        "diff_abs_mean": round(sum(ad) / n, 6) if n else None,
        "diff_pct_abs_mean": round(sum(ap) / n, 4) if n else None,
        "diff_pct_abs_max": round(ap[-1], 4) if n else None,
        "last_date": pairs[-1][0] if pairs else None,
        "last_tdx": pairs[-1][1] if pairs else None,
        "last_local_simple": pairs[-1][2][1] if pairs else None,
        "last_local_float": pairs[-1][2][0] if pairs else None,
    }
    # bars.db 横截面独立复算：全部 6 位代码 A 股（含 BJ）不复权收盘均值
    try:
        if BARS_DB.exists() and pairs:
            d = pairs[-1][0]
            con = _ro(BARS_DB)
            try:
                rows = con.execute(
                    "SELECT code, close FROM daily_bar WHERE date=? AND adjust='none'",
                    (d,)).fetchall()
            finally:
                con.close()
            import re
            rx = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
            vals = [float(v) for c, v in rows if rx.match(str(c)) and v]
            if vals:
                out["bars_same_day"] = d
                out["bars_n"] = len(vals)
                out["bars_mean"] = round(sum(vals) / len(vals), 4)
                out["bars_diff"] = round(float(pairs[-1][1]) - sum(vals) / len(vals), 4)
                out["bars_diff_pct"] = round(
                    (float(pairs[-1][1]) / (sum(vals) / len(vals)) - 1) * 100, 4)
    except Exception as e:  # noqa: BLE001
        out["bars_error"] = str(e)[:80]
    out["tail"] = [{"date": d, "tdx": round(t, 4),
                    "local_simple": (round(l[1], 4) if l[1] is not None else None),
                    "local_float": (round(l[0], 4) if l[0] is not None else None)}
                   for d, t, l in pairs[-max(1, int(tail)):]]
    return out


# ══════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════
def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="通达信 880003（平均股价）日线入库")
    ap.add_argument("--file", default=None, help="指定 .day 文件")
    ap.add_argument("--status", action="store_true", help="只打印库内现状，不入库")
    ap.add_argument("--candidates", action="store_true", help="打印候选文件与是否存在")
    ap.add_argument("--dry-run", action="store_true", help="解析并校验，但不写库")
    ap.add_argument("--replace", action="store_true", help="先清空 tdx_avg_price 再写入")
    ap.add_argument("--verify", action="store_true", help="与本地口径对照（含 bars.db 末日横截面复算）")
    ap.add_argument("--tail", type=int, default=10, help="--verify 尾部明细行数（默认 10）")
    ap.add_argument("--allow-missing", action="store_true",
                    help="自动找候选文件失败时按成功退出（日链用：终端没装/没下载就跳过）")
    args = ap.parse_args()

    cfg = load_config()
    if args.status:
        st = load_status()
        print(f"库：{st['db']}")
        if not st["available"]:
            print("880003 序列：**未接入**（无 tdx_avg_price 表或表为空）")
            print("接入方式：通达信终端下载 880003 日线后执行 "
                  "python data/ingest_tdx_avg_price.py --file <路径>")
            return 0
        print(f"880003 序列：{st['rows']} 行｜{st['range_start']} ~ {st['range_end']}")
        for k in ("tdx_code", "tdx_name", "tdx_market", "tdx_source_file", "tdx_source_mtime",
                  "tdx_parser", "tdx_built_at"):
            if st["meta"].get(k):
                print(f"  {k} = {st['meta'][k]}")
        return 0

    if args.candidates:
        print("候选文件（config/params.yaml::tdx_avg_price.files，按 mtime 降序）：")
        for pat in cfg.get("files") or []:
            hs = sorted(glob.glob(_expand(pat)))
            print(f"  [{'有' if hs else '无'}] {pat}")
            for h in hs:
                try:
                    st = Path(h).stat()
                except OSError:
                    continue
                print(f"        → {h}  ({st.st_size} B, mtime "
                      f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M:%S})")
        hits = candidates(cfg)
        if not hits:
            print("  （没有任何候选文件存在）")
        return 0

    if args.verify:
        res = verify(args.tail)
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0 if res.get("ok") else 1

    target = args.file
    if not target:
        found = candidates(cfg)
        if not found:
            if args.allow_missing:
                print("[880003] 未找到通达信终端日线文件 → 跳过（不影响日链；"
                      "接入方式见 docs/通达信880003平均股价接入_20261128.md）")
                return 0
            print("未找到 880003 数据文件。请在【通达信金融终端】里下载 880003 日线，然后：")
            print("  python data/ingest_tdx_avg_price.py --file <vipdoc/sh/lday/sh880003.day>")
            print("（也可用 --candidates 看候选路径；或设 DSHQ_TDX_VIPDOC 指向 vipdoc 根）")
            return 2
        target = found[0][0]
        if len(found) > 1:
            print(f"[880003] 候选 {len(found)} 个，取 mtime 最新：{target}")

    res = ingest(Path(target), replace=args.replace, dry_run=args.dry_run, cfg=cfg)
    if not res.get("ok"):
        print(f"[880003] 失败：{res.get('error')}")
        return 1
    if res.get("dry_run"):
        print(f"[880003] dry-run：{res['rows']} 行 {res['range_start']} ~ {res['range_end']}"
              f"｜末日 {res['close_last']} 元｜丢弃 {res['dropped']} 条｜{res['elapsed']}s")
        return 0
    print(f"[880003] 入库完成：{res['rows']} 行 {res['range_start']} ~ {res['range_end']}"
          f"｜末日 {res['close_last']} 元｜库内 {res['db_rows']} 行｜"
          f"文件 {res['file_mtime']}｜{res['elapsed']}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
