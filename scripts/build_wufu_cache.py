# -*- coding: utf-8 -*-
"""scripts/build_wufu_cache.py — 生成「五福轮动」本地缓存（wufu_idx / wufu_etf parquet）。

背景
----
`factors/policy/global_rotation.py`（门户「五福轮动」摆件数据源）读的是**外部因子池**
（供应商交付 `data/factorpool/output/cache/`）里的 wufu_idx.parquet / wufu_etf.parquet。
该交付物不属于本仓库；缺失时门户只能显示「五福轮动数据暂不可用」。

本脚本用仓库既有的公开数据通道在本地**自建等价缓存**，写到 `data/cache/wufu/`：
  ETF   —— 日线收盘（**逐级降级**：通达信 mootdx → 腾讯日线 → 新浪 akshare → 本地 CSV）
  指数  —— 同上；离线时回退 bars.db

★2026-09-15 修复「数据仍为 9 月 14 日」+ 换源
--------------------------------------------
① 根因＝**本脚本没进任何会自动跑的链**：只被 `data/after_close_scan.py` 调用，而它是
   17:35 的 `LWQuant-AfterCloseScan` 计划任务（本机当时一个任务都没注册）；
   daily_pipeline / manual_update_worker（门户按钮链）都不含本步 → 只有 dev_auto
   偶尔跑到才刷新（实测上次 2026-09-14 22:20）。现已加入两条日链 + 独立计划任务。
② 换源：原实现**只走 akshare**（`fund_etf_hist_sina` / `stock_zh_index_daily`）——
   akshare 内部 requests 无显式 timeout，本机实测曾整链卡死（同 a-stock-data V3.0
   移除 akshare 的理由）。现改为 a-stock-data 的分层：**通达信主源 → 腾讯备用源**，
   直连 HTTP + 显式超时；akshare 降为第三备胎。ETF 日线实测 **0.15s/只**、9/9 成功。
③ **换源前先对口径**（铁律）：腾讯日线与原新浪 CSV 逐日比对，
   ETF 末 5 日最大相对差 **0.00000%**、指数 ≤0.00012%（纯四舍五入）→ 同口径（均为不复权收盘），
   增量合并不会产生价格基准断裂。
④ 新增 `--skip-if-fresh`：缓存已覆盖最新交易日则直接跳过联网（多链调用时零浪费）。

优先级（不污染供应商目录）
--------------------------
global_rotation 先读 `data/factorpool/output/cache/`，缺失才读 `data/cache/wufu/`。
所以供应商文件永远优先，本脚本默认**不写**供应商目录（只有 --mirror-supplier 才写）。

资产池（规范口径 = global_rotation.py 的 IDX_COLS / ETF_CN，本脚本不另立标准）
  指数 4：沪深300 / 中小综指 / 创业板指 / 中证A500
  ETF  9：黄金 / 纳指 / 标普500 / 日经 / 德国 / 有色 / 豆粕 / 黄金2 / 沪深300

用法
----
  .venv\\Scripts\\python.exe scripts/build_wufu_cache.py                 # 联网补齐（已有缓存增量复用）
  .venv\\Scripts\\python.exe scripts/build_wufu_cache.py --skip-if-fresh # 已最新则跳过（日链用）
  .venv\\Scripts\\python.exe scripts/build_wufu_cache.py --offline       # 只用本地缓存/bars.db
  .venv\\Scripts\\python.exe scripts/build_wufu_cache.py --mirror-supplier
"""
import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR

LOCAL_DIR = BASE / "data" / "cache" / "wufu"          # 自建缓存（本脚本产物）；与 global_rotation.LOCAL_CACHE 同锚（BASE）保持一致
SUPPLIER_DIR = BASE / "data" / "factorpool" / "output" / "cache"   # 供应商交付目录（只读优先）
ETF_CSV_DIR = BASE / "data" / "cache" / "etf"         # 与 etf_map.py 共用
BARS_DB = CACHE_DIR / "bars.db"                       # 数据库走规范解析器（env LWQUANT_CACHE_DIR > params.yaml > 仓库）

from factors.policy.global_rotation import IDX_COLS, ETF_CN, ETF_CODE  # noqa: E402

# 腾讯日线（a-stock-data 备用源速查：行情走 mootdx+腾讯，均不封 IP）
TENCENT_KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,%s"
TENCENT_UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}

# 指数新浪符号候选（按顺序试）
IDX_SINA = {
    "沪深300": ["sh000300"],
    "中小综指": ["sz399005"],
    "创业板指": ["sz399006"],
    "中证A500": ["sh000510", "sz000510"],
}
# 腾讯/通达信符号（指数）
IDX_SYM = {"沪深300": "sh000300", "中小综指": "sz399005",
           "创业板指": "sz399006", "中证A500": "sh000510"}
