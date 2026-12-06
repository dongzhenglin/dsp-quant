# -*- coding: utf-8 -*-
"""factors/opportunities/pitch_track.py — 历史 Pitch 远期收益池（2026-08-10 用户需求）

★需求（用户拍板）：只要进入 Pitch 的股票就进"历史 Pitch 远期收益池"，
  持续记录未来走势（T+1/5/20/60 实际收益），用于验证 Pitch 选股质量；
  现有回测池（1/2/3 年回测）保留为"人工复核回测池"。

机制：
  1. 入池：pitch_v2 生成后（dev_auto 8.6 之后）自动把当日 Pitch 股票追加进池
  2. 追踪：每日（dev_auto 每轮）用 bars.db 更新每只股票的远期实际收益
  3. 存储：logs/pitch_track_pool_{ts}.json（时间戳文件名，写保护免疫；读取方 glob 取最新）
  4. 展示：Deck /api/pitch_track + 门户卡

数据结构：
  {
    "ts": "2026-08-10 07:35",
    "entries": [
      {
        "code": "000650.SZ", "name": "仁和药业", "otype": "value", "score": 94.8,
        "entry_date": "2026-08-07",   // 入池时的数据日期（Pitch 基于的交易日）
        "entry_close": 5.43,          // 入池日收盘
        "fwd": { "t1": { "date": "2026-08-10", "ret": 0.0, "close": 5.43 },
                 "t5": null, "t20": null, "t60": null,   // null = 未到交易日
                 "latest": { "date": "2026-08-07", "ret": 0.0 } },
        "age_days": 1
      }
    ]
  }
"""
import glob
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent   # factors/opportunities/ → DSHQuant
sys.path.insert(0, str(BASE))
# ★2026 审计修复（BRIEF2 §4）：数据路径锚定，避免依赖 CWD
from data.cache import CACHE_DIR as _CACHE_DIR

# ★2026-10-04 D1/B1【BLOCKER】：只读连接统一走 data/ro_connect.py::connect_ro（唯一判据来源，
#   守卫见 ro_connect.py:71 immutable_allowed）：`-wal`/`-journal` 非空或库文件头第 18/19 字节=2
#   ⇒ 拒绝 immutable、回落 mode=ro。理由：`immutable=1` **完全不读 `-wal`**，写入方持有未
#   checkpoint 的 WAL 时会**静默少读已提交行**（受控实验 1000+500 行 ⇒ 只读到 1000 行且不报错；
#   证据 _verify/audit_reports/fixes_D.md §D1）。本文件原有 10 处硬写 immutable（bars.db 是 WAL
#   库、stock_basic.db 亦然可能带 -wal）⇒ 全部改 connect_ro（失败如实抛错，不静默降级）。
from data.ro_connect import connect_ro

BARS_DB = _CACHE_DIR / "bars.db"   # 兼容旧引用；实际读取统一走 _bars_db()
FWD_HORIZONS = (1, 5, 20, 60)
# ★2026-10-06 牛散链修复（复权基）：`bars.db::daily_bar` 主键 = (code, date, adjust)，
#   同一天同一票有 **qfq / none / hfq 三行**（2026-09-30 实测 16,662 行 = 5,554+5,569+5,539，
#   见 docs/数据边界全量明细.md 第 29 条「四条纪律」①当日统计必须显式锁 adjust，惯例 qfq；
#   ④按 (code,date) 去重是错的，取到哪档取决于查询计划）。
#   ★本文件原 9 处 daily_bar 查询**全部没锁 adjust**（第 29 条只点了 timing_system.py 是漏网 ⇒ 本文件是第二处）：
#     · 入池侧 `SELECT close … WHERE code=? AND date=?` + fetchone() 取到的是"计划决定的那一档"；
#     · `_merged_rows` 逐行迭代 + `merged[date]=close` 末次覆盖 ⇒ 取到的可能是**另一档**。
#   实测（真池 pitch_track_pool_20261006_161151.json，63 条）：19 条 `latest.date == entry_date`
#   的条目里 **8 条 ret≠0**（入池当日收益率本应为 0）⇒ 入池基准与远期取价不同基，
#   T+n 会被常数因子整体扭曲（000538.SZ 97.4855=后复权 vs 50.44=前复权，比值 0.517）。
#   修法 = 全部查询显式 `AND adjust=?`（既定惯例 qfq）+ update_fwd 对"同基自愈"（见该函数）。
ADJUST = "qfq"


def _entry_date_ok(d) -> bool:
    """入池日是否可信（★2026-09-14：旧批次存在 entry_date='0000-00-00' 脏数据）。"""
    if not d or not isinstance(d, str) or d == "0000-00-00":
        return False
    try:
        datetime.strptime(d, "%Y-%m-%d")
        return True
    except Exception:
        return False


def _latest_trade_date() -> str:
    """库内最近交易日（缺失 → 今天）；供入池日兜底"""
    try:
        from data.cache import DailyCache as _DCd
        d = _DCd().latest_trade_date()
        if _entry_date_ok(d):
            return str(d)[:10]
    except Exception:
        pass
    return datetime.now().strftime("%Y-%m-%d")


def _norm_entry_date(d, fallback: str = "") -> str:
    """★2026-09-15 修复「远期池-入池日显示 0000-00-00」：
    上游文件（pitch_v2 的 pool_date/date、deck_decisions 的 date、牛散/AI 回帖的时间戳）
    可能携带 '0000-00-00' / '' / None 占位；旧代码写的是
    `entry_date = d.get("pool_date") or d.get("date") or now()` —— 占位串是**真值**，
    于是被原样抄进池（一旦入池就再也不修正），远期页照显 0000-00-00，
    且 `_entry_date_ok()` 判脏 → update_fwd 直接跳过 → 该条目永远没有 T+n 收益。

    本函数是入池日的唯一入口：非法/占位一律丢弃 → 用 fallback（缺省=库内最近交易日）
    → 仍无则今天。保证写进池的 entry_date 永远是合法 YYYY-MM-DD。"""
    if _entry_date_ok(d):
        return str(d)[:10]
    if _entry_date_ok(fallback):
        return str(fallback)[:10]
    return _latest_trade_date()


def _bars_db() -> Path:
    """bars.db 路径动态解析（★2026-09-13：原相对路径依赖 cwd，子进程/计划任务下会连错库）"""
    try:
        from data.cache import CACHE_DIR
        return CACHE_DIR / "bars.db"
    except Exception:
        return BARS_DB


def _latest_pitch_v2():
    """最新 pitch_v2 输出文件（无则 None）"""
    fs = sorted((BASE / "logs").glob("pitch_v2_*.json"), key=lambda x: x.stat().st_mtime)
    return fs[-1] if fs else None


def _recover_entry_dates(entries: list, ts: str = "") -> tuple:
    """2026-09-15 修复「远期池-入池日显示 0000-00-00」：

    旧代码 `entry_date = pool_date or date or now()` 会把占位串 '0000-00-00' 当**真值**写进池，
    入池即固化、永不修正  页面照显 0000-00-00，且 `_entry_date_ok()` 判脏  update_fwd 跳过
     该条目永远没有 T+n 收益。写入侧已改为 `_norm_entry_date()` 统一拒收占位；本函数负责**历史数据修复**：

    灌救优先级（只用可核实的信息，不臆造日期）：
      1. 历史池文件里**同 code** 的合法 entry_date（按时间戳文件从新到旧找最近一次可信记录）
      2. bars.db：该 code 在**本池文件 ts 交易日**（或往前最近交易日）的收盘价存在  用该交易日
      3. 都取不到  保持非法值（页面显示占位「」，不伪造）

    返回 (灌救后的 entries, 修复条数, 来源文件)
    """
    import glob as _g
    need = [e for e in entries if not _entry_date_ok(e.get("entry_date"))]
    # ★R381：**格式合法但值是哨兵**的也算脏 —— 实测 `2010-01-11` 被 140 个 code 共用（
    #   `_entry_date_ok` 只验格式 ⇒ 它逃过修复、永远留在池里，并污染灌救候选。
    _SENTINEL_DATES = {"2010-01-11"}
    need += [e for e in entries
             if e not in need and str(e.get("entry_date"))[:10] in _SENTINEL_DATES]
    if not need:
        return entries, 0, ""
    # 1) 历史池文件索引（新  旧）
    cand = {}
    files = sorted(_g.glob(str(BASE / "logs" / "pitch_track_pool_*.json")), reverse=True)
    for f in files:
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
        except Exception:
            continue
        for e in (d.get("entries") or []):
            c = e.get("code")
            if c and _entry_date_ok(e.get("entry_date")) and c not in cand:
                cand[c] = str(e["entry_date"])[:10]
        if len(cand) >= 5000:
            break
    # 2) bars.db 可信交易日集合（用于校验灌救日是否真的是交易日）
    trade_days = set()
    try:
        con = connect_ro(_bars_db(), timeout=5)     # ★D1/B1：见文件头
        trade_days = {r[0] for r in con.execute(
            "SELECT DISTINCT date FROM daily_bar WHERE adjust=? AND date>='2024-01-01'", (ADJUST,))}
        con.close()
    except Exception:
        trade_days = set()
    fixed, src = 0, ""
    # ★R381：候选**必须过交易日校验** —— 毒值 `2010-01-11`（140 个 code 共用）永远进不了候选
    if trade_days:
        cand = {k: v for k, v in cand.items() if v in trade_days}
    # ★R381：第 3 级兜底所需的「池 ts 附近最近交易日」（≤ ts 的最大交易日）
    _ts_day = (str(ts or "")[:10]) or datetime.now().strftime("%Y-%m-%d")  # ★R381 ts 缺省回退今天
    _recent_td = ""
    if _ts_day and trade_days:
        _le = [d for d in trade_days if d <= _ts_day]
        _recent_td = max(_le) if _le else ""
    for e in need:
        c = e.get("code")
        d1 = cand.get(c)
        if d1 and (not trade_days or d1 in trade_days):
            e["entry_date"] = d1
            fixed += 1
            src = src or "历史池文件同 code 合法记录"
            continue
        # 3) 池文件 ts 附近最近交易日 + bars 有该股收盘（★R381 **实现**；原来这里只有一句 pop）
        if _recent_td and c:
            try:
                _c = connect_ro(_bars_db(), timeout=5)
                _hit = _c.execute(
                    "SELECT 1 FROM daily_bar WHERE code=? AND date=? AND adjust=? LIMIT 1",
                    (c, _recent_td, ADJUST)).fetchone()
                _c.close()
            except Exception:
                _hit = None
            if _hit:
                e["entry_date"] = _recent_td
                fixed += 1
                src = src or ("池 ts 最近交易日 %s + bars 收盘" % _recent_td)
                continue
        e.pop("entry_date_bad", None)
    return entries, fixed, src


