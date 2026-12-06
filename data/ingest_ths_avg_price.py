# -*- coding: utf-8 -*-
"""data/ingest_ths_avg_price.py — 同花顺 830000「A股平均股价」日线入库

■ 为什么需要这个脚本（2026-09-30 实测结论）
  同花顺 830000 = 客户端里的 **A股平均股价**（本地配置实证：`[Stock_URSI_T_K] 830000=255:BF4F`，
  板块名 `BF4F=A股平均股价`，市场 `URS=同花顺统计指数`，StockType=`URSI`）。
  它是**同花顺客户端内部统计指数**，公开行情接口一律不对外提供：
    · `d.10jqka.com.cn/v4|v6/line/{market}_{code}/…`：`hs_`（沪深）、`bk_`/`48_`（同花顺板块，
      如 883900）、`zs_`（标准指数，如 1A0001）可用；`ursi_/ur_/urs_/URSI_/zs_/255_/48_/830000`
      全部 404（配 `hexin-v` cookie 亦然）；
    · 同花顺官方数据服务（vendor/hithink-finance，fuyao API）4 个指数目录
      （cn_concept/region/tszs/industry）里没有 830000，`830000.TI/.URSI` 均 Unknown thscode；
    · `q.10jqka.com.cn/zs/detail/code/830000/` 页面前端用的代码就是 `zs_830000`
      （见 `js/q/newq/gn_main_v3.js`），但该页行情恒为 0.00 —— 网页端同样拿不到。
  → 唯一可行路径：**让同花顺 PC 客户端把历史落成本地文件**，本脚本解析入库（纯本地、零网络、零密钥）。

■ 支持的输入格式（自动识别）
  1. 同花顺客户端本地历史文件 hd1.0（`.day` / `.ext`，如
     `C:\\同花顺软件\\同花顺\\同花顺\\history\\index\\day\\830000.day`）——解析复用 data/ths_reader.py
  2. 客户端「数据导出」出来的 CSV / TXT（自动识别编码 UTF-8/BOM/GBK、分隔符 逗号/制表符、
     有无表头；中文列名 日期/收盘/收盘价 或英文 date/close 均可）
  3. Excel（.xlsx/.xls，表头同上）
  4. 最简两列文本 `YYYY-MM-DD,值`（或 `YYYYMMDD,值`）

■ 产物（写进 data/cache/avg_price.db，与本地口径同库，便于逐日对照）
    ths_avg_price(date, close, open, high, low, volume, amount, src, built_at)
    ths_avg_price_meta(k, v)   —— ths_code / ths_name / ths_source_file / ths_source_sha1 /
                                  ths_rows / ths_range_start / ths_range_end / ths_parser / ths_built_at
  读侧（页面/接口）见 data/build_avg_price.py::load_ths_series / load_pack（全A 序列改用 830000，
  本地流通市值加权口径保留为对照列 v_local，校验脚本 data/verify_ths_avg_price.py）。

■ 用法
    python data/ingest_ths_avg_price.py                 # 自动找候选文件（config/params.yaml::ths_avg_price）
    python data/ingest_ths_avg_price.py --file <路径>    # 指定文件（.day/.csv/.txt/.xlsx）
    python data/ingest_ths_avg_price.py --status         # 只看库里现在有什么（不入库）
    python data/ingest_ths_avg_price.py --dry-run        # 解析但不写库
    python data/ingest_ths_avg_price.py --replace        # 先清空 ths_avg_price 再写入（全量覆盖）
    python data/ingest_ths_avg_price.py --candidates     # 打印候选项与是否存在

■ 配置（config/params.yaml → ths_avg_price，整段可省略；缺省值即下面 DEFAULT_CONFIG）
    ths_avg_price:
      enabled: true
      code: "830000"
      name: "A股平均股价"
      market: "URSI"
      files:                       # 候选文件（支持 * 通配、支持 %USERPROFILE% 变量），按修改时间取最新
        - "C:/同花顺软件/同花顺/同花顺/history/index/day/830000.day"
        - "C:/同花顺软件/同花顺/同花顺/history/index/extra/830000.ext"
        - "%USERPROFILE%/Desktop/830000*.*"
        - "%USERPROFILE%/Downloads/830000*.*"
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  库路径统一走规范解析器

OUT_DB = CACHE_DIR / "avg_price.db"

# 缺省配置（可被 config/params.yaml::ths_avg_price 覆盖；缺失不崩溃）
DEFAULT_CONFIG = {
    "enabled": True,
    "code": "830000",
    "name": "A股平均股价",
    "market": "URSI",
    "files": [
        "C:/同花顺软件/同花顺/同花顺/history/index/day/830000.day",
        "C:/同花顺软件/同花顺/同花顺/history/index/extra/830000.ext",
        "%USERPROFILE%/Desktop/830000*.*",
        "%USERPROFILE%/Downloads/830000*.*",
        "%USERPROFILE%/Documents/830000*.*",
    ],
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ths_avg_price (
    date   TEXT PRIMARY KEY,   -- 交易日 YYYY-MM-DD
    close  REAL NOT NULL,      -- 同花顺 830000 收盘（A股平均股价，元/股）
    open   REAL, high REAL, low REAL,
    volume REAL, amount REAL,
    src    TEXT,               -- 来源文件（文件名），便于回溯
    built_at TEXT
);
CREATE TABLE IF NOT EXISTS ths_avg_price_meta (k TEXT PRIMARY KEY, v TEXT);
"""

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_KEYS = ("date", "日期", "交易日", "时间", "trade_date", "day", "datetime")
_CLOSE_KEYS = ("close", "收盘", "收盘价", "均价", "平均股价", "value", "price", "最新价", "收")
_OPEN_KEYS = ("open", "开盘", "开盘价", "开")
_HIGH_KEYS = ("high", "最高", "最高价", "高")
_LOW_KEYS = ("low", "最低", "最低价", "低")
_VOL_KEYS = ("volume", "成交量", "vol", "量")
_AMT_KEYS = ("amount", "成交额", "turnover", "额")


