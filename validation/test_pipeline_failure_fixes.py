# -*- coding: utf-8 -*-
r"""validation/test_pipeline_failure_fixes.py — ★R721 组：日链三个红项的根因守卫

为什么有这一组（2026-11-29 晚，业主「读所有任务日志，对失败的项全面修复优化」）
----------------------------------------------------------------------------
48 小时任务日志里，`LWQuant-DatasourceUpdate` **连续三天**同四个红点，逐个查到的**真因**是：

① `data/fetch_quality.py 失败: 退出码 7`（三天）—— 两个 bug 叠加：
   · `run()` 里 `with open(FAILED, ...) as _f:` 把 `_f` 绑成**局部变量** ⇒ 同函数内成功路径
     `_f(r.get("roeAvg"))`（模块级数值清洗函数）全抛 `NameError: cannot access local variable '_f'`
     ⇒ **每只票都被记成失败、零行入库**（实测 46/46 全红）；
   · 退市/长期停牌票「空结果」被并进失败计数 ⇒ 那几只永远补不齐的码每天把 n_ok 打到 0。
② `data/build_moneyflow.py 失败: 超时（>1200s）`（三天）—— `params.moneyflow.recent=0`
   ⇒ 每天把 **1,230 万行**整表重写，而真正新增只有最后 1 个交易日。
③ `limit_up_premium / limit_up_vol_ratio / open_limit_up_fail` 单因子 **600s 超时** ——
   `factors/ext_event_factors._bars_col` 的 SQL 是 `where adjust='qfq'` 全表扫 **4,562 万行**。
④ `a-stock-data 技能包·87 端点 失败: 技能包装载失败`（三天）—— SKILL.md 两条候选路径都写死在
   `C:\Users\Administrator\...` 与已删除的解压目录。

断言
----
  A1 ★反证：`fetch_quality.run()` 内**不得**把 `_f` 绑成局部变量（AST 级，正是①的 NameError 根因）
  A2 `fetch_quality` 有「无数据」通道（NODATA/_append_nodata/_load_nodata），且 run() 用它过滤/记录
  A3 `fetch_quality` 返回值把 `n_nodata` 与 `n_failed` **分开计**
  B1 `build_moneyflow.plan_incremental` 纯函数：full / 增量（缺失+最近 N 日）/ 已最新 三态
  B2 `collect_amounts` 支持 `only_dates`（增量时不再全历史重扫）、build 传 `refresh_days`
  C1 ★反证：`_bars_col` 的 SQL 必须把 code/date 下推（不得再出现无过滤的 `where adjust=` 全表扫）
  C2 行为：`_bars_col` 取到的 `pct_chg` 覆盖率 >90%、涨停占比在 (0, 15%) 之间（真的算出来了，不是全 NaN）
  D1 `astock_skill._candidates()` 按环境推导（不再只认 Administrator），且本机确有可用 SKILL.md
  C1(登记) 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_pipeline_failure_fixes.py
"""
import ast
import io
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R721 组：日链三个红项的根因守卫 ==")

# ── A1：run() 内不得把 _f 绑成局部变量（AST 级反证） ─────────────
_src_q = io.open(BASE / "data" / "fetch_quality.py", encoding="utf-8-sig").read()
_tree = ast.parse(_src_q)
_run_fn = next((n for n in ast.walk(_tree)
                if isinstance(n, ast.FunctionDef) and n.name == "run"), None)
_shadow = []
if _run_fn is not None:
    for n in ast.walk(_run_fn):
        if isinstance(n, ast.Assign):
            _shadow += [t.id for t in n.targets if isinstance(t, ast.Name) and t.id == "_f"]
        if isinstance(n, (ast.With, ast.AsyncWith)):
            for it in n.items:
                if isinstance(it.optional_vars, ast.Name) and it.optional_vars.id == "_f":
                    _shadow.append("_f(with-as)")
check("A1 ★反证：fetch_quality.run() 内未把 `_f` 绑成局部变量", not _shadow,
      {"shadowed": _shadow[:3]})

# ── A2/A3：无数据通道 ────────────────────────────────────────
_has_nodata = all(k in _src_q for k in ("NODATA =", "def _append_nodata", "def _load_nodata"))
_uses = "_nodata_prev" in _src_q and "nodata.append(code)" in _src_q
_sep = '"n_nodata"' in _src_q and '"n_failed"' in _src_q
check("A2 空结果单独成档（NODATA + 追加/读取 + run() 过滤与记录）", _has_nodata and _uses,
      {"defs": _has_nodata, "uses": _uses})
