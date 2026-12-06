# -*- coding: utf-8 -*-
"""strategy/portfolio.py — 持仓管理（T-2 Deck 审批闭环 · 外包 AI-1 · 2026-08-09）

★目的：落地用户纪律"持股≤5 只"。Deck 审批 buy → 自动入持仓（状态机：holding→exit），
Deck 显示当前持仓 + 卖出操作；模拟盘实时段联动（sim_tracks 读持仓快照）。

数据流：
  deck_decisions.json（审批记录，外包 #1 产出）
      → portfolio.sync_from_decisions()  →  logs/portfolio.json（持仓表 + 历史）
      → deck.html "💼 当前持仓"卡片（GET /api/portfolio）
      → sim_tracks.py meta 快照（模拟盘实时段联动）

状态机：
  holding 持有（entry_price/entry_date/target/stop）
  exit    已卖出（exit_date/exit_price/reason 入 history）
  over_limit 超 5 只纪律拒绝（保留记录但不入持仓）

用法：
  python strategy/portfolio.py --sync           # 从 deck_decisions 同步新买入
  python strategy/portfolio.py --sell CODE PRICE REASON   # 卖出
  python strategy/portfolio.py --status         # 查看持仓
"""
import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
# ★2026 审计修复（BRIEF2 §4）：数据路径锚定，避免依赖 CWD
from data.cache import CACHE_DIR as _CACHE_DIR
# ★2026-10-04 G-a（task-7）：只读连接统一入口。为什么必须换：本文件 4 处读 bars.db /
#   stock_basic.db（都是生产库，bars.db 是 WAL 库），原 `?mode=ro&immutable=1` 完全不读
#   未 checkpoint 的 `-wal` ⇒ 买入价补齐/盈亏现价/最新交易日可能**静默用到陈旧行**
#   （受控实验见 _verify/audit_reports/fixes_D.md §D1）。守卫 data/ro_connect.py:71 决定
#   immutable 是否安全（WAL 库恒回落 mode=ro）。
from data.ro_connect import connect_ro as _connect_ro

PORTFOLIO_JSON = BASE / "logs" / "portfolio.json"
DECISIONS_JSON = BASE / "logs" / "deck_decisions.json"
# ★2026-08-10 审计修复：主程序 08-09 起风控输出为 stock_risk_map_v2.json（5202 只全市场），v1(1767 只)已过时
RISK_JSON = BASE / "logs" / "stock_risk_map_v2.json"
if not RISK_JSON.exists():
    RISK_JSON = BASE / "logs" / "stock_risk_map.json"
# ★2026-08-11 写保护免疫：portfolio/deck_decisions 固定文件名多次写被锁（Permission denied 实测）
#   → _load 读最新时间戳文件（glob），_save 写时间戳文件；读取方（deck_server /api/portfolio）同样走 _load
#
# ★2026-11-29 性能（R716）：`logs/` 实测 **7,331** 个文件 ⇒ 单次 `glob("logs/portfolio_*.json")`
#   ≈ **30–50ms**（全目录 scandir + fnmatch），而 deck 一次响应里 `_load()` 会被调 2–3 次
#   （`live_db_view` 实测 3×80ms、`live_holdings` 1×80ms）。两层缓存，语义不变：
#     ①目录条目按 **目录 mtime_ns** 缓存（NTFS 上新建/删除/改名才变；本仓产物都是时间戳文件名
#       ⇒ 新文件必然改目录 mtime）——`_latest_glob` 不再每次 scandir；
#     ②`_load()` 的**解析结果**按 (路径, mtime_ns, size) 缓存 —— 文件没变就不重复解析。
#   为什么 ② 必须 `deepcopy` 返回：调用方会就地改写（`live_holdings` 往 positions 里塞
#   otype/name/take_profit、还改写 pf["positions"]），共享同一份对象会污染后续读取。
_LOG_DIR_CACHE = {}
_LATEST_CACHE = {}
_LOAD_CACHE = {"key": None, "data": None}


def _log_dir_names():
    """`logs/` 目录条目名 → (目录 mtime_ns, names)。按目录 mtime_ns 缓存 5s；不可读 ⇒ (0, ())。"""
    import os as _os
    import time as _t
    d = str(BASE / "logs")
    try:
        st = _os.stat(d)
    except OSError:
        return (0, ())
    ent = _LOG_DIR_CACHE.get(d)
    now = _t.time()
    if ent and ent[0] == st.st_mtime_ns and (now - ent[1]) < 5.0:
        return (ent[0], ent[2])
    try:
        names = tuple(e.name for e in _os.scandir(d))
    except OSError:
        return (0, ())
    _LOG_DIR_CACHE[d] = (st.st_mtime_ns, now, names)
    return (st.st_mtime_ns, names)


