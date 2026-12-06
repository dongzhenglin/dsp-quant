# -*- coding: utf-8 -*-
"""data/sector_research.py — 板块研究台（相对独立模块 · 2026-08-14 v2 重构）

用户需求（v2 重定向）：「我主观框定一个板块，机器帮我择时 + 选板块内强因子」。
替代 v1 的"事件标签+贝叶斯"。

能力：
  1. list_sectors()：证监会 83 大类列表
  2. sector_timing(sector)：板块等权指数 60日动量 + MA20/60 → 可进/观望/回避
  3. sector_strong_factors(sector)：七大机会类型在该板块内的历史胜率排名
     （未来接入：散户因子，因子池正在研究）

强因子口径 = 主系统 7 大机会类型（reversal/value/breakout/revalue/event/quality_gap/pv_consensus）
  → 在选定板块内的历史 20 日跑赢 HS300 胜率。

数据：daily_close.parquet（缓存）+ stock_basic.db（行业）+ finance.db + hist_mv.db
"""
import json
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
from data.finance_units import normalize_finance_frame  # noqa: E402  财务指标口径归一（唯一真源，见其模块 docstring）
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

CACHE = CACHE_DIR   # ★2026-09-17 路径锚定：原为 Path("data/cache")（依赖 CWD）
# ★2026-09-14 板块池兜底：本机 stock_basic.industry 全为空 → 板块列表恒为 []
#   → 下拉无内容、「确定」永久 disabled。改为可回退申万行业池（真实成分股）。
SECTOR_POOL = BASE / "data" / "cache" / "sector_pool.json"
DAILY_PIVOT = BASE / "output" / "daily_close.parquet"
HS300_PARQUET = BASE / "output" / "hs300_monthly.parquet"
HORIZON = 20
MIN_N = 30

# 七大机会类型（与 factors/opportunities/registry.py 一致）
OTYPES = {
    "value": "低估值",
    "reversal": "反转",
    "breakout": "突破",
    "revalue": "价值重估",
    "quality_gap": "质量折价",
    "pv_consensus": "量价共识",
    "event": "事件驱动",
}

# 七大机会类型全市场 17 年回测 6月胜率/均收益（from registry evidence）
OTYPE_WINRATE = {
    "value": {"name": "低估值", "winrate": 62.5, "excess": 11.6},
    "quality_gap": {"name": "质量折价", "winrate": 70.4, "excess": 14.6},
    "revalue": {"name": "价值重估", "winrate": 53.6, "excess": 8.7},
    "reversal": {"name": "反转", "winrate": 39.0, "excess": -1.8, "neg": True},
    "breakout": {"name": "突破", "winrate": 45.5, "excess": 5.4},
    "pv_consensus": {"name": "量价共识", "winrate": 53.3, "excess": 4.3},
    "event": {"name": "事件驱动", "winrate": 51.5, "excess": 8.3},
}

SECTOR_MAP = {
    "A": "农林牧渔", "B": "采矿业", "C": "制造业", "D": "公用事业", "E": "建筑业",
    "F": "商贸零售", "G": "交通运输", "H": "住宿餐饮", "I": "信息技术", "J": "金融",
    "K": "房地产", "L": "商务服务", "M": "科研服务", "N": "环保水利", "O": "居民服务",
    "P": "教育", "Q": "卫生", "R": "文化传媒", "S": "综合",
}


# ★2026-09-17 只读连接统一 + 缺口显式声明（原 8 处只读查询用了**读写**连接：
#   stock_basic.db ×6 / gdhs_full.db ×2。缺库时读写连接**不报错**，反而在 CACHE 里
#   静默创建一个 0 字节空库文件（污染数据目录），随后才在查询时报 "no such table"。
#   现统一走 _ro_con()：先判存在 → 缺失即抛 MissingDB（由调用方走既有降级并登记缺口）；
#   存在的库一律 `mode=ro&immutable=1` 打开（Windows 路径 .as_posix()，与同文件既有 6 处一致）。
# ★2026-09-25 补齐同族「硬依赖」6 处（finance/hist_mv/finance_ts/bars）：它们缺库时**不该降级**
#   （缺了就得出错误结论），故走 _hard_con()——同样先判存在、同一条只读 URI，但只把
#   「缺库」这一种情况显式点名（stderr 一次 + 异常文案带库名/路径），异常照旧上抛。
_MISSING_DBS: dict = {}          # db 名 → {"why": 缺库原因, "hints": [降级后果...]}


class MissingDB(RuntimeError):
    """只读目标库缺失（绝不在数据目录里创建 0 字节空库）。"""


def _note_gap(db: str, why: str, hint: str = "") -> None:
    """登记数据缺口（同一库同一降级后果只记/打一次）——供 sector_source() 显式下发前端。

    hint = 该缺库导致的**能力降级**（如"名称/ST 过滤降级"），会累积进缺口说明；
    同一库后续发现的新降级后果会追加并再提示一次（同一条不重复打印）。
    """
    rec = _MISSING_DBS.get(db)
    if rec is None:
        rec = {"why": str(why)[:120], "hints": []}
        _MISSING_DBS[db] = rec
        new_info = True                             # 首次发现该库缺失 → 提示一次
    else:
        new_info = False
    if hint and hint not in rec["hints"]:
        rec["hints"].append(hint)
        new_info = True                             # 新发现的降级后果 → 再提示一次
    if not new_info:
        return                                      # 无新信息 → 不重复打印
    detail = rec["why"] + (f"；{'；'.join(rec['hints'])}" if rec["hints"] else "")
    print(f"[sector_research][WARN] 数据缺口：{db} 不可用（{detail}）→ 相关能力降级",
          file=sys.stderr, flush=True)


def data_gaps() -> list:
    """当前已登记的缺口 [{db, why, hints}, ...]（供接口/巡检如实披露，不隐藏降级）。"""
    return [{"db": k, "why": v["why"], "hints": list(v["hints"])}
            for k, v in sorted(_MISSING_DBS.items())]


def _gap_note(base: str = "") -> str:
    """把已登记缺口（含降级后果）追加到状态说明里；无缺口时**原样返回**（正常环境输出不变）。"""
    g = data_gaps()
    if not g:
        return base
    extra = "数据缺口（已降级）：" + "；".join(
        f"{x['db']} 缺失" + (f"（{'；'.join(x['hints'])}）" if x["hints"] else "") for x in g)
    return (f"{base} {extra}".strip() if base else extra)


def _ro_con(name: str) -> sqlite3.Connection:
    """统一只读连接（缺库抛 MissingDB，不建空库）。"""
    p = CACHE / name
    if not p.exists():
        _note_gap(name, f"{p} 不存在")
        raise MissingDB(f"{name} 缺失")
    return connect_ro(p.as_posix())