# bars.db 里的离线回退（前缀式代码）
IDX_BARSDB = {"沪深300": "SH.000300", "中小综指": "SZ.399005",
              "创业板指": "SZ.399006", "中证A500": "SH.000510"}

SRC_STAT = {}          # 逐资产命中源统计（写入 meta，便于诊断"为什么还是旧数据"）


def _log(msg):
    print("[wufu] " + str(msg), flush=True)


def _etf_prefix(code):
    return "sh" if str(code)[0] == "5" else "sz"


# ---------------------------------------------------------------
# 数据源 1：通达信（mootdx，a-stock-data 主源；不可用时秒级跳过）
# ---------------------------------------------------------------
def _tdx_daily(symbol, kind="stock", n=400):
    """通达信日线 → {YYYY-MM-DD: close} / None（统一由 data/tdx_source 做验活与降级）"""
    try:
        from data.tdx_source import daily as _d
        return _d(symbol, n=n, kind=kind)
    except Exception as e:
        _log("通达信源不可用（%s）" % str(e)[:60])
        return None


# ---------------------------------------------------------------
# 数据源 2：腾讯日线（备用源，本机主力）
# ---------------------------------------------------------------
def _tencent_daily(sym, n=800):
    """腾讯日线（不复权收盘） → DataFrame(date, close)；失败 → None

    ★字段：data.<sym>.day = [[日期, 开, 收, 高, 低, 量, ...], ...]  → 收盘在索引 2。
      取不复权（与新浪 CSV 同为不复权，实测逐日零差异），避免增量合并出现价格基准断裂。
    """
    last = None
    for attempt in (1, 2):
        try:
            u = TENCENT_KLINE % (sym, n, "")
            req = urllib.request.Request(u, headers=TENCENT_UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            node = (d.get("data") or {}).get(sym) or {}
            arr = node.get("day") or node.get("qfqday") or []
            if not arr:
                return None
            rows = [(str(x[0])[:10], float(x[2])) for x in arr if len(x) >= 3]
            if not rows:
                return None
            return pd.DataFrame(rows, columns=["date", "close"])
        except Exception as e:
            last = e
            time.sleep(0.4)
    if last is not None:
        _log("腾讯日线 %s 失败：%s" % (sym, str(last)[:70]))
    return None


def _sina_daily_via_akshare(sym, kind):
    """第三备胎：akshare（ETF=fund_etf_hist_sina / 指数=stock_zh_index_daily）

    ★Q1：symbol 先归一到标准写法（单一事实来源 data/code_norm）。"""
    from data.code_norm import to_sina   # ★单一事实来源（Q1）
    sym = to_sina(sym) or sym
    try:
        import akshare as ak
        df = ak.fund_etf_hist_sina(symbol=sym) if kind == "etf" else ak.stock_zh_index_daily(symbol=sym)
        if df is None or not len(df):
            return None
        df = df.copy()
        df["date"] = df["date"].astype(str).str[:10]
        return df[["date", "close"]]
    except Exception as e:
        _log("akshare %s 失败：%s" % (sym, str(e)[:70]))
        return None


def _merge_csv(path, new_df, source):
    """增量并入本地 CSV（按日期去重，新值优先）；返回合并后 DataFrame"""
    old = None
    if path.exists():
        try:
            old = pd.read_csv(path)
            old["date"] = old["date"].astype(str).str[:10]
        except Exception:
            old = None
    if new_df is None or not len(new_df):
        return old
    new_df = new_df.copy()
    new_df["date"] = new_df["date"].astype(str).str[:10]
    if "close" in new_df.columns:
        new_df["close"] = pd.to_numeric(new_df["close"], errors="coerce")
    if old is not None and len(old):
        if "close" in old.columns:
            old["close"] = pd.to_numeric(old["close"], errors="coerce")
        cols = [c for c in old.columns if c in new_df.columns]
        df = pd.concat([old[cols], new_df[cols]], ignore_index=True)
    else:
        df = new_df
    df = df.dropna(subset=["date"]).drop_duplicates(subset=["date"], keep="last").sort_values("date")
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    return df


def fetch_etf(code, offline=False):
    """9 只 ETF 日线：通达信 → 腾讯 → akshare → 本地 CSV（逐级降级，增量并入 csv）"""
    path = ETF_CSV_DIR / (str(code) + ".csv")
    if offline:
        return pd.read_csv(path) if path.exists() else None
    sym = _etf_prefix(code) + str(code)

    d = _tdx_daily(str(code), kind="stock")
    if d:
        SRC_STAT[str(code)] = "tdx"
        return _merge_csv(path, pd.DataFrame(sorted(d.items()), columns=["date", "close"]), "tdx")

    new = _tencent_daily(sym)
    if new is not None and len(new):
        SRC_STAT[str(code)] = "tencent"
        return _merge_csv(path, new, "tencent")

    new = _sina_daily_via_akshare(sym, "etf")
    if new is not None and len(new):
        SRC_STAT[str(code)] = "sina_akshare"
        return _merge_csv(path, new, "sina")

    SRC_STAT[str(code)] = "local_csv"
    return pd.read_csv(path) if path.exists() else None


def fetch_index(name, offline=False):
    """指数日线：通达信 → 腾讯 → akshare 新浪 → 本地 CSV → bars.db（逐级降级）"""
    sym = IDX_SYM.get(name)
    if not offline:
        d = _tdx_daily(str(sym)[2:], kind="index")
        if d:
            SRC_STAT[name] = "tdx"
            df = pd.DataFrame(sorted(d.items()), columns=["date", "close"])
            LOCAL_DIR.mkdir(parents=True, exist_ok=True)
            df.to_csv(LOCAL_DIR / (sym + ".csv"), index=False)
            return df

        new = _tencent_daily(sym) if sym else None
        if new is not None and len(new):
            SRC_STAT[name] = "tencent"
            LOCAL_DIR.mkdir(parents=True, exist_ok=True)
            new.to_csv(LOCAL_DIR / (sym + ".csv"), index=False)
            return new

        for s in IDX_SINA.get(name, []):
            new = _sina_daily_via_akshare(s, "index")
            if new is not None and len(new):
                SRC_STAT[name] = "sina_akshare"
                LOCAL_DIR.mkdir(parents=True, exist_ok=True)
                new.to_csv(LOCAL_DIR / (sym + ".csv"), index=False)
                return new

    # 离线/全部失败：本地 CSV → bars.db
    # ★R17 查清结论：写盘名恒为 IDX_SYM[name]（= sym），而 IDX_SINA[name][0] 与 sym **完全相同**
    #   （沪深300/中小综指/创业板指/中证A500 四个逐一核对一致），故原回退路径其实总能命中，
    #   原报告标的"文件名可能不一致"**不成立**。此处仍把 sym 显式纳入候选，去掉这层隐式耦合。
    for s in ([sym] if sym else []) + list(IDX_SINA.get(name, [])):
        p = LOCAL_DIR / (s + ".csv")
        if p.exists():
            try:
                SRC_STAT[name] = SRC_STAT.get(name, "local_csv")
                return pd.read_csv(p)
            except Exception:
                pass
    code = IDX_BARSDB.get(name)
    if code and BARS_DB.exists():
        try:
            con = sqlite3.connect("file:%s?mode=ro" % BARS_DB.as_posix(), uri=True)
            try:
                rows = con.execute(
                    "select date, close from daily_bar where code=? order by date", (code,)).fetchall()
            finally:
                con.close()
            if rows:
                SRC_STAT[name] = "bars.db"
                return pd.DataFrame(rows, columns=["date", "close"])
        except Exception as e:
            _log("bars.db 回退 %s 失败: %s" % (name, str(e)[:70]))
    return None


def _series_from(df, name):
    """从日线 DataFrame 取以日期为索引的收盘序列。"""
    if df is None or not len(df):
        return None
    cols = {c.lower(): c for c in df.columns}
    dc = cols.get("date")
    cc = cols.get("close")
    if not dc or not cc:
        return None
    s = pd.Series(pd.to_numeric(df[cc], errors="coerce").values,
                  index=pd.to_datetime(df[dc], errors="coerce"), name=name)
    s = s[~s.index.isna()].dropna()
    return s[~s.index.duplicated(keep="last")].sort_index()


def latest_trade_day():
    """最新交易日（bars.db，双库合并口径）——判断缓存是否已最新"""
    try:
        from data.cache import DailyCache
        return str(DailyCache().latest_trade_date() or "")
    except Exception:
        return ""


def cache_last_date():
    """当前自建缓存覆盖到的最后日期（无缓存 → ''）"""
    p = LOCAL_DIR / "wufu_etf.parquet"
    if not p.exists():
        return ""
    try:
        return pd.read_parquet(p).index.max().strftime("%Y-%m-%d")
    except Exception:
        return ""


def build(offline=False, mirror_supplier=False):
    etf_cols, idx_cols = {}, {}
    etf_src, idx_src = {}, {}

    for spec, code in ETF_CODE.items():
        df = fetch_etf(code, offline=offline)
        s = _series_from(df, spec)
        if s is not None and len(s) >= 60:
            etf_cols[spec] = s
            etf_src[spec] = "src=%s" % SRC_STAT.get(str(code), "local_csv")
        else:
            _log("ETF %s(%s) 无可用数据（%s 行）" % (spec, code, 0 if s is None else len(s)))

    for spec in IDX_COLS:
        df = fetch_index(spec, offline=offline)
        s = _series_from(df, spec)
        if s is not None and len(s) >= 60:
            idx_cols[spec] = s
            idx_src[spec] = "src=%s" % SRC_STAT.get(spec, "local_csv")
        else:
            _log("指数 %s 无可用数据" % spec)

    if not etf_cols and not idx_cols:
        _log("没有任何可用数据（离线模式下请先联网跑一次）")
        return None

    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    etf_df = pd.DataFrame(etf_cols).sort_index() if etf_cols else None
    idx_df = pd.DataFrame(idx_cols).sort_index() if idx_cols else None
    # ★原子替换：避免读到写了一半的 parquet（多链并发调用时）
    for _df, _nm in ((etf_df, "wufu_etf.parquet"), (idx_df, "wufu_idx.parquet")):
        if _df is not None:
            _tmp = LOCAL_DIR / (_nm + ".tmp")
            _df.to_parquet(_tmp)
            os.replace(_tmp, LOCAL_DIR / _nm)

    _last = etf_df.index.max().strftime("%Y-%m-%d") if etf_df is not None else ""
    _latest_td = latest_trade_day()
    meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "offline" if offline else "online",
        "source": "local-build（通达信→腾讯→新浪 akshare→bars.db 逐级降级；均为不复权收盘）",
        "latest_trade_day": _latest_td,
        "stale": bool(_latest_td and _last and _last < _latest_td),
        "etf": {"have": len(etf_cols), "total": len(ETF_CODE),
                "columns": list(etf_cols.keys()),
                "missing": [k for k in ETF_CODE if k not in etf_cols],
                "files": etf_src,
                "last_date": _last},
        "idx": {"have": len(idx_cols), "total": len(IDX_COLS),
                "columns": list(idx_cols.keys()),
                "missing": [k for k in IDX_COLS if k not in idx_cols],
                "files": idx_src,
                "last_date": idx_df.index.max().strftime("%Y-%m-%d") if idx_df is not None else ""},
    }
    _mt = LOCAL_DIR / "wufu_meta.json.tmp"
    _mt.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(_mt, LOCAL_DIR / "wufu_meta.json")

    if mirror_supplier:
        SUPPLIER_DIR.mkdir(parents=True, exist_ok=True)
        for nm in ("wufu_etf.parquet", "wufu_idx.parquet"):
            src = LOCAL_DIR / nm
            if src.exists():
                (SUPPLIER_DIR / nm).write_bytes(src.read_bytes())
        (SUPPLIER_DIR / "wufu_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        _log("已同时写入供应商目录 %s（--mirror-supplier）" % SUPPLIER_DIR)

    _log("产出：ETF %d/%d（缺 %s）｜指数 %d/%d（缺 %s）"
         % (len(etf_cols), len(ETF_CODE), "、".join(meta["etf"]["missing"]) or "无",
            len(idx_cols), len(IDX_COLS), "、".join(meta["idx"]["missing"]) or "无"))
    _log("数据日 %s（最新交易日 %s）%s" % (
        _last or "-", _latest_td or "-", "⚠ 仍滞后" if meta["stale"] else "✓ 已最新"))
    _log("命中源：ETF %s ｜ 指数 %s" % (json.dumps({k: SRC_STAT.get(v, "?") for k, v in ETF_CODE.items()},
                                                 ensure_ascii=False),
                                     json.dumps({k: SRC_STAT.get(k, "?") for k in IDX_COLS}, ensure_ascii=False)))
    _log("缓存目录：%s" % LOCAL_DIR)
    return meta


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成五福轮动本地缓存（wufu_idx/wufu_etf.parquet）")
    ap.add_argument("--offline", action="store_true", help="只用本地已有缓存/bars.db，不联网")
    ap.add_argument("--mirror-supplier", action="store_true",
                    help="同时写入 data/factorpool/output/cache/（默认不写，保持供应商目录干净）")
    ap.add_argument("--skip-if-fresh", action="store_true",
                    help="缓存已覆盖最新交易日则直接跳过（日链/多链调用零浪费）")
    ap.add_argument("--force", action="store_true", help="忽略 --skip-if-fresh，强制联网刷新")
    a = ap.parse_args(argv)

    if a.skip_if_fresh and not a.force and not a.offline:
        last, lt = cache_last_date(), latest_trade_day()
        if last and lt and last >= lt:
            _log("缓存已最新（数据日 %s ≥ 最新交易日 %s）→ 跳过联网" % (last, lt))
            return 0

    t0 = time.time()
    meta = build(offline=a.offline, mirror_supplier=a.mirror_supplier)
    if not meta:
        return 2
    _log("完成，用时 %.1fs" % (time.time() - t0))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
