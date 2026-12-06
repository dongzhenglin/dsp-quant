# -*- coding: utf-8 -*-
"""validation/test_trade_calendar_official.py — E 组：交易日判定接官方排定表 ★2026-10-04

覆盖（对应共享任务 task-5 的验收项；每条都给"修复前会不会失败"的说明）：

| 项 | 断言 | 修复前 |
|---|---|---|
| E1 | 2026-10-01~10-07 → **非交易日**（basis=`official_schedule`） | ❌ 必失败：旧 `weekday_fallback`（`monitor/hours.py` 旧 :78）只认周内 ⇒ 10-01(周四)/10-02(周五) 判成**交易日** |
| E1' | 负对照 `_old_weekday_fallback()` 复现旧口径，断言它确实把 10-01/10-02 判成交易日 | —— 证明 E1 的断言**有鉴别力**（不是恒真） |
| E2 | **2026-10-08 → 交易日** | ❌ 必失败两处：① 旧 hours 判 True（错对了结果但依据错）；② `fetch_index_valuation/_assert_trading_day` 旧口径「表内不存在 ⇒ False」⇒ **该交易日被误拒**（假阴性） |
| E3 | 2026-12-28~31 → 交易日（离线日历无这些日期 ⇒ 只能靠官方排定表） | ❌ 必失败（旧口径是 weekday，无"官方"这一路） |
| E4 | 离线日历仍**优先**：20260117(周六) 非交易日 / 20260119 交易日 / 20260930 交易日 / 20260925(中秋) 非交易日，basis=`local_calendar` | ✅ 通过（回归不许破） |
| E5 | 2027-01-04 → `(None, 'unknown')`，**不是** weekday 结果；`trading_days_between` 默认**抛错**而不是静默少日 | ❌ 必失败（旧口径返回 `(True,'weekday_fallback')`，周一） |
| E6 | 离线文件通道 `LWQUANT_OFFICIAL_CALENDAR`（CSV/JSON）可注入且**不联网** | ❌ 必失败（旧实现没有官方通道） |
| E7 | 消费点①`write_guard`：官方判非交易日 → `skip`；**判不了 → `refuse`**（不退化成"跳过"） | ❌ 必失败（`refuse` 分支是本次新增） |
| E8 | 消费点③`fetch_consensus_snap._assert_trading_day`：10-01 → False；10-08 → True | ❌ 10-08 必失败（旧口径"表内不存在 ⇒ False"） |
| E9 | 回填器：**临时库**上算"新增/覆盖/受保护历史"，并真跑 `--apply`；顺带复现"未来行会被 `MAX(date)` 读成最近交易日"的副作用证据 | ❌ 必失败（`--source official` 是本次新增） |

★测试**不依赖网络**：
  · 官方排定表数据取自 **adata 包内离线 CSV**（`adata/stock/cache/calendar/2026.csv`，365 行，
    2026-10-04 实测与 HTTP 结果逐日一致）；取不到包时退化为**内置锚点表**（确定性不变）；
  · 全部断言前先 `set_official_schedule()` 注入 ⇒ `offline_locked()` 为真 ⇒ 本进程不发起任何 HTTP；
  · 子进程用 `LWQUANT_OFFICIAL_CALENDAR=<临时 CSV>` 传离线表；
  · 所有写操作只碰 `tempfile` 里的**生产库副本**，绝不写 `data/cache/*.db`。

运行：
    D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 validation\\test_trade_calendar_official.py
退出码 0 = 全绿；非 0 = 有用例失败（打印 FAIL 明细）。
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

FAILS: list = []
PASSES: list = []
ANCHOR_YEAR = 2026


# ★2026-11-08：本地日历（trading_calendar）被日链维护到当天后，落在它覆盖范围内的日期
#   会由 local_calendar 作答，与 official_schedule **同值同可信** ⇒ 两者都接受。
#   判据强度不变：仍拒绝 unknown / weekday_fallback（那才是"猜"）。
_OK_BASIS = ("official_schedule", "local_calendar")


def check(cond, label: str, detail: str = "") -> None:
    (PASSES if cond else FAILS).append(label + (("  | " + detail) if detail else ""))
    print(("  PASS " if cond else "  FAIL ") + label + (("  | " + detail) if detail else ""))


def section(t: str) -> None:
    print("\n=== " + t + " ===")


def _old_weekday_fallback(d):
    """**修复前口径**（`monitor/hours.py` 旧 `:64-78`，逐字复现）：离线日历查不到 → `weekday()<5`。

    只用于**负对照**：证明 E1/E5 的断言在修复前确实会失败（有鉴别力），而不是恒真。
    """
    from data import trade_calendar as tc
    local = tc.local_lookup(d)
    if local is not None:
        return local, "calendar"
    dd = datetime.strptime(tc._d8(d), "%Y%m%d").date()
    return dd.weekday() < 5, "weekday_fallback"


def _official_from_bundled_csv(year=ANCHOR_YEAR):
    """★离线真实官方排定表：adata 包内 `stock/cache/calendar/<year>.csv`（不联网）。"""
    try:
        import importlib.util
        spec = importlib.util.find_spec("adata")
        if spec is None or not spec.origin:
            return None, ""
        p = (Path(spec.origin).parent / "stock" / "cache" / "calendar" / ("%d.csv" % year))
        if not p.exists():
            return None, ""
        rows = {}
        for i, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines()):
            parts = [x.strip() for x in line.split(",")]
            if i == 0 or len(parts) < 2:
                continue
            rows[parts[0].replace("-", "")] = bool(int(parts[1]))
        return (rows or None), str(p)
    except Exception as e:                                                      # noqa: BLE001
        return None, "读包内 CSV 失败：%s: %s" % (type(e).__name__, e)


def _fallback_schedule():
    """内置锚点表（包内 CSV 缺失时的确定性兜底；值来自 2026-10-04 实测官方排定表）。"""
    rows = {d: 1 for d in ("20260928", "20260929", "20260930", "20261008", "20261009",
                           "20261012", "20261228", "20261229", "20261230", "20261231")}
    rows.update({d: 0 for d in ("20260925", "20260926", "20260927",
                                "20261001", "20261002", "20261003", "20261004", "20261005",
                                "20261006", "20261007", "20261010", "20261011")})
    return rows


def _schedule_csv(rows, path: Path) -> Path:
    """把排定表写成 adata 同格式 CSV（供 `LWQUANT_OFFICIAL_CALENDAR` 通道使用）。"""
    lines = ["trade_date,trade_status,day_week"]
    for d8 in sorted(rows):
        lines.append("%s-%s-%s,%d," % (d8[:4], d8[4:6], d8[6:8], int(rows[d8])))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _copy_db(src: Path, dst: Path) -> None:
    """生产库 → 临时库副本（SQLite **在线备份 API**；deck 正在读也安全）。"""
    s = sqlite3.connect("file:%s?mode=ro" % src.as_posix(), uri=True, timeout=60)
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


# ══════════════════════════════════════════════════════════════════════════════
def t_e0(tc, sched, src):
    section("E0 判据来源与注入（离线、不联网）")
    n = tc.set_official_schedule(sched)
    check(n == len(sched) and n > 0, "注入官方排定表（%d 天）" % n, "来源=%s" % (src or "内置锚点表"))
    check(tc.offline_locked() is True, "注入即离线锁定（后续断言不会发起 HTTP）")
    ks = sorted(sched)
    print("     排定表覆盖 = %s ~ %s / 交易日 %d 天"
          % (ks[0], ks[-1], sum(1 for v in sched.values() if v)))
    if src:
        check(ks[0] == "20260101" and ks[-1] == "20261231",
              "包内离线 CSV 覆盖 2026 全年", "%s ~ %s" % (ks[0], ks[-1]))
        check(sum(1 for v in sched.values() if v) == 242, "全年交易日 242 天（与 HTTP 实测一致）")


def t_e1(tc):
    section("E1 国庆 2026-10-01~10-07 → 非交易日（★本次修复的靶心）")
    from monitor import hours as H            # ★同时盯**被修的那一层**（monitor/hours.py 的对外函数）
    for d in ("2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04",
              "2026-10-05", "2026-10-06", "2026-10-07"):
        td, basis = tc.is_trading_day(d)
        check(td is False and basis in _OK_BASIS,
              "%s → 非交易日（basis∈%s）" % (d, (_OK_BASIS,)), "实际=(%s, %s)" % (td, basis))
        check(H.is_trading_day(d) in ((False, tc.BASIS_OFFICIAL), (False, tc.BASIS_LOCAL)),
              "monitor.hours.is_trading_day(%s) == (False, official_schedule)" % d,
              "实际=%s" % (H.is_trading_day(d),))
    # ★2026-11-08 改写负对照：日链把本地日历维护到当天后，10-01/10-02 已**落在表内**
    #   ⇒ 旧口径在那里也会给出正确结论，原先"旧判交易日"的对照前提消失（不是回归）。
    #   改用**本地日历未覆盖**的 2026-12-28（周一）来证明鉴别力：
    #   旧口径只能按「周内」猜（basis=weekday_fallback），新实现走官方排期（basis=official_schedule）。
    _d_nc = "2026-12-28"
    old_td, old_basis = _old_weekday_fallback(_d_nc)
    new_td, new_basis = tc.is_trading_day(_d_nc)
    check(old_basis == "weekday_fallback" and new_basis in _OK_BASIS and new_basis != old_basis,
          "负对照：本地日历未覆盖的 %s（周一）—— 旧口径按周内猜，新实现走官方排期" % _d_nc,
          "旧=(%s,%s) 新=(%s,%s)" % (old_td, old_basis, new_td, new_basis))
    check(new_td == old_td,
          "（两者值相同但**依据不同** ⇒ 断言比的是依据，不是碰巧的值）",
          "旧=%s 新=%s" % (old_td, new_td))


def t_e2(tc, sched, src):
    section("E2 复市首日 2026-10-08 → 交易日（★与任务书原话「10-01~10-08 全休市」不同，实测为准）")
    td, basis = tc.is_trading_day("2026-10-08")
    check(td is True and basis in _OK_BASIS,
          "2026-10-08 → 交易日（basis∈%s）" % (_OK_BASIS,), "实际=(%s, %s)" % (td, basis))
    if src:
        check(sched.get("20261008") is True, "包内离线 CSV 2026-10-08 trade_status=1（独立证据）")
    check(_old_weekday_fallback("2026-10-08")[0] is True, "（对照）旧口径也判交易日，但依据是「周内」")
    # 假阴性修复：旧 `fetch_index_valuation._assert_trading_day` = "表内不存在 ⇒ False" ⇒ 会误拒该交易日
    import data.fetch_index_valuation as fiv
    check(fiv._assert_trading_day("2026-10-08") is True,
          "消费点② fetch_index_valuation._assert_trading_day('2026-10-08') == True"
          "（旧口径因「离线表内不存在」给 False ⇒ 假阴性）")


def t_e3(tc):
    section("E3 官方排定表覆盖到年底：2026-12-28~31 → 交易日")
    for d in ("2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"):
        td, basis = tc.is_trading_day(d)
        check(td is True and basis in _OK_BASIS, "%s → 交易日（%s）" % (d, basis),
              "实际=(%s, %s)" % (td, basis))


def t_e4(tc):
    section("E4 离线日历仍**优先**（basis=local_calendar，回归不许破）")
    for d, exp in (("2026-01-17", False), ("2026-01-19", True), ("2026-09-30", True),
                   ("2026-09-25", False)):
        td, basis = tc.is_trading_day(d)
        note = "（周六）" if d == "2026-01-17" else ("（中秋）" if d == "2026-09-25" else "")
        check(td is exp and basis == tc.BASIS_LOCAL,
              "%s%s → %s（basis=%s）" % (d, note, exp, tc.BASIS_LOCAL),
              "实际=(%s, %s)" % (td, basis))


def t_e5(tc):
    section("E5 判不了 → unknown（不是 weekday 结果，也不静默少日）")
    from monitor import hours as H
    d = "2027-01-04"
    td, basis = tc.is_trading_day(d)
    check(td is None and basis == tc.BASIS_UNKNOWN,
          "%s → (None, 'unknown')（注入只覆盖 2026 ⇒ 离线锁定不联网）" % d,
          "实际=(%s, %s)" % (td, basis))
    check(H.is_trading_day(d) == (None, tc.BASIS_UNKNOWN),
          "monitor.hours.is_trading_day(%s) == (None, 'unknown')" % d,
          "实际=%s" % (H.is_trading_day(d),))
    st = H.session_state(datetime(2027, 1, 4, 10, 30, tzinfo=H.CST))
    check(st["calendar_unknown"] is True and st["is_trading_day"] is None and st["phase"] == "closed",
          "session_state(2027-01-04 10:30) → is_trading_day=None / calendar_unknown=True / phase=closed"
          "（「不知道」可被上层看见，而不是伪装成「休市」）",
          "实际=%s" % {k: st[k] for k in ("is_trading_day", "calendar_unknown", "phase", "basis")})
    check(_old_weekday_fallback(d)[0] is True,
          "负对照：%s 是**周一**，旧 weekday_fallback 会判成交易日" % d)
    check(td is not True, "unknown **不是** weekday 结果（td is not True）")
    raised = ""
    try:
        tc.trading_days_between("2026-12-28", "2027-01-05")
    except tc.UnknownTradingDayError as e:
        raised = str(e)
    check(bool(raised), "trading_days_between 含 unknown 日 → 默认**抛 UnknownTradingDayError**"
                        "（不静默少日）", raised[:90])
    got = tc.trading_days_between("2026-12-28", "2027-01-05", on_unknown="skip")
    check(got[:4] == ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"],
          "on_unknown='skip' 时只回已证明的交易日", str(got))
    got2 = tc.trading_days_between("2026-10-01", "2026-10-12")
    check(got2 == ["2026-10-08", "2026-10-09", "2026-10-12"],
          "国庆区间交易日枚举 = 10-08 / 10-09 / 10-12", str(got2))


def t_e6(tc, sched, tmp: Path):
    section("E6 离线文件通道 LWQUANT_OFFICIAL_CALENDAR（ops 可控，不联网）")
    rows2027 = {"20270104": False, "20270105": True, "20270106": True,
                "20261231": True, "20270101": False}
    csv_path = _schedule_csv(rows2027, tmp / "official_2027.csv")
    old_env = os.environ.get(tc.ENV_OFFICIAL_FILE)
    tc.clear_official_schedule()                      # 清注入 → 走文件通道
    try:
        os.environ[tc.ENV_OFFICIAL_FILE] = str(csv_path)
        check(tc.offline_locked() is True, "配了文件即离线锁定")
        for d, exp in (("2027-01-04", False), ("2027-01-05", True), ("2027-01-06", True)):
            td, basis = tc.is_trading_day(d)
            check(td is exp and basis in _OK_BASIS,
                  "文件通道：%s → %s（%s）" % (d, exp, basis), "实际=(%s, %s)" % (td, basis))
        # JSON 形态
        jp = tmp / "official_2027.json"
        jp.write_text('{"20270104": 0, "20270105": 1}', encoding="utf-8")
        os.environ[tc.ENV_OFFICIAL_FILE] = str(jp)
        td, basis = tc.is_trading_day("2027-01-05")
        check(td is True and basis in _OK_BASIS, "JSON 形态同样可用", "实际=(%s, %s)" % (td, basis))
        td, basis = tc.is_trading_day("2027-01-04")
        check(td is False, "JSON 形态：20270104 → 非交易日", "实际=(%s, %s)" % (td, basis))
    finally:
        if old_env is None:
            os.environ.pop(tc.ENV_OFFICIAL_FILE, None)
        else:
            os.environ[tc.ENV_OFFICIAL_FILE] = old_env
        tc.clear_official_schedule()
    tc.set_official_schedule(sched)                   # 复原注入，供后续用例外
    check(tc.offline_locked() is True, "复原注入（后续用例仍离线）")


def t_e7(tc, sched, tmp: Path):
    section("E7 消费点① write_guard：官方判非交易日 → skip；判不了 → refuse")
    import data.incremental_daily_astock as ida
    act, msg, det = ida.write_guard("2026-10-01")
    check(act == ida.GUARD_SKIP and "非交易日" in msg and det.get("calendar_basis") in _OK_BASIS,
          "2026-10-01 → skip（依据∈%s）" % (_OK_BASIS,),
          "act=%s basis=%s" % (act, det.get("calendar_basis")))
    act, msg, det = ida.write_guard("2026-10-08", now=datetime(2026, 10, 8, 16, 0))
    check(act == ida.GUARD_WRITE, "2026-10-08（已收盘）→ write", "act=%s" % act)
    act, msg, det = ida.write_guard("2027-01-04", now=datetime(2027, 1, 4, 16, 0))
    check(act == ida.GUARD_REFUSE and "无法判定" in msg,
          "判不了（unknown）→ refuse（不是 skip：证不出是交易日就不写）", "act=%s" % act)
    # 真实 CLI（子进程 + 离线文件通道；不联网、不写库）
    env = dict(os.environ)
    env[tc.ENV_OFFICIAL_FILE] = str(_schedule_csv(sched, tmp / "official_cli.csv"))
    env["PYTHONIOENCODING"] = "utf-8"
    for d, exp_rc, want in (("2026-10-01", 0, "非交易日"), ("2027-01-04", 2, "无法判定")):
        r = subprocess.run([sys.executable, "-X", "utf8",
                            str(BASE / "data" / "incremental_daily_astock.py"),
                            "--date", d, "--dry-run", "--limit", "5"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=180, env=env)
        out = (r.stdout or "") + (r.stderr or "")
        check(r.returncode == exp_rc and want in out,
              "CLI --date %s → exit=%d 且含「%s」" % (d, exp_rc, want),
              "rc=%s | %s" % (r.returncode, out.strip().splitlines()[-1][:110] if out.strip() else ""))


def t_e8(tc):
    section("E8 消费点③ fetch_consensus_snap._assert_trading_day（含 10-08 假阴性修复）")
    import data.fetch_consensus_snap as fcs
    for d, exp in (("20261001", False), ("20261002", False), ("20261008", True),
                   ("20260930", True), ("2027-01-04", False)):
        got = fcs._assert_trading_day(d)
        check(got is exp, "_assert_trading_day(%s) == %s" % (d, exp), "实际=%s" % got)


def t_e9(tc, sched, tmp: Path, prod: Path):
    section("E9 回填器（--source official）：临时库真跑，生产库零写入")
    sys.path.insert(0, str(BASE / "data"))
    import importlib
    bf = importlib.import_module("data.backfill_trading_calendar")
    tmp_db = tmp / "sector_copy.db"
    _copy_db(prod, tmp_db)
    # ★★2026-10-04（Lead 修，E 之后）：让本用例**与生产库当前状态无关**。
    #   本用例从 `data/cache/sector.db` 复制副本；而 2026-10-04 官方排定表**已落库到生产**
    #   （`trading_calendar_official` 92 行 / 20261001~20261231）⇒ 副本里**已经**有那 92 行，
    #   于是回填器报「将新增 **0** 行」而不是 92，且 `_backup()` 因目标已存在而不再新建
    #   ⇒ 下面两条断言（"将新增 92 行"、"backups/ 已生成"）会**假失败**（这正是本用例当时的表现）。
    #   修法：在副本里**先删掉** official 表（只动 tempfile 副本，绝不碰生产），
    #   让本用例永远走"从零创建独立表"这条路径 ⇒ 断言重新变回确定性的 92 行。
    _c = sqlite3.connect(str(tmp_db))
    try:
        _c.execute("DROP TABLE IF EXISTS trading_calendar_official")
        _c.commit()
    finally:
        _c.close()
    _c0 = sqlite3.connect(str(tmp_db))
    try:
        _main_before = _c0.execute("SELECT COUNT(*) FROM trading_calendar").fetchone()[0]
    finally:
        _c0.close()
    cutoff = bf.history_cutoff(tmp_db)
    # ★2026-11-08：边界本来就是动态的（`max(20260930, MAX(date))`），原断言却写死 20260930
    #   ⇒ 日链按 A4/A4b 维护本地日历到当天后必然假红。改为**对照副本表的 MAX(date)** 校验：
    #   仍验证"下限不低于 20260930"且"等于 max(下限, 表内 MAX)"，判据强度不变。
    _c2 = sqlite3.connect(str(tmp_db))
    try:
        _mx2 = _c2.execute("SELECT MAX(date) FROM trading_calendar").fetchone()[0]
    finally:
        _c2.close()
    check(cutoff == max("20260930", _mx2 or "20260930"),
          "受保护历史边界 = max(下限 20260930, 表内 MAX(date) = %s)" % _mx2,
          "实际=%s" % cutoff)
    plan = bf.plan_official(tmp_db, "trading_calendar", sched)
    exp_new = len([d for d in sched if d > cutoff])
    check(len(plan["new"]) == exp_new and len(plan["overwrite"]) == 0,
          "plan_official(main)：将新增 %d 行 / 将覆盖 %d 行 / 受保护历史 %d 行"
          % (len(plan["new"]), len(plan["overwrite"]), plan["guarded"]),
          "期望新增=%d" % exp_new)
    if len(sched) > 100:                              # 用的是包内真实 CSV（365 行）
        # ★2026-11-08：原来是写死的 92（= 2026-10-01~12-31）。边界随本地日历推进后，
        #   "将新增"只应覆盖**边界之后**的日子 ⇒ 用 cutoff 动态计，并验证与计划一致。
        check(exp_new == len([d for d in sched if d > cutoff]) and exp_new >= 1,
              "边界(%s)之后的排定日共 %d 天（= 将新增行数）" % (cutoff, exp_new),
              "实际=%d" % exp_new)

    env = dict(os.environ)
    env[tc.ENV_OFFICIAL_FILE] = str(_schedule_csv(sched, tmp / "official_bf.csv"))
    env["PYTHONIOENCODING"] = "utf-8"
    # ① --dry-run（不带 --apply）必须不写
    r = subprocess.run([sys.executable, "-X", "utf8",
                        str(BASE / "data" / "backfill_trading_calendar.py"),
                        "--source", "official", "--into", "official", "--db", str(tmp_db)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    check(r.returncode == 0 and "dry-run" in out, "不带 --apply = 只演练（exit 0）",
          "rc=%s" % r.returncode)
    # ② --apply 到独立表
    r = subprocess.run([sys.executable, "-X", "utf8",
                        str(BASE / "data" / "backfill_trading_calendar.py"),
                        "--source", "official", "--into", "official", "--apply", "--db", str(tmp_db)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    check(r.returncode == 0, "--apply --into official 成功（rc=0）", "rc=%s" % r.returncode)
    check("将新增 %d 行" % exp_new in out, "输出含「将新增 %d 行」" % exp_new)
    con = sqlite3.connect(str(tmp_db))
    try:
        n_off = con.execute("SELECT COUNT(*) FROM trading_calendar_official").fetchone()[0]
        n_main = con.execute("SELECT COUNT(*) FROM trading_calendar").fetchone()[0]
        n_fut = con.execute("SELECT COUNT(*) FROM trading_calendar WHERE date>?",
                            (cutoff,)).fetchone()[0]
        bad = con.execute("SELECT COUNT(*) FROM trading_calendar_official WHERE date<='20260930'"
                          ).fetchone()[0]
    finally:
        con.close()
    check(n_off == exp_new, "独立表 trading_calendar_official 写入 %d 行" % exp_new, "实际=%d" % n_off)
    check(bad == 0, "独立表内**没有**受保护历史行（<=20260930 共 0 行）", "实际=%d" % bad)
    # ★2026-11-08：行数写死 13070 会随日历推进失效 ⇒ 与"跑之前"的快照比对（零写入语义不变）；
    #   "未来行"以 cutoff 为界（cutoff 已是 max(下限, MAX(date))）。
    check(n_main == _main_before and n_fut == 0,
          "同一副本里的 trading_calendar 行数不变（%d）且仍无未来行（> %s 共 0）"
          % (_main_before, cutoff),
          "main=%d future=%d" % (n_main, n_fut))
    check((tmp / "backups").exists(), "写前自动备份（backups/ 已生成）")

    # ③ 副作用证据：若真把未来行写进 trading_calendar，旧的 MAX(date) 取法会读到**未来日**
    r = subprocess.run([sys.executable, "-X", "utf8",
                        str(BASE / "data" / "backfill_trading_calendar.py"),
                        "--source", "official", "--into", "main", "--apply", "--db", str(tmp_db)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    check("cnequity_source.py:132" in out and "改用安全路径" in out,
          "--into main 会打印副作用警告（含 cnequity_source.py:132 等 file:line）")
    con = sqlite3.connect(str(tmp_db))
    try:
        top = [x[0] for x in con.execute(
            "SELECT DISTINCT date FROM trading_calendar ORDER BY date DESC LIMIT 5")]
        mx = con.execute("SELECT MAX(date) FROM trading_calendar WHERE is_trading_day=1").fetchone()[0]
    finally:
        con.close()
    check(top and top[0] == "20261231" and mx == "20261231",
          "★副作用实证：副本里 ORDER BY date DESC LIMIT 5 → %s；MAX(date) WHERE is_trading_day=1 → %s"
          "（这就是**不能**把未来行写进生产 trading_calendar 的原因）" % (top[:1], mx),
          "top5=%s" % top)

    # ④ 生产库零写入
    con = sqlite3.connect("file:%s?mode=ro" % prod.as_posix(), uri=True, timeout=30)
    try:
        n_prod = con.execute("SELECT COUNT(*) FROM trading_calendar").fetchone()[0]
        n_prod_mx = con.execute("SELECT MAX(date) FROM trading_calendar").fetchone()[0]
        n_prod_fut = con.execute("SELECT COUNT(*) FROM trading_calendar WHERE date>?"
                                 , (cutoff,)).fetchone()[0]
    finally:
        con.close()
    # ★2026-11-08：行数写死 13070 已随日链维护失效 ⇒ 改为"无未来行 + MAX(date) <= 今天"，
    #   同样能证明"本测试零写入生产"（写没写看不出来，但"没有未来行"是可验证的硬事实）。
    check(n_prod_fut == 0 and (n_prod_mx or "") <= bf_today8(),
          "生产库 sector.db 无未来行（> %s 共 0）/ MAX=%s <= 今天" % (cutoff, n_prod_mx),
          "prod=%d future=%d" % (n_prod, n_prod_fut))


def bf_today8() -> str:
    """今天的 8 位日期（与 trading_calendar.date 同格式）。"""
    return datetime.now().strftime("%Y%m%d")


def main() -> int:
    print("validation/test_trade_calendar_official.py — E 组：交易日判定接官方排定表")
    from data import trade_calendar as tc
    prod = BASE / "data" / "cache" / "sector.db"
    if not prod.exists():
        print("[跳过] 生产 sector.db 不存在：%s" % prod)
        return 0
    sched, src = _official_from_bundled_csv()
    if not sched:
        sched, src = _fallback_schedule(), ""
        print("[注意] 未找到 adata 包内离线 CSV ⇒ 用内置锚点表（%d 天，确定性不变）" % len(sched))
    else:
        print("[数据] 官方排定表取自包内离线 CSV：%s（%d 天，不联网）" % (src, len(sched)))

    tmp = Path(tempfile.mkdtemp(prefix="dshq_e_"))
    try:
        t_e0(tc, sched, src)
        t_e1(tc)
        t_e2(tc, sched, src)
        t_e3(tc)
        t_e4(tc)
        t_e5(tc)
        t_e6(tc, sched, tmp)
        t_e7(tc, sched, tmp)
        t_e8(tc)
        t_e9(tc, sched, tmp, prod)
    finally:
        tc.clear_official_schedule()

    print("\n" + "=" * 72)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("  FAIL " + f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                                          # noqa: BLE001
        pass
    raise SystemExit(main())
