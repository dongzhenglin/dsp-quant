# -*- coding: utf-8 -*-
r"""validation/factor_chain/report.py — 五阶段汇总报告（因子链回测总报告）

把 `output/factor_chain/reports/` 下五个阶段的最新产物合并成**一份**总报告
（`因子链回测总报告_<ts>.md` + `.json`），供「因子」页与「工厂」页互链引用，
也是整合关联的**数据出口**（`/api/live/factor_chain` 直接读这个 JSON）。

## 复算
    & $py -X utf8 validation\factor_chain\cli.py report
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from validation.factor_chain.common import (OUT_DIR, REPORT_DIR, STORE_DIR, ensure_dirs,  # noqa: E402
                                            now_ts, save_json, save_markdown)

STAGES = [("stage1", "数据体检", "stage1_audit_latest.json"),
          ("stage2", "因子计算与存储", None),          # manifest 在 store/
          ("stage3", "IC 分析与分层回测", "stage3_ic_latest.json"),
          ("stage4", "全量数据回测", "stage4_backtest_latest.json"),
          ("stage5", "样本外验证与过拟合检测", "stage5_oos_latest.json")]


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return None


def run(progress=print) -> dict:
    ensure_dirs()
    t0 = time.time()
    data = {}
    for key, name, fn in STAGES:
        if fn is None:
            p = STORE_DIR / "manifest.json"
        else:
            p = REPORT_DIR / fn
        data[key] = {"name": name, "file": str(p.relative_to(BASE)), "exists": p.exists(),
                     "body": _load(p) if p.exists() else None}
    have = [k for k, v in data.items() if v["exists"]]
    out = {
        "ok": bool(have), "ts": now_ts(),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stages": {k: {"name": v["name"], "file": v["file"], "exists": v["exists"]}
                   for k, v in data.items()},
        "n_stages": len(have),
        "summary": _summary(data),
        "output_dir": str(OUT_DIR.relative_to(BASE)),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    # 完整正文一并落盘（供 /api/live/factor_chain 一次取全）
    full = dict(out)
    full["detail"] = {k: v["body"] for k, v in data.items()}
    p1 = save_json(full, REPORT_DIR / f"因子链回测总报告_{out['ts']}.json")
    save_json(full, REPORT_DIR / "factor_chain_latest.json")
    md = render_md(data, out)
    save_markdown(md, REPORT_DIR / f"因子链回测总报告_{out['ts']}.md")
    save_markdown(md, OUT_DIR / "因子链回测总报告.md")
    progress(f"[report] 汇总 {len(have)}/5 阶段 → {p1}")
    return {"ok": True, "path": p1, "n_stages": len(have), "summary": out["summary"]}


def _summary(d: dict) -> dict:
    s = {}
    a = (d.get("stage1") or {}).get("body") or {}
    if a:
        s["audit"] = {"health": a.get("health"), "pass": a.get("n_pass"),
                      "warn": a.get("n_warn"), "fail": a.get("n_fail"),
                      "blocked": a.get("blocked")}
    m = (d.get("stage2") or {}).get("body") or {}
    if m:
        s["store"] = {"n_factors": m.get("n_factors"), "n_alpha191": m.get("n_alpha191"),
                      "n_factory": m.get("n_factory"), "n_anchor": m.get("n_anchor"),
                      "n_constant": m.get("n_constant"),
                      "panel_days": (m.get("panel") or {}).get("days"),
                      "panel_codes": (m.get("panel") or {}).get("codes")}
    ic = (d.get("stage3") or {}).get("body") or {}
    if ic:
        s["ic"] = {"n_factors": ic.get("n_factors"), "n_selected": ic.get("n_selected"),
                   "n_rejected": ic.get("n_rejected"),
                   "selected": (ic.get("selected") or [])[:20],
                   "reject_reasons": ic.get("rejected_summary")}
    bt = (d.get("stage4") or {}).get("body") or {}
    if bt:
        s["backtest"] = {"n": bt.get("n"), "n_valid": bt.get("n_valid"),
                         "n_observe": bt.get("n_observe"), "n_invalid": bt.get("n_invalid"),
                         "window": bt.get("window"),
                         "top": [{"factor": r.get("factor"), "sharpe": r.get("sharpe"),
                                  "annual_return": r.get("annual_return"),
                                  "verdict": r.get("verdict")}
                                 for r in (bt.get("ranked") or [])[:10]]}
    oo = (d.get("stage5") or {}).get("body") or {}
    if oo:
        s["oos"] = {"n_factors": oo.get("n_factors"),
                    "n_likely_real": oo.get("n_likely_real"),
                    "n_fails_oos": oo.get("n_fails_oos"),
                    "n_likely_overfit": oo.get("n_likely_overfit"),
                    "independent_directions": (oo.get("independent_directions") or {}).get(
                        "n_independent"),
                    "n_tested_directions": (oo.get("independent_directions") or {}).get(
                        "n_tested"),
                    "wf_test_icir_mean": (oo.get("walk_forward") or {}).get("test_icir_mean"),
                    "wf_train_icir_mean": (oo.get("walk_forward") or {}).get("train_icir_mean"),
                    "rc_p_value": (oo.get("whites_reality_check") or {}).get("p_value")}
    return s


def render_md(d: dict, out: dict) -> str:
    s = out["summary"]
    L = [f"# 因子链回测总报告（{out['generated_at']}）", "",
         "> 五阶段（方案 §一）：**数据体检 → 因子计算与存储 → IC/分层回测 → 全量回测 → "
         "样本外验证与过拟合检测**。", "",
         "> 同一块面板、同一口径上同时评估「因子」（alpha191 / 内部因子池）与「工厂」"
         "（AlphaGPT 蒸馏公式候选）—— 这是两个页面整合关联的数据基础。", "",
         f"阶段齐备：**{out['n_stages']}/5**", "",
         "| 阶段 | 产物 | 状态 |", "|---|---|---|"]
    for k, v in d.items():
        L.append(f"| {k} {v['name']} | `{v['file']}` | {'✅' if v['exists'] else '❌ 未跑'} |")
    L += [""]
    if "audit" in s:
        a = s["audit"]
        L += ["## 阶段一 · 数据体检", "",
              f"健康度 **{a['health']}** / PASS {a['pass']} · WARN {a['warn']} · FAIL {a['fail']}"
              f"{'（**存在 FAIL ⇒ 后续结论须标注「数据未过检」**）' if a['fail'] else ''}", ""]
    if "store" in s:
        t = s["store"]
        L += ["## 阶段二 · 因子计算与存储", "",
              f"面板 {t.get('panel_days')} 交易日 × {t.get('panel_codes')} 只；"
              f"可存因子 **{t.get('n_factors')}**（alpha191 {t.get('n_alpha191')} / "
              f"工厂 {t.get('n_factory')} / 锚点 {t.get('n_anchor')}），常量剔除 "
              f"{t.get('n_constant')}", ""]
    if "ic" in s:
        t = s["ic"]
        L += ["## 阶段三 · IC 分析与分层回测", "",
              f"评估 {t.get('n_factors')} 因子 → 入选 **{t.get('n_selected')}** / "
              f"淘汰 {t.get('n_rejected')}", "",
              f"淘汰原因分布：`{json.dumps(t.get('reject_reasons') or {}, ensure_ascii=False)}`", ""]
        if t.get("selected"):
            L += ["入选（前 20）：" + ", ".join(f"`{x}`" for x in t["selected"]), ""]
    if "backtest" in s:
        t = s["backtest"]
        L += ["## 阶段四 · 全量数据回测", "",
              f"窗口 {t.get('window')}；✅{t.get('n_valid')} / 🟡{t.get('n_observe')} / "
              f"❌{t.get('n_invalid')}", "",
              "| 因子 | 年化 | 夏普 | 判定 |", "|---|---:|---:|---|"]
        for r in t.get("top") or []:
            ann = r.get("annual_return")
            sh = r.get("sharpe")
            L.append(f"| `{r['factor']}` | "
                     f"{'—' if ann is None else format(float(ann) * 100, '+.2f') + '%'} | "
                     f"{'—' if sh is None else format(float(sh), '.2f')} | "
                     f"{r.get('verdict')} |")
        L.append("")
    if "oos" in s:
        t = s["oos"]
        L += ["## 阶段五 · 样本外验证与过拟合检测", "",
              f"Walk-Forward：训练 ICIR {t.get('wf_train_icir_mean')} → "
              f"**测试 ICIR {t.get('wf_test_icir_mean')}**", "",
              f"OverfitGuard：LIKELY_REAL **{t.get('n_likely_real')}** / "
              f"FAILS_OUT_OF_SAMPLE **{t.get('n_fails_oos')}** / "
              f"LIKELY_OVERFIT **{t.get('n_likely_overfit')}**", "",
              f"独立方向：测试 {t.get('n_tested_directions')} → 独立 "
              f"**{t.get('independent_directions')}**；"
              f"White's Reality Check p = {t.get('rc_p_value')}", ""]
    L += ["## 结论纪律", "",
          "- 「全灭」是有效输出（方案 §6.2）：0 个因子通过全部检验 = 当前搜索空间无可上线因子；",
          "- 「数据体检 FAIL」必须与 IC/回测结论**同页**展示，不得只展示好看的 IC；",
          "- IC 口径（收盘→N 日收盘）与组合层口径（T+1 开盘）**分列不相加**；",
          "- 「因子」页与「工厂」页互链的数据出口 = `output/factor_chain/reports/"
          "factor_chain_latest.json`。", ""]
    return "\n".join(L)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = run()
    print(json.dumps({"ok": r["ok"], "n_stages": r["n_stages"]}, ensure_ascii=False))
