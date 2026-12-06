# -*- coding: utf-8 -*-
r"""data/zzshare_source.py — 自在量化 zzshare 开放接口的 100% 移植层。

■ 这是什么东西
  zzshare（https://github.com/zzquant/zzshare，MIT）是一套 A 股量化开放接口 SDK，
  官方入口 https://api.zizizaizai.com，共 **68 个数据接口**（含 tushare 兼容的
  daily / stk_mins / stock_basic / trade_days）。
  本模块**不依赖 zzshare 包**（venv 里也没装），而是直接按官方 `zzshare/client.py`
  的 SHORTCUTS 表 + 4 个显式方法，把路径、参数名、默认值、(反)序列化、后处理
  逐条复刻过来 —— 因此 68 个接口全部可用，且参数名与官方 SDK **完全一致**。

■ 为什么要移植而不是 pip install
  1. 官方 SDK 每次调用都新建/复用 requests.Session，**不接 DSHQuant 的限流与冷却**
     （data/throttle.py）。本机已有的 12 个源族都在一张账本里，多一个不受管的源
     等于给出口封禁留后门。
  2. 官方 SDK 只返回 DataFrame / 裸 dict，不认 DSHQuant 的 `bars.db` 列口径
     （volume=股 / amount=元 / turn=% / is_st=0-1 / adjust）。
  3. 要参与「多源效率自动切换」，需要能按**接口粒度**计时与探活，SDK 没有这个粒度。

■ 68 接口的能力分组（CAPS，供效率对比与自动切换使用）
  daily_bar        日线（18 字段原生，支持 qfq/hfq/不复权）
  minute_bar       分钟线（1/5/15/30/60min）
  quote            实时快照（支持通配符整市场）
  calendar         交易日历
  static_basic     股票列表 / 个股信息
  sentiment        情绪（市场情绪K线、热门情绪、情绪趋势、涨跌分布、涨停趋势、牛熊…）
  limit_review     涨停复盘（热门板块、涨停梯队、涨停原因、连板）
  lhb              龙虎榜（列表/席位明细/个股历史/游资轨迹）
  sector           板块（列表/排名/趋势/成分股/区间排名/新进标记）
  ths_board        ��花顺行业与概念（列表/成分/调入调出历史/个股归属/覆盖范围）
  hot              同花顺热度（榜单/个股热度曲线）
  topic            题材库（表格/详情/成分/合成指数K线/主线锚点排名）
  movement         异动与监管（异动提醒/监管名单）
  uplimit_mv       涨停市值分布
  report           AI 日报
  finance          财务基本面 5 表 + PIT/区间/单股/最新 4 种高级查询
  trend            分时（个股/板块，当日与历史）

■ 与官方 SDK 的**刻意**差异（都是为了不给下游埋坑，已在 validation 套件里断言）
  1. `factor`（复权因子）列：官方 all 模式列清单含它，但后端 18 字段回包**从不返回**，
     官方用 reindex 补成一列全 NaN。本层只在响应真的带 factor 时才出这一列 ——
     全 NaN 列会让人以为"拿到了复权因子"然后算出全空结果。
  2. 限流按凭据分档：匿名走 `zzshare_anon`（0.8s/串行），配 token 走 `zzshare`（0.15s/2 并发）。
     实测依据：匿名档累计约 106 次调用后就吃到真实 HTTP 429（2026-12-06 17:05）。
  3. 失败一律抛 `Zz*Error` 子类（官方 README 已改为抛异常；本层再细分 8 类，
     便于上层按类降级而不靠字符串匹配）。

■ 用法
  python -X utf8 -m data.zzshare_source --list                    # 68 接口清单
  python -X utf8 -m data.zzshare_source --caps                    # 能力分组
  python -X utf8 -m data.zzshare_source --probe                   # 全接口探活+计时
  python -X utf8 -m data.zzshare_source --call uplimit_hot --arg date1=2026-12-04
  python -X utf8 -m data.zzshare_source --daily 600519 --start 20261201 --end 20261205 --rows
  python -X utf8 -m data.zzshare_source --ingest --days 30        # 落 data/cache/zzshare.db

■ Python 内
  from data import zzshare_source as ZZ
  api = ZZ.api()
  df = api.daily(ts_code="600519.SH", start_date="20261201", end_date="20261205", adj="qfq")
  rows = ZZ.daily_bar_rows(df)            # → bars.db 口径
  r = ZZ.fetch("daily_bar", codes=["600519"], days=30)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

SPEC_PATH = Path(__file__).resolve().parent / "zzshare_endpoints.json"
DB_PATH = BASE / "data" / "cache" / "zzshare.db"
STATS_PATH = BASE / "logs" / "cache" / "zzshare_stats.json"
CACHE_PATH = BASE / "data" / "cache" / "zzshare_cache.db"
QUOTA_PATH = BASE / "data" / "cache" / "zzshare_quota.json"
BLOCK_PATH = BASE / "data" / "cache" / "zzshare_blocked.json"
BLOCK_SECONDS = 300.0              # 单个接口被 429 后的本地封禁时长
BLOCK_ESCALATE = 3                 # 连续 N 个不同接口被 429 → 升级为整源冷却
CACHE_MAX_BYTES = 2_000_000        # 单条回包超过 2MB 不缓存（如全市场区间财务表）

ZZ_BASE = "https://api.zizizaizai.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# ★R798：**匿名档必然被拒**的接口前缀 —— 直接跳过请求，不消耗匿名配额、也不吃 429。
#   实测（2026-12-06）：
#     · `v3/market/kline/realtime`（rt_k）匿名第 2 次就 429「Rate limit exceeded: 1 req/min」，
#       随后该接口被本地封 300s，页面上显示成「被限流」——其实是「没有匿名可用性」；
#     · `v3/market/trend/*`（trend_minute / trend_minute_date）匿名直接 ZzAuthError。
#   提前判断的收益：① 匿名配额（80 次/小时）不再被浪费；② 数据页如实显示「需 token」，
#   而不是把「缺凭据」误报成「网络/限流」；③ 不再触发按接口封禁，其它接口不受牵连。
TOKEN_ONLY_PATHS = (
    "v3/market/kline/realtime",       # rt_k（官方 20 次/分钟，匿名 1 次/分钟且随即 429）
    "v3/market/trend/",               # trend_minute / trend_minute_date
    "v3/ai-report/",                  # ai_report_list / ai_report_detail（匿名必拒）
    "v3/topic/",                      # 题材库 4 个接口（匿名一律 Not authenticated）
)


def token_only(path: str) -> bool:
    """该路径是否属「匿名档必然被拒、有 token 才能用」的接口（纯函数）。"""
    p = str(path or "").lstrip("/")
    return any(p.startswith(x) for x in TOKEN_ONLY_PATHS)


# ════════════════════════════════════════════════════════════════════════
# 一、异常谱系（与官方 SDK 一一对应，便于上层按类降级而不靠字符串匹配）
# ════════════════════════════════════════════════════════════════════════
class ZzError(Exception):
    """SDK 失败基类；status_code / code 与官方一致。"""

    def __init__(self, message: str, status_code: Optional[int] = None, code: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class ZzNetworkError(ZzError):
    pass


class ZzTimeoutError(ZzNetworkError):
    pass


class ZzAuthError(ZzError):
    pass


class ZzRateLimitError(ZzError):
    pass


class ZzHTTPError(ZzError):
    pass


class ZzParameterError(ZzError, ValueError):
    pass


class ZzBusinessError(ZzError):
    pass


class ZzResponseError(ZzError):
    pass


class ZzConcurrencyError(ZzError):
    """拿不到限流名额（并发口径/跨进程锁被占）。

    ★2026-12-06 新增并**设为不可重试**：这不是网络抖动，重试只会把"等一个 timeout"
      放大成"等三个 timeout"（实测把单个接口拖到 363 秒）。不可重试 ⇒ 上层立刻换源降级。
    """


class ZzQuotaExceeded(ZzError):
    """本小时配额已用尽（**主动护栏**，不是上游 429）。

    ★2026-12-06 新增。为什么要有：匿名档的额度是**真约束**（实测约 106 次/25 分钟就吃 429，
      然后 300s 共享冷却）。与其"打到 429 再冷却 5 分钟"，不如**提前刹车**：
      本小时用量到阈值就立刻抛这个错，上层马上换源，且不会污染整池冷却状态。
      配了 token 时阈值为 0（不限），此错误不会出现。
    """


# ════════════════════════════════════════════════════════════════════════
# 二、凭据与限流
# ════════════════════════════════════════════════════════════════════════
_TOKEN_CACHE: Dict[str, Any] = {"at": 0.0, "value": ""}


def token() -> str:
    """取 token，按顺序：环境变量 → 凭据文件 → config/params.yaml → anonymous。

    凭据文件两处（与 datafeed._ths_key 同一路数，方便本机长期保存而不进仓库）：
      `%APPDATA%\\zzshare\\credentials.env`、`<仓根>/config/credentials.env`
      文件内一行 `ZZSHARE_TOKEN=xxxx`（支持引号）。
    官方口径：匿名可调用但有较低频率限制；rt_k 等接口**必须** token。
    缓存 300 秒，避免每次调用都读 yaml。
    """
    env = os.environ.get("ZZSHARE_TOKEN", "").strip()
    if env:
        return env
    now = time.time()
    if now - float(_TOKEN_CACHE["at"] or 0) < 300 and _TOKEN_CACHE["value"]:
        return _TOKEN_CACHE["value"]
    val = ""
    # ① 凭据文件
    cands = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        cands.append(Path(appdata) / "zzshare" / "credentials.env")
    cands.append(BASE / "config" / "credentials.env")
    for p in cands:
        try:
            if not p.exists():
                continue
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip().startswith("ZZSHARE_TOKEN="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
        except Exception:                                 # noqa: BLE001
            val = ""
        if val:
            break
    # ② params.yaml
    if not val:
        try:
            import yaml  # noqa: PLC0415 - 可选依赖
            cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
            node = ((cfg.get("data") or {}).get("zzshare") or {})
            val = str(node.get("token") or "").strip()
        except Exception:                                 # noqa: BLE001
            val = ""
    _TOKEN_CACHE.update({"at": now, "value": val})
    return val or "anonymous"


def _spec(name: str, default: Any = None) -> Any:
    """读 config/params.yaml → data.zzshare.<name>（失败返回 default，绝不抛）。"""
    try:
        import yaml  # noqa: PLC0415
        cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        node = ((cfg.get("data") or {}).get("zzshare") or {})
        v = node.get(name, default)
        return default if v is None else v
    except Exception:                                     # noqa: BLE001
        return default


# ════════════════════════════════════════════════════════════════════════
# 二·五、响应缓存（省配额）+ 每小时配额护栏（避免 429 冷却）
#
# ■ 为什么这两样是"匿名档能不能生产用"的关键
#   实测（2026-12-06）：匿名档累计约 106 次调用 / 25 分钟就收到真实 HTTP 429，
#   随后进入 300s 共享冷却 —— 期间**所有** zzshare 调用都是毫秒级失败。
#   两件事把它变成可预测：
#     ① 缓存：同一 (接口, 参数) 在 TTL 内不再打网络。回补/重跑/多脚本共用时省掉绝大部分调用；
#     ② 护栏：主动把本小时用量压在阈值下（默认 80），到点就抛 ZzQuotaExceeded 让上层换源，
#        而不是先把 IP 打进 429、再连累整池冷却 5 分钟。
#   配了 token 时护栏自动关闭（阈值为 0 = 不限）。
# ════════════════════════════════════════════════════════════════════════
CACHE_ON = True

# 这些是"实时/当日快照"类，默认不缓存；但 rt_k 例外（见 _ttl_for）
_NO_CACHE_FRAG = ("market/trend/", "movement/alerts", "zdjk/get")
# rt_k 匿名档被上游限到 **1 req/min**（实测 429 原文："Rate limit exceeded: 1 req/min"），
# 因此给它 60s 缓存：既不超限，又不至于每次都被拒。要真·实时请配 token（20 次/分钟）。
RTK_TTL = 60.0


def _cache_key(path: str, params: Dict[str, Any]) -> str:
    return str(path) + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))


def _ttl_for(path: str, params: Dict[str, Any]) -> float:
    """按数据性质给 TTL（秒）。0 = 不缓存。

    · 实时类 → 0
    · 参数里出现"早于今天"的日期 → 12h（历史数据不会变）
    · 其余（当日/无日期参数）→ 1h
    """
    low = str(path)
    if "kline/realtime" in low:
        return RTK_TTL                  # 匿名 1 req/min；60s 缓存刚好不超限
    # ★2026-12-06：财务基本面按季更新，但接口很慢（实测 finance_latest 18.7s、
    #   finance_balance 10.4s）。这类数据 1 小时内不会变，TTL 给 12h，
    #   让重复调用直接命中缓存（既省配额也省 18 秒）。
    if "fundamentals/" in low:
        return 43200.0
    for frag in _NO_CACHE_FRAG:
        if frag in low:
            return 0.0
    # ★2026-12-07：分层 TTL，压住匿名档 80 次/小时的压力（昨晚三次整源卡死都源于此）。
    #   静态清单：一天最多变一次 → 24h（这类接口没有日期参数，放前面安全）
    for frag in ("trade/days", "stock/basic", "basic/", "codes", "board/list",
                 "theme/", "topic/table/list"):
        if frag in low:
            return 86400.0
    # ★历史数据永不改变 → 12h。必须**先于**下面的"日内例行 6h"，
    #   否则 `review/uplimit?date1=2000-01-01` 会被 6h 分层吃掉。
    blob = " ".join(str(v) for v in (params or {}).values())
    dates = re.findall(r"(20\d{2})-?(\d{2})-?(\d{2})", blob)
    if dates:
        today = datetime.now().strftime("%Y%m%d")
        newest = max("".join(d) for d in dates)
        return 43200.0 if newest < today else 3600.0
    #   日内会变、但滞后半日可接受 → 6h
    for frag in ("review/uplimit", "lhb/", "hot/", "sentiment/", "board/", "sector/"):
        if frag in low:
            return 21600.0
    return 3600.0


def _cache_conn():
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(CACHE_PATH), timeout=10)
    con.execute("""CREATE TABLE IF NOT EXISTS resp(
        key TEXT PRIMARY KEY, path TEXT, params TEXT, payload TEXT,
        bytes INTEGER, ts REAL, ttl REAL)""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_resp_ts ON resp(ts)")
    return con