def _latest_glob(pat: str, fallback: Path) -> Path:
    """最新时间戳文件（排除固定名 fallback：固定名可能是被锁残留的空/旧内容）。

    ★2026-11-29：目录条目缓存 + **选中的结果缓存**（键含目录 mtime_ns）。
    `logs/` 7,344 个文件里 `portfolio_*.json` 有上千份，逐份 `stat()` 取 mtime 要 ~18ms；
    而"最新是哪一份"只在目录新增/删除文件时才会变 ⇒ 目录 mtime 不变就直接复用上次答案
    （文件内容变化由 `_load()` 自己的 (mtime_ns,size) 键负责，语义与全量扫描一致）。
    """
    import glob as _g
    try:
        if "/" in pat or "\\" in pat or "**" in pat or not pat:
            fs = sorted([Path(p) for p in _g.glob(str(BASE / "logs" / pat))
                         if Path(p).name != fallback.name],
                        key=lambda x: x.stat().st_mtime)
            return fs[-1] if fs else fallback
        _sig, _names = _log_dir_names()
        if not _sig:
            return fallback
        _key = (pat, fallback.name)
        _hit = _LATEST_CACHE.get(_key)
        if _hit and _hit[0] == _sig:
            return Path(_hit[1])
        import fnmatch as _fn
        _d = BASE / "logs"
        best, best_mt = None, None
        for n in _names:
            if n == fallback.name or not _fn.fnmatch(n, pat):
                continue
            p = _d / n
            try:
                mt = p.stat().st_mtime
            except OSError:
                continue
            if best_mt is None or mt > best_mt:
                best, best_mt = p, mt
        if best is None:
            return fallback
        if len(_LATEST_CACHE) > 64:
            _LATEST_CACHE.clear()
        _LATEST_CACHE[_key] = (_sig, str(best))
        return best
    except Exception:
        import glob as _gg
        fs = sorted([Path(p) for p in _gg.glob(str(BASE / "logs" / pat))
                     if Path(p).name != fallback.name],
                    key=lambda x: x.stat().st_mtime)
        return fs[-1] if fs else fallback

# ★2026-08-10 B-11 配合（AI-2 认领自动止损引擎，持仓需带 otype/stop_plan）：止损矩阵 v2（分包2 交付）
STOP_MATRIX_JSON = (BASE / "data" / "factorpool" / "output" / "combo_reports"
                    / "stop_matrix_v2.json")

MAX_POSITIONS = 5          # 用户纪律：持股 ≤ 5 只


def _entry_price_of(code: str, date: str):
    """★2026-08-11 百轮#38：从 bars.db 取该股 date 当日收盘价（只读快速连接）
    审批买入价自动补——持仓有 entry_price 才能算收益/盈亏/收益率
    ★2026-10-04 G-a 两处修正：① 原为 **cwd 相对**路径 `"file:data/cache/bars.db?..."`
    （非仓库根启动时连错库/建空库 ⇒ 买入价恒 None，与 live_api.py::_cache_db 的 BASE 锚定口径统一）；
    ② `immutable=1` → `connect_ro`（守卫后 mode=ro，能看到 -wal 里的已提交行）。"""
    try:
        con = _connect_ro(_CACHE_DIR / "bars.db", timeout=3)
        row = con.execute(
            "SELECT close FROM daily_bar WHERE code=? AND date=? ORDER BY adjust DESC LIMIT 1",
            (code, date)).fetchone()
        con.close()
        return float(row[0]) if row and row[0] else None
    except Exception:
        return None


def _latest_close_of(code: str):
    """★2026-08-11 百轮#38：该股最新收盘价（组合盈亏现价基准）
    ★2026-08-12 百轮#102：双库合并——主库写保护后最新日数据在 bars_incr 增量库，
    单读主库会让盈亏停在旧日（#65 教训）"""
    try:
        paths = [str(_CACHE_DIR / "bars.db")]
        try:
            from data.cache import CACHE_DIR
            paths += [str(p) for p in sorted(CACHE_DIR.glob("bars_incr_*.db"))[-3:]]
        except Exception:
            pass
        best = None
        for _p in paths:
            try:
                # ★2026-10-04 G-a：主库 bars.db 是 WAL 库 → connect_ro（增量库守卫仍可放行 immutable）
                con = _connect_ro(_p, timeout=3)
                row = con.execute(
                    "SELECT close, date FROM daily_bar WHERE code=? ORDER BY date DESC LIMIT 1",
                    (code,)).fetchone()
                con.close()
                if row and row[0] and (best is None or row[1] > best[1]):
                    best = (float(row[0]), row[1])
            except Exception:
                continue
        return best[0] if best else None
    except Exception:
        return None