def load_latest() -> dict:
    """读最新池文件（glob），无则返回空结构

    2026-09-15：读入时顺带修复历史脏 entry_date（'0000-00-00'） 页面不再显示占位，
      update_fwd 得以计算 T+n 收益。修复结果由调用方（migrate_pool_entry_dates 或
      下一次 _write）持久化。
    """
    files = sorted(glob.glob(str(BASE / "logs" / "pitch_track_pool_*.json")))
    if files:
        try:
            pool = json.loads(Path(files[-1]).read_text(encoding="utf-8"))
            pool.setdefault("entries", [])
            ents, n, src = _recover_entry_dates(pool["entries"], pool.get("ts", ""))
            if n:
                pool["_entry_date_repaired"] = {"count": n, "source": src,
                                                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            return pool
        except Exception:
            pass
    return {"ts": "", "entries": []}


def repair_entry_dates(write: bool = True) -> dict:
    """2026-09-15 迁移：修复历史池里的脏 entry_date（'0000-00-00'/'')并落盘

    背景：旧 `append_pitch` 把占位串当真值写进池  入池即固化、永不修正，
    页面照显 0000-00-00 且 update_fwd 跳过  该条永远没有 T+n 收益。
    `load_latest()` 已在读取侧自动灌救；本函数用于**显式迁移**（把修复结果写回池文件，
    便于审计与让下游（pitch_review / factor_pitch_perf）读到干净数据）。

    用法：python factors/opportunities/pitch_track.py --repair-entry-dates
    """
    pool = load_latest()
    ents = pool.get("entries") or []
    # ★R381：口径要与 _recover_entry_dates 一致 —— **哨兵值也算脏**，否则日志会谎报「修复 0 条」
    #   （实测：140 条 2010-01-11 被修好，日志却写 0）。
    bad_before = [e for e in ents
                  if (not _entry_date_ok(e.get("entry_date"))
                      or str(e.get("entry_date"))[:10] == "2010-01-11")]
    if write and (bad_before or pool.get("_entry_date_repaired")):
        p = _write(pool)
        print(f"Pitch 远期池: 修复入池日 {len(bad_before)} 条  {p.name}")
    else:
        print(f"Pitch 远期池: 入池日无需修复（{len(ents)} 条）")
    return pool


def _write(pool: dict):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    pool["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    p = BASE / "logs" / f"pitch_track_pool_{ts}.json"
    p.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
    return p


def append_pitch(pitch_file) -> dict:
    """pitch_v2 输出文件 → 把当日 Pitch 股票入池（已存在 code+entry_date 的跳过）
    ★2026-08-11 P-2：扩展——科技线主观确认（deck_decisions 里 action=buy 的 tech 条目）也入池，
      用户问题 5「科技 pitch 在主观确认后也应该进来」；从 tech_pitch + deck_decisions 交叉取。
    ★2026-08-11 修复：deck_decisions 已是时间戳文件名（写保护免疫），固定名文件不存在
      → 科技线主观确认永远失效；改 glob 取最新。入池条目标记 decided（buy/drop/''）供远期池展示审批状态。"""
    pitch_file = Path(pitch_file)
    pool = load_latest()
    d = json.loads(pitch_file.read_text(encoding="utf-8"))
    # ★审批记录映射（时间戳文件 glob 取最新；无则空）
    dec_map = {}
    try:
        _dfs = sorted((BASE / "logs").glob("deck_decisions_*.json"), key=lambda x: x.stat().st_mtime)
        if _dfs:
            for _r in json.loads(_dfs[-1].read_text(encoding="utf-8")):
                if isinstance(_r, dict) and _r.get("code") and _r.get("action") in ("buy", "drop"):
                    dec_map[_r["code"]] = _r["action"]
    except Exception:
        pass
    # ★entry_date 用 pool_date（pitch 基于的数据日期）而非 date（生成日）；异常回退 bars 最近交易日
    # ★2026-09-15：_norm_entry_date 统一拒收 '0000-00-00'/'' 占位（旧写法 `or` 会把占位当真值抄进池）
    entry_date = _norm_entry_date(d.get("pool_date"))
    if not _entry_date_ok(d.get("pool_date")) and _entry_date_ok(d.get("date")):
        entry_date = str(d.get("date"))[:10]
    try:
        # ★2026-08-11 修复 + ★2026-10-04 D1/B1 订正：原写"普通连接等锁 20s+ → immutable 秒开"，
        #   immutable 的前提已被实测证伪（ro_connect.py:31-34）。现统一 connect_ro：mode=ro 优先
        #   （带读锁、能看到 `-wal` 已提交行），守卫通过才兜底 immutable。
        # ★#143 双库合并探测：主库写保护后增量库含最新日（08-12 的 entry 不能被错截为 08-11）
        from data.cache import DailyCache as _DC
        _mx = _DC().latest_trade_date()
        if not _mx:
            con0 = connect_ro(_bars_db(), timeout=3)     # ★D1/B1：见文件头
            _mx = con0.execute("SELECT MAX(date) FROM daily_bar WHERE adjust=?", (ADJUST,)).fetchone()[0]
            con0.close()
        if _mx and entry_date > _mx:   # pool_date 虚标未来（如 08-10 > 08-07）→ 用最近交易日
            entry_date = _mx
    except Exception:
        pass
    # 入池日收盘（bars.db，只读 connect_ro：mode=ro 优先，能看到 -wal 里已提交的最新收盘）
    con = connect_ro(_bars_db(), timeout=3)     # ★D1/B1：见文件头
    # ★2026-08-11 问题 5：跨日重复累积（同 code 多条）→ 按 code 唯一去重，保留最早入池条目
    existing_codes = {e["code"] for e in pool["entries"]}
    added = 0

    def _append(code, name, otype, score, risk, beneish, stop_plan=None, pool_type="auto_pitch"):
        nonlocal added
        if code in existing_codes:
            return
        row = con.execute(
            "SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust=?",
            (code, entry_date, ADJUST)).fetchone()
        pool["entries"].append({
            "code": code, "name": name or code,
            "otype": otype or "", "score": score,
            "risk_level": risk or "",
            "beneish": beneish or "",
            # ★2026-08-11 问题 5：保存定制止损方案（pitch_v2 的 stop_plan → 远期池）
            "stop_plan": stop_plan or {},
            # ★2026-08-12 用户需求#180：三池标记（auto_pitch 自动入池 / machine_top01 机器强因子 / human_select 人工选择）
            "pool_type": pool_type,
            # ★2026-08-11 审批状态标记（buy/drop/''；undo 撤回后置空）
            "decided": dec_map.get(code, ""),
            "entry_date": entry_date, "entry_close": row[0] if row else None,
            "fwd": {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None},
            "age_days": 0,
        })
        existing_codes.add(code)
        added += 1

    for p in d.get("pitch", []):
        _append(p["code"], p.get("name", p["code"]), p.get("otype", ""), p.get("score"),
                p.get("risk_level", ""), (p.get("beneish") or {}).get("level", ""),
                p.get("stop_plan") or {}, "auto_pitch")
    # ★科技线主观确认入池：读 deck_decisions（action=buy 科技条目的 code）+ tech_pitch 交叉
    try:
        tech_pitch_f = sorted((BASE / "logs").glob("tech_pitch_*.json"))
        if dec_map and tech_pitch_f:
            tp = json.loads(Path(tech_pitch_f[-1]).read_text(encoding="utf-8"))
            tp_map = {x.get("code"): x for x in tp.get("entries", [])}
            for code, act in dec_map.items():
                if act != "buy":
                    continue
                t = tp_map.get(code)
                if t:   # 该 buy 记录对应科技池条目 = 科技主观确认
                    _append(t["code"], t.get("name", ""), t.get("otype", "breakout"),
                            t.get("score"), t.get("risk_level", ""), "")
        # 清理重复（交叉可能重复 append 同 code——但 existing 已挡）
    except Exception:
        pass
    con.close()
    if added:
        p = _write(pool)
        print(f"Pitch 远期池: 入池 {added} 只（{entry_date}，含科技主观确认）→ 池内共 {len(pool['entries'])} 条")
    else:
        print(f"Pitch 远期池: 无新入池（{entry_date} 已存在 {len(pool['entries'])} 条）")
    return pool


def dedupe() -> dict:
    """★2026-08-11 问题 5：清理历史重复——同 code 只保留最早入池一条（跟踪基准最早），
    多余条目（后续重复入池）删除；避免 100 天后池内 500 条里同股多条混翻。"""
    pool = load_latest()
    seen = {}
    for e in pool["entries"]:
        c = e.get("code")
        if c not in seen or e.get("entry_date", "") < seen[c].get("entry_date", ""):
            seen[c] = e
    cleaned = list(seen.values())
    removed = len(pool["entries"]) - len(cleaned)
    if removed:
        pool["entries"] = cleaned
        p = _write(pool)
        print(f"Pitch 远期池: 去重清理 {removed} 条重复（同 code 保留最早）→ 池内 {len(cleaned)} 条")
        return pool
    print(f"Pitch 远期池: 无重复（{len(cleaned)} 条）")
    return pool


def _merged_rows(code: str, date_from: str, conns: list) -> list:
    """★2026-08-12 百轮#102：跨主库+最近 3 个增量库合并取交易日序列（#65 双库模式）
    主库写保护 → 08-12 起数据在 bars_incr_*.db——单读主库会永远算不出 T+5（08-14 到期）
    返回 [(date, close)] 按日期升序去重"""
    merged = {}
    for _name, _c in conns:
        try:
            for _d, _cl in _c.execute(
                    "SELECT date, close FROM daily_bar WHERE code=? AND date>=? AND adjust=?",
                    (code, date_from, ADJUST)).fetchall():
                if _cl:
                    merged[_d] = float(_cl)
        except Exception:
            continue
    return sorted(merged.items())


def portfolio_state() -> dict:
    """★2026-10-06 退役语义（只读）：最新组合状态 → `{"held": set(code), "exit_date": {code: 'YYYY-MM-DD'}}`

    数据源与 `/api/live/holdings` **同源**：`strategy.portfolio._load()`（= 最新的 `logs/portfolio_*.json`，
    见 `strategy/portfolio.py:131-140`）。`held` 取 `status != "exit"`（holding + over_limit，
    与 deck/live_api.py:1056 的去重口径一致）；`exit_date` 取 `history[].exit_date`
    —— 实测 `002595.SZ`：`ts="2026-10-06 20:40:34", exit_date="2026-10-06"`（组合变更日）。
    ★只读：本函数不写组合文件。
    """
    out = {"held": set(), "exit_date": {}}
    try:
        from strategy.portfolio import _load            # 与 live holdings 同源（只读调用）
        pf = _load() or {}
    except Exception:
        return out
    for p in (pf.get("positions") or []):
        _c, _st = p.get("code"), str(p.get("status") or "")
        if _c and _st != "exit":
            out["held"].add(_c)
    for h in (pf.get("history") or []):
        _c = h.get("code")
        _d = str(h.get("exit_date") or "")[:10]
        if _c and _entry_date_ok(_d) and _d >= out["exit_date"].get(_c, ""):
            out["exit_date"][_c] = _d
    return out


def stale_signals(pool: dict = None) -> dict:
    """退役**信号**来源（★必须来自组合侧）：池里同 code 存在 `decided == "sell"` 的条目。

    这条信号由 `/api/portfolio/sell` 写（`deck/deck_server.py` 的卖出分支把人工池条目降级为
    `pool_type=None` + `decided="sell"`），因此它等价于"该 code 已被组合卖出"。
    ★绝不能用"code 不在组合"**单独**判退役：Pitch 候选卡天然不在组合里，
      实测那样会误伤 **69 条**（全部 9 张卡 × 7 位）——见 `_tmp/niu9/`。
    """
    pool = pool or load_latest()
    sig = {}
    for e in pool["entries"]:
        if str(e.get("decided") or "").strip().lower() == "sell" and e.get("code"):
            sig.setdefault(e["code"], e)
    return sig


def retire_stale(pool: dict = None, scope: str = "all") -> dict:
    """★2026-10-06 组合会变 ⇒ 池条目必须有**退役语义**（标记，**不删条目**）。

    给"已退出组合"的条目打：`stale=True` / `stale_reason="code_exited_portfolio"` /
    `retired_at=<组合变更日>` / `stale_signal="pool.decided=sell"`。

    **判据（三关全过才标；不因 scope 放宽）**：
      ① 组合侧退役信号：该 code 在池里有 `decided == "sell"` 的条目（`stale_signals()`）；
      ② 该 code **不在最新组合**（`portfolio_state().held`）；
      ③ 条目 `entry_date` **早于组合变更日**（`portfolio_state().exit_date`；取不到变更日 ⇒ **跳过不标**，
         宁可不标也不误标）。
    `scope`：`"niu"` = 只标牛散池（2026-10-06 首轮上线范围）；**`"all"`（默认）= 全池**
      —— 同日经授权扩到非牛散池，判据**完全复用**（实测非牛散候选 **2 条**：`002595.SZ` / `002902.SZ`
      的 `decided=sell` 旧条目，`pool_type=None` 被 `summary_by_pool` 归入 auto_pitch）。
    ★幂等：已标且字段一致的条目不再重复计数（避免每次 update_fwd 都写盘）。
    ★只影响**读时统计**（`summary_by_pool()` 排除 stale）与 UI 徽章；条目本体、`fwd` 样本、条数都不变。
    """
    pool = pool or load_latest()
    st = portfolio_state()
    sig = stale_signals(pool)
    marked, codes = 0, {}
    for e in pool["entries"]:
        if scope == "niu" and e.get("pool_type") != "niu_select":
            continue
        _c = e.get("code")
        if not _c or _c not in sig:                 # ① 组合侧退役信号
            continue
        if _c in st["held"]:                        # ② 仍在组合 ⇒ 不退役
            continue
        _chg = st["exit_date"].get(_c)              # ③ 组合变更日（取不到 ⇒ 跳过）
        if not _entry_date_ok(_chg):
            continue
        if str(e.get("entry_date") or "") >= _chg:  # 条目建立于变更之后 ⇒ 不属于"已退出的旧仓"
            continue
        if e.get("stale") is True and e.get("retired_at") == _chg \
                and e.get("stale_reason") == "code_exited_portfolio":
            continue                                # 已标记且一致 ⇒ 幂等跳过
        e["stale"] = True
        e["stale_reason"] = "code_exited_portfolio"
        e["retired_at"] = _chg
        e["stale_signal"] = "pool.decided=sell"
        marked += 1
        codes[_c] = codes.get(_c, 0) + 1
    return {"marked": marked, "codes": codes, "held_n": len(st["held"]),
            "signals": sorted(sig), "exit_date": st["exit_date"], "scope": scope}


def update_fwd() -> dict:
    """用 bars.db（主库+增量库合并）更新所有入池股票的远期实际收益（每日调用）
    ★2026-08-12 百轮#102：改双库合并读取——原只读主库，08-12 起数据在增量库，
    08-14 T+5 到期日主库无 08-12~14 数据 → T+5 永远算不出（#65/69 教训复现）"""
    pool = load_latest()
    if not pool["entries"]:
        # ★2026-09-13：空池也落一份有效池文件——原直接 return，池文件永不生成
        #   → 系统状态「远期池」恒为滞后，下游（live_api 远期池/实盘裁决、pitch_review）也拿不到快照
        if not list((BASE / "logs").glob("pitch_track_pool_*.json")):
            _write(pool)
        print("Pitch 远期池: 空池")
        return pool
    # 主库 + 最近 3 个增量库（只读 connect_ro：mode=ro 优先，能看到 -wal 里已提交的行）
    conns = []
    try:
        conns.append(("main", connect_ro(_bars_db(), timeout=3)))     # ★D1/B1：见文件头
    except Exception:
        pass
    try:
        from data.cache import CACHE_DIR
        for _p in sorted(CACHE_DIR.glob("bars_incr_*.db"))[-3:]:
            try:
                conns.append((_p.name, connect_ro(_p, timeout=3)))    # ★D1/B1：见文件头
            except Exception:
                continue
    except Exception:
        pass
    changed = 0
    _reb = 0        # ★2026-10-06：复权基自愈（重设 entry_close）条数，供打印与审计
    # ★修复：entry_date 若为未来（>bars 最新）→ 回退最近交易日（2026-08-10 首版 bug）
    # ★2026-08-13 #221：改用 DailyCache.latest_trade_date()（≥4000 只完整性门槛）——
    #   原裸 MAX(date) 会读到 08-12 残缺占位日（183 只 baostock）→ 08-12 伪条目 entry_date
    #   不大于 _mx → 未来日期防御失效（6 只 entry_close=None 无法计算收益）
    try:
        from data.cache import DailyCache as _DC2
        _mx = _DC2().latest_trade_date()
    except Exception:
        _mx = None
    if not _mx:
        try:
            _mx = max((_c.execute("SELECT MAX(date) FROM daily_bar WHERE adjust=?",
                                  (ADJUST,)).fetchone()[0] or "0000-00-00"
                       for _n, _c in conns), default=None)
        except Exception:
            _mx = None
    for e in pool["entries"]:
        if not _entry_date_ok(e.get("entry_date")):
            # ★2026-09-14：脏入池日（'0000-00-00'）没有可信日期 → 不臆造、不按全历史
            #   算收益，标记待修复后跳过；否则 strptime 抛错会让整条 /api/live/forward 500。
            if e.get("age_days") is not None:
                e["age_days"] = None
                changed += 1
            continue
        if e.get("entry_date", "") > (_mx or "9999"):
            old_d = e["entry_date"]
            e["entry_date"] = _mx
            row = _merged_rows(e["code"], _mx, conns)
            e["entry_close"] = row[0][1] if row else None
            e["fwd"] = {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None}
            e["age_days"] = 0
            changed += 1
    # 取入池日之后的所有交易日 close（跨库合并）
    for e in pool["entries"]:
        if not _entry_date_ok(e.get("entry_date")):
            continue
        rows = _merged_rows(e["code"], e["entry_date"], conns)
        if not rows:
            continue
        # ★2026-10-06 牛散链修复（复权基自愈）：入池基准必须与远期取价**同基**。
        #   rows 已锁 adjust（见文件头 ADJUST），而历史池里的 `entry_close` 可能是入池当时
        #   未锁 adjust 的 `fetchone()` 取到的**另一档**（qfq/none/hfq 三档同在）。
        #   判据：rows[0] 就是入池日本身（同一天）却与存下的 close 不等 ⇒ 基准不同基
        #   （真收益必为 0，实测 8/19 条为假收益 -0.06~-0.48）。此时以 rows[0] 重设基准，
        #   使 T+1/5/20/60 全部落在同一复权基上。**只在这一情形**改基准（entry_date 非交易日
        #   时 rows[0] 是次日，不能拿它当基准）。
        if rows[0][0] == e["entry_date"] and e.get("entry_close") \
                and abs(float(rows[0][1]) - float(e["entry_close"])) > 1e-9:
            _reb += 1
            e["entry_close"] = rows[0][1]
            changed += 1
        entry_close = e.get("entry_close") or rows[0][1]
        if not entry_close:
            continue
        # ★2026-08-13 #222：entry_close 回填持久化——原 `or rows[0][1]` 仅算局部变量用于 fwd，
        #   不回写 e["entry_close"] → 池文件永久存 None（08-10 批次 12 只缺 close 影响 T+5 收益根基）；
        #   仅"未来日期回退"分支曾回写，正常路径漏了
        if not e.get("entry_close") and entry_close != e.get("entry_close"):
            e["entry_close"] = entry_close
            changed += 1
        # 建 date→idx 映射（fwd 用自然日索引：rows 为入池日起的连续交易日）
        # 远期收益 = close[horizon] / entry_close - 1（horizon = 交易日偏移）
        for h in FWD_HORIZONS:
            if h < len(rows):
                r_date, r_close = rows[h]
                ret = round(r_close / entry_close - 1, 4)
                if e["fwd"].get(f"t{h}") != {"date": r_date, "ret": ret, "close": r_close}:
                    e["fwd"][f"t{h}"] = {"date": r_date, "ret": ret, "close": r_close}
                    changed += 1
            # 未到 horizon → 保持 None
        # latest = 最新交易日
        if rows:
            l_date, l_close = rows[-1]
            l_ret = round(l_close / entry_close - 1, 4)
            if e["fwd"].get("latest") != {"date": l_date, "ret": l_ret}:
                e["fwd"]["latest"] = {"date": l_date, "ret": l_ret}
                changed += 1
        try:
            e["age_days"] = (datetime.strptime(rows[-1][0], "%Y-%m-%d") -
                             datetime.strptime(e["entry_date"], "%Y-%m-%d")).days
        except (ValueError, TypeError):
            e["age_days"] = None
    for _n, _c in conns:
        try:
            _c.close()
        except Exception:
            pass
    # ★2026-10-06 退役语义：组合会变 ⇒ 把"已退出组合"的牛散条目标 stale（不删条目、保留 fwd 样本）。
    #   放在 fwd 计算之后、写盘之前 ⇒ 标记与收益更新**同一次落盘**（不会多写一份池文件）。
    _ret = retire_stale(pool)
    if _ret["marked"]:
        changed += _ret["marked"]
    if changed:
        p = _write(pool)
        print(f"Pitch 远期池: 更新 {changed} 项远期收益 → 池内 {len(pool['entries'])} 条（双库合并）"
              + (f"；★复权基自愈重设基准 {_reb} 条（原 entry_close 与 adjust={ADJUST} 不同基）"
                 if _reb else "")
              + (f"；★退役标记 {_ret['marked']} 条 {_ret['codes']}（判据：decided=sell + 不在组合 + entry_date<变更日）"
                 if _ret["marked"] else ""))
    else:
        print(f"Pitch 远期池: 无变化（{len(pool['entries'])} 条，数据截至最新）")
    return pool


def summary() -> dict:
    """远期收益汇总（供 API/UI）：已实现 horizon 的平均收益 + 样本数"""
    pool = load_latest()
    entries = pool["entries"]
    out = {"ts": pool.get("ts", ""), "n_entries": len(entries), "horizons": {}}
    for h in FWD_HORIZONS:
        vals = [e["fwd"].get(f"t{h}") for e in entries if e["fwd"].get(f"t{h}")]
        if vals:
            rets = [v["ret"] for v in vals]
            out["horizons"][f"t{h}"] = {
                "n": len(vals), "avg_ret": round(sum(rets) / len(rets), 4),
                "win_rate": round(sum(1 for r in rets if r > 0) / len(rets), 4),
            }
        else:
            out["horizons"][f"t{h}"] = {"n": 0, "avg_ret": None, "win_rate": None}
    # 最新收益分布
    lats = [e["fwd"].get("latest") for e in entries if e["fwd"].get("latest")]
    if lats:
        rets = [v["ret"] for v in lats]
        out["latest_avg"] = round(sum(rets) / len(rets), 4)
        out["latest_win_rate"] = round(sum(1 for r in rets if r > 0) / len(rets), 4)
        out["latest_date"] = lats[-1]["date"]
    return out


def append_machine_top01(n_top: int = 5) -> dict:
    """★2026-08-12 用户需求#180：机器强因子 top0.1% 池（machine_top01）
    从外包 ext_hits 取"信号最强 top0.1%"（≈5 只，0.1% 严格标准少数股票）→ 入池，带止损止盈。
    ★2026-08-13 修正（用户：信号最强，包括单强因子）：优先读 signal_top01（每只股票最强因子
      rank 的 top0.1%——单强因子股也能入选）；旧版 ext_hits 无该字段时 fallback consensus_ge4。
    纯机器客观选择，不依赖人工。"""
    pool = load_latest()
    _sd = str(BASE / "data" / "factorpool" / "output" / "daily_scores")
    _fs = sorted(glob.glob(_sd + "/ext_hits_*.json"), key=lambda x: Path(x).stat().st_mtime)
    if not _fs:
        print("机器池: 无 ext_hits 数据（外包因子池未产出）")
        return pool
    eh = json.loads(Path(_fs[-1]).read_text(encoding="utf-8"))
    # ★2026-08-13：信号最强优先（含单强因子），fallback 共识
    st = eh.get("signal_top01") or {}
    cg = eh.get("consensus_ge4") or {}
    if st:
        src = st
        src_name = "signal_top01（信号最强·含单强因子）"
    elif cg:
        src = cg
        src_name = "consensus_ge4（≥4 因子共识，旧版 fallback）"
    else:
        print("机器池: ext_hits 无 signal_top01/consensus_ge4")
        return pool
    # top N：信号值排序取前 n_top（key 是 "(date, code)" 字符串）
    top = sorted(src.items(), key=lambda x: -x[1])[:n_top]
    codes = [eval(k)[1] for k, v in top]
    entry_date = eh.get("date") or datetime.now().strftime("%Y-%m-%d")
    # ★#354 机器客观：机器池 = 最新交易日"当天最强 top0.1%"，旧批次先清（不累积）
    #   （原只追加不清旧 → 机器池越积越多，混入历史批次，"当天机器选了谁"不可读）
    _before = len(pool["entries"])
    pool["entries"] = [e for e in pool["entries"] if e.get("pool_type") != "machine_top01"]
    _cleared = _before - len(pool["entries"])
    if _cleared:
        print(f"机器池: 清旧批次 {_cleared} 条 → 只保留最新交易日 {entry_date} 的最强 top{n_top}")
    # 名称/类型（从 pitch_v2 候选找；无则从全市场名表补）
    names = {}
    _pf = sorted((BASE / "logs").glob("pitch_v2_*.json"), key=lambda x: x.stat().st_mtime)
    if _pf:
        try:
            _pd = json.loads(_pf[-1].read_text(encoding="utf-8"))
            for _p in (_pd.get("pitch") or []):
                names[_p.get("code")] = (_p.get("name"), _p.get("otype"), _p.get("stop_plan") or {},
                                         _p.get("risk_level", ""))
        except Exception:
            pass
    # ★2026-08-13 #321：机器池股票来自 ext_hits 共识（不在 pitch_v2）→ name 从全市场名表补
    _basic_names = {}
    try:
        _bc = connect_ro("data/cache/stock_basic.db", timeout=3)     # ★D1/B1：见文件头
        _basic_names = dict(_bc.execute("SELECT code, name FROM stock_basic").fetchall())
        _bc.close()
    except Exception:
        pass
    # ★#375 用户需求：带止损止盈条件的短线（tech_pitch）也应该进机器池
    #   tech_pitch 短线候选自带短线止损（trailing_ma/stop_loss_pct/atr_stop/short_line），
    #   与因子最强（machine_top01）并列，都是机器客观选择、带止损止盈 → 一并入机器池 B
    _short_list = []   # [{code,name,otype,score,stop_plan,risk_level}]
    try:
        _tfs = sorted((BASE / "logs").glob("tech_pitch_*.json"), key=lambda x: x.stat().st_mtime)
        if _tfs:
            _td = json.loads(_tfs[-1].read_text(encoding="utf-8"))
            for _t in (_td.get("entries") or []):
                _tcode = _t.get("code")
                if not _tcode or _tcode in codes:
                    continue   # 短线候选与因子最强重叠则跳过（去重）
                _short_list.append({
                    "code": _tcode,
                    "name": _t.get("name") or _basic_names.get(_tcode, _tcode),
                    "otype": _t.get("otype") or "tech_sentiment",
                    "score": _t.get("score"),
                    "stop_plan": _t.get("stop_plan") or {},
                    "risk_level": _t.get("risk_level") or "",
                    "add_date": _t.get("add_date") or "",
                })
    except Exception:
        pass
    # ★#180 止损止盈：机器池无定制 stop_plan → 用类型止损矩阵默认（stop_plan_for）
    try:
        from strategy.portfolio import stop_plan_for, _load_stop_matrix
        _MATRIX = _load_stop_matrix()
    except Exception:
        _MATRIX = {}
    con = connect_ro(_bars_db(), timeout=3)     # ★D1/B1：见文件头
    existing = {e["code"] for e in pool["entries"]}
    added = 0
    for code in codes:
        if code in existing:
            # ★#180 已存在但止损空 → 补止损（首次运行旧代码遗留）
            for _e in pool["entries"]:
                if _e["code"] == code and not (_e.get("stop_plan") or {}):
                    _e["stop_plan"] = stop_plan_for("machine_top01", _MATRIX) or {
                        "otype": "machine_top01", "stop_loss_pct": 0.07,
                        "time_stop_weeks": 8, "max_drawdown_pct": 0.12}
                    added += 1
            continue
        nm, ot, sp, rk = names.get(code, (code, "machine_top01", {}, ""))
        if not nm or nm == code:
            nm = _basic_names.get(code, code)
        if not sp:
            sp = stop_plan_for(ot or "machine_top01", _MATRIX) or {}
        if not sp:
            # ★#180 通用默认止损（机器池兜底：时间止损 8 周 + 回撤 -12% + 7% 硬止损）
            sp = {"otype": ot or "machine_top01", "stop_loss_pct": 0.07,
                  "time_stop_weeks": 8, "time_stop_min_gain": 0.0,
                  "trailing_ma": None, "max_drawdown_pct": 0.12}
        row = con.execute("SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust=?",
                          (code, entry_date, ADJUST)).fetchone()
        pool["entries"].append({
            "code": code, "name": nm, "otype": ot or "machine_top01",
            "score": float(top[[i for i, (k, _) in enumerate(top) if eval(k)[1] == code][0]][1]),
            "risk_level": rk or "", "beneish": "",
            "stop_plan": sp or {}, "pool_type": "machine_top01",
            "decided": "", "entry_date": entry_date,
            "entry_close": row[0] if row else None,
            "fwd": {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None},
            "age_days": 0,
        })
        existing.add(code)
        added += 1
    # ★#375 短线候选入池（带止损止盈条件，otype=tech_sentiment，保留短线 stop_plan）
    for s in _short_list:
        code = s["code"]
        if code in existing:
            continue
        row = con.execute("SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust=?",
                          (code, s.get("add_date") or entry_date, ADJUST)).fetchone()
        pool["entries"].append({
            "code": code, "name": s["name"], "otype": s["otype"],
            "score": s["score"], "risk_level": s["risk_level"], "beneish": "",
            "stop_plan": s["stop_plan"], "pool_type": "machine_top01",
            "decided": "", "entry_date": s.get("add_date") or entry_date,
            "entry_close": row[0] if row else None,
            "fwd": {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None},
            "age_days": 0,
        })
        existing.add(code)
        added += 1
    con.close()
    if added:
        _write(pool)
        print(f"机器池: 强因子 top{n_top} 入池 {added} 只（{entry_date}，因子 {len(codes)} + 短线 {len(_short_list)}）")
    else:
        print(f"机器池: 无新入池（{entry_date} 已存在）")
    return pool


def append_human_select() -> dict:
    """★2026-08-12 用户需求#180：人工选择池（human_select）
    从 deck_decisions 取 action=buy 且带 pitch_meta（= 人工审批通过）的股票入池——
    人在决策页点"买入"即人工选择，带该候选的止损止盈（pitch_meta.stop_plan）。"""
    pool = load_latest()
    _dfs = sorted((BASE / "logs").glob("deck_decisions_*.json"), key=lambda x: x.stat().st_mtime)
    if not _dfs:
        print("人工池: 无审批记录")
        return pool
    decisions = [r for r in json.loads(_dfs[-1].read_text(encoding="utf-8"))
                 if isinstance(r, dict) and r.get("action") == "buy"]
    if not decisions:
        print("人工池: 无人工 buy 记录")
        return pool
    con = connect_ro(_bars_db(), timeout=3)     # ★D1/B1：见文件头
    existing = {e["code"] for e in pool["entries"]}
    added = 0
    for r in decisions:
        code = r.get("code")
        if not code:
            continue
        # ★#180 人工池语义：同 code 已存在 → 升级标记为 human_select（人工选择最高优先级）
        #   ★2026-10-06 牛散链修复：**只升级"机器/自动"池**，绝不动按决策者归因的 niu_select/ai_select
        #   （否则人工审批一只票就会把牛散/AI 的独立记录改写成人工池，按 persona 的远期样本被吃掉；
        #    同款缺陷在 deck_server.py `/api/decide` 联动块已一并修）。
        _dup = [e for e in pool["entries"] if e["code"] == code]
        if _dup:
            _tgt = [e for e in _dup if e.get("pool_type") not in ("niu_select", "ai_select")]
            if _tgt:
                if _tgt[0].get("pool_type") != "human_select":
                    _tgt[0]["pool_type"] = "human_select"
                    _tgt[0]["decided"] = "buy"
                    added += 1
                continue      # 已有非归因池条目且已升级 → 不再另建（原语义）
            # ★只有 niu_select/ai_select 条目（该票仅被牛散/AI 选中）⇒ **不覆盖它们**，
            #   改按 append_ai_select 的既有先例**另建一条 human_select 独立条目**（人工池=持仓，#346），
            #   否则"人工买了牛散选的票"在人工池里彻底没有记录（覆盖面缺口）。
            if any(e.get("pool_type") == "human_select" for e in _dup):
                continue
        pm = r.get("pitch_meta") or {}
        entry_date = r.get("date") or datetime.now().strftime("%Y-%m-%d")
        row = con.execute("SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust=?",
                          (code, entry_date, ADJUST)).fetchone()
        pool["entries"].append({
            "code": code, "name": code,
            "otype": pm.get("otype", ""),
            "score": pm.get("score"),
            "risk_level": pm.get("risk_level", ""), "beneish": (pm.get("beneish") or ""),
            "stop_plan": pm.get("stop_plan") or {}, "pool_type": "human_select",
            "decided": "buy", "entry_date": entry_date,
            "entry_close": row[0] if row else None,
            "fwd": {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None},
            "age_days": 0,
        })
        existing.add(code)
        added += 1
    con.close()
    if added:
        _write(pool)
        print(f"人工池: 人工选择 {added} 只入池（含止损止盈）")
    else:
        print(f"人工池: 无新入池（{len(decisions)} 条 buy 均已存在）")
    return pool


# ★2026-10-06 牛散链修复（persona 白名单）：persona 元数据从代码硬编码搬到
#   config/niu_personas.yaml（AGENTS.md 铁律#2：「牛散 persona 元数据」属"会变的东西"，必须放配置文件）。
#   读取顺序：config/niu_personas.yaml → config/niu_personas.yaml.example → 本文件内置兜底（缺失不崩溃）。
#   ★边界：真正的"能不能对话"由 HARNESS 桥 PERSONAS 决定（harness/ 本仓不改）
#     ⇒ 本表必须 ⊆ 桥的 PERSONAS；现状 7 项与桥 7 键集合相等（2026-10-06 实测）。
_PERSONA_FALLBACK = {
    "linyuan": "林园", "fengliu": "冯柳", "chaoguyangjia": "炒股养家",
    "chenxiaoqun": "陈小群", "zhangmengzhu": "章盟主", "zhaolaoge": "赵老哥",
    "methodology": "方法论·牛散蒸馏",
}


def _load_persona_registry() -> dict:
    """config/niu_personas.yaml（缺失→.example）→ {id: name}；都不可用 → 内置兜底。

    只读 `personas[].id/name`；文件损坏/为空一律回退（绝不因配置缺失崩溃）。"""
    for _fn in ("niu_personas.yaml", "niu_personas.yaml.example"):
        _p = BASE / "config" / _fn
        if not _p.exists():
            continue
        try:
            import yaml as _yaml
            d = _yaml.safe_load(_p.read_text(encoding="utf-8")) or {}
            out = {}
            for it in (d.get("personas") or []):
                if isinstance(it, dict) and it.get("id"):
                    out[str(it["id"]).strip()] = str(it.get("name") or it["id"])
            if out:
                return out
        except Exception:
            continue
    return dict(_PERSONA_FALLBACK)


PERSONA_NAMES = _load_persona_registry()
POOL_NAMES = {
    "auto_pitch": "🅰 自动入池", "machine_top01": "🅱 机器强因子",
    "human_select": "🅲 人工选择", "ai_select": "🅳 AI 精选", "niu_select": "牛散主观",
}


def is_valid_persona(persona: str) -> bool:
    """persona 是否属于注册表（7 位牛散）——入池写盘的唯一判据。

    ★2026-10-06：原 `append_niu_select` 无任何校验、`PERSONA_NAMES.get(persona, persona)`
      把任意字符串原样写进池的 persona/persona_name ⇒ 按决策者分组的远期统计被污染。"""
    return str(persona or "").strip() in PERSONA_NAMES


# ★2026-10-06 G（轮次留痕）：旧条目无 `round` 字段 ⇒ **一律视作第 1 轮**（历史行为等价：
#   在加字段之前，同一个 (persona, entry_date, code) 只可能被"同日复核更新"原地改写过若干次，
#   没有任何编号 ⇒ 把它当第 1 轮，则老池第一次多轮写入自然得到 round=2，语义正好接上）。
NIU_ROUND_LEGACY = 1
# round_history 最多保留的历史轮数（防止一条多次被覆盖的条目无限膨胀；保留最近的 N 轮）
NIU_ROUND_HISTORY_MAX = 12


def niu_round_of(entry: dict) -> int:
    """条目当前轮次（≥1 的整数）——★**读取轮次的唯一入口，向后兼容**。

    旧池文件（2026-10-06 之前写入的 84 条牛散条目）**没有** `round` 字段：
      本函数对缺失/非法/小于 1 的值一律返回 `NIU_ROUND_LEGACY`(=1)，**不抛异常、不改写旧值**。
      读取方请一律走本函数（或 `e.get("round")`）——不得假设字段存在。
    """
    try:
        r = int(entry.get("round"))
    except (TypeError, ValueError):
        return NIU_ROUND_LEGACY
    return r if r >= 1 else NIU_ROUND_LEGACY


def next_niu_round(entries: list, persona: str, date: str) -> int:
    """该 persona **在入池日 date** 的下一轮次 = 已有牛散条目最大轮次 + 1（无历史 ⇒ 1）。

    ★口径选择（与 docs/自检_控制页_20261006.md §10.22.5「一 persona 一轮 = 一次 niu/chat」
      「多轮以最完整轮为权威轮、以 rechecked 原地覆盖」对齐）：
      · 轮次**按 (persona, entry_date) 记**，而不是按 (persona, entry_date, code)：一次
        `append_niu_select` 调用 = 一轮，同一轮内所有标的共享同一个 round。
        若改为逐 code 取最大轮次 +1，则"本轮新出现的标的"会退回第 1 轮 ⇒ 同一轮出现混合编号。
      · 旧条目（无 `round`）按 `niu_round_of` 视作第 1 轮 ⇒ 老池上第一次多轮写入 = 第 2 轮。
      · **跨日**：本条只统计 `entry_date == date` 的条目 ⇒ 新的一天从第 1 轮重新起算，
        与"同日同人同股覆盖、跨日新建条目"的既有去重口径一致（跨日新建的条目自身是那个
        入池日的第 1 轮）。
    """
    mx = 0
    for e in entries:
        if e.get("pool_type") != "niu_select" or e.get("persona") != persona:
            continue
        if str(e.get("entry_date") or "") != str(date or ""):
            continue
        mx = max(mx, niu_round_of(e))
    return mx + 1


def append_niu_select(persona: str, picks: list, date: str = "",
                      snapshot_date: str = "", round_no=None) -> dict:
    """★2026-08-15 用户需求：牛散主观决策池（niu_select——独立模块，按决策者分组远期验证）
    7 位牛散（林园/冯柳/炒股养家/陈小群/章盟主/赵老哥/方法论）在控制页对话中给出选股决策
    （基于量化 Pitch 快照），桥接记录后调用本函数入池：
      - pool_type='niu_select'（与 A/B/C/D 四池并列 = 第 5 池）
      - 每条目带 persona（决策者）+ niu_reason + niu_priority + snapshot_date（基于的快照）
      - 入池即享受 fwd 远期验证（T+1/5/20/60），summary_by_pool 按 persona 分组回测有效性
    同 code 不同 persona = 不同条目（按决策者独立追踪）；同 persona 同 code 当日重复 → 复核更新。
    picks: [{code, action, priority, reason_short}]  action∈buy/hold/sell/watch

    ★2026-10-06 G（**轮次字段**：给"权威轮覆盖"做字段级留痕，补 §10.22.6③ 的缺口）：
      每条 niu_select 条目新增三个字段（**其他池的条目一字不动**）：
        · `round`          —— 该条目的第几轮（≥1 整数，**新写入必带**）；
        · `superseded_by`  —— 本条被哪一轮覆盖时填那个轮次号；**未被覆盖 ⇒ null**；
        · `round_history`  —— 被覆盖掉的旧轮记录（最近的在前，最多 `NIU_ROUND_HISTORY_MAX` 条）：
          `{round, round_source, niu_action, niu_priority, niu_reason, snapshot_date,
            superseded_by, superseded_at}`——★"旧条目标 superseded_by=<新轮次>"就落在**这一条**
          上（见下"为什么不是新建一条旧条目"）。
      **轮次怎么定**：`round_no` 传入则用之（须为 ≥1 整数且**严格大于**池内同人同日最大轮次）；
      否则由 `next_niu_round()` 自算 = 同人同日最大轮次 + 1。返回值里带回本轮轮次
      （`pool["_niu_call"]["round"]`，`/api/niu/record` 原样回传），未写盘时 round=None。
      **覆盖如何留痕（与"不产生重复条目"同时成立）**：同日同人同股仍**原地覆盖**（不改去重口径、
      不改条数、不动 fwd），但覆盖前把**旧轮的内容 + `superseded_by=新轮次`** 记进
      `round_history`，条目本体的 `round` 提升为新轮、`superseded_by` 保持 null（它现在是权威轮）。
      ★为什么不"新建一条旧条目再标 superseded_by"：那会让 §10.22.5 第 2 条「权威轮以 rechecked
      原地覆盖、**不产生重复条目**」失效，并直接改变池条数/persona 计数与 fwd 样本数
      （本轮验收明确要求"条数与 persona 计数不变"）——故取**等价留痕**：旧轮记录留在
      `round_history` 里且带 `superseded_by`。
      ★不变量：写入轮次**严格递增**（传入值不满足则忽略并回落自算 + 打印告警）⇒ 覆盖方向永远
      "旧轮 → 新轮"，`superseded_by` 无歧义；空决策（picks=[]）**不消耗轮次**（不写盘 ⇒ round=None）。

    ★2026-10-06 牛散链修复（4 处，均为"池被写脏"的真实缺口）：
      1. **persona 白名单**：不在 PERSONA_NAMES（= config/niu_personas.yaml）⇒ 打印合法值并
         原样返回（不写盘）。原实现无校验，任意字符串都会被 `PERSONA_NAMES.get(persona, persona)`
         原样写进 pool ⇒ 按决策者分组的远期统计被污染。
      2. **入池日口径**：`date or now()` → `_norm_entry_date(date)` + 未来日钳制（与 append_pitch
         `:251` 同一防御）。原写法可把 '0000-00-00'/'' 当真值写进池 ⇒ `_entry_date_ok()` 判脏 ⇒
         update_fwd 永远跳过该条（2026-09-15 已为其它池修过，牛散池漏修）。
      3. **代码合法性**：code 不在 stock_basic（已载入的名表）⇒ 计数 `rejected` 并跳过。
         原实现只 `if not code: continue`，假代码（如 '999999.SH'）入池后 `update_fwd` 因
         `_merged_rows` 为空在 `:415-417` continue ⇒ 永久"跟踪中"，虚增样本数。
      4. **去重索引**：原 `existing = {code: entry}` 按 **code 单键**索引（同 code 多 persona 时只剩
         最后一条）⇒ 同 persona 同 code 跨日重复入池（docstring 明示应跳过）。改按 (code, persona) 判定。
    """
    persona = str(persona or "").strip()
    if not is_valid_persona(persona):
        print(f"牛散池: 非法 persona「{persona}」⇒ 不入池（合法值：{', '.join(PERSONA_NAMES)}）")
        return load_latest()
    pool = load_latest()
    _by_code = {}
    for _e in pool["entries"]:
        _by_code.setdefault(_e.get("code"), []).append(_e)
    # ★入池日：唯一入口 _norm_entry_date（拒收占位）+ 未来日钳制到库内最近交易日
    date = _norm_entry_date(date)
    _mx = _latest_trade_date()
    if _entry_date_ok(_mx) and date > _mx:
        date = _mx
    # ★G：本轮轮次（自算 or 调用方传入）+ 本轮调用结果（**只在本轮返回对象上**，见函数末）
    _max_round = next_niu_round(pool["entries"], persona, date) - 1
    _round, _round_src, _auto_round = _max_round + 1, "auto", _max_round + 1
    if round_no is not None:
        try:
            _rn = int(round_no)
        except (TypeError, ValueError):
            _rn = None
        if _rn is None or _rn < 1 or _rn <= _max_round:
            print(f"牛散池: {persona} 传入 round={round_no!r} 不满足『≥1 且严格大于同人同日"
                  f"最大轮次 {_max_round}』⇒ 忽略并回落自算第 {_auto_round} 轮"
                  f"（保证覆盖方向永远 旧轮→新轮）")
        else:
            _round, _round_src = _rn, "caller"
    _call = {"persona": persona, "date": date, "round": None, "round_source": None,
             "round_attempted": None, "max_round_before": _max_round,
             "added": 0, "rechecked": 0, "rejected": 0,
             "wrote": False, "superseded": []}
    if not picks:
        print(f"牛散池: {persona} 今日无决策（空数组）")
        pool["_niu_call"] = _call      # 空决策不消耗轮次 ⇒ round 保持 None（本轮未写盘）
        return pool
    # 名称补全（stock_basic）
    _basic_names = {}
    try:
        _bc = connect_ro("data/cache/stock_basic.db", timeout=3)     # ★D1/B1：见文件头
        _basic_names = dict(_bc.execute("SELECT code, name FROM stock_basic").fetchall())
        _bc.close()
    except Exception:
        pass
    con = connect_ro(_bars_db(), timeout=3)     # ★D1/B1：见文件头
    added = rechecked = rejected = 0
    _rejected = []
    for pk in picks:
        code = str(pk.get("code") or "").strip()
        if not code:
            continue
        # ★2026-10-06 修复 3：代码合法性闸门（名表非空才判——名表读取失败时不误拒）
        if _basic_names and code not in _basic_names:
            rejected += 1
            _rejected.append(code)
            continue
        action = str(pk.get("action") or "watch").strip().lower()
        if action not in ("buy", "hold", "sell", "watch"):
            action = "watch"
        # ★2026-10-06 修复 4：按 (code, persona) 取同人同股的历史条目（原单键 code 索引会漏判）
        _same = [x for x in _by_code.get(code, [])
                 if x.get("pool_type") == "niu_select" and x.get("persona") == persona]
        if _same and _same[-1].get("entry_date") == date:
            # 同日同人同股 → 复核更新（理由/动作刷新，不重复建档）
            _live = _same[-1]
            _live_r = niu_round_of(_live)
            if _round > _live_r:
                # ★G 留痕：先把"被覆盖的那一轮"整条记进 round_history 并标 superseded_by=新轮次
                _hist = _live.get("round_history")
                if not isinstance(_hist, list):
                    _hist = []
                _hist.insert(0, {
                    "round": _live_r,
                    "round_source": ("field" if "round" in _live else "legacy_default"),
                    "niu_action": _live.get("niu_action", ""),
                    "niu_priority": _live.get("niu_priority", ""),
                    "niu_reason": _live.get("niu_reason", ""),
                    "snapshot_date": _live.get("snapshot_date", ""),
                    "superseded_by": _round,                       # ★旧轮被第 _round 轮覆盖
                    "superseded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })
                _live["round_history"] = _hist[:NIU_ROUND_HISTORY_MAX]
                _live["round"] = _round
                _live["superseded_by"] = None                      # 本体 = 当前权威轮，未被覆盖
                _call["superseded"].append({"code": code, "round": _live_r, "superseded_by": _round})
            # else 分支不可达：_round ≥ _max_round+1 > 同人同日任一条目的轮次（构造保证严格递增）
            _live["niu_action"] = action
            _live["niu_reason"] = pk.get("reason_short", "")
            _live["niu_priority"] = pk.get("priority", "")
            if snapshot_date:
                _live["snapshot_date"] = snapshot_date             # 权威轮所依据的快照
            rechecked += 1
            continue
        if _same:
            continue  # 历史已建过（不同日）——本轮入池只在当日新建一次；历史条目继续 fwd
        row = con.execute("SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust=?",
                          (code, date, ADJUST)).fetchone()
        pool["entries"].append({
            "code": code, "name": _basic_names.get(code, code),
            "otype": "niu_subject", "score": None,
            "risk_level": "", "beneish": "",
            "stop_plan": {}, "pool_type": "niu_select",
            "persona": persona, "persona_name": PERSONA_NAMES.get(persona, persona),
            "niu_action": action, "niu_reason": pk.get("reason_short", ""),
            "niu_priority": pk.get("priority", ""),
            "snapshot_date": snapshot_date, "decided": "",
            "entry_date": date, "entry_close": row[0] if row else None,
            "fwd": {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None},
            "age_days": 0,
            # ★G：新写入**必带** round；superseded_by=null（尚未被覆盖）；历史空
            "round": _round, "superseded_by": None, "round_history": [],
        })
        _by_code.setdefault(code, []).append(pool["entries"][-1])
        added += 1
    con.close()
    if rejected:
        print(f"牛散池: {persona} 拒绝 {rejected} 条非法代码（不在 stock_basic）：{', '.join(_rejected[:5])}")
    if added or rechecked:
        # ★拒绝全部 ⇒ 池内无任何变化 ⇒ 不落盘（避免只为一个动作标记写池文件）
        pool["last_action"] = {"date": date, "persona": persona,
                               "added": added, "rechecked": rechecked,
                               "rejected": rejected, "rejected_codes": _rejected[:20],
                               # ★G：轮次与覆盖留痕也写进 last_action（池文件里可审计）
                               "round": _round, "round_source": _round_src,
                               "superseded": _call["superseded"][:20]}
        _write(pool)     # ★注意：这里落盘的是**没有** `_niu_call` 键的池（见下）
        print(f"牛散池: {persona} 第 {_round} 轮（{_round_src}）决策入池 {added} 只 + 复核 {rechecked}"
              f"（覆盖留痕 {len(_call['superseded'])} 条，{date}）→ 池内 {len(pool['entries'])} 条")
    _call.update({"round": _round if (added or rechecked) else None,   # ★未写盘 ⇒ None（未消耗轮次）
                  "round_source": _round_src,
                  "round_attempted": _round,      # 本次"本会用到"的轮次（未写盘时也给出，便于排障）
                  "added": added, "rechecked": rechecked, "rejected": rejected,
                  "wrote": bool(added or rechecked)})
    # ★G：本轮结果挂到**返回对象**上（`_write` 已在上方完成 ⇒ 池文件里不含该键，不污染归档）；
    #   调用方（deck_server `/api/niu/record`）据此回传**本轮的**轮次与计数，
    #   而不是去读 `last_action`（那可能是上一位决策者/上一次调用写的）——与 E 修复同源。
    pool["_niu_call"] = _call
    return pool


def summary_by_pool() -> dict:
    """★2026-08-15 主观多池远期：按池分组汇总（A/B/C/D/牛散 5 池 + 牛散按决策者细分）
    每池 t1/t5/t20/t60 avg_ret + win_rate + n；latest 均值。

    ★2026-10-06 退役语义（读时兜底，**口径 = 成员资格 ≠ 收益样本**，父裁定 (b)）：
      · `stale=True` 的条目（= 组合已卖出、见 `retire_stale()`）**退出"池成员资格/决策共识"**：
        池 `n`、`niu_personas[p].n`、卡片共识都按**活跃**条目算；
      · ★但**保留于分档收益统计**（`t1/t5/t20/t60/latest` 的 `avg_ret`/`win_rate`）——
        理由：`decided=sell` 是**准确终态**且其 `fwd` 是**已实现结局**，按结果删样本 = 引入幸存者式偏差；
      · 因此每个池/每位人格**同时**给出 `n`（活跃成员）与 **`n_stale_in_stats`**（计入收益统计的退役条数）；
      · 响应级：`n_entries`（池文件条目数）/ `n_active`（活跃成员数）/ `stale_excluded`（**退出成员资格**的条数）
        / `stale_in_stats`（**仍计入收益样本**的条数）+ `caliber` 说明串。
    """
    pool = load_latest()
    _all = pool["entries"]                                  # ★全量：收益样本（含退役）
    active = [e for e in _all if not e.get("stale")]        # ★活跃：成员资格 / 决策共识
    out = {"ts": pool.get("ts", ""), "n_entries": len(_all), "n_active": len(active),
           "stale_excluded": len(_all) - len(active),       # 退出**成员资格**的条数
           "stale_in_stats": len(_all) - len(active),       # 仍计入**收益样本**的条数（口径 (b)：两者同数、含义不同）
           "caliber": "成员资格 ≠ 收益样本：stale 条目不进 n/共识，但其 fwd 仍计入分档收益统计（avg_ret/win_rate）",
           "pools": {}, "niu_personas": {}}

    def _stat(sub):
        res = {}
        for h in FWD_HORIZONS:
            vals = [e["fwd"].get(f"t{h}") for e in sub if e["fwd"].get(f"t{h}")]
            if vals:
                rets = [v["ret"] for v in vals]
                res[f"t{h}"] = {"n": len(vals), "avg_ret": round(sum(rets) / len(rets), 4),
                                "win_rate": round(sum(1 for r in rets if r > 0) / len(rets), 4)}
            else:
                res[f"t{h}"] = {"n": 0, "avg_ret": None, "win_rate": None}
        lats = [e["fwd"].get("latest") for e in sub if e["fwd"].get("latest")]
        if lats:
            rets = [v["ret"] for v in lats]
            res["latest"] = {"n": len(lats), "avg_ret": round(sum(rets) / len(rets), 4),
                             "win_rate": round(sum(1 for r in rets if r > 0) / len(rets), 4)}
        return res

    # ★口径 (b)：成员资格用 `active`（决定 n），收益样本用 `_all`（决定 t*/latest 均值）。
    #   `_stat(sub)` 本身与"池成员"**无耦合**（只读传入列表的 fwd）⇒ 本改动**无结构冲突**，
    #   最小改法就是把两条列表分别喂给"计数"与"统计"。
    pools_all, pools_act = {}, {}
    for e in _all:
        pt = e.get("pool_type") or "auto_pitch"   # 历史无标记 → 归 auto_pitch（四池优化）
        pools_all.setdefault(pt, []).append(e)
        if not e.get("stale"):
            pools_act.setdefault(pt, []).append(e)
    # ★2026-10-06 牛散链修复（池键暴露）：POOL_NAMES 注册的 5 池**恒出现在 pools**。
    #   原实现只对 entries 里**出现过**的 pool_type 建键 ⇒ 无 niu_select 条目时键整体缺失，
    #   而前端 ui_v2/pages/pitchtrack.html:203 `POOL_ORDER.filter(k => pools[k])` + `:207-213` KPI
    #   都按池名取值 ⇒ 「B 机器强因子 / D AI 精选 / ★牛散」恒 0 或整行消失。
    #   n=0 + t*/latest 全 None 是**真实值**（该池确实没有样本），不是编造数据。
    for _pt in POOL_NAMES:
        pools_all.setdefault(_pt, [])
        pools_act.setdefault(_pt, [])
    for pt, sub_all in pools_all.items():
        _act = pools_act.get(pt, [])
        out["pools"][pt] = {"name": POOL_NAMES.get(pt, pt),
                            "n": len(_act),                       # ★成员资格（活跃）
                            "n_stale_in_stats": len(sub_all) - len(_act),   # ★计入收益样本的退役条数
                            **_stat(sub_all)}                     # ★收益统计含退役
    niu_all = [e for e in _all if e.get("pool_type") == "niu_select"]
    for e in niu_all:
        p = e.get("persona") or "?"
        out["niu_personas"].setdefault(p, {"name": e.get("persona_name") or p, "n": 0,
                                           "n_stale_in_stats": 0, "entries": []})
        out["niu_personas"][p]["entries"].append(e)
    for p in out["niu_personas"].values():
        _es = p["entries"]
        p["n"] = sum(1 for e in _es if not e.get("stale"))          # ★成员资格（活跃）
        p["n_stale_in_stats"] = sum(1 for e in _es if e.get("stale"))
        st = _stat(_es)                                            # ★收益统计含退役
        p.pop("entries", None)
        p.update(st)
    return out


def append_ai_select(picks: list, date: str = "", skip_reason: str = "") -> dict:
    """★2026-08-13 用户需求（#294 预留）：AI 主观选股池（ai_select——第 4 池）
    知识库 AI 每天跑数据库 → 从 pitch 里主观选几只 → 通过 /api/ai/select 调用本函数入池。
    入池即享受远期池 fwd 验证（T+1/5/20/60 自动追踪）——AI 结论自动复盘。
    ★#297 自由裁决权：AI 可选 0-5 只（可以不选）——picks 空 + skip_reason 记录"今日不选+理由"（算已回应，不告警）。
    picks: [{code, reason, confidence}]  reason=主观理由（复盘归因），confidence=0~1 置信度"""
    pool = load_latest()
    existing = {e["code"] for e in pool["entries"]}
    date = date or datetime.now().strftime("%Y-%m-%d")
    if not picks:
        # ★#297 今日不选（自由裁决权）：记录理由即履职
        _append_ai_insight([], date, 0, skip_reason=skip_reason)
        print(f"AI 池: 今日不选（{skip_reason or 'AI 判断无合适标的'}）——已记录，不告警")
        return pool

    # 从最新 pitch_v2 补全候选信息（otype/score/stop_plan——AI 从 pitch 里选，理应命中）
    _pf = None
    try:
        _fs = sorted((BASE / "logs").glob("pitch_v2*.json"), key=lambda x: x.stat().st_mtime)
        if _fs:
            _pf = {p.get("code"): p for p in (json.loads(_fs[-1].read_text(encoding="utf-8")).get("pitch") or [])}
    except Exception:
        pass

    added = 0
    rechecked = 0
    for pk in picks:
        code = str(pk.get("code") or "").strip()
        if not code:
            continue
        src = (_pf or {}).get(code) or {}
        _dup = [e for e in pool["entries"] if e["code"] == code]
        _ai_dup = [e for e in _dup if e.get("pool_type") == "ai_select"]
        if _ai_dup:
            # ★已在 D 池（历史自动精选过）→ 今日复核（last_ai_check 可见更新，不重复新建）
            for _e in _ai_dup:
                _e["last_ai_check"] = date
                _e["ai_check_note"] = pk.get("reason", "")
                if pk.get("confidence") is not None:
                    _e["ai_confidence"] = pk.get("confidence")
            rechecked += 1
            continue
        if _dup:
            # ★#300 防假象：池中有非 ai_select 旧条目（pool_type=None/auto_pitch 等）——
            #   **不把旧批标记成今日自动精选**，改为新建今日 ai_select 独立条目（entry_date=今日，
            #   独立 fwd 追踪；UI D 池可见）。2026-08-13 修复：此前直接跳过导致 D 池恒空——
            #   候选总是早批旧条目（08-11 入池）→ 自动精选从未真正产生 ai_select 条目
            pass  # 落到下方统一新建
        pool["entries"].append({
            "code": code, "name": src.get("name") or code,
            "otype": src.get("otype") or src.get("otype_name") or "ai_subject",
            "score": src.get("score"),
            "risk_level": (src.get("risk") or {}).get("level", "") if isinstance(src.get("risk"), dict) else "",
            "beneish": (src.get("beneish") or ""),
            "stop_plan": src.get("stop_plan") or {},
            "pool_type": "ai_select",
            "ai_reason": pk.get("reason", ""),
            "ai_confidence": pk.get("confidence"),
            "last_ai_check": date,
            "decided": "", "entry_date": date,
            "entry_close": None,  # update_fwd 自动补
            "fwd": {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None},
            "age_days": 0,
        })
        existing.add(code)
        added += 1

    if added or rechecked:
        # ★2026-08-13：记录本次动作到池（last_action）——调用方（日报/接口）可精确读取
        #   本次新增/复核数，避免从条目反推（同日 entry_date/last_ai_check 会混淆历史）
        pool["last_action"] = {"date": date, "added": added, "rechecked": rechecked}
        _write(pool)
        _append_ai_insight(picks, date, added, rechecked=rechecked)
        _t = f"新增 {added} 只" if added else ""
        _t += (" + " if added and rechecked else "") + (f"复核 {rechecked} 只" if rechecked else "")
        print(f"AI 池: 自动精选 {_t}（{date}）——入池即 fwd 验证，复核即今日确认")
    else:
        print(f"AI 池: 无变化")
    return pool


def _append_ai_insight(picks: list, date: str, added: int, skip_reason: str = "", rechecked: int = 0):
    """AI 复盘记录（logs/ai_insights.json 追加——AI 结论 + 远期表现自动 join 复盘）
    ★#297：picks 空 + skip_reason → 记录"今日不选+理由"（type=skip，算已回应）
    ★2026-08-13：rechecked>0 → 记录 type=recheck 汇总条目（重复候选的今日复核）"""
    try:
        f = BASE / "logs" / "ai_insights.json"
        recs = []
        if f.exists():
            recs = json.loads(f.read_text(encoding="utf-8"))
        if not picks and skip_reason:
            recs.append({
                "date": date, "code": "", "type": "skip",
                "reason": skip_reason, "confidence": None,
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
        for pk in picks:
            code = str(pk.get("code") or "").strip()
            if not code:
                continue
            recs.append({
                "date": date, "code": code, "type": "pick",
                "reason": pk.get("reason", ""),
                "confidence": pk.get("confidence"),
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
        if rechecked > 0:
            recs.append({
                "date": date, "code": "", "type": "recheck",
                "reason": f"自动精选复核 {rechecked} 只（候选已在远期池，今日确认延续）",
                "confidence": None,
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
        f.write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="历史 Pitch 远期收益池")
    ap.add_argument("--append", type=str, default=None, help="pitch_v2 输出 json 路径（入池）")
    ap.add_argument("--update", action="store_true", help="更新远期收益")
    ap.add_argument("--summary", action="store_true", help="汇总统计")
    ap.add_argument("--dedupe", action="store_true", help="清理同 code 重复（保留最早）")
    ap.add_argument("--machine", type=int, default=0, help="机器强因子 top N 入池（0.1% ≈ 5）")
    ap.add_argument("--human", action="store_true", help="人工选择 buy 入池")
    ap.add_argument("--niu", type=str, default=None, help="牛散决策入池（persona id）")
    ap.add_argument("--niu-picks", type=str, default="", help="牛散决策: code:action:priority:reason,code2:...")
    ap.add_argument("--pool-summary", action="store_true", help="按池分组汇总（5 池 + 牛散按决策者）")
    ap.add_argument("--repair-entry-dates", action="store_true",
                    help="迁移：修复历史脏入池日（0000-00-00）并落盘")
    args = ap.parse_args()
    if args.append:
        append_pitch(Path(args.append))
    if args.machine:
        append_machine_top01(args.machine)
    if args.human:
        append_human_select()
    if args.niu:
        picks = []
        for seg in [s for s in args.niu_picks.split(",") if s]:
            parts = seg.split(":")
            if len(parts) >= 2:
                picks.append({"code": parts[0], "action": parts[1],
                              "priority": parts[2] if len(parts) > 2 else "",
                              "reason_short": parts[3] if len(parts) > 3 else ""})
        append_niu_select(args.niu, picks)
    if args.update:
        update_fwd()
    if args.summary:
        print(json.dumps(summary(), ensure_ascii=False, indent=1))
    if args.pool_summary:
        print(json.dumps(summary_by_pool(), ensure_ascii=False, indent=1))
    if args.dedupe:
        dedupe()
    if args.repair_entry_dates:
        repair_entry_dates()
    if not (args.append or args.update or args.summary or args.machine or args.human
            or args.niu or args.pool_summary or args.dedupe or args.repair_entry_dates):
        # ★2026-09-13 修复：默认路径原只 update_fwd()，池文件不存在时直接"空池"返回
        #   → daily_pipeline / manual_update_worker（无 --append 调用）永远建不出
        #   logs/pitch_track_pool_*.json（「远期池 滞后」根因之一）。
        #   默认改为「先吸收最新 pitch_v2 入池 → 再更新远期收益 → 汇总」，
        #   任何调用方（管道/worker/dev_auto）都能产出池文件。
        _pv = _latest_pitch_v2()
        if _pv is not None:
            append_pitch(_pv)
        else:
            print("Pitch 远期池: 无 pitch_v2 文件（先跑 factors/opportunities/pitch_v2.py）")
        update_fwd()
        print(json.dumps(summary(), ensure_ascii=False, indent=1))