_HARD_GAPS: set = set()          # 硬依赖缺库提示去重（避免每个请求都刷 stderr）


def _hard_con(name: str) -> sqlite3.Connection:
    """★2026-09-25 硬依赖库（finance / hist_mv / finance_ts / bars）的只读连接。

    与 _ro_con 同一套口径：**先判存在**（不建 0 字节空库）+ 存在的库一律
    `mode=ro&immutable=1` / `.as_posix()` 打开（原 6 处用 `CACHE / 'x.db'` 直接插值出
    反斜杠路径，与本文件既有只读写法不一致）。

    唯一差别：这些库是估值/ROE/换手的**硬依赖**，缺了就算不出正确结论，故调用方
    **不降级**（不登记进 data_gaps 的「已降级」清单、异常照旧上抛 → 接口 500）。
    但仍把「缺库」显式点名：stderr 打一次缺口 WARN（按库去重），异常文案带库名+路径
    ——原写法只报裸 `unable to open database file`，看不出缺的是哪个库。
    """
    p = CACHE / name
    if not p.exists():
        if name not in _HARD_GAPS:
            _HARD_GAPS.add(name)
            print(f"[sector_research][WARN] 数据缺口：{name} 不可用（{p} 不存在）→ 硬依赖，"
                  f"相关接口直接失败（不降级，避免产出错误结论）", file=sys.stderr, flush=True)
        raise MissingDB(f"{name} 缺失（{p}）")
    return connect_ro(p.as_posix())


# ★2026-09-25 成交额口径修复（原 `source='tushare'` 过滤已失效：现网 daily_bar **无 tushare 行**
#   → 命中 0 行，sector_retail 换手率与 sector_crowd 成交额占比由此长期静默失效）。
#   实测（本机 bars.db，adjust='qfq'）：
#     tencent    33,299 行，覆盖最新交易日 2026-09-14~09-24（每日 ~5,551 只）
#     akshare    16,304,498 行，覆盖至 2026-09-11（每日 ~5,549 只）
#     baidu-qfq  455,026 行，覆盖至 2026-09-11（每日仅 1 只，兜底）
#     baostock   596,009 行，最晚 2026-06-08（更早窗口兜底）
#     quant_data 21,351,708 行**全部不是 qfq**（hfq 10,675,854 + none 10,675,854）→ qfq 口径下不存在
#
#   ★白名单准入标准：**该源 qfq 行的 amount 单位经实测为「元」（= 可用于换手率/成交额口径）**。
#   实测 amount/(close×volume)（**本文件实际使用的 20/60 日窗口内**，2026-06-30~09-24）：
#     tencent 1.0006(n=33,299) ｜ akshare 1.0023(n=298,680) ｜ baidu-qfq 1.0078(n=95) ｜ baostock 该窗口内 0 行
#   ⇒ 四源在窗口内均为「元、volume=股」，故全部入白名单（baostock 保留为更早窗口的兜底）。
#   ★为单位漂移留下的告警：这些源的比值**随年代漂移**——akshare 2000-2009=4.16 / 2010-2017=2.31 /
#   2018-2022=1.30 / 2023+=1.08；baostock 2.66/2.01/1.02/1.03（=早期 volume 或以手计/口径未归一）。
#   本文件只查**最近 20/60 个交易日**（比值 ≈1.00~1.01），故当前无污染；**若将来把窗口拉长到更早
#   年代，必须先重新定标单位，否则成交额/换手率会被放大约 1~4 倍**。
#
#   ★为何"白名单"就够（不需要按日挑单一源）：daily_bar 的 PK 是 (code,date,adjust)，实测
#   `GROUP BY code,date,adjust HAVING COUNT(*)>1` = **0 组** ⇒ 同一 (code,date) 不可能有多源行，
#   `source IN (白名单)` 已天然零重复。曾尝试的"按日选单一权威源 + JOIN pick"会额外丢掉
#   「非当权源在该日覆盖的 code」（实测 20 日窗口丢 14 条 = 0.0126%）→ 白名单形式**零丢失且更简单**。
AMOUNT_SOURCE_PRIORITY = ("tencent", "akshare", "baidu-qfq", "baostock")
_AMOUNT_SRC_SQL = ",".join("'%s'" % _s for _s in AMOUNT_SOURCE_PRIORITY)   # 白名单 SQL 片段（常量，非外部输入）
_AMOUNT_MAX_WINDOW = 60          # 本文件最长成交额窗口（sector_crowd 60 日）→ 一次扫描覆盖所有 ≤60 日窗口
_AMOUNT_WINDOW_CACHE: dict = {}  # (scan_dmin, scan_dmax, bars.db mtime) → {有可用成交额的交易日}
_AMOUNT_GAP_WARNED: set = set()


def _amount_days_covered(con, calendar, dates):
    """窗口内**有可用成交额**（白名单源 + `amount>0`）的交易日集合；缺日打一次 stderr 缺口告警。

    ★为何还要扫一次库：bars.db 无 date 索引，按日聚合需整表扫（实测 ~8s）。故一次扫描覆盖
    max(len(dates), _AMOUNT_MAX_WINDOW) 个交易日，并按 bars.db mtime 做进程级缓存——
    同一请求里 sector_retail(20 日) 与 sector_crowd(60 日) 只扫一次库；落库后 mtime 变即失效。
    （并发下最坏重复扫一次，结果不会错。）
    缺日不静默：某交易日无任何白名单源成交额时，按 (扫描窗口, 缺日集合) 去重提示一次。
    """
    scan = calendar[-max(len(dates), _AMOUNT_MAX_WINDOW):]
    dmin, dmax = scan[0], scan[-1]
    _db = CACHE / "bars.db"
    key = (dmin, dmax, _db.stat().st_mtime if _db.exists() else 0.0)
    cov = _AMOUNT_WINDOW_CACHE.get(key)
    if cov is None:
        cov = {r[0] for r in con.execute(
            "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' AND amount>0 "
            f"AND source IN ({_AMOUNT_SRC_SQL}) AND date>=? AND date<=?",
            (dmin, dmax)).fetchall()}
        _AMOUNT_WINDOW_CACHE.clear()               # 只留最新一次扫描（≤60 项，防无界增长）
        _AMOUNT_WINDOW_CACHE[key] = cov
    covered = [d for d in dates if d in cov]
    missing = [d for d in dates if d not in cov]
    if missing:
        _k = (dmin, dmax, tuple(missing))
        if _k not in _AMOUNT_GAP_WARNED:
            _AMOUNT_GAP_WARNED.add(_k)
            print(f"[sector_research][WARN] 成交额缺口：{dates[0]}~{dates[-1]} 内 {len(missing)} 个交易日"
                  f"无可用成交额源（{missing[:5]}{'…' if len(missing) > 5 else ''}）"
                  f"→ 相关均值/占比按 {len(covered)}/{len(dates)} 日计算（不补零、不静默）",
                  file=sys.stderr, flush=True)
    return set(covered)


