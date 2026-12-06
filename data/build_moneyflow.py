# -*- coding: utf-8 -*-
"""data/build_moneyflow.py — 资金流向看板数据层

把三层原始数据聚合成「资金流向」页面直接可用的表（借鉴市场主流股票软件的资金流向面板，
以及 GitHub Dr-Liu23/CapitalPulse 的「行业板块 + 个股」资金流看板形态）：

  · 个股资金流   data/cache/moneyflow.db::moneyflow_daily（新浪 MoneyFlow / 东财 push2his）
  · 成交额       data/cache/bars.db::daily_bar（adjust='none'，用于算主力净占比）
  · 行业分类     data/cache/ths_sector_pool.json（★2026-10-01 起＝**同花顺行业**：
                 881xxx 行业 90 个 + 884xxx 细分行业 230 个，由 scripts/build_ths_sector_pool.py 产出；
                 可用 config::avg_price.sector_source=sw 切回申万池 data/cache/sector_pool.json）
  · 实时板块资金流 东财 push2 clist（行业/概念/地域 × 今日/5日/10日，含超大/大/中/小四档）

产出 data/cache/moneyflow_board.db：

  mf_market_daily(date, main_net, xlarge_net, amount, net_ratio, pct, n_stocks, n_up, n_down, built_at)
      全A 每日资金流（主力净额 / 特大单净额 / 成交额 / 主力净占比 % / 涨跌幅 / 纳入只数 / 涨跌家数）
  mf_sector_daily(date, sector, level, name, parent, main_net, xlarge_net, amount, net_ratio,
                  pct, n_stocks, built_at)
      行业每日资金流；同花顺真源下 level='l1' 的 sector＝881xxx.TI（同花顺行业）、
      level='l2' 的 sector＝884xxx.TI（同花顺细分行业）；申万真源下为 'L1-<名>' / 801xxx.SI
  mf_stock_daily(date, code, name, l1, l1_name, l2, l2_name, main_net, xlarge_net, amount,
                 net_ratio, close, pct, built_at)
      个股每日资金流（**仅保留最近 --recent 个交易日**，供排行/连续净流入用，避免库过大）
  mf_board_snapshot(ts, trade_date, board_type, period, rank, code, name, chg, main_net, main_pct,
                    super_net, large_net, mid_net, small_net, leader)
      东财板块资金流**快照**（每次抓取一行一板块；逐日累积即成历史）
  mf_meta(k, v)

★口径与坑（血泪）：
  1. **净占比自己算**：`Σ主力净额 ÷ Σ成交额 × 100`。**不要用源里的 main_ratio**——
     新浪 `ratioamount` 是**小数**(-0.1755 = -17.55%)、东财是**百分数**(4.53)，两源单位不同，
     混用必错。自算口径与源无关，且与主流软件定义一致。
  2. **`ind_net`（新浪 cate_na）是"该股所属行业的净额"，同行业所有个股都是同一个值**，
     绝不能对个股求和（会按成分股数量翻倍）。仅在 --diag 里当**独立交叉校验**用。
  3. `sina_turnover`（新浪 turnover）是**换手率×10000（万分比）**，不是成交额，不可当成交额用。
  4. 新浪只有 `netamount`(主力) 与 `r0_net`(特大单)，**没有大/中/小单**；
     东财 push2his 个股五档在本机被 IP 级风控（RemoteDisconnected）。
     ⇒ 个股/行业维度只有「主力 + 特大单」两档，页面须如实标注，不伪造四档。
     东财 **板块** clist 可用 ⇒ 板块维度有四档（超大/大/中/小）。

用法：
    python data/build_moneyflow.py                     # 增量（已最新则秒退）
    python data/build_moneyflow.py --rebuild           # 全量重建
    python data/build_moneyflow.py --recent 0          # ★个股明细回到数据起点（与大盘/行业层同起点）
    python data/build_moneyflow.py --snapshot          # 只抓东财板块资金流快照
    python data/build_moneyflow.py --diag              # 覆盖/校验诊断
    python data/build_moneyflow.py --no-snapshot       # 跳过网络抓取
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from data.cache import CACHE_DIR as CACHE  # noqa: E402  库路径统一走规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）

BOARD_DB = CACHE / "moneyflow_board.db"
MF_DB = CACHE / "moneyflow.db"
BARS_DB = CACHE / "bars.db"
BASIC_DB = CACHE / "stock_basic.db"

# 口径版本：★行业真源或聚合口径变化必须 +1（build() 检测到版本不同会整表重算）
#   v1（2026-09-30）：首个版本（行业＝申万一级 L1-<名> / 申万二级 801xxx.SI）
#   v2（2026-10-01）：行业真源切**同花顺行业**（881xxx 行业 90 个 + 884xxx 细分行业 230 个）
SCHEMA_VER = "2"
DEFAULT_START = "2015-01-01"
#: 当日纳入股票数低于「参考中位数」的该比例 → 判为覆盖不足（首发爬坡 / 抓取半途中断），整日丢弃
MIN_COVER_RATIO = 0.30
#: 参考中位数只按"像样的交易日"统计，避免被 3 行的残日拉低
REF_MIN_STOCKS = 1000
DEFAULT_RECENT = 400          # mf_stock_daily 保留的交易日数

# ── ★2026-10-04 D5：比率列口径常量（写库方与 data_contract.RATIO_UNITS 共用同一份声明）──
# 本库 `mf_market_daily/mf_sector_daily/mf_stock_daily.net_ratio` 的**声明口径 = 百分数**。
# 与之对照：`moneyflow.db::moneyflow_daily.main_ratio` 是**小数**（新浪 ratioamount）。
# 实测对拍（只读，date=2026-09-30，两表按 code 配对 n=4,772）：
#     median(mf_stock_daily.net_ratio / moneyflow_daily.main_ratio) = 99.999789  ⇒ 差 100×
# ⇒ 消费方在把两表合起来之前必须用 data_contract.ratio_to_fraction() 归一。
# 为什么写库时**保留百分数**、不改写成小数：net_ratio 已入库 546 万行（全为百分数），
# 只把新写的行改成小数会让**同一列内混两种口径**（比"两表不同口径"更危险、更难发现）。
RATIO_UNIT = "percent"
NET_RATIO_SCALE = 100.0 if RATIO_UNIT == "percent" else 1.0


def _cfg() -> dict:
    """读 `config/params.yaml` 的 `moneyflow` 段（缺文件 / 无 yaml 库 / 段缺失 → {}，不崩）。

    配置真源：`config/params.yaml`（模板见 `params.yaml.example` 的 moneyflow 段）。
    缺省值写在代码里（见各函数签名），配置文件缺失不影响运行。
    """
    p = Path(_ROOT) / "config" / "params.yaml"
    if not p.exists():
        return {}
    try:
        import yaml
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        c = d.get("moneyflow") or {}
        return c if isinstance(c, dict) else {}
    except Exception:
        return {}


def _log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ────────────────────────── 只读连接（同 build_avg_price 的降级链） ──────────────────────────
# ★R46：immutable 候选必须过 data/ro_connect.py 守卫（唯一判据来源）；
#   import 失败（脚本目录不在 sys.path 等）时**不做 immutable 尝试**（保守）。
try:
    from data.ro_connect import ro_suffixes as _ro_suffixes
except Exception:                                            # pragma: no cover
    def _ro_suffixes(_db, **_kw):
        return ("?mode=ro", ""), "ro_connect 不可用 ⇒ 不做 immutable 尝试"


def _connect_read(path) -> sqlite3.Connection:
    p = str(path).replace("\\", "/")
    last = None
    # ★R46：immutable 候选走 ro_connect 守卫（原为硬编码三级回退）
    for uri in tuple((f"file:{p}{_s}" if _s else p) for _s in _ro_suffixes(p)[0]):
        try:
            con = sqlite3.connect(uri, uri=uri.startswith("file:"), timeout=30)
            con.execute("SELECT 1")
            return con
        except Exception as e:                                   # pragma: no cover
            last = e
    raise RuntimeError(f"无法打开 {path}（只读）：{last}")


def _connect_write(path) -> sqlite3.Connection:
    # ★2026-11-17：与 build_etf_nt.py / tick.db 同款事故 —— `moneyflow_board.db` 被云盘
    #   变成占位（dehydrated：属性 RecallOnDataAccess）时，`sqlite3.connect` 直接抛
    #   `sqlite3.OperationalError: disk I/O error`。日链里表现为
    #   「✗ 资金流向看板（资金页） 失败 (exit=1, 677s)」—— 677 秒是它**先重试/读源库**的时间，
    #   最后还是死在建库这一步；整链因此 status=failed、DailyRetry 整夜重跑。
    #   这类失败是"数据文件不在本地"，重跑多少轮都好不了 ⇒ 按设计内「本轮跳过」rc=6，
    #   与 params.yaml → daily_pipeline.step_policy 的 tolerate_exit 对齐，并打印真因。
    try:
        from data.ro_connect import cloud_placeholder
        _why = cloud_placeholder(path)
    except Exception:                                                # noqa: BLE001
        _why = ""
    if _why:
        print("[mf] ★%s\n[mf] → 本轮跳过（rc=6，设计内：数据文件不可用，不是脚本失败）" % _why)
        raise SystemExit(6)
    con = sqlite3.connect(str(path), timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


# ────────────────────────── 表结构 ──────────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS mf_market_daily(
  date TEXT PRIMARY KEY, main_net REAL, xlarge_net REAL, amount REAL,
  net_ratio REAL, pct REAL, n_stocks INTEGER, n_up INTEGER, n_down INTEGER, built_at TEXT);
CREATE TABLE IF NOT EXISTS mf_sector_daily(
  date TEXT, sector TEXT, level TEXT, name TEXT, parent TEXT,
  main_net REAL, xlarge_net REAL, amount REAL, net_ratio REAL, pct REAL,
  n_stocks INTEGER, built_at TEXT, PRIMARY KEY(date, sector));
CREATE INDEX IF NOT EXISTS idx_mfs_sector ON mf_sector_daily(sector, date);
CREATE INDEX IF NOT EXISTS idx_mfs_date ON mf_sector_daily(date, main_net);
CREATE TABLE IF NOT EXISTS mf_stock_daily(
  date TEXT, code TEXT, name TEXT, l1 TEXT, l1_name TEXT, l2 TEXT, l2_name TEXT,
  main_net REAL, xlarge_net REAL, amount REAL, net_ratio REAL, close REAL, pct REAL,
  built_at TEXT, PRIMARY KEY(date, code));
CREATE INDEX IF NOT EXISTS idx_mfst_date ON mf_stock_daily(date, main_net);
CREATE TABLE IF NOT EXISTS mf_board_snapshot(
  ts TEXT, trade_date TEXT, board_type TEXT, period TEXT, rank INTEGER,
  code TEXT, name TEXT, chg REAL, main_net REAL, main_pct REAL,
  super_net REAL, large_net REAL, mid_net REAL, small_net REAL, leader TEXT,
  PRIMARY KEY(ts, board_type, period, code));
CREATE INDEX IF NOT EXISTS idx_mfb_lookup ON mf_board_snapshot(board_type, period, ts);
CREATE TABLE IF NOT EXISTS mf_meta(k TEXT PRIMARY KEY, v TEXT);
"""


