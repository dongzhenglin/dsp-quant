# -*- coding: utf-8 -*-
"""data/fetch_stock_basic.py — 股票基础信息表（名称/行业/上市日期）

供档案、排名、看板使用。baostock query_stock_basic（8880 行全市场含指数/B股）
+ query_stock_industry（行业映射）→ data/cache/stock_basic.db

★2026-12-01 备用源：TdxQuant（通达信官方量化接口，`data/tdxquant_source.py`）
  · 为什么需要：baostock 曾在 2026-09-12 触发风控（10001011）拉黑账号，整步失败 ⇒ 名称/ST 停更。
    TQ 走本机通达信客户端、免 token，实测 5,584 只名称 **0.18s**（带名称）——是天然的备用源。
  · 边界（诚实登记）：TQ 只给 **代码 + 名称**（上市/退市日期、行业要另走 relation，5,584 只 ×0.1s 太慢）
    ⇒ 备用模式**只补名称/覆盖面**，ipo/out/industry/status **保留库内已有值**，不拿空串覆盖。
  · 开关：`--source auto`（默认，baostock 优先、TQ 补缺）/ `--source baostock` / `--source tdxquant`；
    配置文件 `config/params.yaml::data.tdxquant.enabled` 可整体关掉；客户端没开时自动跳过（不阻塞）。

用法：
  python data/fetch_stock_basic.py                  # auto：baostock + TQ 补缺
  python data/fetch_stock_basic.py --source tdxquant # 只用 TQ（baostock 挂了的应急路径）
  python data/fetch_stock_basic.py --no-tq          # 纯 baostock（2026-12-01 之前的行为）
"""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
DB = CACHE_DIR / "stock_basic.db"


def _log(msg: str) -> None:
    print(f"[fetch_stock_basic] {msg}", flush=True)


def _existing() -> dict:
    """库内现有行 → {code: dict}（用于「备用源不覆盖已有 ipo/行业」）。"""
    out = {}
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(stock_basic)")]
            if not cols:
                return {}
            for row in con.execute("SELECT * FROM stock_basic"):
                d = dict(zip(cols, row))
                code = str(d.get("code") or "").upper()
                if code:
                    out[code] = d
        finally:
            con.close()
    except Exception:
        return {}
    return out


def _from_baostock():
    """→ ({code: {name, ipo, out, status}}, {code: industry})；失败 → ({}, {})。"""
    stocks, ind = {}, {}
    try:
        import baostock as bs
    except Exception as e:                                # noqa: BLE001
        _log(f"baostock 不可用: {type(e).__name__}: {str(e)[:80]}")
        return stocks, ind
    try:
        lg = bs.login()
        if getattr(lg, "error_code", "0") != "0":
            _log(f"baostock 登录失败: {getattr(lg, 'error_msg', '')}")
            return stocks, ind
    except Exception as e:                                # noqa: BLE001
        _log(f"baostock 登录异常: {type(e).__name__}: {str(e)[:80]}")
        return stocks, ind
    try:
        # 1) 股票列表（全市场：type=1 股票，含退市 status=0 供档案）
        rs = bs.query_stock_basic()
        rows = []
        while rs.error_code == "0" and rs.next():
            rows.append(rs.get_row_data())
        # fields: code, code_name, ipoDate, outDate, type, status
        for r in rows:
            if r[4] != "1":        # type=1 股票（排除指数/基金/债券）
                continue
            code = r[0].replace("sh.", "").replace("sz.", "").upper()
            code = code[:6] + (".SH" if r[0].startswith("sh.") else ".SZ")
            stocks[code] = {"name": r[1], "ipo": r[2], "out": r[3], "status": r[5]}

        # 2) 行业映射
        try:
            ri = bs.query_stock_industry()
            while ri.error_code == "0" and ri.next():
                row = ri.get_row_data()   # updateDate, code, code_name, industry, classification
                c = row[1].replace("sh.", "").replace("sz.", "").upper()
                c = c[:6] + (".SH" if row[1].startswith("sh.") else ".SZ")
                if len(row) > 3 and row[3]:
                    ind[c] = row[3]
        except Exception as e:                            # noqa: BLE001
            _log(f"industry fetch warn: {str(e)[:80]}")
    finally:
        try:
            bs.logout()
        except Exception:
            pass
    return stocks, ind


