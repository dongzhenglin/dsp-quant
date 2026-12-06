# -*- coding: utf-8 -*-
r"""validation/test_live_weights.py — ★R367 组：因子「加权结果」实战权重必须真的生效

为什么有这一组（2026-11-18 业主报障）
-------------------------------------
业主原话：「加权结果（回测排名 × 实战排名 · 前 30）实战权重未生效（样本不足）⇒ 此表的
『综合分』数学上恒等于回测排名，尚未发生融合…现状：600 行里没有一行 live_eff>0。」

现场（2026-11-18 15:2x 实测）：
  · `evidence_weights.live_w = 0.0`（2026-10-04 建表时的默认值，备注「数据积累后调高」）；
  · `factor_agg` 已有 8 行、按 `alias_of` 归并后 **3 个因子有样本**（f_score 55 / bp 30 /
    drawdown60 15，门槛 20）；即**样本已够，是配置关掉了加权**；
  · `live_db_view` 只透传 `ranking/config`、**没有透传 `live_state`** ⇒ data.html 的
    `d.live_state` 恒 undefined ⇒ 页面无论 live_w=0 还是样本不足都渲染成「样本不足」。
    ⇒ 归因错了，读者以为是样本问题，实际是配置 + 接线问题。

修法：
  ① `live_db_view` 透传 `live_state`/`weights_source`；
  ② `evidence_weights.live_w` 0 → **0.4**（样本达门槛；`build_market_kb.py` 默认同步）；
  ③ `live_state.reason` 区分「配置关闭但样本已够 / 样本不足」，页面按 mode 分支；
  ④ 页面在生效时列出**已融合的因子**（回测#→综合#），前 30 不含它们时也不误判"没融合"。

断言：
  A1 生产 `evidence_weights.live_w > 0`；`build_market_kb.py` 默认值 > 0（新建库同样生效）
  A2 `live_factor_ranking()`：mode=on、n_eff>0、max_n_pitch≥门槛；融合行 composite≠bt_rank
  B1 `live_db_view()` 必须带 `live_state`（且 mode 与 ranking 一致）——原缺陷的固化
  B2 页面接线：读 `d.live_state`、区分 `mode==="off"` 与 `insufficient`、生效时列出融合因子
  C1 反证：页面/后端仍保留「配置关闭 / 样本不足」两条分支（不能只留一条把两者混为一谈）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_live_weights.py
"""
import io
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
if str(BASE / "deck") not in sys.path:
    sys.path.insert(0, str(BASE / "deck"))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R367 组：因子实战加权 ==")
import live_api                                                 # noqa: E402

print("-- A 权重与融合 --")
_lw = None
try:
    _con = sqlite3.connect("file:%s?mode=ro" % str(BASE / "data" / "cache" / "unified.db").replace("\\", "/"),
                           uri=True)
    _row = _con.execute("SELECT value FROM evidence_weights WHERE key='live_w'").fetchone()
    _con.close()
    _lw = float(_row[0]) if _row else None
except Exception:
    _lw = None
_build = io.open(BASE / "data" / "build_market_kb.py", encoding="utf-8", errors="replace").read()
check("A1 生产 evidence_weights.live_w > 0，且 build_market_kb.py 默认值 > 0（新建库同样生效）",
      _lw is not None and _lw > 0 and '("live_w", 0.4' in _build,
      "db.live_w=%s build_default_ok=%s" % (_lw, '("live_w", 0.4' in _build))

_r = live_api.live_factor_ranking()
_ls = _r.get("live_state") or {}
_fused = [x for x in (_r.get("ranking") or []) if (x.get("live_eff") or 0) > 0]
_bad = [x["factor"] for x in _fused if float(x.get("composite")) == float(x.get("bt_rank"))]
check("A2 ranking：mode=on、n_eff>0、max_n_pitch≥门槛；融合行 composite≠bt_rank",
      _r.get("ok") is True and _ls.get("mode") == "on" and int(_ls.get("n_eff_pos") or 0) > 0
      and int(_ls.get("max_n_pitch") or 0) >= float(_ls.get("min_live_samples") or 0)
      and bool(_fused) and not _bad,
      "mode=%s n_eff=%s max_np=%s fused=%s bad=%s"
      % (_ls.get("mode"), _ls.get("n_eff_pos"), _ls.get("max_n_pitch"),
         [(x["factor"], x["bt_rank"], x["composite"], x["live_eff"]) for x in _fused], _bad))

print("-- B 接线 --")
_dv = live_api.live_db_view()
_dls = _dv.get("live_state") or {}
check("B1 live_db_view 透传 live_state（原缺陷：d.live_state 恒 undefined ⇒ 页面误报样本不足）",
      bool(_dls) and _dls.get("mode") == _ls.get("mode")
      and len([x for x in (_dv.get("ranking") or []) if (x.get("live_eff") or 0) > 0]) == len(_fused),
      "db_view.live_state=%s fused=%d" % (_dls.get("mode"),
                                         len([x for x in (_dv.get("ranking") or []) if (x.get("live_eff") or 0) > 0])))

_page = io.open(BASE / "ui_v2" / "pages" / "data.html", encoding="utf-8", errors="replace").read()
check("B2 页面接线：读 d.live_state + 区分 off/insufficient + 生效时列出融合因子",
      "d.live_state" in _page and 'ls.mode === "off"' in _page
      and 'ls.mode === "insufficient"' in _page and "实战加权已生效" in _page
      and "fused" in _page,
      "off=%s insuff=%s fused_block=%s" % ('ls.mode === "off"' in _page,
                                           'ls.mode === "insufficient"' in _page,
                                           "实战加权已生效" in _page))

print("-- C 反证：两条分支都还在 --")
_la = io.open(BASE / "deck" / "live_api.py", encoding="utf-8", errors="replace").read()
check("C1 后端/页面仍保留「配置关闭」与「样本不足」两个分支（不能混为一谈）",
      "配置显式关闭实战加权" in _la and "样本不足" in _la
      and "已达门槛" in _la and "未达门槛" in _la)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