def cache_get(key: str) -> Optional[Any]:
    try:
        con = _cache_conn()
        try:
            row = con.execute("SELECT payload, ts, ttl FROM resp WHERE key=?", (key,)).fetchone()
        finally:
            con.close()
    except Exception:                                     # noqa: BLE001
        return None
    if not row:
        return None
    payload, ts, ttl = row
    if not ttl or (time.time() - float(ts)) > float(ttl):
        return None
    try:
        return json.loads(payload)
    except Exception:                                     # noqa: BLE001
        return None


def cache_put(key: str, path: str, params: Dict[str, Any], data: Any) -> None:
    try:
        payload = json.dumps(data, ensure_ascii=False)
        if len(payload.encode("utf-8")) > CACHE_MAX_BYTES:
            return                                        # 大回包不缓存，避免撑爆磁盘
        con = _cache_conn()
        try:
            con.execute(
                "INSERT OR REPLACE INTO resp(key,path,params,payload,bytes,ts,ttl) "
                "VALUES(?,?,?,?,?,?,?)",
                (key, str(path), json.dumps(params, ensure_ascii=False), payload,
                 len(payload), time.time(), _ttl_for(path, params)))
            con.commit()
        finally:
            con.close()
    except Exception:                                     # noqa: BLE001
        pass


def cache_stats() -> Dict[str, Any]:
    try:
        con = _cache_conn()
        try:
            n, size, oldest = con.execute(
                "SELECT COUNT(*), COALESCE(SUM(bytes),0), MIN(ts) FROM resp").fetchone()
        finally:
            con.close()
    except Exception as exc:                              # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    return {"ok": True, "entries": int(n or 0), "bytes": int(size or 0),
            "oldest": (datetime.fromtimestamp(oldest).strftime("%Y-%m-%d %H:%M:%S")
                       if oldest else None), "path": str(CACHE_PATH)}


def cache_clear() -> Dict[str, Any]:
    try:
        con = _cache_conn()
        try:
            n = con.execute("DELETE FROM resp").rowcount
            con.commit()
        finally:
            con.close()
        return {"ok": True, "deleted": int(n or 0)}
    except Exception as exc:                              # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}


# ---------------------------------------------------------------- 按接口封禁
# ★2026-12-06 实测发现：zzshare 的 429 是**按接口**的 —— rt_k 第 2 次调用就 429，
#   而当时全小时配额只用了 3/80（market_sentiment 正常）。但旧实现一遇 429 就调
#   throttle.note_refusal → 整源 300s 共享冷却 → **连未违规的接口一起被冻死**。
#   改为：先只封该接口（默认 300s），本模块内快速失败、不触网；
#   只有当"连续 N 个不同接口都 429"时才升级为整源冷却（那才是账号级限流）。
def _block_read() -> Dict[str, Any]:
    try:
        return json.loads(BLOCK_PATH.read_text(encoding="utf-8")) or {}
    except Exception:                                     # noqa: BLE001
        return {}


def _block_write(d: Dict[str, Any]) -> None:
    try:
        BLOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = BLOCK_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, BLOCK_PATH)
    except Exception:                                     # noqa: BLE001
        pass


def blocked_until(path: str) -> float:
    """该接口被封禁到什么时候（epoch 秒）；未封禁返回 0。"""
    d = _block_read()
    try:
        return float(d.get(str(path)) or 0)
    except Exception:                                     # noqa: BLE001
        return 0.0


def _set_block(path: str, seconds: float = BLOCK_SECONDS) -> int:
    """封禁某接口；返回**当前仍在封禁中的不同接口数**（用于判断是否升级全局冷却）。

    ★2026-12-06 修：早期用"连续 429 次数"计数，同一个接口被反复 429 会把计数刷到 3
      从而误升级为整源冷却。改成按**不同路径**计数 —— 只有"确实多个接口都被限流"
      才可能是账号级限流。
    """
    now = time.time()
    d = _block_read()
    for k in [k for k, v in d.items() if not k.startswith("_") and float(v or 0) <= now]:
        d.pop(k, None)
    d[str(path)] = now + float(seconds)
    _block_write(d)
    return len([k for k in d if not k.startswith("_")])


def _reset_streak() -> None:
    d = _block_read()
    if d.get("_streak"):
        d["_streak"] = 0
        _block_write(d)


def blocks_status() -> Dict[str, Any]:
    now = time.time()
    d = _block_read()
    live = {k: round(float(v) - now, 1) for k, v in d.items()
            if not k.startswith("_") and float(v or 0) > now}
    return {"ok": True, "blocked": live, "streak": int(d.get("_streak") or 0),
            "path": str(BLOCK_PATH)}


def blocks_clear() -> Dict[str, Any]:
    _block_write({})
    return {"ok": True, "cleared": True}


# ---------------------------------------------------------------- 配额护栏
def _quota_limit() -> int:
    """匿名档每小时上限；配了 token 返回 0（不限）。"""
    if token() != "anonymous":
        return 0
    try:
        return max(0, int(_spec("anon_hourly_limit", 80)))
    except Exception:                                     # noqa: BLE001
        return 80