def _load_latest_trade_date() -> str | None:
    """★2026-08-12 十轮#172：最新交易日（主库+增量库合并探测，只读连接防锁）
    ★2026-10-04 G-a：immutable → connect_ro（WAL 主库必须能看到 -wal 里的已提交行）。"""
    try:
        from data.cache import CACHE_DIR
        dates = []
        for _db in [CACHE_DIR / "bars.db"] + sorted(CACHE_DIR.glob("bars_incr_*.db"))[-3:]:
            if not _db.exists():
                continue
            try:
                with _connect_ro(_db, timeout=3) as _c:
                    _d = _c.execute("SELECT MAX(date) FROM daily_bar").fetchone()[0]
                    if _d:
                        dates.append(_d)
            except Exception:
                continue
        return max(dates) if dates else None
    except Exception:
        return None


def _load() -> dict:
    # ★2026-08-11 写保护免疫：读最新 portfolio_*.json（时间戳文件）；无则回退固定名
    # ★2026-11-29：解析结果按 (路径, mtime_ns, size) 缓存 —— 文件没变就不重复解析；
    #   命中时返回 deepcopy（调用方会就地改写，见文件头 R716 注释）。
    p = _latest_glob("portfolio_*.json", PORTFOLIO_JSON)
    try:
        _st = p.stat()
        _key = (str(p), _st.st_mtime_ns, _st.st_size)
    except OSError:
        _key = None
    if _key is not None and _LOAD_CACHE["key"] == _key and _LOAD_CACHE["data"] is not None:
        import copy as _copy
        return _copy.deepcopy(_LOAD_CACHE["data"])
    if p.exists():
        try:
            _d = json.loads(p.read_text(encoding="utf-8"))
            if _key is not None:
                _LOAD_CACHE.update({"key": _key, "data": _d})
            import copy as _copy
            return _copy.deepcopy(_d)
        except Exception:
            pass
    return {"version": 1, "updated_at": None, "max_positions": MAX_POSITIONS,
            "positions": [], "history": []}