# ══════════════════════════════════════════════════════════════════
# 配置 / 候选文件
# ══════════════════════════════════════════════════════════════════
def load_config() -> dict:
    """读 config/params.yaml 的 ths_avg_price 段（顶层优先，兼容 data.ths_avg_price）；
    缺文件/无 yaml/段缺失 → DEFAULT_CONFIG（不崩）"""
    cfg = dict(DEFAULT_CONFIG)
    cfg["files"] = list(DEFAULT_CONFIG["files"])
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            blk = d.get("ths_avg_price")
            if not isinstance(blk, dict):
                blk = ((d.get("data") or {}) if isinstance(d.get("data"), dict) else {}).get(
                    "ths_avg_price") or {}
            for k in ("enabled", "code", "name", "market"):
                if blk.get(k) is not None:
                    cfg[k] = blk[k]
            if isinstance(blk.get("files"), list) and blk["files"]:
                cfg["files"] = [str(x) for x in blk["files"]]
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 读取 ths_avg_price 配置失败（用缺省）: {str(e)[:80]}")
    return cfg


def _expand(pattern: str) -> str:
    """展开 %USERPROFILE% 等环境变量（Windows）"""
    return os.path.expandvars(str(pattern))


def candidates(cfg: dict) -> list:
    """候选数据文件（去重 + 按修改时间倒序）；只返回**存在**的文件"""
    out, seen = [], set()
    for pat in cfg.get("files") or []:
        for p in sorted(glob.glob(_expand(pat))):
            ap = str(Path(p).resolve())
            if ap in seen or not Path(ap).is_file():
                continue
            seen.add(ap)
            try:
                out.append((ap, Path(ap).stat().st_mtime))
            except OSError:
                continue
    out.sort(key=lambda x: -x[1])
    return [p for p, _ in out]


# ══════════════════════════════════════════════════════════════════
# 解析：三种输入格式 → 统一 DataFrame[date, close, open, high, low, volume, amount]
# ══════════════════════════════════════════════════════════════════
def _pick(cols: list, keys: tuple) -> str | None:
    """在列名里找第一个命中 keys 的列（大小写/空格不敏感，优先完全相等）"""
    norm = {str(c).strip().lower(): c for c in cols}
    for k in keys:
        if k in norm:
            return norm[k]
    for low, orig in norm.items():
        for k in keys:
            if k in low:
                return orig
    return None