check("A3 返回值把 n_nodata 与 n_failed 分开计", _sep)

# ── B1/B2：moneyflow 增量 ────────────────────────────────────
import data.build_moneyflow as M                                       # noqa: E402

keep = [f"2026-11-{d:02d}" for d in (20, 21, 24, 25, 26, 27)]
recent = keep[-4:]
_m, _s, _k, _r = M.plan_incremental(keep, recent, set(keep), set(keep), set(keep),
                                    refresh_days=0, full=False)
_b1a = (_m, _s, _k) == ([], [], [])
_m2, _s2, _k2, _r2 = M.plan_incremental(keep, recent, set(keep[:-1]), set(keep), set(keep[:-2]),
                                        refresh_days=2, full=False)
# refresh=2 ⇒ 最近两天（26/27）**三层都要重写**；大盘层缺 27、行业层已全、个股层缺 26/27
_b1b = (_m2 == ["2026-11-26", "2026-11-27"] and _s2 == ["2026-11-26", "2026-11-27"]
        and _k2 == ["2026-11-26", "2026-11-27"] and _r2 == {"2026-11-26", "2026-11-27"})
_m3, _s3, _k3, _r3 = M.plan_incremental(keep, recent, set(), set(), set(), refresh_days=3, full=True)
_b1c = (_m3 == keep and _s3 == keep and _k3 == recent and _r3 == set())
check("B1 plan_incremental 三态（已最新 / 缺失+刷新 / 全量）", _b1a and _b1b and _b1c,
      {"noop": _b1a, "incr": _b1b, "full": _b1c})

_src_m = io.open(BASE / "data" / "build_moneyflow.py", encoding="utf-8").read()
_b2 = ("only_dates" in _src_m and "refresh_days=a.refresh_days" in _src_m
       and '"incremental"' in _src_m and "wal_checkpoint(TRUNCATE)" in _src_m)
check("B2 collect_amounts(only_dates) + CLI refresh_days + 收尾 checkpoint 都在", _b2)

# ── C1/C2：_bars_col 下推 ────────────────────────────────────
_src_e = io.open(BASE / "factors" / "ext_event_factors.py", encoding="utf-8").read()
_full_scan = "from daily_bar where adjust='{adjust}'" in _src_e
_push = ("date>=?" in _src_e and "code in (" in _src_e)
check("C1 ★反证：_bars_col 已把 code/date 下推、无全表扫 SQL", _push and not _full_scan,
      {"pushdown": _push, "old_full_scan": _full_scan})

from factors.alpha191 import engine                                    # noqa: E402
from factors import ext_event_factors as E                             # noqa: E402
_panel = engine.build_panel(start="2024-06-01", end=None, sample_n=80)
_pc = E._bars_col(_panel, "pct_chg")
_cover = float(_pc.notna().to_numpy().mean())
_lu = E._limit_up(_panel)
_rate = float(_lu.to_numpy().mean())
check("C2 _bars_col 真取到数（pct_chg 覆盖>90% 且涨停率在 (0,15%)）",
      0.9 <= _cover <= 1.0 and 0.0 < _rate < 0.15,
      {"cover": round(_cover, 4), "limit_up_rate": round(_rate, 4)})

# ── D1：技能包路径按环境推导 ────────────────────────────────
_ds = Path(r"D:\DEEPSEEK\数据源软件\datasource\adapters\astock_skill.py")
if _ds.exists():
    _src_s = io.open(_ds, encoding="utf-8").read()
    _dyn = "def _candidates()" in _src_s and "Path.home()" in _src_s
    _env_ok = False
    try:
        _md = Path.home() / ".dsh" / "skills" / "a-stock-data" / "SKILL.md"
        _env_ok = _md.exists() and _md.stat().st_size > 10_000
    except Exception:                                                  # noqa: BLE001
        _env_ok = False
    check("D1 技能包路径按环境推导且本机确有可用 SKILL.md", _dyn and _env_ok,
          {"dynamic": _dyn, "skill_md": _env_ok})
else:
    print("  ..  跳过 D1：数据源软件不在本机（%s）" % _ds)

# ── 登记 ────────────────────────────────────────────────────
_rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("C1(登记) 本组已登记进 validation/README.md", "test_pipeline_failure_fixes.py" in _rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAIL 项：")
    for _f in FAILS:
        print("  - " + _f)
sys.exit(0 if not FAILS else 1)