def init_db(con: sqlite3.Connection) -> None:
    con.executescript(_DDL)
    con.commit()


# ────────────────────────── 行业映射（复用 build_avg_price，唯一真源） ──────────────────────────
def load_sectors() -> dict:
    """→ {code: (l1键, l1名, l2键, l2名)}；键与均价板块页**同源同键**

    ★2026-10-01 起真源＝同花顺行业（data/cache/ths_sector_pool.json）：
        l1键 = 官方 881 指数代码（如 881121.TI），l1名 = 同花顺行业名
        l2键 = 官方 884 指数代码（如 884090.TI），l2名 = 同花顺细分行业名
      切回申万（config::avg_price.sector_source=sw）时 l1键 = 'L1-<申万一级名>'、l2键 = 801xxx。
    键取自 build_avg_price.load_sector_map（两页共用同一套板块键，前端零硬编码）。
    """
    from data.build_avg_price import load_sector_map
    sm = load_sector_map(include_bj=True)
    if not sm:
        return {}
    out = {}
    l1_list = sm.get("l1_list") or []
    l2_list = sm["l2_list"]
    for code, i2 in sm["l2_id"].items():
        s2 = l2_list[i2]
        i1 = sm["l1_id"].get(code, -1)
        if 0 <= i1 < len(l1_list):
            x1 = l1_list[i1]
            l1_key = str(x1.get("code") or ("L1-" + x1["name"]))
            l1_name = x1["name"]
        else:
            l1_key, l1_name = "L1-" + s2["parent"], s2["parent"]
        out[code] = (l1_key, l1_name, s2["code"], s2["name"])

    # ★一级独有（2026-10-01）：同花顺有 27 个行业**没有细分指数**（白酒/中药/证券/保险/游戏…），
    #   涉及 870 只股票——它们只该进 l1（一级）聚合，不进 l2（细分）聚合。缺这一步，
    #   这 870 只（含贵州茅台等）会在资金页整块消失（既不在 l1 也不在 l2）。
    for code, i1 in sm["l1_id"].items():
        if code in out or not (0 <= i1 < len(l1_list)):
            continue
        x1 = l1_list[i1]
        out[code] = (str(x1.get("code") or ("L1-" + x1["name"])), x1["name"], "", "")
    return out


def sector_pool_info() -> dict:
    """当前行业真源信息（label / 池文件名 / asof / 层级标签），供 meta 与页面口径说明用。"""
    try:
        from data.build_avg_price import load_sector_map
        sm = load_sector_map(include_bj=True) or {}
        return {"source": sm.get("source") or "", "label": sm.get("label") or "行业",
                "pool_file": sm.get("pool_file") or "—", "asof": sm.get("asof") or "",
                "levels": sm.get("level_labels") or {},
                "n_l1": sm.get("n_l1") or 0, "n_l2": sm.get("n_l2") or 0}
    except Exception:
        return {}


def load_names() -> dict:
    if not BASIC_DB.exists():
        return {}
    try:
        con = _connect_read(BASIC_DB)
        d = {r[0]: (r[1] or "") for r in con.execute("SELECT code, name FROM stock_basic")}
        con.close()
        return d
    except Exception:
        return {}