def _to_date(v) -> str | None:
    """各种写法 → 'YYYY-MM-DD'（Excel 序列号 / 20260930 / 2026-09-30 / 2026/9/30 / 时间戳）"""
    if v is None:
        return None
    if isinstance(v, (datetime, pd.Timestamp)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    if not s or s.lower() in ("nan", "none", "-"):
        return None
    m = re.match(r"^(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    try:                                   # Excel 序列号（1900 起）
        f = float(s)
        if 20000 < f < 80000:
            return (datetime(1899, 12, 30) + pd.Timedelta(days=f)).strftime("%Y-%m-%d")
        if 1e9 < f < 3e9:                  # 毫秒/秒时间戳
            sec = f / 1000 if f > 1e11 else f
            return datetime.fromtimestamp(sec).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        pass
    return None


def _to_num(v):
    try:
        f = float(str(v).replace(",", "").strip())
        return f if pd.notna(f) else None
    except (TypeError, ValueError):
        return None


def parse_hd1(path: Path) -> pd.DataFrame:
    """同花顺客户端本地 hd1.0 文件（.day/.ext）→ DataFrame"""
    from data import ths_reader as T
    rows = []
    for b in T.iter_bars(path, market="index"):
        rows.append({"date": b["trade_time"], "close": b["close"], "open": b["open"],
                     "high": b["high"], "low": b["low"], "volume": b.get("volume"),
                     "amount": b.get("amount")})
    return pd.DataFrame(rows)


def parse_table(path: Path, sep=None) -> pd.DataFrame:
    """CSV / TXT / Excel → DataFrame（自动编码、分隔符、有无表头）"""
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xls"):
        raw = pd.read_excel(path, header=None, dtype=object)
    else:
        last = None
        raw = None
        for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
            for s in ([sep] if sep else [None, ",", "\t", ";", r"\s+"]):
                try:
                    df = pd.read_csv(path, header=None, dtype=str, encoding=enc,
                                     sep=s, engine="python", skip_blank_lines=True)
                    if df.shape[1] >= 2:
                        raw = df
                        break
                except Exception as e:  # noqa: BLE001
                    last = e
            if raw is not None:
                break
        if raw is None:
            raise RuntimeError(f"无法解析文本文件：{path}（{str(last)[:80]}）")

    # 找表头行：前 5 行里出现「日期/date」等关键字的那一行
    header_i = None
    for i in range(min(5, len(raw))):
        vals = [str(x).strip().lower() for x in raw.iloc[i].tolist()]
        if any(any(k in v for k in _DATE_KEYS) for v in vals) and \
           any(any(k in v for k in _CLOSE_KEYS) for v in vals):
            header_i = i
            break
    if header_i is not None:
        df = raw.iloc[header_i + 1:].copy()
        df.columns = [str(x).strip() for x in raw.iloc[header_i].tolist()]
        c_date = _pick(list(df.columns), _DATE_KEYS)
        c_close = _pick(list(df.columns), _CLOSE_KEYS)
    else:
        # 无表头：按列序猜（第 1 列日期、第 2 列值）
        df = raw.copy()
        df.columns = ["c%d" % i for i in range(df.shape[1])]
        c_date, c_close = "c0", "c1"
    if c_date is None or c_close is None:
        raise RuntimeError(f"找不到日期/收盘列：{path}（列={list(df.columns)[:8]}）")

    out = pd.DataFrame({
        "date": df[c_date].map(_to_date),
        "close": df[c_close].map(_to_num),
    })
    for keys, name in ((_OPEN_KEYS, "open"), (_HIGH_KEYS, "high"), (_LOW_KEYS, "low"),
                       (_VOL_KEYS, "volume"), (_AMT_KEYS, "amount")):
        c = _pick(list(df.columns), keys)
        out[name] = df[c].map(_to_num) if c is not None else None
    return out


def parse_any(path: Path) -> tuple:
    """按扩展名/文件头选解析器 → (DataFrame, 解析器名)"""
    if path.suffix.lower() in (".day", ".ext", ".mn5", ".min"):
        return parse_hd1(path), "hd1.0(" + path.suffix.lower().lstrip(".") + ")"
    head = path.open("rb").read(6)
    if head[:6] == b"hd1.0\x00"[:6]:
        return parse_hd1(path), "hd1.0(魔数)"
    return parse_table(path), "table(" + (path.suffix.lower().lstrip(".") or "txt") + ")"


def clean(df: pd.DataFrame, src: str) -> pd.DataFrame:
    """清洗：日期合法、收盘>0、同日多条取后者、按日升序"""
    if df is None or df.empty:
        return pd.DataFrame(columns=["date", "close", "open", "high", "low", "volume", "amount"])
    df = df.copy()
    df["date"] = df["date"].map(_to_date)
    df["close"] = df["close"].map(_to_num)
    df = df[df["date"].notna() & df["close"].notna()]
    df = df[(df["close"] > 0) & (df["date"] >= "1990-01-01") & (df["date"] <= "2100-01-01")]
    for c in ("open", "high", "low", "volume", "amount"):
        if c not in df.columns:
            df[c] = None
        df[c] = df[c].map(_to_num) if df[c].dtype == object else df[c]
    df = df.drop_duplicates(subset=["date"], keep="last").sort_values("date")
    df["src"] = src
    return df.reset_index(drop=True)


# ══════════════════════════════════════════════════════════════════
# 入库 / 读取
# ══════════════════════════════════════════════════════════════════
def _open() -> sqlite3.Connection:
    OUT_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(OUT_DB), timeout=60)
    con.executescript(_SCHEMA)
    return con


def _sha1(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ★R46：immutable 候选必须过 data/ro_connect.py 守卫（唯一判据来源）；
#   import 失败（脚本目录不在 sys.path 等）时**不做 immutable 尝试**（保守）。
try:
    from data.ro_connect import ro_suffixes as _ro_suffixes
except Exception:                                            # pragma: no cover
    def _ro_suffixes(_db, **_kw):
        return ("?mode=ro", ""), "ro_connect 不可用 ⇒ 不做 immutable 尝试"


def _connect_read(db: Path) -> sqlite3.Connection:
    """只读打开（与 build_avg_price 同口径：mode=ro → immutable → 普通）"""
    uri = Path(db).resolve().as_uri()
    last = None
    for suffix in _ro_suffixes(db)[0]:                     # ★R46：immutable 走守卫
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
    """库里现有 830000 序列的概况（无库/无表 → available=False）"""
    out = {"available": False, "rows": 0, "range_start": None, "range_end": None,
           "meta": {}, "db": str(OUT_DB)}
    if not OUT_DB.exists():
        return out
    try:
        con = _connect_read(OUT_DB)
    except Exception:
        return out
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "ths_avg_price" not in tabs:
            return out
        n, d0, d1 = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM ths_avg_price").fetchone()
        out.update({"available": bool(n), "rows": int(n or 0),
                    "range_start": d0, "range_end": d1})
        if "ths_avg_price_meta" in tabs:
            out["meta"] = {str(k): str(v) for k, v in
                           con.execute("SELECT k, v FROM ths_avg_price_meta").fetchall()}
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


def ingest(path: Path, replace: bool = False, dry_run: bool = False, cfg: dict = None) -> dict:
    """解析一个文件并写入 ths_avg_price（幂等：INSERT OR REPLACE）"""
    cfg = cfg or load_config()
    t0 = time.time()
    raw, parser = parse_any(Path(path))
    df = clean(raw, Path(path).name)
    if df.empty:
        return {"ok": False, "error": f"解析后无有效数据（{path}）", "parser": parser}

    built_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    info = {
        "ok": True, "file": str(path), "parser": parser, "rows": int(len(df)),
        "range_start": str(df["date"].iloc[0]), "range_end": str(df["date"].iloc[-1]),
        "close_last": float(df["close"].iloc[-1]), "sha1": _sha1(Path(path)),
        "elapsed": round(time.time() - t0, 2),
    }
    if dry_run:
        info["dry_run"] = True
        return info

    con = _open()
    try:
        if replace:
            con.execute("DELETE FROM ths_avg_price")
        con.executemany(
            "INSERT OR REPLACE INTO ths_avg_price "
            "(date,close,open,high,low,volume,amount,src,built_at) VALUES (?,?,?,?,?,?,?,?,?)",
            [(r.date, float(r.close),
              (float(r.open) if r.open == r.open and r.open is not None else None),
              (float(r.high) if r.high == r.high and r.high is not None else None),
              (float(r.low) if r.low == r.low and r.low is not None else None),
              (float(r.volume) if r.volume == r.volume and r.volume is not None else None),
              (float(r.amount) if r.amount == r.amount and r.amount is not None else None),
              str(r.src), built_at)
             for r in df.itertuples(index=False)])
        n, d0, d1 = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM ths_avg_price").fetchone()
        meta = {
            "ths_code": str(cfg.get("code") or DEFAULT_CONFIG["code"]),
            "ths_name": str(cfg.get("name") or DEFAULT_CONFIG["name"]),
            "ths_market": str(cfg.get("market") or DEFAULT_CONFIG["market"]),
            "ths_source_file": str(path),
            "ths_source_sha1": info["sha1"],
            "ths_source_mtime": datetime.fromtimestamp(
                Path(path).stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "ths_parser": parser,
            "ths_rows": str(int(n or 0)),
            "ths_range_start": str(d0), "ths_range_end": str(d1),
            "ths_built_at": built_at,
            "ths_note": ("同花顺 PC 客户端「A股平均股价」（指数代码 830000，市场 URSI=同花顺统计指数）"
                         "本地历史文件解析入库；公开行情接口不提供该指数，详见脚本头部说明。"),
        }
        con.executemany("INSERT OR REPLACE INTO ths_avg_price_meta VALUES (?,?)", list(meta.items()))
        con.commit()
    finally:
        con.close()

    info.update({"db_rows": int(n or 0), "db_range_start": str(d0), "db_range_end": str(d1)})
    return info


# ══════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════
def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="同花顺 830000（A股平均股价）日线入库")
    ap.add_argument("--file", default=None, help="指定数据文件（.day/.ext/.csv/.txt/.xlsx）")
    ap.add_argument("--status", action="store_true", help="只打印库内现状，不入库")
    ap.add_argument("--candidates", action="store_true", help="打印候选文件与是否存在")
    ap.add_argument("--dry-run", action="store_true", help="解析但不写库")
    ap.add_argument("--replace", action="store_true", help="先清空 ths_avg_price 再写入")
    ap.add_argument("--allow-missing", action="store_true",
                    help="自动找候选文件失败时按成功退出（日链用：没有客户端导出文件就跳过，不阻断）")
    args = ap.parse_args()

    cfg = load_config()
    if args.status:
        st = load_status()
        print(f"库：{st['db']}")
        if not st["available"]:
            print("830000 序列：**未接入**（无 ths_avg_price 表或表为空）")
            print("接入方式：同花顺 PC 导出 830000 日线后执行 "
                  "python data/ingest_ths_avg_price.py --file <路径>")
            return 0
        print(f"830000 序列：{st['rows']} 行｜{st['range_start']} ~ {st['range_end']}")
        for k in ("ths_code", "ths_name", "ths_market", "ths_source_file", "ths_source_mtime",
                  "ths_parser", "ths_built_at"):
            if st["meta"].get(k):
                print(f"  {k} = {st['meta'][k]}")
        return 0

    if args.candidates:
        print("候选文件（config/params.yaml::ths_avg_price.files）：")
        for pat in cfg.get("files") or []:
            hits = sorted(glob.glob(_expand(pat)))
            print(f"  [{'有' if hits else '无'}] {pat}")
            for h in hits:
                print(f"        → {h}  ({Path(h).stat().st_size} B)")
        return 0

    target = args.file
    if not target:
        found = candidates(cfg)
        if not found:
            if args.allow_missing:
                print("[830000] 未找到同花顺客户端导出的数据文件 → 跳过（不影响日链；"
                      "接入方式见 docs/平均股价（同花顺830000）.md）")
                return 0
            print("未找到 830000 数据文件。请在【同花顺 PC 客户端】里导出/下载它，然后：")
            print("  python data/ingest_ths_avg_price.py --file <导出文件路径>")
            print("（导出位置提示见 docs/平均股价（同花顺830000）.md；也可用 --candidates 看候选路径）")
            return 2
        target = found[0]
        print(f"[auto] 选用最新候选文件：{target}")

    p = Path(_expand(target))
    if not p.is_file():
        print(f"文件不存在：{p}")
        return 2

    r = ingest(p, replace=args.replace, dry_run=args.dry_run, cfg=cfg)
    if not r.get("ok"):
        print(f"失败：{r.get('error')}")
        return 1
    print(f"[830000] {r['parser']}｜解析 {r['rows']} 行｜{r['range_start']} ~ {r['range_end']}"
          f"｜末日 {r['close_last']:.4f} 元｜sha1 {r['sha1'][:12]}｜{r['elapsed']}s"
          + ("（dry-run，未写库）" if r.get("dry_run") else ""))
    if not r.get("dry_run"):
        print(f"[830000] 库内现有 {r['db_rows']} 行｜{r['db_range_start']} ~ {r['db_range_end']}")
        print("下一步：python data/verify_ths_avg_price.py   # 与本地流通市值加权口径逐日校验")
    return 0


if __name__ == "__main__":
    sys.exit(main())
