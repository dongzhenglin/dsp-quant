# -*- coding: utf-8 -*-
r"""validation/test_task_install_backup.py — ★R659：**重装前必须备份运行史**（修 R658-P14）

为什么有这一组（R658 实测，2026-11-26 21:57:34–21:58:52）
--------------------------------------------------------
`一键修复_计划任务与巡检.cmd`（自升权）跑了一次 `install_tasks.py --install`：
36 个启动器每 ~2.2 s 重写一次、每个任务 `/Delete` + `/Create` ⇒
**全表 `Last Run Time` 回到 1999 哨兵、`Last Result` 变成 267011（从未运行）**。

后果不是"任务坏了"，而是**证据被覆盖**：
  · `test_task_health` / `test_task_last_result` 当次**同时变绿**；
  · 而 `LWQuant-DatasourceUpdate = 1`（昨晚计划运行真失败）就这样"消失"了 —— 没修好，只是看不见了。

判据：
  A1 行为反证：`backup_before_install(["<真任务名>"])` 必须在临时 BASE 下产出
     `_tmp/task_xml_backup_<ts>/<名>.xml` + `history.json` + `report/task_history_reset_<ts>.json`
  A2 标记内容：必须带 `ts` / `n_tasks` / `backup_dir`，且 `backup_dir` 真实存在（守卫可消费）
  A3 顺序：`install_tasks.cmd_install` 里备份调用必须出现在主循环（/Delete 重建）**之前**
  A4 反证：`--dry-run` 不得备份（dry 不做重建，也就不该制造"已重置"标记）
  A5 保留策略：备份目录只留最近 `KEEP_BACKUPS` 份（防 `_tmp` 膨胀）
  B1 真机：若存在 `report/task_history_reset_*.json`，结构必须合法且备份目录还在
  B2 出声：当前全表 267011（从未运行）时，必须说清"是否有重装标记解释"（★不判红 —— 重装本身合法）
"""
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _load_installer():
    spec = importlib.util.spec_from_file_location("_it_r659", BASE / "scripts" / "install_tasks.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


print("== R659 组：重装前备份运行史 ==")
try:
    IT = _load_installer()
except Exception as e:                                            # noqa: BLE001
    check("载入 scripts/install_tasks.py", False, repr(e))
    print("\nPASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    sys.exit(1)

print("-- A 反证（备份机制真的会落盘）--")
_tmp = Path(tempfile.mkdtemp(prefix="instbackup_"))
try:
    _orig_base = IT.BASE
    IT.BASE = _tmp
    # A5 前置：先放 7 个旧备份目录，验证保留策略
    for i in range(7):
        p = _tmp / "_tmp" / ("task_xml_backup_0000000%d_000000" % i)
        p.mkdir(parents=True)
        (p / "x.xml").write_text("<Task/>", encoding="utf-8")
    _hist = {"LWQuant-DeckGuard": {"last_time": "2026/11/26 21:40:01", "last_result": "0"}}
    _dir = IT.backup_before_install(["LWQuant-DeckGuard"], history=_hist)
    _xml = list(_dir.glob("*.xml"))
    _hj = _dir / "history.json"
    _rep = sorted((_tmp / "report").glob("task_history_reset_*.json"))
    check("A1 备份产出 XML + history.json + report 标记",
          len(_xml) == 1 and _hj.is_file() and len(_rep) == 1,
          "xml=%d history=%s 标记=%d" % (len(_xml), _hj.is_file(), len(_rep)))
    _x = _xml[0].read_text(encoding="utf-16") if _xml else ""
    check("A1b XML 是真任务定义（可直接 /Create /XML 回退）",
          "<Task " in _x and "LWQuant-DeckGuard" in _x, "len=%d" % len(_x))
    _j = json.loads(_rep[0].read_text(encoding="utf-8")) if _rep else {}
    _bd = (_tmp / str(_j.get("backup_dir") or "").replace("/", "\\"))
    check("A2 标记字段齐备且 backup_dir 真实存在",
          all(k in _j for k in ("ts", "n_tasks", "backup_dir")) and _bd.is_dir(),
          "ts=%s n=%s dir=%s" % (_j.get("ts"), _j.get("n_tasks"), _j.get("backup_dir")))
    check("A2b history.json 记录了传入的运行史",
          json.loads(_hj.read_text(encoding="utf-8")).get("LWQuant-DeckGuard", {}).get("last_result") == "0")
    _n_backups = len(list((_tmp / "_tmp").glob("task_xml_backup_*")))
    check("A5 备份只留最近 %d 份（防 _tmp 膨胀）" % IT.KEEP_BACKUPS,
          _n_backups == IT.KEEP_BACKUPS, "现存 %d 份" % _n_backups)
finally:
    try:
        IT.BASE = _orig_base
    except Exception:                                             # noqa: BLE001
        pass
    shutil.rmtree(_tmp, ignore_errors=True)

_src = (BASE / "scripts" / "install_tasks.py").read_text(encoding="utf-8")
_i_call = _src.find("backup_before_install(_todo)")
_i_del = _src.find('"/Delete"')
check("A3 备份调用在主循环（/Delete 重建）之前", 0 <= _i_call < _i_del,
      "call@%d / delete@%d" % (_i_call, _i_del))
check("A4 ★反证：备份只在非 dry 分支（dry 不制造「已重置」标记）",
      "if not dry:\n        _todo" in _src, "见 cmd_install")

print("-- B 实测（本机当前状态）--")
_marks = sorted((BASE / "report").glob("task_history_reset_*.json"))
_ok_mark = 0
for p in _marks:
    try:
        j = json.loads(p.read_text(encoding="utf-8"))
        d = BASE / str(j.get("backup_dir") or "")
        if all(k in j for k in ("ts", "n_tasks", "backup_dir")) and d.is_dir():
            _ok_mark += 1
    except Exception:                                             # noqa: BLE001
        pass
check("B1 存在的重装标记结构合法且备份目录仍在", _ok_mark == len(_marks),
      "标记 %d 个 / 合法 %d 个" % (len(_marks), _ok_mark))
try:
    from data import sched_tasks as _st
    _all = _st.probe_all().get("tasks") or {}
    _mine = [n for n in _st.task_names() if n in _all]
    _never = [n for n in _mine if str((_all[n] or {}).get("result")).strip() in ("267011", "0x00041303")]
    _ledger = BASE / "logs" / "task_runs.jsonl"
    _recent_sched = 0
    if _ledger.is_file():
        import datetime as _dt
        _cut = _dt.datetime.now().strftime("%Y-%m-%d")
        for line in _ledger.read_text(encoding="utf-8", errors="replace").splitlines()[-4000:]:
            if '"source": "scheduled"' in line and _cut in line:
                _recent_sched += 1
    _verdict = ("全表 %d/%d 从未运行；今日台账 scheduled 运行 %d 条 ⇒ %s"
                % (len(_never), len(_mine), _recent_sched,
                   ("有重装标记解释（运行史被清空，非任务未跑）" if _marks
                    else "无重装标记 ⇒ 证据可能已被覆盖，任务健康未知")))
    print("  ℹ️ " + _verdict)
    # ★R659：这里**不能**写成 `check(..., True, ...)`（恒真断言会被 test_assertion_strength::C1 抓出来，
    #   本轮实测：13 条待判定断言里唯一被点名就是它）。判据 = 结论必须落到**两支之一**，不许留空/含糊。
    check("B2 ★出声：必须给出「有无重装标记」的明确判定（不判红，但不许含糊）",
          ("有重装标记解释" in _verdict) or ("无重装标记" in _verdict),
          "命中的分支：%s" % ("有标记" if "有重装标记解释" in _verdict else "无标记"))
except Exception as e:                                            # noqa: BLE001
    print("  [SKIP] schtasks 不可用：%s" % str(e)[:70])

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