# ────────────────────────── 成交额（按 code 走索引扫一遍，内存里按日/行业累加） ──────────────────────────
def collect_amounts(bars, codes, start, recent_dates, sec_map, only_dates=None):
    """→ (amt_mkt, amt_sec, amt_stk, amt_n, amt_sec_n)

    · amt_mkt{date:金额} / amt_sec{(date,sector):金额}：覆盖全部历史（只存"日 × 行业"两维，内存小）
    · amt_stk{(date,code):金额}：**只保留最近若干交易日**（个股排行要逐股成交额算净占比）
    · amt_n{date:int} / amt_sec_n{(date,sector):int}：**成交额可得只数**——
      ★用于覆盖率闸门：bars.db 的 amount 会缺损（实测 2026-09-23/28 只有 1760/5578 只），
      此时 Σ主力净额(全量分子) ÷ Σ成交额(部分分母) 会把净占比**显著高估**。
      故只在该覆盖率达标时才输出净占比，否则留空（宁缺毋假）。
    · ★R721 `only_dates`：增量入库时只读**本轮要写的那几天**（原来每轮把 2015 起全历史
      18.7M 行按 5,700 只逐只重扫 ⇒ 光这一步就吃掉几百秒，而其中 99% 的日期根本不会重写）。
    """
    amt_mkt, amt_sec, amt_stk, amt_n, amt_sec_n = {}, {}, {}, {}, {}
    recent = set(recent_dates)
    _only = sorted(set(only_dates or ()))
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        sm = sec_map.get(code)
        q = ("SELECT date, amount FROM daily_bar WHERE code=? AND adjust='none' "
             "AND date>=? AND amount IS NOT NULL")
        p: list = [code, start]
        if _only:
            q += " AND date IN (%s)" % ",".join("?" * len(_only))
            p += _only
        for r in bars.execute(q, p):
            d, a = r[0], r[1]
            if a is None:
                continue
            amt_mkt[d] = amt_mkt.get(d, 0.0) + a
            amt_n[d] = amt_n.get(d, 0) + 1
            if sm is not None:
                for key in (sm[0], sm[2]):
                    k = (d, key)
                    amt_sec[k] = amt_sec.get(k, 0.0) + a
                    amt_sec_n[k] = amt_sec_n.get(k, 0) + 1
            if d in recent:
                amt_stk[(d, code)] = a
        if i % 1500 == 0:
            _log(f"  成交额 {i}/{len(codes)}（{time.time() - t0:.0f}s）")
    return amt_mkt, amt_sec, amt_stk, amt_n, amt_sec_n


# ────────────────────────── 主聚合 ──────────────────────────
def plan_incremental(keep, recent_dates, have_m, have_s, have_k,
                     refresh_days=3, full=False):
    """★R721 纯函数：算出「本轮要写哪些日期」→ (need_m, need_s, need_k, refresh_set)。

    · full=True（或表结构版本变了）⇒ 全量：三层都按库内应有区间全算；
    · 否则只算**库内缺失的日期** + **最近 `refresh_days` 天**（吸收源端迟到的修订）；
    · 三层各按自己的覆盖算（大盘/行业/个股可能不同步——历史上就出现过只补个股层的场景）。
    抽成纯函数是为了让守卫能直接断言（不联网、不碰库）。
    """
    keep = list(keep)
    recent_dates = list(recent_dates)
    if full:
        return keep, keep, recent_dates, set()
    rfd = int(refresh_days or 0)
    refresh = set(keep[-rfd:]) if rfd > 0 else set()
    need_m = [d for d in keep if d not in have_m or d in refresh]
    need_s = [d for d in keep if d not in have_s or d in refresh]
    need_k = [d for d in recent_dates if d not in have_k or d in refresh]
    return need_m, need_s, need_k, refresh


