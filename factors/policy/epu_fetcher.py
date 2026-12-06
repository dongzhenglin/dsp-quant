# -*- coding: utf-8 -*-
"""factors/policy/epu_fetcher.py  政策不确定性指数（EPU）数据抓取器

数据源（免费公开，多源主备，2026-09-15 实测）：
  主源  FRED CHNMAINLANDEPU（Davis-Liu-Sheng 中国大陆报纸 EPU，1949 至今，月频，持续更新）
        https://fred.stlouisfed.org/graph/fredgraph.csv?id=CHNMAINLANDEPU（无需 API key）
         2026-09-15 实测：本机到 fred.stlouisfed.org **ReadTimeout 不可达**
  备源  akshare.article_epu_index(symbol="China")（policyuncertainty.com 官方同一序列）
        China_Policy_Index 1995-01 ~ 2023-11 月频；policyuncertainty.com 本机可达
  对照  Huang & Luk (2020) 中国 EPU 分政策类型（财政/货币/贸易/汇率，2000-01~2022-06）
        https://cbade.hkbu.edu.hk/epu-mainland-china/  需本地 xlsx（data/cache/policy/）

入库：data/cache/policy/epu.db 表 epu_monthly
  (month TEXT PK, epu REAL, epu_hl REAL, epu_fiscal REAL, epu_monetary REAL, epu_trade REAL, epu_exr REAL)

用法：
  python factors/policy/epu_fetcher.py          # 联网：主源失败自动回退备源
  python factors/policy/epu_fetcher.py --check  # 查看库中数据范围
  python factors/policy/epu_fetcher.py --source akshare   # 指定备源
"""
import argparse
import os
import sqlite3
import ssl
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

POLICY_DIR = BASE / "data" / "cache" / "policy"
DB_PATH = POLICY_DIR / "epu.db"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CHNMAINLANDEPU"
HL_FILES = {
    "epu_hl": "epu_hl_monthly.xlsx",
    "epu_hl_policy": "epu_hl_policy.xlsx",
}
_CTX = None


def _ctx():
    global _CTX
    if _CTX is None:
        _CTX = ssl.create_default_context()
        _CTX.check_hostname = False
        _CTX.verify_mode = ssl.CERT_NONE
    return _CTX


def _download(url: str, timeout=30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    return urllib.request.urlopen(req, timeout=timeout, context=_ctx()).read()


def init_db() -> sqlite3.Connection:
    POLICY_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH))
    con.execute("""CREATE TABLE IF NOT EXISTS epu_monthly (
        month TEXT PRIMARY KEY, epu REAL, epu_hl REAL,
        epu_fiscal REAL, epu_monetary REAL, epu_trade REAL, epu_exr REAL)""")
    con.commit()
    return con


def load_fred() -> list:
    """主源 FRED CHNMAINLANDEPU  [(month, epu)]，month 格式 'YYYY-MM'（失败抛异常，由 sync 回退）"""
    csv_text = _download(FRED_URL).decode("utf-8", errors="ignore")
    rows = []
    for line in csv_text.strip().splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 2 or not parts[1] or parts[1] == ".":
            continue
        d = parts[0].strip()[:7]
        try:
            v = float(parts[1])
        except ValueError:
            continue
        rows.append((d, v))
    return rows


FRED_XLSX = "https://www.policyuncertainty.com/media/China_Mainland_Paper_EPU.xlsx"


def load_official_xlsx() -> tuple:
    """主源：policyuncertainty.com 官方 xlsx（Davis-Liu-Sheng 中国报纸 EPU）

    实测（2026-09-15）：该文件含 4 个 sheet  EPU 1949-1978 / EPU 1979-1999 /
    **EPU 2000 onwards**（主序列，月频，持续更新）/ **TPU 2000 onwards**（贸易政策不确定性）。
    返回 ([(month, epu)], {month: {epu_trade}}, author)；失败抛异常由 sync 回退。
    """
    import io as _io
    import pandas as _pd
    raw = _download(FRED_XLSX, timeout=60)
    xl = _pd.ExcelFile(_io.BytesIO(raw))
    epu_rows, tpu_rows = {}, {}
    for sh in xl.sheet_names:
        low = sh.lower()
        d = xl.parse(sh)
        if not {"year", "month"}.issubset({c.lower() for c in d.columns}):
            continue
        cols = {c.lower(): c for c in d.columns}
        y, m = cols["year"], cols["month"]
        if "tpu" in low and "tpu" in cols:
            v = cols["tpu"]
            for _, r in d.iterrows():
                try:
                    mm = f"{int(r[y]):04d}-{int(r[m]):02d}"
                    val = float(r[v])
                except Exception:
                    continue
                if 1 <= int(r[m]) <= 12:
                    tpu_rows[mm] = val
        elif "epu" in cols:
            v = cols["epu"]
            for _, r in d.iterrows():
                try:
                    mm = f"{int(r[y]):04d}-{int(r[m]):02d}"
                    val = float(r[v])
                except Exception:
                    continue
                if 1 <= int(r[m]) <= 12:
                    epu_rows[mm] = val
    rows = sorted(epu_rows.items())
    return rows, {k: {"epu_trade": v} for k, v in tpu_rows.items()}, "Davis-Liu-Sheng (policyuncertainty.com)"


