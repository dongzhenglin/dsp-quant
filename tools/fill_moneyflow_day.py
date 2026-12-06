# -*- coding: utf-8 -*-
"""tools/fill_moneyflow_day.py — 单日补 `moneyflow.db::moneyflow_daily` 的缺行（多通道、可续跑）。

## 为什么需要它（2026-11-28 调查结论）

`moneyflow_daily` 缺 **2022-12-14**（0 行）与 **2024-07-16**（仅 1 行）。四个通道逐一实测：

| 通道 | 结果 | 证据 |
|---|---|---|
| 新浪 `MoneyFlow.ssl_qsfx_zjlrqs`（本表历史的主源） | ❌ **上游本身就缺这两天** | num=3000 拉到 2014-07，邻近日齐全（12-12/12-13/12-15），唯独没有 12-14；2024-07-16 同理 |
| 东财 push2his（`ak.stock_individual_fund_flow`） | ❌ IP 限流 | `RemoteDisconnected`（2026-11-28 实测） |
| 通达信 eltdx `money_flow.daily()` | ❌ 只有**最近 5 天** | 实测 2026-11-23~11-27 |
| 通达信 eltdx 逐笔（`tick(date=...)`） | ⚠️ 历史可取（2022-12-14 有 4,173 笔），但**口径对不上** | 用东财分档（≥100万/20-100万/4-20万/<4万）重建 600519 2026-11-27：main=6.15 亿 vs 库内 5.14 亿（**差 20%**）⇒ 不能当权威值写库 |
| tushare `pro.moneyflow(trade_date=...)` | ✅ 口径正确、整市场一次返回 | **当前未配置 token** |

⇒ 结论：**本地现有数据源修不了这两天**；一旦拿到 tushare token（或东财窗口恢复），本工具一条命令即可补完。

## 用法

    <py> -B -X utf8 tools/fill_moneyflow_day.py --date 2022-12-14 --probe     # 只探测通道可用性
    <py> -B -X utf8 tools/fill_moneyflow_day.py --date 2022-12-14 --apply     # 自动选可用通道并写库
    <py> -B -X utf8 tools/fill_moneyflow_day.py --date 2022-12-14,2024-07-16 --source tushare --apply

通道：`tushare`（需 `TUSHARE_TOKEN` 环境变量或 `harness/home/.credentials.yaml`）、`akshare`（东财逐票全history，限流时自动跳过）、`auto`（tushare 优先）。
只 `INSERT OR IGNORE`（不覆盖已有行），中断可重跑（按 code 游标续）。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "cache" / "moneyflow.db"
BARS = ROOT / "data" / "cache" / "bars.db"
CURSOR = ROOT / "data" / "cache" / "_fill_moneyflow_cursor.json"
COLUMNS = ["date", "code", "main_net", "small_net", "mid_net", "large_net", "xlarge_net",
           "main_ratio", "close", "pct", "source", "updated_at"]


def _token() -> str:
    tok = os.environ.get("TUSHARE_TOKEN", "").strip()
    if tok:
        return tok
    for p in (ROOT / "harness" / "home" / ".credentials.yaml",):
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                if "TUSHARE" in line.upper() and ":" in line:
                    v = line.split(":", 1)[1].strip().strip("'\"")
                    if v and v.upper() not in ("", "NONE", "NULL"):
                        return v
        except OSError:
            pass
    return ""


def probe(date: str) -> dict:
    out = {"date": date, "tushare": False, "akshare": False, "reason": {}}
    if _token():
        try:
            import tushare as ts
            pro = ts.pro_api(_token())
            df = pro.moneyflow(trade_date=date.replace("-", ""))
            out["tushare"] = df is not None and len(df) > 0
            out["reason"]["tushare"] = f"rows={0 if df is None else len(df)}"
        except Exception as e:                                    # noqa: BLE001
            out["reason"]["tushare"] = f"{type(e).__name__}: {str(e)[:60]}"
    else:
        out["reason"]["tushare"] = "未配置 token"
    try:
        import akshare as ak
        df = ak.stock_individual_fund_flow(stock="600519", market="sh")
        out["akshare"] = df is not None and len(df) > 0
        out["reason"]["akshare"] = f"rows={0 if df is None else len(df)}"
    except Exception as e:                                        # noqa: BLE001
        out["reason"]["akshare"] = f"{type(e).__name__}: {str(e)[:60]}"
    return out


def _codes() -> list:
    con = sqlite3.connect(f"file:{BARS.as_posix()}?mode=ro", uri=True)
    try:
        return [r[0] for r in con.execute(
            "SELECT DISTINCT code FROM daily_bar WHERE adjust='qfq' AND code GLOB '[0-9][0-9][0-9][0-9][0-9][0-9].*'")]
    finally:
        con.close()


def fill_tushare(dates, apply: bool) -> int:
    import tushare as ts
    pro = ts.pro_api(_token())
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=rw", uri=True, timeout=120)
    total = 0
    try:
        for d in dates:
            df = pro.moneyflow(trade_date=d.replace("-", ""))
            if df is None or len(df) == 0:
                print(f"  [tushare] {d}: 0 行")
                continue
            rows = []
            for r in df.itertuples(index=False):
                g = lambda v: float(v or 0) * 1e4                  # 万元 → 元
                rows.append((
                    d, f"{str(r.ts_code)[:6]}.{str(r.ts_code).split('.')[-1]}",
                    g(getattr(r, "net_mf_amount", 0)),
                    g(getattr(r, "buy_sm_amount", 0) - getattr(r, "sell_sm_amount", 0)),
                    g(getattr(r, "buy_md_amount", 0) - getattr(r, "sell_md_amount", 0)),
                    g(getattr(r, "buy_lg_amount", 0) - getattr(r, "sell_lg_amount", 0)),
                    g(getattr(r, "buy_elg_amount", 0) - getattr(r, "sell_elg_amount", 0)),
                    None, None, None, "tushare", time.strftime("%Y-%m-%d %H:%M:%S")))
            if apply:
                con.executemany(
                    "INSERT OR IGNORE INTO moneyflow_daily (%s) VALUES (%s)"
                    % (", ".join(COLUMNS), ", ".join("?" * len(COLUMNS))), rows)
                con.commit()
            total += len(rows)
            print(f"  [tushare] {d}: {'写入' if apply else '可补'} {len(rows)} 行")
        return total
    finally:
        con.close()


def _load_off(date: str) -> int:
    try:
        d = json.loads(CURSOR.read_text(encoding="utf-8"))
        return int((d.get(date) or {}).get("offset") or 0)
    except Exception:                                             # noqa: BLE001
        return 0


def _save_off(date: str, offset: int) -> None:
    try:
        d = {}
        if CURSOR.exists():
            d = json.loads(CURSOR.read_text(encoding="utf-8"))
        d[date] = {"offset": int(offset), "updated": time.strftime("%Y-%m-%d %H:%M:%S")}
        CURSOR.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def fill_akshare(date: str, apply: bool, limit: int = 0, max_seconds: float = 1200) -> dict:
    """逐票拉东财全历史、只补该日缺失行。带**代码游标**，中断可续（同一日多次短跑累加）。"""
    import akshare as ak

    codes = _codes()
    if limit:
        codes = codes[:limit]
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=rw", uri=True, timeout=120)
    try:
        have = {r[0] for r in con.execute("SELECT code FROM moneyflow_daily WHERE date=?", (date,))}
        start = _load_off(date)
        todo = [c for c in codes[start:] if c not in have]
        print(f"  [akshare] {date}: 已有 {len(have)} 只 | 起点 {start}/{len(codes)} | 待补 {len(todo)}")
        t0 = time.time()
        filled = 0
        fails = 0
        idx = start
        for code in todo:
            if time.time() - t0 > max_seconds:
                break
            idx = codes.index(code) if code in codes else idx
            c6, ex = code[:6], code.split(".")[-1].lower()
            try:
                df = ak.stock_individual_fund_flow(stock=c6, market="sh" if ex == "sh" else "sz")
                fails = 0
            except Exception:                                     # noqa: BLE001
                fails += 1
                if fails >= 30:                                   # 连续 30 只失败 ⇒ 窗口又关了，立刻收工
                    print(f"    !! 连续 {fails} 只失败，提前收工（保存游标，等下轮）", flush=True)
                    break
                time.sleep(0.5)
                continue
            idx = min(len(codes), idx + 1)
            hit = df[df["日期"].astype(str).str[:10] == date]
            if not hit.empty:
                r = hit.iloc[0]
                row = (date, code, float(r["主力净流入-净额"]), float(r["小单净流入-净额"]),
                       float(r["中单净流入-净额"]), float(r["大单净流入-净额"]),
                       float(r["超大单净流入-净额"]), None, None, None, "em_akshare",
                       time.strftime("%Y-%m-%d %H:%M:%S"))
                if apply:
                    con.execute("INSERT OR IGNORE INTO moneyflow_daily (%s) VALUES (%s)"
                                % (", ".join(COLUMNS), ", ".join("?" * len(COLUMNS))), row)
                    con.commit()
                filled += 1
            if idx % 200 == 0:
                _save_off(date, idx)
                print(f"    … {idx}/{len(codes)}，本次补 {filled}", flush=True)
        _save_off(date, idx)
        left = len([c for c in codes if c not in have]) - filled
        return {"filled": filled, "next": idx, "remaining": max(0, left),
                "elapsed": round(time.time() - t0, 1)}
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="单日补 moneyflow_daily 缺行")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD，多个用逗号分隔")
    ap.add_argument("--source", default="auto", choices=["auto", "tushare", "akshare"])
    ap.add_argument("--probe", action="store_true", help="只探测通道可用性")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-seconds", type=float, default=1200.0)
    args = ap.parse_args(argv)

    dates = [d.strip() for d in args.date.split(",") if d.strip()]
    if args.probe:
        for d in dates:
            print(json.dumps(probe(d), ensure_ascii=False))
        return 0

    # 已补齐的日期直接跳过（日链每天调用时做到幂等、零网络）
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    counts = {d: con.execute("SELECT COUNT(*) FROM moneyflow_daily WHERE date=?", (d,)).fetchone()[0]
              for d in dates}
    con.close()
    dates = [d for d in dates if counts.get(d, 0) < 100]
    if not dates:
        print("目标日期均已补齐（>=100 行），无需动作")
        return 0

    total = 0
    for d in dates:
        info = probe(d)
        src = args.source
        if src == "auto":
            src = "tushare" if info["tushare"] else ("akshare" if info["akshare"] else "")
        if not src:
            print(f"[{d}] 无可用通道：{info['reason']}")
            continue
        if src == "akshare" and not info["akshare"]:
            print(f"[{d}] 东财不可用，跳过：{info['reason']['akshare'][:70]}")
            continue
        if src == "tushare":
            n = fill_tushare([d], args.apply)
        else:
            r = fill_akshare(d, args.apply, args.limit, args.max_seconds)
            n = r["filled"]
            print(f"[{d}] {'写入' if args.apply else '可补'} {n} 行｜游标 {r['next']}｜剩余约 {r['remaining']}（通道 {src}）")
        total += n
    print(f"合计 {total} 行" + ("" if args.apply else "（dry-run）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