def build(start=None, end=None, rebuild=False, recent=None,
          with_snapshot=True, min_cover_ratio=None, verbose=True,
          snapshot_seconds: float | None = 300.0, refresh_days: int = 3) -> dict:
    t0 = time.time()
    cfg = _cfg()
    start = start or cfg.get("start") or DEFAULT_START
    end = end or cfg.get("end")
    # ★recent=0 是**合法值**（＝全部交易日），不能被 `or` 吞掉 → 必须逐级判 None
    _cfg_recent = cfg.get("recent")
    recent = int(recent if recent is not None
                 else (_cfg_recent if _cfg_recent is not None else DEFAULT_RECENT))
    mcr = float(min_cover_ratio if min_cover_ratio is not None
                else (cfg.get("min_cover_ratio") or MIN_COVER_RATIO))
    if not MF_DB.exists():
        return {"ok": False, "error": f"缺 {MF_DB}（先跑 data/migration/p11_moneyflow.py）"}
    if not BARS_DB.exists():
        return {"ok": False, "error": f"缺 {BARS_DB}"}

    sec_map = load_sectors()
    _sp = sector_pool_info()
    names = load_names()
    mf = _connect_read(MF_DB)
    bars = _connect_read(BARS_DB)

    # 待算日期 = 资金流库里 >= start 的全部交易日
    all_dates = [r[0] for r in mf.execute(
        "SELECT DISTINCT date FROM moneyflow_daily WHERE date>=? ORDER BY date", (start,))]
    if end:
        all_dates = [d for d in all_dates if d <= end]
    if not all_dates:
        mf.close(); bars.close()
        return {"ok": False, "error": "moneyflow 库无数据"}

    # ── 覆盖率门槛：先按"像样的交易日"求参考中位数，再丢弃覆盖不足的日（含尾部残日） ──
    daily_n = dict(mf.execute(
        "SELECT date, COUNT(*) FROM moneyflow_daily WHERE date>=? GROUP BY date", (start,)))
    ref_pool = sorted(v for k, v in daily_n.items() if v >= REF_MIN_STOCKS)
    ref = ref_pool[len(ref_pool) // 2] if ref_pool else 0
    floor = max(50, int(ref * mcr))
    keep = [d for d in all_dates if daily_n.get(d, 0) >= floor]
    dropped = [d for d in all_dates if d not in set(keep)]
    if verbose:
        _log(f"[mf] 参考中位纳入 {ref} 只 → 门槛 {floor} 只｜交易日 {len(all_dates)} 个，"
             f"保留 {len(keep)}，丢弃 {len(dropped)}"
             + (f"（{dropped[0]}~{dropped[-1]} 等覆盖不足日）" if dropped else ""))
    if not keep:
        mf.close(); bars.close()
        return {"ok": False, "error": "无满足覆盖率门槛的交易日"}

    recent_dates = keep if recent <= 0 else keep[-recent:]   # ★recent<=0 = 全部保留日（个股明细回到数据起点）
    # 参与聚合的个股清单（有资金流 >= start 的）
    codes = [r[0] for r in mf.execute(
        "SELECT DISTINCT code FROM moneyflow_daily WHERE date>=?", (start,))]
    if verbose:
        _log(f"[mf] 个股 {len(codes)} 只｜成交额扫描中…")

    # ══════════════════ ★R721：**增量入库** ══════════════════
    # 事故：`config/params.yaml::moneyflow.recent = 0`（＝保留全部历史）⇒ 每天把 **12.3M 行**
    #   个股资金流（2015 起全历史）整表 `INSERT OR REPLACE` 重写一遍 ⇒ 数据源软件的日链
    #   `data/build_moneyflow.py` 连续三天 `✗ 超时（>1200s）`（11-27 更早是 exit 1），
    #   而其中真正新增的只有"最后 1 个交易日"。
    # 改法：先读现有覆盖，只算「库缺失的日期 + 最近 refresh_days 天（吸收源端迟到的修订）」；
    #   表结构版本变了或 --rebuild 时仍走全量（保留原来的"清表重建"语义）。
    _prev_ver, have_m, have_s, have_k = None, set(), set(), set()
    if BOARD_DB.exists() and not rebuild:
        try:
            _c0 = _connect_read(BOARD_DB)
            try:
                _prev_ver = dict(_c0.execute("SELECT k, v FROM mf_meta")).get("schema_ver")
            except sqlite3.Error:
                _prev_ver = None
            if _prev_ver == SCHEMA_VER:
                have_m = {r[0] for r in _c0.execute("SELECT date FROM mf_market_daily")}
                have_s = {r[0] for r in _c0.execute("SELECT DISTINCT date FROM mf_sector_daily")}
                have_k = {r[0] for r in _c0.execute("SELECT DISTINCT date FROM mf_stock_daily")}
            _c0.close()
        except Exception as _e:                                  # noqa: BLE001 —— 探测失败就退回全量
            if verbose:
                _log(f"[mf] 增量探测失败（{type(_e).__name__}: {_e}）⇒ 本轮全量")
            _prev_ver, have_m, have_s, have_k = None, set(), set(), set()
    _full = bool(rebuild) or _prev_ver != SCHEMA_VER
    need_m, need_s, need_k, _refresh = plan_incremental(
        keep, recent_dates, have_m, have_s, have_k,
        refresh_days=refresh_days, full=_full)
    need_all = sorted(set(need_m) | set(need_s) | set(need_k))
    if verbose:
        _log(f"[mf] 入库模式={'全量(rebuild/换版本)' if _full else '增量'}"
             f"｜库内已有 {len(have_m)}/{len(have_s)}/{len(have_k)} 日（大盘/行业/个股）"
             f"｜本轮待写 {len(need_m)}/{len(need_s)}/{len(need_k)} 日"
             + (f"（含最近 {len(_refresh)} 日刷新）" if _refresh else ""))
    if not need_all:
        mf.close(); bars.close()
        if verbose:
            _log("[mf] 库已是最新（无缺失日期）⇒ 不重写任何行")
        return {"ok": True, "mode": "incremental", "written_days": 0, "noop": True,
                "days": len(keep), "range": f"{keep[0]}~{keep[-1]}", "elapsed": round(time.time() - t0, 1)}

    amt_mkt, amt_sec, amt_stk, amt_n, amt_sec_n = collect_amounts(
        bars, codes, start, need_all, sec_map,
        only_dates=None if _full else need_all)

    # ── 逐日聚合 ──
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    market_rows, sector_rows, stock_rows = [], [], []
    _need_m, _need_s, _need_k = set(need_m), set(need_s), set(need_k)
    unknown_sec = 0
    for i, d in enumerate(need_all, 1):
        m_main = m_x = 0.0
        n = n_up = n_down = 0
        pct_sum = 0.0
        pct_n = 0
        secs = {}                       # sector_key -> [main, xlarge, n, pct_sum, pct_n, level, name, parent]
        for code, main_net, xl, pct, close in mf.execute(
                "SELECT code, main_net, xlarge_net, pct, close FROM moneyflow_daily WHERE date=?", (d,)):
            main_net = main_net or 0.0
            xl = xl or 0.0
            m_main += main_net
            m_x += xl
            n += 1
            if pct is not None:
                if pct > 0:
                    n_up += 1
                elif pct < 0:
                    n_down += 1
                pct_sum += pct
                pct_n += 1
            sm = sec_map.get(code)
            if sm is None:
                unknown_sec += 1
            else:
                l1, l1n, l2, l2n = sm
                for key, lvl, nm, par in ((l1, "l1", l1n, ""), (l2, "l2", l2n, l1n)):
                    if not key:          # ★l2='' = 该股所属行业没有细分指数 → 只进 l1
                        continue
                    a = secs.get(key)
                    if a is None:
                        a = secs[key] = [0.0, 0.0, 0, 0.0, 0, lvl, nm, par]
                    a[0] += main_net
                    a[1] += xl
                    a[2] += 1
                    if pct is not None:
                        a[3] += pct
                        a[4] += 1
            if d in _need_k:
                l1, l1n, l2, l2n = sm if sm else ("", "", "", "")
                a_stk = amt_stk.get((d, code))
                stock_rows.append((d, code, names.get(code, ""), l1, l1n, l2, l2n,
                                   main_net, xl, a_stk,
                                   (main_net / a_stk * NET_RATIO_SCALE) if a_stk else None,
                                   close, pct, now))
        m_amt = amt_mkt.get(d, 0.0)
        # ★成交额覆盖率闸门：只数不足 80% 时不出净占比（分子全量、分母部分 → 会高估）
        m_ok = n > 0 and amt_n.get(d, 0) >= 0.8 * n
        if d in _need_m:
            market_rows.append((d, m_main, m_x, m_amt if m_ok else None,
                                (m_main / m_amt * NET_RATIO_SCALE) if (m_ok and m_amt) else None,
                                (pct_sum / pct_n) if pct_n else None,
                                n, n_up, n_down, now))
        if d in _need_s:
            for key, a in secs.items():
                s_amt = amt_sec.get((d, key), 0.0)
                s_ok = a[2] > 0 and amt_sec_n.get((d, key), 0) >= 0.8 * a[2]
                sector_rows.append((d, key, a[5], a[6], a[7], a[0], a[1], s_amt if s_ok else None,
                                    (a[0] / s_amt * NET_RATIO_SCALE) if (s_ok and s_amt) else None,
                                    (a[3] / a[4]) if a[4] else None, a[2], now))
        if verbose and i % 200 == 0:
            _log(f"  聚合 {i}/{len(need_all)} 日（{time.time() - t0:.0f}s）")

    # 个股收盘价已在主循环里一并取出（不需要二次扫库）
    mf.close(); bars.close()

    # ── 写库 ──
    con = _connect_write(BOARD_DB)
    init_db(con)
    stored_ver = dict(con.execute("SELECT k, v FROM mf_meta")).get("schema_ver")
    # ★R721：写侧再确认一次"是否全量"（探测阶段的 `_full` 与写侧读到版本必须一致；
    #   任一侧说全量就按全量走 —— 宁可多写一次，也不留下"半新半旧"的库）。
    _full = bool(_full or rebuild or stored_ver != SCHEMA_VER)
    # ★R559（业主需求「校验合格再入库」）：★**删除前**先判"本轮到底有没有数据"。
    #   原实现：rebuild/换版本时先 DELETE 三张表、再 INSERT；若本轮 rows 为空
    #   （上游不可用/解析失败），会变成"清表后什么都不写"——
    #   紧随其后的 market_rows[0][0] 还会 IndexError ⇒ **表被清空 + 进程崩溃**，
    #   这是最坏的静默数据丢失形态。⇒ 空则**直接拒绝**，保留现有数据。
    #   ★R721：增量模式下"本轮没新行"是**正常状态**（库已最新），不是错误。
    if _full and not (market_rows or sector_rows or stock_rows):
        _log("  ✗ 全量模式下 market/sector/stock 三层全为空 ⇒ 拒绝清表（保留现有数据）")
        raise SystemExit("★入库前校验失败：本轮无任何数据，拒绝清表且不写库")
    if _full:
        for t in ("mf_market_daily", "mf_sector_daily", "mf_stock_daily"):
            con.execute(f"DELETE FROM {t}")
    con.executemany("INSERT OR REPLACE INTO mf_market_daily VALUES (?,?,?,?,?,?,?,?,?,?)", market_rows)
    con.executemany("INSERT OR REPLACE INTO mf_sector_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", sector_rows)
    con.executemany("INSERT OR REPLACE INTO mf_stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", stock_rows)
    try:
        _n_sec_all = con.execute("SELECT COUNT(DISTINCT sector) FROM mf_sector_daily").fetchone()[0]
    except sqlite3.Error:
        _n_sec_all = len({r[1] for r in sector_rows})
    con.executemany("INSERT OR REPLACE INTO mf_meta(k, v) VALUES (?,?)", [
        ("schema_ver", SCHEMA_VER), ("built_at", now),
        # ★R721：大盘层覆盖口径来自 `keep`（增量时 market_rows 可能只有几天，不能用首末行当区间）
        ("market_start", keep[0]), ("market_end", keep[-1]),
        ("n_days", str(len(keep))), ("n_sectors", str(_n_sec_all)),
        ("incremental", "0" if _full else "1"),
        ("refresh_days", str(int(refresh_days or 0))),
        ("last_written_days", str(len(need_all))),
        ("stock_recent_days", str(len(recent_dates))),
        # ★2026-10-01 个股明细层的实际窗口（recent=0 时 = 与大盘/行业层同起点）：
        #   页面按这两个键如实标注"个股排行覆盖到哪一天"，不在前端编造区间。
        ("stock_start", (recent_dates[0] if recent_dates else "")),
        ("stock_end", (recent_dates[-1] if recent_dates else "")),
        ("min_cover_ratio", str(mcr)), ("cover_floor", str(floor)),
        ("dropped_dates", str(len(dropped))),
        ("formula", "主力净占比 = Σ主力净额 ÷ Σ成交额 × 100%（自算，不用源 main_ratio：两源单位不同）"),
        # ★2026-10-04 D5：把口径**写进库内元数据**，让"差 100×"这件事在库里就能查到，
        #   而不是靠人读注释（消费方应调 data_contract.ratio_to_fraction()）。
        ("ratio_unit", RATIO_UNIT),
        ("ratio_note", "net_ratio 口径=百分数；moneyflow.db::moneyflow_daily.main_ratio=小数，"
                       "实测中位比 99.999789（2026-09-30, n=4,772）⇒ 合表前必须归一"),
        ("price_source", "moneyflow.db::moneyflow_daily（新浪 MoneyFlow；东财 push2his 本机被风控）"),
        ("amount_source", "bars.db::daily_bar(adjust='none').amount 成交额"),
        ("sector_source", f"{_sp.get('label') or '行业'}（{_sp.get('pool_file') or '—'}，"
                          f"asof {_sp.get('asof') or '—'}）"),
        ("sector_source_key", str(_sp.get("source") or "")),
        ("sector_level_labels", json.dumps(_sp.get("levels") or {}, ensure_ascii=False)),
        ("tier_note", "个股/行业维度仅有「主力+特大单」两档（新浪无大/中/小单）；"
                      "东财板块快照有四档（超大/大/中/小）"),
    ])
    con.commit()
    # ★2026-10-04 D5 口径自检：抽样验证"写进去的 net_ratio 确实符合声明口径 RATIO_UNIT"。
    #   防的是"有人把写入改成小数、却忘了同步改口径常量/契约"这类**静默**漂移
    #   （本仓已有两表差 100× 的先例）。有界抽样 200 行，不扫全表。失败**如实抛错**。
    _bad = []
    try:
        _sm = con.execute(
            "SELECT net_ratio, main_net, amount FROM mf_stock_daily "
            "WHERE net_ratio IS NOT NULL AND amount IS NOT NULL AND amount<>0 LIMIT 200").fetchall()
        _bad = [r for r in _sm if abs(r[0] - (r[1] or 0.0) / r[2] * NET_RATIO_SCALE) > 1e-6]
        if verbose:
            _log(f"[mf] 口径自检：net_ratio={RATIO_UNIT}，抽样 {len(_sm)} 行，异常 {len(_bad)} 行")
    except sqlite3.Error as _e:
        _log(f"[mf] 口径自检跳过（{_e}）")
    n_snap = _snapshot_into(con, verbose, budget_seconds=snapshot_seconds) if with_snapshot else 0
    # ★2026-11-29 R719：建库收尾**必须** checkpoint(TRUNCATE)，别把 WAL 留给读侧付账。
    #   事故现场（实测）：12.3M 行一次大批量写入后，`moneyflow_board.db-wal` 留在磁盘上
    #   = **2.88GB（与库文件同尺寸）**且从未截断 ⇒ 之后**每一个**只读连接 open 都要回放 WAL
    #   （实测 2.2~2.8s/次）；`load_sectors_list(None)` 的 GROUP BY 由 0.3s 涨到 **18s**
    #   ⇒ `/api/live/moneyflow` 单请求 **27s**（库 mtime 一变缓存即失效，每次重建后又慢一轮）
    #   ⇒ 健康扫描 15s 探测**超时** ⇒ 「API /api/live/moneyflow → 0」恒红、整轮 rc=1。
    #   手感化修复（2026-11-29 21:07 就地 checkpoint）：open 2.2s→**0.00s**、
    #   cold 27.3s→**5.1s**、warm **0.01s**、HTTP 11.2s→**0.56s**。
    try:
        _ck = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if verbose:
            _log(f"[mf] WAL checkpoint(TRUNCATE): busy={_ck[0]} log={_ck[1]} done={_ck[2]}")
    except sqlite3.Error as _e:                                  # pragma: no cover
        _log(f"[mf] WAL checkpoint 跳过（{_e}）")
    con.close()
    if _bad:
        raise RuntimeError(f"net_ratio 与声明口径 {RATIO_UNIT} 不一致（样例 {_bad[:2]}）"
                           f"⇒ 拒绝以错误口径落库；请同步更新 RATIO_UNIT 与 data_contract.RATIO_UNITS")
    out = {"ok": True, "mode": ("full" if _full else "incremental"),
           "days": len(keep), "written_days": len(need_all),
           "written_dates": (need_all[0] + "~" + need_all[-1]) if len(need_all) > 1 else (need_all[0] if need_all else ""),
           "market_rows": len(market_rows),
           "sector_rows": len(sector_rows), "stock_rows": len(stock_rows),
           "dropped_days": len(dropped),
           "range": f"{keep[0]}~{keep[-1]}",
           "unknown_sector_rows": unknown_sec, "snapshot_rows": n_snap,
           "elapsed": round(time.time() - t0, 1)}
    if verbose:
        _log(f"[mf] 完成（{out['mode']}）：库覆盖 {out['days']} 日 {out['range']}｜本轮写 "
             f"{out['written_days']} 日（大盘 {out['market_rows']:,} 行 / 行业 {out['sector_rows']:,} 行 / "
             f"个股 {out['stock_rows']:,} 行）｜板块快照 {n_snap}｜{out['elapsed']}s")
    return out


def _sector_asof() -> str:
    return str((sector_pool_info() or {}).get("asof") or "")


# ────────────────────────── 东财板块资金流快照 ──────────────────────────
_BOARD_FS = {"industry": "m:90+t:2", "concept": "m:90+t:3", "region": "m:90+t:1"}
_BOARD_PERIOD = {                       # period -> (排序fid, 主力净额, 主力净占比, 涨跌幅, 领涨股)
    "today": ("f62", "f62", "f184", "f3", "f204"),
    "5d": ("f164", "f164", "f165", "f109", "f257"),
    "10d": ("f174", "f174", "f175", "f160", None),
}


def fetch_board(board_type: str, period: str, top_n: int = 200, asc: bool = False) -> tuple:
    """东财 push2 clist 板块资金流 → (total, [{rank, code, name, chg, main_net, main_pct, 四档, leader}])

    ★可用性：`clist` 时通时不通（2026-09-30 实测：连续请求约 10 次后整个 IP 被
      RemoteDisconnected，退避重试也无效，需等限流窗口过去）。故本函数**只当尽力而为的增强**，
      失败由调用方容忍；资金流看板的核心数据来自本地 moneyflow.db，不依赖东财。
    ★方向：`po=1` 降序（净流入榜）、`po=0` 升序（净流出榜）。**两个方向都要抓**，
      否则只有流入榜、流出榜全空。
    """
    from data.sync_astock_data import http_get
    import urllib.parse
    fid, f_main, f_pct, f_chg, f_leader = _BOARD_PERIOD[period]
    fields = ["f12", "f14", f_chg, f_main, f_pct] + ([f_leader] if f_leader else [])
    if period == "today":
        fields += ["f66", "f72", "f78", "f84"]      # 超大/大/中/小单净额
    q = {"pz": str(min(top_n, 500)), "pn": "1", "po": "0" if asc else "1", "np": "1",
         "fltt": "2", "invt": "2", "fid": fid, "fs": _BOARD_FS[board_type],
         "fields": ",".join(dict.fromkeys(fields))}
    url = "https://push2.eastmoney.com/api/qt/clist/get?" + urllib.parse.urlencode(q)
    raw = http_get(url, "https://quote.eastmoney.com/", timeout=25, throttle_em=True)
    d = (json.loads(raw.decode("utf-8", "ignore")).get("data") or {})
    out = []
    for x in (d.get("diff") or []):
        out.append({"code": str(x.get("f12") or ""), "name": str(x.get("f14") or ""),
                    "chg": _fnum(x.get(f_chg)), "main_net": _fnum(x.get(f_main)),
                    "main_pct": _fnum(x.get(f_pct)),
                    "super_net": _fnum(x.get("f66")), "large_net": _fnum(x.get("f72")),
                    "mid_net": _fnum(x.get("f78")), "small_net": _fnum(x.get("f84")),
                    "leader": str(x.get(f_leader) or "") if f_leader else ""})
    return int(d.get("total") or 0), out


def _fnum(v):
    if v is None or v == "-" or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _snapshot_into(con: sqlite3.Connection, verbose: bool = True, types=None, periods=None,
                   budget_seconds: float | None = None) -> int:
    """抓东财板块资金流快照并入库（逐日累积即成历史）。返回写入行数。

    每个 (板块类型, 周期) 抓**两个方向**（降序=净流入榜 / 升序=净流出榜），按 code 去重后
    统一按主力净额降序编号 rank，保证页面「流入榜 + 流出榜」两端都可用。
    抓取失败**不抛错**：能拿到多少写多少，并把可用性记进 mf_meta 供页面提示。

    ★2026-11-27 R701：新增 **`budget_seconds` 总预算**（默认 300 s，见 `--snapshot-seconds`）。
      现场：`资金流向看板` 这一步在 11-27 20:40:31 启动后 **3600 s 超时**，而同一脚本今天
      手工复跑（-u，无并发）只用 **653.8 s** —— 差的那一小时全在**板块快照**这段网络等待上：
      4 类板块 × 3 周期 × 2 方向 = **24 次串行请求**，每次 `http_get(timeout=25)` + 2.5 s 间隔，
      东财 push2 一限流就是「每次都等满超时再 RemoteDisconnected」 ⇒ 24 × (重试×25+2.5) 无上限。
      快照本身是**尽力而为的增强**（核心数据来自本地 moneyflow.db），不该拖垮整步 ⇒ 用总预算封顶，
      超预算就跳过剩余 (类型,周期) 并如实打印跳过了几对。
    """
    types = types or list(_BOARD_FS)
    periods = periods or list(_BOARD_PERIOD)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    trade_date = datetime.now().strftime("%Y-%m-%d")
    n = 0
    ok_pairs, bad_pairs, totals = [], [], {}
    _t_snap = time.time()
    _pairs_total = len(types) * len(periods)
    _pairs_done = 0
    _budget_hit = False
    for bt in types:
        for pd_ in periods:
            if budget_seconds and (time.time() - _t_snap) > float(budget_seconds):
                _budget_hit = True
                if verbose:
                    _log(f"  [快照] 预算 {budget_seconds:.0f}s 用尽 ⇒ 跳过剩余 "
                         f"{_pairs_total - _pairs_done} 对（东财限流；快照属增强数据，不阻塞看板）")
                break
            _pairs_done += 1
            got = {}
            total = 0
            for asc in (False, True):
                try:
                    total_, rows = fetch_board(bt, pd_, asc=asc)
                    total = total or total_
                    for r in rows:
                        if r["code"]:
                            got[r["code"]] = r
                except Exception as e:
                    if verbose:
                        _log(f"  [快照] {bt}/{pd_} {'升序' if asc else '降序'} 失败："
                             f"{type(e).__name__} {str(e)[:60]}")
                time.sleep(2.5)                    # 东财限流敏感：宁可慢，别把 IP 打封
            if not got:
                bad_pairs.append(f"{bt}/{pd_}")
                continue
            rows = sorted(got.values(), key=lambda x: -(x["main_net"] or 0))
            totals[f"{bt}/{pd_}"] = total or len(rows)
            con.executemany(
                "INSERT OR REPLACE INTO mf_board_snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(ts, trade_date, bt, pd_, i, r["code"], r["name"], r["chg"],
                  r["main_net"], r["main_pct"], r["super_net"], r["large_net"],
                  r["mid_net"], r["small_net"], r["leader"]) for i, r in enumerate(rows, 1)])
            con.commit()
            n += len(rows)
            ok_pairs.append(f"{bt}/{pd_}({len(rows)})")
            if verbose:
                _log(f"  [快照] {bt}/{pd_} → {len(rows)} 个板块（全市场 {total or '?'}）")
        if _budget_hit:
            break
    # ★全失败时**不要**覆盖既有成功记录（表里的历史快照仍在，页面读的是表里的 MAX(ts)）
    if ok_pairs:
        con.executemany("INSERT OR REPLACE INTO mf_meta(k, v) VALUES (?,?)", [
            ("board_snapshot_ts", ts),
            ("board_snapshot_ok", ",".join(ok_pairs)),
            ("board_snapshot_fail", ",".join(bad_pairs)),
            ("board_snapshot_totals", json.dumps(totals, ensure_ascii=False)),
            ("board_snapshot_note",
             "东财 push2 clist 板块资金流；该端点时通时不通（连续请求后 IP 会被 RemoteDisconnected），"
             "故为**尽力而为**的增强数据，非核心依赖。每对(类型,周期)抓降序+升序两个方向并入榜。"),
        ])
    else:
        con.execute("INSERT OR REPLACE INTO mf_meta(k, v) VALUES (?,?)",
                    ("board_snapshot_lastfail", f"{ts} 全部失败（{len(bad_pairs)} 对）"))
    con.commit()
    return n


