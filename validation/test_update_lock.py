# -*- coding: utf-8 -*-
r"""validation/test_update_lock.py — ★2026-11-21 R372：数据页「一键更新」被自己的占位标记挡住

为什么有这一组（2026-11-21 业主报障：「数据—总览有黄色和红色的报错，请修复优化」）
----------------------------------------------------------------------------------
现场（实测）：
  · 数据页**从 11-19 起没有任何新数据**（`state.json::last_run` 停在 `20261119_084549`）；
  · `state/ui_trigger_20261121_093637.lock` + `logs/ui_spawn_20261121_093637.log` 里写着
    「拒绝启动：已有更新在运行（sid=provisional-22580，2026-11-21 09:36:37 起）」；
  · `state.json::running` 里挂着一条 **provisional 占位标记**（pid=22580、only=['auction']），
    进程早就不在了，但没人清 —— 这就是"点了没反应"的现场。

根因（两层，都不是"偶发"）：
  ① **pid 认领不可靠**：`subprocess.Popen([<venv python.exe>, ...]).pid` 拿到的是 **venv 转发器**的 pid，
     真正的解释器是它再 CreateProcess 出来的子进程 —— 实测父进程看到 **24312**、子进程
     `os.getpid()` = **16856**。runner 的并发闸门却用 `pid == os.getpid()` 认领占位标记
     ⇒ 子进程**自己把自己挡在门外**（每次点都拒绝，页面看着像没反应）。
  ② **遗留占位不能自愈**：`_set_provisional_running()` 只要看到 `running` 非空就返回
     `skipped-running`（不覆盖），于是死掉的占位标记会一直留在 state.json 里（数据页 / CLI 都被误导）。

修法：
  · 桥接层 `data/datasource_bridge.py` 生成 `DS_PROVISIONAL_TOKEN` 随环境变量下发，标记里带同一个 token；
  · `datasource/core/runner.py::_owns_provisional()` 用**令牌**认领（pid 相等仅作兼容兜底）；
  · `_provisional_is_stale()` / `_set_provisional_running()`：进程已死或超 30 分钟未接手 ⇒ 覆盖为本次占位。

顺带修的两条（同一张页面的黄色/红色来源，见 docs/改造完成记录_20261121.md）：
  · 「跑早了」不是失败：`incremental_daily_astock.py` 在 15:05 前**拒绝**写当日 bar（这个拒绝是对的），
    但它以退出码 2 退出 ⇒ 整个 `daily_bar` 判 failed/degraded、页面黄灯「无产出」
    （实测 25972 行已由腾讯备用源落地 ⇒ `rows>0 且 no_op=True` 自相矛盾）。
    现在 `_DEFERRED_NOT_CLOSED` 把「尚未收盘」降级为中性待办（`deferred=before_close`）。
  · 「缺上游凭据」不是域失败：`[跳过源]` 声明 ⇒ runner 不计失败、不拦链路
    （`futures_basis` 只有同花顺一条链时会整域红色；`sentiment` 的 3 个后置写入器之一缺 Key 也被说成红色）。
    同轮给 `futures_basis` 接了**免凭据**的 akshare 基差链（100ppi，54 品种/日）。

断言：
  A1 `_owns_provisional()` 令牌命中即认领（pid 不同也认）
  A2 反证：无 token 且 pid 不同 / 非 provisional ⇒ 不认领；pid 相等仍作兼容兜底
  B1 `_provisional_is_stale()`：死进程 / 超 30 分钟 ⇒ 失效；活着且新 ⇒ 不失效；非 provisional ⇒ 不失效
  B2 `_set_provisional_running()`：首次 ok；活着的新占位 ⇒ skipped-running；死占位 ⇒ replaced-stale（自愈）
  C1 `_run_dshquant_step()` 认 `[跳过源]` ⇒ `extra.skipped_source`（且 ok/empty）
  C2 反证：正常产出脚本不得带 skipped_source（避免"都当跳过"把真失败洗白）
  D1 `_run_dshquant_step()` 认「尚未收盘」⇒ ok + explained + `deferred=before_close`
  D2 反证：其它拒绝（"证不出是交易日"）仍按失败返回（不拿 D1 洗白真问题）
  E1 `sources.yaml::futures_basis` 链首＝akshare_lib（免凭据）、同花顺仍在链上；适配器已接该域
  F1 `daily_bar` 的「有产出就不是 no_op」判据在源码里（`_produced` 参与 no_op）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_update_lock.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # D:\DEEPSEEK\DSHQuant
DATA_SRC = BASE.parent / "数据源软件"
for p in (BASE, DATA_SRC):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R372 组：一键更新占位标记（令牌握手 / 自愈 / 跳过源 / 跑早了）==")

from datasource.core import runner as R                            # noqa: E402

print("-- A 令牌认领 --")
_SAVED = os.environ.get("DS_PROVISIONAL_TOKEN")
try:
    os.environ["DS_PROVISIONAL_TOKEN"] = "prov-abc123"
    check("A1 `_owns_provisional()`：token 命中即认领（pid 不同也认）",
          R._owns_provisional({"provisional": True, "pid": 1, "token": "prov-abc123"}) is True)
    check("A2 反证：无 token 且 pid≠自身 ⇒ 不认领；pid==自身仍兼容；非 provisional 一律不认",
          R._owns_provisional({"provisional": True, "pid": 1, "token": "prov-other"}) is False
          and R._owns_provisional({"provisional": True, "pid": os.getpid()}) is True
          and R._owns_provisional({"provisional": False, "pid": os.getpid(),
                                   "token": "prov-abc123"}) is False
          and R._owns_provisional({}) is False)
finally:
    if _SAVED is None:
        os.environ.pop("DS_PROVISIONAL_TOKEN", None)
    else:
        os.environ["DS_PROVISIONAL_TOKEN"] = _SAVED

print("-- B 占位标记自愈 --")
from data import datasource_bridge as BR                            # noqa: E402

_now = time.strftime("%Y%m%d_%H%M%S")
_old = time.strftime("%Y%m%d_%H%M%S", time.localtime(time.time() - 31 * 60))
check("B1 `_provisional_is_stale()`：死进程/超 30 分钟 ⇒ 失效；活着且新 ⇒ 不失效；非 provisional ⇒ 不失效",
      BR._provisional_is_stale({"provisional": True, "pid": 0, "ts": _now}) is True
      and BR._provisional_is_stale({"provisional": True, "pid": os.getpid(), "ts": _old}) is True
      and BR._provisional_is_stale({"provisional": True, "pid": os.getpid(), "ts": _now}) is False
      and BR._provisional_is_stale({"provisional": False, "pid": 0, "ts": _old}) is False)

with tempfile.TemporaryDirectory() as td:
    _root = Path(td)
    (_root / "state").mkdir(parents=True, exist_ok=True)
    _st = _root / "state" / "state.json"
    _m1 = {"ts": _now, "started": "2026-11-21 14:00:00", "pid": os.getpid(),
           "sid": "provisional-%d" % os.getpid(), "provisional": True, "token": "prov-x"}
    _r1 = BR._set_provisional_running(_root, _m1)
    _r2 = BR._set_provisional_running(_root, dict(_m1, token="prov-y"))
    # 模拟「上一轮留下的死占位」：直接把 state.json 换成 pid 已死的占位标记
    _st.write_text(__import__("json").dumps(
        {"version": 1, "domains": {}, "runs": [], "running": {
            "ts": _now, "started": "2026-11-21 09:36:37", "pid": 0,
            "sid": "provisional-0", "provisional": True, "token": "prov-z"}},
        ensure_ascii=False), encoding="utf-8")
    _r3 = BR._set_provisional_running(_root, dict(_m1, token="prov-w"))
    check("B2 首次 ok / 活着的新占位 ⇒ skipped-running / 死占位 ⇒ replaced-stale（自愈，不再永久挡）",
          (_r1, _r2, _r3) == ("ok", "skipped-running", "replaced-stale"),
          "%r / %r / %r" % (_r1, _r2, _r3))

print("-- C 跳过源（缺凭据 ≠ 域失败）--")


class _Dom:
    def __init__(self, assets):
        self.assets = assets


class _Reg:
    """最小 Registry 替身：`_run_dshquant_step` 只用到 dshquant_root / domain().assets。"""

    def __init__(self, root):
        self.dshquant_root = str(root)

    def domain(self, _d):
        return _Dom(["out.txt"])


def _run_step(td, name, body):
    script = Path(td) / name
    script.write_text(body, encoding="utf-8")
    step = R.Step(domain="t", kind="dshquant", ref=name, label=name)
    return R._run_dshquant_step(step, _Reg(td), lambda _m: None, timeout=60)


with tempfile.TemporaryDirectory() as td:
    _skip = _run_step(td, "fake_skip.py",
                      "print('[缺少凭据] 未配置 KEY')\n"
                      "print('[跳过源] 本次不适用 → 交给下一源')\n")
    _ok = _run_step(td, "fake_ok.py", "print('完成：12 行')\n")
    check("C1 `[跳过源]` ⇒ skipped_source=missing_credential（ok/empty，不算失败）",
          _skip.ok and _skip.empty and _skip.extra.get("skipped_source") == "missing_credential",
          _skip.to_dict() if hasattr(_skip, "to_dict") else _skip.extra)
    check("C2 反证：正常产出脚本不得带 skipped_source（不能把真失败洗白）",
          _ok.ok and not _ok.extra.get("skipped_source"),
          "rows=%s extra=%s" % (_ok.rows, _ok.extra))

print("-- D 跑早了（尚未收盘）--")
with tempfile.TemporaryDirectory() as td:
    _early = _run_step(td, "fake_early.py",
                       "import sys\n"
                       "print('[拒绝落库] 2026-11-21 是今天且未到收盘（0930 < 1505）→ 拒绝写当日')\n"
                       "sys.exit(2)\n")
    _hard = _run_step(td, "fake_hard.py",
                      "import sys\n"
                      "print('[拒绝落库] 无法判定是否交易日 → 拒绝落库：证不出是交易日就不写')\n"
                      "sys.exit(2)\n")
    check("D1 「尚未收盘」⇒ ok + explained + deferred=before_close（中性待办，不是红色失败）",
          _early.ok and _early.empty and _early.extra.get("explained") is True
          and _early.extra.get("deferred") == "before_close", _early.extra)
    check("D2 反证：其它拒绝（证不出是交易日）仍按失败返回",
          (not _hard.ok) and "退出码 2" in (_hard.error or ""), _hard.error)

print("-- E 配置与适配器 --")
import yaml                                                        # noqa: E402

_cfg = yaml.safe_load((DATA_SRC / "config" / "sources.yaml").read_text(encoding="utf-8"))
_doms = {d["id"]: d for d in _cfg["domains"]}
_srcs = {s["id"]: s for s in _cfg["sources"]}
chain = list((_doms.get("futures_basis") or {}).get("adapter_chain") or [])
_a_domains = list((_srcs.get("akshare_lib") or {}).get("domains") or [])
check("E1 futures_basis 链＝同花顺链首 + akshare 免凭据备用（Key 丢失时仍不会整域红）",
      chain[:1] == ["hithink_api_futures_basis"] and "akshare_lib" in chain
      and "futures_basis" in _a_domains, "chain=%s akshare_domains=%s" % (chain, "futures_basis" in _a_domains))

print("-- F 判据源码 --")
_runner_src = (DATA_SRC / "datasource" / "core" / "runner.py").read_text(encoding="utf-8")
check("F1 `no_op` 判据含 `_produced`（『有产出就不是无产出』，堵 rows>0 却黄灯『无产出』）",
      "_produced = bool(res.rows)" in _runner_src
      and '"no_op": (bool(noop_notes) and not _produced' in _runner_src)

print("-- G 上游受限（blocked）三态 --")
check("G1 `_skip_reason()` 三类归一：缺凭据 / 未配置 / 环境不就绪",
      R._skip_reason("RuntimeError: 未解析到 API Key（来源 none）") == "missing_credential"
      and R._skip_reason("settings.wencai_queries 为空：本域是配置驱动的") == "not_configured"
      and R._skip_reason("环境不就绪：node=未找到") == "environment",
      "%s / %s / %s" % (R._skip_reason("未解析到 API Key"),
                        R._skip_reason("settings.wencai_queries 为空"),
                        R._skip_reason("环境不就绪：node=未找到")))

check("G2 runner 把 `blocked` 记为独立一档，并计入『完成』（不再把缺凭据算成整次更新失败）",
      '"status": "blocked"' in _runner_src
      and "_done = ok_domains + blocked_domains" in _runner_src
      and "blocked_domains += 1" in _runner_src)
_state_src = (DATA_SRC / "datasource" / "core" / "state.py").read_text(encoding="utf-8")
check("G3 state 落盘 `steps_blocked` 与 `blocked_reason`（白名单漏写=静默丢字段）",
      '"steps_blocked"' in _state_src and '"blocked_reason"' in _state_src
      and '"blocked_reason": rec.get' in _state_src)
_page = (BASE / "ui_v2" / "pages" / "data.html").read_text(encoding="utf-8")
check("G4 页面四个判定点都认 `blocked`（runState / issueOf / counts / healthOf）",
      _page.count("f.status === 'blocked'") >= 4, "命中 %d 处" % _page.count("f.status === 'blocked'"))

print()
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAILED: " + "; ".join(FAILS))
sys.exit(0 if not FAILS else 1)
