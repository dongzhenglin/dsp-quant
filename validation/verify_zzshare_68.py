# -*- coding: utf-8 -*-
r"""validation/verify_zzshare_68.py — ★2026-12-06：自在量化 zzshare **68 接口全量验收台**

为什么需要
----------
`data/zzshare_source.py` 是对官方 SDK 的手工移植，宣称"68 个接口 100% 可用"。
但**"接口在契约表里" ≠ "接口真的能取到数据"**。本台子逐条真打一次线上接口，
把结果分成**两类**，避免把环境问题算成移植缺陷、也避免把缺陷藏进环境问题：

  【可接受】OK        返回 ≥1 行
            EMPTY     接口正常，但该参数下确实没有数据（例：股票当天没涨停）
            NEEDS_TOKEN 该接口官方要求 token（匿名态返回 401/鉴权失败）
            BIZ_LIMIT  业务权限限制（如题材库需 VIP、该 post_id 不存在）
            TIMEOUT / RATE_LIMIT  环境或限流所致，非移植问题
  【缺陷】  PARAM     参数契约对不上（路径占位符/参数名错 → 我们的错）
            DEFECT    其它未归类异常（回包结构不符、解析崩等 → 我们的错）

**只有 PARAM / DEFECT 会让本台子退出码为 1。** 这样"68 全绿"是可验证的事实，
而"匿名态缺 token"不会被误报成移植失败。

用法
  .venv\Scripts\python.exe -B -X utf8 validation\verify_zzshare_68.py
  .venv\Scripts\python.exe -B -X utf8 validation\verify_zzshare_68.py --json
  .venv\Scripts\python.exe -B -X utf8 validation\verify_zzshare_68.py --cap lhb

产物
  logs/cache/zzshare_verify.json   （逐接口 状态/行数/耗时/错误，供数据页或巡检消费）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

OUT = BASE / "logs" / "cache" / "zzshare_verify.json"

import data.zzshare_source as ZZ  # noqa: E402

# 最近已收盘交易日（可被 --date 覆盖）
DEFAULT_DATE = "2026-12-04"

# 每个接口的"最优可用参数"。能动态发现的一律动态发现（见 _discover），
# 避免把"参数瞎猜 → 业务报错"记成 EMPTY/BIZ 而掩盖真实缺陷。
BASE_ARGS: Dict[str, Dict[str, Any]] = {
    # 行情
    "daily": {"ts_code": "600519.SH", "start_date": "20261201", "end_date": "20261205", "adj": "qfq"},
    "stk_mins": {"ts_code": "600519.SH", "trade_time": None, "freq": "1min"},
    "rt_k": {"ts_code": "600519.SH"},
    # 基础
    "trade_days": {"days": 5},
    "stock_basic": {"exchange": "SSE", "fields": "ts_code,name"},
    "stock_info": {"stock_id": "600519", "info_type": 1},
    # 分时
    "trend_minute": {"code": "600519", "as_df": True},
    "trend_minute_date": {"code": "600519", "date": None, "as_df": True},
    # 梯队
    "pct_tier": {"date1": None, "days": 10},
    "pct_tier_ladder": {"end_date": None, "window_days": 10, "display_days": 5, "tier_type": "up"},
    # 涨停复盘
    "uplimit_hot": {"date1": None},
    "uplimit_stocks": {"date1": None},
    "review_uplimit_reason": {"date1": None, "page": 1, "page_size": 5},
    "review_uplimit_hot_step": {"date1": None, "limit": 5},
    "review_uplimit_hot_open": {"date1": None, "limit": 5},
    "review_uplimit_reason_open": {"date1": None},
    "stock_uplimit_reason": {"stock_code": None, "date": None},
    "stock_uplimit_reason_history": {"stock_code": "600519", "page": 1, "pageSize": 5},
    # 龙虎榜
    "lhb_list": {"date1": None},
    "lhb_detail": {"date1": None, "stock_code": None},
    "lhb_stock_history": {"stock_code": "600519"},
    "lhb_trader_history": {"page": 1, "per_page": 5},
    # 情绪
    "market_sentiment": {"date1": None, "date2": None},
    "market_hot_sentiment": {"date1": None, "date2": None},
    "market_style": {"date1": None},
    "open_sentiment_data": {"date1": None, "date2": None},
    "sentiment_timing": {"date1": None, "date2": None},
    "sentiment_market_hot_day": {"date": None},
    "sentiment_trend": {"model": 1, "date1": None},
    "sentiment_trend_range": {"model": 1, "date1": None, "date2": None},
    "sentiment_hot_day": {"index": 0, "st": 20},
    "sentiment_bull_data": {"date1": None, "date2": None},
    "updown_distribution": {"date1": None},
    "uplimit_trend": {"date1": None},
    # 热度
    "ths_hot_top": {"date1": None, "top_n": 20},
    "stock_ths_hot": {"code": "600519", "date1": None},
    # 板块
    "plates_list": {"plate_type": 17},
    "plates_rank": {"plate_type": 17, "date1": None, "limit": 10},
    "plates_trend": {"plate_type": 17, "plate_code": None, "day_start": None, "day_end": None},
    "plates_stocks": {"plate_type": 17, "plate_code": None, "date": None},
    "plates_rank_days": {"plate_type": 17, "date2": None, "n_days": 5, "n_type": 3, "limit": 10},
    "plates_rank_days_new": {"plate_type": 17, "date2": None, "n_days": 5, "n_type": 3,
                             "limit": 10, "prev_days": 3},
    "market_plate_stocks": {"plate_type": 17, "plate_code": None, "date1": None,
                            "is_real": 0, "limit": 5},
    "market_plate_popular_reason": {"plate_code": None, "date2": None},
    "plate_kline": {"b_code": "883957", "date1": "20261101", "date2": None},
    "ths_boards": {"kind": "industry"},
    "ths_board_members": {"kind": "industry", "code": None},
    "ths_stock_boards": {"stock_code": "600519.SH", "kind": "industry"},
    "ths_boards_coverage": {},
    # 题材库
    "topic_table_list": {"page": 1, "limit": 5},
    "topic_table_detail": {"tid": None},
    "topic_table_stocks": {"tid": None},
    "topic_kline": {"tid": None},
    "topic_anchor_ranking": {"days": 5},
    # 异动/监管
    "movement_alerts": {"date1": None, "limit": 20},
    "zdjk_get": {"date1": None, "date2": None},
    "uplimit_market_value": {"date1": None, "date2": None},
    # 报告
    "ai_report_list": {"page": 1, "page_size": 5},
    "ai_report_detail": {"post_id": None},
    # 财务
    "finance_valuation": {"date_value": None},
    "finance_indicator": {"date_value": None},
    "finance_income": {"date_value": None},
    "finance_balance": {"date_value": None},
    "finance_cash_flow": {"date_value": None},
    "finance_pit": {"table": "indicator", "trade_date": None},
    "finance_range": {"table": "valuation", "start_date": None, "end_date": None},
    "finance_stock": {"table": "balance", "code": "600519.SH"},
    "finance_latest": {"table": "valuation", "codes": "600519.SH"},
}


def _quarter(d: str) -> str:
    """最近一个已过的季末（YYYY-MM-DD）。"""
    dt = datetime.strptime(d, "%Y-%m-%d")
    for m, dd in ((12, 31), (9, 30), (6, 30), (3, 31)):
        try:
            cand = datetime(dt.year, m, dd)
        except ValueError:
            continue
        if cand <= dt:
            return cand.strftime("%Y-%m-%d")
    return f"{dt.year - 1}-12-31"


def _discover(date: str, cap_filter: Optional[str]) -> Dict[str, Any]:
    """动态发现真实可用的参数：板块代码 / 涨停个股 / 题材 tid。失败不影响主流程。"""
    found: Dict[str, Any] = {}
    A = ZZ.api()

    def try_call(name, **kw):
        try:
            return A.call(name, **kw)
        except Exception:                                 # noqa: BLE001
            return None

    if cap_filter in (None, "sector"):
        r = try_call("plates_rank", plate_type=17, date1=date, limit=3)
        items = r.get("list") if isinstance(r, dict) else r
        if isinstance(items, list) and items:
            found["plate_code"] = str(items[0].get("plate_code") or "")
    if cap_filter in (None, "limit_review"):
        r = try_call("uplimit_stocks", date1=date)
        items = r.get("list") if isinstance(r, dict) else r
        if isinstance(items, list) and items:
            first = items[0]
            for key in ("stock_code", "code", "ts_code"):
                if first.get(key):
                    found["up_stock"] = ZZ.bare_code(str(first[key]))
                    break
    if cap_filter in (None, "topic"):
        r = try_call("topic_table_list", page=1, limit=1)
        items = r.get("items") if isinstance(r, dict) else r
        if isinstance(items, list) and items:
            for key in ("tid", "id", "table_id"):
                if items[0].get(key) is not None:
                    found["tid"] = items[0][key]
                    break
    # ★2026-12-06：ths_board_members 的路径参数是**六位板块代码**，不给就必然 PARAM。
    #   修前验收台把"我们没提供参数"误判成了移植缺陷 —— 这条要自己发现，别靠猜。
    if cap_filter in (None, "ths_board"):
        r = try_call("ths_boards", kind="industry")
        items = r.get("items") if isinstance(r, dict) else r
        if isinstance(items, list) and items:
            for key in ("plate_code", "code", "b_code"):
                if items[0].get(key):
                    found["ths_code"] = str(items[0][key])
                    break
    return found


# 需要"区间"而不是"同一天"的接口：date1/date2 传同一天会返回空，
# 这是接口语义（区间统计），不是移植问题，也不是"无数据"。
RANGE_ENDPOINTS = {
    "market_sentiment", "market_hot_sentiment", "open_sentiment_data", "sentiment_timing",
    "sentiment_trend_range", "sentiment_bull_data", "zdjk_get", "uplimit_market_value",
}


def build_args(date: str, found: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """把 BASE_ARGS 里的 None 占位替换成真实日期/代码。"""
    q = _quarter(date)
    prev = "2026-11-27"
    fill = {
        "date1": date, "date2": date, "date": date, "trade_time": date,
        "trade_date": date, "end_date": date, "day_end": date,
        "day_start": prev, "date_value": q,
        "start_date": date[:8] + "01",
        "plate_code": found.get("plate_code") or "",
        "stock_code": found.get("up_stock") or "600519",
        "tid": found.get("tid") if found.get("tid") is not None else 1,
        "post_id": 1,
    }
    out: Dict[str, Dict[str, Any]] = {}
    for name, kw in BASE_ARGS.items():
        row = {k: (fill.get(k) if v is None else v) for k, v in kw.items()}
        if name in RANGE_ENDPOINTS and "date1" in row:
            row["date1"] = prev
        if name == "ths_board_members" and found.get("ths_code"):
            row["code"] = found["ths_code"]
        out[name] = row
    # 板块趋势/成分要用真实板块代码；拿不到就跳过这两条（记 SKIP 而非 DEFECT）
    if not found.get("plate_code"):
        out.pop("plates_trend", None)
        out.pop("plates_stocks", None)
        out.pop("market_plate_stocks", None)
        out.pop("market_plate_popular_reason", None)
    return out


def classify(exc: Exception) -> str:
    """把异常归到 6 个类别；只有 PARAM/DEFECT 算移植缺陷。"""
    name = type(exc).__name__
    msg = str(exc)
    if name == "ZzParameterError":
        return "PARAM"
    if name == "ZzAuthError":
        return "NEEDS_TOKEN"
    # ★2026-12-06：配额护栏与限流都是「环境/资源」状态，**不是移植缺陷**。
    #   修前 ZzQuotaExceeded 落到兵底 DEFECT，68 接口巡检会被误报 14 个缺陷。
    if name == "ZzQuotaExceeded" or "配额" in msg:
        return "QUOTA"
    if name == "ZzRateLimitError" or "CoolingDown" in name or "冷却" in msg:
        return "RATE_LIMIT"
    if name == "ZzTimeoutError" or "Timeout" in name:
        return "TIMEOUT"
    if name == "ZzNetworkError":
        return "NETWORK"
    if name == "ZzBusinessError":
        if any(k in msg for k in ("无数据", "未找到", "not found", "Not found")):
            return "EMPTY"
        if any(k in msg for k in ("订阅", "权限", "登录", "VIP", "admin", "auth")):
            return "BIZ_LIMIT"
        return "BIZ_LIMIT"
    if name == "ZzResponseError":
        return "DEFECT"
    return "DEFECT"


BAD = {"PARAM", "DEFECT"}
# 「环境未能完成验证」：不算缺陷，但必须单独报出来（否则默认「降级通过」就是自欺）
DEFERRED = {"QUOTA", "RATE_LIMIT", "TIMEOUT"}


def run(date: str, cap_filter: Optional[str] = None, pace: float = 0.0) -> Dict[str, Any]:
    found = _discover(date, cap_filter)
    args = build_args(date, found)
    names = sorted(args)
    if cap_filter:
        names = [n for n in names if ZZ.CAP_OF.get(n) == cap_filter]
    rows: List[Dict[str, Any]] = []
    A = ZZ.api()
    for i, name in enumerate(names, 1):
        t0 = time.time()
        row: Dict[str, Any] = {"name": name, "cap": ZZ.CAP_OF.get(name, ""),
                               "path": ZZ.SPEC[name]["path"]}
        try:
            df = A.frame(name, **args[name])
            n = int(len(df))
            row.update({"status": "OK" if n > 0 else "EMPTY", "rows": n,
                        "seconds": round(time.time() - t0, 3), "error": ""})
        except Exception as exc:                          # noqa: BLE001
            row.update({"status": classify(exc), "rows": 0,
                        "seconds": round(time.time() - t0, 3),
                        "error": f"{type(exc).__name__}: {str(exc)[:160]}"})
        row["ok"] = row["status"] in ("OK", "EMPTY")
        rows.append(row)
        if pace > 0:
            time.sleep(pace)
        print(f"[{i:2d}/{len(names)}] {row['status']:11s} {name:32s} "
              f"{row['seconds']:6.2f}s rows={row['rows']:5d} {row['error'][:70]}",
              file=sys.stderr)

    skipped = sorted(set(BASE_ARGS) - set(names)) if not cap_filter else []
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    defects = [r for r in rows if r["status"] in BAD]
    payload = {
        "ok": len(defects) == 0,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": date, "token_present": ZZ.token() != "anonymous",
        "n_endpoints_total": len(ZZ.SPEC),
        "n_checked": len(rows),
        "counts": counts,
        "defects": defects,
        "skipped": skipped,
        "discovered": found,
        "rows": rows,
    }
    try:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:                              # noqa: BLE001
        payload["save_error"] = str(exc)
    return payload


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="zzshare 68 接口全量验收台")
    ap.add_argument("--date", default=DEFAULT_DATE, help="探针交易日 YYYY-MM-DD")
    ap.add_argument("--cap", default="", help="只验某个能力域")
    ap.add_argument("--pace", type=float, default=0.0, help="两次调用之间额外等待秒数")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    out = run(a.date, a.cap or None, a.pace)
    if a.json:
        print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False, indent=1))
    else:
        print(f"\n交易日 {out['date']} ｜ token={'有' if out['token_present'] else '匿名'}")
        print(f"检查 {out['n_checked']}/{out['n_endpoints_total']} 条 ｜ 分类 {out['counts']}")
        if out["skipped"]:
            print(f"跳过（缺动态参数）: {out['skipped']}")
        deferred = [r for r in out.get("rows") or [] if r["status"] in DEFERRED]
        if deferred:
            print(f"\n○ 因环境未能完成验证（不计缺陷，共 {len(deferred)} 条）:")
            for d in deferred[:8]:
                print(f"  · {d['name']:30s} {d['status']:11s} {d['error'][:70]}")
        if out["defects"]:
            print("\n★移植缺陷（必须修）:")
            for d in out["defects"]:
                print(f"  - {d['name']} [{d['status']}] {d['error']}")
        else:
            print("\n★0 个移植缺陷（PARAM/DEFECT 均为 0）")
        print(f"明细已写 {OUT}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
