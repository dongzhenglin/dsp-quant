# -*- coding: utf-8 -*-
"""data/build_etf_nt.py — **ETF量化看板** 数据构建（「资金」页 /moneyflow → ETF量化看板 Tab）

功能形态参照 GitHub `kitaki-Ciallo/etf-national-tracker`（ETF 国家队量化看板）：
    · 国家队 ETF 合计**份额**变化曲线（叠加基准指数价格）
    · 持仓明细表（份额变化 / 国家队占比 / 国家队份额 / 新进标记）
    · ETF 详情（价格 + 份额双轴；十大持有人最新期 vs 上一期对比）
数据源**全部换成本机实测可达的接口**（不照搬原仓库的 PostgreSQL / AKShare 栈）：

| 维度 | 上游 | 频率 | 实测边界 |
|---|---|---|---|
| 沪市 ETF 每日份额 | 上交所 `query.sse.com.cn`（COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L） | 日频，**可按日补历史** | 2026-09-30 = **920 只**；2020-01-02 = 169 只 |
| 深市 ETF 每日份额 | 深交所 `fund.szse.cn` ShowReport（1000_lf） | 日频，**只有当日快照** | ★**必须走 http**（https 被 WAF 直接断连）⇒ 历史不可回补，只能每日留存累积 |
| 沪深 ETF 季度份额 | 东财 `fundf10.eastmoney.com/FundArchivesDatas.aspx?type=gmbd` | 季频（期末总份额+期间申购/赎回） | 实测 510300 = 71 期（2012-05-04 起）、159915 = 106 期 |
| ETF 十大持有人 | 新浪 `CaihuiFundInfoService.getFundHolder`（+ JJCYR 页取报告期清单） | 半年报/年报 | 实测 510300 报告期 2012-05-21 ~ 2025-12-31；**上游对半年报有披露延迟** |
| ETF 日线价格 | 腾讯 `web.ifzq.gtimg.cn` fqkline（前复权） | 日频 | 实测 510300 单次可回 640 根 |

★口径与边界（页面会**如实标注**，不插值、不 fillna(0)、不伪造）：
  1. 份额单位入库统一为 **份**；上交所给万份（×1e4）、深交所给万份（×1e4）、东财给亿份（×1e8）。
  2. **深市没有日频历史**：`etf_daily_share` 里深市只有「抓取当日」的行，随每日任务累积；
     因此合计份额曲线的**日频段只覆盖沪市**，深市按季频点（东财 F10）单列，两者都如实下发。
  3. 「国家队」= 十大持有人名称命中 `config/params.yaml::etf_nt.nt_keywords` 的机构
     （中央汇金/汇金资管/中国证券金融/证金/全国社保/社保基金/基本养老…）——
     这是**公募基金定期报告的披露口径**，不是实时持仓。
  4. 新进 = 国家队持有人在本报告期出现、上一报告期没有；无上一期数据时不下"新进"结论（存 NULL）。

用法：
    python data/build_etf_nt.py                    # 增量（份额补缺口 + 已识别国家队 ETF 的季度/价格/持有人）
    python data/build_etf_nt.py --discover         # 额外做**全量持有人扫描**（发现新的国家队 ETF）
    python data/build_etf_nt.py --rebuild          # 清库重建（首次建库 / 口径变更）
    python data/build_etf_nt.py --no-shares        # 跳过交易所份额抓取（只刷新季度/持有人/价格）
    python data/build_etf_nt.py --days 250         # 覆盖回溯窗口（自然日）
    python data/build_etf_nt.py --limit 40 --discover   # 小样本自测
    python data/build_etf_nt.py --diag             # 只读诊断（行数/区间/交叉校验）
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from data.cache import CACHE_DIR as CACHE  # noqa: E402  库路径统一走规范解析器

ETF_DB = CACHE / "etf_nt.db"
SECTOR_DB = CACHE / "sector.db"

#: 口径版本：份额单位 / 国家队判定口径 / 表结构变化必须 +1（build() 检测到不同会整表重算）
SCHEMA_VER = "1"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

SSE_URL = "https://query.sse.com.cn/commonQuery.do"
SSE_SQLID = "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L"
#: ★深交所**必须用 http**：https 在本机被 WAF 直接 `RemoteDisconnected`（2026-10-04 实测 3 种
#:   Referer/请求头写法全失败，同 URL 换 http 立刻 200；curl 亦然）。此处写死 http 不是笔误。
SZSE_URL = "http://fund.szse.cn/api/report/ShowReport/data"
EM_GMBD_URL = "https://fundf10.eastmoney.com/FundArchivesDatas.aspx"
SINA_HOLDER_PAGE = "https://stock.finance.sina.com.cn/fundInfo/view/FundInfo_JJCYR.php"
SINA_HOLDER_API = ("https://stock.finance.sina.com.cn/fundInfo/api/openapi.php/"
                   "CaihuiFundInfoService.getFundHolder")
TENCENT_KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
#: 腾讯**备用域**（同厂商同格式；主域被 IP 封锁时可用，2026-10-04 实测）
TENCENT_KLINE_ALT = "https://ifzq.gtimg.cn/appstock/app/fqkline/get"
#: 新浪日线（独立厂商；与腾讯前复权收盘价逐日一致，实测见 _KLINE_SOURCES 注释）
SINA_KLINE = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
              "CN_MarketData.getKLineData")

#: ★缺省关键词（配置缺失时兜底）—— 只用**全称/不可歧义**写法，理由见下方 nt_keywords() 注释。
DEFAULT_NT_KEYWORDS = ["中央汇金", "汇金资管", "中国证券金融", "全国社保", "社保基金",
                       "基本养老"]
DEFAULT_INDEX_OVERLAY = [{"code": "000300", "name": "沪深300", "market": "sh"},
                         {"code": "000905", "name": "中证500", "market": "sh"},
                         {"code": "000852", "name": "中证1000", "market": "sh"}]

_LOCK = threading.Lock()
_LAST_REQ = [0.0]


# ════════════════════════════ 配置 ════════════════════════════
def _cfg() -> dict:
    """读 `config/params.yaml` 的 `etf_nt` 段（缺文件/无 yaml 库/段缺失 → {}，不崩）。

    配置真源：`config/params.yaml`（模板见 `params.yaml.example` 的 etf_nt 段）。
    缺省值写在本文件常量里，配置缺失不影响运行。
    """
    p = Path(_ROOT) / "config" / "params.yaml"
    if not p.exists():
        return {}
    try:
        import yaml
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        c = d.get("etf_nt") or {}
        return c if isinstance(c, dict) else {}
    except Exception:
        return {}


def nt_keywords() -> list:
    """国家队持有人名称关键词（真源＝`config/params.yaml::etf_nt.nt_keywords`）。

    ★为什么必须精确（2026-10-04 全量扫描后复核，勿放宽）：
      · 裸「证金」→ 命中「嘉实**中证金**融地产ETF联接基金」「华宝**中证金**融科技ETF联接基金」
        「深圳**证金**投资管理有限公司-证金私客尊享X期私募证券投资基金」——全是假阳性；
      · 裸「养老金」→ 命中上百只企业/职业年金与商业养老金产品
        （「泰康资产丰选X号股票型养老金产品」「平安股票优选X号」…），那是商业资管产品，不是国家队。
      收紧成 6 条全称写法后，实测命中集合里只剩 中央汇金投资/资产管理、汇金资管单一资产管理计划、
      全国社保基金XX组合、基本养老保险基金XX组合、中国证券金融。
    """
    c = _cfg()
    k = c.get("nt_keywords")
    return [str(x) for x in k] if isinstance(k, list) and k else list(DEFAULT_NT_KEYWORDS)


def index_overlay() -> list:
    c = _cfg()
    v = c.get("index_overlay")
    if isinstance(v, list) and v:
        out = []
        for x in v:
            if isinstance(x, dict) and x.get("code"):
                out.append({"code": str(x["code"]), "name": str(x.get("name") or x["code"]),
                            "market": str(x.get("market") or "sh")})
        if out:
            return out
    return [dict(x) for x in DEFAULT_INDEX_OVERLAY]


def _log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ════════════════════════════ HTTP（统一节流 + 重试） ════════════════════════════
def _http(url: str, params: dict = None, headers: dict = None, timeout: int = 30,
          retries: int = 3, min_interval: float = 0.0) -> bytes:
    """GET → bytes（自动 gunzip）。连接类失败做长退避重试；仍失败**如实抛错**（不静默吞）。"""
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    last = None
    for attempt in range(max(1, retries)):
        if min_interval > 0:
            with _LOCK:
                wait = min_interval - (time.time() - _LAST_REQ[0])
                if wait > 0:
                    time.sleep(wait)
                _LAST_REQ[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Accept-Encoding": "gzip, deflate",
                "Accept": "*/*", **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
            return raw
        except Exception as e:                                   # noqa: BLE001
            last = e
            if attempt < retries - 1:
                time.sleep((1.5, 4.0, 8.0)[min(attempt, 2)])
    raise RuntimeError(f"请求失败 {url.split('?')[0]}: {type(last).__name__}: {str(last)[:160]}")


def _json(raw: bytes):
    return json.loads(raw.decode("utf-8", "replace"))


def _f(v):
    """宽松数值：去掉千分位/空白/HTML 残留；空/`—`/非数 → None（**不填 0**）。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"<[^>]+>", "", str(v)).replace(",", "").strip()
    if s.endswith("%"):          # 东财「净资产变动率」等带 % 后缀的列
        s = s[:-1].strip()
    if s in ("", "-", "--", "—", "null", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ════════════════════════════ 表结构 ════════════════════════════
_DDL = """
-- ETF 基础信息（沪+深全量；is_nt 由持有人扫描派生）
CREATE TABLE IF NOT EXISTS etf_info(
  code TEXT PRIMARY KEY,
  exchange TEXT,              -- SH / SZ
  name TEXT,
  etf_type TEXT,              -- 上交所 ETF_TYPE（单市/跨市/跨境）｜深交所 tzlb（股票基金/债券基金…）
  manager TEXT,
  listing_date TEXT,
  is_nt INTEGER,              -- 最新报告期是否含国家队持有人（1/0/NULL=未知）
  nt_holders TEXT,            -- 国家队持有人名称 JSON 数组
  nt_ratio REAL,              -- 最新报告期国家队合计占比 %
  nt_shares REAL,             -- 最新报告期国家队合计持有份额（份）
  latest_report TEXT,         -- 该 ETF 已入库的最新报告期
  updated_at TEXT
);

-- 每日份额（沪市：上交所按日归档；深市：只有抓取当日快照 ⇒ 随每日任务累积）
CREATE TABLE IF NOT EXISTS etf_daily_share(
  code TEXT, date TEXT, exchange TEXT,
  shares REAL,                -- 份
  source TEXT,
  PRIMARY KEY(code, date)
);
CREATE INDEX IF NOT EXISTS idx_eds_date ON etf_daily_share(date);
CREATE INDEX IF NOT EXISTS idx_eds_code ON etf_daily_share(code, date);

-- 季度份额（东财 F10 规模变动；沪深全覆盖，可回溯多年）
CREATE TABLE IF NOT EXISTS etf_quarter_share(
  code TEXT, report_date TEXT,
  purchase REAL,              -- 期间申购（亿份）
  redeem REAL,                -- 期间赎回（亿份）
  total_share REAL,           -- 期末总份额（亿份）
  net_asset REAL,             -- 期末净资产（亿元）
  na_chg_pct REAL,            -- 净资产变动率 %
  source TEXT,
  PRIMARY KEY(code, report_date)
);
CREATE INDEX IF NOT EXISTS idx_eqs_date ON etf_quarter_share(report_date);

-- 十大持有人（半年报/年报，按报告期）
CREATE TABLE IF NOT EXISTS etf_holder(
  code TEXT, report_date TEXT, rank INTEGER,
  holder_name TEXT, hold_amount REAL, hold_ratio REAL,
  is_nt INTEGER,
  source TEXT,
  PRIMARY KEY(code, report_date, holder_name)
);
CREATE INDEX IF NOT EXISTS idx_eh_code ON etf_holder(code, report_date);

-- ETF 日线价格（前复权；source 记录实际命中的源链节点）
CREATE TABLE IF NOT EXISTS etf_price(
  code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL,
  source TEXT,
  PRIMARY KEY(code, date)
);

-- 基准指数价格（叠加曲线用）
CREATE TABLE IF NOT EXISTS index_price(
  code TEXT, date TEXT, name TEXT, close REAL, source TEXT,
  PRIMARY KEY(code, date)
);

-- 元信息
CREATE TABLE IF NOT EXISTS etf_meta(k TEXT PRIMARY KEY, v TEXT);
"""

#: 轻量迁移：老库的表没有 source 列 → 补上（`CREATE TABLE IF NOT EXISTS` 不会改已存在的表）
_MIGRATE = [("etf_price", "source", "TEXT"), ("index_price", "source", "TEXT")]


def _migrate(con: sqlite3.Connection) -> None:
    for tbl, col, typ in _MIGRATE:
        try:
            have = {r[1] for r in con.execute(f'PRAGMA table_info("{tbl}")')}
            if col not in have:
                con.execute(f'ALTER TABLE "{tbl}" ADD COLUMN "{col}" {typ}')
        except Exception:                                        # noqa: BLE001
            pass
    con.commit()


def _connect_write(path=ETF_DB) -> sqlite3.Connection:
    # ★2026-11-16：云盘占位（dehydrated）文件读不了也写不了 —— 打开只会抛 `disk I/O error`，
    #   日链里表现为「ETF量化看板 失败 (exit=1)」⇒ 整链 status=failed ⇒ LWQuant-DailyRetry 整夜重跑。
    #   这类失败是**数据文件不在本地**，重跑多少轮都好不了。按设计内「本轮跳过」退出（rc=6，
    #   与日链 step_policy.tolerate_exit 对齐），并把真因写清楚。
    try:
        from data.ro_connect import cloud_placeholder
        _why = cloud_placeholder(path)
    except Exception:                                                # noqa: BLE001
        _why = ""
    if _why:
        print("[etf_nt] ★%s\n[etf_nt] → 本轮跳过（rc=6，设计内：数据文件不可用，不是脚本失败）" % _why)
        raise SystemExit(6)
    con = sqlite3.connect(str(path), timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def init_db(con: sqlite3.Connection) -> None:
    con.executescript(_DDL)
    con.commit()
    _migrate(con)


def _meta_set(con, k, v) -> None:
    con.execute("INSERT OR REPLACE INTO etf_meta(k,v) VALUES(?,?)",
                (k, v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)))


def load_meta() -> dict:
    """元信息 → dict（库不存在 → {}）。值里能解析成 JSON 的还原成对象。"""
    out = {}
    if not ETF_DB.exists():
        return out
    try:
        con = sqlite3.connect(f"file:{ETF_DB.as_posix()}?mode=ro", uri=True, timeout=10)
        try:
            for k, v in con.execute("SELECT k,v FROM etf_meta"):
                try:
                    out[k] = json.loads(v)
                except Exception:
                    out[k] = v
        finally:
            con.close()
    except Exception:
        return out
    return out


# ════════════════════════════ 交易日历 ════════════════════════════
def trade_days(start8: str, end8: str) -> list:
    """[start8, end8] 内的交易日（YYYYMMDD），真源＝`sector.db::trading_calendar`。

    ★只含**已收盘历史日**（该表不含未来排定日），所以不需要额外上界过滤；
      读不到日历 → 抛错（**拒绝按周日猜**，与仓内其余模块同一纪律）。
    """
    if not SECTOR_DB.exists():
        raise RuntimeError("sector.db 不存在 → 无法枚举交易日")
    con = sqlite3.connect(f"file:{SECTOR_DB.as_posix()}?mode=ro", uri=True, timeout=15)
    try:
        rows = [r[0] for r in con.execute(
            "SELECT DISTINCT date FROM trading_calendar "
            "WHERE is_trading_day=1 AND date>=? AND date<=? ORDER BY date", (start8, end8))]
    finally:
        con.close()
    if not rows:
        raise RuntimeError(f"trading_calendar 在 {start8}~{end8} 无交易日")
    return rows


def _d8_to_dash(d8: str) -> str:
    return f"{d8[:4]}-{d8[4:6]}-{d8[6:8]}"


def latest_closed_trade_date() -> str:
    """最近已收盘交易日（YYYY-MM-DD）——★R19 起**委托全仓唯一实现**。

    ·★2026-10-07 R19 修复：原实现是
      `SELECT MAX(date) FROM trading_calendar WHERE is_trading_day=1` ——
      **没有日期上界**，只靠「表里没有未来行」这个隐含假设。
      本仓自己已经把这个坑写在多处注释里（`data/trade_calendar.py:40-53`、
      `data/backfill_trading_calendar.py:80-85`）：一旦官方**排定表**（含未来日期）落进
      同一张表，`MAX(date)` 会返回**未来日**（受控复现 `20261231`，且 `is_trading_day=1`
      挡不住 —— 未来工作日本来就是 1）。
      而本函数的返回值 `end8` 直接决定**交易所份额快照的抓取窗口**
      （见下方 `end8 = latest_closed_trade_date()...`）⇒ 会去抓尚不存在日期的快照。
    ·故改为委托 `data/trade_calendar.py::latest_closed_trade_date()`（**上界写进 SQL**），
      与 `data/cnequity_source.py:158` 同源；读不到时抛错（保持本函数原有契约）。
    """
    from data.trade_calendar import latest_closed_trade_date as _canonical
    _d = _canonical()
    if not _d:
        raise RuntimeError("trading_calendar 为空 → 取不到最近交易日")
    return str(_d)


# ════════════════════════════ 上游抓取 ════════════════════════════
def fetch_sse_shares(day: str) -> list:
    """上交所 ETF 份额（万份 → 份）。day = 'YYYY-MM-DD'。

    ★条数必须等于 `pageHelp.total`：只回一部分不能当完整快照（服务端每页压到 2000 条）。
    """
    p = {"sqlId": SSE_SQLID, "STAT_DATE": day, "isPagination": "true",
         "pageHelp.pageSize": 2000, "pageHelp.pageNo": 1, "pageHelp.beginPage": 1,
         "pageHelp.cacheSize": 1, "pageHelp.endPage": 1}
    j = _json(_http(SSE_URL, p, {"Referer": "https://www.sse.com.cn/"}, timeout=40,
                    min_interval=0.25))
    res = j.get("result") if isinstance(j, dict) else None
    ph = j.get("pageHelp") if isinstance(j, dict) else None
    if not isinstance(res, list) or not isinstance(ph, dict):
        raise RuntimeError("上交所 ETF 规模接口返回结构改变")
    total = int(ph.get("total") or 0)
    if total and len(res) != total:
        raise RuntimeError(f"上交所返回 {len(res)} 条 ≠ 自报总数 {total}，结果不完整")
    out = []
    for rec in res:
        if str(rec.get("STAT_DATE")) != day:
            raise RuntimeError("上交所返回了其他日期的数据")
        code = str(rec.get("SEC_CODE") or "").strip()
        vol = _f(rec.get("TOT_VOL"))
        if not code or vol is None:
            continue
        out.append({"code": code, "exchange": "SH", "name": str(rec.get("SEC_NAME") or "").strip(),
                    "etf_type": str(rec.get("ETF_TYPE") or "").strip(),
                    "shares": vol * 1e4, "source": "sse"})
    return out


def fetch_szse_snapshot() -> tuple:
    """深交所 ETF 份额**当前快照**（万份 → 份）→ (snapshot_date, rows)。

    ★只有当日快照（`metadata.subname` = 数据日期），历史不可回补；
    ★必须 http（见 SZSE_URL 注释）；翻页时快照日期变了/页空 → 抛错（拼出来的是混快照）。
    """
    rows, page, first = [], 1, None
    while first is None or page <= first["pagecount"]:
        raw = _http(SZSE_URL, {"SHOWTYPE": "JSON", "CATALOGID": "1000_lf", "TABKEY": "tab1",
                               "selectJjlb": "ETF", "PAGENO": page},
                    {"Referer": "http://fund.szse.cn/"}, timeout=25, retries=2,
                    min_interval=0.25)
        j = _json(raw)
        t = j[0] if isinstance(j, list) and j else None
        meta = t.get("metadata") if isinstance(t, dict) else None
        data = t.get("data") if isinstance(t, dict) else None
        if not isinstance(meta, dict) or not isinstance(data, list):
            raise RuntimeError(f"深交所基金列表第 {page} 页返回结构变了（缺 metadata/data）")
        snap = {"date": str(meta.get("subname") or "").strip(),
                "pagecount": int(meta.get("pagecount") or 0),
                "recordcount": int(meta.get("recordcount") or 0)}
        if snap["pagecount"] < 1:
            raise RuntimeError("深交所 pagecount 异常")
        if first is None:
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", snap["date"]):
                raise RuntimeError(f"深交所快照日期无法识别：{snap['date']!r}")
            first = snap
        elif snap != first:
            raise RuntimeError("深交所翻页途中快照变化，请重试")
        if not data:
            raise RuntimeError(f"深交所第 {page}/{first['pagecount']} 页为空，结果不完整")
        for rec in data:
            m_code = re.search(r"<u>(\d{6})</u>", str(rec.get("sys_key") or ""))
            m_name = re.search(r"<u>(.*?)</u>", str(rec.get("jjjcurl") or ""))
            shares = _f(rec.get("dqgm"))
            if not (m_code and shares is not None):
                continue
            rows.append({"code": m_code.group(1), "exchange": "SZ",
                         "name": (m_name.group(1).strip() if m_name else ""),
                         "etf_type": str(rec.get("tzlb") or "").strip(),
                         "manager": str(rec.get("glrmc") or "").strip(),
                         "listing_date": str(rec.get("ssrq") or "").strip(),
                         "shares": shares * 1e4, "source": "szse"})
        page += 1
        time.sleep(0.2)
    if len(rows) != first["recordcount"]:
        raise RuntimeError(f"深交所取到 {len(rows)} 条 ≠ 自报总数 {first['recordcount']}")
    return first["date"], rows


def fetch_em_quarter(code: str) -> list:
    """东财 F10 规模变动（季频）：→ [{report_date, purchase, redeem, total_share,
    net_asset, na_chg_pct}]；单位＝亿份 / 亿元。空表 → []（新股/无数据，不报错）。"""
    raw = _http(EM_GMBD_URL, {"type": "gmbd", "code": code},
                {"Referer": f"https://fundf10.eastmoney.com/gmbd_{code}.html"},
                timeout=40, min_interval=0.2)
    txt = raw.decode("utf-8", "replace")
    trs = re.findall(r"<tr><td>(\d{4}-\d{2}-\d{2})</td>(.*?)</tr>", txt, flags=re.S)
    out = []
    for d, rest in trs:
        tds = [_f(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", rest, flags=re.S)]
        if len(tds) < 4:
            continue
        out.append({"report_date": d, "purchase": tds[0], "redeem": tds[1],
                    "total_share": tds[2], "net_asset": tds[3],
                    "na_chg_pct": tds[4] if len(tds) > 4 else None, "source": "eastmoney_f10"})
    return out


def _parse_sina_page(html: str) -> tuple:
    """新浪十大持有人页 → (报告期清单, 最新期持有人)。

    ★该页 HTML 是**畸形标记**（`<tr class="f005">` 行没有 `</tr>`），所以按
      「下一个 `<tr` 之前」切块，而不是靠 `</tr>` 配对。
    """
    m = re.search(r'<select id="tc_slt"[^>]*>(.*?)</select>', html, flags=re.S)
    periods = re.findall(r'<option value="([^"]+)"', m.group(1)) if m else []
    holders = []
    for blk in re.findall(r'<tr class="f005">(.*?)(?=<tr|\Z)', html, flags=re.S):
        tds = [re.sub(r"<[^>]+>", "", x).strip()
               for x in re.findall(r"<td[^>]*>(.*?)</td>", blk, flags=re.S)]
        if len(tds) < 4:
            continue
        rank = _f(tds[0])
        amt, ratio = _f(tds[2]), _f(tds[3])
        name = tds[1].replace("&amp;", "&").strip()
        if not name:
            continue
        holders.append({"rank": int(rank) if rank is not None else None, "holder_name": name,
                        "hold_amount": amt, "hold_ratio": ratio})
    return periods, holders


def fetch_sina_page(code: str) -> tuple:
    """→ (报告期清单 desc, 最新期持有人列表)。无数据/无该基金 → ([], [])。"""
    try:
        raw = _http(SINA_HOLDER_PAGE, {"symbol": code},
                    {"Referer": "https://finance.sina.com.cn/"}, timeout=30, retries=2)
    except Exception:
        return [], []
    html = raw.decode("gbk", "replace")
    if "持有人名称" not in html:
        return [], []
    return _parse_sina_page(html)


def fetch_sina_holders(code: str, period: str) -> list:
    """按报告期取十大持有人（新浪 JSON 接口）。失败 → []（如实降级，不伪造）。"""
    try:
        j = _json(_http(SINA_HOLDER_API, {"symbol": code, "date": period},
                        {"Referer": f"{SINA_HOLDER_PAGE}?symbol={code}"},
                        timeout=30, retries=2))
    except Exception:
        return []
    data = ((j or {}).get("result") or {}).get("data") or []
    out = []
    for i, h in enumerate(data, 1):
        name = str(h.get("cyrmc") or "").strip()
        if not name:
            continue
        out.append({"rank": i, "holder_name": name,
                    "hold_amount": _f(h.get("cyfe")), "hold_ratio": _f(h.get("zfeb"))})
    return out


def fetch_tencent_kline(symbol: str, count: int = 800) -> list:
    """腾讯前复权日线 → [{date, open, high, low, close, volume}]。symbol 例 `sh510300`。

    ★必须节流：实测连续抓 ~170 只后腾讯**主域**开始返回 **HTTP 501**（2026-10-04 复现），
      加 ≥0.12s 最小间隔 + 退避重试可显著缓解；仍失败由 `fetch_kline` 的源链降级。
    """
    j = _json(_http(TENCENT_KLINE, {"param": f"{symbol},day,,,{int(count)},qfq"},
                    {"Referer": "https://gu.qq.com/"}, timeout=40, retries=3,
                    min_interval=0.12))
    node = ((j or {}).get("data") or {}).get(symbol) or {}
    k = node.get("qfqday") or node.get("day") or []
    out = []
    for row in k:
        if len(row) < 6:
            continue
        # 腾讯：[日期, 开, 收, 高, 低, 成交量(手)]
        out.append({"date": str(row[0]), "open": _f(row[1]), "close": _f(row[2]),
                    "high": _f(row[3]), "low": _f(row[4]), "volume": _f(row[5])})
    return out


def _kline_tencent(url):
    def _p(symbol, count):
        j = _json(_http(url, {"param": f"{symbol},day,,,{int(count)},qfq"},
                        {"Referer": "https://gu.qq.com/"}, timeout=40, retries=2,
                        min_interval=0.12))
        node = ((j or {}).get("data") or {}).get(symbol) or {}
        k = node.get("qfqday") or node.get("day") or []
        out = []
        for row in k:
            if len(row) < 6:
                continue
            out.append({"date": str(row[0]), "open": _f(row[1]), "close": _f(row[2]),
                        "high": _f(row[3]), "low": _f(row[4]), "volume": _f(row[5])})
        return out
    return _p


def _kline_sina(_url):
    def _p(symbol, count):
        raw = _http(SINA_KLINE, {"symbol": symbol, "scale": 240, "ma": "no",
                                 "datalen": int(count)},
                    {"Referer": "https://finance.sina.com.cn/"}, timeout=40, retries=2,
                    min_interval=0.12)
        out = []
        for rec in (_json(raw) or []):
            if not isinstance(rec, dict):
                continue
            d = str(rec.get("day") or "")[:10]
            if not d:
                continue
            # 新浪：[{day,open,high,low,close,volume(股)}]（★成交量单位与腾讯的"手"不同，
            #   但本表 volume 只做留存、页面不展示、不参与任何计算 ⇒ 不构成混用风险；
            #   若将来要用 volume，必须先按 source 归一。）
            out.append({"date": d, "open": _f(rec.get("open")), "close": _f(rec.get("close")),
                        "high": _f(rec.get("high")), "low": _f(rec.get("low")),
                        "volume": _f(rec.get("volume"))})
        return out
    return _p


#: 日线**源链**（顺序即优先级）。为什么必须多源（2026-10-04 实测）：
#:   腾讯主域 `web.ifzq.gtimg.cn` 在连续抓约 170 只后**对所有代码（SH/SZ 都一样）返回
#:   HTTP 501 Not Implemented**（IP 级封锁）；同厂商备用域 `ifzq.gtimg.cn` 与
#:   新浪 `quotes_service` K线均正常。三源**收盘价逐日一致**（实测 sh510300/sz159919/sh000300
#:   最后 30 个交易日收盘价完全相同，指数仅末位四舍五入差异 4357.62 vs 4357.616）
#:   ⇒ 口径（前复权）一致，可互为备份，不存在"降级后数据长得不一样"的静默坑。
_KLINE_SOURCES = [
    {"name": "tencent_web", "parse": _kline_tencent(TENCENT_KLINE)},
    {"name": "tencent_ifzq", "parse": _kline_tencent(TENCENT_KLINE_ALT)},
    {"name": "sina_kline", "parse": _kline_sina(SINA_KLINE)},
]
#: 单次运行内的源熔断计数：某源连续失败 3 次即在本轮跳过（避免 46×3s 的无谓退避等待）
_SRC_FAIL = {}


def fetch_kline(symbol: str, count: int = 800) -> tuple:
    """多源日线 → (rows, source_name)。任一源可用即返回；全失败 → 抛最后一个异常。"""
    last = None
    for src in _KLINE_SOURCES:
        if _SRC_FAIL.get(src["name"], 0) >= 3:
            continue
        try:
            rows = src["parse"](symbol, count)
            if rows:
                _SRC_FAIL[src["name"]] = 0
                return rows, src["name"]
            last = RuntimeError(f"{src['name']} 返回 0 行")
        except Exception as e:                                   # noqa: BLE001
            last = e
            _SRC_FAIL[src["name"]] = _SRC_FAIL.get(src["name"], 0) + 1
    raise RuntimeError(f"全部日线源失败：{type(last).__name__}: {str(last)[:140]}")


def tencent_symbol(code: str, exchange: str) -> str:
    """ETF 代码 + 交易所 → 腾讯 symbol。

    ★2026-10-09 用户报障修复：原实现 `("sh" if exchange=="SH" else "sz") + code` 在
    `code` 已带前缀时会拼出 `shsh510300`。改走单一事实来源（exchange 仍作首选依据）。
    """
    _ex = str(exchange).upper()
    if _ex in ("SH", "SZ", "BJ"):
        _d = "".join(ch for ch in str(code) if ch.isdigit())
        if len(_d) >= 6:
            return {"SH": "sh", "SZ": "sz", "BJ": "bj"}[_ex] + _d[-6:]
        return {"SH": "sh", "SZ": "sz", "BJ": "bj"}[_ex] + _d
    try:
        from data.code_norm import to_tencent as _to_tencent
        sym = _to_tencent(code)
        if sym:
            return sym
    except Exception:
        pass
    return "sz" + str(code)


# ════════════════════════════ 写入 ════════════════════════════
def upsert_info(con, rows: list) -> int:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    sql = ("INSERT INTO etf_info(code,exchange,name,etf_type,manager,listing_date,updated_at) "
           "VALUES(?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET "
           "exchange=excluded.exchange, name=excluded.name, etf_type=excluded.etf_type, "
           "manager=COALESCE(NULLIF(excluded.manager,''), etf_info.manager), "
           "listing_date=COALESCE(NULLIF(excluded.listing_date,''), etf_info.listing_date), "
           "updated_at=excluded.updated_at")
    con.executemany(sql, [(r["code"], r["exchange"], r.get("name") or "",
                           r.get("etf_type") or "", r.get("manager") or "",
                           r.get("listing_date") or "", ts) for r in rows])
    con.commit()
    return len(rows)


def upsert_daily_shares(con, rows: list) -> int:
    con.executemany(
        "INSERT OR REPLACE INTO etf_daily_share(code,date,exchange,shares,source) "
        "VALUES(?,?,?,?,?)",
        [(r["code"], r["date"], r["exchange"], r["shares"], r["source"]) for r in rows])
    con.commit()
    return len(rows)


def upsert_holders(con, code: str, period: str, holders: list, kws: list) -> int:
    rows = []
    for h in holders:
        nm = h["holder_name"]
        rows.append((code, period, h.get("rank"), nm, h.get("hold_amount"),
                     h.get("hold_ratio"), 1 if any(k in nm for k in kws) else 0, "sina"))
    con.executemany(
        "INSERT OR REPLACE INTO etf_holder(code,report_date,rank,holder_name,hold_amount,"
        "hold_ratio,is_nt,source) VALUES(?,?,?,?,?,?,?,?)", rows)
    con.commit()
    return len(rows)


def upsert_quarter(con, code: str, rows: list) -> int:
    con.executemany(
        "INSERT OR REPLACE INTO etf_quarter_share(code,report_date,purchase,redeem,"
        "total_share,net_asset,na_chg_pct,source) VALUES(?,?,?,?,?,?,?,?)",
        [(code, r["report_date"], r["purchase"], r["redeem"], r["total_share"],
          r.get("net_asset"), r.get("na_chg_pct"), r.get("source") or "eastmoney_f10")
         for r in rows])
    con.commit()
    return len(rows)


def upsert_prices(con, code: str, rows: list, source: str = None) -> int:
    con.executemany(
        "INSERT OR REPLACE INTO etf_price(code,date,open,high,low,close,volume,source) "
        "VALUES(?,?,?,?,?,?,?,?)",
        [(code, r["date"], r.get("open"), r.get("high"), r.get("low"), r.get("close"),
          r.get("volume"), source) for r in rows])
    con.commit()
    return len(rows)


def upsert_index_prices(con, code: str, name: str, rows: list, source: str = None) -> int:
    con.executemany(
        "INSERT OR REPLACE INTO index_price(code,date,name,close,source) VALUES(?,?,?,?,?)",
        [(code, r["date"], name, r.get("close"), source) for r in rows])
    con.commit()
    return len(rows)


# ════════════════════════════ 国家队判定与汇总 ════════════════════════════
def refresh_nt_flags(con, kws: list) -> dict:
    """按 `etf_holder` 重算每只 ETF 的国家队标记与汇总列。

    `is_nt` = **该 ETF 已入库的最新报告期**里存在国家队持有人（1）/ 不存在（0）；
    一个报告期都没入库 → NULL（未知，不是"非国家队"——禁止 fillna(0) 的同类纪律）。

    ★关键词变更必须**立即生效**：`etf_holder.is_nt` 是入库时按**当时**的关键词算好写死的一列，
      改了配置旧行不会自己变（实测踩过：把 8 条宽松关键词收紧成 6 条精确关键词后，
      若不重算，`nt_etf` 仍是 171 只而不是正确的 46 只）。
      ⇒ 这里先用当前关键词**整表重算** is_nt（纯本地 UPDATE，秒级；与是否重新抓取上游无关），再聚合。
        用 `instr()` 而不是 `LIKE '%kw%'`：后者会把关键词里的 `%`/`_` 当通配符。
    """
    if kws:
        sql = ("UPDATE etf_holder SET is_nt=CASE WHEN "
               + " OR ".join(["instr(holder_name,?)>0"] * len(kws)) + " THEN 1 ELSE 0 END")
        con.execute(sql, list(kws))
    else:
        con.execute("UPDATE etf_holder SET is_nt=0")
    con.commit()

    cur = con.execute("SELECT code, MAX(report_date) FROM etf_holder GROUP BY code")
    latest = {r[0]: r[1] for r in cur.fetchall()}
    prev_map = {}
    for code, latest_p in latest.items():
        r = con.execute("SELECT MAX(report_date) FROM etf_holder WHERE code=? AND report_date<?",
                        (code, latest_p)).fetchone()
        prev_map[code] = r[0] if r and r[0] else None
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_nt = 0
    for code, p in latest.items():
        hs = list(con.execute(
            "SELECT holder_name,hold_amount,hold_ratio,is_nt FROM etf_holder "
            "WHERE code=? AND report_date=?", (code, p)))
        names = [h[0] for h in hs if h[3] == 1]
        ratio = sum((h[2] or 0) for h in hs if h[3] == 1) or None
        shares = sum((h[1] or 0) for h in hs if h[3] == 1) or None
        is_nt = 1 if names else 0
        n_nt += is_nt
        con.execute("UPDATE etf_info SET is_nt=?, nt_holders=?, nt_ratio=?, nt_shares=?, "
                    "latest_report=?, updated_at=? WHERE code=?",
                    (is_nt, json.dumps(names, ensure_ascii=False), ratio, shares, p, ts, code))
    con.commit()
    return {"n_with_holders": len(latest), "n_nt": n_nt, "prev_map": prev_map}


def nt_codes(con) -> list:
    return [r[0] for r in con.execute("SELECT code FROM etf_info WHERE is_nt=1 ORDER BY code")]


# ════════════════════════════ 构建 ════════════════════════════
def _fetch_sse_day(day8: str):
    d = _d8_to_dash(day8)
    try:
        rows = fetch_sse_shares(d)
        return day8, rows, None
    except Exception as e:                                       # noqa: BLE001
        return day8, [], f"{type(e).__name__}: {str(e)[:120]}"


def build(days: int = None, discover: bool = False, rebuild: bool = False,
          with_shares: bool = True, limit: int = 0, verbose: bool = True) -> dict:
    cfg = _cfg()
    kws = nt_keywords()
    days = int(days if days is not None else (cfg.get("lookback_days") or 400))
    holder_periods = int(cfg.get("holder_periods") or 4)
    price_days = int(cfg.get("price_days") or 800)
    workers = max(1, int(cfg.get("max_workers") or 6))
    scan_holders = bool(cfg.get("scan_holders", True))

    if rebuild and ETF_DB.exists():
        if verbose:
            _log(f"--rebuild：删除 {ETF_DB.name}")
        for suf in ("", "-wal", "-shm"):
            p = Path(str(ETF_DB) + suf)
            if p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass

    if not ETF_DB.exists():
        discover = True          # 首次建库必须做一次全量扫描，否则不知道谁是"国家队"
        if verbose:
            _log("库不存在 → 自动启用 --discover（首次需全量持有人扫描）")

    con = _connect_write()
    init_db(con)

    # 全量发现扫描的**自动节流**：本脚本每日随 18:30 数据管道跑，但不能每天都对上游
    #   发起 1600+ 次持有人请求（不礼貌且有被限流风险）⇒ 距上次全量扫描超过
    #   `etf_nt.holder_rescan_days`（缺省 7 天）才自动做一次；其余日子只刷新已识别的国家队 ETF。
    if scan_holders and not discover:
        _old = load_meta().get("holder_scan_at")
        _rd = int(cfg.get("holder_rescan_days") or 7)
        _stale = True
        if _old:
            try:
                _stale = (datetime.now() - datetime.strptime(
                    str(_old), "%Y-%m-%d %H:%M:%S")).days >= _rd
            except Exception:
                _stale = True
        if _stale:
            discover = True
            if verbose:
                _log(f"距上次全量持有人扫描 ≥{_rd} 天（上次 {_old or '从未'}）→ 自动启用 --discover")

    st = {"universe_sh": 0, "universe_sz": 0, "share_rows": 0, "share_fail": [],
          "holder_scanned": 0, "holder_nt": 0, "quarter": 0, "price": 0}

    try:
        # ── 1) 交易所份额快照 → ETF 全量清单 ──────────────────────────────
        if with_shares:
            end8 = latest_closed_trade_date().replace("-", "")
            start8 = (datetime.strptime(end8, "%Y%m%d") - timedelta(days=days)).strftime("%Y%m%d")
            tdays = trade_days(start8, end8)
            if verbose:
                _log(f"沪市份额：{len(tdays)} 个交易日（{_d8_to_dash(tdays[0])} ~ "
                     f"{_d8_to_dash(tdays[-1])}）")

            have = {r[0] for r in con.execute("SELECT DISTINCT date FROM etf_daily_share "
                                              "WHERE exchange='SH'")}
            todo = [d for d in tdays if _d8_to_dash(d) not in have]
            if verbose:
                _log(f"沪市份额：已有 {len(have)} 日，本次补 {len(todo)} 日")
            sse_latest = []
            for i, d8 in enumerate(todo):
                _d, rows, err = _fetch_sse_day(d8)
                if err:
                    st["share_fail"].append({"date": _d8_to_dash(d8), "err": err})
                    continue
                for r in rows:
                    r["date"] = _d8_to_dash(d8)
                upsert_daily_shares(con, rows)
                st["share_rows"] += len(rows)
                sse_latest = rows
                if verbose and (i + 1) % 25 == 0:
                    _log(f"  ... {i + 1}/{len(todo)} 日")
            # 全量清单用最近一次成功抓取的快照（本次没补时读库）
            if sse_latest:
                upsert_info(con, sse_latest)
            st["universe_sh"] = con.execute(
                "SELECT COUNT(*) FROM etf_info WHERE exchange='SH'").fetchone()[0]

            # 深市：只有当日快照
            try:
                snap_date, sz_rows = fetch_szse_snapshot()
                for r in sz_rows:
                    r["date"] = snap_date
                upsert_info(con, sz_rows)
                n = upsert_daily_shares(con, sz_rows)
                st["share_rows"] += n
                st["szse_snapshot"] = {"date": snap_date, "n": len(sz_rows)}
                if verbose:
                    _log(f"深市份额快照 {snap_date}：{len(sz_rows)} 只")
            except Exception as e:                               # noqa: BLE001
                st["share_fail"].append({"date": "SZSE", "err": f"{type(e).__name__}: {str(e)[:140]}"})
                if verbose:
                    _log(f"[警告] 深市份额快照失败（不阻断）：{type(e).__name__}: {str(e)[:120]}")
            st["universe_sz"] = con.execute(
                "SELECT COUNT(*) FROM etf_info WHERE exchange='SZ'").fetchone()[0]

        # ── 2) 十大持有人：全量扫描（发现国家队）或仅刷新已识别 ──────────────
        universe = [r[0] for r in con.execute("SELECT code FROM etf_info ORDER BY code")]
        if not universe:
            universe = [r[0] for r in con.execute(
                "SELECT DISTINCT code FROM etf_holder ORDER BY code")]
        known_nt = nt_codes(con)
        targets = universe if (discover and scan_holders) else sorted(set(known_nt))
        if limit:
            targets = targets[:limit]
        if targets:
            if verbose:
                _log(f"十大持有人：扫描 {len(targets)} 只"
                     f"（{'全量发现' if (discover and scan_holders) else '刷新已知国家队'}，"
                     f"并发 {workers}）")
            found = []
            done = [0]

            def _one(code):
                periods, latest = fetch_sina_page(code)
                if not periods:
                    return code, [], []
                # 最新期就是页内 inline 的那张表 → 省一次请求
                older = periods[1:max(1, holder_periods)]
                return code, periods, [(periods[0], latest)] + [
                    (p, fetch_sina_holders(code, p)) for p in older]

            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = {ex.submit(_one, c): c for c in targets}
                for fut in as_completed(futs):
                    code = futs[fut]
                    try:
                        _c, periods, packs = fut.result()
                    except Exception:                            # noqa: BLE001
                        continue
                    if not periods:
                        continue
                    for period, holders in packs:
                        if holders:
                            upsert_holders(con, code, period, holders, kws)
                    done[0] += 1
                    found.append(code)
                    if verbose and done[0] % 200 == 0:
                        _log(f"  ... {done[0]}/{len(targets)}")
            st["holder_scanned"] = done[0]
            summary = refresh_nt_flags(con, kws)
            st["holder_nt"] = summary["n_nt"]
            st["n_with_holders"] = summary["n_with_holders"]
            if discover and scan_holders:
                # 只有**全量发现**才刷新节流时间戳（增量刷新不代表"扫过了全市场"）
                _meta_set(con, "holder_scan_at",
                          datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            if verbose:
                _log(f"持有人扫描完成：{done[0]} 只响应，{summary['n_nt']} 只命中国家队")

        # ── 3) 季度份额（东财 F10，沪深全覆盖）────────────────────────────
        qc = 0
        _ntlist = nt_codes(con)
        for _i, code in enumerate(_ntlist):
            try:
                rows = fetch_em_quarter(code)
            except Exception as e:                               # noqa: BLE001
                if verbose:
                    _log(f"  [警告] {code} 季度份额失败：{type(e).__name__}: {str(e)[:80]}")
                continue
            if rows:
                qc += upsert_quarter(con, code, rows)
            if verbose and (_i + 1) % 50 == 0:
                _log(f"  ... 季度份额 {_i + 1}/{len(_ntlist)}")
        st["quarter"] = qc
        if verbose:
            _log(f"季度份额：{qc} 行（{len(_ntlist)} 只国家队 ETF）")

        # ── 4) 价格（ETF + 基准指数）──────────────────────────────────────
        pc = 0
        _src_used = {}
        for _i, code in enumerate(_ntlist):
            ex = con.execute("SELECT exchange FROM etf_info WHERE code=?", (code,)).fetchone()
            ex = (ex[0] if ex and ex[0] else "SH")
            try:
                rows, src = fetch_kline(tencent_symbol(code, ex), price_days)
            except Exception as e:                               # noqa: BLE001
                if verbose:
                    _log(f"  [警告] {code} 价格失败：{type(e).__name__}: {str(e)[:90]}")
                continue
            if rows:
                pc += upsert_prices(con, code, rows, src)
                _src_used[src] = _src_used.get(src, 0) + 1
            if verbose and (_i + 1) % 25 == 0:
                _log(f"  ... 价格 {_i + 1}/{len(_ntlist)}")
        st["price"] = pc
        st["price_sources"] = _src_used
        ic = 0
        _isrc = {}
        for ix in index_overlay():
            sym = f"{ix['market']}{ix['code']}"
            try:
                rows, src = fetch_kline(sym, max(price_days, days))
            except Exception as e:                               # noqa: BLE001
                if verbose:
                    _log(f"  [警告] 指数 {ix['name']} 失败：{type(e).__name__}: {str(e)[:90]}")
                continue
            if rows:
                ic += upsert_index_prices(con, ix["code"], ix["name"], rows, src)
                _isrc[src] = _isrc.get(src, 0) + 1
        st["index_price"] = ic
        st["index_sources"] = _isrc
        if verbose:
            _log(f"价格：ETF {pc} 行（源 {_src_used or '—'}）/ 指数 {ic} 行（源 {_isrc or '—'}）")

        # ── 5) 元信息 ────────────────────────────────────────────────────
        _meta_set(con, "schema_ver", SCHEMA_VER)
        _meta_set(con, "built_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        _meta_set(con, "nt_keywords", kws)
        _meta_set(con, "index_overlay", index_overlay())
        _meta_set(con, "lookback_days", days)
        _meta_set(con, "holder_periods", holder_periods)
        _meta_set(con, "share_unit", "份")
        _meta_set(con, "share_sources", {
            "SH": "上交所 query.sse.com.cn（日频，可按日补历史）",
            "SZ": "深交所 fund.szse.cn ShowReport（★仅当日快照，历史靠每日留存累积）",
            "quarter": "东财 fundf10 FundArchivesDatas(type=gmbd)（季频期末总份额）",
            "holder": "新浪 CaihuiFundInfoService.getFundHolder（半年报/年报）",
            "price": "日线源链（顺序即优先级，全部实测同口径前复权）："
                     "① 腾讯 web.ifzq.gtimg.cn ② 腾讯 ifzq.gtimg.cn（备用域）"
                     "③ 新浪 quotes_service K线"})
        _meta_set(con, "price_sources", {"etf": st.get("price_sources") or {},
                                        "index": st.get("index_sources") or {}})
        _meta_set(con, "share_fail", st["share_fail"][-20:])
        _meta_set(con, "szse_snapshot", st.get("szse_snapshot") or {})
        _meta_set(con, "universe",
                  {"sh": con.execute("SELECT COUNT(*) FROM etf_info WHERE exchange='SH'").fetchone()[0],
                   "sz": con.execute("SELECT COUNT(*) FROM etf_info WHERE exchange='SZ'").fetchone()[0],
                   "nt": len(nt_codes(con))})
        con.commit()
        return st
    finally:
        con.close()


# ════════════════════════════ 诊断 ════════════════════════════
def diag() -> dict:
    """只读诊断：行数/区间/单位交叉校验（不做任何写操作）。"""
    if not ETF_DB.exists():
        return {"ok": False, "error": f"{ETF_DB.name} 不存在",
                "hint": "先运行 python data/build_etf_nt.py"}
    con = sqlite3.connect(f"file:{ETF_DB.as_posix()}?mode=ro", uri=True, timeout=20)
    try:
        def one(sql, *a):
            return con.execute(sql, a).fetchone()
        out = {"ok": True, "db": str(ETF_DB), "meta": load_meta()}
        out["info"] = {"total": one("SELECT COUNT(*) FROM etf_info")[0],
                       "sh": one("SELECT COUNT(*) FROM etf_info WHERE exchange='SH'")[0],
                       "sz": one("SELECT COUNT(*) FROM etf_info WHERE exchange='SZ'")[0],
                       "nt": one("SELECT COUNT(*) FROM etf_info WHERE is_nt=1")[0],
                       "nt_unknown": one("SELECT COUNT(*) FROM etf_info WHERE is_nt IS NULL")[0]}
        r = one("SELECT COUNT(*),MIN(date),MAX(date),COUNT(DISTINCT date) FROM etf_daily_share")
        out["daily_share"] = {"rows": r[0], "min": r[1], "max": r[2], "n_dates": r[3]}
        r = one("SELECT exchange,COUNT(*),MIN(date),MAX(date) FROM etf_daily_share "
                "GROUP BY exchange")
        out["daily_share_by_ex"] = [{"exchange": x[0], "rows": x[1], "min": x[2], "max": x[3]}
                                    for x in con.execute(
                "SELECT exchange,COUNT(*),MIN(date),MAX(date) FROM etf_daily_share GROUP BY exchange")]
        r = one("SELECT COUNT(*),COUNT(DISTINCT code),MIN(report_date),MAX(report_date) "
                "FROM etf_holder")
        out["holder"] = {"rows": r[0], "codes": r[1], "min": r[2], "max": r[3],
                         "nt_rows": one("SELECT COUNT(*) FROM etf_holder WHERE is_nt=1")[0]}
        r = one("SELECT COUNT(*),COUNT(DISTINCT code),MIN(report_date),MAX(report_date) "
                "FROM etf_quarter_share")
        out["quarter"] = {"rows": r[0], "codes": r[1], "min": r[2], "max": r[3]}
        r = one("SELECT COUNT(*),COUNT(DISTINCT code),MIN(date),MAX(date) FROM etf_price")
        out["price"] = {"rows": r[0], "codes": r[1], "min": r[2], "max": r[3]}
        r = one("SELECT COUNT(*),COUNT(DISTINCT code) FROM index_price")
        out["index_price"] = {"rows": r[0], "codes": r[1]}

        # ── 单位交叉校验：同一 ETF 同一季度末，上交所日频份额 vs 东财季度期末总份额 ──
        #    两者单位不同（份 vs 亿份），这里都归一到**亿份**再比。偏差大 = 单位或口径错了。
        xs = []
        for code, qdate, qshare in con.execute(
                "SELECT code,report_date,total_share FROM etf_quarter_share "
                "WHERE total_share IS NOT NULL").fetchall():
            row = con.execute("SELECT shares FROM etf_daily_share WHERE code=? AND date=?",
                              (code, qdate)).fetchone()
            if not row or row[0] is None or not qshare:
                continue
            a, b = row[0] / 1e8, qshare
            if b:
                xs.append({"code": code, "date": qdate, "sse_yi": round(a, 4),
                           "em_yi": round(b, 4), "diff_pct": round((a - b) / b * 100, 3)})
        out["cross_check_sse_vs_em"] = {
            "n": len(xs),
            "median_abs_diff_pct": (sorted(abs(x["diff_pct"]) for x in xs)[len(xs) // 2]
                                    if xs else None),
            "samples": sorted(xs, key=lambda x: -abs(x["diff_pct"]))[:5],
        }
        # ── 持有人合计口径校验：占总份额比 × 期末总份额 应 ≈ 持有份额 ──
        hs = []
        for code, p, amt, ratio in con.execute(
                "SELECT code,report_date,SUM(hold_amount),SUM(hold_ratio) FROM etf_holder "
                "WHERE hold_ratio IS NOT NULL GROUP BY code,report_date LIMIT 400").fetchall():
            hs.append({"code": code, "report_date": p,
                       "sum_ratio": round(ratio or 0, 3), "sum_amount": amt})
        out["holder_ratio_sum_top"] = sorted(hs, key=lambda x: -(x["sum_ratio"] or 0))[:3]
        out["holder_ratio_sum_stats"] = {
            "n": len(hs),
            "max": max((x["sum_ratio"] for x in hs), default=None),
            "median": (sorted(x["sum_ratio"] for x in hs)[len(hs) // 2] if hs else None)}
        return out
    finally:
        con.close()


# ════════════════════════════ 入口 ════════════════════════════
def main():
    ap = argparse.ArgumentParser(description="ETF量化看板数据构建（国家队 ETF 份额/持有人）")
    ap.add_argument("--days", type=int, default=None, help="份额回溯自然日数（缺省读配置）")
    ap.add_argument("--discover", action="store_true", help="全量持有人扫描（发现新的国家队 ETF）")
    ap.add_argument("--rebuild", action="store_true", help="清库重建")
    ap.add_argument("--no-shares", action="store_true", help="跳过交易所份额抓取")
    ap.add_argument("--limit", type=int, default=0, help="限制持有人扫描只数（自测用）")
    ap.add_argument("--diag", action="store_true", help="只读诊断")
    args = ap.parse_args()

    if args.diag:
        print(json.dumps(diag(), ensure_ascii=False, indent=2))
        return 0
    t0 = time.time()
    st = build(days=args.days, discover=args.discover, rebuild=args.rebuild,
               with_shares=not args.no_shares, limit=args.limit)
    st["elapsed_s"] = round(time.time() - t0, 1)
    print(json.dumps(st, ensure_ascii=False, indent=2))
    d = diag()
    print(json.dumps({k: d.get(k) for k in
                      ("ok", "info", "daily_share", "daily_share_by_ex", "holder", "quarter",
                       "price", "index_price", "cross_check_sse_vs_em")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