def quota_status() -> Dict[str, Any]:
    lim = _quota_limit()
    hour = int(time.time() // 3600)
    st: Dict[str, Any] = {}
    try:
        st = json.loads(QUOTA_PATH.read_text(encoding="utf-8"))
    except Exception:                                     # noqa: BLE001
        st = {}
    if st.get("window") != hour:
        st = {"window": hour, "count": 0}
    used = int(st.get("count") or 0)
    reset_in = int((hour + 1) * 3600 - time.time())
    return {"ok": True, "limited": lim > 0, "limit": lim, "used": used,
            "remaining": (max(0, lim - used) if lim else None),
            "reset_in_s": reset_in, "path": str(QUOTA_PATH)}


def _quota_take() -> None:
    """先占额度再打网络：到阈值立刻抛 ZzQuotaExceeded（不可重试）。"""
    lim = _quota_limit()
    if lim <= 0:
        return
    hour = int(time.time() // 3600)
    for _ in range(5):                                    # 多进程下读-改-写的小重试
        try:
            st = json.loads(QUOTA_PATH.read_text(encoding="utf-8"))
        except Exception:                                 # noqa: BLE001
            st = {}
        if st.get("window") != hour:
            st = {"window": hour, "count": 0}
        used = int(st.get("count") or 0)
        if used >= lim:
            raise ZzQuotaExceeded(
                f"本小时配额已用尽（{used}/{lim}，{int((hour + 1) * 3600 - time.time())}s 后重置）。"
                f"匿名档额度很紧，请配置 ZZSHARE_TOKEN 解除限制，或等下一个小时。")
        st["count"] = used + 1
        st["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            QUOTA_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = QUOTA_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, QUOTA_PATH)
            return
        except Exception:                                 # noqa: BLE001
            time.sleep(0.02)
    return                                                # 写不进去就不拦（宁可漏拦，不可死锁）


@contextmanager
def _slot():
    """取一个限流名额。throttle 不可用/被禁用时退化为空上下文（不阻断取数）。

    ★按凭据分档（2026-12-06 实测）：匿名档约 100 次/小时量级，实测会收到 HTTP 429；
      配 token 档可 0.15s 间隔。两档在 data/throttle.py 里是两条独立的账本
      （zzshare / zzshare_anon），因此"匿名打满"不会波及"配了 token 的批量任务"。
    """
    src = _src()
    try:
        from data.throttle import slot  # noqa: PLC0415
    except Exception:                                     # noqa: BLE001
        yield
        return
    try:
        with slot(src, wait_timeout=_spec("slot_wait_timeout", 25.0)):
            yield
    except TimeoutError as exc:
        # 名额/锁等待超时 → 明确的并发类错误（不可重试），让调用方立刻降级到别的源
        raise ZzConcurrencyError(f"限流名额等待超时：{str(exc)[:140]}") from exc
    except Exception as exc:                              # noqa: BLE001
        if type(exc).__name__ == "ThrottleDisabled":
            yield
            return
        raise


def _src() -> str:
    """限流账本键：配 token 与匿名各一本，互不牵连。"""
    return "zzshare" if token() != "anonymous" else "zzshare_anon"


def _note_success() -> None:
    try:
        from data.throttle import note_success  # noqa: PLC0415
        note_success(_src())
    except Exception:                                     # noqa: BLE001
        pass


def _note_refusal(reason: str, retry_after: Optional[float] = None) -> None:
    try:
        from data.throttle import note_refusal  # noqa: PLC0415
        note_refusal(_src(), reason, retry_after=retry_after)
    except Exception:                                     # noqa: BLE001
        pass


# ════════════════════════════════════════════════════════════════════════
# 三、后处理（逐字复刻 zzshare/utils.py 的四个转换器 + bars.db 口径）
# ════════════════════════════════════════════════════════════════════════
def _pd():
    import pandas as pd  # noqa: PLC0415
    return pd


def kline_data_to_df(data: Any):
    """v3/open/kline/d/{code} 的列式回包 → DataFrame（官方 utils 同款）。"""
    pd = _pd()
    if not data or not isinstance(data, dict):
        return pd.DataFrame()
    dates = data.get("x") or []
    y_data = data.get("y") or []
    vols = data.get("vol") or []
    amounts = data.get("business_balance") or data.get("turnover") or []
    records = []
    for i, date_str in enumerate(dates):
        if i >= len(y_data):
            break
        y = y_data[i]
        if not isinstance(y, (list, tuple)) or len(y) < 5:
            continue
        open_px, close_px, high_px, low_px, pre_close = y[0], y[1], y[2], y[3], y[4]
        vol = vols[i] if i < len(vols) else 0
        amount = amounts[i] if i < len(amounts) else 0
        change = (close_px - pre_close) if pre_close else 0
        pct = (change / pre_close * 100) if pre_close else 0
        records.append({"trade_date": str(date_str).replace("-", ""), "open": open_px,
                        "high": high_px, "low": low_px, "close": close_px,
                        "pre_close": pre_close, "change": round(change, 4),
                        "pct_chg": round(pct, 4), "vol": vol, "amount": amount})
    return pd.DataFrame(records)


def plate_kline_to_df(data: Any):
    """板块/题材 K 线 → DataFrame，并把日期列统一成 trade_date(YYYYMMDD)。"""
    pd = _pd()
    if not data:
        return pd.DataFrame()
    if isinstance(data, dict) and "list" in data:
        data = data.get("list")
    try:
        df = pd.DataFrame(data)
    except Exception:                                     # noqa: BLE001
        return pd.DataFrame()
    if df.empty:
        return df
    for col in ("date", "trade_date", "date1"):
        if col in df.columns:
            try:
                df["trade_date"] = pd.to_datetime(df[col]).dt.strftime("%Y%m%d")
            except Exception:                             # noqa: BLE001
                df["trade_date"] = df[col].astype(str).str.replace("-", "", regex=False)
            break
    return df


def finance_data_to_df(data: Any):
    """财务 5 表 / 4 种高级查询 → DataFrame（官方直接 DataFrame(data)）。"""
    pd = _pd()
    if not data:
        return pd.DataFrame()
    if isinstance(data, dict):
        for key in ("list", "items", "rows", "data"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    try:
        return pd.DataFrame(data)
    except Exception:                                     # noqa: BLE001
        return pd.DataFrame()


def trend_data_to_df(data: Any):
    """分时 → DataFrame（官方 utils 同款：trend 数组 + volumeturnover 映射）。"""
    pd = _pd()
    if not data:
        return pd.DataFrame()
    vol_amt_map: Dict[str, Tuple[float, float]] = {}
    if isinstance(data, dict):
        trend_list = data.get("trend") or []
        code = str(data.get("code", ""))
        day = str(data.get("day", "")).replace("-", "")
        preclose = float(data.get("preclose_px") or 0.0)
        for item in (data.get("volumeturnover") or []):
            if isinstance(item, (list, tuple)) and len(item) >= 3:
                vol_amt_map[str(item[0])] = (float(item[1]), float(item[2]))
    elif isinstance(data, list):
        trend_list, code, day, preclose = data, "", "", 0.0
    else:
        return pd.DataFrame()
    records = []
    for item in trend_list:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        t_time = str(item[0])
        px = float(item[1]) if item[1] is not None else None
        avg_px = float(item[2]) if len(item) > 2 and item[2] is not None else 0.0
        vol = float(item[3]) if len(item) > 3 and item[3] is not None else 0.0
        direction = int(item[4]) if len(item) > 4 and item[4] is not None else 0
        amount = 0.0
        if t_time in vol_amt_map:
            v_mapped, amt_mapped = vol_amt_map[t_time]
            if vol == 0.0:
                vol = v_mapped
            amount = amt_mapped
        elif avg_px > 0 and vol > 0:
            amount = round(avg_px * vol * 100, 2)
        change = round(px - preclose, 4) if preclose and px is not None else 0.0
        pct = round((px - preclose) / preclose * 100, 3) if preclose and px is not None else 0.0
        tstr = f"{day[:4]}-{day[4:6]}-{day[6:8]} {t_time}:00" if len(day) == 8 else t_time
        records.append({"code": code, "trade_time": tstr, "time": t_time, "price": px,
                        "avg_price": avg_px, "vol": vol, "amount": amount,
                        "direction": direction, "change": change, "pct_chg": pct})
    return pd.DataFrame(records)


def kline_day_to_df(records: List[Dict[str, Any]]):
    """v3/market/kline/day 的 `list` 记录 → 18 字段原生 DataFrame（不做 11 字段投影）。"""
    pd = _pd()
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    for col in ("open", "high", "low", "close", "prev_close", "change", "avg_price",
                "high_limit", "low_limit", "volume", "turnover", "turnover_rate",
                "amp_rate", "quote_rate", "is_paused", "is_st"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


POST = {
    "kline": kline_data_to_df,
    "kline_day": kline_day_to_df,
    "plate_kline": plate_kline_to_df,
    "finance": finance_data_to_df,
    "trend": trend_data_to_df,
}


# ════════════════════════════════════════════════════════════════════════
# 四、代码归一（官方 _to_tushare_ts_code / _normalize_symbol / _to_backend_exchange）
# ════════════════════════════════════════════════════════════════════════
_SUFFIX_MAP = {"SS": "SH", "SH": "SH", "XSHG": "SH", "SZ": "SZ", "XSHE": "SZ",
               "BJ": "BJ", "BSE": "BJ"}


def to_ts_code(symbol: str) -> str:
    """任意写法 → tushare 风格 ts_code（600519.SH / 000001.SZ / 920001.BJ）。"""
    s = str(symbol).strip().upper()
    if not s:
        return ""
    if "." in s:
        code, suffix = s.split(".", 1)
        return f"{code}.{_SUFFIX_MAP.get(suffix, suffix)}"
    if s.startswith(("6", "5")):
        return f"{s}.SH"
    if s.startswith(("0", "3")):
        return f"{s}.SZ"
    if s.startswith(("8", "4", "2", "9")):
        return f"{s}.BJ"
    return s


def bare_code(symbol: str) -> str:
    """ts_code → 6 位代码。"""
    s = str(symbol).strip().upper()
    return s.split(".")[0] if "." in s else s


def to_backend_exchange(exchange: Optional[str]) -> Optional[str]:
    if not exchange:
        return None
    mapping = {"SSE": "SS", "SZSE": "SZ", "BSE": "BJ", "SH": "SS", "SZ": "SZ", "BJ": "BJ",
               "GEM": "GEM", "KSH": "KSH", "STAR": "KSH", "SS": "SS", "ALL": "ALL"}
    return mapping.get(str(exchange).upper())


def to_tushare_exchange(code: str) -> str:
    c = bare_code(code)
    if c.startswith(("6", "5")):
        return "SSE"
    if c.startswith(("0", "3")):
        return "SZSE"
    if c.startswith(("8", "4", "2", "9")):
        return "BSE"
    return ""


# ════════════════════════════════════════════════════════════════════════
# 五、接口清单（68 条，来自官方 client.py 的 SHORTCUTS + 显式方法）
# ════════════════════════════════════════════════════════════════════════
def load_spec() -> Dict[str, Dict[str, Any]]:
    """读 data/zzshare_endpoints.json（官方 68 接口契约的机器可读真源）。"""
    raw = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    out: Dict[str, Dict[str, Any]] = {}
    for e in raw:
        out[e["name"]] = {
            "name": e["name"],
            "path": e["path"],
            "params": list(e.get("params") or []),
            "defaults": e.get("defaults"),
            "post": e.get("post"),
            "desc": e.get("desc") or "",
        }
    return out


SPEC = load_spec()

# 官方 SDK 里带独立实现（非裸路径模板）的 8 个方法：call()/frame() 必须优先派发给它们，
# 否则 stock_basic 的 exchange 别名（SSE→SS）与 daily 的 candle_mode 复权映射都会丢。
_EXPLICIT_METHODS = frozenset({
    "daily", "stk_mins", "rt_k", "stock_basic", "trend_minute",
    "plates_rank", "plates_rank_days", "plates_rank_days_new",
})


# ════════════════════════════════════════════════════════════════════════
# 六、客户端
# ════════════════════════════════════════════════════════════════════════
class ZzApi:
    """68 接口客户端。参数名与官方 zzshare.client.DataApi 完全一致。

    与官方差异（刻意）：
      * 走 data/throttle 的 `zzshare` 源族名额（跨进程最小间隔 + 并发上限 + 冷却）
      * 失败按异常类区分，不返回 None（官方 README 明确"失败抛异常"）
      * `request_stats` 记录 requests/attempts/elapsed，供效率基准直接消费
    """

    def __init__(self, token_: str = "", timeout: Any = None, base: str = ZZ_BASE,
                 max_retries: int = 2, backoff_factor: float = 1.0,
                 max_backoff: float = 15.0, session: Any = None,
                 use_cache: Optional[bool] = None):
        self.token = (token_ or "").strip() or token()
        self.use_cache = CACHE_ON if use_cache is None else bool(use_cache)
        self.base = str(base).rstrip("/")
        if timeout is None:
            timeout = _spec("timeout", (5, 30))
        if isinstance(timeout, (list, tuple)) and len(timeout) == 2:
            self.timeout = (float(timeout[0]), float(timeout[1]))
        else:
            self.timeout = (5.0, float(timeout))
        self.max_retries = max(0, int(max_retries))
        self.backoff_factor = max(0.0, float(backoff_factor))
        self.max_backoff = max(0.0, float(max_backoff))
        self._session = session
        self.request_stats: Dict[str, Any] = {"requests": 0, "attempts": 0,
                                              "elapsed_seconds": 0.0, "last_status": None}
        self._bind_shortcuts()

    # ---------------- HTTP ----------------
    def _sess(self):
        if self._session is None:
            import requests  # noqa: PLC0415
            s = requests.Session()
            try:
                s.trust_env = False                       # 本机代理会污染出口，与 ext_data 口径一致
            except Exception:                             # noqa: BLE001
                pass
            self._session = s
        return self._session

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:                             # noqa: BLE001
                pass
            self._session = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None):
        """带重试/退避/限流/配额/缓存的一跳 GET，返回已解包的业务数据。

        ★缓存与配额都在这个**唯一咽喉**上做：68 个接口（含显式方法）全部经此，
          因此不存在"某个接口绕过护栏"的漏网。
        """
        url = f"{self.base}/{str(path).lstrip('/')}"
        params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        headers = {"sdk-key": self.token, "User-Agent": UA, "Accept": "application/json"}
        key = _cache_key(path, params)
        ttl = _ttl_for(path, params) if self.use_cache else 0.0
        if ttl > 0:
            hit = cache_get(key)
            if hit is not None:
                self.request_stats["cache_hits"] = int(self.request_stats.get("cache_hits") or 0) + 1
                return hit
        # ★R798：匿名档对 token-only 接口**直接判不可用** —— 不发请求、不占匿名配额、不制造 429。
        #   放在缓存之后：有 token 时写入的缓存仍然可用（那是真数据）。
        if token_only(path) and self.token in ("", "anonymous"):
            raise ZzAuthError(
                "该接口需要 ZZSHARE_TOKEN（匿名档不支持，已跳过请求，未消耗配额）",
                status_code=401)
        # 该接口若在本地封禁期内：直接失败，**不触网**（既不打上游，也不污染整源冷却）
        bu = blocked_until(path)
        if bu > time.time():
            raise ZzRateLimitError(
                f"该接口临时封禁中，剩余 {int(bu - time.time())}s"
                f"（429 后的自我保护，其它接口不受影响）。建议配置 ZZSHARE_TOKEN。",
                status_code=429)
        started = time.monotonic()
        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                with _slot():
                    _quota_take()                     # 先占额度：到阈值立刻刹车，不打到 429
                    self.request_stats["attempts"] += 1
                    resp = self._sess().get(url, params=params, headers=headers,
                                            timeout=self.timeout)
                self.request_stats["last_status"] = getattr(resp, "status_code", None)
                status = resp.status_code
                try:
                    body = resp.json()
                except ValueError:
                    body = None
                if status == 200 and isinstance(body, dict):
                    _note_success()
                    _reset_streak()                       # 成功即清零"连续 429"计数
                    data = self._unwrap(body, status)
                    if ttl > 0:
                        cache_put(key, path, params, data)
                    return data
                # 429/5xx 可重试；其余不重试
                detail = ""
                if isinstance(body, dict):
                    detail = str(body.get("detail") or body.get("message") or body.get("msg") or "")
                detail = detail[:300] or f"HTTP {status}"
                if status == 429:
                    # ★2026-12-06：429 是**按接口**的（实测 rt_k 第 2 次就 429，当时配额 3/80）。
                    #   因此只封这个接口、且**不再调用 throttle.note_refusal** —— 否则整源
                    #   300s 共享冷却会把没违规的接口一起冻死。
                    #   只有"连续 N 个不同接口都 429"才升级为整源冷却（那才是账号级限流）。
                    streak = _set_block(path)
                    if streak >= BLOCK_ESCALATE:
                        _note_refusal(f"http 429 x{streak}", retry_after=_retry_after(resp))
                    raise ZzRateLimitError(
                        f"该接口被限流（已单独封禁 {int(BLOCK_SECONDS)}s，其余接口不受影响；"
                        f"连续 {streak}/{BLOCK_ESCALATE} 才会升级整源冷却）。"
                        f"建议配置 ZZSHARE_TOKEN。原始信息：{detail}", status_code=status)
                elif status in (400, 422):
                    raise ZzParameterError(detail, status_code=status)
                elif status in (401, 403):
                    raise ZzAuthError(detail, status_code=status)
                elif 500 <= status < 600:
                    last_exc = ZzHTTPError(detail, status_code=status)
                else:
                    raise ZzHTTPError(detail, status_code=status)
                if attempt >= self.max_retries:
                    break
            except (ZzParameterError, ZzAuthError, ZzBusinessError, ZzResponseError,
                    ZzConcurrencyError, ZzQuotaExceeded):
                # ★2026-12-06（68 接口验收台抓到的**真缺陷**）：这几类是"语义/资源"错误，
                #   必须**原样抛出**、不得包装成 ZzNetworkError、也不得重试。
                #   修前 `_unwrap()` 抛的 ZzBusinessError 会掉进下面的通用 `except Exception`，
                #   被包成 `ZzNetworkError: ZzBusinessError: 表不存在/需订阅` ——
                #   于是上层"按异常类降级"全部失效（业务限制被当成网络故障去重试），
                #   也正是它把验收台里的 BIZ_LIMIT/EMPTY 误判成了 NETWORK。
                raise
            except (ZzRateLimitError, ZzTimeoutError, ZzNetworkError, ZzHTTPError) as exc:
                # 可重试类：429 / 超时 / 连接 / 5xx
                last_exc = exc
                if attempt >= self.max_retries:
                    break
            except Exception as exc:                      # noqa: BLE001 - requests 各类异常
                name = type(exc).__name__
                if "Timeout" in name:
                    last_exc = ZzTimeoutError(f"{name}: {str(exc)[:200]}")
                elif "SSL" in name:
                    raise ZzNetworkError(f"TLS 校验失败: {str(exc)[:200]}") from exc
                elif "RequestException" in name or "Connection" in name:
                    last_exc = ZzNetworkError(f"{name}: {str(exc)[:200]}")
                else:
                    raise ZzNetworkError(f"{name}: {str(exc)[:200]}") from exc
                if attempt >= self.max_retries:
                    break
            delay = min(self.max_backoff, self.backoff_factor * (2 ** min(attempt, 30)))
            ra = _retry_after_from_exc(last_exc)
            if ra is not None:
                delay = max(delay, ra)
            if delay > 0:
                time.sleep(delay)
        self.request_stats["elapsed_seconds"] += max(0.0, time.monotonic() - started)
        if last_exc is not None:
            raise last_exc
        raise ZzNetworkError("请求未完成（无异常信息）")

    def _unwrap(self, body: Dict[str, Any], status: Optional[int] = None):
        """解包 {code, message, data} 信封；兼容 code=200 与 20000 两种。"""
        if "code" in body and "data" not in body:
            code = body.get("code")
            if code not in (200, 20000):
                raise ZzBusinessError(str(body.get("message") or code), status_code=status, code=code)
            raise ZzResponseError("成功响应缺少 data", status_code=status)
        if "code" in body:
            code = body.get("code")
            if code not in (200, 20000):
                raise ZzBusinessError(str(body.get("message") or code), status_code=status, code=code)
            return body.get("data")
        if "data" in body:
            return body.get("data")
        return body

    # ---------------- 通用调用 ----------------
    def query(self, path: str, params: Optional[Dict[str, Any]] = None):
        """任意路径直调（对应官方 api.query）。"""
        return self._get(path, params or {})

    def call(self, name: str, **kw):
        """按接口名调用（68 个之一），自动替换路径占位符、应用默认值、跑后处理。

        ★显式方法优先：daily / stk_mins / rt_k / stock_basic / trend_minute /
        plates_rank / plates_rank_days / plates_rank_days_new 在官方 SDK 里也是
        独立实现（带代码归一、参数校验、字段投影），不能再走 SPEC 的裸路径模板 ——
        否则 `stock_basic(exchange="SSE")` 会把 SSE 直接丢给后端（后端只认 SS）。
        ★额外 kwargs 一律透传成 query 参数（官方行为）：finance_range 的
        start_date/end_date、finance_pit 的 codes 都不在 SPEC 的 params 里，
        早期版本在这里做"参数白名单过滤"会把它们静默丢掉。
        """
        if name in _EXPLICIT_METHODS and hasattr(self, name):
            return getattr(self, name)(**kw)
        if name not in SPEC:
            raise ZzParameterError(f"未知接口: {name}（共 {len(SPEC)} 个，用 --list 查看）")
        e = SPEC[name]
        params = dict(e.get("defaults") or {})
        params.update({k: v for k, v in kw.items() if v is not None})
        path = e["path"]
        for p in e["params"]:
            ph = "{" + p + "}"
            if ph in path:
                if p not in params or params[p] in (None, ""):
                    raise ZzParameterError(f"缺少路径参数 '{p}' for {name}")
                path = path.replace(ph, str(params.pop(p)))
        data = self._get(path, params)
        fn = POST.get(e.get("post") or "")
        return fn(data) if fn else data

    def frame(self, name: str, **kw):
        """按接口名调用并**强制**返回 DataFrame（标量/列表也对齐成表）。"""
        pd = _pd()
        out = self.call(name, **kw)
        if hasattr(out, "columns"):
            return out
        if isinstance(out, list):
            try:
                return pd.DataFrame(out)
            except Exception:                             # noqa: BLE001
                return pd.DataFrame({"value": out})
        if isinstance(out, dict):
            for key in ("list", "items", "rows"):
                if isinstance(out.get(key), list):
                    return pd.DataFrame(out[key])
            return pd.DataFrame([out])
        return pd.DataFrame()

    def rows(self, name: str, **kw) -> List[Dict[str, Any]]:
        """按接口名调用并返回 list[dict]（落库/落 store 用）。"""
        df = self.frame(name, **kw)
        if df is None or getattr(df, "empty", True):
            return []
        return json.loads(df.to_json(orient="records", force_ascii=False))

    # ---------------- 快捷方法绑定（65 个） ----------------
    def _bind_shortcuts(self) -> None:
        """把 SPEC 里非显式方法的接口绑定成同名方法（与官方 SDK 的 SHORTCUTS 机制等价）。

        显式方法（daily / stk_mins / rt_k / stock_basic / trend_minute /
        plates_rank / plates_rank_days / plates_rank_days_new）在类体内定义，
        这里跳过，避免覆盖掉它们的参数归一逻辑。
        """
        explicit = {"daily", "stk_mins", "rt_k", "stock_basic", "trend_minute",
                    "plates_rank", "plates_rank_days", "plates_rank_days_new"}
        for name, e in SPEC.items():
            if name in explicit or hasattr(type(self), name):
                continue
            setattr(self, name, self._make_shortcut(name, e))

    def _make_shortcut(self, name: str, entry: Dict[str, Any]):
        params = list(entry["params"])
        defaults = entry.get("defaults") or {}
        post = entry.get("post")

        def method(*args, **kwargs):
            kw = dict(defaults)
            kw.update(kwargs)
            for i, val in enumerate(args):
                if i < len(params):
                    kw[params[i]] = val
            path = entry["path"]
            for p in params:
                ph = "{" + p + "}"
                if ph in path:
                    if p not in kw or kw[p] in (None, ""):
                        raise ZzParameterError(f"缺少路径参数 '{p}' for {name}")
                    path = path.replace(ph, str(kw.pop(p)))
            # 其余 kwargs 全部透传为 query 参数（与官方一致，不做白名单过滤）
            data = self._get(path, kw)
            fn = POST.get(post or "")
            return fn(data) if fn else data

        method.__name__ = name
        method.__doc__ = (f"{entry.get('desc')}\n\nAPI路径：{entry['path']}\n"
                          f"参数：{', '.join(params)}（路径参数自动替换）\n")
        return method

    # ---------------- 显式方法（官方另有独立实现，语义逐条对齐） ----------------
    def daily(self, ts_code: Optional[str] = None, trade_date: Optional[str] = None,
              start_date: Optional[str] = None, end_date: Optional[str] = None,
              offset: Optional[int] = None, limit: Optional[int] = None,
              fields: Optional[str] = None, **kwargs):
        """日线行情（tushare 兼容）。

        官方语义：ts_code 为空时 trade_date 必填（走全市场）；否则走单股区间。
        返回默认 11 字段；fields='all'（或 export_all=True）返回 18 字段原生口径。
        """
        pd = _pd()
        use_code = to_ts_code(ts_code) if ts_code else None
        td = str(trade_date).replace("-", "") if trade_date else None
        sd = str(start_date).replace("-", "") if start_date else None
        ed = str(end_date).replace("-", "") if end_date else None
        adj = str(kwargs.pop("adj", "") or "").lower()
        candle_mode = kwargs.pop("candle_mode", None)
        if candle_mode is None:
            candle_mode = {"qfq": 1, "hfq": 2}.get(adj, 0)
        params: Dict[str, Any] = {"candle_mode": candle_mode}
        if not use_code:
            if not td:
                raise ZzParameterError("当 ts_code 为空时，trade_date 不能为空")
            params["trade_date"] = td
            if offset is not None:
                params["offset"] = offset
            if limit is not None:
                params["limit"] = limit
            path = "v3/market/kline/day"
        else:
            params["get_type"] = "range"
            if td:
                params["start_date"] = td
                params["end_date"] = td
            else:
                if sd:
                    params["start_date"] = sd
                if ed:
                    params["end_date"] = ed
            if limit is not None:
                params["limit"] = limit
            if offset is not None:
                params["offset"] = offset
            path = f"v3/market/kline/day/{use_code}"
        data = self._get(path, params)
        records: List[Dict[str, Any]] = []
        data_code = None
        if isinstance(data, list):
            records = [x for x in data if isinstance(x, dict)]
        elif isinstance(data, dict):
            data_code = data.get("ts_code")
            if isinstance(data.get("list"), list):
                records = [x for x in data["list"] if isinstance(x, dict)]
        df = kline_day_to_df(records)
        export_all = str(kwargs.get("export_all", "")).lower() in ("true", "1", "yes")
        all_cols = ["ts_code", "trade_date", "open", "high", "low", "close", "volume",
                    "turnover", "factor", "prev_close", "avg_price", "high_limit",
                    "low_limit", "turnover_rate", "amp_rate", "quote_rate", "is_paused", "is_st"]
        default_cols = ["ts_code", "trade_date", "open", "high", "low", "close",
                        "pre_close", "change", "pct_chg", "vol", "amount"]
        if df.empty:
            return pd.DataFrame(columns=all_cols if (fields == "all" or export_all) else default_cols)
        if "ts_code" not in df.columns or df["ts_code"].isna().all():
            df["ts_code"] = use_code or data_code
        if "trade_date" not in df.columns:
            df["trade_date"] = ""
        df["trade_date"] = df["trade_date"].astype(str).str.replace("-", "", regex=False)
        # 官方把 volume/turnover/quote_rate 同时映射成 vol/amount/pct_chg 三套名字
        if "volume" in df.columns:
            df["vol"] = df["volume"]
        if "turnover" in df.columns:
            df["amount"] = df["turnover"]
        if "quote_rate" in df.columns:
            df["pct_chg"] = df["quote_rate"]
        if "prev_close" in df.columns:
            df["pre_close"] = df["prev_close"]
        if "change" not in df.columns and {"close", "pre_close"} <= set(df.columns):
            df["change"] = df["close"] - df["pre_close"]
        if "pct_chg" not in df.columns and {"change", "pre_close"} <= set(df.columns):
            df["pct_chg"] = df["change"] / df["pre_close"] * 100
        df = df.sort_values("trade_date", ascending=False).reset_index(drop=True)
        if fields == "all" or export_all:
            return df.reindex(columns=[c for c in all_cols if c in df.columns] or all_cols)
        wanted = [c.strip() for c in fields.split(",") if c.strip()] if fields else []
        if wanted:
            have = [c for c in wanted if c in df.columns]
            return df[have] if have else df.iloc[:, 0:0]
        return df.reindex(columns=[c for c in default_cols if c in df.columns])

    def stk_mins(self, ts_code: Optional[str] = None, trade_time: Optional[str] = None,
                 start_time: Optional[str] = None, end_time: Optional[str] = None,
                 freq: str = "1min", count: Optional[int] = None, **kwargs):
        """分钟 K 线（1min/5min/15min/30min/60min，单次最多返回最近 1000 根）。"""
        pd = _pd()
        use_code = to_ts_code(ts_code) if ts_code else None
        if not use_code:
            raise ZzParameterError("ts_code 不能为空")
        params: Dict[str, Any] = {"freq": freq}
        for key, val in (("trade_time", trade_time), ("start_time", start_time),
                         ("end_time", end_time)):
            if val:
                params[key] = val
        if count is not None:
            params["count"] = count
        data = self._get(f"v3/market/kline/minute/{use_code}", params)
        records: List[Dict[str, Any]] = []
        if isinstance(data, list):
            records = [x for x in data if isinstance(x, dict)]
        elif isinstance(data, dict) and isinstance(data.get("list"), list):
            records = [x for x in data["list"] if isinstance(x, dict)]
        cols = ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"]
        if not records:
            return pd.DataFrame(columns=cols)
        out = []
        for r in records:
            out.append({"ts_code": to_ts_code(str(r.get("code") or r.get("ts_code") or use_code)),
                        "trade_time": r.get("trade_time"),
                        "open": r.get("open"), "high": r.get("high"), "low": r.get("low"),
                        "close": r.get("close"), "vol": r.get("vol"), "amount": r.get("amount")})
        df = pd.DataFrame(out)
        for c in ("open", "high", "low", "close", "vol", "amount"):
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        return df.reindex(columns=cols).sort_values("trade_time", ascending=False).reset_index(drop=True)

    def rt_k(self, ts_code: str = "", **kwargs):
        """实时日线快照。ts_code 支持逗号多码与 60*.SH / 3*.SZ 通配符；fields='all' 取增强字段。

        ★需 token（官方 20 次/分钟）；匿名通常返回鉴权失败，上层应据异常降级。
        """
        pd = _pd()
        params: Dict[str, Any] = {}
        if ts_code:
            params["ts_code"] = ts_code
        data = self._get("v3/market/kline/realtime", params)
        records = []
        if isinstance(data, dict) and isinstance(data.get("list"), list):
            records = [x for x in data["list"] if isinstance(x, dict)]
        elif isinstance(data, list):
            records = [x for x in data if isinstance(x, dict)]
        base_cols = ["ts_code", "name", "pre_close", "high", "open", "low", "close", "vol",
                     "amount", "num", "ask_price1", "ask_volume1", "bid_price1", "bid_volume1"]
        if not records:
            return pd.DataFrame(columns=base_cols)
        df = pd.DataFrame(records)
        for c in ("pre_close", "open", "high", "low", "close", "vol", "amount", "num",
                  "ask_price1", "ask_volume1", "bid_price1", "bid_volume1", "quote_rate",
                  "high_limit", "low_limit", "turnover_rate", "market_value",
                  "circulation_value", "min5_chgpct", "ttm_pe_rate", "eps_ttm",
                  "auction_vol", "auction_val", "auction_px"):
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        if str(kwargs.get("fields", "")) == "all":
            return df
        return df.reindex(columns=[c for c in base_cols if c in df.columns])

    def stock_basic(self, ts_code: Optional[str] = None, exchange: Optional[str] = None,
                    list_status: str = "L", is_hs: Optional[str] = None,
                    fields: Optional[str] = None, name: Optional[str] = None, **kwargs):
        """股票基础信息（tushare 兼容）。exchange=SSE/SZSE/BSE/GEM/KSH/ALL，list_status=L/D/P。"""
        pd = _pd()
        status = (list_status or "L").upper()
        if status not in {"L", "D", "P"}:
            raise ZzParameterError("list_status 仅支持 L/D/P")
        backend = to_backend_exchange(exchange)
        if exchange and backend is None:
            raise ZzParameterError("exchange 仅支持 SSE/SZSE/BSE/SH/SZ/BJ/GEM/KSH/STAR/SS/ALL")
        ordered = ["ts_code", "symbol", "name", "area", "industry", "fullname", "enname",
                   "cnspell", "market", "exchange", "curr_type", "list_status",
                   "list_date", "delist_date", "is_hs"]
        if status == "P":
            df = pd.DataFrame(columns=ordered)
        else:
            query_status = "ALL" if status not in {"L", "D"} else status
            ex_list = [backend] if backend else ["SS", "KSH", "SZ", "GEM", "BJ"]
            rows: List[Dict[str, Any]] = []
            for ex in ex_list:
                data = self._get("v3/open/stocks/list",
                                 {"exchange": ex, "list_status": query_status, "format": "records"})
                if isinstance(data, dict) and isinstance(data.get("list"), list):
                    rows.extend(data["list"])
            wanted = {bare_code(x) for x in ts_code.split(",")} if ts_code else None
            out = []
            for r in rows:
                code = str(r.get("code", "")).strip()
                if not code or (wanted is not None and code not in wanted):
                    continue
                nm = str(r.get("name", "")).strip()
                if name and name not in nm:
                    continue
                type_code = str(r.get("type_code", "")).upper()
                market = "创业板" if type_code == "GEM" else ("科创板" if "KSH" in type_code else "")
                out.append({"ts_code": to_ts_code(code), "symbol": code, "name": nm,
                            "area": "", "industry": "", "fullname": nm, "enname": "",
                            "cnspell": "", "market": market,
                            "exchange": to_tushare_exchange(code), "curr_type": "CNY",
                            "list_status": str(r.get("list_status", query_status)).upper(),
                            "list_date": "", "delist_date": "", "is_hs": ""})
            df = pd.DataFrame(out)
            if df.empty:
                df = pd.DataFrame(columns=ordered)
            else:
                df = df[ordered].drop_duplicates(subset=["ts_code"]).reset_index(drop=True)
        if is_hs and str(is_hs).upper() in {"H", "S"}:
            df = df.iloc[0:0]
        if fields:
            req = [c.strip() for c in fields.split(",") if c.strip()]
            have = [c for c in req if c in df.columns]
            return df[have] if have else df.iloc[:, 0:0]
        return df

    def trend_minute(self, code: str, date: Optional[str] = None, as_df: bool = False):
        """个股/板块分时（1 分钟）。date 支持 YYYYMMDD / YYYY-MM-DD。"""
        if date:
            clean = str(date).replace("-", "")
            d = (f"{clean[:4]}-{clean[4:6]}-{clean[6:]}" if len(clean) == 8 else str(date))
            data = self.query(f"v3/market/trend/{code}/date/{d}")
        else:
            data = self.query(f"v3/market/trend/{code}")
        return trend_data_to_df(data) if as_df else data

    plate_minute = trend_minute
    plate_fenshi = trend_minute

    def plates_rank(self, plate_type: int, date1: str, limit: int = 10):
        """板块热度排名（plate_type: 17题材/15概念/14行业/24同花顺行业/25同花顺概念）。"""
        return self.query(f"v3/market/plates/{plate_type}/rank",
                          {"date1": date1, "limit": limit})

    def plates_rank_days(self, plate_type: int, date2: str, n_days: int = 5,
                         n_type: int = 3, limit: int = 10):
        """板块区间累计排名（n_type: 1涨幅/3净额/9强度）。"""
        return self.query(f"v3/market/plates/{plate_type}/rank/days",
                          {"date2": date2, "n_days": n_days, "n_type": n_type, "limit": limit})

    def plates_rank_days_new(self, plate_type: int, date2: str, n_days: int = 5,
                             n_type: int = 3, limit: int = 20, prev_days: int = 3):
        """板块区间排名 + 是否前几天新进。"""
        return self.query(f"v3/market/plates/{plate_type}/rank/days/new",
                          {"date2": date2, "n_days": n_days, "n_type": n_type,
                           "limit": limit, "prev_days": prev_days})


def _retry_after(resp: Any) -> Optional[float]:
    try:
        raw = resp.headers.get("Retry-After")
        return float(raw) if raw else None
    except Exception:                                     # noqa: BLE001
        return None


def _retry_after_from_exc(exc: Optional[Exception]) -> Optional[float]:
    return getattr(exc, "retry_after", None) if exc is not None else None


_SINGLETON: Dict[str, Any] = {}


def api(token_: str = "", **kw) -> ZzApi:
    """进程级单例（复用 HTTP 连接；并发线程建议各自 new ZzApi）。"""
    key = token_ or "default"
    if key not in _SINGLETON:
        _SINGLETON[key] = ZzApi(token_=token_, **kw)
    return _SINGLETON[key]


# ════════════════════════════════════════════════════════════════════════
# 七、能力分组 + 统一取数（供效率对比与自动切换）
# ════════════════════════════════════════════════════════════════════════
CAPS: Dict[str, List[str]] = {
    "daily_bar": ["daily"],
    "minute_bar": ["stk_mins"],
    "quote": ["rt_k"],
    "calendar": ["trade_days"],
    "static_basic": ["stock_basic", "stock_info"],
    "trend": ["trend_minute", "trend_minute_date"],
    "sentiment": ["market_sentiment", "market_hot_sentiment", "market_style",
                  "open_sentiment_data", "sentiment_timing", "sentiment_trend",
                  "sentiment_trend_range", "sentiment_market_hot_day", "sentiment_hot_day",
                  "sentiment_bull_data", "updown_distribution", "uplimit_trend", "pct_tier",
                  "pct_tier_ladder"],
    "limit_review": ["uplimit_hot", "uplimit_stocks", "review_uplimit_reason",
                     "review_uplimit_hot_step", "review_uplimit_hot_open",
                     "review_uplimit_reason_open", "stock_uplimit_reason",
                     "stock_uplimit_reason_history"],
    "lhb": ["lhb_list", "lhb_detail", "lhb_stock_history", "lhb_trader_history"],
    # ★2026-12-06：`plates_rank` 必须排在 `plates_list` 之前 —— 效率基准测的是 plates_rank
    #   （板块热度排名），若 fetch("sector") 默认走 plates_list（板块清单，522 行），
    #   就会出现"用 A 接口的数据去对 B 接口的耗时"，择优结论直接失效。
    "sector": ["plates_rank", "plates_list", "plates_trend", "plates_stocks",
               "plates_rank_days", "plates_rank_days_new", "market_plate_stocks",
               "market_plate_popular_reason", "plate_kline"],
    "ths_board": ["ths_boards", "ths_board_members", "ths_stock_boards", "ths_boards_coverage"],
    "hot": ["ths_hot_top", "stock_ths_hot"],
    "topic": ["topic_table_list", "topic_table_detail", "topic_table_stocks",
              "topic_kline", "topic_anchor_ranking"],
    "movement": ["movement_alerts", "zdjk_get"],
    "uplimit_mv": ["uplimit_market_value"],
    "report": ["ai_report_list", "ai_report_detail"],
    "finance": ["finance_valuation", "finance_indicator", "finance_income", "finance_balance",
                "finance_cash_flow", "finance_pit", "finance_range", "finance_stock",
                "finance_latest"],
}
CAP_OF: Dict[str, str] = {ep: cap for cap, eps in CAPS.items() for ep in eps}


def caps() -> Dict[str, Any]:
    """能力分组概览（含每个能力覆盖的接口数）。"""
    return {"ok": True, "source": "zzshare", "n_endpoints": len(SPEC),
            "caps": {k: {"endpoints": v, "n": len(v)} for k, v in CAPS.items()}}


def fetch(cap: str, **kw) -> Dict[str, Any]:
    """按能力取数（自动选用该能力下的第一个接口），返回统一结构：

    {ok, cap, source, endpoint, rows, seconds, df, error?}

    失败**不抛**：返回 ok=False 与 error，让 datafeed 这类调度器照常降级到别的源。
    """
    if cap not in CAPS:
        return {"ok": False, "cap": cap, "source": "zzshare",
                "error": f"未知能力 {cap}（可选：{', '.join(CAPS)}）"}
    ep = kw.pop("endpoint", None) or CAPS[cap][0]
    t0 = time.time()
    try:
        a = api()
        df = a.frame(ep, **kw)
        return {"ok": True, "cap": cap, "source": "zzshare", "endpoint": ep,
                "rows": int(len(df)), "seconds": round(time.time() - t0, 3),
                "df": df, "empty": bool(len(df) == 0)}
    except Exception as exc:                              # noqa: BLE001
        return {"ok": False, "cap": cap, "source": "zzshare", "endpoint": ep,
                "seconds": round(time.time() - t0, 3),
                "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


# ════════════════════════════════════════════════════════════════════════
# 八、日线 → bars.db 口径（与 DSHQuant 主源协作的关键一环）
# ════════════════════════════════════════════════════════════════════════
def daily_bar_rows(df, adjust: Optional[str] = None, source: str = "zzshare") -> List[Dict[str, Any]]:
    """把 zzshare 日线 DataFrame 转成 bars.db::daily_bar 的 14 列口径。

    口径映射（已与库内实测样本逐字段对齐）：
      code←ts_code(纯6位) / date←trade_date(YYYY-MM-DD) / preclose←prev_close
      volume←volume(股) / amount←turnover(元) / turn←turnover_rate(%)
      pct_chg←quote_rate(%) / is_st←is_st(0/1) / adjust / source
    """
    if df is None or getattr(df, "empty", True):
        return []
    out: List[Dict[str, Any]] = []
    for r in df.to_dict("records"):
        code = bare_code(r.get("ts_code") or "")
        if not code:
            continue
        d = str(r.get("trade_date") or "")
        if len(d) == 8 and d.isdigit():
            d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        adj = adjust
        if adj is None:
            adj = "qfq" if float(r.get("candle_mode") or 0) == 1 else (
                "hfq" if float(r.get("candle_mode") or 0) == 2 else "none")
        out.append({
            "code": code, "date": d[:10],
            "open": _f(r.get("open")), "high": _f(r.get("high")),
            "low": _f(r.get("low")), "close": _f(r.get("close")),
            "preclose": _f(r.get("prev_close") or r.get("pre_close")),
            "volume": _f(r.get("volume") or r.get("vol")),
            "amount": _f(r.get("turnover") or r.get("amount")),
            "turn": _f(r.get("turnover_rate")),
            "pct_chg": _f(r.get("quote_rate") or r.get("pct_chg")),
            "is_st": int(_f(r.get("is_st")) or 0),
            "adjust": adj, "source": source,
        })
    return out


def _f(v: Any) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def ensure_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def ingest_daily(codes: Iterable[str], start: str, end: str, adjust: str = "none",
                 chunk_days: int = 400) -> Dict[str, Any]:
    """把日线落到 data/cache/zzshare.db::daily_bar（独立库，不动 bars.db 主库）。

    ★为什么不直接写 bars.db：主库有 4580 万行且被 8 个下游消费，跨源回填必须走
      既有 `incremental_daily_astock.py` 的合并与复权重算链（否则会污染 qfq 基准）。
      本函数只负责"把 zzshare 的货卸到自己的库"，合并由上层决定。
    """
    pd = _pd()
    ensure_db()
    codes = [bare_code(c) for c in codes if bare_code(c)]
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    for code in codes:
        try:
            df = api().daily(ts_code=to_ts_code(code), start_date=start, end_date=end, adj=adjust)
        except Exception as exc:                          # noqa: BLE001
            errors.append(f"{code}: {type(exc).__name__}: {str(exc)[:80]}")
            continue
        if df is None or df.empty:
            continue
        if "candle_mode" not in df.columns:
            df = df.assign(candle_mode={"qfq": 1, "hfq": 2}.get(adjust, 0))
        rows.extend(daily_bar_rows(df, adjust=adjust))
    if not rows:
        return {"ok": False, "rows": 0, "codes": len(codes), "errors": errors[:10]}
    cols = ["code", "date", "open", "high", "low", "close", "preclose", "volume",
            "amount", "turn", "pct_chg", "is_st", "adjust", "source"]
    con = sqlite3.connect(str(DB_PATH))
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS daily_bar(
            code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
            preclose REAL, volume REAL, amount REAL, turn REAL, pct_chg REAL,
            is_st INTEGER, adjust TEXT, source TEXT,
            PRIMARY KEY(code, date, adjust))""")
        con.executemany(
            "INSERT OR REPLACE INTO daily_bar(code,date,open,high,low,close,preclose,"
            "volume,amount,turn,pct_chg,is_st,adjust,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [tuple(r[c] for c in cols) for r in rows])
        con.commit()
        total = con.execute("select count(*) from daily_bar").fetchone()[0]
    finally:
        con.close()
    return {"ok": True, "rows": len(rows), "codes": len(codes), "db_total": total,
            "db": str(DB_PATH), "errors": errors[:10]}


# ════════════════════════════════════════════════════════════════════════
# 九、探活 / 计时（效率评估的原料）
# ════════════════════════════════════════════════════════════════════════
PROBE_ARGS: Dict[str, Dict[str, Any]] = {
    "daily_bar": {"endpoint": "daily", "ts_code": "600519.SH",
                  "start_date": "20260101", "end_date": "20260110"},
    "minute_bar": {"endpoint": "stk_mins", "ts_code": "600519.SH",
                   "trade_time": "20261203", "freq": "1min"},
    "quote": {"endpoint": "rt_k", "ts_code": "600519.SH"},
    "calendar": {"endpoint": "trade_days", "days": 5},
    "static_basic": {"endpoint": "stock_basic", "exchange": "SSE", "fields": "ts_code"},
    "trend": {"endpoint": "trend_minute", "code": "600519", "as_df": True},
    "sentiment": {"endpoint": "market_sentiment", "date1": "2026-11-25", "date2": "2026-12-04"},
    "limit_review": {"endpoint": "uplimit_hot", "date1": "2026-12-04"},
    "lhb": {"endpoint": "lhb_list", "date1": "2026-12-04"},
    "sector": {"endpoint": "plates_rank", "plate_type": 17, "date1": "2026-12-04", "limit": 10},
    "ths_board": {"endpoint": "ths_boards", "kind": "industry"},
    "hot": {"endpoint": "ths_hot_top", "date1": "2026-12-04", "top_n": 20},
    "topic": {"endpoint": "topic_table_list", "page": 1, "limit": 5},
    "movement": {"endpoint": "movement_alerts", "date1": "2026-12-04", "limit": 20},
    "uplimit_mv": {"endpoint": "uplimit_market_value", "date1": "2026-11-01",
                   "date2": "2026-12-04"},
    "report": {"endpoint": "ai_report_list", "page": 1, "page_size": 5},
    "finance": {"endpoint": "finance_valuation", "date_value": "2026-09-30"},
}


# ── token 写入与自检（★2026-12-07）──────────────────────────────────────────
def _cred_file() -> Path:
    """凭据文件路径：优先 %APPDATA%\\zzshare\\credentials.env，退到仓内 config/。"""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "zzshare" / "credentials.env"
    return BASE / "config" / "credentials.env"


def set_token(key: str, verify: bool = True) -> Dict[str, Any]:
    """写入凭据文件并（可选）当场验证。返回 {ok, path, verified, detail, unlocked}。"""
    key = str(key or "").strip()
    out: Dict[str, Any] = {"ok": False, "path": str(_cred_file())}
    if len(key) < 8 or " " in key:
        out["detail"] = "token 太短或含空格，请检查是否复制完整"
        return out
    p = _cred_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        if p.exists():
            for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
                if not ln.strip().startswith("ZZSHARE_TOKEN="):
                    lines.append(ln)
        lines.append(f"ZZSHARE_TOKEN={key}")
        p.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    except Exception as exc:                              # noqa: BLE001
        out["detail"] = f"写入失败 {type(exc).__name__}: {exc}"
        return out
    out["ok"] = True
    # 清缓存，让 token() 立刻读到新值
    _TOKEN_CACHE.update({"at": 0.0, "value": ""})
    out["token_state"] = "configured" if token() != "anonymous" else "anonymous"

    if verify:
        try:
            c = ZzApi(use_cache=False)
            r = c.call("trend_minute", code="600519")   # 典型 token-only 接口
            unlocked = bool(r)
            out["verified"] = unlocked
            out["unlocked"] = unlocked
            out["detail"] = "token 有效，token-only 接口已可用" if unlocked else "token 已写入但接口仍返回空"
        except Exception as exc:                          # noqa: BLE001
            out["verified"] = False
            out["detail"] = f"token 已写入，但验证失败：{type(exc).__name__}: {str(exc)[:120]}"
    return out


def token_status() -> Dict[str, Any]:
    """当前 token 来源与**可解锁接口**清单（不探测，只读配置）。"""
    env = os.environ.get("ZZSHARE_TOKEN", "").strip()
    src = ""
    if env:
        src = "环境变量 ZZSHARE_TOKEN"
    else:
        for cand in (_cred_file(), BASE / "config" / "credentials.env"):
            try:
                if cand.exists():
                    for ln in cand.read_text(encoding="utf-8", errors="replace").splitlines():
                        if ln.strip().startswith("ZZSHARE_TOKEN="):
                            src = str(cand)
                            break
            except Exception:                             # noqa: BLE001
                pass
            if src:
                break
    if not src:
        try:
            import yaml  # noqa: PLC0415
            cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
            if str(((cfg.get("data") or {}).get("zzshare") or {}).get("token") or "").strip():
                src = "config/params.yaml → data.zzshare.token"
        except Exception:                                 # noqa: BLE001
            pass
    locked = [n for n, e in SPEC.items() if token_only(e.get("path") or "")]
    return {"ok": True, "configured": bool(src), "source": src or "（未配置，匿名档）",
            "token_only_endpoints": len(locked), "token_only_names": locked,
            "how_to": "python -X utf8 -m data.zzshare_source --set-token <你的KEY>"}

def probe(caps_: Optional[Iterable[str]] = None, save: bool = True,
          use_cache: bool = True) -> Dict[str, Any]:
    """逐能力探活并计时（每个能力只用其默认接口的最小参数）。

    use_cache=False 时用独立无缓存客户端 —— 探活要反映**网络真实状态与延迟**；
    用缓存会把"磁盘命中"当成"接口很快"，数据页的"最近耗时"就失真。
    """
    want = list(caps_ or CAPS.keys())
    _client = api() if use_cache else ZzApi(use_cache=False)
    results: List[Dict[str, Any]] = []
    for cap in want:
        args = dict(PROBE_ARGS.get(cap) or {})
        ep = args.pop("endpoint", None) or (CAPS[cap][0] if cap in CAPS else "")
        t0 = time.time()
        try:
            df = _client.frame(ep, **args)
            sec = time.time() - t0
            results.append({"cap": cap, "endpoint": ep, "ok": True,
                            "seconds": round(sec, 3), "rows": int(len(df))})
        except Exception as exc:                          # noqa: BLE001
            _msg = str(exc)
            results.append({"cap": cap, "endpoint": ep, "ok": False,
                            "seconds": round(time.time() - t0, 3),
                            "error": f"{type(exc).__name__}: {_msg[:160]}",
                            # ★R798：匿名档对 token-only 接口是**本地直接判**（不发请求），
                            #   也要如实标成「需 token」，否则页会把「缺凭据」误读成「接口坏了」。
                            "needs_token": ("sdk-key" in _msg.lower() or "鉴权" in _msg
                                            or "zzshare_token" in _msg.lower()
                                            or "匿名档不支持" in _msg)})
    n_ok = sum(1 for r in results if r.get("ok"))
    payload = {"ok": True, "source": "zzshare",
               "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "token_present": token() != "anonymous",
               "n_ok": n_ok, "n_total": len(results), "results": results}
    if save:
        try:
            STATS_PATH.parent.mkdir(parents=True, exist_ok=True)
            # ★2026-12-06：**全失败不覆盖旧快照**。配额耗尽/整源冷却时 probe 会 0/N，
            #   若照旧覆盖，数据页所有能力卡立刻变"失败"——把一次环境抖动固化成页面事实。
            #   改为写 .degraded.json 留证，并保留上一份较好快照。
            if n_ok == 0 and results:
                degraded = STATS_PATH.with_suffix(".degraded.json")
                payload["degraded"] = "全部失败，未覆盖主快照（保留上次较好结果）"
                degraded.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
            else:
                STATS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
        except Exception:                                 # noqa: BLE001
            pass
    return payload


# ════════════════════════════════════════════════════════════════════════
# 十、CLI
# ════════════════════════════════════════════════════════════════════════
def _parse_args(pairs: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for p in pairs or []:
        if "=" not in p:
            raise SystemExit(f"--arg 需 key=value，收到 {p!r}")
        k, v = p.split("=", 1)
        for cast in (int, float):
            try:
                v = cast(v)
                break
            except (TypeError, ValueError):
                continue
        out[k.strip()] = v
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="自在量化 zzshare 68 接口移植层")
    ap.add_argument("--list", action="store_true", help="列出 68 个接口")
    ap.add_argument("--caps", action="store_true", help="按能力分组")
    ap.add_argument("--probe", action="store_true", help="逐能力探活计时")
    ap.add_argument("--call", default="", help="按接口名调用，配合 --arg")
    ap.add_argument("--arg", action="append", default=[], help="key=value，可多次")
    ap.add_argument("--daily", default="", help="快捷取日线：逗号分隔代码")
    ap.add_argument("--start", default="", help="起始日 YYYYMMDD")
    ap.add_argument("--end", default="", help="结束日 YYYYMMDD")
    ap.add_argument("--adj", default="none", choices=["none", "qfq", "hfq"])
    ap.add_argument("--ingest", action="store_true", help="落 data/cache/zzshare.db")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--rows", action="store_true", help="以 bars.db 口径输出行")
    ap.add_argument("--quota", action="store_true", help="查看本小时配额与 token 状态")
    ap.add_argument("--cache-stats", action="store_true", help="查看响应缓存统计")
    ap.add_argument("--cache-clear", action="store_true", help="清空响应缓存")
    ap.add_argument("--no-cache", action="store_true", help="本次调用不走缓存")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--set-token", default="",
                    help="写入 ZZSHARE_TOKEN 到凭据文件并当场验证")
    ap.add_argument("--token-status", action="store_true",
                    help="报告 token 来源与可解锁的 token-only 接口")
    a = ap.parse_args(argv)

    if a.token_status:
        st = token_status()
        if a.json:
            print(json.dumps(st, ensure_ascii=False, indent=1))
        else:
            print(f"token 是否配置：{'是' if st['configured'] else '否'}")
            print(f"来源：{st['source']}")
            print(f"受限接口：{st['token_only_endpoints']} 个 "
                  f"({'、'.join(st['token_only_names'][:8])}{' …' if st['token_only_endpoints'] > 8 else ''})")
            print(f"配置方法：{st['how_to']}")
        return 0

    if a.set_token:
        r = set_token(a.set_token)
        if a.json:
            print(json.dumps(r, ensure_ascii=False, indent=1))
        else:
            print(f"凭据文件：{r['path']}")
            print(f"写入：{'成功' if r.get('ok') else '失败'}")
            if r.get("verified") is not None:
                print(f"验证：{'通过' if r['verified'] else '未通过'} — {r.get('detail', '')}")
            elif r.get("detail"):
                print(f"说明：{r['detail']}")
        return 0 if r.get("ok") else 1

    if a.no_cache:
        globals()["CACHE_ON"] = False
        try:
            api().use_cache = False
        except Exception:                                 # noqa: BLE001
            pass

    if a.quota:
        out = {"ok": True, **quota_status(),
               "token_state": "已配置" if token() != "anonymous" else "匿名",
               "cache": cache_stats()}
    elif a.cache_stats:
        out = cache_stats()
    elif a.cache_clear:
        out = cache_clear()
    elif a.list:
        out = {"ok": True, "n": len(SPEC),
               "endpoints": [{"name": k, "path": v["path"], "params": v["params"],
                              "cap": CAP_OF.get(k, ""), "desc": v["desc"]}
                             for k, v in sorted(SPEC.items())]}
    elif a.caps:
        out = caps()
    elif a.probe:
        out = probe()
    elif a.call:
        try:
            df = api().frame(a.call, **_parse_args(a.arg))
            out = {"ok": True, "endpoint": a.call, "rows": int(len(df)),
                   "columns": list(df.columns), "head": df.head(a.limit).to_dict("records")}
        except Exception as exc:                          # noqa: BLE001
            out = {"ok": False, "endpoint": a.call, "error": f"{type(exc).__name__}: {exc}"}
    elif a.daily:
        codes = [c.strip() for c in a.daily.split(",") if c.strip()]
        end = a.end or datetime.now().strftime("%Y%m%d")
        start = a.start or f"{int(end[:4]) - 1}{end[4:]}"
        if a.ingest:
            out = ingest_daily(codes, start, end, adjust=a.adj)
        else:
            frames = []
            for c in codes:
                try:
                    frames.append(api().daily(ts_code=c, start_date=start, end_date=end, adj=a.adj))
                except Exception as exc:                  # noqa: BLE001
                    frames.append(None)
                    print(f"[warn] {c}: {exc}", file=sys.stderr)
            pd = _pd()
            df = pd.concat([f for f in frames if f is not None and not f.empty],
                           ignore_index=True) if frames else pd.DataFrame()
            rows = daily_bar_rows(df, adjust=a.adj) if a.rows else []
            out = {"ok": True, "codes": len(codes), "rows": int(len(df)),
                   "columns": list(df.columns), "head": df.head(a.limit).to_dict("records")}
            if a.rows:
                out["bar_rows_head"] = rows[:a.limit]
                out["bar_rows"] = len(rows)
    elif a.ingest:
        pd = _pd()
        df = api().stock_basic(exchange="ALL", fields="ts_code")
        codes = [bare_code(x) for x in df.get("ts_code", [])][:a.limit] if len(df) else []
        end = a.end or datetime.now().strftime("%Y%m%d")
        start = a.start or f"{datetime.now().year - 1}{end[4:]}"
        out = ingest_daily(codes, start, end, adjust=a.adj)
    else:
        out = {"ok": False, "error": "需要 --list/--caps/--probe/--call/--daily/--ingest"}

    print(json.dumps(out, ensure_ascii=False) if a.json
          else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
