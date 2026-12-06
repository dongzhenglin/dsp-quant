# -*- coding: utf-8 -*-
"""scripts/cleanup_nontrading_snapshots.py — 一次性清理「落在非交易日的快照分区」★2026-10-04

为什么需要它（B1/B2 的数据侧收尾）
==================================
`data/fetch_index_valuation.py:237`（旧）与 `data/fetch_consensus_snap.py:33`（旧）都把
**系统日期**当快照 `as_of`/`snap_date`，违反 `AGENTS.md` 数据边界第 7 条
（快照式域：`as_of` 必须由交易日历派生、不用系统日期；漏一天即永久缺口、不可回补）。
代码侧已修（两个脚本改为"最近已收盘交易日" + 非交易日拒绝落库），但**库里已经被写坏的
非交易日分区必须清掉**，否则：① 按交易日 join 的回测看不到它们；② 同一份上游快照被写进
多个假日期，制造"同值多日"的假序列。

实测被污染的分区（2026-10-04，只读复核）
---------------------------------------
  index_valuation.db::index_valuation_daily
      2026-01-17 / 2026-01-18（周末）  63 × 2 = 126 行（来源 danjuan_csv_seed:…）
      2026-10-02 / 2026-10-03 / 2026-10-04（国庆 + 周日） 63 × 3 = 189 行（来源 danjuan:index_eva）
  consensus_snap.db::consensus_snap
      20260912（周六）2413 行、20261004（周日）2434 行 = 4,847 行

判据（**只删"已确认非交易日"，绝不猜**）
======================================
两级权威日历，优先本地、其次交易所官方排定表：
  ① `data/cache/sector.db::trading_calendar`（13,070 行 = 8,736 交易日 + 4,334 非交易日，
     19901219~**20260930**）—— 由 bars.db 派生，**只能判过去**；
  ② `data/adata_source.py:latest_trade_date` 用的同一张表
     `adata.stock.info.trade_calendar()`（深交所官方，实测 365 行 / 覆盖到 **2026-12-31**，
     含长假排定）—— 用于 ① 覆盖不到的日期（如 2026-10-02/03/04）。

对表内每个候选日期 `d`（归一成 YYYYMMDD）：
  · ① 有该行且 `is_trading_day=0` → **确认非交易日** ⇒ 删；
  · ① 有该行且 `is_trading_day=1` → 真交易日 ⇒ **保留**（绝不动）；
  · ① 无该行：
      - `d <= max(①)` → ① 是日历表、窗口内每天都该有行 ⇒ 缺行即非交易日 ⇒ **确认非交易日**；
      - `d >  max(①)` → 查 ②：
          · ② 说 `trade_status=0` → **确认非交易日**（删）；
          · ② 说 `trade_status=1` → **保留**；
          · ② 取不到（adanet 不可达）时：`d` 在 `max(①)` 之后 `grace` 个自然日内
            （默认 14 天，`--future-grace-days`）→ **确认非交易日**（该窗口内日历早该排定，
            缺行即非交易日）；再远 → **保留**并列为 `unverifiable`（不删）。
        `--delete-unverifiable` 可强制删掉最后的 `unverifiable`（默认关闭）。
  · 日历不可读 / 表缺失 / 为空 → **拒绝执行**（不猜、不删）。

安全设计
========
· **默认 dry-run**（不写任何库）；真正删除必须显式 `--apply`。
· `--apply` **先备份**：整库文件 `shutil.copy2` 到
  `data/cache/_cleanup_nontrading_backup_<时间戳>/`（含 mtime，WAL/shm 若存在一并备份），
  并写 `_manifest.json` 记录"备份了什么、删了哪些日期/多少行"，可据此恢复。
· 删除用 `DELETE ... WHERE <日期列> IN (...)` 精确到**确认非交易日的日期**，不做全表重写。
· 探测阶段走 `data/ro_connect.connect_ro`（**优先 `mode=ro`**，只有 `-wal`/`-journal` 为空
  且文件头非 WAL 时才允许 `immutable=1`）。
  ★2026-10-04 修：原实现硬写 `mode=ro&immutable=1` —— 那是第十六批 D1 的 BLOCKER 同款写法，
  `immutable=1` **不读未 checkpoint 的 -wal** ⇒ 可能按**陈旧日历**把真实交易日的快照误判成非交易日
  并**删掉真数据**（不可逆）。本脚本要删生产库，绝不能在这种判据上冒险。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 scripts\\cleanup_nontrading_snapshots.py --dry-run
    <venv>\\Scripts\\python.exe -X utf8 scripts\\cleanup_nontrading_snapshots.py --apply
    # 可选：--tables index_valuation 只处理一张；--backup-dir <目录> 指定备份位置
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

CAL_DB = BASE / "data" / "cache" / "sector.db"
CAL_TABLE = "trading_calendar"
DEFAULT_BACKUP_ROOT = BASE / "data" / "cache"


def _open_ro(p: Path) -> sqlite3.Connection:
    """只读打开（★不用 immutable —— 见模块 docstring「安全设计」那条 2026-10-04 修复）。

    优先 `data/ro_connect.connect_ro`（带 `-wal` / 文件头守卫，会自动回退 `mode=ro`）；
    万一该模块不可用（开源包裁剪等），退回**普通 `mode=ro`**（仍然安全，只是少了回退链）。
    ⚠️**绝不**退回 `immutable=1`：在"要删数据"的脚本里，读陈旧日历的代价是删掉真数据。
    """
    try:
        from data.ro_connect import connect_ro                     # noqa: PLC0415
        return connect_ro(p, timeout=60, allow_immutable=False)
    except Exception:                                              # noqa: BLE001
        return sqlite3.connect(f"file:{Path(p).as_posix()}?mode=ro", uri=True, timeout=60)

# (逻辑名, 库文件(相对仓库根), 表名, 日期列, 日期存储格式 iso=YYYY-MM-DD / compact=YYYYMMDD)
TARGETS = [
    ("index_valuation", "data/cache/index_valuation.db", "index_valuation_daily", "date", "iso"),
    ("consensus_snap", "data/cache/consensus_snap.db", "consensus_snap", "snap_date", "compact"),
]


def _norm_date(raw, fmt: str) -> str:
    """把日期单元格归一成 `YYYYMMDD`（日历表存储格式）。无法解析返回 ''。"""
    s = str(raw).strip().replace("-", "")
    if fmt == "compact":
        s = s[:8]
    return s if len(s) == 8 and s.isdigit() else ""


def _load_calendar() -> dict:
    """读权威交易日历：{'max': 'YYYYMMDD', 'days': {'YYYYMMDD': 0/1}}（只读）。"""
    if not CAL_DB.exists():
        raise RuntimeError(f"交易日历库不存在：{CAL_DB}")
    # ★★2026-10-04 D1/B1【MUST-FIX】：本行原为 `sqlite3.connect(f"file:{CAL_DB.as_posix()}"
    #   "?mode=ro&immutable=1")` —— 正是本文件 :53-55 / :168-171 那两段说明所指的缺陷：
    #   本脚本按这份日历**删数据**，`immutable=1` 不读未 checkpoint 的 `-wal` ⇒ 可能按**陈旧
    #   日历**把真实交易日误判成非交易日并**删掉真数据**（不可逆）。改为本文件 :82 `_open_ro()`：
    #   `data/ro_connect.connect_ro(..., allow_immutable=False)`（+ 普通 mode=ro 兜底），
    #   确保 `-wal` 里已提交的日历行可见。
    con = _open_ro(CAL_DB)
    try:
        t = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                        (CAL_TABLE,)).fetchone()
        if not t:
            raise RuntimeError(f"{CAL_DB.name} 里没有表 {CAL_TABLE}")
        days = {}
        for d, flag in con.execute(f"SELECT date, is_trading_day FROM {CAL_TABLE}"):
            k = _norm_date(d, "compact")
            if k:
                days[k] = int(flag or 0)
        if not days:
            raise RuntimeError(f"{CAL_DB.name}::{CAL_TABLE} 为空")
        return {"max": max(days), "days": days}
    finally:
        con.close()


def _load_official_calendar() -> dict:
    """② 交易所官方排定日历（adata，深交所口径）：{'YYYYMMDD': 0/1}；取不到 → {}（不抛）。

    ★为什么需要它：`sector.db::trading_calendar` 由 bars.db 派生、**只到最近已收盘交易日**
      （实测 max=20260930）⇒ 长假期间写进去的 2026-10-02/03/04 在这一级日历里"查无此日"。
      而 adata 那份是**官方排定表**（覆盖到 2026-12-31，含长假 0/1 标注），能判定它们。
      口径与 `data/adata_source.py:338 latest_trade_date()` 的 docstring 完全一致
      （那里写明了"它与 sector.db::trading_calendar 互补：adata 这份含未来"）。
      取不到就返回 {}，由调用方回退到"宽限窗口"规则（绝不因此乱删或乱留）。
    """
    try:
        sys.path.insert(0, str(BASE))
        from data import adata_source as _AS
        mod = _AS._adata()
        if mod is None:
            return {}
        import pandas as _pd
        df = mod.stock.info.trade_calendar()
        if df is None or len(df) == 0:
            return {}
        d = df.copy()
        d["trade_date"] = _pd.to_datetime(d["trade_date"])
        return {r.strftime("%Y%m%d"): int(s) for r, s in zip(d["trade_date"], d["trade_status"])}
    except Exception as e:                                                      # noqa: BLE001
        print("[日历] ② 官方排定表取不到（%s: %s）→ 超出 ① 覆盖的日期按宽限窗口规则判定"
              % (type(e).__name__, str(e)[:80]))
        return {}


def _probe(cand: dict, cal: dict, delete_unverifiable: bool, grace_days: int) -> dict:
    """只读探测一张表：返回 确认非交易日 / 真交易日 / 无法判定 的日期与行数（不写任何库）。"""
    p = BASE / cand["db"]
    # ★★2026-10-04 修（本脚本自己的两个缺陷，都是运行时实测撞出来的）：
    #   ① **`date_col` 没进返回字典** ⇒ 调用方的 DELETE 用 `o["date_col"]` 取列名时直接
    #      `KeyError: 'date_col'`（实测：`--apply` 跑到删第一张表时崩，且**崩在备份之后、删除之前**，
    #      所以库没被改但也没清成）。修法：把 date_col 一并放进 out（它本来就是探测的输入）。
    #   ② **读日历用了 `immutable=1`**。这正是第十六批 D1 那条 BLOCKER 的同款写法：
    #      `immutable=1` 会让 SQLite **不读未 checkpoint 的 -wal**，于是可能按**陈旧日历**判定
    #      "哪天是交易日" ⇒ 把一个真实交易日的快照**误判成非交易日并删掉**（不可逆的删真数据）。
    #      修法：优先走 `data.ro_connect.connect_ro`（带 -wal/文件头守卫，自动回退 mode=ro）。
    out = {"name": cand["name"], "db": str(p), "exists": p.exists(), "table": cand["table"],
           "date_col": cand["date_col"],
           "rows_total": 0, "confirmed": [], "kept_trading": [], "unverifiable": [],
           "rows_would_delete": 0, "note": ""}
    if not p.exists():
        out["note"] = "库文件不存在 → 跳过"
        return out
    con = _open_ro(p)
    try:
        t = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                        (cand["table"],)).fetchone()
        if not t:
            out["note"] = "表不存在 → 跳过"
            return out
        cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % cand["table"])]
        if cand["date_col"] not in cols:
            out["note"] = "日期列 %s 不存在 → 跳过" % cand["date_col"]
            return out
        q = 'SELECT "%s", COUNT(*) FROM "%s" GROUP BY 1 ORDER BY 1' % (cand["date_col"], cand["table"])
        for raw, n in con.execute(q):
            n = int(n)
            out["rows_total"] += n
            iso = _norm_date(raw, cand["fmt"])
            if not iso:
                out["unverifiable"].append({"date": str(raw), "rows": n,
                                            "why": "日期无法解析成 8 位"})
                continue
            # ★★2026-10-04 修（**静默删 0 行**的严重缺陷）：日历比对必须用归一的 `iso`（YYYYMMDD），
            #   但 **DELETE 必须用库里的原始值 `raw`** —— 两者**不是同一个字符串**：
            #     `index_valuation_daily.date` 实测存 **`'2026-01-17'`（10 位带横线）**，
            #     而归一后的 `'20260117'` 在那一列里 **匹配 0 行**（实测 `date='20260117'` → 0 行、
            #     `date='2026-01-17'` → 63 行）。
            #   旧实现用 `iso` 拼 DELETE ⇒ `cur.rowcount=0`，但**打印仍说"删 315 行"**
            #   （因为 315 是从 confirmed 行数算的）⇒ 一次"看起来成功、实际什么都没删"的假成功。
            #   `consensus_snap.snap_date` 恰好就是紧凑 `'20261004'` 所以它没暴露这个 bug。
            #   ⇒ 修法：把 `raw` 一起带进 confirmed，删除只用 raw；并加"删除前匹配数"闸门。
            _item = {"date": iso, "raw": raw, "rows": n}
            flag = cal["days"].get(iso)
            if flag == 1:
                out["kept_trading"].append({"date": iso, "rows": n})
            elif flag == 0:
                out["confirmed"].append({**_item,
                                         "why": "① sector.db 日历内 is_trading_day=0"})
            elif iso <= cal["max"]:
                out["confirmed"].append(
                    {**_item,
                     "why": "① 日历窗口内(%s<=max %s)却无此行 ⇒ 非交易日" % (iso, cal["max"])})
            else:
                off = cal["official"].get(iso)
                if off == 0:
                    out["confirmed"].append(
                        {**_item,
                         "why": "① 未覆盖(%s>max %s)；② adata 官方排定 trade_status=0 ⇒ 非交易日"
                                % (iso, cal["max"])})
                elif off == 1:
                    out["kept_trading"].append({"date": iso, "rows": n,
                                                "why": "② adata 官方排定 trade_status=1"})
                elif (datetime.strptime(iso, "%Y%m%d")
                        - datetime.strptime(cal["max"], "%Y%m%d")).days <= grace_days:
                    out["confirmed"].append(
                        {**_item,
                         "why": "① 未覆盖且 ② 不可达；但落在 max(%s)+%d 天宽限窗口内 ⇒ 非交易日"
                                % (cal["max"], grace_days)})
                else:
                    _u = {**_item,
                          "why": "① 未覆盖、② 未判、超出 %d 天宽限窗口 ⇒ 默认保留" % grace_days}
                    (out["confirmed"] if delete_unverifiable else out["unverifiable"]).append(_u)
        out["rows_would_delete"] = sum(x["rows"] for x in out["confirmed"])
        return out
    finally:
        con.close()


def _print_probe(o: dict) -> None:
    print("\n== [%s] %s::%s" % (o["name"], o["db"], o["table"]))
    if o.get("note"):
        print("   " + o["note"])
        return
    print("   库内合计 %d 行" % o["rows_total"])
    print("   [确认非交易日] 将删 %d 行：" % o["rows_would_delete"])
    for x in o["confirmed"]:
        print("        %s  %6d 行   （%s）" % (x["date"], x["rows"], x["why"]))
    if not o["confirmed"]:
        print("        （无）")
    print("   [真交易日] 保留 %d 行 / %d 个日期"
          % (sum(x["rows"] for x in o["kept_trading"]), len(o["kept_trading"])))
    if o["unverifiable"]:
        print("   [无法判定] 保留 %d 行：" % sum(x["rows"] for x in o["unverifiable"]))
        for x in o["unverifiable"]:
            print("        %s  %6d 行   （%s）" % (x["date"], x["rows"], x["why"]))


def _backup(db_path: Path, backup_dir: Path) -> Path:
    """整库备份（含 -wal/-shm 若存在）；返回备份文件路径。"""
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst = backup_dir / db_path.name
    shutil.copy2(str(db_path), str(dst))
    for suffix in ("-wal", "-shm"):
        side = db_path.parent / (db_path.name + suffix)
        if side.exists():
            shutil.copy2(str(side), str(backup_dir / side.name))
    return dst


def main() -> int:
    ap = argparse.ArgumentParser(description="清理落在非交易日的快照分区（默认 dry-run，不写库）")
    ap.add_argument("--dry-run", action="store_true", default=True,
                    help="只报告将删什么（默认行为，不写库）")
    ap.add_argument("--apply", action="store_true",
                    help="真正删除（先备份整库到 data/cache/_cleanup_nontrading_backup_<ts>/）")
    ap.add_argument("--tables", default="", help="逗号分隔的逻辑名过滤，如 index_valuation")
    ap.add_argument("--backup-dir", default="", help="备份根目录（默认 data/cache）")
    ap.add_argument("--delete-unverifiable", action="store_true",
                    help="危险：连'两级日历都判不了、超出宽限窗口'的日期也删（默认保留）")
    ap.add_argument("--future-grace-days", type=int, default=14,
                    help="① 未覆盖且 ② 不可达时，max(①) 之后多少自然天内仍判为非交易日（默认 14）")
    args = ap.parse_args()

    wanted = {s.strip() for s in args.tables.split(",") if s.strip()}
    targets = [{"name": n, "db": db, "table": t, "date_col": c, "fmt": f}
               for n, db, t, c, f in TARGETS if (not wanted or n in wanted)]
    if not targets:
        print("[失败] --tables=%r 没有匹配的目标（可选：%s）"
              % (args.tables, ", ".join(t[0] for t in TARGETS)))
        return 2

    print("[日历] %s::%s（权威交易日历，只读）" % (CAL_DB, CAL_TABLE))
    try:
        cal = _load_calendar()
    except Exception as e:                                                      # noqa: BLE001
        print("[失败] 交易日历不可用：%s: %s" % (type(e).__name__, e))
        print("       → 拒绝执行（没有权威日历就不知道哪些日期是非交易日，宁可不删）")
        return 1
    print("[日历] ① 实测 %d 天 / max=%s / 交易日 %d 天"
          % (len(cal["days"]), cal["max"],
             sum(1 for v in cal["days"].values() if v == 1)))
    cal["official"] = _load_official_calendar()
    if cal["official"]:
        print("[日历] ② adata 官方排定表 %d 天 / max=%s / 交易日 %d 天"
              % (len(cal["official"]), max(cal["official"]),
                 sum(1 for v in cal["official"].values() if v == 1)))

    probes = [_probe(t, cal, args.delete_unverifiable, args.future_grace_days) for t in targets]
    for o in probes:
        _print_probe(o)
    total = sum(o["rows_would_delete"] for o in probes)

    print("\n[汇总] 将删除 %d 行（%d 张表）；%s"
          % (total, len(probes), "--apply 已给出 → 执行" if args.apply else "dry-run，未写任何库"))

    if not args.apply:
        print("[提示] 以上为 --dry-run 结果。真正清理请加 --apply（会先备份整库）。")
        return 0

    if total == 0:
        print("[apply] 无确认非交易日行 → 无需删除，正常退出")
        return 0

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_root = Path(args.backup_dir) if args.backup_dir else DEFAULT_BACKUP_ROOT
    backup_dir = backup_root / ("_cleanup_nontrading_backup_" + ts)
    manifest = {"created_at": datetime.now().isoformat(timespec="seconds"),
                "calendar": {"db": str(CAL_DB), "max": cal["max"], "days": len(cal["days"])},
                "delete_unverifiable": bool(args.delete_unverifiable), "tables": []}

    for o in probes:
        if o["rows_would_delete"] == 0:
            continue
        db_path = Path(o["db"])
        b = _backup(db_path, backup_dir)
        print("[备份] %s → %s" % (db_path, b))
        dates = [x["date"] for x in o["confirmed"]]
        # ★用**库内原始值**删（`raw`），不是归一值；归一值只用于日历比对（见 _probe 里的长注释）。
        raws = [x.get("raw", x["date"]) for x in o["confirmed"]]
        con = sqlite3.connect(str(db_path), timeout=120)
        try:
            con.execute("PRAGMA busy_timeout=120000")
            ph = ",".join("?" * len(raws))
            # ★★删除前闸门（本次实测踩到"删 0 行却报删 N 行"后加的）：
            #   先按同样的 WHERE 数一遍**将实际命中**的行数；若与探测期算出的 rows_would_delete
            #   不一致 ⇒ **中止该表**（宁可不清，也不能"报了数字其实一行没删"或"删多了"）。
            will = con.execute('SELECT COUNT(*) FROM "%s" WHERE "%s" IN (%s)'
                               % (o["table"], o["date_col"], ph), raws).fetchone()[0]
            if int(will) != int(o["rows_would_delete"]):
                con.rollback()
                print("[中止] %s：删前匹配数 %d ≠ 探测期预期 %d（日期写法可能不匹配）→ 本表不删"
                      % (o["name"], will, o["rows_would_delete"]))
                manifest["tables"].append({"name": o["name"], "db": str(db_path), "table": o["table"],
                                           "backup": str(b), "dates": raws, "deleted": 0,
                                           "rows_left": None, "aborted": True,
                                           "reason": "删前匹配数 %d ≠ 预期 %d" % (will, o["rows_would_delete"])})
                continue
            cur = con.execute('DELETE FROM "%s" WHERE "%s" IN (%s)'
                              % (o["table"], o["date_col"], ph), raws)
            deleted = cur.rowcount
            con.commit()
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError:
                pass
            left = con.execute('SELECT COUNT(*) FROM "%s"' % o["table"]).fetchone()[0]
        finally:
            con.close()
        print("[删除] %s：删 %d 行（原始日期值 %s）→ 表内余 %d 行" % (o["name"], deleted, raws, left))
        manifest["tables"].append({"name": o["name"], "db": str(db_path), "table": o["table"],
                                   "backup": str(b), "dates": raws, "deleted": int(deleted),
                                   "rows_left": int(left)})

    mf = backup_dir / "_manifest.json"
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[清单] %s（含备份路径 / 删除日期 / 行数，可据此恢复）" % mf)
    print("[完成] 清理结束。建议复跑 `--dry-run` 确认已无非交易日分区。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