# ────────────────────────── 读取接口（供 deck/live_api 用） ──────────────────────────
def _board_con() -> sqlite3.Connection:
    return _connect_read(BOARD_DB)


def load_meta() -> dict:
    if not BOARD_DB.exists():
        return {}
    try:
        con = _board_con()
        d = {str(k): str(v) for k, v in con.execute("SELECT k, v FROM mf_meta")}
        con.close()
        return d
    except Exception:
        return {}


def load_market(start=None, end=None) -> list:
    con = _board_con()
    q = "SELECT date, main_net, xlarge_net, amount, net_ratio, pct, n_stocks, n_up, n_down FROM mf_market_daily"
    w, p = [], []
    if start:
        w.append("date>=?"); p.append(start)
    if end:
        w.append("date<=?"); p.append(end)
    if w:
        q += " WHERE " + " AND ".join(w)
    q += " ORDER BY date"
    rows = con.execute(q, p).fetchall()
    con.close()
    return [{"d": r[0], "main": r[1], "xl": r[2], "amt": r[3], "ratio": r[4],
             "pct": r[5], "n": r[6], "up": r[7], "down": r[8]} for r in rows]


def stock_window() -> dict:
    """个股明细层（mf_stock_daily）的实际覆盖窗口。

    ★优先读 meta 的 stock_start/stock_end（构建时写入）；老库缺这两个键时**现查兜底**——
      PK(date,code) 下 MIN/MAX 是 O(log n)（实测 ~0.6s），不至于让页面显示空白区间。
      返回 {start, end, days, recent}，days/recent 分别是实际交易日数与构建时的保留日数。
    """
    meta = load_meta()
    start, end = meta.get("stock_start"), meta.get("stock_end")
    days = None
    if not (start and end):
        try:
            con = _board_con()
            row = con.execute("SELECT MIN(date), MAX(date), COUNT(DISTINCT date) "
                              "FROM mf_stock_daily").fetchone()
            con.close()
            if row:
                start, end, days = row[0], row[1], row[2]
        except Exception:  # noqa: BLE001
            pass
    return {"start": start or "", "end": end or "", "days": days,
            "recent": meta.get("stock_recent_days") or ""}


