# -*- coding: utf-8 -*-
r"""validation/test_optional_sources.py — ★R365 组：可选数据源「未配置/跳过/无输出」噪声治理

为什么有这一组（2026-11-18 业主看 DevDriver 日志）
-------------------------------------------------
业主原话：「请修复优化该日志中存在的诸如跳过、未安装、未配置等问题。」
日志现场（14:26~14:50 截图）：
  · `跳过（本安装未含模块 dashboard.py，主系统私有）` / `dashboard_opp.py`
  · `Tushare 市值增量: 无输出`（`fetcher_hist_mv._pro()` 抛「未配置 Tushare token」到 stderr）
  · `[估值源] 未配置 config/params.yaml 的 data.tushare_backup … 降级为本地近似`
  · `[资金验证] mf 接口失败（降级 None）：未配置 Tushare token …`

本机 `params.yaml` 是**最小配置**（token 只有占位符 `<your-config>`），这些能力本就该走本地降级：
  · 市值精确增量 → 本地 `hist_mv` 反推版（PIT 已在用）
  · 远程估值 → 本地近似估值（3426 只）
  · 资金验证 → 本地 `moneyflow.db::moneyflow_daily`（14,950,286 行）
⇒ 修法：**本地优先 + 未配置静默降级 + 统一判定**；`TUSHARE_TOKEN` 环境变量可随时启用精确源；
   私有生成器缺失改为完全静默（诊断在 `dev_auto --status`）。

断言：
  A1 `token_configured()`：占位符 `<your-config>` 视为未配置；`TUSHARE_TOKEN` 可覆盖
  A2 反证：清空环境变量后必须回到"未配置"（不能恒真）
  B1 本地资金流：`get_flow()` 从 `moneyflow.db` 取到数值（万元口径），不依赖 Tushare
  B2 `get_top`/`get_cyq` 在未配置 token 时返回 None 且不抛、不打印「未配置」
  C1 估值：`scan.load_valuation()` 返回本地近似且**不再打印**「未配置 … 降级」
  D1 `dev_auto._skip_missing()` 对缺失私有模块**静默**（返回 True、无输出）
  E1 `data/fetcher_hist_mv.py --one`：未配置 token ⇒ rc=0 + 一行「未启用」（不再是"无输出"异常）
  F1 `dev_auto --status` 有「Tushare 精确源」能力行（诊断在状态页，不在任务窗口刷屏）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_optional_sources.py
"""
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


class _Cap:
    """捕获 stdout（只关心"有没有打日志"）。"""

    def __enter__(self):
        self._old = sys.stdout
        self._buf = io.StringIO()
        sys.stdout = self._buf
        return self

    def __exit__(self, *a):
        sys.stdout = self._old
        return False

    @property
    def text(self):
        return self._buf.getvalue()


print("== R365 组：可选数据源噪声治理 ==")
from data.fetcher_tushare import token_configured                # noqa: E402

print("-- A 能力判定 --")
_old_env = os.environ.get("TUSHARE_TOKEN")
try:
    os.environ.pop("TUSHARE_TOKEN", None)
    _off = token_configured()
    os.environ["TUSHARE_TOKEN"] = "guard-token-for-test"
    _on = token_configured()
finally:
    if _old_env is None:
        os.environ.pop("TUSHARE_TOKEN", None)
    else:
        os.environ["TUSHARE_TOKEN"] = _old_env
check("A1 `token_configured()`：占位符/无 token = False；`TUSHARE_TOKEN` 可启用",
      _off is False and _on is True, "off=%s on=%s" % (_off, _on))
check("A2 反证：清空环境变量后回到未配置（不是恒真）",
      token_configured() is False, "now=%s" % token_configured())

print("-- B 本地资金流（不依赖 Tushare） --")
from data import moneyflow_verify as mv                        # noqa: E402
_db = BASE / "data" / "cache" / "moneyflow.db"
_pick = None
try:
    _con = sqlite3.connect("file:%s?mode=ro" % str(_db).replace("\\", "/"), uri=True)
    _pick = _con.execute("SELECT code, date FROM moneyflow_daily ORDER BY date DESC LIMIT 1").fetchone()
    _con.close()
except Exception:
    _pick = None
_flow = mv.get_flow(_pick[0], _pick[1]) if _pick else None
check("B1 本地资金流：`get_flow()` 从 moneyflow.db 取到数值（万元口径，source 可追溯）",
      bool(_flow) and isinstance(_flow.get("net_in_1d"), (int, float))
      and str(_flow.get("source") or "").startswith("moneyflow.db:"),
      "pick=%s flow=%s" % (_pick, _flow))
with _Cap() as _c:
    _top = mv.get_top(_pick[0] if _pick else "600519.SH", _pick[1] if _pick else None)
    _cyq = mv.get_cyq(_pick[0] if _pick else "600519.SH", _pick[1] if _pick else None)
check("B2 未配置 token：`get_top`/`get_cyq` 返回 None 且不抛、不打印「未配置」",
      _top is None and _cyq is None and "未配置" not in _c.text and "失败" not in _c.text,
      repr(_c.text)[:160])

print("-- C 估值本地降级 --")
import factors.opportunities.scan as scan                       # noqa: E402
with _Cap() as _c2:
    _val = scan.load_valuation(_pick[1] if _pick else None)
check("C1 `load_valuation()` 走本地近似且不打「未配置 … 降级」长提示",
      bool(_val) and scan._VAL_SOURCE.get("src") in ("local_approx", "remote")
      and "未配置" not in _c2.text and "[估值源]" not in _c2.text,
      "n=%d src=%s out=%r" % (len(_val or {}), scan._VAL_SOURCE.get("src"), _c2.text[:160]))

print("-- D 私有模块静默 --")
import dev_auto                                                  # noqa: E402
with _Cap() as _c3:
    _skip = dev_auto._skip_missing(BASE / "report" / "dashboard.py")
check("D1 `_skip_missing()` 对缺失私有模块静默（返回 True、无「跳过/未含」输出）",
      _skip is True and _c3.text.strip() == "", "out=%r" % _c3.text[:160])

print("-- E fetcher_hist_mv --one --")
_env = dict(os.environ)
_env.pop("TUSHARE_TOKEN", None)
_r = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "data" / "fetcher_hist_mv.py"), "--one"],
                    cwd=str(BASE), env=_env, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=120)
check("E1 未配置 token：rc=0 + 一行「未启用」（不再是「无输出」异常）",
      _r.returncode == 0 and "未启用" in (_r.stdout or "")
      and "Traceback" not in (_r.stderr or ""),
      "rc=%s out=%r err=%r" % (_r.returncode, (_r.stdout or "")[:120], (_r.stderr or "")[:120]))

print("-- F 状态页诊断 --")
_s = subprocess.run([sys.executable, "-B", "-X", "utf8", str(BASE / "dev_auto.py"), "--status"],
                    cwd=str(BASE), capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=180)
check("F1 `dev_auto --status` 有「Tushare 精确源」能力行（未配置只在诊断页说明）",
      _s.returncode == 0 and "Tushare 精确源" in (_s.stdout or ""),
      "rc=%s tail=%r" % (_s.returncode, (_s.stdout or "")[-180:]))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
