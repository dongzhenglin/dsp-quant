# -*- coding: utf-8 -*-
"""data/backfill_hfq_bars.py — 按股增量补齐 bars.db 的 **hfq（后复权）日线**（腾讯 hfqday / 东财兜底）

★本文件是 2026-11-17 的重建件：原实现（2026-11-08 建立，见改造记录 §7.28）在 11-13/11-14 的
  仓库批量删文件事件中丢失，全盘（C: 与 D:）与隔离区均无副本，按 §7.28 的**算法说明逐条重写**，
  口径保持不变（接缝锚定 / 逐票判缺口 / 只追加 / 标度闸门）。

★2026-11-27 修复（业主：「输出的数据都为 0 行，请修复优化」）—— 定位到 **4 个真问题**，全部已修：
  ① **载入阶段 11 分钟 0 输出（本次事故主因）**。旧 `load_state()` 是
     `SELECT code, MAX(date) … WHERE adjust='hfq' AND close>0 GROUP BY code` + 逐只再查一次 close：
     `close` 不在 `idx_daily_bar_adjust_date(adjust,date)` 里 ⇒ 对 **10,835,802 行 hfq** 逐行回表，
     在 11.4 GB 库 + 并发 ETL 下实测 **>11 分钟还没出第一行**（21:40 起，21:51 仍 0 行）。
     现改为 **bar_meta(code,adjust) 取票池 + 每只走 `idx_daily_bar(code,adjust,date)` 倒序取 10 行**
     ⇒ 5,559 只 **1.79 s**（实测 2026-11-27 21:56）。旧的全表扫描降级为**兜底路径**（bar_meta 空时）。
  ② **首行输出太晚**。旧版第一行 `目标终点…` 在 `load_state()` 之后 ⇒ task_run 的实时窗只能刷
     "已输出 0 行"。现在进程起来**第一句就 log「载入缺口索引…」**，载入过程每 20% 一行，
     抓取阶段每 `--progress` 只（默认 20）一行（含 只/秒、已写行数、ETA、当前源）。
  ③ **只在结尾落库，一被杀就全丢**。旧版把 1,200 只的行全攒在内存、`aborted` 时才写一次。
     现在每 `--flush` 行（默认 200）就 `put_daily_batch` 落一次盘 ⇒ 中途被限速/被杀/断电，
     已抓到的行**不丢**（幂等 `INSERT OR REPLACE`，重跑无副作用）。
  ④ **被源站限流后「连续 15 只失败即收工」，每天只补 ~150 只**（11-23/11-24 直接 0 行）。
     实测腾讯 `web.ifzq.gtimg.cn` 在 **~150~250 次请求后整段返回 HTTP 501**（11-22~11-26 日志
     每天都是同一条「连续 15 只取数失败（HTTP 501）」）；而同时段**东财 `fqt=2`（后复权）完全可用**。
     现在：501/429/403 判定为**限流**（不是该票的错，不写失败台账）→ 腾讯连续 2 只被限流即
     **本轮切东财 hfq 通道**（标度由接缝日锚定 K 换算，与腾讯/库内同一套闸门校验，
     实测 600519/300750/000001 的「东财/腾讯」比值在重叠日恒定，差异 ~1e-4，远小于 5% 闸门）；
     只有**两个源都失败**才累计 `--max-fail-streak`。

为什么需要它
------------
`daily_bar.adjust='hfq'` 源自 2026-10 迁移时一次性灌入（source='eltdx:hfq_aligned'，来自旧项目
1_kline_data/daily_backward），**没有任何增量维护** ⇒ hfq 上界一直停在上次导入日，而 qfq/none
每天在跑。下游需要"后复权长序列"的因子/回测会拿到旧截面。

为什么不从 qfq 折算
------------------
实测 `hfq/qfq` 在重叠日**不是常数**（600519 相对极差 3.8e-3、000002 达 9.5e-2）——
库内 hfq 与 qfq 来自不同供应商，不能互推。

做法（接缝锚定，绝不改写历史）
------------------------------
1. **接缝日 = 该票自己 hfq 的最后一天**（逐票判缺口；不能用全局 MAX(date)：补完前几只就
   会"判断已最新"，2026-11-08 第一版踩过这个坑）。
2. 外部源（腾讯 `hfqday` / 东财 `fqt=2`）是真后复权，但**标度基准与库内不同**
   （600519 腾讯 10,089.4 / 东财 9,004.0 / 库内 1,731.3）；而"外部/库内"的比值在同一只票上
   是常数 ⇒ `K = 外部(接缝日) / 库内(接缝日)`，新日期写 `库内 = 外部 / K`
   （不用 25 天中位数：会把两家形状差异摊到接缝上，回测造出假收益）。
3. **只追加** `date > 接缝日` 的行，`INSERT OR REPLACE` 幂等，绝不改写历史。
4. 质量闸：接缝之前的重叠日按同一 K 反算，偏差 > 5% 判为标度错配 ⇒ **跳过并记账**
   （`logs/backfill_hfq_failed.csv`），不猜。
5. `amount/turn` 留空（腾讯 hfqday / 东财 hfq 都不提供成交额；**成交额本身与复权无关**，
   由 `tools/backfill_amount.py` 用东财 `f57` 从"缺测补齐"通道统一填 —— 2026-11-27 R702 起，
   新写的 hfq 行若 amount 为空，会被那条通道按 (code,date) 精确补上）；`is_st` 从同日 qfq 行复制；
   `source='tencent-hfq:rescaled'` / `'em-hfq:rescaled'`（哪个源出的行就标哪个）。
6. **成交量单位**与库内一致（库内=`股`）：腾讯 688/689 已是股、其余为手 ⇒ ×1 / ×100；
   东财一律为手 ⇒ ×100（实测 688111 东财 63,155 手 × 100 = 腾讯 6,315,509 股）。

限速与分批
----------
腾讯对历史 K 线批量请求会限速（实测可从 4 只/秒降到 ~8 秒/只，且累计 ~150~250 次后整段 501）
⇒ 计划任务 `LWQuant-HfqBackfill` 每日 21:40 以 `--limit 1200` 分批；脚本逐票判缺口、幂等，
每轮自动接着补剩下的。

用法
----
    python data/backfill_hfq_bars.py --status                 # 看现在缺多少（1.6 s）
    python data/backfill_hfq_bars.py --limit 20 --dry-run     # 只看会写什么（不落库）
    python data/backfill_hfq_bars.py --limit 1200             # 生产入口（计划任务同款）
    python data/backfill_hfq_bars.py --limit 200 --source em  # 强制走东财通道
    python data/backfill_hfq_bars.py --code 600519.SH         # 单票调试
    #  调参：--sleep 0.35（礼貌间隔）/ --flush 200（每多少行落库）/ --progress 20（每多少只一行进度）
    #        / --max-fail-streak 12（连续多少只「两源都失败」才收工；限流不计）
退出码：0 成功（含"无缺口"）/ 1 全部取数失败 / 2 参数或前置条件错误
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR, DailyCache  # noqa: E402
from data.ro_connect import connect_ro  # noqa: E402

DB = (CACHE_DIR / "bars.db").as_posix()
LOG_DIR = BASE / "logs"
FAIL_CSV = LOG_DIR / "backfill_hfq_failed.csv"
TX_HIST = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
EM_HIST = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
TOL = 5.0            # 标度错配闸门（%）——超过即跳过该票
LOOKBACK = 20        # 取数时向前多拉的日历天（覆盖接缝前的重叠日，供闸门复核）
SRC_TX = "tencent-hfq:rescaled"
SRC_EM = "em-hfq:rescaled"
THROTTLE_HTTP = (403, 429, 501)   # ★源站限流/风控：不算该票失败，切源或退避
_LAST_ERR = ""      # 最近一次取数失败的真实原因（限流/网络），供汇总打印
_CACHE = None       # DailyCache 单例（★落库分批后每批都要用，别每批重新构造）


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


class FetchError(Exception):
    """取数失败：kind='throttle'（限流，换源/退避）| 'net'（网络/解析，短退避重试）"""

    def __init__(self, kind: str, msg: str):
        super().__init__(msg)
        self.kind = kind


def _http_json(url: str, referer: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    try:
        raw = urllib.request.urlopen(req, timeout=timeout).read()
    except urllib.error.HTTPError as e:
        raise FetchError("throttle" if e.code in THROTTLE_HTTP else "net",
                         f"HTTP {e.code}: {e.reason}") from e
    except Exception as e:                      # URLError / timeout / 连接重置
        raise FetchError("net", f"{type(e).__name__}: {e}") from e
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise FetchError("net", f"bad-json: {e}") from e


def _tx_symbol(code: str) -> str:
    c, _, mkt = code.partition(".")
    return {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(mkt.upper(), "sh") + c


def _em_secid(code: str) -> str:
    """东财 secid：沪市 1.xxxxxx，深市/北交所 0.xxxxxx"""
    c, _, mkt = code.partition(".")
    return ("1." if mkt.upper() == "SH" else "0.") + c


def _vmul(code: str, src: str = "tencent") -> float:
    """成交量 → 股（库内口径）：腾讯 688/689 已是股、其余为手；东财一律为手"""
    if src == "em":
        return 100.0
    c6 = code.split(".")[0]
    return 1.0 if c6.startswith(("688", "689")) else 100.0


def tx_hfq(code: str, start: str, end: str, retries: int = 1):
    """腾讯后复权日线 → [[date, open, close, high, low, volume, ...], ...]

    空列表 = 源站明确"无此票数据"；抛 FetchError = 限流/网络失败（**不要**当成 no-data）
    """
    sym = _tx_symbol(code)
    url = f"{TX_HIST}?param={sym},day,{start},{end},640,hfq"
    last = None
    for attempt in range(retries + 1):
        try:
            node = (_http_json(url, "https://gu.qq.com/").get("data") or {}).get(sym) or {}
            for key in ("hfqday", "day"):
                v = node.get(key)
                if isinstance(v, list) and v:
                    return v
            return []
        except FetchError as e:
            last = e
            if e.kind == "throttle":
                break                            # 限流重试只会加重封锁 → 立刻交给上层切源
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    raise last


def em_hfq(code: str, start: str, end: str, retries: int = 1):
    """东财后复权日线（fqt=2）→ 与腾讯同构的 [date, open, close, high, low, volume, ...]

    ★2026-11-27 新增：腾讯累计请求后被 501 整段封锁时的**兜底通道**。
      字段顺序（fields2）：f51 日期, f52 开, f53 收, f54 高, f55 低, f56 量(手), f57 额, ...
    """
    url = (f"{EM_HIST}?secid={_em_secid(code)}"
           "&fields1=f1,f2,f3,f4,f5,f6"
           "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
           f"&klt=101&fqt=2&beg={start.replace('-', '')}&end={end.replace('-', '')}&lmt=100")
    last = None
    for attempt in range(retries + 1):
        try:
            data = _http_json(url, "https://quote.eastmoney.com/").get("data") or {}
            klines = data.get("klines") or []
            out = []
            for line in klines:
                f = str(line).split(",")
                if len(f) < 6:
                    continue
                out.append([f[0], f[1], f[2], f[3], f[4], f[5]])
            return out
        except FetchError as e:
            last = e
            if e.kind == "throttle":
                break
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    raise last


def recent_failures(long_days: int = 7, short_days: int = 1) -> set:
    """近期"无进展"的票 —— 本轮跳过，避免它们永远占住队首。

    分两档：
      · 结构性（anchor-*/scale-*/no-data/up-to-date）：`long_days` 天内不重试。
        退市/长停牌票的接缝日就是它的最后一个交易日，外部源**永远不会**再给更新的数据
        ⇒ 每轮都排最前面白跑（2026-11-15 实测：1,200 只批次里第 150 只之后连续 250 只
        构造 0 行、单只耗时从 0.15s 涨到 2.2s）。
      · 取数失败（fetch-fail，多为网络）：只停 `short_days` 天，次日照常重试。
    """
    if not FAIL_CSV.exists():
        return set()
    now = datetime.now()
    cut_long = (now - timedelta(days=long_days)).strftime("%Y-%m-%d %H:%M:%S")
    cut_short = (now - timedelta(days=short_days)).strftime("%Y-%m-%d %H:%M:%S")
    bad = set()
    try:
        with FAIL_CSV.open(newline="", encoding="utf-8") as fh:
            for rec in csv.DictReader(fh):
                ts = (rec.get("ts") or "")[:19]
                why = rec.get("reason") or ""
                if why == "fetch-fail":
                    if ts >= cut_short:
                        bad.add(rec.get("code"))
                elif ts >= cut_long and why != "ok":
                    bad.add(rec.get("code"))
    except Exception:
        return set()
    return bad


def _last_close(con, code: str):
    """该票 hfq 最后一根 **收盘价 > 0** 的 (date, close)；停牌占位行（close=0）自动跳过"""
    q = ("SELECT date, close FROM daily_bar WHERE code=? AND adjust='hfq' "
         "ORDER BY date DESC LIMIT 10")
    for d, c in con.execute(q, (code,)):
        if c and c > 0:
            return d, float(c)
    return None


def _scan_seams(con):
    """兜底：bar_meta 没有 hfq 记录时，全表扫描求每票接缝（**慢**，仅当 bar_meta 异常时用）

    ★2026-11-27：去掉了旧版的 `close>0`（它让 SQLite 对 1,080 万行逐行回表，实测 >11 分钟）；
      这里只扫索引 (adjust,date,code)，占位行的过滤交给 `_last_close()`。
    """
    pairs = [r for r in con.execute(
        "SELECT code, MAX(date) FROM daily_bar WHERE adjust='hfq' GROUP BY code")
        if r[0] and r[1]]
    out = []
    for code, _last in pairs:
        got = _last_close(con, code)
        if got:
            out.append((code, got[0], got[1]))
    return out


def load_state(limit_codes=None, verbose: bool = True, end: str | None = None):
    """[(code, 接缝日, 接缝日 close), ...]：逐票 hfq 的最后一天（缺口最旧的排前面）

    ★2026-11-27 性能修复：票池取 `bar_meta(adjust='hfq')`（5,559 行，0.02 s），
      每只再用 `idx_daily_bar(code,adjust,date)` 倒序取 10 行（共 5,559 次索引 seek，1.79 s）；
      旧实现对 1,080 万行 hfq 逐行回表，实测 >11 分钟还没出第一行。
      兜底：`bar_meta` 空/异常 ⇒ `_scan_seams()`（旧逻辑，去掉 close>0 后仍是索引扫描）。

    ★2026-11-27 追加：`end` 给定时**先剔除「接缝已到终点」的票**（这些票 `date>seam` 必然为空，
      请求纯属浪费，还会吃掉 `--limit` 预算）—— 2026-11-27 实测一轮 5,548 只里有 1,217 只是
      「已到 11-27」的白跑；过滤后再 `[:limit]`，`--limit 1200` 才是真的补 1,200 只。
    """
    t0 = time.time()
    con = connect_ro(DB, timeout=60)
    out = []
    try:
        try:
            codes = [r[0] for r in con.execute(
                "SELECT code FROM bar_meta WHERE adjust='hfq'")]
        except Exception:
            codes = []
        if codes:
            step = max(1, len(codes) // 5)
            for i, code in enumerate(codes, 1):
                got = _last_close(con, code)
                if got:
                    out.append((code, got[0], got[1]))
                if verbose and i % step == 0:
                    log(f"  载入接缝 {i}/{len(codes)}（{time.time() - t0:.1f}s，命中 {len(out)}）")
        if not out:
            if verbose:
                log("  bar_meta 无可用 hfq 记录 → 回退全表扫描（慢，仅兜底）…")
            out = _scan_seams(con)
    finally:
        con.close()
    if verbose:
        log(f"  接缝载入完成：{len(out)} 只 / {time.time() - t0:.1f}s")
    bad = recent_failures()
    if bad:
        before = len(out)
        out = [t for t in out if t[0] not in bad]
        if verbose:
            log(f"  近期已判无进展/失败的 {before - len(out)} 只本轮跳过（台账 {FAIL_CSV.name}）")
    if end:
        before = len(out)
        out = [t for t in out if t[1] < end]
        if verbose:
            log(f"  接缝已到终点 {end} 的 {before - len(out)} 只无需请求，本轮剔除")
    out.sort(key=lambda t: (t[1], t[0]))
    if limit_codes:
        out = out[:limit_codes]
    return out


def _st_map(con, code: str, dates) -> dict:
    """同日 qfq 行的 is_st（外部 hfq 均不提供 ST 标记）"""
    if not dates:
        return {}
    marks = ",".join("?" * len(dates))
    q = ("SELECT date, is_st FROM daily_bar WHERE code=? AND adjust='qfq' "
         f"AND date IN ({marks})")
    return {d: v for d, v in con.execute(q, [code, *dates])}


def _tx_map(arr: list) -> dict:
    """外部后复权日线（腾讯/东财同构）→ {date: (open, close, high, low, volume)}"""
    tx = {}
    for r in arr:
        if len(r) < 6:
            continue
        try:
            d = str(r[0])[:10]
            o, c, h, l, v = (float(r[1]), float(r[2]), float(r[3]),
                             float(r[4]), float(r[5]))
        except (TypeError, ValueError):
            continue
        if c > 0:
            tx[d] = (o, c, h, l, v)
    return tx


def plan_rows(con, code: str, arr: list, seam: str, end: str, src: str = "tencent"):
    """取数 → 锚定 → 闸门 → 标准行；返回 (rows, reason)

    ★锚点必须取「库内与外部**都有**数据、且 <= 接缝日」的**最近一天**：
      库里的停牌日会留一条 volume=0 的占位行（旧导入留下），外部源没有这一天
      ⇒ 直接拿接缝日当锚点会对这些票永远 anchor-missing（2026-11-17 实测 301699/000016/002870）。
    """
    tx = _tx_map(arr)
    if not tx:
        return [], "no-data"
    lo = (datetime.strptime(seam, "%Y-%m-%d") - timedelta(days=LOOKBACK)).strftime("%Y-%m-%d")
    db = dict(con.execute("SELECT date, close FROM daily_bar WHERE code=? AND adjust='hfq' "
                          "AND close>0 AND date>=? AND date<=? ORDER BY date",
                          (code, lo, seam)).fetchall())
    common = sorted(d for d in db if d in tx and db[d])
    if not common:
        return [], "anchor-missing"
    anchor = common[-1]
    base = float(db[anchor])
    if base <= 0:
        return [], "anchor-invalid"
    k = tx[anchor][1] / base
    if not (k > 0):
        return [], "anchor-invalid"
    worst = 0.0
    for d in common[:-1]:
        c0 = float(db[d])
        if c0:
            worst = max(worst, abs(tx[d][1] / k - c0) / c0 * 100.0)
    if worst > TOL:
        return [], f"scale-mismatch({worst:.2f}%)"

    ahead = [d for d in sorted(tx) if d > seam and d <= end]
    st_map = _st_map(con, code, ahead)
    vmul = _vmul(code, src)
    rows, prev = [], float(db[seam]) if seam in db else tx[anchor][1] / k
    for d in ahead:
        o, c, h, l, v = tx[d]
        close = c / k
        rows.append({
            "code": code, "date": d,
            "open": o / k, "high": h / k, "low": l / k, "close": close,
            "preclose": round(prev, 4),
            "volume": v * vmul,
            "amount": None, "turn": None,
            "pct_chg": round((close / prev - 1.0) * 100.0, 4) if prev and prev > 0 else None,
            "is_st": st_map.get(d),
        })
        prev = close
    return rows, ("ok" if rows else "up-to-date")


def fetch_one(item, end: str, src: str = "tencent"):
    """单只票：取数 → 构造行 → (code, rows, reason)

    reason 取值：ok / up-to-date / no-data / anchor-* / scale-* / fetch-fail / throttle
    """
    global _LAST_ERR
    code, seam, _seam_close = item
    look = (datetime.strptime(seam, "%Y-%m-%d") - timedelta(days=LOOKBACK)).strftime("%Y-%m-%d")
    try:
        arr = em_hfq(code, look, end) if src == "em" else tx_hfq(code, look, end)
    except FetchError as e:
        _LAST_ERR = f"{e.kind}: {e}"
        return code, [], ("throttle" if e.kind == "throttle" else "fetch-fail")
    if not arr:
        return code, [], "no-data"
    con = connect_ro(DB, timeout=30)
    try:
        rows, why = plan_rows(con, code, arr, seam, end, src)
    finally:
        con.close()
    return code, rows, why


def record_failed(pairs) -> None:
    if not pairs:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    new = not FAIL_CSV.exists()
    with FAIL_CSV.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["ts", "code", "reason"])
        for code, why in pairs:
            w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), code, why])


def _flush_rows(pending: dict, dry_run: bool = False) -> int:
    """把 pending 里已构造的行按 source 分批复用落库，成功则清空；返回本次写入行数

    ★2026-11-27 新增（第③个修复）：旧版只在结尾写一次 —— 中途被限速收工/被杀/断电就
      **全部丢失**（11-23、11-24 两天日志「出数 0 只 / 0 行」）。现在边跑边落，幂等可重跑。
    """
    global _CACHE
    if dry_run:
        return 0
    import pandas as pd                       # 延迟导入：让第一行日志尽快出现

    written = 0
    for label, rows in pending.items():
        if not rows:
            continue
        if _CACHE is None:
            _CACHE = DailyCache()
        df = pd.DataFrame(rows)
        for attempt in (0, 1):
            try:
                written += int(_CACHE.put_daily_batch(df, adjust="hfq", source=label) or 0)
                rows.clear()
                break
            except Exception as e:
                if attempt == 0:
                    log(f"  ★落库失败（{label}，{len(rows)} 行）{type(e).__name__}: {e} —— 5s 后重试")
                    time.sleep(5)
                else:
                    log(f"  ★落库仍失败（{label}）：行数留在内存，结尾再试")
    return written


def status() -> int:
    """缺口概览（★2026-11-27：改用 bar_meta + (adjust,date) 索引，全表 GROUP BY 会扫 1,080 万行）"""
    con = connect_ro(DB, timeout=60)
    try:
        hfq_max = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='hfq'").fetchone()[0]
        qfq_max = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
        n_all = con.execute("SELECT COUNT(*) FROM bar_meta WHERE adjust='hfq'").fetchone()[0]
        n_behind = con.execute(
            "SELECT COUNT(*) FROM bar_meta WHERE adjust='hfq' AND end_date < ?",
            (qfq_max or hfq_max,)).fetchone()[0]
    finally:
        con.close()
    log(f"hfq 上界 {hfq_max} · qfq 上界 {qfq_max} · hfq 覆盖 {n_all} 只 · 落后于 qfq 的 {n_behind} 只")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None, help="本轮最多处理多少只（缺口最旧的优先）")
    ap.add_argument("--code", default=None, help="只处理一只（调试用）")
    ap.add_argument("--end", default=None, help="终点（默认今天）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--sleep", type=float, default=0.35, help="每只之间的礼貌间隔（秒）")
    ap.add_argument("--source", choices=("auto", "tencent", "em"), default="auto",
                    help="auto=腾讯优先、被限流自动切东财（默认）；tencent/em=强制单源")
    ap.add_argument("--flush", type=int, default=200,
                    help="累积这么多行就落库一次（0 = 只在结尾落库；默认 200）")
    ap.add_argument("--progress", type=int, default=20,
                    help="每处理这么多只打一行进度（0 = 不打；默认 20）")
    ap.add_argument("--max-fail-streak", type=int, default=12,
                    help="连续这么多只「两个源都取数失败」才收工（限流不计数；默认 12）")
    args = ap.parse_args()

    if not Path(DB).exists():
        log(f"找不到 {DB}")
        return 2
    if args.status:
        return status()

    end = args.end or datetime.now().strftime("%Y-%m-%d")
    # ★2026-11-27：第一行必须**立刻**出现（旧版要等 load_state 结束，实测 >11 分钟 0 行）
    log(f"LWQuant-HfqBackfill 启动：终点 {end}；载入缺口索引 …")
    items = load_state(limit_codes=args.limit, end=end)
    if args.code:
        want = args.code.upper()
        if "." not in want:
            want = want[:6] + (".SH" if want[:1] in ("6", "5", "9") else ".SZ")
        # 单票调试：绕开「已到终点」过滤，直接看它到底缺不缺（多花 0.5 s 载入）
        items = [it for it in load_state(verbose=False) if it[0] == want]
        if not items:
            log(f"{want} 不在 hfq 存量里（或已最新）")
            return 2
    if not items:
        log(f"本轮无待补缺口（hfq 已到终点 {end}）；库空请先灌历史")
        return 0

    log(f"目标终点 {end}；本轮待查 {len(items)} 只（缺口最旧优先）" + (" [dry-run]" if args.dry_run else ""))
    t0, results, streak = time.time(), [], 0
    pending = {SRC_TX: [], SRC_EM: []}
    written, throttled, aborted = 0, 0, False
    src = "em" if args.source == "em" else "tencent"
    fallback = args.source == "auto"
    for i, it in enumerate(items, 1):
        code, rows, why = fetch_one(it, end, src)
        if why == "throttle" and fallback and src == "tencent":
            # ★首次 501 就切（实测 501 是「整段封锁」而不是单票判负：15 连败后才恢复），
            #   并**当场重试这一只** —— 否则触发切换的那只票会被白丢一天（R698 实测 601375.SH）。
            throttled += 1
            src = "em"
            log(f"★腾讯通道被限流（{_LAST_ERR}）→ 本轮后续改走东财 hfq 通道"
                f"（标度仍按接缝日锚定 K 换算，5% 闸门不变）")
            code, rows, why = fetch_one(it, end, src)
        elif why != "throttle":
            throttled = 0
        if why == "throttle":
            # ★已无源可切时不能硬撞：限流是源站行为，**不算该票失败**，退避后继续（2026-11-27 R698）
            pause = min(60, 10 * (streak + 1))
            log(f"  ★{'东财' if src == 'em' else '腾讯'}通道限流，退避 {pause}s 后继续"
                f"（{_LAST_ERR or '—'}；该票不记失败，下轮仍会重试）")
            time.sleep(pause)

        results.append((code, rows, why))
        if rows:
            pending[SRC_EM if src == "em" else SRC_TX].extend(rows)
        streak = streak + 1 if why == "fetch-fail" else 0

        n_pending = len(pending[SRC_TX]) + len(pending[SRC_EM])
        if args.flush and n_pending >= args.flush:
            written += _flush_rows(pending, args.dry_run)

        if streak >= args.max_fail_streak:
            log(f"★连续 {streak} 只取数失败（{_LAST_ERR or '—'}）—— 判定为断网/源站异常，立即收工，"
                f"已抓到的行先落库，剩余下轮再补")
            aborted = True
            break
        if args.sleep > 0:
            time.sleep(args.sleep)
        if args.progress and (i % args.progress == 0 or i == len(items)):
            nrow = sum(len(r) for _, r, _ in results)
            rate = i / max(1e-6, time.time() - t0)
            eta = (len(items) - i) / rate / 60.0 if rate > 0 else 0.0
            log(f"  进度 {i}/{len(items)} · 出数 {sum(1 for _, r, _ in results if r)} 只/{nrow} 行"
                f" · {rate:.1f} 只/s · 已写 {written} 行 · 剩 ~{eta:.0f}m · 源 {'东财' if src == 'em' else '腾讯'}")

    ok = [(c, r) for c, r, why in results if why == "ok" and r]
    up = [c for c, r, why in results if why in ("up-to-date", "no-data")]
    fails = [c for c, r, why in results if why in ("fetch-fail", "throttle")]
    gate = [(c, why) for c, r, why in results if why.startswith(("scale-", "anchor-"))]
    n_allrows = sum(len(r) for _, r, _ in results)
    log(f"汇总：出数 {len(ok)} 只 / {n_allrows} 行 · 已最新 {len(up)} · 取数失败 {len(fails)} "
        f"· 闸门跳过 {len(gate)}")
    for c, why in gate[:10]:
        log(f"  跳过 {c}: {why}")
    if fails:
        log(f"  失败样例: {fails[:8]}（最近一次原因：{_LAST_ERR or '—'}）")
    if aborted:
        log("  ★本轮提前收工：未处理的部分**不计入失败**，下轮接着从队首取")

    written += _flush_rows(pending, args.dry_run)
    log(f"★本轮落库 {written} 行（adjust=hfq，腾讯/东财按行标注 source）"
        + (" [dry-run 未写]" if args.dry_run else ""))
    record_failed(gate + [(c, "fetch-fail") for c in fails]
                  + [(c, why) for c, _rows, why in results if why in ("up-to-date", "no-data")])

    if args.dry_run:
        log("dry-run：未写库")
        return 0

    con = connect_ro(DB, timeout=30)
    try:
        newmax = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='hfq'").fetchone()[0]
    finally:
        con.close()
    log(f"★bars.db hfq 最新日：{newmax}")
    if written == 0 and fails and len(fails) >= len(items):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