_RO_ERRORS = (MissingDB, sqlite3.OperationalError)


def _to_bar_code(c):
    c = str(c).strip()[:6]
    if c[:1] in ("6", "9"):
        return c + ".SH"
    if c[:1] in ("4", "8"):
        return c + ".BJ"
    return c + ".SZ"


def _load_pool() -> dict:
    """申万行业池（scripts/build_sector_pool.py 产物）；不可用返回 {}。"""
    try:
        d = json.loads(SECTOR_POOL.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _csrc_count() -> int:
    """stock_basic.industry 非空行数（0 = 证监会行业未接入）。"""
    try:
        con = _ro_con("stock_basic.db")
        try:
            return int(con.execute(
                "SELECT COUNT(*) FROM stock_basic WHERE industry!=''").fetchone()[0] or 0)
        finally:
            con.close()
    except _RO_ERRORS as e:          # 缺库/缺表 → 既有降级（0 = 未接入）+ 显式登记缺口
        _note_gap("stock_basic.db", str(e)[:120], "板块源回退申万池")
        return 0
    except Exception:
        return 0


def _load_sector_detail():
    """code(带后缀) -> (板块代码, 板块名称)。

    数据源优先级：
       stock_basic.industry  证监会行业（形如 "C39计算机、通信和其他电子设备制造业"）；
       data/cache/sector_pool.json  申万行业池（scripts/build_sector_pool.py 产物）。
    两者都不可用时返回 {}  调用方据此给出「可执行提示」，而不是静默空列表 + 死按钮。
    """
    m = {}
    try:
        con = _ro_con("stock_basic.db")
        try:
            rows = con.execute("SELECT code, industry FROM stock_basic WHERE industry!=''").fetchall()
        finally:
            con.close()
        for code, ind in rows:
            c = str(code).strip()
            if len(c) >= 6 and ind:
                m[c] = (str(ind)[:3], str(ind)[3:])
    except _RO_ERRORS as e:          # 缺库/缺表 → 登记缺口，继续走下方申万池兜底
        _note_gap("stock_basic.db", str(e)[:120], "证监会行业不可用")
    except Exception:
        pass
    if m:
        return m
    # (2) 申万行业池兜底
    for s in (_load_pool().get("sectors") or []):
        if not isinstance(s, dict):
            continue
        sc = str(s.get("code") or "").strip()
        nm = str(s.get("name") or "").strip()
        if not sc:
            continue
        for mem in (s.get("members") or []):
            c6 = str(mem).split(".")[0].strip()
            if len(c6) == 6 and c6.isdigit():
                m[_to_bar_code(c6)] = (sc, nm)
    return m


def sector_source() -> dict:
    """板块数据源状态（供 /api/sector_research/sectors 下发，前端据此标注与提示）。

    ★2026-09-17：已登记的数据缺口（如 stock_basic.db / gdhs_full.db 缺失）会追加到 note，
      缺口不会被静默吞掉；无缺口时 note 原样返回（正常环境输出逐字节不变）。
    """
    pool = _load_pool()
    if _csrc_count():
        try:
            n_sec = len(list_sectors())
        except Exception:
            n_sec = 0
        return {"source": "csrc", "label": "证监会行业分类", "n": n_sec, "asof": "",
                "note": _gap_note("")}
    if pool.get("sectors"):
        return {"source": "sw", "label": pool.get("label") or "申万行业",
                "n": len(pool.get("sectors") or []),
                "asof": pool.get("asof") or "", "note": _gap_note(pool.get("note") or "")}
    return {"source": "none", "label": "", "n": 0, "asof": "",
            "note": _gap_note(
                "板块源为空：stock_basic.industry（证监会行业）未接入，且没有本地申万行业池。"
                "运行 `.venv\\Scripts\\python.exe scripts\\build_sector_pool.py` 生成后本面板自动出榜。")}


def list_sectors():
    """83 大类列表 [{code, name, n}]"""
    m = _load_sector_detail()
    from collections import Counter
    cnt = Counter(v[0] for v in m.values())
    name = {v[0]: v[1] for v in m.values()}
    out = [{"code": k, "name": name.get(k, k), "n": cnt[k]}
           for k in sorted(cnt)]
    return out


def _daily():
    return pd.read_parquet(DAILY_PIVOT)


def _sector_index(daily, sector):
    """板块等权净值（板块内股票的日均收益 cumprod）"""
    m = _load_sector_detail()
    codes = [c for c, (sc, _) in m.items() if sc == sector and c in daily.columns]
    if len(codes) < 5:
        return None, len(codes)
    sub = daily[codes].ffill().dropna(how="all")
    ret = sub.pct_change().mean(axis=1, skipna=True)
    nav = (1 + ret.fillna(0)).cumprod()
    return nav, len(codes)


def sector_timing(sector):
    """板块择时：60日动量 + MA20/MA60 → {state, mom60, ma_state, n}"""
    daily = _daily()
    nav, n = _sector_index(daily, sector)
    if nav is None:
        return {"ok": False, "n": n, "note": "板块成分不足"}
    close = nav
    mom60 = close.iloc[-1] / close.iloc[-61] - 1 if len(close) > 61 else np.nan
    ma20 = close.rolling(20).mean().iloc[-1]
    ma60 = close.rolling(60).mean().iloc[-1]
    ma_state = "多头" if ma20 > ma60 else "空头"
    if mom60 > 0 and ma_state == "多头":
        state, label, color = "in", "可进", "green"
    elif mom60 < 0 and ma_state == "空头":
        state, label, color = "out", "回避", "red"
    else:
        state, label, color = "wait", "观望", "yellow"
    return {"ok": True, "n": n, "state": state, "label": label, "color": color,
            "mom60": round(float(mom60) * 100, 2), "ma_state": ma_state,
            "asof": str(daily.index[-1])[:10]}


def _finance():
    """finance.db::finance_report → 归一后的财务帧（**策略层一律按比率消费**）。

    ★2026-09-25 单位 bug 修复（任务 I）：原实现只做 `pd.to_numeric`，**没有把百分数转成比率**。
    实测该表 `roe` 为百分数（n=293,945，p50=2.958，600660.SH 2026-06-30 = 10.4 即 10.4%），
    于是 `roe > 0.15`（本意「ROE>15%」）实际变成「>0.15%」→ 质量门控形同虚设；展示端再
    `roe*100` → 福耀玻璃显示 1040.0%。
    现改为调用**项目唯一真源** `data.finance_units.normalize_finance_frame`（ranking_v2 / scan /
    backtest_winrate / beneish 四个消费方同款），**不自创归一逻辑**：
      · `roe`（及 gross_margin 等，若存在）→ `as_ratio`：|v|>1.5 视为百分数 /100，并剔除脏值；
      · `sq_net_yoy` **按 source 分流**（表里实测 source ∈ {akshare_ths, tdx-gpcw}）——因此本
        SELECT 必须带上 `source` 列，否则归一函数会把这列全当"比率源"处理（tdx-gpcw 的百分数会被漏归一）。
    ★口径约定（供本文件阈值使用）：**内部一律比率（0.15 = 15%），只在输出展示时 ×100**。
    """
    con = _hard_con("finance.db")
    fr = pd.read_sql("SELECT code, period, sq_net_profit, sq_net_yoy, roe, source FROM finance_report", con)
    con.close()
    fr["code"] = fr["code"].astype(str).str[:6]
    fr["period"] = fr["period"].astype(str).str.replace("-", "").str[:8]
    fr["sq_net_profit"] = pd.to_numeric(fr["sq_net_profit"], errors="coerce")
    # ★比率归一（含 roe 百分数→比率、sq_net_yoy 按 source 分流）——替换原来的裸 to_numeric
    fr = normalize_finance_frame(fr)
    return fr


def _break_net():
    con = _hard_con("hist_mv.db")
    mv = pd.read_sql("SELECT month, code, circ_mv FROM hist_mv", con)
    con.close()
    con = _hard_con("finance_ts.db")
    fs = pd.read_sql("SELECT code, end_date, total_hldr_eqy_exc_min_int FROM financials_ts", con)
    con.close()
    mv["month"] = mv["month"].astype(str).str.replace("-", "").str[:6]
    mv["code"] = mv["code"].astype(str).str[:6]
    fs["code"] = fs["code"].astype(str).str[:6]
    fs["end_date"] = fs["end_date"].astype(str).str[:10].str.replace("-", "").str[:8]
    fs = fs[fs["total_hldr_eqy_exc_min_int"].notna()].sort_values("end_date").drop_duplicates(subset="code", keep="last")
    m = mv.merge(fs, on="code", how="inner")
    m["circ_mv"] = pd.to_numeric(m["circ_mv"], errors="coerce")
    m["nav"] = pd.to_numeric(m["total_hldr_eqy_exc_min_int"], errors="coerce")
    m = m[(m["circ_mv"] > 0) & (m["nav"] > 0)]
    m["pb"] = m["circ_mv"] * 1e8 / m["nav"]   # circ_mv 单位=亿元 → 换算成元再除以净资产
    m["day"] = pd.to_datetime(m["month"] + "01") + pd.offsets.MonthEnd(0)
    return m[["code", "day", "pb"]]


def _monthly_factors(daily):
    """月度价格因子面板：60日回撤、20日动量、距52周高点"""
    m = daily.resample("ME").last()
    mom20 = m.pct_change(20)
    hh250 = m.rolling(250, min_periods=60).max()
    near_high = m / hh250 - 1
    dd60 = m / m.rolling(60, min_periods=20).max() - 1
    return m, mom20, near_high, dd60


def _fwd_winrate(daily, hs300, events, sector_map, horizon=HORIZON):
    """事件 → forward horizon 日 跑赢 HS300；返回 {板块: [excess...]}
    ★2026-08-15 T+1 口径：事件月末收盘才确定 → 次一交易日（i+1）起算持有 horizon 日，
    不含事件日收盘→次日的隔夜跳空（原 close_i 起算含跳空，轻度前视）。

    ★2026-09-25 性能（任务 H）：原实现对**每个 event** 做 `daily[code]` + 多次 `.iloc`
    标量读取（实测 7 次调用共 124 万 event → 本函数 44.6s，占 sector_strong_factors 58s 的 77%）。
    现改为**全向量化**，语义逐条保持：
      ① 事件表一次性转 numpy 对象数组；列号/行号用 `Index.get_indexer`（缺失 = -1，等价原
         `code not in cols` / `day not in dpos` / `day not in hpos` 的跳过）；
      ② 价格用 `to_numpy(copy=False)` 取（本面板是单一 float32 → **免拷贝视图、且 dtype 与原
         `c.iloc[…]` 标量完全相同**，故 `sr` 仍是 float32 算术，逐位不打折）；
      ③ 越界与 `p0>0 且 p1>0` 合并成一个布尔掩码（NaN 比较 = False，与原 `not (x>0 and y>0)` 同为跳过）；
      ④ 收益数组运算：`sr = p1/p0 - 1`（float32）、`hr = h1/h0 - 1`、`excess = sr - hr`（原式顺序不变）；
      ⑤ 板块名按**列号**预映射 `sector_map.get(str(code)[:6], "其他")`（与原逐 event 取法等价，
         因为命中的列名 === 事件 code）；再按板块做**稳定排序**分组 → 组内顺序 == 原 append 顺序。
    前置：`daily.index` / `hs300.index` 需唯一（本仓库实际唯一；不唯一时 pandas 会直接报错而非静默错算）。
    """
    if len(events) == 0:
        return {}
    # 事件表：接受 (N,2) object ndarray（mk_events 现在返回这种）或 list[(code, day)]（兼容旧调用）
    ev = events if isinstance(events, np.ndarray) else np.array(events, dtype=object)
    if ev.ndim != 2 or len(ev) == 0:
        return {}
    codes, days = ev[:, 0], ev[:, 1]
    jj = daily.columns.get_indexer(codes)                   # 缺失 → -1
    ii = daily.index.get_indexer(days)                      # 缺失 → -1
    kk = hs300.index.get_indexer(days)                      # 缺失 → -1
    n_dates, n_h = len(daily.index), len(hs300)
    ok = ((jj >= 0) & (ii >= 0) & (kk >= 0)
          & (ii + 1 + horizon < n_dates) & (kk + 1 + horizon < n_h))
    if not ok.any():
        return {}
    ii, jj, kk = ii[ok], jj[ok], kk[ok]
    arr = daily.to_numpy(copy=False)                        # 单一 float32 → 免拷贝视图（同 dtype/同值）
    harr = hs300.to_numpy(copy=False)
    p0 = arr[ii + 1, jj]
    p1 = arr[ii + 1 + horizon, jj]
    keep = (p0 > 0) & (p1 > 0)                              # NaN → False（与原标量比较一致）
    if not keep.any():
        return {}
    i2, j2, k2 = ii[keep], jj[keep], kk[keep]
    sr = arr[i2 + 1 + horizon, j2] / arr[i2 + 1, j2] - 1     # float32（与原一致）
    hr = harr[k2 + 1 + horizon] / harr[k2 + 1] - 1           # float64（hs300 原 dtype）
    ex = sr - hr                                            # 原式顺序：先各减 1 再相减
    # 板块名：按列号预映射（列名即事件 code，故 str(code)[:6] 等价）
    col_sec = np.empty(len(daily.columns), dtype=object)
    for _j, _c in enumerate(daily.columns):
        col_sec[_j] = sector_map.get(str(_c)[:6], "其他")
    sec_names = col_sec[j2]
    sc, uniq = pd.factorize(sec_names, sort=False)
    order = np.argsort(sc, kind="stable")                  # 组内保持事件原顺序（→ mean 求和顺序不变）
    sc_s, ex_s = sc[order], ex[order]
    cuts = np.flatnonzero(np.r_[True, sc_s[1:] != sc_s[:-1]]) if len(sc_s) else np.array([], dtype=int)
    buckets = {}
    for n_i, b in enumerate(cuts):
        e = cuts[n_i + 1] if n_i + 1 < len(cuts) else len(sc_s)
        buckets[str(uniq[sc_s[b]])] = ex_s[b:e].tolist()
    return buckets


def sector_strong_factors(sector):
    """七大机会类型在该板块内的历史胜率排名"""
    daily = _daily()
    hs300 = pd.read_parquet(HS300_PARQUET)["close"].sort_index()
    hs300.index = pd.to_datetime(hs300.index)
    fr = _finance()
    bn = _break_net()
    m, mom20, near_high, dd60 = _monthly_factors(daily)
    sector_map = {str(c)[:6]: sc for c, (sc, _) in _load_sector_detail().items()}

    # 各机会类型的简化触发事件（月度，code→bar_code, day）
    def _stack(df, name):
        s = df.stack().reset_index()
        s.columns = ["day", "code", name]
        s["code"] = s["code"].astype(str).str[:6]
        return s

    def mk_events(df):
        """(code, day) 事件表 → **np.ndarray (N,2) object**（列 0 = bar code，列 1 = day）。

        ★2026-09-25 性能（任务 H）：原实现 `[(c, d) for c, d in zip(df["code"].apply(_to_bar_code),
        df["day"])]` 在 Arrow-backed 字符串列上要逐行调 Python（实测 7 次共 5.5s，是 _fwd_winrate
        之后的最大热点）。现改为 pandas `.str` 向量化 + 一次 numpy 组装：
        `_to_bar_code` 的语义（`str(c).strip()[:6]`，首位 6/9→.SH、4/8→.BJ、其余→.SZ）逐条保持。
        返回数组而非 list of tuple：`_fwd_winrate` 直接吃（省掉 124 万次 tuple 构造/拆解）。
        """
        s6 = df["code"].astype(str).str.strip().str[:6]
        first = s6.str[:1]
        suf = np.where(first.eq("6") | first.eq("9"), ".SH",
                       np.where(first.eq("4") | first.eq("8"), ".BJ", ".SZ"))
        bar = s6 + pd.Series(suf, index=s6.index)          # 逐元素字符串拼接（向量化）
        out = np.empty((len(df), 2), dtype=object)
        out[:, 0] = bar.to_numpy(dtype=object)
        out[:, 1] = df["day"].to_numpy(dtype=object)
        return out

    dd = _stack(dd60, "dd")
    mom = _stack(mom20, "mom")
    nh = _stack(near_high, "nh")
    vol = _stack(m.pct_change().rolling(20).std(), "vol")

    events = {}
    # 低估值：PB < 1
    events["value"] = mk_events(bn[bn["pb"] < 1.0])
    # 质量折价：ROE>15% 且 60日回撤<-25%
    fr_latest = fr.sort_values("period").drop_duplicates(subset="code", keep="last")
    q = dd.merge(fr_latest[["code", "roe"]], on="code", how="inner")
    events["quality_gap"] = mk_events(q[(q["roe"] > 0.15) & (q["dd"] < -0.25)])
    # 价值重估：单季净利同比 > 50%（公告日近似用月末）
    fr2 = fr[fr["sq_net_yoy"] > 0.5].sort_values("period").drop_duplicates(subset="code", keep="last")
    fr2 = fr2.copy()
    fr2["day"] = pd.to_datetime(fr2["period"]) + pd.offsets.MonthEnd(0)
    events["revalue"] = mk_events(fr2)
    # 反转：60日回撤<-25% 且 20日动量>0
    r = dd.merge(mom, on=["day", "code"], how="inner")
    events["reversal"] = mk_events(r[(r["dd"] < -0.25) & (r["mom"] > 0)])
    # 突破：距52周高点 < 5%
    events["breakout"] = mk_events(nh[nh["nh"] > -0.05])
    # 量价共识：低波（20日波动率低分位，简化）
    vq = vol[vol["vol"] < vol["vol"].quantile(0.3)]
    events["pv_consensus"] = mk_events(vq)
    # 事件驱动（精确化）：近20日涨停 且 所属行业20日动量>0（板块突破确认，事件/政策→涨停+趋势）
    up = daily.pct_change()
    ind_of = pd.Series({c: sector_map.get(str(c)[:6], "Z") for c in daily.columns})
    ind_ret = up.T.groupby(ind_of).median().T              # 行业日收益（date × 行业）
    ind_mom = ind_ret.rolling(20).sum().resample("ME").last()  # 行业20日动量（月末）
    ind_mom_long = ind_mom.reset_index().melt(id_vars="date", var_name="ind", value_name="ind_mom")
    ind_mom_long = ind_mom_long.rename(columns={"date": "day"})
    code_ind = pd.DataFrame({"code": [str(c)[:6] for c in ind_of.index], "ind": list(ind_of.values)})
    # 近20日涨停次数（月末取值）
    #   ★2026-09-25 性能：原 `(up > 0.095).rolling(20, min_periods=1).sum()` 要在 38M 格上滚动（实测 1.34s）；
    #   等价改写为「累计和 − 20 行前累计和」（min_periods=1 ⇔ shift(20) 的缺失按 0 计）：
    #   计数是整数、逐位相同，NaN→False→计 0 也与 rolling 一致，再按月末取最后一个值。
    _cs = (up > 0.095).astype("float64").cumsum()
    lim_m = (_cs - _cs.shift(20).fillna(0.0)).resample("ME").last()
    ev = _stack(lim_m, "limup")
    ev2 = ev.merge(code_ind, on="code", how="left").merge(ind_mom_long, on=["day", "ind"], how="left")
    events["event"] = mk_events(ev2[(ev2["limup"] > 0) & (ev2["ind_mom"] > 0)])

    out = []
    for otype, ev in events.items():
        if len(ev) == 0:          # ★事件表现在是 (N,2) ndarray → 不能用 `if not ev:`（数组真值歧义）
            out.append({"otype": otype, "name": OTYPES[otype], "n": 0,
                        "winrate": None, "excess": None, "ok": False, "note": "数据待接入"})
            continue
        buckets = _fwd_winrate(daily, hs300, ev, sector_map)
        if sector not in buckets or len(buckets[sector]) < MIN_N:
            n = len(buckets.get(sector, []))
            out.append({"otype": otype, "name": OTYPES[otype], "n": n,
                        "winrate": None, "excess": None, "ok": False,
                        "note": f"样本不足({n})"})
            continue
        a = np.array(buckets[sector])
        out.append({"otype": otype, "name": OTYPES[otype], "n": len(a),
                    "winrate": round(float((a > 0).mean()) * 100, 1),
                    "excess": round(float(a.mean()) * 100, 1), "ok": True, "note": ""})
    out.sort(key=lambda x: -(x["winrate"] if x["winrate"] is not None else -1))
    return out


def stock_search(q, limit=20):
    """按代码/名称搜索股票

    ★2026-09-17：缺 stock_basic.db 时降级返回 []（并登记缺口），
      不再用读写连接静默建 0 字节空库后抛 "no such table"。
    """
    q = str(q or "").strip()
    if not q:
        return []
    try:
        con = _ro_con("stock_basic.db")
        try:
            rows = con.execute(
                "SELECT code, name FROM stock_basic WHERE code LIKE ? OR name LIKE ? LIMIT ?",
                (f"%{q}%", f"%{q}%", limit)).fetchall()
        finally:
            con.close()
    except _RO_ERRORS as e:
        _note_gap("stock_basic.db", str(e)[:120], "个股搜索返回空")
        return []
    return [{"code": r[0], "name": r[1]} for r in rows]


def stock_factors(code):
    """个股诊断：主观选个股 → 机器判断命中哪些机会类型 + 各因子历史命中率"""
    code = _to_bar_code(code)
    daily = _daily()
    if code not in daily.columns:
        return {"ok": False, "error": f"{code} 不在日线池"}
    c = daily[code].dropna()
    if len(c) < 260:
        return {"ok": False, "error": "历史不足 260 日"}
    close = float(c.iloc[-1])
    dd60 = close / float(c.iloc[-60:].max()) - 1
    mom20 = close / float(c.iloc[-21]) - 1
    nh250 = close / float(c.iloc[-250:].max()) - 1
    vol20 = float(c.pct_change().iloc[-20:].std() * np.sqrt(252))

    fr = _finance()
    fr_l = fr[fr["code"] == code[:6]].sort_values("period")
    roe = float(fr_l["roe"].dropna().iloc[-1]) if len(fr_l) and fr_l["roe"].notna().any() else None
    sq_nyoy = float(fr_l["sq_net_yoy"].dropna().iloc[-1]) if len(fr_l) and fr_l["sq_net_yoy"].notna().any() else None
    bn = _break_net()
    bnb = bn[bn["code"] == code[:6]]
    pb = float(bnb["pb"].iloc[-1]) if len(bnb) else None

    sec_map = _load_sector_detail()
    sc, sn = sec_map.get(code, ("", ""))
    try:
        con = _ro_con("stock_basic.db")
        try:
            row = con.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
        finally:
            con.close()
    except _RO_ERRORS as e:          # 既有降级：名称留空，其余指标照算
        _note_gap("stock_basic.db", str(e)[:120], "个股名称留空")
        row = None
    name = row[0] if row else ""

    hits = []
    def hit(ot, met, note=""):
        w = OTYPE_WINRATE[ot]
        hits.append({"otype": ot, "name": w["name"], "met": met, "winrate": w["winrate"],
                     "excess": w["excess"], "note": note, "neg": w.get("neg", False)})
    hit("value", pb is not None and pb < 1.0, f"PB {pb:.2f}" if pb is not None else "")
    hit("quality_gap", roe is not None and roe > 0.15 and dd60 < -0.25,
        f"ROE {roe*100:.0f}% · 回撤 {dd60*100:.0f}%" if roe is not None else "")
    hit("revalue", sq_nyoy is not None and sq_nyoy > 0.5,
        f"单季净利同比 {sq_nyoy*100:.0f}%" if sq_nyoy is not None else "")
    hit("reversal", dd60 < -0.25 and mom20 > 0, f"回撤 {dd60*100:.0f}% · 20日动量 {mom20*100:.0f}%")
    hit("breakout", nh250 > -0.05, f"距52周高点 {nh250*100:.0f}%")
    hit("pv_consensus", vol20 < 0.3, f"20日波动率 {vol20*100:.0f}%")
    _up20 = c.pct_change().iloc[-20:]
    _n_limup = int((_up20 > 0.095).sum())
    hit("event", _n_limup > 0, f"近20日涨停 {_n_limup} 次" if _n_limup else "近20日无涨停")
    hits.sort(key=lambda x: (not x["met"], -x["winrate"]))

    return {"ok": True, "code": code, "name": name, "sector": f"{sc} {sn}".strip(),
            "price": round(close, 2),
            "factors": {"dd60": round(dd60*100, 1), "mom20": round(mom20*100, 1),
                        "nh250": round(nh250*100, 1), "vol20": round(vol20*100, 1),
                        "pb": round(pb, 2) if pb is not None else None,
                        "roe": round(roe*100, 1) if roe is not None else None,
                        "sq_nyoy": round(sq_nyoy*100, 1) if sq_nyoy is not None else None},
            "hits": hits}


def sector_pitch(sector, topn=20, strong_factors=None):
    """Pitch 层：用板块强因子筛选板块内股票 → 候选买入清单
    逻辑同主 pitch：命中强因子 → 按因子命中率加权评分 → 排序取 TopN"""
    daily = _daily()
    sec_map = _load_sector_detail()
    codes = [c for c, (sc, _) in sec_map.items() if sc == sector and c in daily.columns]
    if len(codes) < 5:
        return {"ok": False, "n": len(codes), "note": "板块成分不足"}
    sub = daily[codes].dropna(axis=1, how="all").iloc[-260:]
    if len(sub) < 60:
        return {"ok": False, "n": len(codes), "note": "历史不足"}
    close = sub.iloc[-1]
    dd60 = close / sub.iloc[-60:].max() - 1
    mom20 = close / sub.iloc[-21] - 1
    nh250 = close / sub.iloc[-250:].max() - 1
    vol20 = sub.pct_change().iloc[-20:].std() * np.sqrt(252)

    fr = _finance().sort_values("period").drop_duplicates(subset="code", keep="last").set_index("code")
    bn = _break_net().sort_values("day").drop_duplicates(subset="code", keep="last").set_index("code")

    # 散户涌入排雷（因子池研究 2026-08-15：户数大增=散户追涨 → 剔除）
    #   ★2026-09-17：缺 gdhs_full.db → 降级为「不启用该排雷」（gd 空表）+ 登记缺口，
    #   不再用读写连接静默建空库后崩。
    try:
        con = _ro_con("gdhs_full.db")
        try:
            gd = pd.read_sql("SELECT code, chg_pct, ann_date FROM gdhs", con)
        finally:
            con.close()
        gd["code"] = gd["code"].astype(str).str[:6]
        gd = gd.sort_values("ann_date").drop_duplicates(subset="code", keep="last").set_index("code")
    except _RO_ERRORS as e:
        _note_gap("gdhs_full.db", str(e)[:120], "散户涌入排雷不启用")
        gd = pd.DataFrame(columns=["chg_pct", "ann_date"])
        gd.index = pd.Index([], name="code")

    # 板块强因子（复用已算的，避免重复计算）
    strong = strong_factors if strong_factors is not None else sector_strong_factors(sector)
    strong_ok = [f for f in strong if f.get("ok") and f["winrate"] is not None][:3]
    strong_names = {f["otype"] for f in strong_ok}
    if not strong_names:
        return {"ok": True, "n_total": len(codes), "n_pitch": 0, "strong_factors": [], "pitch": []}

    try:                             # ★2026-09-17 只读连接 + 缺库降级（names 留空 → names.get 兜底）
        con = _ro_con("stock_basic.db")
        try:
            names = dict(con.execute("SELECT code, name FROM stock_basic").fetchall())
        finally:
            con.close()
    except _RO_ERRORS as e:
        _note_gap("stock_basic.db", str(e)[:120], "候选名称留空")
        names = {}

    def _f(v):
        return float(v) if pd.notna(v) else None

    rows = []
    n_excluded = 0
    for code in sub.columns:
        c6 = code[:6]
        # 散户涌入排雷：户数大增(>10%) 剔除
        if c6 in gd.index and pd.notna(gd.loc[c6, "chg_pct"]) and float(gd.loc[c6, "chg_pct"]) > 10:
            n_excluded += 1
            continue
        roe = _f(fr.loc[c6, "roe"]) if c6 in fr.index else None
        sq = _f(fr.loc[c6, "sq_net_yoy"]) if c6 in fr.index else None
        pb = _f(bn.loc[c6, "pb"]) if c6 in bn.index else None
        hits = []
        if pb is not None and pb < 1.0:
            hits.append("value")
        if roe is not None and roe > 0.15 and dd60[code] < -0.25:
            hits.append("quality_gap")
        if sq is not None and sq > 0.5:
            hits.append("revalue")
        if dd60[code] < -0.25 and mom20[code] > 0:
            hits.append("reversal")
        if nh250[code] > -0.05:
            hits.append("breakout")
        if vol20[code] < 0.3:
            hits.append("pv_consensus")
        strong_hits = [h for h in hits if h in strong_names]
        if strong_hits:
            score = sum(OTYPE_WINRATE[h]["winrate"] for h in strong_hits)
            rows.append({"code": code, "name": names.get(code, ""),
                         "price": round(float(close[code]), 2),
                         "hits": [OTYPE_WINRATE[h]["name"] for h in strong_hits],
                         "hits_otype": strong_hits, "score": round(score, 1),
                         "n_hits": len(strong_hits)})
    rows.sort(key=lambda x: (-x["n_hits"], -x["score"]))
    return {"ok": True, "n_total": len(codes), "n_pitch": len(rows),
            "n_excluded": n_excluded,
            "strong_factors": [{"otype": f["otype"], "name": f["name"], "winrate": f["winrate"]}
                               for f in strong_ok],
            "pitch": rows[:topn]}


def sector_retail(sector, topn=20):
    """散户因子（因子池 2026-08-15 研究落地）：
    ① 股东户数：散户涌入（chg_pct>10%）= 排雷；主力吸筹（chg_pct<-10%）= 正向
    ② 换手率：20日平均换手率（低换手=防守，反过度交易）"""
    daily = _daily()
    sec_map = _load_sector_detail()
    codes = [c for c, (sc, _) in sec_map.items() if sc == sector and c in daily.columns]
    if len(codes) < 5:
        return {"ok": False, "n": len(codes), "note": "板块成分不足"}

    try:                             # ★2026-09-17 只读连接 + 缺库降级（名称/ST 过滤降级，已登记缺口）
        con = _ro_con("stock_basic.db")
        try:
            names = dict(con.execute("SELECT code, name FROM stock_basic").fetchall())
        finally:
            con.close()
    except _RO_ERRORS as e:
        _note_gap("stock_basic.db", str(e)[:120], "名称/ST 过滤降级")
        names = {}

    # 质量过滤（ROE）——"低换手好股"必须基本面合格，剔除 ST/亏损
    fr = _finance().sort_values("period").drop_duplicates(subset="code", keep="last").set_index("code")

    # 股东户数（每 code 最新一期）
    #   ★2026-09-17：缺 gdhs_full.db → 降级为「无股东户数」（inflow/outflow 为空）+ 登记缺口
    try:
        con = _ro_con("gdhs_full.db")
        try:
            gd = pd.read_sql("SELECT code, chg_pct, ann_date FROM gdhs", con)
        finally:
            con.close()
        gd["code"] = gd["code"].astype(str).str[:6]
        gd = gd.sort_values("ann_date").drop_duplicates(subset="code", keep="last").set_index("code")
    except _RO_ERRORS as e:
        _note_gap("gdhs_full.db", str(e)[:120], "股东户数流入/流出降级为空")
        gd = pd.DataFrame(columns=["chg_pct", "ann_date"])
        gd.index = pd.Index([], name="code")

    # 换手率：最近20日成交额均值 / 流通市值
    #   ★2026-09-25 口径修复：原 `source='tushare'` 在现网命中 0 行（该源已不存在）→ 换手率恒空；
    #     amount 单位实测=元（非原注释的"千元"），原 `* 1000` 会凭空放大约 1000 倍。
    #     circ_mv 单位实测=亿元（600519.SH 2026-09=15915.77 亿元；用 ×1e8 反算日换手率 0.243%
    #     与 bars.db 自带 turn 列 0.25 一致 ⇒ 保留 `* 1e8`）。
    #   成交额源用**白名单过滤**（AMOUNT_SOURCE_PRIORITY；PK=(code,date,adjust) 已保证零重复，
    #   故无需按日挑单源——那会多丢 14 条 (code,date)，见模块级注释）。
    dates = daily.index[-20:]
    dates_iso = [d.strftime("%Y-%m-%d") for d in dates]
    calendar = [d.strftime("%Y-%m-%d") for d in daily.index]
    dmin, dmax = dates_iso[0], dates_iso[-1]
    codes_s = ",".join("'%s'" % c for c in codes)
    con = _hard_con("bars.db")
    try:
        _amount_days_covered(con, calendar, dates_iso)   # 缺日不静默（有缺日则打一次 WARN）
        amt = pd.read_sql(
            f"SELECT d.code AS code, AVG(d.amount) AS amt FROM daily_bar d "
            f"WHERE d.adjust='qfq' AND d.amount>0 AND d.source IN ({_AMOUNT_SRC_SQL}) "
            f"AND d.date>='{dmin}' AND d.date<='{dmax}' AND d.code IN ({codes_s}) GROUP BY d.code", con)
    finally:
        con.close()
    amt["code"] = amt["code"].astype(str).str[:6]
    con = _hard_con("hist_mv.db")
    mv = pd.read_sql("SELECT month, code, circ_mv FROM hist_mv", con)
    con.close()
    mv["code"] = mv["code"].astype(str).str[:6]
    mv = mv.sort_values("month").drop_duplicates(subset="code", keep="last").set_index("code")
    turn = amt.set_index("code").join(mv["circ_mv"], how="inner")
    turn["turnover"] = turn["amt"] / (turn["circ_mv"] * 1e8) * 100  # 日换手率%（amount=元, circ_mv=亿元）

    inflow, outflow = [], []
    for code in codes:
        c6 = code[:6]
        chg = float(gd.loc[c6, "chg_pct"]) if c6 in gd.index and pd.notna(gd.loc[c6, "chg_pct"]) else None
        name = names.get(code, "")
        tv = float(turn.loc[c6, "turnover"]) if c6 in turn.index and pd.notna(turn.loc[c6, "turnover"]) else None
        if chg is not None and chg > 10:
            inflow.append({"code": code, "name": name, "chg": round(chg, 1), "turnover": round(tv, 2) if tv is not None else None})
        elif chg is not None and chg < -10:
            outflow.append({"code": code, "name": name, "chg": round(chg, 1), "turnover": round(tv, 2) if tv is not None else None})
    inflow.sort(key=lambda x: -x["chg"])
    outflow.sort(key=lambda x: x["chg"])

    # 低换手（防守）Top：全板块按换手率升序，★剔除 ST + 亏损（ROE<=0）——"低换手好股"而非流动性枯竭的垃圾股
    lowturn = []
    n_filtered = 0
    for code in codes:
        c6 = code[:6]
        name = names.get(code, "")
        if name.startswith("ST") or name.startswith("*ST") or name.startswith("退"):
            n_filtered += 1
            continue
        roe = float(fr.loc[c6, "roe"]) if c6 in fr.index and pd.notna(fr.loc[c6, "roe"]) else None
        if roe is None or roe <= 0:
            n_filtered += 1
            continue
        tv = float(turn.loc[c6, "turnover"]) if c6 in turn.index and pd.notna(turn.loc[c6, "turnover"]) else None
        if tv is not None:
            lowturn.append({"code": code, "name": name, "turnover": round(tv, 2), "roe": round(roe * 100, 1)})
    lowturn.sort(key=lambda x: x["turnover"])

    return {"ok": True, "n_total": len(codes), "n_inflow": len(inflow), "n_outflow": len(outflow),
            "n_filtered": n_filtered,
            "inflow": inflow[:topn], "outflow": outflow[:topn], "lowturn": lowturn[:topn]}


def sector_crowd(sector):
    """热度板块因子（因子池最新研究 2026-08-15）：行业成交额占全市场比重的 60 日滚动分位
    ★结论：冷门板块（低拥挤）= 流动性陷阱；散户错误正确因子 = 个股低换手（turn_low），非板块热度"""
    daily = _daily()
    sec_map = _load_sector_detail()
    codes = [c for c, (sc, _) in sec_map.items() if sc == sector and c in daily.columns]
    if len(codes) < 5:
        return {"ok": False, "note": "板块成分不足"}
    # ★2026-09-25：成交额口径同步修复（原 `source='tushare'` 现网命中 0 行 → 本段恒"成交额数据缺失"）。
    #   源用白名单过滤（AMOUNT_SOURCE_PRIORITY；PK 已保证每 (code,date) 唯一，零重复且零丢失）；amount 单位=元。
    dates = daily.index[-60:]
    dates_iso = [d.strftime("%Y-%m-%d") for d in dates]
    calendar = [d.strftime("%Y-%m-%d") for d in daily.index]
    dmin, dmax = dates_iso[0], dates_iso[-1]
    all_codes = ",".join("'%s'" % c for c in daily.columns)
    sec_codes = ",".join("'%s'" % c for c in codes)
    con = _hard_con("bars.db")
    try:
        _amount_days_covered(con, calendar, dates_iso)   # 缺日不静默（有缺日则打一次 WARN）
        tot = pd.read_sql(
            f"SELECT d.date AS date, SUM(d.amount) AS amt FROM daily_bar d "
            f"WHERE d.adjust='qfq' AND d.amount>0 AND d.source IN ({_AMOUNT_SRC_SQL}) "
            f"AND d.date>='{dmin}' AND d.date<='{dmax}' AND d.code IN ({all_codes}) GROUP BY d.date", con)
        sec = pd.read_sql(
            f"SELECT d.date AS date, SUM(d.amount) AS amt FROM daily_bar d "
            f"WHERE d.adjust='qfq' AND d.amount>0 AND d.source IN ({_AMOUNT_SRC_SQL}) "
            f"AND d.date>='{dmin}' AND d.date<='{dmax}' AND d.code IN ({sec_codes}) GROUP BY d.date", con)
    finally:
        con.close()
    if len(tot) == 0 or len(sec) == 0:
        return {"ok": False, "note": "成交额数据缺失"}
    share = sec.set_index("date")["amt"] / tot.set_index("date")["amt"]
    cur = float(share.iloc[-1])
    avg = float(share.mean())
    # 热度分档（占全市场成交额比重）
    if cur > 0.05:
        heat = "热门"
    elif cur > 0.02:
        heat = "中性"
    else:
        heat = "冷门"
    return {"ok": True, "share_pct": round(cur * 100, 2), "avg_share_pct": round(avg * 100, 2),
            "heat": heat, "n": len(codes),
            "note": "★热度板块因子已证伪（2026-08-15 主系统 T+1 复算）：冷门板块=流动性陷阱；热门×低换手也不加分（复算 +41.96% ≈ 纯低换手 +42.18%）。散户错误唯一实证=个股低换手（turn_low）"}


if __name__ == "__main__":
    secs = list_sectors()
    print(f"板块数: {len(secs)}")
    for s in secs[:5]:
        print(f"  {s['code']} {s['name']} {s['n']} 只")
    t = sector_timing("C39")
    print("C39 择时:", t)
    print("C39 强因子:")
    for f in sector_strong_factors("C39"):
        print(f"  {f['name']:<8} n={f['n']:<6} 胜率={f['winrate']}% 超额={f['excess']}% {f['note']}")
