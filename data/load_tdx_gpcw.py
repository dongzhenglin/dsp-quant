# -*- coding: utf-8 -*-
"""data/load_tdx_gpcw.py — 通达信「财务数据包」（gpcw）入库，★2026-10-02 新增。

数据来源：通达信官方 `tdxfin/gpcw{YYYYMMDD}.zip`（用户下载的 `tdxfin.zip` 内 **148 个报告期，1988-12-31 起**）。
官方清单与下载地址（mootdx 的 DownloadTDXCaiWu 里给的）：
    https://data.tdx.com.cn/tdxfin/gpcw.txt      （清单：文件名,md5,大小）
    https://data.tdx.com.cn/tdxfin/gpcw{期}.zip  （单期数据）

为什么重要（本作业的真实缺口）：
  · `financials_ts.total_share` **是空的** → 一直无法从净利润反推 EPS；
  · adata 的 `basic_eps` **有缺期** → PE(TTM) 只能算 0~342 天/票；
  · gpcw **直接给「基本每股收益」与「每股净资产」，且逐期齐全** → **PB 与 PE 都能覆盖全历史**。

解析：mootdx 的 `FinancialReader.to_data(path)`（**静态方法**，不是实例化）。
入库：`data/cache/finance_gpcw.db::gpcw`，PK(code, report_date)。
    ★只落"每股/股本/回报率"这组**估值要用**的字段，不落 585 列全表（那属于财务报表，另表另议）。

用法：
    python data/load_tdx_gpcw.py --src "C:\\Users\\Administrator\\Desktop\\tdxfin.zip" --dry-run
    python data/load_tdx_gpcw.py --src ... --periods 20061231,20101231
    python data/load_tdx_gpcw.py --status
"""
from __future__ import annotations

import argparse
import re
import sys
import warnings
import zipfile
from datetime import datetime
from pathlib import Path

warnings.filterwarnings("ignore")

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / "data" / "cache" / "finance_gpcw.db"
WORK = BASE / "data" / "cache" / "gpcw_extract"
SOURCE = "tdx:gpcw"

# gpcw 中文字段 → 我们的英文列名（只取估值/回报相关的这一组）
COLMAP = {
    "基本每股收益": "eps_basic",
    "扣除非经常性损益每股收益": "eps_deducted",
    "每股净资产": "bps",
    "每股未分配利润": "undist_ps",
    "每股资本公积金": "cap_reserve_ps",
    "每股经营现金流量": "ocf_ps",
    "净资产收益率": "roe",
    "实收资本（或股本）": "total_share",
}


def ensure(con):
    con.execute("""CREATE TABLE IF NOT EXISTS gpcw(
        code TEXT, report_date TEXT, %s, source TEXT, loaded_at TEXT,
        PRIMARY KEY(code, report_date))""" % ", ".join("%s REAL" % v for v in COLMAP.values()))
    con.execute("CREATE INDEX IF NOT EXISTS idx_gpcw_date ON gpcw(report_date)")
    con.execute("""CREATE TABLE IF NOT EXISTS _periods(
        period TEXT PRIMARY KEY, rows INTEGER, codes INTEGER, loaded_at TEXT)""")


def parse_period(zpath: Path):
    """解析单期 gpcw → [(code, report_date, {en: val})]。"""
    from mootdx.financial.financial import FinancialReader
    df = FinancialReader.to_data(str(zpath))
    cols = list(df.columns)
    code_col = next((c for c in cols if str(c).lower() in ("code", "stock_code", "股票代码")), None)
    rd_col = next((c for c in cols if str(c).lower() in ("report_date", "报告期")), None)
    # ★实测（2026-10-02）：mootdx 解析出的 DataFrame **把股票代码放在 index 上**（index.name='code'，
    #   形如 '000001'），**不是列** —— 我第一次按列找 code 找不到 → code 全为空 → zfill 成全 '000000'
    #   → PK(code, report_date) 把整期塌成 1 行（表现为"入了 3 期却只有 3 行"）。这里改为走 index。
    use_index_code = code_col is None and df.index.name == "code"
    m = re.search(r"(\d{8})", zpath.name)
    rd_name = m.group(1) if m else ""
    out = []
    for idx, row in df.iterrows():
        d = row.to_dict()
        code = str(idx) if use_index_code else (str(d.get(code_col)) if code_col else "")
        code = re.sub(r"\.0$", "", code).zfill(6)
        rd = str(d.get(rd_col)) if rd_col else rd_name
        rd = re.sub(r"\.0$", "", rd)
        if not re.fullmatch(r"\d{6}", code) or not re.fullmatch(r"\d{8}", rd):
            continue
        rec = {}
        for cn, en in COLMAP.items():
            v = d.get(cn)
            try:
                fv = float(v)
                rec[en] = None if fv != fv else fv          # NaN → None
            except (TypeError, ValueError):
                rec[en] = None
        out.append((code, rd, rec))
    return out


