# -*- coding: utf-8 -*-
r"""data/backfill_tick_history.py — 逐笔（分笔）**历史**回补（★2026-10-04 新增）

背景：旧结论已被证伪
-------------------
`dshquant_map.yaml` 的 tick 域原文写着：
    ★**历史 tick 无源可补**（现有多源都不提供长历史逐笔），只能往后累积。
    ★容量纪律：全市场逐日约 3.4 GB/日 → 只收 10 只关注集，max_mb_per_day=200 兜底。

★2026-10-04 实测**证伪"无源可补"**：「数据源软件」的 `eltdx_tdx` 适配器走通达信 7709
`trades.all_history`（0x0fc6）——**按日期回补历史逐笔**（腾讯源只能当日）。
所以缺的不是"源"，而是一条**把历史逐笔写进 tick.db 的通道**：本脚本即是这条通道。

实测缺口（2026-10-04，官方交易日历比对）：tick.db 只有 **2 个交易日**
  · 2026-07-20 —— quant_data 迁移的全市场单日快照（5,529 只 / 2,236 万行）
  · 2026-09-30 —— 日更首日（10 只）
  内部**缺失 50 个交易日**（2026-07-21 ~ 2026-09-14）。

设计（两段式，复用既有已审计组件，不重实现协议）
------------------------------------------------
  ① 取数：调用「数据源软件」CLI
       python -m datasource fetch tick --source eltdx_tdx --codes <关注集> --date YYYY-MM-DD
     落地 `数据源软件/store/tick/eltdx_tick_YYYYMMDD.parquet`（**按日一文件 ⇒ 不互相覆盖**）。
  ② 落库：读该 parquet，按 **tick.db 既有迁移表口径**写进 `data/cache/tick.db::tick`
     （列与 `data/fetch_tick_astock.py::COLS` 完全一致；累计量由逐笔增量累加）。

口径（与既有表一致，勿改）
--------------------------
    volume/amount            当日累计（股 / 元）—— 由每笔增量累加
    volume_delta/amount_delta 每笔增量（eltdx 的 volume 单位＝**手** ⇒ ×100 换算成股）
    last_price/open/high/low  元；open/high/low/last_close 由当日逐笔推算
    pvolume/stock_status/open_int/last_settlement/settlement/transaction_num
                              **NULL**（上游未给；★禁止 fillna(0)，见 AGENTS.md 数据边界第 5 条）
    source                    `eltdx_tick_history`（与日更的 `tencent_ticks` 可区分）

用法
----
    python data/backfill_tick_history.py --status            # 只报缺口与库内现状
    python data/backfill_tick_history.py --dry-run           # 只列计划
    python data/backfill_tick_history.py --limit-days 3      # 冒烟：只补最近 3 个缺失日
    python data/backfill_tick_history.py                     # 补全部缺失交易日
    python data/backfill_tick_history.py --codes 600519.SH,000001.SZ
    python data/backfill_tick_history.py --from 2026-08-01 --to 2026-09-15
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR                      # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

# ★R45：同级目录兜底，可用 DSQ_SOURCE_ROOT 覆盖（原硬编码搬家前的旧根）
DS_ROOT = Path(os.environ.get("DSQ_SOURCE_ROOT") or (BASE.parent / "数据源软件"))   # 「数据源软件」根目录（取数层）
STATE = BASE / "logs" / "backfill_tick_history.json"
COLS = ["code", "trade_time", "last_price", "open", "high", "low", "last_close",
        "volume", "amount", "volume_delta", "amount_delta", "pvolume", "stock_status",
        "open_int", "last_settlement", "settlement", "transaction_num", "source"]
UNIVERSE_DEFAULT = ["600519.SH", "000001.SZ", "300750.SZ", "601318.SH", "000858.SZ",
                    "002594.SZ", "688981.SH", "600036.SH", "601899.SH", "000333.SZ"]


def _py() -> str:
    for c in (BASE / ".venv" / "Scripts" / "python.exe", BASE / ".venv" / "bin" / "python"):
        if c.exists():
            return str(c)
    return sys.executable


def _tick_db() -> Path:
    return CACHE_DIR / "tick.db"


def trading_days() -> list[str]:
    """官方交易日历（只读 sector.db）。"""
    p = CACHE_DIR / "sector.db"
    con = connect_ro(p.as_posix())
    try:
        rows = [str(r[0]) for r in con.execute(
            "SELECT date FROM trading_calendar WHERE is_trading_day=1 ORDER BY date")]
    finally:
        con.close()
    return [r.replace("-", "")[:8] for r in rows]


def have_days() -> set[str]:
    db = _tick_db()
    if not db.exists():
        return set()
    con = connect_ro(db.as_posix())
    try:
        return {str(r[0])[:10].replace("-", "") for r in
                con.execute("SELECT DISTINCT substr(trade_time,1,10) FROM tick")}
    finally:
        con.close()


def status(from_: str | None, to: str | None) -> dict:
    tr = trading_days()
    # ★窗口必须**有下界**：不给 --from 时取库内最早的那一天（本仓 tick 始于 2026-07-20 的迁移快照）。
    #   否则会把 1990 年以来的 8,700 多个交易日都算成"缺失"——那是"本仓从未打算收 tick"，
    #   不是"历史缺失"，混在一起会把计划撑成不可执行（且逐日请求上游 8,700 次毫无意义）。
    if not from_:
        ex = have_days()
        from_ = min(ex) if ex else ""
    if from_:
        tr = [d for d in tr if d >= from_.replace("-", "")]
    if to:
        tr = [d for d in tr if d <= to.replace("-", "")]
    if not tr:
        return {"error": "区间内无交易日"}
    have = have_days()
    miss = [d for d in tr if d not in have]
    db = _tick_db()
    info = {"db": str(db), "db_gb": round(db.stat().st_size / 1024 ** 3, 2) if db.exists() else 0,
            "window": [tr[0], tr[-1]], "trading_days": len(tr), "have": len(tr) - len(miss),
            "missing": len(miss), "missing_days": miss}
    return info


def fetch_store(day: str, codes: list[str], timeout: float) -> tuple[bool, str]:
    """调「数据源软件」CLI 取某一日历史逐笔 → store parquet。"""
    cmd = [_py(), "-X", "utf8", "-m", "datasource", "fetch", "tick",
           "--source", "eltdx_tdx", "--codes", ",".join(codes), "--date", day]
    p = subprocess.run(cmd, cwd=str(DS_ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode == 0, out.strip().splitlines()[-1] if out.strip() else f"rc={p.returncode}"


def store_file(day: str) -> Path:
    return DS_ROOT / "store" / "tick" / f"eltdx_tick_{day.replace('-', '')}.parquet"


def ingest(day: str, dry_run: bool = False) -> tuple[int, str]:
    """读 store parquet → tick.db（迁移表口径）。返回 (写入行数, 说明)。"""
    import pandas as pd
    fp = store_file(day)
    if not fp.exists():
        return 0, f"store 无文件 {fp.name}"
    df = pd.read_parquet(fp)
    if df is None or len(df) == 0:
        return 0, "store 文件 0 行"
    # store 的 code 是 6 位，tick.db 用带后缀写法
    def suf(c: str) -> str:
        c = str(c)
        if "." in c:
            return c
        if c.startswith(("6", "9", "5")):
            return f"{c}.SH"
        if c.startswith(("4", "8", "92")):
            return f"{c}.BJ"
        return f"{c}.SZ"

    rows = []
    for code, g in df.sort_values(["code", "seq"]).groupby("code", sort=False):
        out_code = suf(code)
        vol_cum = amt_cum = 0.0
        g = g.reset_index(drop=True)
        first_price = float(g["price"].iloc[0])
        open_px = high = low = first_price
        for r in g.itertuples(index=False):
            px = float(r.price)
            v_share = float(r.volume) * 100.0                 # 手 → 股
            a_yuan = float(r.amount) if r.amount is not None else px * v_share
            vol_cum += v_share
            amt_cum += a_yuan
            high = max(high, px)
            low = min(low, px)
            rows.append((out_code, f"{r.date} {r.time}:00", px, open_px, high, low, None,
                         vol_cum, amt_cum, v_share, a_yuan,
                         None, None, None, None, None, None, "eltdx_tick_history"))
    if dry_run:
        return len(rows), f"[DRY] {len(rows)} 行 / {df['code'].nunique()} 只"
    db = _tick_db()
    con = sqlite3.connect(str(db), timeout=120)
    try:
        con.execute("PRAGMA busy_timeout=120000")
        con.execute("CREATE TABLE IF NOT EXISTS tick (code TEXT, trade_time TEXT, last_price REAL,"
                    " open REAL, high REAL, low REAL, last_close REAL, volume REAL, amount REAL,"
                    " volume_delta REAL, amount_delta REAL, pvolume REAL, stock_status INTEGER,"
                    " open_int REAL, last_settlement REAL, settlement REAL, transaction_num REAL,"
                    " source TEXT)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_tick ON tick(code, trade_time)")
        # 幂等：先删该日（仅删本通道写的行，保留迁移/日更行）
        con.execute("DELETE FROM tick WHERE substr(trade_time,1,10)=? AND source='eltdx_tick_history'",
                    (f"{day[:4]}-{day[4:6]}-{day[6:]}",))
        con.executemany(f"INSERT INTO tick ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})", rows)
        con.commit()
    finally:
        con.close()
    return len(rows), f"{len(rows)} 行 / {df['code'].nunique()} 只"


def main() -> int:
    ap = argparse.ArgumentParser(description="逐笔历史回补（eltdx 0x0fc6 → store → tick.db）")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit-days", type=int, default=0)
    ap.add_argument("--codes", default="")
    ap.add_argument("--from", dest="from_", default="")
    ap.add_argument("--to", default="")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--skip-fetch", action="store_true", help="跳过取数，只用 store 里已有文件落库")
    args = ap.parse_args()

    st = status(args.from_, args.to)
    if args.status:
        print(json.dumps(st, ensure_ascii=False, indent=1))
        return 0
    if st.get("error"):
        print(st["error"])
        return 2

    codes = [c.strip() for c in args.codes.split(",") if c.strip()] or UNIVERSE_DEFAULT
    todo = st["missing_days"]
    if args.limit_days:
        todo = todo[-args.limit_days:]
    print(f"[窗口] {st['window'][0]} ~ {st['window'][1]}；交易日 {st['trading_days']}；"
          f"已有 {st['have']}；缺 {st['missing']}；本次处理 {len(todo)}")
    print(f"[关注集] {len(codes)} 只：{','.join(codes)}")
    print(f"[库] {st['db']}（{st['db_gb']} GB）")
    if args.dry_run:
        print("[计划] " + ", ".join(todo[:80]) + (" ..." if len(todo) > 80 else ""))
        return 0
    if not todo:
        print("没有待补的交易日")
        return 0

    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    state.setdefault("days", {})
    t0 = time.time()
    ok = bad = 0
    for i, d8 in enumerate(todo, 1):
        day = f"{d8[:4]}-{d8[4:6]}-{d8[6:]}"
        msg = ""
        if not args.skip_fetch:
            try:
                rc_ok, note = fetch_store(day, codes, args.timeout)
            except subprocess.TimeoutExpired:
                rc_ok, note = False, "取数超时"
            if not rc_ok:
                print(f"  [{i}/{len(todo)}] {day} 取数失败: {note}", flush=True)
                state["days"][d8] = {"ok": False, "note": note}
                STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
                bad += 1
                continue
        try:
            n, msg = ingest(day, dry_run=False)
        except Exception as e:                                        # noqa: BLE001
            n, msg = 0, f"落库异常 {type(e).__name__}: {str(e)[:70]}"
        good = n > 0
        ok += good
        bad += (not good)
        print(f"  [{i}/{len(todo)}] {day} {'OK ' if good else 'FAIL'} {msg}", flush=True)
        state["days"][d8] = {"ok": good, "rows": n, "note": msg}
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[完成] 成功 {ok} / 失败 {bad}，用时 {time.time()-t0:.0f}s")
    print("[终态]", json.dumps(status(args.from_, args.to), ensure_ascii=False)[:400])
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