def load_sector_rank(level="l1", date=None, period=1, limit=0) -> dict:
    """行业资金流排行：近 `period` 个交易日累计（period=1 即最新一日）"""
    con = _board_con()
    d0 = con.execute("SELECT MAX(date) FROM mf_sector_daily").fetchone()
    if not d0 or not d0[0]:
        con.close()
        return {"ok": False, "error": "资金流行业库为空"}
    date = date or d0[0]
    days = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM mf_sector_daily WHERE date<=? ORDER BY date DESC LIMIT ?",
        (date, max(1, int(period))))]
    if not days:
        con.close()
        return {"ok": False, "error": f"无 {date} 前的数据"}
    lo = min(days)
    q = ("SELECT sector, MAX(level) lv, MAX(name) nm, MAX(parent) par, SUM(main_net), SUM(xlarge_net), "
         "SUM(amount), COUNT(*) nd, MAX(n_stocks) ns "
         "FROM mf_sector_daily WHERE date>=? AND date<=? AND level=? GROUP BY sector")
    rows = con.execute(q, (lo, date, level)).fetchall()
    # 区间涨跌幅：按日等权平均涨跌幅**复利累乘**（不是简单相加；多日区间用累计收益才可比）
    ret, _nd = {}, {}
    for s, _d, p in con.execute(
            "SELECT sector, date, pct FROM mf_sector_daily WHERE date>=? AND date<=? AND level=?",
            (lo, date, level)):
        if p is None:
            continue
        a = ret.setdefault(s, [1.0, 0])
        a[0] *= (1.0 + p / 100.0)
        a[1] += 1
    # 连续净流入/流出天数（截至 date）
    streak = _streaks(con, level, date)
    con.close()
    out = []
    for r in rows:
        amt = r[6] or 0.0
        rr = ret.get(r[0])
        out.append({"sector": r[0], "level": r[1], "name": r[2], "parent": r[3],
                    "main_net": r[4], "xlarge_net": r[5], "amount": amt,
                    "net_ratio": (r[4] / amt * 100) if amt else None,
                    "pct": ((rr[0] - 1) * 100) if rr else None,
                    "n_days": r[7], "n_stocks": r[8], "streak": streak.get(r[0], 0)})
    out.sort(key=lambda x: -(x["main_net"] or 0))
    for i, x in enumerate(out, 1):
        x["rank"] = i
    return {"ok": True, "date": date, "period": int(period), "days": sorted(days),
            "rows": out[:limit] if limit else out}


