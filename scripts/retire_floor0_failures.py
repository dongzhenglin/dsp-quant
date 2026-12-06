# -*- coding: utf-8 -*-
"""scripts/retire_floor0_failures.py — 因子池「门槛口径变更导致历史 ✅ 失效」的批量退役/回滚维护脚本

★为什么放在 `scripts/` 而不是 `factors/pool/`
  `factors/pool/`（registry.py / lifecycle.py）是**运行时**层：被 `deck/live_api.py`、
  `dev_auto.py`、`factors/factory/pipeline.py` 直接 import，其中的状态迁移由**自动评估**
  按 `params.yaml::factor_pool` 阈值触发。本脚本是**一次性人工裁决**（口径变更后按名单处置），
  与 `scripts/register_alpha191.py`（同为一-shot 池管理 CLI）同类 ⇒ 放 `scripts/`，
  避免让"自动生命周期"看起来会自己把因子退役。

★设计要点（为什么这么写）
  1. **id 不硬编码**：目标 id 必须由 `--ids` 传入。本脚本对"哪些因子该退役"零知识，
     门槛口径与证据全部来自外部（`--evidence` JSON + `--date`）。
  2. **默认 dry-run**：不写任何东西，只打印计划 + 全表指纹。**任何写入都要求显式 `--apply`**
     （`--revert` 亦然）。理由：SQLite 写入没有事务回滚之外的第二道保险，dry-run 与 apply
     之间多一次人工确认，成本远低于误改一池因子。
  3. **前缀追加式改 note**：新说明 **prepend** 在原 note 之前，原文**逐字保留在后**（不覆盖、
     不截断）。`note` 是本仓"为什么这么判"的唯一就地凭证，覆盖它等于毁证。
  4. **幂等**：note 里带哨兵 `[floor0退役 <日期>]`。已带哨兵 ⇒ 该行跳过（重复跑结果一致，
     不会重复追加、不会把 note 越写越长）。
  5. **只写 status + note 两列**：`locked` **一律不动**（既不锁也不解锁）；`score` /
     `last_eval_at` / `last_eval_detail` 保持原值 ⇒ 历史评估证据不丢。
  6. **可回滚**：apply 前把目标行的**全字段**快照写 `--backup`（默认
     `_tmp/retire6/backup/factors_rows_before.json`）；`--revert` 按主键整行还原。
     已存在的备份**默认不覆盖**（防止第二次跑把"改动后"当成"改动前"存下来把原件毁掉）。
  7. **自带"只有目标行变了"的证明**：对**全表**与**排除目标 id 后的子表**各算一个
     规范化 sha256（before/after），apply 后断言"排除目标 id 的指纹不变"。
  8. **安全闸**：目标行若 `locked=1` 或 `status='active'` ⇒ **拒绝执行**（除非显式
     `--force-locked` / `--force-active`）。这是把"处置前先查有没有被别处引用/保护"这条纪律
     写进代码，而不是靠人记得。

用法：
  $py = ".venv\\Scripts\\python.exe"
  # ① 计划（dry-run，默认；不写盘）
  & $py -B -X utf8 scripts\\retire_floor0_failures.py --ids 435,446,447,456,469,528 `
        --evidence _tmp\\retire6\\evidence.json --reason-report _tmp/next/POSTFIX_BASELINE.md
  # ② 落库（显式 --apply）
  & $py -B -X utf8 scripts\\retire_floor0_failures.py --ids 435,446,447,456,469,528 `
        --evidence _tmp\\retire6\\evidence.json --apply
  # ③ 回滚（同样要 --apply；从备份整行还原）
  & $py -B -X utf8 scripts\\retire_floor0_failures.py --revert `
        _tmp\\retire6\\backup\\factors_rows_before.json --apply
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.ro_connect import connect_ro                            # noqa: E402

DB_DEFAULT = BASE / "data" / "cache" / "factor_pool.db"
BACKUP_DEFAULT = BASE / "_tmp" / "retire6" / "backup" / "factors_rows_before.json"
SENTINEL = "[floor0退役"          # 幂等哨兵（前缀，日期在方括号内 ⇒ 用前缀匹配）
#: 只有这些列允许被本脚本写（其余列一律不动）
WRITABLE = ("status", "note")


# ---------------------------------------------------------------- 基础工具
def fingerprint(db: Path) -> dict:
    """库级指纹：sha256 + size + mtime + factors 行数（改动前后各取一次）。"""
    raw = db.read_bytes()
    st = db.stat()
    con = connect_ro(db, timeout=30)
    try:
        n = con.execute("SELECT COUNT(*) FROM factors").fetchone()[0]
        mx = con.execute("SELECT MAX(id) FROM factors").fetchone()[0]
        hist = dict(con.execute("SELECT status, COUNT(*) FROM factors GROUP BY status").fetchall())
        nlocked = con.execute("SELECT COUNT(*) FROM factors WHERE locked<>0").fetchone()[0]
    finally:
        con.close()
    return {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "rows": n, "max_id": mx, "by_status": hist, "n_locked": nlocked,
    }


def table_digest(db: Path, exclude_ids: set[int] | None = None) -> tuple[str, int]:
    """全表规范化摘要（按 id 排序的确定性 JSON 行）；可排除若干 id。

    返回 (sha256, 参与行数)。用途：证明"只有被排除的那几行变了"。
    """
    con = connect_ro(db, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM factors ORDER BY id")]
    finally:
        con.close()
    keep = [r for r in rows if not exclude_ids or r["id"] not in exclude_ids]
    h = hashlib.sha256()
    for r in keep:
        h.update(json.dumps(r, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":")).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest(), len(keep)


def fetch_rows(db: Path, ids: list[int]) -> dict[int, dict]:
    con = connect_ro(db, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        q = "SELECT * FROM factors WHERE id IN (%s) ORDER BY id" % ",".join("?" * len(ids))
        return {r["id"]: dict(r) for r in con.execute(q, ids)}
    finally:
        con.close()


# ---------------------------------------------------------------- 说明文本
def build_note(row: dict, ev: dict | None, date_str: str, floor_old_pp: str) -> str:
    """生成**前缀**说明（原文保留在后面）。内容要求（任务口径，逐项可查）：
    旧口径 ✅（锚定 …）/ floor0 下 ❌ 淘汰（实测最差年 2025 = …pp）/ 归档轮 … / 待两链门槛对齐后重跑
    """
    ev = ev or {}
    rounds = ev.get("rounds") or []
    themes = ev.get("themes") or []
    y2025 = ev.get("worst_year_2025_pp")
    wpp = ev.get("worst_year_pp")
    floor0_real = False
    parts = [f"{SENTINEL} {date_str}]",
             f"旧口径 ✅（锚定 worst_year_floor_pp≈{floor_old_pp}）",
             f"floor0 下 ❌ 淘汰（实测最差年 2025 = {_pp(y2025)}pp"]
    if wpp is not None and y2025 is not None and abs(wpp - y2025) > 1e-9:
        parts[-1] += f"；全期最差年 = {_pp(wpp)}pp"
    parts[-1] += "）"
    if rounds:
        r = "、".join(rounds[:6]) + ("…" if len(rounds) > 6 else "")
        t = ("；theme " + "/".join(themes)) if themes else ""
        parts.append(f"归档轮 {r}{t}")
    f0 = ev.get("_floor0_rounds") or []
    if f0:
        parts.append(f"其中 {'、'.join(f0)} 已为 floor=0 **实跑轮**（非重算）⇒ step5.worst_year_source=config")
    evfile = ev.get("_evidence_file")
    if evfile:
        rep = ev.get("_reason_report")
        parts.append(f"取证 {evfile}" + (f" + {rep} §4" if rep else ""))
    parts.append("待两链门槛对齐后重跑（validation/levistock_nine_step.py 仍用锚定口径，"
                 "工厂已改常量 0）")
    head = " ｜ ".join(parts)
    return head + " ｜ " + (row.get("note") or "")


def _pp(v) -> str:
    return "—" if v is None else f"{v:+.2f}"


# ---------------------------------------------------------------- 主流程
def plan_rows(rows: dict[int, dict], ev_all: dict, date_str: str, floor_old_pp: str,
              force_locked: bool, force_active: bool) -> tuple[list, list]:
    """产出 [(row, new_status, new_note, skip_reason)] 与拒绝项。"""
    todo, blocked = [], []
    for i in sorted(rows):
        row = rows[i]
        note = row.get("note") or ""
        if row.get("locked"):
            if not force_locked:
                blocked.append((row, "locked=1（人工锁定，拒绝自动改；如确需改加 --force-locked）"))
                continue
        if str(row.get("status")) == "active":
            if not force_active:
                blocked.append((row, "status=active（在役因子不得由维护脚本退役；如确需改加 --force-active）"))
                continue
        if SENTINEL in note:
            todo.append((row, str(row.get("status")), note, "已含哨兵 ⇒ 幂等跳过（不重复追加）"))
            continue
        ev = (ev_all.get("per_canonical") or {}).get(row.get("name")) or {}
        ev = dict(ev)
        ev["_evidence_file"] = ev_all.get("_evidence_file")
        ev["_reason_report"] = ev_all.get("_reason_report")
        # 「floor=0 实跑轮」= 归档自身 gate_set.worst_year_floor_pp == 0 的轮次（与"归档重算"区分开）
        ev["_floor0_rounds"] = [r.get("archive") for r in
                                ((ev_all.get("detail") or {}).get(row.get("name")) or [])
                                if r.get("gate_set_worst_year_floor_pp") == 0.0]
        todo.append((row, "retired", build_note(row, ev, date_str, floor_old_pp), None))
    return todo, blocked


def do_revert(backup: Path, db: Path, apply_: bool) -> int:
    data = json.loads(backup.read_text(encoding="utf-8"))
    before_rows = data.get("rows") or []
    if not before_rows:
        print(f"[FAIL] 备份里没有 rows：{backup}")
        return 2
    ids = [r["id"] for r in before_rows]
    cur = fetch_rows(db, ids)
    print(f"== 回滚计划（{'APPLY' if apply_ else 'DRY-RUN'}） ==")
    print(f"备份 {backup}（{backup.stat().st_size} B，{len(before_rows)} 行，"
          f"生成于 {data.get('captured_at')}）")
    fp_b = fingerprint(db)
    print(f"库指纹 before: sha256={fp_b['sha256'][:16]}… rows={fp_b['rows']} mtime={fp_b['mtime']}")
    cols = [c for c in (before_rows[0].keys())]
    n_diff = 0
    for r in before_rows:
        c = cur.get(r["id"])
        if not c:
            print(f"  id={r['id']} ★库中不存在（跳过）")
            continue
        diff = [k for k in cols if c.get(k) != r.get(k)]
        if diff:
            n_diff += 1
        print(f"  id={r['id']:<5} {r['name']:<14} 需还原字段={diff or '无（已一致）'}")
    if not apply_:
        print(f"\n[DRY-RUN] 待还原 {n_diff} 行；未写库。加 --apply 执行。")
        return 0
    con = sqlite3.connect(str(db), timeout=60)
    try:
        for r in before_rows:
            sets = ",".join(f"{k}=?" for k in cols)
            con.execute(f"UPDATE factors SET {sets} WHERE id=?", [r[k] for k in cols] + [r["id"]])
        con.commit()
    finally:
        con.close()
    fp_a = fingerprint(db)
    ex = set(ids)
    d_all_a, n_all_a = table_digest(db)
    d_ex_a, n_ex_a = table_digest(db, ex)
    print(f"库指纹 after : sha256={fp_a['sha256'][:16]}… rows={fp_a['rows']} mtime={fp_a['mtime']}")
    print(f"[OK] 已还原 {len(before_rows)} 行（整行全字段）；"
          f"排除目标 id 的子表指纹={d_ex_a[:16]}…（{n_ex_a} 行）")
    (Path(backup).parent / "revert_report.json").write_text(json.dumps(
        {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "backup": str(backup),
         "reverted_ids": ids, "fingerprint_before": fp_b, "fingerprint_after": fp_a,
         "table_digest_after": d_all_a, "table_digest_excl_after": d_ex_a},
        ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="因子池维护：按 id 名单把『门槛口径变更后历史 ✅ 失效』的因子退役（默认 dry-run）")
    ap.add_argument("--ids", help="目标 id 列表（逗号/空格分隔）——**必填且不硬编码在脚本里**")
    ap.add_argument("--evidence", default=str(BASE / "_tmp" / "retire6" / "evidence.json"),
                    help="取证 JSON（每 id 的 2025/最差年/归档轮）；缺文件则 note 里数字写「—」")
    ap.add_argument("--db", default=str(DB_DEFAULT), help="目标库（默认 data/cache/factor_pool.db）")
    ap.add_argument("--backup", default=str(BACKUP_DEFAULT), help="apply 前的全字段快照路径")
    ap.add_argument("--overwrite-backup", action="store_true",
                    help="备份已存在时覆盖（默认拒绝覆盖，防止把『改动后』存成『改动前』）")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"),
                    help="写进 note 的日期（默认今天）")
    ap.add_argument("--floor-old-pp", default="-10.28",
                    help="旧口径锚定下限（pp），用于 note 的『旧口径』标注")
    ap.add_argument("--reason-report", default="_tmp/next/POSTFIX_BASELINE.md",
                    help="附加到 note 的依据文件路径（字符串，原样写入）")
    ap.add_argument("--apply", action="store_true", help="★真正写库；缺省 = dry-run")
    ap.add_argument("--revert", metavar="BACKUP_JSON",
                    help="从备份 JSON 整行还原（同样需要 --apply 才写库）")
    ap.add_argument("--force-locked", action="store_true", help="允许改 locked=1 的行（默认拒绝）")
    ap.add_argument("--force-active", action="store_true", help="允许退役 status=active 的行（默认拒绝）")
    ap.add_argument("--report", default=str(BASE / "_tmp" / "retire6" / "apply_report.json"),
                    help="写出本次动作报告 JSON（dry-run 也写，便于留证）")
    a = ap.parse_args()

    db = Path(a.db)
    if a.revert:
        return do_revert(Path(a.revert), db, a.apply)

    if not a.ids:
        ap.error("必须给 --ids（例：--ids 435,446,447,456,469,528）；本脚本不内置任何 id")
    ids = sorted({int(x) for x in str(a.ids).replace(";", ",").replace(" ", ",").split(",") if x.strip()})

    ev_all = {}
    ev_p = Path(a.evidence)
    if ev_p.exists():
        ev_all = json.loads(ev_p.read_text(encoding="utf-8"))
        try:                                   # 尽量写成仓库相对路径（绝对路径原样保留）
            rel = ev_p.resolve().relative_to(BASE)
        except ValueError:
            rel = ev_p
        ev_all["_evidence_file"] = str(rel).replace("\\", "/")
    else:
        print(f"[WARN] 取证文件不存在：{a.evidence} ⇒ note 里的实测数字会写成「—」（不编造）")

    rows = fetch_rows(db, ids)
    missing = [i for i in ids if i not in rows]
    if missing:
        print(f"[FAIL] 这些 id 在 {db.name}::factors 中不存在：{missing} ⇒ 中止（不猜、不跳过）")
        return 2

    print(f"== 因子池退役计划（{'APPLY' if a.apply else 'DRY-RUN'}） ==")
    print(f"库   : {db}")
    print(f"目标 : {len(ids)} 个 id = {ids}")
    print(f"日期 : {a.date} ｜ 旧口径锚定 {a.floor_old_pp}pp ｜ 依据 {a.reason_report}")
    fp_b = fingerprint(db)
    d_all_b, n_all_b = table_digest(db)
    d_ex_b, n_ex_b = table_digest(db, set(ids))
    print(f"指纹 before : sha256={fp_b['sha256']} size={fp_b['size']} mtime={fp_b['mtime']} "
          f"rows={fp_b['rows']} locked={fp_b['n_locked']}")
    print(f"状态分布    : {fp_b['by_status']}")
    print(f"全表摘要    : {d_all_b[:16]}…（{n_all_b} 行）｜ 排除目标 id 子表摘要 "
          f"{d_ex_b[:16]}…（{n_ex_b} 行）\n")

    ev_all["_reason_report"] = a.reason_report
    todo, blocked = plan_rows(rows, ev_all, a.date, a.floor_old_pp,
                              a.force_locked, a.force_active)
    for row, reason in blocked:
        print(f"  [拒绝] id={row['id']:<5} {row['name']:<14} {reason}")
    if blocked and a.apply:
        print(f"\n[FAIL] 有 {len(blocked)} 行被安全闸拒绝 ⇒ 整批中止（不做部分写入）。")
        return 3

    n_change = 0
    for row, new_status, new_note, skip in todo:
        i = row["id"]
        if skip:
            print(f"  [跳过] id={i:<5} {row['name']:<14} status={row['status']} ⇒ {skip}")
            continue
        n_change += 1
        head = new_note.split(" ｜ " + (row.get("note") or ""))[0]
        print(f"  id={i:<5} {row['name']:<14}")
        print(f"    status : {row['status']!r}  →  {new_status!r}")
        print(f"    note   : 原 {len(row.get('note') or '')} 字 → 新 {len(new_note)} 字（前缀追加）")
        print(f"             新前缀 = {head}")
        print(f"    locked : {row.get('locked')} （保持不变）")

    if not a.apply:
        print(f"\n[DRY-RUN] 计划改动 {n_change} 行；**未写库**。确认无误后加 --apply。")
        _write_report(a, db, ids, fp_b, None, d_all_b, d_ex_b, n_change, todo, blocked,
                      applied=False, backup=None)
        return 0
    if not n_change:
        # 幂等早退：没有任何行需要改 ⇒ 不碰备份、不写库（否则会在第二次跑时误报备份冲突）
        print(f"\n[OK] 无待改行（全部幂等跳过）：受影响行数 = 0；未写库。")
        _write_report(a, db, ids, fp_b, fp_b, d_all_b, d_ex_b, 0, todo, blocked,
                      applied=False, backup=None, digest_all_after=d_all_b,
                      digest_excl_after=d_ex_b, ok_excl=True)
        return 0

    # ---- 备份（默认不覆盖）----
    bp = Path(a.backup)
    if bp.exists() and not a.overwrite_backup:
        old = json.loads(bp.read_text(encoding="utf-8"))
        same = {r["id"]: r for r in (old.get("rows") or [])} == rows
        if same:
            print(f"\n[INFO] 备份已存在且与当前库状态一致，沿用：{bp}")
        else:
            print(f"\n[FAIL] 备份已存在且与当前库状态**不一致**：{bp}")
            print("       拒绝覆盖（否则会把『改动后』存成『改动前』，回滚即失效）。")
            print("       确认要重写请显式加 --overwrite-backup。")
            return 4
    else:
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(json.dumps({
            "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "db": str(db), "ids": ids, "purpose": "retire_floor0_failures --apply 前的全字段快照",
            "fingerprint_before": fp_b, "rows": [rows[i] for i in ids],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n[备份] {bp}（{bp.stat().st_size} B，{len(ids)} 行全字段）")

    # ---- 写库 ----
    con = sqlite3.connect(str(db), timeout=60)
    n_written = 0
    try:
        for row, new_status, new_note, skip in todo:
            if skip:
                continue
            cur = con.execute("UPDATE factors SET status=?, note=? WHERE id=? AND locked=?",
                              (new_status, new_note, row["id"], row.get("locked") or 0))
            n_written += cur.rowcount
        con.commit()
    finally:
        con.close()

    fp_a = fingerprint(db)
    d_all_a, n_all_a = table_digest(db)
    d_ex_a, n_ex_a = table_digest(db, set(ids))
    print(f"\n[写入] 受影响行数 = {n_written}")
    print(f"指纹 after  : sha256={fp_a['sha256']} size={fp_a['size']} mtime={fp_a['mtime']} "
          f"rows={fp_a['rows']} locked={fp_a['n_locked']}")
    print(f"状态分布    : {fp_a['by_status']}")
    print(f"全表摘要    : {d_all_b[:16]}… → {d_all_a[:16]}…（{'已变' if d_all_a != d_all_b else '未变'}）")
    ok_excl = (d_ex_a == d_ex_b)
    print(f"排除目标子表: {d_ex_b[:16]}… → {d_ex_a[:16]}…（{n_ex_a} 行）"
          f" ⇒ {'✅ 未变：只有这 {} 行发生变化'.format(len(ids)) if ok_excl else '★异常：目标行之外也有变化！'}")
    if fp_a["n_locked"] != fp_b["n_locked"]:
        print(f"★警告：locked 计数变化 {fp_b['n_locked']}→{fp_a['n_locked']}（不应发生）")
    _write_report(a, db, ids, fp_b, fp_a, d_all_b, d_ex_b, n_written, todo, blocked,
                  applied=True, backup=str(bp), digest_all_after=d_all_a,
                  digest_excl_after=d_ex_a, ok_excl=ok_excl)
    return 0 if ok_excl and n_written == n_change else 5


def _write_report(a, db, ids, fp_b, fp_a, d_all_b, d_ex_b, n_change, todo, blocked,
                  applied, backup, digest_all_after=None, digest_excl_after=None,
                  ok_excl=None) -> None:
    rp = Path(a.report)
    rows_out = []
    for row, new_status, new_note, skip in todo:
        rows_out.append({"id": row["id"], "name": row["name"],
                         "status_before": row["status"],
                         "status_after": (row["status"] if skip else new_status),
                         "note_len_before": len(row.get("note") or ""),
                         "note_len_after": (len(row.get("note") or "") if skip else len(new_note)),
                         "locked": row.get("locked"), "skipped_reason": skip})
    payload = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "script": "scripts/retire_floor0_failures.py", "db": str(db), "ids": ids,
        "applied": bool(applied), "backup": backup,
        "evidence": a.evidence, "reason_report": a.reason_report,
        "floor_old_pp": a.floor_old_pp, "date": a.date,
        "n_changed": n_change, "blocked": [{"id": r["id"], "name": r["name"], "why": w}
                                           for r, w in blocked],
        "fingerprint_before": fp_b, "fingerprint_after": fp_a,
        "table_digest_before": d_all_b,
        "table_digest_after": digest_all_after,
        "table_digest_excl_before": d_ex_b,
        "table_digest_excl_after": digest_excl_after,
        "only_targets_changed": ok_excl,
        "rows": rows_out,
    }
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[报告] {rp}")


if __name__ == "__main__":
    raise SystemExit(main())