def load_epu_akshare() -> list:
    """备源 akshare.article_epu_index（policyuncertainty.com 官方序列） [(YYYY-MM, epu)]

    返回空列表表示备源也不可用（不崩、不臆造数据）。"""
    try:
        import akshare as ak
        df = ak.article_epu_index(symbol="China")
    except Exception:
        return []
    if df is None or len(df) == 0:
        return []
    ycol = "year" if "year" in df.columns else ("Year" if "Year" in df.columns else None)
    mcol = "month" if "month" in df.columns else ("Month" if "Month" in df.columns else None)
    vcol = next((c for c in df.columns if "Policy" in str(c) or "Index" in str(c)), None)
    if not (ycol and mcol and vcol):
        return []
    out = []
    for _, r in df.iterrows():
        try:
            y, m, v = int(r[ycol]), int(r[mcol]), float(r[vcol])
        except Exception:
            continue
        if 1 <= m <= 12:
            out.append((f"{y:04d}-{m:02d}", v))
    return sorted(set(out))


def load_hl() -> dict:
    """H&L xlsx  {month: {epu_hl/fiscal/monetary/trade/exr}}（若本地文件存在）"""
    out = {}
    try:
        import pandas as pd
    except ImportError:
        return out
    m_path = POLICY_DIR / HL_FILES["epu_hl"]
    p_path = POLICY_DIR / HL_FILES["epu_hl_policy"]
    if m_path.exists():
        df = pd.read_excel(m_path)
        for _, r in df.iterrows():
            d = str(r.get("Date"))
            if len(d) < 10:
                continue
            v = r.get("CNEPU")
            if pd.notna(v):
                out.setdefault(d[:10][:7], {})["epu_hl"] = float(v)
    if p_path.exists():
        df = pd.read_excel(p_path)
        for _, r in df.iterrows():
            d = str(r.get("Date"))
            if len(d) < 10:
                continue
            rec = out.setdefault(d[:10][:7], {})
            for col, key in [("CN_Fiscal", "epu_fiscal"), ("CN_Monetary", "epu_monetary"),
                             ("CN_Trade", "epu_trade"), ("CN_EXR", "epu_exr")]:
                v = r.get(col)
                if pd.notna(v):
                    rec[key] = float(v)
    return out


def sync(con: sqlite3.Connection, force_source: str = "") -> tuple:
    """三级源回退：official xlsx（主，含 TPU） FRED  akshare；再补 H&L 本地列

    返回 (写入点数, 来源名, 数据范围)
    """
    src, fred, extra = "policyuncertainty.com xlsx", [], {}
    if force_source != "akshare":
        try:
            fred, extra, src = load_official_xlsx()
        except Exception:
            fred, extra = [], {}
    if not fred and force_source != "akshare":
        try:
            fred, extra, src = load_fred(), {}, "FRED CHNMAINLANDEPU"
        except Exception:
            fred, extra = [], {}
    if not fred:
        fred, extra, src = load_epu_akshare(), {}, "akshare(policyuncertainty.com)"
    hl = load_hl()
    cur = con.cursor()
    n = 0
    for month, v in fred:
        cur.execute("INSERT OR REPLACE INTO epu_monthly (month, epu) VALUES (?,?)", (month, v))
        n += 1
    for month, rec in extra.items():
        cur.execute("INSERT INTO epu_monthly (month) VALUES (?) ON CONFLICT(month) DO NOTHING", (month,))
        for col, val in rec.items():
            cur.execute(f"UPDATE epu_monthly SET {col}=? WHERE month=?", (val, month))
    for month, rec in hl.items():
        cur.execute("INSERT INTO epu_monthly (month) VALUES (?) ON CONFLICT(month) DO NOTHING", (month,))
        cur.execute(
            "UPDATE epu_monthly SET epu_hl=?, epu_fiscal=?, epu_monetary=?, epu_trade=?, epu_exr=? "
            "WHERE month=?",
            (rec.get("epu_hl"), rec.get("epu_fiscal"), rec.get("epu_monetary"),
             rec.get("epu_trade"), rec.get("epu_exr"), month))
    con.commit()
    rng = con.execute("SELECT MIN(month), MAX(month) FROM epu_monthly WHERE epu IS NOT NULL").fetchone()
    print(f"[epu] 主源写入 {n} 个点（来源：{src}）；库内 epu 覆盖 {rng[0]} ~ {rng[1]}；H&L 补列 {len(hl)} 月")
    if not n:
        print("[epu]  主备源均不可用  未写入任何数据（不臆造）")
    return n, src, rng


def check():
    con = init_db()
    r = con.execute("SELECT MIN(month), MAX(month), COUNT(*), SUM(epu IS NOT NULL), "
                    "SUM(epu_trade IS NOT NULL), SUM(epu_hl IS NOT NULL), "
                    "SUM(epu_monetary IS NOT NULL), SUM(epu_fiscal IS NOT NULL) "
                    "FROM epu_monthly").fetchone()
    print(f"epu_monthly: {r[0]} ~ {r[1]}（{r[2]} 行）｜epu {r[3]} 点 / TPU {r[4]} 点 / "
          f"H&L {r[5]} 点 / 货币分项 {r[6]} 点 / 财政分项 {r[7]} 点")
    con.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="EPU 数据抓取")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--source", default="", choices=["", "fred", "akshare"])
    a = ap.parse_args()
    if a.check:
        check()
    else:
        con = init_db()
        sync(con, force_source=("akshare" if a.source == "akshare" else ""))
        con.close()