def _streaks(con, level, date, lookback=30) -> dict:
    """截至 date 的连续净流入天数（正=连续流入，负=连续流出）"""
    days = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM mf_sector_daily WHERE date<=? ORDER BY date DESC LIMIT ?",
        (date, lookback))]
    if not days:
        return {}
    days = list(reversed(days))
    seq = {}
    for d, s, mn in con.execute(
            "SELECT date, sector, main_net FROM mf_sector_daily WHERE date>=? AND date<=? AND level=? "
            "ORDER BY date", (days[0], date, level)):
        seq.setdefault(s, []).append(mn or 0.0)
    out = {}
    for s, vals in seq.items():
        sign = 1 if vals[-1] > 0 else (-1 if vals[-1] < 0 else 0)
        c = 0
        if sign:
            for v in reversed(vals):
                if (v > 0) == (sign > 0) and v != 0:
                    c += 1
                else:
                    break
        out[s] = c * sign
    return out


def load_stock_rank(date=None, period=1, limit=50, order="in") -> dict:
    con = _board_con()
    d0 = con.execute("SELECT MAX(date) FROM mf_stock_daily").fetchone()
    if not d0 or not d0[0]:
        con.close()
        return {"ok": False, "error": "个股资金流库为空"}
    date = date or d0[0]
    days = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM mf_stock_daily WHERE date<=? ORDER BY date DESC LIMIT ?",
        (date, max(1, int(period))))]
    if not days:
        con.close()
        return {"ok": False, "error": f"无 {date} 前的数据"}
    lo = min(days)
    rows = con.execute(
        "SELECT code, MAX(name), MAX(l1_name), MAX(l2_name), SUM(main_net), SUM(xlarge_net), "
        "SUM(amount), MAX(close), MAX(pct) FROM mf_stock_daily "
        "WHERE date>=? AND date<=? GROUP BY code", (lo, date)).fetchall()
    con.close()
    out = []
    for r in rows:
        amt = r[6] or 0.0
        out.append({"code": r[0], "name": r[1], "l1_name": r[2], "l2_name": r[3],
                    "main_net": r[4], "xlarge_net": r[5], "amount": amt,
                    "net_ratio": (r[4] / amt * 100) if amt else None,
                    "close": r[7], "pct": r[8]})
    out.sort(key=lambda x: -(x["main_net"] or 0) if order == "in" else (x["main_net"] or 0))
    for i, x in enumerate(out, 1):
        x["rank"] = i
    return {"ok": True, "date": date, "period": int(period), "order": order, "rows": out[:limit]}


def load_board(board_type="industry", period="today", limit=0) -> dict:
    """东财板块资金流快照（最新一次抓取）。limit=0 返回全部（页面自行取流入榜/流出榜两端）。"""
    if not BOARD_DB.exists():
        return {"ok": False, "error": "板块快照库不存在"}
    con = _board_con()
    ts = con.execute("SELECT MAX(ts) FROM mf_board_snapshot WHERE board_type=? AND period=?",
                     (board_type, period)).fetchone()
    if not ts or not ts[0]:
        con.close()
        return {"ok": False, "error": "尚无板块快照",
                "hint": "跑 python data/build_moneyflow.py --snapshot"
                        "（东财该端点时通时不通，属尽力而为的增强数据）"}
    q = ("SELECT rank, code, name, chg, main_net, main_pct, super_net, large_net, mid_net, "
         "small_net, leader, trade_date FROM mf_board_snapshot "
         "WHERE board_type=? AND period=? AND ts=? ORDER BY rank")
    p = [board_type, period, ts[0]]
    if limit:
        q += " LIMIT ?"
        p.append(int(limit))
    rows = con.execute(q, p).fetchall()
    stat = con.execute(
        "SELECT COUNT(*), SUM(CASE WHEN main_net<0 THEN 1 ELSE 0 END) FROM mf_board_snapshot "
        "WHERE board_type=? AND period=? AND ts=?", (board_type, period, ts[0])).fetchone()
    con.close()
    n_all, n_neg = int(stat[0] or 0), int(stat[1] or 0)
    return {"ok": True, "ts": ts[0], "trade_date": rows[0][11] if rows else "",
            "board_type": board_type, "period": period, "total": n_all,
            "n_negative": n_neg,
            # ★只有抓到了负值才说明"升序（流出榜）"那一次也成功了，页面据此决定是否展示流出榜
            "has_outflow": n_neg > 0,
            "rows": [{"rank": r[0], "code": r[1], "name": r[2], "chg": r[3], "main_net": r[4],
                      "main_pct": r[5], "super_net": r[6], "large_net": r[7], "mid_net": r[8],
                      "small_net": r[9], "leader": r[10]} for r in rows]}


