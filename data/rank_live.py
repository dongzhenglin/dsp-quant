# -*- coding: utf-8 -*-
"""data/rank_live.py — 涨跌幅榜 + 引擎/风控对照（2026-08-10 用户需求）

★需求：① 涨幅榜/跌幅榜实时更新 ② 对照机会引擎：每天命中多少涨幅榜（命中率）
      ③ 对照风控层：拦截多少跌幅榜（拦截率）——验证"机会引擎选得出、风控挡得住"

实现：
  0. 交易日与两日行情走廉价路径（bar_meta 定最新日 + 参考 code 定次新日 + 按 code 索引 seek），
     任一环节拿不到就自动回退原全表扫，来源/回退原因记入返回值 perf（★2026-09-25 性能轮）
  1. 行情源 = 主库 bars.db + 最近 3 个 bars_incr_*.db（**增量优先**，★F1）→ 最新交易日全市场涨跌幅（qfq close 环比）
  2. 涨幅榜 Top N / 跌幅榜 Top N（过滤 ST/退市/次新 <60 日）
  3. 命中 = 涨幅榜 ∩ 最新机会池（opp_pool）
  4. 拦截 = 跌幅榜 ∩ 风控标记（Beneish HIGH/WATCH + 质量风控 BLOCK/WATCH）
  5. 输出 logs/rank_live_{ts}.json + deck 双写 + 实时接口 /api/live/ranks

对照指标：
  hit_rate    = 涨幅榜中机会池命中比例（机会引擎有效性）
  block_rate  = 跌幅榜中风控标记比例（风控层有效性）
  avg_gain_hit / avg_gain_miss = 命中 vs 未命中的平均涨幅（命中是否有 alpha）
"""
import glob
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

# ★2026-08-10 API 缓存：页面 60s 轮询每次触发 compute() 会重算+写文件（文件爆炸+写保护风险）
#   ★15:28 升级：缓存键 = 数据文件版本（mtime）——数据源不变则 1h 命中（首次 13s 只发生一次）
#   ★2026-09-25 性能轮（P1/P2/P3）+ 修复轮（F1）：见下面 ①②③
#     ① 双库合并读取（F1）：数据源 = 主库 bars.db + 最近 3 个 bars_incr_*.db，**增量优先**。
#        照项目惯例（scan.load_panel / ranking_v2 / deck.live_api._bars_db_paths）。原实现只读主库，
#        而主库写保护后增量只落增量库 → 主库停更时本接口日期会**静默停在旧日**（虚标过期榜单）。
#     ② 版本键 = 「主库 + 最近 N 个增量库」的 (路径, mtime) 元组（同 DailyCache.latest_trade_date）：
#        增量库新增/刷新即失效。**键必须与真实读口径一致**——读口径改了（①），键就同步改（②）。
#     ③ stale-while-revalidate：版本变了/超 TTL 时，有上次结果就「立刻返回上次结果 + 后台刷新」，
#        请求不再等冷算；返回体带 as_of/date/stale/refreshing 如实标注这是哪天的数据。
_cache = {"ts": 0.0, "ver": None, "data": None, "refreshing": False, "last_try": 0.0,
          "try_ver": None, "lock": threading.Lock()}
CACHE_SECONDS = 3600        # 1 小时（版本不变才命中）
REFRESH_MIN_INTERVAL = 30   # 后台刷新最小间隔（刷新失败也不打爆 DB，只继续用上次结果）
WARM_MAX_AGE = 12 * 3600    # 冷启动回填磁盘快照的最大文件年龄（超过则老实同步算一次）
INCR_KEEP = 3               # 增量库取最近 N 个（同 deck/live_api._bars_db_paths / scan.load_panel）


def _bars_paths() -> list:
    """本模块的数据源 = 主库 + 最近 INCR_KEEP 个增量库（★F1 双库合并）。

    口径照项目既有惯例（三处一致，都是「主库在前、增量在后，按 code+date 去重 keep=last」= 增量覆盖主库）：
      · factors/opportunities/scan.py::load_panel   dbs = [BARS_DB] + sorted(glob(bars_incr_*.db))[-3:]
      · strategy/ranking_v2.py                      主库 df 先、增量 df 后 → drop_duplicates(keep="last")
      · deck/live_api.py::_bars_db_paths()          [_cache_db("bars.db")] + inc[-3:]
    背景：bars.db 被写保护 → 增量只能写 bars_incr_*.db；**单读主库会在主库停更后虚标旧日**。
    只取最近 3 个：增量语义上「最新库已含全部增量，旧库冗余」（scan.py #65 / DailyCache._inc_paths）。
    """
    try:
        inc = sorted(CACHE_DIR.glob("bars_incr_*.db"))[-INCR_KEEP:] if CACHE_DIR.is_dir() else []
    except Exception:                              # noqa: BLE001
        inc = []
    return [BARS_DB] + inc