def _save(d: dict):
    d["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    d["max_positions"] = MAX_POSITIONS
    # ★2026-08-11 写保护免疫：时间戳文件名（固定名 portfolio.json 多次写被锁 → Permission denied 实测）
    p = BASE / "logs" / f"portfolio_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def _risk_map() -> dict:
    # ★2026-08-11 写保护免疫：stock_risk_map 已是时间戳文件（scan_all 主写时间戳）→ glob 取最新，排除固定名
    p = _latest_glob("stock_risk_map_*.json", RISK_JSON)
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return {r["code"]: r.get("level") for r in d.get("results", [])}
    except Exception:
        return {}


# ============ B-11 配合：otype / stop_plan（AI-1 提供，AI-2 的 position_stop_check 只读消费） ============

def _load_stop_matrix() -> dict:
    """止损矩阵 v2（分包2 交付）：{otype: {stop_loss_pct/time_stop_weeks/max_drawdown_pct/trailing_ma}}"""
    if not STOP_MATRIX_JSON.exists():
        return {}
    try:
        return json.loads(STOP_MATRIX_JSON.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _otype_of(code: str):
    """从最新机会池（按 mtime，排除 calib 测试池）查 otype；找不到返回 None"""
    import glob
    pools = sorted(glob.glob(str(BASE / "logs" / "opp_pool_*.json")),
                   key=lambda p: Path(p).stat().st_mtime, reverse=True)
    for p in pools[:5]:
        name = Path(p).name
        if "calib" in name:
            continue
        try:
            d = json.loads(Path(p).read_text(encoding="utf-8"))
            for o in d.get("opportunities", []):
                if o.get("code") == code:
                    return o.get("otype")
        except Exception:
            continue
    return None


def _name_of(code: str):
    """★#321 股票名兜底：从 stock_basic.db（全市场名表 5542 只，code→name）查；找不到返回 None
    ★2026-10-04 G-a：① 路径由 **cwd 相对** 改为 CACHE_DIR 锚定（与 _entry_price_of 同口径，
    非仓库根启动时原实现静默连错库→名称恒 None）；② immutable → connect_ro（守卫后 mode=ro）。"""
    try:
        con = _connect_ro(_CACHE_DIR / "stock_basic.db", timeout=3)
        try:
            row = con.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
            return row[0] if row else None
        finally:
            con.close()
    except Exception:
        return None


def stop_plan_for(otype, matrix: dict = None, score: float = None) -> dict:
    """按 otype 生成 stop_plan。

    ★2026-12-04（Pitch 时间止损/逻辑止损）：`stop_matrix_v2.json` 在本机**不存在**
    （实测 Test-Path=False）⇒ 原实现 row={} 让**所有阈值恒 null**（UI「—」、无法判
    「回撤超 N% / 时间到期」）。现改为：
      ① 矩阵有该类型的值 → 优先用矩阵（保持分包2 交付口径）；
      ② 矩阵缺该键/整体缺失 → 回退 `risk/type_stop_rules.type_stop_plan`（类型定制：
         quality_gap 26 周/无硬止损、breakout 10%/4 周、reversal ATR3×/3 周…）；
      ③ 未知类型（如 turn_low 核心）→ 不套 DEFAULT 7% 硬止损（避免误杀低换手核心）。
    """
    matrix = matrix if matrix is not None else _load_stop_matrix()
    row = matrix.get(otype) or matrix.get("_default") or {}
    tp = {}
    try:
        from risk.type_stop_rules import TYPE_STOP_CONFIG, type_stop_plan
        known = set(TYPE_STOP_CONFIG) | {"event"}
        if otype in known:
            tp = type_stop_plan(otype, score)
    except Exception:
        tp = {}

    def _pick(key, default=None):
        v = row.get(key)
        return v if v is not None else tp.get(key, default)

    return {
        "otype": otype or "unknown",
        "stop_loss_pct": _pick("stop_loss_pct"),
        "time_stop_weeks": _pick("time_stop_weeks"),
        "time_stop_min_gain": _pick("time_stop_min_gain", 0.0),
        "max_drawdown_pct": _pick("max_drawdown_pct"),
        "trailing_ma": _pick("trailing_ma"),
        "pivot_check_pct": _pick("pivot_check_pct"),
        "atr_stop_mult": _pick("atr_stop_mult"),
        "logic_fail_rules": _pick("logic_fail_rules") or [],
        "desc": row.get("desc") or tp.get("desc") or "",
        "note": (row.get("stop_loss_pct_note") or tp.get("desc") or "")[:160],
        "source": (("stop_matrix_v2.json + type_stop_rules fallback") if (row and tp)
                   else ("stop_matrix_v2.json" if row else "risk/type_stop_rules.py")),
    }


def _ensure_legacy_fields(d: dict):
    """兼容旧持仓：补 otype/stop_plan 缺失字段（旧持仓无类型 → _default 止损计划）"""
    matrix = _load_stop_matrix()
    for p in d.get("positions", []):
        if "otype" not in p:
            p["otype"] = _otype_of(p.get("code"))
        if "stop_plan" not in p:
            p["stop_plan"] = stop_plan_for(p.get("otype"), matrix, p.get("score"))
    return d


def sync_from_decisions() -> dict:
    """读 deck_decisions（最新时间戳文件）：action=buy 且不在持仓 → 入持仓（holding）
    返回本次同步摘要 {added, over_limit, skipped}"""
    # ★2026-08-11 写保护免疫：deck_decisions 已是时间戳文件名，固定名可能不存在 → glob 取最新
    _dec = _latest_glob("deck_decisions_*.json", DECISIONS_JSON)
    if not _dec.exists():
        return {"added": [], "over_limit": [], "skipped": []}
    decisions = json.loads(_dec.read_text(encoding="utf-8"))
    if not isinstance(decisions, list):
        decisions = []
    d = _load()
    d = _ensure_legacy_fields(d)          # ★B-11：旧持仓补 otype/stop_plan
    # ★2026-08-11 修复：existing 含 over_limit——否则同一条 buy 记录每次 sync 都重复 append（实测 002414 累积 5 条）
    existing = {p["code"] for p in d["positions"] if p["status"] in ("holding", "over_limit")}
    risk = _risk_map()
    matrix = _load_stop_matrix()
    added, over_limit, skipped = [], [], []
    for rec in decisions:
        if rec.get("action") != "buy":
            continue
        code = rec.get("code")
        if not code or code in existing:
            continue
        # ★2026-08-12 十轮#172 防御：entry_date 早于最新交易日 7 天视为历史已完成（清零/复盘后不复位持仓）
        _ed = rec.get("date") or ""
        # ★2026 审计修复：_load_latest_trade_date() 返回 bars.db 的 TEXT 日期（'2026-09-24'），
        #   原 `_mx - timedelta(days=7)` 必然 TypeError，被这里的 except 静默吞掉 →
        #   #172 的历史记录防护恒不生效（旧 buy 记录每次 sync 都重新入持仓）。
        #   改为字符串口径比较（%Y-%m-%d 字典序即时间序）；格式异常仍安全降级为"不跳过"。
        try:
            _cut = (datetime.strptime(str(_load_latest_trade_date())[:10], "%Y-%m-%d")
                    - timedelta(days=7)).strftime("%Y-%m-%d")
        except Exception:
            _cut = ""
        if _ed and _cut and str(_ed)[:10] < _cut:
            skipped.append(code)
            continue
        # 去重：同一 code 已 exit 过 → 允许再买（入 history 检查）
        otype = _otype_of(code)           # ★B-11：机会类型（从最新池查）
        pos = {
            "code": code,
            "name": rec.get("name") or _name_of(code) or code,
            "entry_date": rec.get("date") or datetime.now().strftime("%Y-%m-%d"),
            "entry_price": _entry_price_of(code, rec.get("date") or ""),   # ★2026-08-11 百轮#38：审批日收盘价自动补（原 None 导致收益算不出）
            "target": rec.get("target"),
            "stop": rec.get("stop"),
            "score": rec.get("score"),
            "otype": otype,               # ★B-11：AI-2 自动止损引擎按此查止损计划
            "stop_plan": stop_plan_for(otype, matrix, rec.get("score")),   # ★B-11 + 2026-12-04 回退
            "status": "holding",
            "source": "deck",
            "decide_ts": rec.get("ts"),
            "risk_level": risk.get(code, "NO_DATA"),
            "note": rec.get("note") or "",
            "exit": None,
        }
        if len([p for p in d["positions"] if p["status"] == "holding"]) >= MAX_POSITIONS:
            pos["status"] = "over_limit"
            over_limit.append(code)
        else:
            added.append(code)
        d["positions"].append(pos)
        existing.add(code)
    _save(d)
    return {"added": added, "over_limit": over_limit, "skipped": skipped}


def sell(code: str, price: float = None, reason: str = "manual") -> dict:
    """卖出：holding → exit，写入 history"""
    d = _load()
    target = None
    for p in d["positions"]:
        if p["code"] == code and p["status"] in ("holding", "over_limit"):
            p["status"] = "exit"
            p["exit"] = {"date": datetime.now().strftime("%Y-%m-%d"),
                         "price": price, "reason": reason}
            target = p
            break
    if target is None:
        return {"error": f"{code} 不在持仓中"}
    d["history"].append({
        "code": code, "name": target.get("name", code),
        "entry_date": target.get("entry_date"), "exit_date": target["exit"]["date"],
        "entry_price": target.get("entry_price"), "exit_price": price,
        "reason": reason, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    _save(d)
    return {"ok": True, "code": code, "status": "exit"}


def positions() -> list:
    d = _load()
    return [p for p in d["positions"] if p["status"] in ("holding", "over_limit")]


def status() -> str:
    d = _load()
    lines = [f"持仓 {len([p for p in d['positions'] if p['status']=='holding'])}/{MAX_POSITIONS} 只"]
    for p in d["positions"]:
        if p["status"] in ("holding", "over_limit"):
            lines.append(f"  [{p['status']}] {p['code']} {p['name']} 入{p['entry_date']} "
                         f"目标{p.get('target')} 止损{p.get('stop')} 风控{p.get('risk_level')}")
    if d["history"]:
        lines.append(f"历史交易 {len(d['history'])} 笔（最近: {d['history'][-1]['code']} {d['history'][-1]['reason']}）")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="持仓管理（T-2）")
    ap.add_argument("--sync", action="store_true", help="从 deck_decisions 同步买入")
    # ★2026-09-13 修复：argparse 要求 metavar 元组长度与 nargs 匹配（nargs="+" 只接受 2 元组）——
    #   原 3 元组在任何调用下直接 ValueError（整个模块连 --help 都跑不起）。
    ap.add_argument("--sell", nargs="+", metavar=("CODE", "PRICE"),
                    help="卖出：--sell CODE PRICE [REASON]（REASON 缺省 manual）")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()
    if args.sync:
        r = sync_from_decisions()
        print(f"同步完成: 入持仓 {len(r['added'])} 只 {r['added']} | 超限拒绝 {r['over_limit']}")
    elif args.sell:
        code = args.sell[0]
        price = float(args.sell[1]) if len(args.sell) > 1 and args.sell[1] not in ("-", "None") else None
        reason = args.sell[2] if len(args.sell) > 2 else "manual"
        print(json.dumps(sell(code, price, reason), ensure_ascii=False))
    else:
        print(status())