def load_sector_detail(sector, days=250) -> dict:
    """单个行业的资金流时间序列（页面点开行业看走势用）"""
    if not BOARD_DB.exists():
        return {"ok": False, "error": "资金流看板库不存在"}
    con = _board_con()
    info = con.execute("SELECT level, name, parent, MAX(n_stocks) FROM mf_sector_daily "
                       "WHERE sector=? GROUP BY level, name, parent", (sector,)).fetchone()
    rows = con.execute(
        "SELECT date, main_net, xlarge_net, amount, net_ratio, pct, n_stocks FROM mf_sector_daily "
        "WHERE sector=? ORDER BY date DESC LIMIT ?", (sector, max(1, int(days)))).fetchall()
    con.close()
    if not rows:
        return {"ok": False, "error": f"行业无数据：{sector}"}
    rows = list(reversed(rows))
    return {"ok": True, "sector": sector,
            "level": info[0] if info else "", "name": info[1] if info else sector,
            "parent": info[2] if info else "", "n_stocks": info[3] if info else None,
            "series": [{"d": r[0], "main": r[1], "xl": r[2], "amt": r[3], "ratio": r[4],
                        "pct": r[5], "n": r[6]} for r in rows]}


# ·★2026-10-07 R13：`load_sectors_list` 加**版本键缓存**。
#   实测：该函数 = **8 次 sqlite execute、约 5.1s**（`mf_sector_daily` 上 `MAX()/GROUP BY` 全表聚合），
#   而它在**每次** `/api/live/moneyflow` 请求里都要跑（`live_moneyflow` 内还会重复调用），
#   且此前**没有任何缓存** ⇒ 每开一次资金流页就白付 5s。
#   缓存键 = `BOARD_DB` 的 mtime + level：底层库重写时 mtime 变 ⇒ 自动失效（与 `_read`/
#   `live_forward` 同模式）。返回的是新构造的 list[dict]，调用方不改它。
_SECTORS_LIST_CACHE = {}


def load_sectors_list(level=None) -> list:
    """全部行业清单（供页面下拉/联动；前端不硬编码任何行业名）。

    ·★2026-10-07 R13：带版本键缓存（见函数上方说明）。
    """
    if not BOARD_DB.exists():
        return []
    try:
        _ver = BOARD_DB.stat().st_mtime
    except Exception:
        _ver = 0.0
    _hit = _SECTORS_LIST_CACHE.get(level)
    if _hit and _hit[0] == _ver:
        return _hit[1]
    con = _board_con()
    q = ("SELECT sector, MAX(level), MAX(name), MAX(parent), MAX(n_stocks), COUNT(*) "
         "FROM mf_sector_daily ")
    p = []
    if level:
        q += "WHERE level=? "
        p.append(level)
    q += "GROUP BY sector ORDER BY MAX(level), MAX(parent), MAX(name)"
    rows = con.execute(q, p).fetchall()
    con.close()
    _out = [{"sector": r[0], "level": r[1], "name": r[2], "parent": r[3],
             "n_stocks": r[4], "n_days": r[5]} for r in rows]
    if len(_SECTORS_LIST_CACHE) > 8:
        _SECTORS_LIST_CACHE.clear()          # 上限保护（level 只有少数几种取值）
    _SECTORS_LIST_CACHE[level] = (_ver, _out)
    return _out


def diag() -> dict:
    """覆盖与口径诊断（含用新浪 ind_net 交叉校验行业聚合）"""
    con = _board_con()
    out = {"meta": load_meta()}
    out["market"] = con.execute(
        "SELECT COUNT(*), MIN(date), MAX(date), MIN(n_stocks), MAX(n_stocks), "
        "SUM(CASE WHEN main_net>0 THEN 1 ELSE 0 END) FROM mf_market_daily").fetchone()
    out["sector"] = con.execute(
        "SELECT level, COUNT(DISTINCT sector), COUNT(*) FROM mf_sector_daily GROUP BY level").fetchall()
    out["stock"] = con.execute(
        "SELECT COUNT(*), COUNT(DISTINCT code), MIN(date), MAX(date) FROM mf_stock_daily").fetchone()
    out["snapshot"] = con.execute(
        "SELECT board_type, period, COUNT(*), MAX(ts) FROM mf_board_snapshot GROUP BY board_type, period"
    ).fetchall()
    # 逐年
    out["by_year"] = con.execute(
        "SELECT substr(date,1,4) y, COUNT(*), ROUND(SUM(main_net)/1e8,1) FROM mf_market_daily "
        "GROUP BY 1 ORDER BY 1").fetchall()
    # 与新浪 ind_net 交叉校验（同一天、同一行业，新浪用的是它自己的行业分类，只能看量级/方向）
    try:
        mf = _connect_read(MF_DB)
        r = mf.execute("SELECT date, COUNT(*), SUM(main_net)/1e8 FROM moneyflow_daily "
                       "WHERE date=(SELECT MAX(date) FROM mf_market_daily) GROUP BY date").fetchone()
        out["xcheck_local_stock_sum"] = r
        mf.close()
    except Exception as e:
        out["xcheck_local_stock_sum"] = f"失败 {e}"
    con.close()
    return out


# ────────────────────────── CLI ──────────────────────────
def main():
    ap = argparse.ArgumentParser(description="资金流向看板数据层")
    ap.add_argument("--start", help=f"起始日（默认配置/ {DEFAULT_START}）")
    ap.add_argument("--end", help="截止日")
    ap.add_argument("--rebuild", action="store_true", help="全量重建")
    ap.add_argument("--recent", type=int,
                    help="个股明细保留交易日数；★0 = 全部（回到数据起点，与大盘/行业层一致）")
    ap.add_argument("--snapshot", action="store_true", help="只抓东财板块资金流快照")
    ap.add_argument("--no-snapshot", action="store_true", help="跳过板块快照抓取")
    ap.add_argument("--snapshot-seconds", type=float, default=300.0,
                    help="板块快照总预算（秒，默认 300；0=不封顶。超预算跳过剩余类别/周期）")
    # ★R721：增量入库 —— 只写「库缺失的日期 + 最近 N 个交易日（吸收源端迟到的修订）」。
    #   0 = 关掉刷新（只补缺失日）；要整表重算用 --rebuild。
    ap.add_argument("--refresh-days", type=int, default=3,
                    help="增量模式下重写最近 N 个交易日以吸收源端修订（默认 3；0=不刷新）")
    ap.add_argument("--diag", action="store_true", help="输出覆盖/口径诊断")
    a = ap.parse_args()
    cfg = _cfg()
    if a.diag:
        print(json.dumps(diag(), ensure_ascii=False, indent=1, default=str))
        return 0
    if a.snapshot:
        con = _connect_write(BOARD_DB)
        init_db(con)
        n = _snapshot_into(con, budget_seconds=a.snapshot_seconds)
        # ★R719：与 build() 同款收尾 —— 快照路径也把 WAL 截断，避免读侧再付回放成本
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        con.close()
        _log(f"[mf] 快照写入 {n} 行")
        return 0
    start = a.start or cfg.get("start") or DEFAULT_START
    end = a.end or cfg.get("end")
    # ★同上：recent=0 表示"全部交易日"，不能用 or 兜底（会把 0 变成缺省 400）
    _cfg_recent = cfg.get("recent")
    recent = int(a.recent if a.recent is not None
                 else (_cfg_recent if _cfg_recent is not None else DEFAULT_RECENT))
    min_cover = float(cfg.get("min_cover_ratio") or MIN_COVER_RATIO)
    want_snap = (not a.no_snapshot) and bool(cfg.get("snapshot", True))
    _log(f"[mf] 配置：start={start} recent={recent} min_cover_ratio={min_cover} "
         f"snapshot={want_snap} snapshot_seconds={a.snapshot_seconds:.0f}"
         f"（源：config/params.yaml moneyflow 段{'有' if cfg else '无'}）")
    r = build(start, end, rebuild=a.rebuild, recent=recent,
              with_snapshot=want_snap, min_cover_ratio=min_cover,
              snapshot_seconds=a.snapshot_seconds, refresh_days=a.refresh_days)
    if not r.get("ok"):
        _log(f"[mf] 失败：{r.get('error')}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
