# -*- coding: utf-8 -*-
"""data/adata_source.py — adata 统一取数层 / 独立备用取数通道（★2026-10-04 新增）

为什么单独一层（与 data/tdx_source.py 同一套契约）
--------------------------------------------------
adata 2.9.5 是「数据源软件」侧新接入的第三方聚合包（30+ 上游：东财/同花顺/百度/通达信/新浪…），
它给的**北向资金 / 限售解禁 / 人气热榜**这三类数据 DSHQuant **此前一条都没有**
（★2026-10-04 实测 `grep -ri "北向|north|解禁|lifting|人气榜|hot_rank"` 在既有 `data/` 下零命中）。
但「装了包」≠「每只接口都能取数」——adata 的 50+ 端点里本机实测**有 11 条直接抛异常、7 条 0 行**
（见文末矩阵）。于是每个消费模块都要重复做同一套事：真取数验活 → 失败快速降级 →
且不能每次调用都重新试一遍死端点。这套逻辑只应有一份，故抽到本模块（照抄 tdx_source 的分工）。

分工（重要）
------------
本模块**只做取数，不做落库**。业务脚本自己决定缓存策略与表结构：
    · 北向历史 → `data/fetch_north_flow.py` → `data/cache/north_flow.db::north_flow_daily`
    · 热榜/解禁 → `data/fetch_hot_rank.py`  → `data/cache/hot_rank.db`（4 张快照表）
调用方一律按「None / 空 list → 换下一个源」降级；本模块**绝不抛异常**打断调用方
（唯一例外是 `--probe` 自检入口，它就是要把异常显示出来）。

★★ 本机实测能力矩阵（2026-10-04 07:43 由 Lead 全量探针 59 条得出，07:48 本模块复验抽验一致）
--------------------------------------------------------------------------------------------
**可用**（本模块已封装 ★）：
    get_market 日线（东财 push2his，600519 → 666 行）、get_market_five 五档（22 列）、
    get_market_bar 分时成交（4136 行 / 34.9s）、index_constituent、get_industry_sw（百度股市通，申万一二级）、
    get_stock_shares（东财 F10 股本历史）、两融市场汇总 `securities_margin`（665 行）、ETF/可转债清单、
    ★`north_flow`(2270 行)、★`north_flow_min`(241 行，但全 0＝已停供)、★`stock_lifting_last_month`(158 行)、
    ★`hot_rank_100_ths`(100 行)、`pop_rank_100_east`(100 行，见下方「波动」)、★`hot_concept_20_ths`(20 行)、
    ★`mine_clearance_tdx`(600519 → 5 行)、`trade_calendar`(365 行)。
**本机不可用 / 不可靠（不要接，接了就是给自己挖坑）**：
    `get_dynamic_core_index` —— **源码里是空桩**（`return` 直接返回），永远拿不到东西；
    `all_code` —— **>180s 硬超时**（子进程被 kill），不要放在任何同步链里；
    `list_market_current` —— 0 行；`get_dividend` —— **30 次重定向**（Exceeded 30 redirects）；
    `get_capital_flow`(个股历史) / 全市场资金流 / 东财概念板块(历史K·实时·分时) / 东财指数全码 /
    东财概念全码 / ETF 全量列表 —— `Connection aborted / RemoteDisconnected`（东财风控面重置）；
    `all_concept_code_east` —— **缺包内 json 资源**（`FileNotFoundError: ...adata/...`，包发布不完整）；
    月线 / 后复权日线 / 指数实时 / 快照 `list_market_current` —— 0 行。
**波动（同一台机器、隔几分钟结论会变）**：`pop_rank_100_east`（东财人气榜）—— Lead 07:43 实测 100 行，
    本模块 07:48 与 07:52 共 4 次全部 `RemoteDisconnected`。已定位到**是第二跳**：
    `emappdata.eastmoney.com/stockrank/getAllCurrentList` 正常（HTTP 200 / 100 行），
    而补价格用的 `push2.eastmoney.com/api/qt/ulist.np/get` 被重置（加浏览器 UA/Referer 也照样被重置）
    ⇒ 与本仓既有的「东财 push2his 本机被限速」是**同一个风控面**，不是 adata 的 bug。
    故本模块把它归入「尽力项」（取不到返回 None），不写进任何必需链。

★★ 口径纠正 1：adata 的北向 `*_hgt` / `*_sgt` **列名写反了**（必须改，否则数字全反）
------------------------------------------------------------------------------------
adata 源码 `adata/sentiment/north_flow.py:81-82` 把东财 `MUTUAL_TYPE="001"` 的响应放进 `*_sgt` 列、
    `MUTUAL_TYPE="003"` 的响应放进 `*_hgt` 列。而东财口径是 **001=沪股通、003=深股通**。
独立证据（★2026-10-04 07:52 本机直连东财 datacenter-web，`RPT_MUTUAL_DEAL_HISTORY` 的 `LEAD_STOCKS_CODE` 领涨股）：
    `filter=(MUTUAL_TYPE="001")` → 领涨股 `600825.SH`（新华传媒）—— **全是 `.SH`**；
    `filter=(MUTUAL_TYPE="003")` → 领涨股 `301190.SZ`/`000678.SZ`/`001330.SZ`/`002321.SZ`/`002238.SZ` —— **全是 `.SZ`**。
    ⇒ `net_sgt`（来自 001）＝**沪股通**、`net_hgt`（来自 003）＝**深股通**，列名与语义相反。
逐值锚点（2024-08-16）：adata `net_sgt=-2,568,220,000`（＝沪股通 −25.68 亿）、
    `net_hgt=-4,206,770,000`（＝深股通 −42.07 亿）。
**合计列 `*_tgt` 不受影响**（源码就是 001+003 相加，已验证）。
⇒ 本层**唯一口径点** `_norm_north()` 把列名改成语义明确的 `net_sh_connect` / `net_sz_connect`，
   调用方**永远不要**直接使用 adata 的原始列名（把 `net_hgt` 当沪股通用是最容易犯的错）。

★★ 口径纠正 2：结构性断点 2024-08-19 —— `0` 不是「净买入=0」，是「上游不再披露」
----------------------------------------------------------------------------------
监管自 2024-08-19 起取消北向资金净买入额披露，东财 `NET_DEAL_AMT` 从此为 `null`，
而 adata 在源码里做了一次**盲目字符串替换** `res.text.replace("null", "0")`（north_flow.py:84-85）
⇒ 落进 DataFrame 的全是 `0.0`，**与真实的「零净买入」在数值上完全无法区分**。
本机实测（★2026-10-04 07:48，`D:\\DEEPSEEK\\_tmp\\probe_adata_mine.py`）：
    2017 / 2018 / 2019 / 2020 / 2021 / 2022 / 2023 年金额全零率 **0.0%**；
    2024 年 **36.5%**；2025 年 **100.0%**；2026 年 **100.0%**；
    全零行共 **499** 行，最早 **2024-08-19**、最晚 **2026-09-30**；**最后有效日 = 2024-08-16**。
⇒ 本层对「`trade_date >= 断点` 且 9 个金额列**全为 0**」的行，金额一律置 **NULL（不是 0）**，
   并给出 `disclosed=0` 标记；有效区间行 `disclosed=1`。
   ★写成「日期 ≥ 断点 **且** 全 0」而不是只看日期：万一上游将来恢复披露（出现非零值），
   本规则会**自动认回**为有效数据，不会把好数据也一起 NULL 掉。
   ★别只看日期还有一个好处：真·全部为 0 的交易日实际不存在（买卖金额不会同时恰好为 0），
   所以「全 0」几乎只可能来自 `null→0` 这条替换路径。

快照式数据的边界（不可回补，务必在日更任务里跑）
------------------------------------------------
`trade_calendar` / `hot_rank_100_ths` / `pop_rank_100_east` / `hot_concept_20_ths` /
`stock_lifting_last_month` 全部是**当日（最近交易日）快照**：**漏一天即永久缺口**，无法回补历史。
其中解禁更进一步：同花顺只给「最近一个月（含未来解禁日）」，实测窗口 2026-10-08~2026-11-04。
外加上游 = 同花顺 `data.10jqka.com.cn/market/xsjj/...`（HTML 表格解析 + cookie），
与东财**不同上游**，是本系统里少见的「非东财」独立备胎；但热榜 `hot_*` 是**同花顺 dq.10jqka.com.cn**，
与既有 `fetch_hithink` 系模块**同上游** ⇒ 它**不是** `fetch_hithink` 的独立备胎（别误当冗余通道）。

用法
----
    from data.adata_source import adata_alive, state, north_flow, lifting_last_month
    if adata_alive():
        df = north_flow("2017-01-01")      # 列名已纠正；2024-08-19 起金额为 NULL 且 disclosed=0
    print(state())                          # {'ok': True, 'channel': 'ths-dq', 'why': '...'}
    # 自检（逐能力真跑）
    python data/adata_source.py --probe
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PROBE_CACHE = BASE / "data" / "cache" / "_adata_probe.json"
PROBE_TTL = 6 * 3600                     # 秒：验活结论落盘缓存时长（与 tdx_source 同口径）

# ---------------------------------------------------------------------------
# 可调项集中在此（架构铁律①：会变的东西不写死在调用方；缺省值＝本机实测口径）
# 可用 config/params.yaml 的 data.adata 段覆盖，文件/键缺失一律回退缺省，不抛异常。
# ---------------------------------------------------------------------------
_CFG_DEFAULTS = {
    "north_history_start": "2017-01-01",      # adata 自身的下限就是 2017-01-01
    "north_disclosed_cutoff": "2024-08-19",   # 上游 NET_DEAL_AMT 自该日起为 null
    "north_db": "data/cache/north_flow.db",   # 落库目标（由 fetch_north_flow.py 使用）
    "hot_db": "data/cache/hot_rank.db",       # 落库目标（由 fetch_hot_rank.py 使用）
}


def _cfg() -> dict:
    """读 config/params.yaml → data.adata；缺失/坏文件回退缺省（绝不抛异常）。"""
    cfg = dict(_CFG_DEFAULTS)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            y = (yaml.safe_load(p.read_text(encoding="utf-8")) or {})
            sub = ((y.get("data") or {}).get("adata") or {})
            if isinstance(sub, dict):
                cfg.update({k: v for k, v in sub.items() if v is not None})
    except Exception:                                                          # noqa: BLE001
        pass
    return cfg


_STATE = {"checked": False, "ok": False, "why": "", "channel": "", "from_cache": False}

# 北向金额列（adata 原始名 → 本层语义名）。★这是唯一的口径映射点，见模块 docstring。
#   net_sgt 来自东财 MUTUAL_TYPE=001 = 沪股通；net_hgt 来自 003 = 深股通 —— adata 把两者写反了。
_NORTH_RENAME = {
    "net_sgt": "net_sh_connect", "buy_sgt": "buy_sh_connect", "sell_sgt": "sell_sh_connect",
    "net_hgt": "net_sz_connect", "buy_hgt": "buy_sz_connect", "sell_hgt": "sell_sz_connect",
    "net_tgt": "net_total", "buy_tgt": "buy_total", "sell_tgt": "sell_total",
}
_NORTH_AMT_COLS = list(_NORTH_RENAME.values())


# ===========================================================================
# 状态 / 验活（与 data/tdx_source.py 同契约）
# ===========================================================================
def state() -> dict:
    """当前验活结论（**不触发任何网络探测**，但会读 6h 落盘缓存）。

    ★2026-10-04 修正：原实现只回进程内 `_STATE` ⇒ 新进程里 `state()` 恒为
      `{'ok': False, 'why': '', 'channel': ''}`，看起来像「通道挂了」，而实际只是「本进程还没探过」。
      现改为**未探测过就先读落盘缓存**（纯本地 IO、零网络），缓存也没有才回 false 并注明「未探测」。
    """
    if not _STATE["checked"]:
        c = _read_cache()
        if c is not None:
            _STATE.update({"checked": True, "ok": c[0], "channel": c[2], "from_cache": True,
                           "why": (c[1] + "（6h 内缓存结论）") if c[1] else "（6h 内缓存结论）"})
        else:
            _STATE["why"] = "本进程尚未探测，且无有效落盘缓存（调用 adata_alive() 触发）"
    return {"ok": _STATE["ok"], "why": _STATE["why"], "channel": _STATE.get("channel", ""),
            "from_cache": _STATE.get("from_cache", False)}


def _read_cache():
    """读探活缓存 → (ok, why, channel) / None（过期或坏文件）。"""
    try:
        d = json.loads(PROBE_CACHE.read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts", 0)) >= PROBE_TTL:
            return None
        return bool(d.get("ok")), str(d.get("why") or ""), str(d.get("channel") or "")
    except Exception:                                                          # noqa: BLE001
        return None


def _write_cache(ok: bool, why: str, channel: str, table=None) -> None:
    """落盘验活结论（6h）。table 为 --probe 的逐能力结果，仅供人看，不参与判定。"""
    try:
        PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ts": time.time(), "ok": bool(ok), "why": why, "channel": channel,
                   "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        if table is not None:
            payload["last_probe"] = table
        PROBE_CACHE.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:                                                          # noqa: BLE001
        pass


def _adata():
    """惰性 import adata（导入失败 → None，绝不影响调用方）。"""
    try:
        import adata
        return adata
    except Exception:                                                          # noqa: BLE001
        return None


def adata_alive(force: bool = False) -> bool:
    """adata 通道是否**真能取数**（进程内缓存 + 落盘 6h 缓存）。

    ★为什么不是「import 成功就算活」：adata 是个聚合包，import 从不失败，
      但本机实测有 11 条端点直接抛异常、7 条返回 0 行（见模块 docstring 矩阵）。
      故这里**真发一次请求**并看行数。
    ★验活顺序（从便宜到贵，任一成功即判活）：
      1. `hot_concept_20_ths` —— 同花顺 20 行 / 实测 ~0.3s（最便宜的网络真取数）；
      2. `stock_lifting_last_month` —— 同花顺 HTML 158 行 / ~0.25s（另一个上游，交叉兜底）；
      3. `trade_calendar` —— **本地 CSV 缓存**，只能证明「包本身可用」，故 channel 记为
         `calendar-local` 并在 why 里**明说网络未验证**（不粉饰成「通道正常」）。
    """
    if _STATE["checked"] and not force:
        return _STATE["ok"]
    _STATE["checked"] = True
    if not force:
        c = _read_cache()
        if c is not None:
            _STATE["ok"], _STATE["why"], _STATE["channel"] = c[0], c[1], c[2]
            _STATE["why"] = (c[1] + "（6h 内缓存结论）") if c[1] else ""
            _STATE["from_cache"] = True
            return c[0]

    mod = _adata()
    if mod is None:
        _STATE.update({"ok": False, "channel": "",
                       "why": "adata 未安装或 import 失败（本机解释器应为 DSHQuant/.venv）"})
        _write_cache(False, _STATE["why"], "")
        return False

    # 1) 同花顺热门概念（20 行，最便宜的真网络取数）
    try:
        df = mod.sentiment.hot.hot_concept_20_ths(plate_type=1)
        if df is not None and len(df) > 0:
            _STATE.update({"ok": True, "channel": "ths-dq",
                           "why": "同花顺热门概念 %d 行（dq.10jqka.com.cn）" % len(df)})
            _write_cache(True, _STATE["why"], "ths-dq")
            return True
    except Exception as e:                                                     # noqa: BLE001
        last = "hot_concept_20_ths: %s: %s" % (type(e).__name__, str(e)[:70])
    else:
        last = "hot_concept_20_ths 返回 0 行"
    # 2) 同花顺解禁（另一个上游端点）
    try:
        df = mod.sentiment.stock_lifting_last_month()
        if df is not None and len(df) > 0:
            _STATE.update({"ok": True, "channel": "ths-xsjj",
                           "why": "同花顺解禁 %d 行（data.10jqka.com.cn；热门概念端点异常：%s）"
                                  % (len(df), last)})
            _write_cache(True, _STATE["why"], "ths-xsjj")
            return True
    except Exception as e:                                                     # noqa: BLE001
        last += "；stock_lifting: %s: %s" % (type(e).__name__, str(e)[:70])
    # 3) 交易日历（可能命中包内本地 CSV → 只能证明包可用，不能证明网络通）
    try:
        df = mod.stock.info.trade_calendar()
        if df is not None and len(df) > 0:
            _STATE.update({"ok": True, "channel": "calendar-local",
                           "why": "仅交易日历可取（%d 行，可能来自包内本地 CSV）——★网络能力未验证；"
                                  "上游异常：%s" % (len(df), last)})
            _write_cache(True, _STATE["why"], "calendar-local")
            return True
    except Exception as e:                                                     # noqa: BLE001
        last += "；trade_calendar: %s: %s" % (type(e).__name__, str(e)[:70])

    _STATE.update({"ok": False, "channel": "", "why": "adata 全部验活端点失败：%s" % last})
    _write_cache(False, _STATE["why"], "")
    return False


# ===========================================================================
# 内部工具
# ===========================================================================
def _num(x):
    """转 float；None/空/非数值 → None（SQLite 存 NULL）。"""
    if x is None:
        return None
    try:
        v = float(str(x).strip())
        return v if v == v else None
    except (TypeError, ValueError):
        return None


# ★最后一次被吞掉的异常（按能力名）。为什么留这个：契约要求「取不到返回 None」，
#   但**吞掉异常不等于可以吞掉原因** —— `--probe` 与运维排障必须能看到真因
#   （如「push2 被重置」vs「缺包内 json 资源」是完全不同的处置）。只存最近一次，不累积、不落盘。
_LAST_ERR: dict = {}


def _guard(fn):
    """把任何异常吞成 None —— 契约「取不到返回 None，绝不抛异常」的唯一实现点。"""
    def _inner(*a, **kw):
        try:
            return fn(*a, **kw)
        except Exception as e:                                                 # noqa: BLE001
            _LAST_ERR[fn.__name__] = "%s: %s" % (type(e).__name__, str(e)[:160])
            return None
    return _inner


def _norm_north(df):
    """★北向唯一口径点：纠正列名 + `0`→NULL + `disclosed` 标记。

    为什么必须集中在这里：这两个坑（列名互换、断点后 0 是假的）**任何一个调用方漏做一次，
    就会产出方向相反的信号**，而信号错方向是不会报错的。故只此一份。

    规则：
      1. 列名映射见 `_NORTH_RENAME`（`net_sgt`＝沪股通 → `net_sh_connect`；`net_hgt`＝深股通 → `net_sz_connect`）。
      2. `trade_date >= 断点`（默认 2024-08-19）**且** 9 个金额列**全为 0** → 金额置 NULL、`disclosed=0`。
         ★保留了「全 0」这个额外条件（不是只看日期）：万一上游恢复披露（出现非零），自动认回有效。
      3. `trade_date` 去重、**按升序**返回（adata 原始是**倒序**，最新在前 —— 直接喂给回测会时间倒流）。
    """
    if df is None or len(df) == 0:
        return None
    import pandas as pd
    cfg = _cfg()
    cutoff = str(cfg.get("north_disclosed_cutoff") or "2024-08-19")
    d = df.rename(columns=_NORTH_RENAME).copy()
    if "trade_date" not in d.columns:
        return None
    d["trade_date"] = d["trade_date"].astype(str).str[:10]
    for c in _NORTH_AMT_COLS:
        if c not in d.columns:
            d[c] = None
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.drop_duplicates(subset=["trade_date"], keep="first").sort_values("trade_date")
    all_zero = d[_NORTH_AMT_COLS].abs().fillna(0).sum(axis=1) == 0
    undisclosed = (d["trade_date"] >= cutoff) & all_zero
    d.loc[undisclosed, _NORTH_AMT_COLS] = None
    d["disclosed"] = (~undisclosed).astype(int)
    cols = ["trade_date"] + _NORTH_AMT_COLS + ["disclosed"]
    return d[cols].reset_index(drop=True)


# ===========================================================================
# 能力函数（全部「取不到 → None」，绝不抛异常）
# ===========================================================================
def latest_trade_date(year=None):
    """最近一个「已收盘/已排定」交易日 `YYYY-MM-DD`；取不到 → None。

    ★2026-10-04 为什么必须有这个函数：热榜/解禁是**当日快照**，落库要写 `as_of`（快照交易日）。
      国庆长假（2026-10-01~10-08 休市）里用**系统日期 2026-10-04** 当 as_of 会把数据写进错误分区
      （实测榜单内容其实是 2026-09-30 的：`hot_rank_100_ths` 首行 002242 九阳股份 change_pct=10.0352，
      bars.db `002242.SZ` 2026-09-30 的 `pct_chg`=10.04 —— 吻合；000678 同口径 9.9829 vs 9.98）。
      本函数取「**<= 今天** 的最近一个 `trade_status==1` 的行」，实测 2026-10-04 → **2026-09-30**。
    ★它与 `sector.db::trading_calendar`（由 bars.db 派生、无未来日期）互补：adata 这份是**深交所官方
      交易日历**、含未来（实测含到 2026-12-31 的排定表），故长假期间也能正确定位上一个交易日。
    """
    mod = _adata()
    if mod is None:
        return None
    try:
        import pandas as pd
        df = mod.stock.info.trade_calendar(year=year) if year else mod.stock.info.trade_calendar()
        if df is None or len(df) == 0:
            return None
        d = df.copy()
        d["trade_date"] = pd.to_datetime(d["trade_date"])
        today = datetime.today().date()
        f = d[(d["trade_date"].dt.date <= today) & (d["trade_status"] == 1)]
        if len(f) == 0:
            return None
        return f.loc[f["trade_date"].idxmax(), "trade_date"].strftime("%Y-%m-%d")
    except Exception:                                                          # noqa: BLE001
        return None


@_guard
def official_trade_calendar(year=None):
    """深交所官方交易日**排定表**（含未来排定日）→ `list[(YYYYMMDD, 0|1)]`；取不到 → None。

    ★2026-10-04 E 组新增。与 `latest_trade_date()`（上一函数）的分工**必须写清**：
      · 本函数给**全表**（覆盖范围由上游决定，实测 2026 全年），是
        `data/trade_calendar.py` 的官方通道（判「某天是不是交易日 / 区间内有哪些交易日」）；
      · `latest_trade_date()` 只回答「<= 今天 的最近一个 `trade_status==1`」，
        `data/fetch_hot_rank.py:19` 等在用它做 `as_of` —— **不要动它的语义**。
    实测（★2026-10-04 16:4x 本机，`D:\\...\\_tmp` 探针）：
      `year=None` → **365 行 / 2026-01-01~2026-12-31 / `trade_status=1` 共 242 天 / 2.04s**；
      2026-10-01~10-07 `trade_status=0`（国庆休市）、**2026-10-08 = 1（复市首日）**、
      2026-09-25（中秋）= 0、2026-12-28~31 = 1。
    ★为什么不直接靠 adata 包内 CSV：`adata/stock/cache/calendar/__init__.py:years` 只列到 2025，
      `year=2026` 不在其中 ⇒ 走 `__calendar_szse()` 的 **12 次 HTTP**（`szse.cn monthList`）。
      路径虽慢但**是官方源**；且包内 `2026.csv`（365 行）与 HTTP 结果逐日一致（本机实测）⇒ 交叉可信。
    ★取不到（未装包 / 网络不通 / 空表）→ **None，绝不抛异常**（本模块契约：调用方按 None 降级）。
    """
    mod = _adata()
    if mod is None:
        return None
    try:
        import pandas as pd
        df = mod.stock.info.trade_calendar(year=int(year) if year else None)
        if df is None or len(df) == 0:
            return None
        d = df.copy()
        d["trade_date"] = pd.to_datetime(d["trade_date"])
        d["trade_status"] = pd.to_numeric(d["trade_status"], errors="coerce")
        out = [(t.strftime("%Y%m%d"), int(s)) for t, s in
               zip(d["trade_date"], d["trade_status"]) if s == s]      # s==s 过滤 NaN（不 fillna(0)）
        return out or None
    except Exception:                                                          # noqa: BLE001
        return None


@_guard
def north_flow(start: str | None = None):
    """北向资金日频（沪股通/深股通/合计，单位**元**）→ DataFrame / None。

    列：`trade_date, net_sh_connect, buy_sh_connect, sell_sh_connect, net_sz_connect,
        buy_sz_connect, sell_sz_connect, net_total, buy_total, sell_total, disclosed`
    ★列名**不是** adata 原始的 `net_hgt/net_sgt` —— 那两个名字是反的，详见模块 docstring「口径纠正 1」。
    ★`2024-08-19` 起上游不再披露净买入额，这些行金额为 **NULL** 且 `disclosed=0`（**不是 0**）。
      消费方必须先 `disclosed==1` 过滤，否则用 `fillna(0)` 会把「不披露」当成「零流入」。
    ★返回**按日期升序**（adata 原始是倒序）。
    ★实测：start="2017-01-01" → 2270 行 / 2017-01-03~2026-09-30 / 2.6s（2026-10-04 07:48）。
    """
    cfg = _cfg()
    if not start:
        start = str(cfg.get("north_history_start") or "2017-01-01")
    mod = _adata()
    if mod is None:
        return None
    return _norm_north(mod.sentiment.north.north_flow(start_date=str(start)[:10]))


@_guard
def north_flow_min():
    """北向当日**分时** → DataFrame / None（列：trade_time, net_sh_connect, net_sz_connect,
    net_total, disclosed）。

    ★★只登记为「实时通道已停供」，**不要拿它做日更资产**：
      实测 2026-10-04 返回 241 行（09:30~15:00），但三个金额列**非零行 = 0**（全 0）。
      与日线断点同因（监管取消披露，上游返 null）；且该端点还有第二数据源（同花顺 hexin）兜底，
      两路都空 ⇒ 停供。故本函数把「整表全 0」判为 `disclosed=0` 并把金额置 NULL。
    """
    mod = _adata()
    if mod is None:
        return None
    df = mod.sentiment.north.north_flow_min()
    if df is None or len(df) == 0:
        return None
    import pandas as pd
    d = df.rename(columns={"net_sgt": "net_sh_connect", "net_hgt": "net_sz_connect",
                           "net_tgt": "net_total"}).copy()
    cols = [c for c in ("trade_time", "net_sh_connect", "net_sz_connect", "net_total") if c in d.columns]
    d = d[cols].copy()
    amt = [c for c in cols if c != "trade_time"]
    for c in amt:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    all_zero = d[amt].abs().fillna(0).sum(axis=1) == 0
    d.loc[all_zero, amt] = None
    d["disclosed"] = (~all_zero).astype(int)
    d["trade_time"] = d["trade_time"].astype(str)
    return d.reset_index(drop=True)


@_guard
def hot_rank_ths():
    """同花顺热股榜（100 行，当日快照）→ DataFrame / None。

    列：`rank, stock_code, short_name, change_pct, hot_value, pop_tag, concept_tag`
    ★`hot_value` 上游是**字符串**（如 "40395.0"）⇒ 本层已转 float；`pop_tag` 是「3天3板」这类连板标签。
    ★快照式：漏一天即永久缺口，不可回补。
    """
    mod = _adata()
    if mod is None:
        return None
    df = mod.sentiment.hot.hot_rank_100_ths()
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    for c in ("rank", "change_pct", "hot_value"):
        if c in d.columns:
            d[c] = d[c].map(_num)
    for c in ("stock_code", "short_name", "pop_tag", "concept_tag"):
        if c in d.columns:
            d[c] = d[c].astype(str)
    return d[["rank", "stock_code", "short_name", "change_pct", "hot_value",
              "pop_tag", "concept_tag"]].reset_index(drop=True)


@_guard
def pop_rank_east():
    """东财股吧人气榜（100 行，当日快照）→ DataFrame / None。

    列：`rank, stock_code, short_name, price, change, change_pct`
    ★★本机**不可靠**（尽力项）：它内部是**两跳** —— ①`emappdata` 取榜单（实测 200 / 100 行，正常）
      ②`push2.eastmoney.com/api/qt/ulist.np/get` 补价格。第②跳在 2026-10-04 07:48/07:52 连续 4 次
      `RemoteDisconnected`（换浏览器 UA/Referer 也一样）⇒ 与本仓既有「东财 push2his 被限速」同风控面。
      调用方不要把它放进必需链；取不到 → None（本函数已按契约吞异常）。
    """
    mod = _adata()
    if mod is None:
        return None
    df = mod.sentiment.hot.pop_rank_100_east()
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    for c in ("rank", "price", "change", "change_pct"):
        if c in d.columns:
            d[c] = d[c].map(_num)
    for c in ("stock_code", "short_name"):
        if c in d.columns:
            d[c] = d[c].astype(str)
    return d[["rank", "stock_code", "short_name", "price", "change",
              "change_pct"]].reset_index(drop=True)


@_guard
def hot_concept_ths(plate_type: int = 1):
    """同花顺热门概念/行业（20 行，当日快照）→ DataFrame / None。

    列：`rank, concept_code, concept_name, change_pct, hot_value, hot_tag`
    plate_type: 1=概念（默认）2=行业。`hot_value` 上游为字符串，已转 float。
    ★快照式，漏一天即永久缺口。
    """
    mod = _adata()
    if mod is None:
        return None
    df = mod.sentiment.hot.hot_concept_20_ths(plate_type=plate_type)
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    for c in ("rank", "change_pct", "hot_value"):
        if c in d.columns:
            d[c] = d[c].map(_num)
    for c in ("concept_code", "concept_name", "hot_tag"):
        if c in d.columns:
            d[c] = d[c].astype(str)
    return d[["rank", "concept_code", "concept_name", "change_pct", "hot_value",
              "hot_tag"]].reset_index(drop=True)


@_guard
def lifting_last_month():
    """限售解禁（同花顺「最近一个月」，含**未来**解禁日）→ DataFrame / None。

    列：`stock_code, short_name, lift_date, volume, amount, ratio, price`
      volume=解禁股数(股) / amount=解禁金额(元) / ratio=占总股本(%) / price=最新价(元)
    ★上游同花顺 `data.10jqka.com.cn/market/xsjj/...`（HTML 表格 + cookie 解析）⇒ **独立于东财**。
    ★★边界：**只给最近一个月（且含未来）→ 快照式，漏一天即永久缺口，不可回补历史**。
      实测窗口 2026-10-08~2026-11-04（即全部为**未来**解禁，属前瞻数据）。
    ★口径：`ratio` / `price` 上游是**字符串**（"0.03" / "17.22"）⇒ 已转 float，
      下游别拿字符串做比较（`"0.03" > "0.8"` 为 True 是字符串比较的经典坑）。
    """
    mod = _adata()
    if mod is None:
        return None
    df = mod.sentiment.stock_lifting_last_month()
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    for c in ("volume", "amount", "ratio", "price"):
        if c in d.columns:
            d[c] = d[c].map(_num)
    for c in ("stock_code", "short_name", "lift_date"):
        if c in d.columns:
            d[c] = d[c].astype(str)
    return d[["stock_code", "short_name", "lift_date", "volume", "amount",
              "ratio", "price"]].reset_index(drop=True)


@_guard
def mine_clearance(code: str):
    """通达信扫雷/风险点（单票）→ DataFrame / None。

    列：`stock_code, short_name, score, f_type, s_type, t_type, reason`（score 越低风险项越多）。
    ★上游 `page3.tdx.com.cn:7615/.../bxb/json/{code}.json`（通达信），零鉴权、独立于东财/同花顺。
    ★边界：上游对部分票（尤其退市/改名）返回结构不齐，adata 会 `AttributeError`
      （`name.endswith` 里 name 为 None）→ 本层吞成 None。别把它当成「无风险」，
      None 与「暂无风险项」是两件事。
    """
    mod = _adata()
    if mod is None:
        return None
    n = str(code).split(".")[0].zfill(6)
    df = mod.sentiment.mine.mine_clearance_tdx(n)
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    if "score" in d.columns:
        d["score"] = d["score"].map(_num)
    return d.reset_index(drop=True)


# ===========================================================================
# --probe 自检入口
# ===========================================================================
# 「必需」＝本次交付承诺能落地的能力，任一失败则退出码 1；
# 「尽力」＝上游风控面/包本身的波动项，失败**如实标红并说明原因**，但不影响退出码
#          （若把它算进退出码，探针就会随东财风控面随机红绿，失去「可复算」的意义）。
_PROBE_SPEC = [
    ("交易日历→as_of", True, "最近一个 <= 今天的交易日（落库分区用）", "latest_trade_date"),
    ("north_flow", True, "北向日频（列名已纠正/断点转 NULL）", "north_flow"),
    ("north_flow_min", False, "北向分时（实测全 0＝实时通道已停供）", "north_flow_min"),
    ("hot_rank_ths", True, "同花顺热股榜 100", "hot_rank_ths"),
    ("hot_concept_ths", True, "同花顺热门概念 20", "hot_concept_ths"),
    ("pop_rank_east", False, "东财人气榜 100（第二跳 push2 被重置）", "pop_rank_east"),
    ("lifting_last_month", True, "限售解禁（同花顺，含未来）", "lifting_last_month"),
    ("mine_clearance", False, "通达信扫雷（600519）", "mine_clearance"),
]


def probe(as_json: bool = False) -> int:
    """逐能力真跑一次，打印 `能力 | ok/fail | 行数 | 耗时 | 错误`；返回退出码 0/1。"""
    # ★先跑一次验活，把 ok/why/**channel** 填好再逐能力探针 —— 否则本次 `_write_cache`
    #   会把 6h 缓存里的 channel 覆盖成空串（`state()` 出现 ok=True 但 channel='' 的自相矛盾）。
    adata_alive(force=not _STATE.get("channel"))
    rows = []
    for name, required, why, fn_name in _PROBE_SPEC:
        t0 = time.time()
        try:
            fn = globals()[fn_name]
            out = fn() if fn_name != "mine_clearance" else fn("600519")
            dt = time.time() - t0
            # ★latest_trade_date 返回的是**字符串**，不能 len() 它（会把 '2026-09-30' 数成 10 行）
            n = 1 if isinstance(out, str) else (len(out) if out is not None else 0)
            ok = out is not None and n > 0
            if isinstance(out, str):
                note = "as_of=%s" % out
            elif ok:
                note = ""
            else:
                note = "返回 None／0 行；上游原因：%s" % _LAST_ERR.get(fn_name, "（无异常，返回空）")
            # north_flow_min 是「能取到但整表全 0」的典型：ok 但必须标出「停供」这个事实
            if ok and fn_name in ("north_flow_min",):
                if "disclosed" in out.columns and int(out["disclosed"].sum()) == 0:
                    note = "取到 %d 行但 disclosed 全 0 ⇒ 实时通道已停供（不是「净流入=0」）" % n
        except Exception as e:                                                 # noqa: BLE001
            dt = time.time() - t0
            ok, n, note = False, 0, "%s: %s" % (type(e).__name__, str(e)[:120])
        rows.append({"cap": name, "ok": bool(ok), "rows": int(n), "sec": round(dt, 2),
                     "required": bool(required), "note": note, "what": why})
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        print("能力 | ok/fail | 行数 | 耗时 | 错误")
        for r in rows:
            print("%s | %s | %d | %.2fs | %s" % (r["cap"], "ok" if r["ok"] else "fail",
                                                 r["rows"], r["sec"], r["note"]))
        bad_req = [r["cap"] for r in rows if r["required"] and not r["ok"]]
        bad_opt = [r["cap"] for r in rows if not r["required"] and not r["ok"]]
        if bad_opt:
            print("[说明] 尽力项红：%s —— 属上游风控面/包本身波动，不计入退出码；真因见上表「错误」列。"
                  % "、".join(bad_opt))
        print("[结果] required_ok=%d/%d required_fail=%d best_effort_fail=%d"
              % (sum(1 for r in rows if r["required"] and r["ok"]),
                 sum(1 for r in rows if r["required"]), len(bad_req), len(bad_opt)))
    # ★缓存里 ok 用「必需项是否全绿」判定（探针的唯一权威结论），
    #   但 why/channel 保留验活结论 —— 两者回答的是不同问题（「通道通不通」vs「各能力行不行」）。
    _write_cache(not bad_req,
                 "probe: required_ok=%d/%d required_fail=%s；%s"
                 % (sum(1 for r in rows if r["required"] and r["ok"]),
                    sum(1 for r in rows if r["required"]), bad_req or "无",
                    _STATE.get("why", "")),
                 _STATE.get("channel", ""),
                 table=[{k: r[k] for k in ("cap", "ok", "rows", "sec", "required")} for r in rows])
    return 1 if bad_req else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="adata 统一取数层自检/状态")
    ap.add_argument("--probe", action="store_true", help="逐能力真跑并打印 ok/行数/耗时/错误")
    ap.add_argument("--json", action="store_true", help="与 --probe 同用：输出 JSON")
    ap.add_argument("--alive", action="store_true", help="只跑验活并打印状态")
    args = ap.parse_args()
    if args.probe:
        return probe(as_json=args.json)
    if args.alive:
        adata_alive(force=True)
    print("[状态] " + json.dumps(state(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