def status():
    if not OUT.exists():
        print("[状态] 尚未入库", OUT); return
    import sqlite3
    con = sqlite3.connect("file:%s?mode=ro" % OUT.as_posix(), uri=True, timeout=120)
    try:
        n, c, mn, mx = con.execute("SELECT COUNT(*), COUNT(DISTINCT code), MIN(report_date), MAX(report_date) "
                                   "FROM gpcw").fetchone()
        p = con.execute("SELECT COUNT(*) FROM _periods").fetchone()[0]
        print("[状态] gpcw 行=%d 票=%d 期=%d  %s → %s" % (n, c, p, mn, mx))
        for col in ("eps_basic", "bps", "roe", "total_share"):
            k = con.execute("SELECT COUNT(%s) FROM gpcw" % col).fetchone()[0]
            print("   %-12s 非空 %d (%.1f%%)" % (col, k, 100.0 * k / max(n, 1)))
        print("   1998-2015 行数:", con.execute("SELECT COUNT(*) FROM gpcw WHERE report_date < '20160101'").fetchone()[0])
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="通达信 gpcw 财务包入库（EPS/BPS/ROE/股本）")
    ap.add_argument("--src", default=str(Path.home() / "Desktop" / "tdxfin.zip"))
    ap.add_argument("--periods", default="", help="只入这些报告期（逗号分隔 YYYYMMDD）")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--keep-extract", action="store_true")
    args = ap.parse_args()

    if args.status:
        status(); return 0

    src = Path(args.src)
    if not src.exists():
        print("[失败] 源包不存在:", src); return 1
    WORK.mkdir(parents=True, exist_ok=True)

    import sqlite3
    with zipfile.ZipFile(src) as z:
        # ★2026-12-01：官方单期包 `gpcw{YYYYMMDD}.zip` 内部是 `gpcw{YYYYMMDD}.dat`（不是再套一层 zip）；
        #   原正则只认内层 .zip ⇒ 单期包 0 期。两种都收，`parse_period` 对 .dat 同样可读（mootdx）。
        names = [n for n in z.namelist()
                 if re.fullmatch(r"gpcw\d{8}\.(zip|dat)", Path(n).name)]
        names.sort()
        if args.periods:
            want = {p.strip() for p in args.periods.split(",") if p.strip()}
            names = [n for n in names if re.search(r"(\d{8})", n).group(1) in want]
        if args.limit:
            names = names[:args.limit]
        print("[源] %s：%d 个报告期待处理" % (src.name, len(names)))
        if args.dry_run:
            print("[演练] 前 8 期:", [re.search(r"\d{8}", n).group(0) for n in names[:8]])
            print("[演练] 尾 4 期:", [re.search(r"\d{8}", n).group(0) for n in names[-4:]])
            return 0

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con = sqlite3.connect(str(OUT), timeout=300)
        con.execute("PRAGMA busy_timeout=300000")
        ensure(con)
        cols = ["code", "report_date"] + list(COLMAP.values()) + ["source", "loaded_at"]
        ph = ",".join("?" * len(cols))
        done = 0
        for i, n in enumerate(names, 1):
            period = re.search(r"(\d{8})", n).group(1)
            p = WORK / Path(n).name
            if not p.exists():
                p.write_bytes(z.read(n))
            try:
                rows = parse_period(p)
            except Exception as e:                                     # noqa: BLE001
                print("  [失败] %s: %s: %s" % (period, type(e).__name__, str(e)[:90])); continue
            payload = [(c, rd, *[r[k] for k in COLMAP.values()], SOURCE, now) for c, rd, r in rows]
            con.executemany("INSERT OR REPLACE INTO gpcw VALUES (%s)" % ph, payload)
            con.execute("INSERT OR REPLACE INTO _periods VALUES (?,?,?,?)",
                        (period, len(payload), len({c for c, _, _ in rows}), now))
            con.commit()
            done += 1
            if i % 10 == 0 or i == len(names):
                print("  [%d/%d] %s → %d 行（累计已入 %d 期）" % (i, len(names), period, len(payload), done), flush=True)
            if not args.keep_extract:
                try:
                    p.unlink()
                except OSError:
                    pass
        con.close()
    print("[完成] 入库 %d 期" % done)
    status()
    return 0


if __name__ == "__main__":
    sys.exit(main())