def _from_tdxquant() -> dict:
    """→ {code: {name}}；不可用/失败 → {}（绝不抛）。"""
    try:
        from data import tdxquant_source as tq          # noqa: PLC0415
    except Exception as e:                                # noqa: BLE001
        _log(f"TdxQuant 导入失败: {type(e).__name__}: {str(e)[:80]}")
        return {}
    try:
        if not tq.available():
            _log(f"TdxQuant 不可用（跳过备用源）: {tq.state().get('why', '')}")
            return {}
        raw = tq.stock_list(with_name=True) or []
    except Exception as e:                                # noqa: BLE001
        _log(f"TdxQuant 取数异常: {type(e).__name__}: {str(e)[:80]}")
        return {}
    out = {}
    for it in raw:
        code, name = str(it.get("Code") or "").upper(), str(it.get("Name") or "").strip()
        if code and name:
            out[code] = {"name": name}
    _log(f"TdxQuant 名称 {len(out)} 只")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="股票基础信息（baostock 主源 + TdxQuant 备用源）")
    ap.add_argument("--source", choices=["auto", "baostock", "tdxquant"], default="auto",
                    help="auto=baostock 优先 TQ 补缺（默认）；baostock=纯主源；tdxquant=纯备用源")
    ap.add_argument("--no-tq", action="store_true", help="等价 --source baostock")
    args = ap.parse_args()
    src = "baostock" if args.no_tq else args.source

    existing = _existing()
    stocks, ind = ({}, {})
    if src in ("auto", "baostock"):
        stocks, ind = _from_baostock()
        _log(f"baostock: 股票 {len(stocks)} 只 / 行业 {len(ind)} 只")
    tq = {}
    if src in ("auto", "tdxquant"):
        tq = _from_tdxquant()

    if not stocks and not tq:
        _log("[失败] 两个源都取不到数据 → 不写库")
        return 1

    # 合并：baostock 的行优先；TQ 只补「baostock 没有的代码」和「名称为空的代码」
    merged = {}
    for code, d in stocks.items():
        merged[code] = dict(d)
    added = 0
    for code, d in tq.items():
        if code not in merged:
            merged[code] = {"name": d["name"], "ipo": "", "out": "", "status": "1"}
            if code not in existing:
                added += 1
        elif not str(merged[code].get("name") or "").strip():
            merged[code]["name"] = d["name"]

    if not merged:
        _log("[失败] 合并后 0 行 → 不写库")
        return 1

    # 3) 入库（显式列名：新增列由别的写入器负责，这里只写自己管的 6 列）
    con = sqlite3.connect(str(DB))
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS stock_basic (
            code TEXT PRIMARY KEY, name TEXT, industry TEXT,
            ipo_date TEXT, out_date TEXT, status TEXT)""")
        # 先确认实际列（schema 由 migration 扩过：delist_date / list_status / source_name）
        have = {r[1] for r in con.execute("PRAGMA table_info(stock_basic)")}
        cols = ["code", "name", "industry", "ipo_date", "out_date", "status"]
        cols = [c for c in cols if c in have]
        if "source_name" in have and "source_name" not in cols:
            cols.append("source_name")                     # 有就写，让「谁是备用源」可审计
        q = ("INSERT OR REPLACE INTO stock_basic (%s) VALUES (%s)"
             % (",".join(cols), ",".join("?" * len(cols))))
        n = 0
        for code, d in merged.items():
            old = existing.get(code) or {}
            # ★备用源不覆盖已有值：TQ 没有 ipo/行业/退市信息，拿空串覆盖 = 数据倒退
            ipo = str(d.get("ipo") or old.get("ipo_date") or "")
            out = str(d.get("out") or old.get("out_date") or "")
            status = str(d.get("status") or old.get("status") or "1")
            industry = str(ind.get(code) or old.get("industry") or "")
            # ★名称：baostock 本次给了就用它（主源权威）；否则**保留库内已有名**，只给新代码补名。
            #   为什么不拿 TQ 覆盖同名：TQ/通达信口径是「万 科Ａ」（全角Ａ+空格），
            #   与库内「万科A」字符串不等（实测 110/5,567 处差异），覆盖会让下游按名匹配出现漂移。
            if code in stocks and str(stocks[code].get("name") or "").strip():
                name = str(stocks[code]["name"]).strip()
            else:
                name = str(old.get("name") or d.get("name") or "").strip()
            vals = {"code": code, "name": name, "industry": industry,
                    "ipo_date": ipo, "out_date": out, "status": status,
                    "source_name": ("tdxquant"
                                    if (code not in stocks and code not in existing and code in tq)
                                    else (old.get("source_name") or "baostock"))}
            con.execute(q, [vals.get(c) for c in cols])
            n += 1
        con.commit()
        total = con.execute("SELECT COUNT(*) FROM stock_basic").fetchone()[0]
        with_ind = con.execute("SELECT COUNT(*) FROM stock_basic WHERE industry!=''").fetchone()[0]
        with_tq = (con.execute("SELECT COUNT(*) FROM stock_basic WHERE source_name='tdxquant'")
                   .fetchone()[0] if "source_name" in have else 0)
    finally:
        con.close()
    _log(f"股票基础信息入库: {n} 只（baostock {len(stocks)} / TQ 新增 {added} / "
         f"库内 {total}，含行业 {with_ind}，TQ 来源 {with_tq}）→ {DB}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