def _bars_version() -> tuple:
    """数据源版本 = 「主库 + 最近 N 个增量库」的 (路径, mtime) 元组（0.01s）

    ★F1：读口径改成双库合并后，版本键**必须把增量库一并纳入**——否则新增量库不触发重算，
      接口会拿旧缓存继续展示旧日（正是 F1 要修掉的静默陈旧）。口径同 DailyCache.latest_trade_date。
    """
    try:
        return tuple((str(p), os.path.getmtime(p)) for p in _bars_paths() if Path(p).exists())
    except Exception:
        return ()

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
BARS_DB = CACHE_DIR / "bars.db"
TOP_N = 100          # 榜规模
MIN_PRICE = 1.5      # 过滤仙股
MIN_DAYS = 60        # 次新过滤


def _ro(db):
    # ★2026-09-14：不再用 immutable=1——主库 bars.db 在「回填/日线增量」写入期间，
    #   immutable 读会绕过锁与变更检测、读到撕裂页 → sqlite3.DatabaseError:
    #   "database disk image is malformed"（health_scan /api/live/ranks 500）。
    #   改 mode=ro 走正常读锁；并发写入时按 timeout 等待重试即可。
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)


def _latest(pattern, subdir="logs"):
    files = sorted(glob.glob(str(BASE / subdir / pattern)), key=os.path.getmtime)
    if files:
        try:
            return json.loads(Path(files[-1]).read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _load_names():
    """code → name（stock_basic）"""
    try:
        import pandas as pd
        con = _ro(CACHE_DIR / "stock_basic.db")
        df = pd.read_sql("SELECT code, name FROM stock_basic", con)
        con.close()
        return dict(zip(df["code"], df["name"]))
    except Exception:
        return {}


def _risk_marks():
    """风控标记集合：Beneish HIGH/WATCH + 质量 BLOCK/WATCH → {code: mark}
    ★2026-08-10 修复：beneish full 结构 {results:{code:...}}；risk_map 在 logs/ 不在 report/
    """
    marks = {}
    # Beneish（full 优先；results 可能是 list[{code,level,...}] 或 dict{code:{level}}）
    try:
        ben = _latest("beneish_report_full.json")
        if not ben:
            ben = _latest("beneish_report*.json")
        if ben:
            data = ben.get("results", ben.get("data", ben))
            if isinstance(data, list):
                for v in data:
                    if isinstance(v, dict) and v.get("level") in ("HIGH", "WATCH"):
                        marks[v.get("code")] = f"Beneish {v.get('level')}"
            elif isinstance(data, dict):
                for c, v in data.items():
                    lv = v.get("level") if isinstance(v, dict) else None
                    if lv in ("HIGH", "WATCH"):
                        marks[c] = f"Beneish {lv}"
    except Exception:
        pass
    # 质量风控（logs/stock_risk_map*.json + output/stock_risk_map.json；results 为 dict）
    try:
        for pat, sub in (("stock_risk_map_v2*.json", "logs"), ("stock_risk_map*.json", "logs"),
                         ("stock_risk_map.json", "output")):
            rm = _latest(pat, sub)
            if rm:
                data = rm.get("results", rm.get("data", rm))
                if isinstance(data, dict):
                    for c, v in data.items():
                        lv = v.get("level") if isinstance(v, dict) else None
                        if lv in ("BLOCK", "WATCH"):
                            marks[c] = marks.get(c, "") + f" 风控{lv}"
                break
    except Exception:
        pass
    return marks


# ══════════════════════════════════════════════════════════════════
# ★2026-09-25 性能：把「最新两个交易日 + 两日行情」从 daily_bar 全表扫里救出来
#   实测 daily_bar 3874 万行 / 7.5GB，且只有 code 打头的索引
#   （idx_daily_bar(code,adjust,date) + PK(code,date,adjust)）→ 按 date 过滤只能整表扫：
#     ① SELECT DISTINCT date ... LIMIT 2   实测 8.8s（SCAN + 临时 B 树）
#     ② ... WHERE date IN (?,?)            实测 9.0s（SCAN daily_bar）
#   下面两条路径把它压到 ~1.1s，且**都带权威回退**：任一环节拿不到就退回原全表扫，
#   并把来源/回退原因记入返回值 perf（便于观测廉价路径命中率）。取错日期 = 榜单整体错，
#   所以每条廉价结论都必须被「daily_bar 实际行」证实（覆盖索引 seek，<1ms/次）。
# ══════════════════════════════════════════════════════════════════
_REF_N = 30          # 参考 code 只数（按 bar_meta.rows 取历史最长的 N 只，常年每日有行情）
_REF_QUORUM = 3      # 某交易日至少要有这么多只参考 code 真有行情，才算「市场交易日」
_REF_SEARCH_LIMIT = 8   # 证实 bar_meta 声称的「更晚交易日」时最多抽查几只


def _open_all(paths) -> list:
    """打开全部源库（只读）→ [(path, con)]，顺序 = 主库在前、增量在后（后到者覆盖先到者）。

    单个库打开失败只跳过它，不让一个坏增量库把整条链拖死（scan.load_panel 同思路）。"""
    out = []
    for p in paths:
        try:
            out.append((Path(p), _ro(p)))
        except Exception:                          # noqa: BLE001
            continue
    return out


def _ref_codes(dbs) -> list:
    """参考 code 名单（**动态取**，不写死名单——AGENTS.md 动态化铁律）：
    各源库 bar_meta 里历史最长的 N 只（rows DESC）**取并集**——它们几乎每个交易日都有行情，
    最适合定「市场交易日」。bar_meta 全不可用时退回 stock_basic 的最老挂牌一批（按代码序前 N 只）。
    """
    cs, seen = [], set()
    for _p, con in dbs:
        try:
            for (c,) in con.execute(
                    "SELECT code FROM bar_meta WHERE adjust='qfq' ORDER BY rows DESC, code LIMIT ?",
                    (_REF_N,)):
                if c not in seen:
                    seen.add(c)
                    cs.append(c)
        except Exception:                          # noqa: BLE001
            continue
    if cs:
        return cs[:_REF_N * 2]                     # 多库并集封顶（库多时不让参考集膨胀）
    try:
        nb = _ro(CACHE_DIR / "stock_basic.db")
        try:
            return [r[0] for r in nb.execute("SELECT code FROM stock_basic ORDER BY code LIMIT ?",
                                             (_REF_N,))]
        finally:
            nb.close()
    except Exception:                              # noqa: BLE001
        return []


def _has_bar_one(con, code: str, date: str):
    """单库：某 code 在某日是否真有日线（覆盖索引 seek，实测 <1ms）→ True/False/None(查询异常)"""
    try:
        return con.execute("SELECT 1 FROM daily_bar WHERE code=? AND adjust='qfq' AND date=? LIMIT 1",
                           (code, date)).fetchone() is not None
    except Exception:                              # noqa: BLE001
        return None


def _has_bar(dbs, code: str, date: str):
    """跨源库：某 code 在某日是否真有日线（**任一**库有即算）→ True/False/None(查询异常)

    返回 None 表示「查不出来」而不是「没有」——调用方据此回退权威全表扫，绝不猜。"""
    unknown = False
    for _p, con in dbs:
        h = _has_bar_one(con, code, date)
        if h is True:
            return True
        if h is None:
            unknown = True
    return None if unknown else False


def _recent_dates(dbs, meta: dict) -> tuple:
    """廉价取「最新两个交易日」→ (dates, src)；取不到返回 ([], 原因)，由 compute() 回退全表扫。

    在**全部源库**上做（F1 关键：主库停更时新日在增量库）：
      ① 最新交易日 = 各库 bar_meta.MAX(end_date) 的最大值（小表，实测 0.002s）
         ——它声明的是「全市场最新日」，但汇总表可能滞后/超前，所以要 ② 证实。
      ② 参考 code 各自最近 2 个交易日（覆盖索引 seek，<1ms/只）**跨库并集**（同 code 同日只算一次）。
    规则：两源一致 → 用它；不一致 → 以 daily_bar 实测的参考 code 为准；
          bar_meta 声称更晚时额外抽查若干只（任一库确有其行才采信，防汇总表先于行情落盘）。
    次新交易日必须也有 >= _REF_QUORUM 只参考 code 当日有行情，否则宁可回退全表扫。
    """
    d_meta, err = None, ""
    for _p, con in dbs:
        try:
            row = con.execute("SELECT MAX(end_date) FROM bar_meta WHERE adjust='qfq'").fetchone()
            if row and row[0] and (d_meta is None or row[0] > d_meta):
                d_meta = row[0]
        except Exception as e:                     # noqa: BLE001
            err = err or f"bar_meta 不可用({type(e).__name__}: {e})"
    cnt = {}                                       # date -> {该日真有行情的参考 code}（跨库去重）
    refs = _ref_codes(dbs)
    meta["ref_codes_n"] = len(refs)
    for c in refs:
        for _p, con in dbs:
            try:
                for (d,) in con.execute(
                        "SELECT date FROM daily_bar WHERE code=? AND adjust='qfq' ORDER BY date DESC LIMIT 2",
                        (c,)):
                    cnt.setdefault(d, set()).add(c)
            except Exception as e:                 # noqa: BLE001 单只/单库失败不影响整体
                err = err or f"参考 code 查询失败({type(e).__name__}: {e})"
    ref = sorted(cnt, reverse=True)
    if not ref or len(cnt[ref[0]]) < _REF_QUORUM:
        return [], (err or f"参考 code 最新日证实不足（{ref[0] if ref else '无'}："
                           f"{len(cnt[ref[0]]) if ref else 0} < {_REF_QUORUM}）")
    if d_meta and d_meta != ref[0]:
        meta["date_meta_mismatch"] = f"bar_meta={d_meta} vs refcodes={ref[0]}"
        # bar_meta 声称更晚 → 抽查它声称当日的那些 code 是否真有行；否则按实测最新日
        if d_meta > ref[0]:
            newer = []
            for _p, con in dbs:
                try:
                    newer.extend(r[0] for r in con.execute(
                        "SELECT code FROM bar_meta WHERE adjust='qfq' AND end_date=? LIMIT ?",
                        (d_meta, _REF_SEARCH_LIMIT)))
                except Exception:                  # noqa: BLE001
                    pass
            newer = list(dict.fromkeys(newer))
            if newer:
                hits = [_has_bar(dbs, c, d_meta) for c in newer]
                if all(h is True for h in hits):
                    d1, src = d_meta, "bar_meta"           # 汇总表超前，但行确实在 → 采信
                elif any(h is None for h in hits):
                    return [], f"无法证实 bar_meta 声称的交易日 {d_meta}（抽查查询异常）"
                else:
                    d1, src = ref[0], "refcodes"           # 汇总表超前于实际行 → 按实测
            else:
                d1, src = ref[0], "refcodes"
        else:
            d1, src = ref[0], "refcodes"           # bar_meta 滞后 → 以 daily_bar 实测为准
    else:
        d1, src = ref[0], ("bar_meta" if d_meta else "refcodes")
    d2 = next((d for d in ref if d < d1 and len(cnt[d]) >= _REF_QUORUM), None)
    if not d2:
        return [d1], (err or f"参考 code 汇总里没有第二个交易日（d1={d1}，候选 {ref[:4]}）")
    return [d1, d2], src


def _hist_ok_codes(dbs) -> set:
    """有 >= MIN_DAYS 个交易日历史的 code 集合（★F2 次新过滤；docstring 早已声明、原实现从未引用）

    口径：`bar_meta.rows` = 该 code 的日线行数 = 交易日数（小表；本库 SUM(rows)=38,740,540
    与 daily_bar 全库行数完全一致 → 可信，不必逐只 COUNT）。跨库取 MAX(rows)：增量库只含几天、
    rows 偏小，取最大才不会误杀老票。取不到（bar_meta 缺 rows）→ 返回空集，调用方跳过过滤
    并记 perf（宁可不过滤，也不误杀）。
    """
    n = {}
    for _p, con in dbs:
        try:
            for c, r in con.execute("SELECT code, rows FROM bar_meta WHERE adjust='qfq'"):
                if r is not None and r > n.get(c, -1):
                    n[c] = r
        except Exception:                          # noqa: BLE001
            continue
    return {c for c, r in n.items() if r >= MIN_DAYS}


def _code_universe(dbs) -> list:
    """按 code seek 用的候选全集：各源库 bar_meta(qfq) ∪ stock_basic。

    实测本库 bar_meta 的 qfq code 与 daily_bar 的 DISTINCT code 完全一致（5892 = 5892，
    零差集）；再并上 stock_basic 作超集兜底 → 只会多查查不到的 code，**不会漏行**。
    """
    codes = set()
    for _p, con in dbs:
        try:
            codes.update(r[0] for r in con.execute("SELECT code FROM bar_meta WHERE adjust='qfq'"))
        except Exception:                          # noqa: BLE001
            continue
    try:
        nb = _ro(CACHE_DIR / "stock_basic.db")
        try:
            codes.update(r[0] for r in nb.execute("SELECT code FROM stock_basic"))
        finally:
            nb.close()
    except Exception:                              # noqa: BLE001 stock_basic 缺失不致命
        pass
    return sorted(codes)


def _rows_two_dates(dbs, dates: list, meta: dict) -> list:
    """取 dates（最新两日）的 (code, date, close) 行；**增量库覆盖主库同 (code,date)**（F1）。

    ★2026-09-25 性能：原实现 `WHERE adjust='qfq' AND date IN (?,?)` 无 date 首列索引 → SCAN
      daily_bar（实测 9.0s）。改为按 code 走 idx_daily_bar / PK 的 seek（两者都以 code 打头）：
      实测 5892 只共 0.15s（页缓存热）～1.7s（新进程冷），取回的 11102 行与全表扫
      **逐行一致（0 缺失/0 多余/0 值差）**。
    ★F1 优先级：按「主库 → 增量(旧→新)」顺序读并让**后到者覆盖**同 (code,date) → 增量优先；
      多个增量库之间以**最新库**优先（与 scan.load_panel / ranking_v2 的 keep="last" 同口径）。
      输出按 (code,date) 排序 → 单库时行序与改造前完全一致（pandas 排名只在并列值上才受行序影响）。
      任一环节异常（全集过小/查询报错/无行）→ 回退权威全表扫（逐库合并），并记 meta。
    """
    args = (dates[0], dates[1] if len(dates) > 1 else None)
    try:
        codes = _code_universe(dbs)
        if len(codes) < 500:                       # 全集明显不完整 → 不敢用
            raise RuntimeError(f"code 全集过小（{len(codes)}）")
        merged = {}                                # (code,date) -> close（后到的库覆盖先到的）
        curs = [(p, con.cursor()) for p, con in dbs]
        for c in codes:
            for _p, cu in curs:
                for cd, dd, cl in cu.execute(
                        "SELECT code, date, close FROM daily_bar WHERE code=? AND adjust='qfq' "
                        "AND date IN (?,?)", (c, args[0], args[1])):
                    merged[(cd, dd)] = cl
        if not merged:
            raise RuntimeError("按 code 取数无行")
        rows = [(cd, dd, cl) for (cd, dd), cl in sorted(merged.items())]
        meta.update({"row_src": "index_seek", "n_codes": len(codes), "n_rows": len(rows)})
        return rows
    except Exception as e:                         # noqa: BLE001 回退权威全表扫（逐库合并，增量优先）
        meta.update({"row_src": "fallback_scan",
                     "row_fallback_reason": f"{type(e).__name__}: {e}"})
        merged = {}
        for _p, con in dbs:
            try:
                for cd, dd, cl in con.execute(
                        "SELECT code, date, close FROM daily_bar WHERE adjust='qfq' AND date IN (?,?)",
                        args):
                    merged[(cd, dd)] = cl
            except Exception:                      # noqa: BLE001
                continue
        rows = [(cd, dd, cl) for (cd, dd), cl in sorted(merged.items())]
        meta["n_rows"] = len(rows)
        return rows


def _spawn_refresh(ver) -> bool:
    """启动一次后台刷新（single-flight + 同版本节流）。返回是否真的起了线程。

    节流只针对**同一版本**的重复尝试（典型是刷新一直失败）：版本真变了就立刻起线程，
    不让用户多等一个轮询周期。"""
    with _cache["lock"]:
        if _cache["refreshing"]:
            return False
        if _cache.get("try_ver") == ver and time.time() - _cache["last_try"] < REFRESH_MIN_INTERVAL:
            return False
        _cache["refreshing"] = True
        _cache["last_try"] = time.time()
        _cache["try_ver"] = ver
    threading.Thread(target=_refresh_worker, name="rank_live_refresh", daemon=True).start()
    return True


def _refresh_worker() -> None:
    """后台重算；失败只告警并继续沿用上次结果（返回值 stale=true 不谎报）。"""
    try:
        compute(_refresh=True)
    except Exception as e:                         # noqa: BLE001
        print(f"[rank_live][WARN] 后台刷新失败 | {type(e).__name__}: {str(e)[:160]}"
              f" | 继续沿用上次结果（接口返回 stale=true）", file=sys.stderr, flush=True)
    finally:
        with _cache["lock"]:
            _cache["refreshing"] = False


def _stale(data: dict, reason: str) -> dict:
    """把「上一次的结果」原样返回，只叠加如实标注（**不谎报数据日期**）：
    as_of=该结果的行情数据日 / stale=True / refreshing=是否已有后台刷新在跑。"""
    out = dict(data)
    out["as_of"] = data.get("date", "")
    out["stale"] = True
    out["refreshing"] = bool(_cache["refreshing"])
    out["stale_reason"] = reason
    return out


def _disk_warm():
    """冷启动回填：取 logs/ 下最近一次落盘的 rank_live_*.json（只读，不新建文件）。
    仅当文件够新（WARM_MAX_AGE 内）才用，避免把几个月前的库存当成「上次结果」端给用户。
    """
    try:
        fs = sorted(glob.glob(str(BASE / "logs" / "rank_live_*.json")), key=os.path.getmtime)
        if not fs:
            return None
        if time.time() - os.path.getmtime(fs[-1]) > WARM_MAX_AGE:
            return None
        d = json.loads(Path(fs[-1]).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and d.get("ok") else None
    except Exception:                              # noqa: BLE001
        return None


def compute(date: str = None, _refresh: bool = False) -> dict:
    """计算涨跌幅榜 + 引擎/风控对照
    ★2026-08-10 缓存：数据文件版本不变 → 1h 命中（重算 13s 只在数据更新后发生一次）
    ★2026-09-25 stale-while-revalidate：版本变化/超 TTL 时**立刻**返回上次结果
      （stale=true、数据日期见 as_of/date）并后台刷新，请求不再等冷算。
      _refresh=True 是后台刷新线程的入口（跳过缓存直算）。
    """
    import pandas as pd
    t_all = time.perf_counter()
    ver = _bars_version()
    cached = _cache["data"]
    if date is None and not _refresh:
        if cached is not None and _cache["ver"] == ver and time.time() - _cache["ts"] < CACHE_SECONDS:
            return cached                                    # 温：版本未变 → 直接命中
        warm, why = cached, "版本变化/超 TTL"
        if warm is None:
            warm, why = _disk_warm(), "冷启动（回填最近一次落盘结果）"
        if warm is not None:
            if cached is None:                               # 冷启动回填进内存缓存
                _cache["data"] = warm
            _spawn_refresh(ver)                              # 已在刷新/节流内则复用现有刷新
            return _stale(warm, why)
    dbs = _open_all(_bars_paths())                           # ★F1：主库 + 最近 N 个增量库（增量优先）
    if not dbs:
        return {"ok": False, "error": "bars.db 无数据"}
    perf = {"ms": {}, "n_db": len(dbs), "db_names": [p.name for p, _ in dbs]}
    # 最新两个交易日（★2026-09-25：廉价来源；拿不到 → 回退原全表扫 8.8s）
    t0 = time.perf_counter()
    dates, date_src = _recent_dates(dbs, perf)
    if len(dates) < 2:
        perf["date_src"] = "fallback_scan"
        perf["date_fallback_reason"] = date_src or "廉价来源未取到两个交易日"
        try:                                                 # 权威回退：逐库 DISTINCT 再取并集 top2
            dset = set()
            for _p, con in dbs:
                dset.update(r[0] for r in con.execute(
                    "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT 2"))
            dates = sorted(dset, reverse=True)[:2]
        except Exception as e:                               # noqa: BLE001
            for _p, con in dbs:
                con.close()
            return {"ok": False, "error": f"取最新交易日失败：{type(e).__name__}: {e}"}
    else:
        perf["date_src"] = date_src
    perf["ms"]["dates"] = round((time.perf_counter() - t0) * 1000, 1)
    if not dates:
        for _p, con in dbs:
            con.close()
        return {"ok": False, "error": "bars.db 无数据"}
    cur, prev = dates[0], dates[1] if len(dates) > 1 else None
    t1 = time.perf_counter()
    rows = _rows_two_dates(dbs, dates, perf)                  # ★2026-09-25：按 code seek（1.1s）
    hist_ok = _hist_ok_codes(dbs)                             # ★F2：次新过滤用（关连接前取）
    perf["ms"]["rows"] = round((time.perf_counter() - t1) * 1000, 1)
    for _p, con in dbs:
        try:
            con.close()
        except Exception:                                    # noqa: BLE001
            pass
    df = pd.DataFrame(rows, columns=["code", "date", "close"])
    if df.empty:
        return {"ok": False, "error": "无行情"}
    piv = df.pivot(index="code", columns="date", values="close")
    if prev not in piv.columns:
        return {"ok": False, "error": f"缺少前一交易日 {prev}"}
    ret = piv[cur] / piv[prev] - 1
    ret = ret.dropna()

    # 基础过滤：价格/次新/ST
    names = _load_names()
    price_ok = piv[cur] >= MIN_PRICE
    ret = ret[price_ok.reindex(ret.index).fillna(False)]
    st_mask = ret.index.map(lambda c: "ST" in str(names.get(c, "")))
    ret = ret[~st_mask]
    # ★F2 次新过滤：< MIN_DAYS 个交易日历史的 code（docstring 一直声称有，原实现从未引用 MIN_DAYS）
    if hist_ok:
        keep = ret.index.isin(hist_ok)
        perf["hist_filter"] = (f"已启用：剔除 {int((~keep).sum())} 只（<{MIN_DAYS} 交易日历史），"
                               f"保留 {int(keep.sum())} 只")
        ret = ret[keep]
    else:
        perf["hist_filter"] = "跳过（各源库 bar_meta 无 rows 汇总）"

    gains = ret.sort_values(ascending=False)
    losses = ret.sort_values(ascending=True)

    top_gain = [(c, round(float(r) * 100, 2)) for c, r in gains.head(TOP_N).items()]
    top_loss = [(c, round(float(r) * 100, 2)) for c, r in losses.head(TOP_N).items()]

    # ---- 机会引擎对照（★口径：用榜日之前（含同日）的最近机会池——"池选出 → 涨没涨"）----
    pool_files = sorted(glob.glob(str(BASE / "logs" / "opp_pool_*.json")), key=os.path.getmtime)
    pool = {}
    for f in reversed(pool_files):
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
            if d.get("date", "9999") <= cur:   # 榜日之前/当日的池
                pool = d
                break
        except Exception:
            continue
    pool_codes = {o["code"] for o in pool.get("opportunities", [])}
    gain_codes = [c for c, _ in top_gain]
    loss_codes = [c for c, _ in top_loss]
    hit_gain = [c for c in gain_codes if c in pool_codes]
    hit_loss = [c for c in loss_codes if c in pool_codes]
    hit_rate = round(len(hit_gain) / len(gain_codes) * 100, 1) if gain_codes else 0

    # ---- 风控对照 ----
    marks = _risk_marks()
    blocked_loss = [c for c in loss_codes if c in marks]
    blocked_gain = [c for c in gain_codes if c in marks]
    block_rate = round(len(blocked_loss) / len(loss_codes) * 100, 1) if loss_codes else 0

    # ---- 命中是否有 alpha（涨幅榜上命中 vs 未命中）----
    gmap = dict(top_gain)
    hit_avg = round(sum(gmap[c] for c in hit_gain) / len(hit_gain), 2) if hit_gain else None
    miss_codes = [c for c in gain_codes if c not in pool_codes]
    miss_avg = round(sum(gmap[c] for c in miss_codes) / len(miss_codes), 2) if miss_codes else None

    out = {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": cur, "prev_date": prev,
        "as_of": cur,          # ★2026-09-25：本结果的**行情数据日**（被 stale 返回时也不会谎报）
        "stale": False,        # ★2026-09-25：是否「直接返回上次结果 + 后台刷新」
        "refreshing": False,
        "n_stocks": int(len(ret)),
        "top_n": TOP_N,
        "top_gainers": [{"code": c, "name": names.get(c, ""), "ret_pct": r} for c, r in top_gain],
        "top_losers": [{"code": c, "name": names.get(c, ""), "ret_pct": r} for c, r in top_loss],
        "engine_check": {
            "pool_date": pool.get("date", ""),
            "pool_size": len(pool_codes),
            "hit_gain": len(hit_gain), "hit_rate_pct": hit_rate,
            "hit_gain_codes": hit_gain,
            "hit_loss": len(hit_loss), "hit_loss_codes": hit_loss,
            "avg_gain_hit_pct": hit_avg, "avg_gain_miss_pct": miss_avg,
        },
        "risk_check": {
            "blocked_loss": len(blocked_loss), "block_rate_pct": block_rate,
            "blocked_loss_codes": [{"code": c, "mark": marks.get(c, "")} for c in blocked_loss],
            "blocked_gain": len(blocked_gain),
        },
        # ★2026-09-25：取数来源/回退原因/分段耗时——廉价路径命中率与回退是否发生，一看即知
        "perf": perf,
        "note": f"对照基准：机会池 {pool.get('date', '?')} 命中涨幅榜 Top{TOP_N} = {hit_rate}%"
                f"；风控标记跌幅榜 Top{TOP_N} = {block_rate}%（Beneish HIGH/WATCH + 质量 BLOCK/WATCH）",
    }
    perf["ms"]["total"] = round((time.perf_counter() - t_all) * 1000, 1)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    # ★2026-08-10 逐日对照历史积累（单日命中率参考，逐日序列才有统计意义）——先积累再加入输出
    out["history"] = accumulate(out)
    p = BASE / "logs" / f"rank_live_{ts}.json"
    p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    try:
        (BASE / "deck" / f"rank_live_{ts}.json").write_text(
            json.dumps(out, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    # ★缓存（数据版本 + 1h）
    _cache.update({"ts": time.time(), "ver": ver, "data": out})
    return out


# ★2026-09-17 历史累积失败**显式化**（原实现 `except Exception: hist = []` 与 `except Exception: pass`
#   两处静默：① 读失败会把已积累历史覆盖成单条；② 写失败则当日记录只留内存、落盘静默丢失）。
#   现在：每个失败目标告警一次（含目标文件 + 异常原因），全部计入 HIST_FAILURES 供巡检查询。
_HIST_WARNED: set = set()
HIST_FAILURES = {"read": 0, "write": 0, "write_skipped": 0}


def _hist_warn(kind: str, target, exc) -> None:
    """历史累积失败告警（同一目标每进程只提示一次，避免 API 轮询刷屏）+ 计数。"""
    HIST_FAILURES[kind] = HIST_FAILURES.get(kind, 0) + 1
    key = (kind, str(target))
    if key in _HIST_WARNED:
        return
    _HIST_WARNED.add(key)
    what = {"read": "读取", "write": "写入"}.get(kind, kind)
    print(f"[rank_live][WARN] 对照历史{what}失败 | 目标 {target} | "
          f"{type(exc).__name__}: {str(exc)[:160]} | 累计 {HIST_FAILURES[kind]} 次"
          f"（同一目标每进程只提示一次）", file=sys.stderr, flush=True)


def history_status() -> dict:
    """对照历史累积的健康状态（供巡检/接口如实披露失败，不隐藏）。"""
    return {"failures": dict(HIST_FAILURES),
            "warned": sorted(f"{k}:{t}" for k, t in _HIST_WARNED),
            "ok": all(v == 0 for v in HIST_FAILURES.values())}


def accumulate(result: dict) -> list:
    """把当日对照快照并入历史（按 date 幂等覆盖；时间戳文件写保护免疫，glob 最新读取）
    返回最近 N 天历史列表（供 API/页面趋势展示）

    ★2026-09-17：读/写失败**不再静默**——显式告警（含目标文件与异常原因）+ 计数
      （`history_status()`）。读失败时按「最新→最旧」回退到可解析的文件；若历史文件
      全部不可解析，则**跳过本次写入**（宁可当日不落盘，也不把已积累的历史覆盖成单条）。
    """
    import glob as _g
    rec = {
        "date": result.get("date", ""),
        "prev_date": result.get("prev_date", ""),
        "hit_rate_pct": (result.get("engine_check") or {}).get("hit_rate_pct"),
        "block_rate_pct": (result.get("risk_check") or {}).get("block_rate_pct"),
        "hit_gain": (result.get("engine_check") or {}).get("hit_gain"),
        "pool_size": (result.get("engine_check") or {}).get("pool_size"),
        "blocked_loss": (result.get("risk_check") or {}).get("blocked_loss"),
        "ts": result.get("ts", ""),
    }
    if not rec["date"]:
        return []
    fs = sorted(_g.glob(str(BASE / "logs" / "rank_history_*.json")), key=os.path.getmtime)
    hist, readable = [], False
    for f in reversed(fs):                    # 最新 → 最旧，跳过损坏文件（逐个告警一次）
        try:
            v = json.loads(Path(f).read_text(encoding="utf-8"))
        except Exception as e:                # noqa: BLE001
            _hist_warn("read", f, e)
            continue
        hist = v if isinstance(v, list) else []
        readable = True
        break
    if fs and not readable:
        HIST_FAILURES["write_skipped"] += 1
        print(f"[rank_live][WARN] 对照历史全部不可解析（{len(fs)} 个文件，最新 {fs[-1]}）"
              f" → 跳过本次写入，以免把已积累历史重置成单条"
              f"（累计跳过 {HIST_FAILURES['write_skipped']} 次）", file=sys.stderr, flush=True)
        return [rec]                          # 如实只返回当日，不假装已有历史
    hist = [h for h in hist if isinstance(h, dict) and h.get("date") != rec["date"]] + [rec]
    hist.sort(key=lambda h: str(h.get("date", "")))
    out_f = BASE / "logs" / f"rank_history_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    try:
        out_f.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:                    # noqa: BLE001
        _hist_warn("write", out_f, e)         # 写失败如实告警，不静默丢当日记录
    return hist[-30:]  # 最近 30 天


if __name__ == "__main__":
    # ★2026-09-25：脚本路径（dev_auto 每 4h 调一次 / 手动跑）必须**同步真算**——否则 compute()
    #   会走 stale-while-revalidate 先把上次结果打出来、后台刷新还没跑完进程就退了：
    #   logs/rank_live_*.json 不落盘 → health_check「涨跌幅榜」判过期。_refresh=True 跳过缓存直算。
    r = compute(_refresh=True)
    if not r.get("ok"):
        print("失败:", r.get("error"))
        sys.exit(1)
    print(f"涨跌幅榜: {r['date']} | 全市场 {r['n_stocks']} 只 | Top{r['top_n']}")
    print(f"  涨幅榜 Top5: {[(g['code'], g['ret_pct']) for g in r['top_gainers'][:5]]}")
    print(f"  跌幅榜 Top5: {[(l['code'], l['ret_pct']) for l in r['top_losers'][:5]]}")
    ec = r["engine_check"]
    print(f"  机会引擎命中涨幅榜: {ec['hit_gain']}/{r['top_n']} = {ec['hit_rate_pct']}%"
          f" | 命中均涨 {ec['avg_gain_hit_pct']}% vs 未命中 {ec['avg_gain_miss_pct']}%")
    rc = r["risk_check"]
    print(f"  风控拦截跌幅榜: {rc['blocked_loss']}/{r['top_n']} = {rc['block_rate_pct']}%")
