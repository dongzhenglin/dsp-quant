# -*- coding: utf-8 -*-
"""validation/test_crowding_meter.py — 市场拥挤度仪表（本地兜底）回归测试。

覆盖 4 层，全部可复跑、无网络依赖（除 LIVE 契约一项，Deck 没起则跳过）：

  T1 口径与 JSON 安全：`factors/policy/crowding_local.py::series/payload`
     · 逐日 PIT（**无前视**）：同一天的值不因"后来有更多数据"而改变
     · 数值域合法（mkt/pctile ∈ [0,1]、n_crowded ≤ n_stocks、回填占比 ∈ [0,1]）
     · 产物 JSON **严格合法**（无 NaN/Infinity —— 浏览器 JSON.parse 会直接抛错）
  T2 双通道优先级：`deck/live_api.py::_crowding_files/_crowding_latest`
     · 供应商优先 / 本地兜底次之 / 双空降级为 {}（通道串为 "none"）
     · `crowding_meta.json` 不会被当成逐日快照
  T3 页面↔接口契约：factors.html / pitch.html / live_ticker.js 读的字段接口都下发
  T4 仪表渲染（node + DOM stub）：用**真实接口载荷**跑仪表渲染代码，断言 DOM 里出现
     拥挤度分位 / 来源标注（本机无浏览器自动化时，这层能抓住 "字段有、渲染丢"）

用法：
    .venv\\Scripts\\python.exe -X utf8 validation/test_crowding_meter.py
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "deck"))

LIVE = "http://127.0.0.1:8787"
FAILS = []


def check(name, cond, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        FAILS.append(name)


def _node():
    """node 可执行（PATH → DSH HARNESS 运行时目录）；找不到返回 None（T4 跳过）。"""
    p = shutil.which("node")
    if p:
        return p
    for cand in Path(r"C:\Users\Administrator\AppData\Local\Programs\DeepSeek Harness").glob(
            "resources/runtime/*/dependencies/node/bin/node.exe"):
        return str(cand)
    return None


def _get(path, timeout=180):
    with urllib.request.urlopen(LIVE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ══════════════════════════════════════════════════════════════════
def test_pit_no_lookahead():
    print("\nT1 口径 · PIT 无前视 + JSON 安全", flush=True)
    from factors.policy import crowding_local as C

    cfg = C.load_config()
    if not cfg.get("enabled", True):
        print("  [SKIP] crowding.enabled=false")
        return
    # 用短窗口让本测试快（口径逻辑与窗口无关；缺省窗口 252 由生成器与审计覆盖）
    cfg = dict(cfg, window=60, min_periods=30, snapshot_days=20)

    full, meta = C.series(days=20, cfg=cfg)
    if not len(full):
        check("拥挤度序列非空", False, "bars.db 无可用换手率")
        return
    check("拥挤度序列非空", len(full) >= 1 and int(meta.get("n_codes") or 0) > 0,
          f"{len(full)} 天 / 宇宙 {meta['n_codes']} 只")

    # ★无前视：把 end 提前 8 个交易日重算，重叠日期的值必须逐日一致。
    #   容差 1e-9：两次运行的**列集合**不同（窗口起点不同 → 新股列数不同），
    #   pandas 按列求和的分组顺序随之变化，末位有 1e-16 级舍入差——那不是前视
    #   （真前视会带来 1e-2 量级的改变）。
    cut = str(full.index[-9])
    early, _ = C.series(days=20, end=cut, cfg=cfg)
    ov = [d for d in early.index if d in full.index]
    diffs = []
    for d in ov:
        a, b = early.loc[d], full.loc[d]
        for col in ("crowding_mkt", "crowding_pctile_252", "n_crowded_stocks", "n_stocks"):
            va, vb = a[col], b[col]
            if va != va and vb != vb:                              # NaN 视为相等
                continue
            if va != va or vb != vb:
                diffs.append((str(d), col, va, vb))
            elif abs(float(va) - float(vb)) > 1e-9:
                diffs.append((str(d), col, va, vb))
    check("T1a 无前视（同日均值不随后续数据变化）", not diffs,
          f"重叠 {len(ov)} 天，差异 {diffs[:3]}")

    ok_dom = True
    for d, row in full.iterrows():
        if not (0.0 <= float(row["crowding_mkt"]) <= 1.0):
            ok_dom = False
        p = row["crowding_pctile_252"]
        if p == p and not (0.0 <= float(p) <= 1.0):
            ok_dom = False
        if int(row["n_crowded_stocks"]) > int(row["n_stocks"]):
            ok_dom = False
        if int(row["n_imputed"]) > int(row["n_stocks"]):
            ok_dom = False
    check("T1b 数值域合法（mkt/pctile∈[0,1]、拥挤≤有效票、回填≤有效票）", ok_dom)

    # 严格 JSON：NaN/Infinity 是非法 JSON（浏览器 JSON.parse 直接抛错）
    bad = []
    for d, row in full.iterrows():
        s = json.dumps(C.payload(row, str(d), meta, cfg), ensure_ascii=False)
        for tok in ("NaN", "Infinity", "-Infinity"):
            if re.search(r"(?<![\w\"])" + tok + r"(?![\w\"])", s):
                bad.append((str(d), tok))
    check("T1c 产物为严格 JSON（无 NaN/Infinity）", not bad, str(bad[:3]))

    # 回填元数据自洽
    if full["n_imputed"].sum() > 0:
        m = full[full["n_imputed"] > 0]
        r = (m["n_imputed"] / m["n_stocks"])
        check("T1d 回填占比 = n_imputed/n_stocks", bool(((r - m["imputed_ratio"]).abs() < 1e-9).all()),
              f"回填日 {len(m)} 个")


def test_channel_priority():
    print("\nT2 双通道优先级（供应商 → 本地兜底 → 空）", flush=True)
    import live_api as A

    d, ch, fs = A._crowding_latest()
    check("T2a 当前通道可用", ch in ("vendor", "local_fallback"), f"channel={ch}")
    if ch == "local_fallback":
        check("T2b 本地兜底含分位/日期", d.get("pctile") is not None and bool(d.get("date")),
              f"date={d.get('date')} pctile={d.get('pctile')}")
        check("T2c 本地兜底标注 source=local_fallback", d.get("source") == "local_fallback",
              str(d.get("source")))

    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "crowding_20260930.json").write_text(json.dumps({
            "date": "2026-09-30", "crowding_mkt": 0.9, "crowding_pctile_252": 0.77,
            "zone": "偏高", "n_crowded_stocks": 100}, ensure_ascii=False), encoding="utf-8")
        (t / "crowding_meta.json").write_text("{}", encoding="utf-8")     # 干扰项
        old_v, old_l = A._CROWD_VENDOR_DIR, A._CROWD_LOCAL_DIR
        A._CROWD_VENDOR_DIR = t
        try:
            d2, ch2, fs2 = A._crowding_latest()
            check("T2d 有供应商产物时优先供应商", ch2 == "vendor" and d2.get("pctile") == 0.77,
                  f"channel={ch2} pctile={d2.get('pctile')}")
            check("T2e crowding_meta.json 不被当成快照", len(fs2) == 1, f"files={len(fs2)}")
        finally:
            A._CROWD_VENDOR_DIR = old_v
        A._CROWD_VENDOR_DIR = Path(td) / "none"
        A._CROWD_LOCAL_DIR = Path(td) / "none2"
        try:
            d3, ch3, _ = A._crowding_latest()
            check("T2f 双通道皆空 → none/{}（页面走「待生成 + 命令」分支）",
                  ch3 == "none" and d3 == {}, f"{ch3} {d3}")
        finally:
            A._CROWD_VENDOR_DIR, A._CROWD_LOCAL_DIR = old_v, old_l

        # T2g ★滞后必须按**当前**交易日历实算：产物里存的 lag_days 是"生成当天"的值，
        #     日链停跑时会永远写 0 → 页面显示"不滞后"（本仓最忌讳的静默滞后）。
        old_file = Path(td) / "old"
        old_file.mkdir()
        (old_file / "crowding_20260601.json").write_text(json.dumps({
            "date": "2026-06-01", "crowding_mkt": 0.5, "crowding_pctile_252": 0.5,
            "zone": "中性", "n_crowded_stocks": 10,
            "lag_days": 0, "stale": False}, ensure_ascii=False), encoding="utf-8")
        A._CROWD_VENDOR_DIR = Path(td) / "none"
        A._CROWD_LOCAL_DIR = old_file
        try:
            d4, ch4, _ = A._crowding_latest()
            check("T2g 旧日期的本地产物被实算标记为滞后（不信任产物里存的 lag_days=0）",
                  ch4 == "local_fallback" and d4.get("stale") is True and (d4.get("lag_days") or 0) > 0,
                  f"channel={ch4} stale={d4.get('stale')} lag={d4.get('lag_days')}")
        finally:
            A._CROWD_VENDOR_DIR, A._CROWD_LOCAL_DIR = old_v, old_l


def test_page_contract():
    print("\nT3 页面 ↔ 接口字段契约", flush=True)
    try:
        fd = _get("/api/live/factor_dash")
        td = _get("/api/live/timing_dash")
    except Exception as e:                                        # noqa: BLE001
        print(f"  [SKIP] Deck 未响应（{str(e)[:60]}）→ 跳过 LIVE 契约项")
        return
    have_fd = set((fd.get("crowding") or {}).keys())
    have_td = set((td.get("crowding") or {}).keys())

    def used(rel, marker, var):
        txt = (BASE / rel).read_text(encoding="utf-8")
        blk = txt[txt.index(marker):][:2600]
        return sorted(set(re.findall(r"\b" + var + r"\.([A-Za-z_][A-Za-z0-9_]*)", blk)))

    uf = used("ui_v2/pages/factors.html", "var c = d.crowding", "c")
    up = used("ui_v2/pages/pitch.html", "var cd = d.crowding", "cd")
    check("T3a factors.html 读的字段接口都有", all(k in have_fd for k in uf),
          f"读={uf} 缺={[k for k in uf if k not in have_fd]}")
    check("T3b pitch.html 读的字段接口都有", all(k in have_td for k in up),
          f"读={up} 缺={[k for k in up if k not in have_td]}")
    js = (BASE / "deck/live_ticker.js").read_text(encoding="utf-8")
    if "crowd_hist" in js:
        check("T3c 门户实时条需要 crowd_hist，接口已下发",
              bool(td.get("crowd_hist")), f"len={len(td.get('crowd_hist') or [])}")
    pend = [k for k in (td.get("missing_fields") or []) if k in ("crowding", "crowd_hist")]
    check("T3d missing_fields 不再含 crowding/crowd_hist（待生成标记已清除）", not pend, str(pend))


def test_render_dom_stub():
    print("\nT4 仪表渲染（node + DOM stub，真实接口载荷）", flush=True)
    node = _node()
    if not node:
        print("  [SKIP] 找不到 node 可执行 → 跳过渲染层")
        return
    try:
        fd = _get("/api/live/factor_dash")
    except Exception as e:                                        # noqa: BLE001
        print(f"  [SKIP] Deck 未响应（{str(e)[:60]}）→ 跳过渲染层")
        return
    if not fd.get("crowding"):
        print("  [SKIP] 接口无 crowding（走待生成分支）→ 跳过渲染层")
        return

    html = (BASE / "ui_v2/pages/factors.html").read_text(encoding="utf-8")
    i = html.index("LW.api.get('/api/live/factor_dash').then(function (d) {")
    j = html.index("}).catch(function () {});", i) + len("}).catch(function () {});")
    widget = html[i:j]

    js = f"""
