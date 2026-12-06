# -*- coding: utf-8 -*-
r"""data/update_tdx_avg_price.py — 一键更新 880003（通达信 7709 行情，盘中实时 / 收盘）

■ 用途（2026-11-30 业主）
  大盘页新增「更新 880003」按钮：**打开通达信金融终端后**，一键把 880003「平均股价」
  更新到最新。盘中点击 = 当前实时 OHLC；收盘后点击 = 当日最终 OHLC。

■ 数据来源与口径
  走通达信 7709 行情协议（vendor 的 `eltdx`，与终端同源，不需 UI 自动化）：
    · `bars.get("sh880003", period="day", count=N)` → 最近 N 个日线（OHLC 与终端 .day 一致）
    · `quotes.get_snapshots(["sh880003"])` → 实时快照（现价/开/高/低/总量/额）
    · 880003 必须带 `sh` 前缀：eltdx 的 normalize 会把裸 `880xxx` 判成北交所 ⇒ 空序列。
  ★量单位对齐：终端 `.day` 的 volume 是「原始量」（≈手×100）；eltdx 日线给 `volume_lots`
    （手），入库时 ×100；实时快照 `total_hand` 已是原始量，直接用。
  ★只补最近 N 天（默认 60）并覆盖今日：历史段仍以终端 `.day` 入库结果为准；
    不碰 `avg_price_sector`（板块口径另算）。

■ 产物（写 `data/cache/avg_price.db::tdx_avg_price` / `_meta`）
  · 新增/覆盖最近 N 天；今日盘中行每次点击覆盖为最新（收盘后再点即定稿）
  · meta 增：tdx_last_update / tdx_last_mode(realtime|close) / tdx_last_date /
    tdx_last_close / tdx_last_source=eltdx-7709
  · 保留原 tdx_source_file 等终端文件溯源信息

■ 用法
  python data/update_tdx_avg_price.py                 # 人读摘要
  python data/update_tdx_avg_price.py --json          # JSON（接口/脚本消费）
  python data/update_tdx_avg_price.py --days 60
  python data/update_tdx_avg_price.py --no-fallback   # 服务器失败时不回退本地 .day
  python data/update_tdx_avg_price.py --status        # 只看当前库内最新

■ 失败回退
  eltdx 不可用/连不上时，自动回退解析终端 `vipdoc/sh/lday/sh880003.day`（若存在且更新），
  返回 mode="file" 并带 warning；两者都失败才 ok=false。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import data.ingest_tdx_avg_price as T  # noqa: E402

DEFAULT_DAYS = 60
DEFAULT_VENDOR = r"D:\DEEPSEEK\数据源软件\vendor_libs"


def mode_for(now: datetime, last_date: str) -> str:
    """盘中实时 / 收盘：今日已有数据且处于交易时段（09:30~15:01）→ realtime，否则 close。"""
    if not last_date or last_date != now.strftime("%Y-%m-%d"):
        return "close"
    if now.weekday() >= 5:
        return "close"
    hm = now.hour * 60 + now.minute
    return "realtime" if (9 * 60 + 30) <= hm < (15 * 60 + 1) else "close"


def _is_trade_day(now: datetime) -> bool:
    try:
        from data.trade_calendar import is_trading_day  # noqa: PLC0415
        ok, _basis = is_trading_day(now.date())
        return (now.weekday() < 5) if ok is None else bool(ok)
    except Exception:
        return now.weekday() < 5


def _last_closed(now: datetime) -> str:
    """最近已收盘交易日；★本地日历可能滞后（12-01 实测仍停在 11-30）⇒ 交易日 15:05 后直接用今天。"""
    d = ""
    try:
        from data.trade_calendar import latest_closed_trade_date  # noqa: PLC0415
        d = str(latest_closed_trade_date(now) or "")
    except Exception:
        d = ""
    today = now.strftime("%Y-%m-%d")
    hm = now.hour * 60 + now.minute
    if _is_trade_day(now) and hm >= (15 * 60 + 5):
        return max(d, today)
    return d or (today if hm >= (15 * 60 + 5) else "")


def _is_live(now: datetime) -> bool:
    """是否处于盘中（交易日 09:30~15:01）。"""
    hm = now.hour * 60 + now.minute
    return _is_trade_day(now) and (9 * 60 + 30) <= hm < (15 * 60 + 1)


def _snapshot_row(snap, date_iso: str) -> dict | None:
    """从实时快照造一根当日 bar（日线未含今日时用）。"""
    if snap is None:
        return None
    try:
        c = float(snap.last_price)
    except Exception:
        return None
    if c <= 0:
        return None
    def _f(name):
        try:
            v = float(getattr(snap, name, 0) or 0)
            return v if v > 0 else None
        except Exception:
            return None
    return {"date": date_iso, "open": _f("open_price") or c,
            "high": _f("high_price") or c, "low": _f("low_price") or c,
            "close": c, "volume": _f("total_hand"), "amount": _f("amount")}


def _client(days: int):
    vendor = Path(os.environ.get("DSHQ_ELTDX_VENDOR") or DEFAULT_VENDOR)
    if not vendor.is_dir():
        raise RuntimeError(f"eltdx vendor 目录不存在：{vendor}")
    if str(vendor) not in sys.path:
        sys.path.insert(0, str(vendor))
    import eltdx  # noqa: PLC0415
    return eltdx.Client(timeout=8.0, probe_hosts=True)


def fetch(days: int = DEFAULT_DAYS) -> dict:
    """取 880003 最近 days 根日线 + 实时快照 → {rows, snapshot, mode, fetched_at}"""
    c = _client(days)
    try:
        series = c.bars.get("sh880003", period="day", adjust="none", count=int(days))
        bars = list(series.bars or [])
        if not bars:
            raise RuntimeError("通达信 7709 返回 880003 日线为空")
        rows = []
        for b in bars:
            t = getattr(b, "time", None)
            if t is None:
                continue
            rows.append({
                "date": t.strftime("%Y-%m-%d"),
                "open": float(b.open), "high": float(b.high),
                "low": float(b.low), "close": float(b.close),
                # 终端 .day 量 = volume_lots×100（原始量）；统一起见 ×100
                "volume": (float(b.volume_lots) * 100.0
                           if getattr(b, "volume_lots", None) is not None else None),
                "amount": (float(b.amount) if getattr(b, "amount", None) is not None else None),
            })
        rows.sort(key=lambda r: r["date"])
        snap = None
        try:
            snaps = c.quotes.get_snapshots(["sh880003"])
            snap = snaps[0] if snaps else None
        except Exception:
            snap = None
        return {"rows": rows, "snapshot": snap,
                "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    finally:
        try:
            c.close()
        except Exception:
            pass


def _apply_snapshot(rows: list, snap) -> dict:
    """用实时快照覆盖最后一根（今日）的 OHLC/量额；返回快照摘要。"""
    if snap is None or not rows:
        return {}
    last = rows[-1]
    try:
        lp = float(snap.last_price)
    except Exception:
        return {}
    if lp <= 0:
        return {}
    # 快照时间（时区已由库处理；这里只取日期用于对账）
    st = getattr(snap, "time", None)
    if st is not None and st.strftime("%Y-%m-%d") != last["date"]:
        return {}
    o = float(getattr(snap, "open_price", 0) or 0)
    h = float(getattr(snap, "high_price", 0) or 0)
    l = float(getattr(snap, "low_price", 0) or 0)
    if o > 0:
        last["open"] = o
    if h > 0:
        last["high"] = max(h, last.get("high") or 0)
    if l > 0:
        last["low"] = min(l, last.get("low") or l)
    last["close"] = lp
    th = getattr(snap, "total_hand", None)
    if th:
        last["volume"] = float(th)
    amt = getattr(snap, "amount", None)
    if amt:
        last["amount"] = float(amt)
    return {"snapshot_at": (st.strftime("%Y-%m-%d %H:%M:%S") if st is not None else ""),
            "last_price": lp}


def _upsert(rows: list, meta_extra: dict, src: str = "eltdx-7709") -> dict:
    """写 tdx_avg_price（INSERT OR REPLACE）+ meta；返回库内现状。"""
    built_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con = T._open()
    try:
        con.execute("PRAGMA busy_timeout=300000")
        con.execute("BEGIN IMMEDIATE")
        before = con.execute("SELECT COUNT(*) FROM tdx_avg_price").fetchone()[0]
        con.executemany(
            "INSERT OR REPLACE INTO tdx_avg_price "
            "(date,close,open,high,low,volume,amount,src,built_at) VALUES (?,?,?,?,?,?,?,?,?)",
            [(r["date"], r["close"], r.get("open"), r.get("high"), r.get("low"),
              r.get("volume"), r.get("amount"), src, built_at) for r in rows])
        n, d0, d1 = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM tdx_avg_price").fetchone()
        meta = {
            "tdx_code": "880003", "tdx_name": "A股平均股价", "tdx_market": "SH",
            "tdx_rows": str(int(n or 0)),
            "tdx_range_start": str(d0), "tdx_range_end": str(d1),
            "tdx_last_update": built_at,
            "tdx_last_source": src,
            **_upsert_meta(meta_extra),
        }
        con.executemany("INSERT OR REPLACE INTO tdx_avg_price_meta VALUES (?,?)",
                        [(str(k), str(v)) for k, v in meta.items()])
        con.commit()
        return {"db_rows": int(n or 0), "range_start": str(d0), "range_end": str(d1),
                "rows_added": int(n or 0) - int(before or 0)}
    finally:
        con.close()


def _upsert_meta(d: dict) -> dict:
    return {str(k): v for k, v in (d or {}).items() if v is not None}


def _prune_after(date_iso: str) -> int:
    """删除晚于最近已收盘日的行（挡 TDX 开盘前返回的当日占位 bar）。"""
    if not date_iso:
        return 0
    con = T._open()
    try:
        con.execute("PRAGMA busy_timeout=300000")
        con.execute("BEGIN IMMEDIATE")
        before = con.total_changes
        con.execute("DELETE FROM tdx_avg_price WHERE date > ?", (date_iso,))
        con.commit()
        return con.total_changes - before
    finally:
        con.close()


def _bad_quote(r) -> bool:
    try:
        o, h, l, c = r
        if any(x is None or float(x) <= 0 for x in (o, h, l, c)):
            return True
        return float(h) < max(float(o), float(c)) - 1e-6 or \
            float(l) > min(float(o), float(c)) + 1e-6
    except Exception:
        return True


def _existing_quotes() -> dict:
    out = {}
    try:
        con = T._ro(OUT_DB)
        try:
            for d, o, h, l, c, src in con.execute(
                    "SELECT date,open,high,low,close,src FROM tdx_avg_price"):
                out[str(d)] = (o, h, l, c, src)
        finally:
            con.close()
    except Exception:
        return {}
    return out


def update(days: int = DEFAULT_DAYS, fallback: bool = True) -> dict:
    """一键更新：eltdx 7709 → 实时/收盘覆盖 → 写库；失败回退终端 .day。"""
    t0 = time.time()
    now = datetime.now()
    warning = ""
    try:
        got = fetch(days)
        rows = got["rows"]
        last = rows[-1]
        today = now.strftime("%Y-%m-%d")
        live = _is_live(now)
        snap = got.get("snapshot")
        snap_info = {}
        if live and last["date"] == today:
            snap_info = _apply_snapshot(rows, snap)
        elif live:
            # 服务端日线还没含今日 → 用实时快照补一根今日 bar（非盘中不补，避免占位 bar）
            row = _snapshot_row(snap, today)
            if row is not None:
                rows.append(row)
                last = row
                snap_info = {"snapshot_at": got["fetched_at"]}
        if not live:
            # ★收盘模式：只写最近已收盘日及之前；并清掉历史遗留的“当日占位 bar”
            last_closed = _last_closed(now)
            if not last_closed:
                raise RuntimeError("交易日历读不到『最近已收盘交易日』")
            rows = [r for r in rows if r["date"] <= last_closed]
            if not rows:
                raise RuntimeError(f"7709 没有 <= {last_closed} 的日线")
            last = rows[-1]
            _prune_after(last_closed)
        if not snap_info.get("snapshot_at"):
            snap_info["snapshot_at"] = got["fetched_at"]
        mode = "realtime" if live else "close"
        # ★只补缺口/坏值：历史好行不覆盖；live 只覆盖今日；收盘只覆盖今日的 live 行
        old = _existing_quotes()
        keep = []
        for r in rows:
            ex = old.get(r["date"])
            if ex is None or _bad_quote(ex[:4]):
                keep.append(r)
            elif r["date"] == today and (live or str(ex[4] or "").endswith("live")):
                keep.append(r)
        up = _upsert(keep, {
            "tdx_last_mode": mode,
            "tdx_last_date": last["date"],
            "tdx_last_close": round(float(last["close"]), 4),
            "tdx_last_snapshot": snap_info.get("snapshot_at", ""),
            "tdx_live_source": "eltdx-7709",
        }, src=("eltdx-7709-live" if live else "eltdx-7709"))
        return {
            "ok": True, "mode": mode, "date": last["date"],
            "close": round(float(last["close"]), 4),
            "open": round(float(last["open"]), 4) if last.get("open") is not None else None,
            "high": round(float(last["high"]), 4) if last.get("high") is not None else None,
            "low": round(float(last["low"]), 4) if last.get("low") is not None else None,
            "rows_added": up["rows_added"], "db_rows": up["db_rows"],
            "range_end": up["range_end"], "source": "eltdx-7709",
            "snapshot_at": snap_info.get("snapshot_at", ""),
            "fetched_at": got["fetched_at"], "warning": warning,
            "elapsed": round(time.time() - t0, 2),
            "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
    except Exception as e:  # noqa: BLE001
        err = str(e)[:200]
        if not fallback:
            return {"ok": False, "error": err, "source": "eltdx-7709",
                    "elapsed": round(time.time() - t0, 2)}
        # 回退：解析终端本地 .day（终端已下载时仍能补）
        try:
            found = T.candidates()
            if not found:
                raise RuntimeError(f"通达信 7709 失败（{err}）；本地也没有 .day 候选文件")
            target = found[0][0]
            res = T.ingest(Path(target))
            if not res.get("ok"):
                raise RuntimeError(f"通达信 7709 失败（{err}）；本地 .day 入库失败：{res.get('error')}")
            return {
                "ok": True, "mode": "file", "date": res["range_end"],
                "close": round(float(res["close_last"]), 4),
                "rows_added": 0,
                "db_rows": res.get("db_rows"), "range_end": res.get("range_end"),
                "source": "tdx-file", "warning": f"7709 不可用，已回退终端 .day：{err}",
                "elapsed": round(time.time() - t0, 2),
                "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            }
        except Exception as e2:  # noqa: BLE001
            return {"ok": False, "error": str(e2)[:300],
                    "elapsed": round(time.time() - t0, 2)}


def status() -> dict:
    st = T.load_status()
    return {"ok": True, "available": st.get("available"), "rows": st.get("rows"),
            "range_start": st.get("range_start"), "range_end": st.get("range_end"),
            "last_update": st.get("meta", {}).get("tdx_last_update"),
            "last_mode": st.get("meta", {}).get("tdx_last_mode"),
            "last_date": st.get("meta", {}).get("tdx_last_date"),
            "last_close": st.get("meta", {}).get("tdx_last_close")}


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="一键更新 880003（通达信 7709 实时/收盘）")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS, help="拉取最近 N 根日线（默认 60）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--no-fallback", action="store_true", help="7709 失败时不回退终端 .day")
    ap.add_argument("--status", action="store_true", help="只看库内最新，不更新")
    args = ap.parse_args()
    if args.status:
        r = status()
    else:
        r = update(days=max(5, int(args.days)), fallback=not args.no_fallback)
    if args.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        if not r.get("ok"):
            print(f"[880003] 更新失败：{r.get('error')}")
        else:
            mode = {"realtime": "盘中实时", "close": "收盘", "file": "本地文件"}.get(r.get("mode"), r.get("mode"))
            print(f"[880003] 已更新：{r.get('date')} 收 {r.get('close')} 元"
                  f"（{mode}，{r.get('source')}）｜库内 {r.get('db_rows')} 行"
                  f"｜新增 {r.get('rows_added')} 行｜{r.get('elapsed')}s"
                  + (f"｜⚠ {r['warning']}" if r.get("warning") else ""))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