const PAYLOAD = {json.dumps(fd, ensure_ascii=False)};
let box = {{ innerHTML: '' }};
global.document = {{ getElementById(id) {{ return box; }} }};
global.LW = {{ api: {{ get(p) {{ return Promise.resolve(PAYLOAD); }} }} }};
const R = {{
  esc(s) {{ return String(s == null ? '' : s); }},
  _f(v, dv) {{ return v == null || v === '' ? (dv != null ? dv : '—') : String(v); }},
}};
function stripEmoji(s) {{ return String(s == null ? '' : s); }}
{widget}
setTimeout(() => {{
  const h = box.innerHTML;
  const want = [(PAYLOAD.crowding.pctile * 100).toFixed(1) + '%',
                PAYLOAD.crowding.date, String(PAYLOAD.crowding.n_crowded),
                PAYLOAD.crowding.source === 'vendor' ? '供应商交付' : '本地兜底'];
  const miss = want.filter(w => !h.includes(w));
  console.log(JSON.stringify({{ ok: miss.length === 0, miss, html: h.slice(0, 400) }}));
}}, 30);
"""
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "render.mjs"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    out = (r.stdout or "").strip().splitlines()
    got = None
    for line in reversed(out):
        try:
            got = json.loads(line)
            break
        except Exception:                                          # noqa: BLE001
            continue
    if got is None:
        check("T4a 仪表渲染无运行时异常", False, (r.stderr or r.stdout or "")[-200:])
        return
    check("T4a 仪表渲染无运行时异常", True)
    check("T4b DOM 含分位/日期/拥挤股数/来源标注", got["ok"], str(got.get("miss")))
    print("      渲染结果：" + (got.get("html") or "")[:200], flush=True)


if __name__ == "__main__":
    print("=" * 78)
    test_pit_no_lookahead()
    test_channel_priority()
    test_page_contract()
    test_render_dom_stub()
    print("=" * 78)
    if FAILS:
        print(f"市场拥挤度仪表：FAIL（{len(FAILS)} 项）")
        for f in FAILS:
            print("  ✗", f)
        sys.exit(1)
    print("市场拥挤度仪表：PASS（口径 PIT / JSON 安全 / 双通道 / 页面契约 / 渲染 全部通过）")
