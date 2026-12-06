# -*- coding: utf-8 -*-
"""validation/test_breadth_sentiment_meter.py — 市场宽度 / 市场温度（本地兜底）回归测试。

被修的问题：门户实时条（`deck/live_ticker.js` 的「温度」「宽度」两条）与择时面板
（`ui_v2/pages/pitch.html` 的「市场温度」「市场宽度」「温度构成」+ 风格状态块）**未显示值**
——`/api/live/timing_dash` 的 `temp_hist` / `width_hist` / `temp_zone` / `temp_components`
恒空（供应商 `data/factorpool/output/market_snapshot_ext*.json` /
`market_emotion_temp*.json` 从未交付，且原先没有本地兜底）。

覆盖 5 层，全部可复跑（T3/T5 需 Deck 在跑，否则跳过）：

  T1 口径与 JSON 安全：`factors/policy/breadth_local.py` / `sentiment_local.py`
     · 逐日 PIT（**无前视**）：同一天的值不因"后来有更多数据"而改变
     · 数值域合法（width5/ind_breadth_60 ∈ [0,1]、temp ∈ [0,100]、
       Σ components = temp_raw − 50、参与指标权重归一化）
     · 产物 JSON **严格合法**（无 NaN/Infinity —— 浏览器 JSON.parse 会直接抛错）
  T2 双通道优先级：`deck/live_api.py::_breadth_files/_temp_files` 及 *_latest
     · 供应商优先 / 本地兜底次之 / 双空降级为 {}（通道串 "none"）
     · `breadth_meta.json` / `sentiment_meta.json` 不被当成逐日快照
     · ★滞后按**当前**交易日历实算（产物里写的 lag_days 不予采信）
  T3 页面↔接口契约：pitch.html / live_ticker.js 读的字段接口都下发；
     `missing_fields` 里不再有 temp_*/width_hist
  T4 独立来源对拍（增强项）：本地 `width5` 的底料「上涨家数」与独立来源
     `sentiment_ext.db::market_breadth_kph.rise_num`（levistock）逐日对拍
  T5 渲染（node + DOM stub）：用**真实接口载荷**跑 pitch.html 的择时面板渲染代码，
     断言 DOM 出「市场温度 xx/100」「xx%（宽度）」「本地兜底」「温度构成」——
     无浏览器自动化时这层能抓住"字段有、渲染丢"

用法：
    .venv\\Scripts\\python.exe -X utf8 validation/test_breadth_sentiment_meter.py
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
    """node 可执行（PATH → DSH HARNESS 运行时目录）；找不到返回 None（T5 跳过）。"""
    p = shutil.which("node")
    if p:
        return p
    for cand in Path(r"C:\Users\Administrator\AppData\Local\Programs\DeepSeek Harness").glob(
            "resources/runtime/*/dependencies/node/bin/node.exe"):
        return str(cand)
    return None


def _get(path, timeout=240):
    with urllib.request.urlopen(LIVE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _timing_payload():
    """(payload, 来源说明, 是否需要重启)。

    ★两层取数，把"代码坏了"与"服务没重启"区分开（本仓 8787 的 Deck 是**长驻进程**，
      `deck/live_api.py` 的改动**必须重启**才生效；静态页面则立即生效）：
      ① 先问运行中的 `/api/live/timing_dash`——它代表**用户实际看到的契约**；
      ② 若它没有 temp_hist/width_hist，则**在进程内直接调** `live_api.live_timing_dash()`
         （读的是磁盘上的最新代码）：
           · 进程内有值 → 代码是好的，只是服务未重启 ⇒ 需要重启，用进程内载荷继续跑契约/渲染断言
           · 进程内也没值 → 代码有问题 ⇒ 让断言照常失败
    """
    try:
        live = _get("/api/live/timing_dash")
    except Exception:                                             # noqa: BLE001
        live = None
    if live and live.get("temp_hist") and live.get("width_hist"):
        return live, "LIVE :8787（运行中的服务）", False
    try:
        import importlib
        import live_api as A
        importlib.reload(A)
        A._td_cache.update({"ts": 0, "data": None, "ver": None})   # 绕过 60s 缓存
        ind = A.live_timing_dash()
    except Exception as e:                                        # noqa: BLE001
        ind = {"_err": str(e)[:200]}
    if ind.get("temp_hist") and ind.get("width_hist"):
        return ind, "进程内（磁盘最新代码；运行中的 :8787 仍是旧代码）", True
    return (live if live else ind), "LIVE :8787 / 进程内均无值", False


def _noscript(s) -> bool:
    """严格 JSON：不得出现裸 NaN/Infinity（浏览器 JSON.parse 直接抛错）。"""
    for tok in ("NaN", "Infinity", "-Infinity"):
        if re.search(r"(?<![\w\"])" + re.escape(tok) + r"(?![\w\"])", s):
            return False
    return True


# ══════════════════════════════════════════════════════════════════
def test_pit_no_lookahead():
    print("\nT1 口径 · PIT 无前视 + 数值域 + JSON 安全", flush=True)
    from factors.policy import breadth_local as B
    from factors.policy import sentiment_local as S

    bcfg = B.load_config()
    scfg = S.load_config()
    if not bcfg.get("enabled", True) or not scfg.get("enabled", True):
        print("  [SKIP] breadth/sentiment enabled=false")
        return
    # 缩短窗口让测试快（口径逻辑与窗口无关；生产窗口由 config/params.yaml 决定）
    bcfg = dict(bcfg, mom_win=20, ind_mom_win=20, snapshot_days=15)
    scfg = dict(scfg, snapshot_days=15)

    full, bmeta = B.series(days=15, cfg=bcfg)
    check("T1a 宽度序列非空", len(full) > 0,
          f"{len(full)} 天 / 宇宙 {bmeta.get('n_codes')} 只 / 读 {bmeta.get('n_rows')} 行")
    if not len(full):
        return

    # ★无前视：把 end 提前 6 个交易日重算，重叠日期的值必须逐日一致
    cut = str(full.index[-7])
    early, _ = B.series(days=15, end=cut, cfg=bcfg)
    ov = [d for d in early.index if d in full.index]
    diffs = []
    for d in ov:
        a, b = early.loc[d], full.loc[d]
        for col in ("width5", "ind_breadth_60", "divergence_60", "mkt_mom60", "n_up", "n_total"):
            va, vb = a[col], b[col]
            if va != va and vb != vb:
                continue
            if va != va or vb != vb:
                diffs.append((str(d), col, va, vb))
                continue
            try:
                if abs(float(va) - float(vb)) > 1e-9:
                    diffs.append((str(d), col, va, vb))
            except Exception:                                  # noqa: BLE001
                if va != vb:
                    diffs.append((str(d), col, va, vb))
    check("T1b 宽度无前视（同日均值不随后续数据变化）", not diffs,
          f"重叠 {len(ov)} 天，差异 {diffs[:3]}")

    ok_dom = True
    for _d, row in full.iterrows():
        w, ib = row["width5"], row["ind_breadth_60"]
        if w == w and not (0.0 <= float(w) <= 1.0):
            ok_dom = False
        if ib == ib and not (0.0 <= float(ib) <= 1.0):
            ok_dom = False
        if int(row["n_up"]) > int(row["n_total"]):
            ok_dom = False
        if int(row["n_ind_up"] or 0) > int(row["n_ind"] or 0):
            ok_dom = False
    check("T1c 宽度数值域合法（width5/ind_breadth_60∈[0,1]、上涨≤有效票、动量>0行业≤行业数）", ok_dom)

    bad = [(str(d), "json") for d, row in full.iterrows()
           if not _noscript(json.dumps(B.payload(row, str(d), bmeta, bcfg), ensure_ascii=False))]
    check("T1d 宽度产物为严格 JSON（无 NaN/Infinity）", not bad, str(bad[:3]))

    s, smeta = S.series(days=15, cfg=scfg)
    check("T1e 温度序列非空", len(s) > 0, f"{len(s)} 天")
    if not len(s):
        return

    ok_t, ok_c = True, True
    detail_c = ""
    for d, row in s.iterrows():
        t = row["temp"]
        if t == t and not (0.0 <= float(t) <= 100.0):
            ok_t = False
        comps = row["components"] or {}
        if row["n_used"]:
            lhs = 50.0 + sum(float(v) for v in comps.values())
            rhs = float(row["temp_raw"])
            if abs(lhs - rhs) > 1e-6:
                ok_c = False
                detail_c = f"{d}: 50+Σcomp={lhs:.6f} vs temp_raw={rhs:.6f}"
            # 参与指标权重归一化
            w = smeta["weights"]
            tot = sum(w[k] for k in comps)
            if not comps or abs(tot - 1.0) > 1e-6:
                ok_c = False
                detail_c = f"{d}: 参与指标权重和={tot:.6f}"
        elif comps:
            ok_c = False
            detail_c = f"{d}: n_used=0 却有 components"
    check("T1f 温度 ∈ [0,100]", ok_t)
    check("T1g Σ components = temp_raw − 50 且参与指标权重归一化", ok_c, detail_c)

    bad2 = [(str(d), "json") for d, row in s.iterrows()
            if not _noscript(json.dumps(S.payload(row, str(d), smeta, scfg), ensure_ascii=False))]
    check("T1h 温度产物为严格 JSON（无 NaN/Infinity）", not bad2, str(bad2[:3]))

    # 方向：温度低 = 恐慌（zone 与 temp 单调一致）
    from factors.policy.sentiment_local import zone_of
    order = {"恐慌底部": 0, "偏冷": 1, "中性": 2, "偏热": 3, "过热": 4, "样本不足": 5}
    seq = [(float(r["temp"]), order.get(r["zone"], 9)) for _d, r in s.iterrows() if r["n_used"]]
    ok_z = True
    for i in range(1, len(seq)):
        if seq[i][0] > seq[i - 1][0] and seq[i][1] < seq[i - 1][1]:
            ok_z = False
    check("T1i 分区与温度单调一致（温度升 → 分区不变热即错）", ok_z,
          f"zone_of(10/30/50/70/90)={[zone_of(v, scfg) for v in (10, 30, 50, 70, 90)]}")

    # 字符串分区名必须能被 timing_system.py::sentiment_score 的关键字匹配到
    kws = ("恐慌底部", "偏冷", "中性", "偏热", "过热")
    zz = {zone_of(v, scfg) for v in (10, 30, 50, 70, 90)}
    check("T1j 分区名与 timing_system 映射键一致", zz.issubset(set(kws)), str(sorted(zz)))


def test_channel_priority():
    print("\nT2 双通道优先级（供应商 → 本地兜底 → 空）", flush=True)
    import live_api as A

    d, ch, fs = A._breadth_latest()
    check("T2a 宽度当前通道可用", ch in ("vendor", "local_fallback"), f"channel={ch}")
    if ch == "local_fallback":
        check("T2b 宽度本地兜底含 width5/日期",
              d.get("width5") is not None and bool(d.get("date")),
              f"date={d.get('date')} width5={d.get('width5')}")
        check("T2c 宽度本地兜底标注 source=local_fallback",
              d.get("source") == "local_fallback", str(d.get("source")))
    t, tch, _ = A._temp_latest()
    check("T2d 温度当前通道可用", tch in ("vendor", "local_fallback"), f"channel={tch}")
    if tch == "local_fallback":
        check("T2e 温度本地兜底含 temp/zone/日期",
              t.get("temp") is not None and bool(t.get("zone")) and bool(t.get("date")),
              f"date={t.get('date')} temp={t.get('temp')} zone={t.get('zone')}")
        check("T2f 温度本地兜底标注 source=local_fallback",
              t.get("source") == "local_fallback", str(t.get("source")))

    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        (p / "market_snapshot_ext_20260930.json").write_text(json.dumps({
            "date": "2026-09-30", "width5": 0.42, "ind_breadth_60": 0.31,
            "divergence_60": -0.01, "mkt_mom60": 0.02}, ensure_ascii=False), encoding="utf-8")
        (p / "market_emotion_temp_20260930.json").write_text(json.dumps({
            "date": "2026-09-30", "temp": 33.0, "zone": "偏冷",
            "components": {"宽度": -1.0}}, ensure_ascii=False), encoding="utf-8")
        (p / "breadth_meta.json").write_text("{}", encoding="utf-8")        # 干扰项
        (p / "sentiment_meta.json").write_text("{}", encoding="utf-8")      # 干扰项
        (p / "market_emotion_temp_v2.json").write_text(json.dumps({
            "date": "2026-09-30", "temp": 12.0, "zone": "恐慌底部"}, ensure_ascii=False),
            encoding="utf-8")
        ob_v, ob_l, ot_v, ot_l = (A._BREADTH_VENDOR_DIR, A._BREADTH_LOCAL_DIR,
                                  A._TEMP_VENDOR_DIR, A._TEMP_LOCAL_DIR)
        A._BREADTH_VENDOR_DIR = p
        A._TEMP_VENDOR_DIR = p
        try:
            d2, ch2, fs2 = A._breadth_latest()
            check("T2g 有供应商产物时优先供应商",
                  ch2 == "vendor" and d2.get("width5") == 0.42, f"channel={ch2}")
            check("T2h breadth_meta.json 不被当成快照", len(fs2) == 1, f"files={len(fs2)}")
            t2, tch2, tfs2 = A._temp_latest()
            # ★供应商历史命名 `market_emotion_temp_v2.json` 无 8 位日期——供应商侧通配必须放宽，
            #   否则"供应商一交付反而看不到"（本文件 T2i 专门守这条）
            check("T2i 供应商无日期的市场温度文件也被识别（v2 命名）",
                  tch2 == "vendor" and len(tfs2) >= 1, f"channel={tch2} files={len(tfs2)}")
            check("T2j sentiment_meta.json 未被当成温度快照",
                  all("sentiment_meta" not in str(x) for x in tfs2), str([Path(x).name for x in tfs2]))
        finally:
            A._BREADTH_VENDOR_DIR, A._TEMP_VENDOR_DIR = ob_v, ot_v

        # 双通道皆空 → none/{}
        A._BREADTH_VENDOR_DIR = Path(td) / "none"
        A._BREADTH_LOCAL_DIR = Path(td) / "none2"
        A._TEMP_VENDOR_DIR = Path(td) / "none"
        A._TEMP_LOCAL_DIR = Path(td) / "none3"
        try:
            d3, ch3, _ = A._breadth_latest()
            t3, tch3, _ = A._temp_latest()
            check("T2k 宽度双通道皆空 → none/{}（页面走「待生成 + 命令」分支）",
                  ch3 == "none" and d3 == {}, f"{ch3} {d3}")
            check("T2l 温度双通道皆空 → none/{}", tch3 == "none" and t3 == {}, f"{tch3} {t3}")
        finally:
            (A._BREADTH_VENDOR_DIR, A._BREADTH_LOCAL_DIR,
             A._TEMP_VENDOR_DIR, A._TEMP_LOCAL_DIR) = ob_v, ob_l, ot_v, ot_l

        # ★滞后必须按**当前**交易日历实算：产物里存的 lag_days 是"生成当天"的值，
        #   日链停跑时会永远写 0 → 页面显示"不滞后"（本仓最忌讳的静默滞后）。
        old = Path(td) / "old"
        old.mkdir()
        (old / "market_snapshot_ext_20260601.json").write_text(json.dumps({
            "date": "2026-06-01", "width5": 0.5, "lag_days": 0, "stale": False},
            ensure_ascii=False), encoding="utf-8")
        (old / "market_emotion_temp_20260601.json").write_text(json.dumps({
            "date": "2026-06-01", "temp": 50.0, "zone": "中性", "lag_days": 0, "stale": False},
            ensure_ascii=False), encoding="utf-8")
        A._BREADTH_VENDOR_DIR = Path(td) / "none"
        A._BREADTH_LOCAL_DIR = old
        A._TEMP_VENDOR_DIR = Path(td) / "none"
        A._TEMP_LOCAL_DIR = old
        try:
            d4, ch4, _ = A._breadth_latest()
            t4, tch4, _ = A._temp_latest()
            check("T2m 旧日期宽度产物被实算标记为滞后（不信任产物里存的 lag_days=0）",
                  ch4 == "local_fallback" and d4.get("stale") is True and (d4.get("lag_days") or 0) > 0,
                  f"stale={d4.get('stale')} lag={d4.get('lag_days')}")
            check("T2n 旧日期温度产物被实算标记为滞后",
                  tch4 == "local_fallback" and t4.get("stale") is True and (t4.get("lag_days") or 0) > 0,
                  f"stale={t4.get('stale')} lag={t4.get('lag_days')}")
        finally:
            (A._BREADTH_VENDOR_DIR, A._BREADTH_LOCAL_DIR,
             A._TEMP_VENDOR_DIR, A._TEMP_LOCAL_DIR) = ob_v, ob_l, ot_v, ot_l


def test_page_contract():
    print("\nT3 页面 ↔ 接口字段契约", flush=True)
    td, from_, need_restart = _timing_payload()
    if td.get("_err"):
        print(f"  ✗ 取接口载荷失败：{td['_err']}")
        FAILS.append("T3 取接口载荷失败")
        return
    if need_restart:
        print("  ⚠ 运行中的 :8787 仍是**旧代码**（长驻进程不会热加载 deck/live_api.py）"
              "→ 已改用**进程内**载荷验证契约；重启 Deck 后本层应转为 LIVE 通过", flush=True)
    print(f"  （载荷来源：{from_}）", flush=True)
    if not td.get("temp_hist"):
        check("T3a 接口下发 temp_hist（非空）", False,
              f"missing_fields={td.get('missing_fields')}")
        return
    check("T3a 接口下发 temp_hist（非空）", bool(td.get("temp_hist")),
          f"len={len(td.get('temp_hist') or [])}")
    check("T3b 接口下发 width_hist（非空）", bool(td.get("width_hist")),
          f"len={len(td.get('width_hist') or [])}")
    check("T3c 接口下发 temp_zone / temp_components",
          bool(td.get("temp_zone")) and bool(td.get("temp_components")),
          f"zone={td.get('temp_zone')} n_comp={len(td.get('temp_components') or {})}")
    check("T3d 接口下发 snapshot（ind_breadth_60/divergence_60 供风格状态块回落）",
          td.get("snapshot", {}).get("ind_breadth_60") is not None
          and td.get("snapshot", {}).get("divergence_60") is not None,
          str({k: td.get("snapshot", {}).get(k) for k in ("ind_breadth_60", "divergence_60")}))
    check("T3e 接口下发 sentiment（来源/滞后标注用）",
          td.get("sentiment", {}).get("temp") is not None, str(td.get("sentiment", {}).get("temp")))

    # live_ticker.js 读的字段
    js = (BASE / "deck/live_ticker.js").read_text(encoding="utf-8")
    for f, key in (("temp_hist", "temp_hist"), ("width_hist", "width_hist")):
        if f in js:
            check(f"T3f 门户实时条需要 {f}，接口已下发", bool(td.get(key)),
                  f"len={len(td.get(key) or [])}")

    # pitch.html 读的字段（d.sentiment / d.snapshot / d.temp_components 等）
    html = (BASE / "ui_v2/pages/pitch.html").read_text(encoding="utf-8")
    i = html.index("function loadTiming(box)")
    j = html.index("/* ── Tab 1：机会池 ── */", i)
    blk = html[i:j]
    used = sorted(set(re.findall(r"\b(?:sd|sn|cd)\.([A-Za-z_][A-Za-z0-9_]*)", blk)))
    have = {}
    have.update(td.get("sentiment") or {})
    have.update(td.get("snapshot") or {})
    have.update(td.get("crowding") or {})
    miss = [k for k in used if k not in have]
    check("T3g pitch.html 的 sd/sn/cd 字段接口都有", not miss, f"读={used} 缺={miss}")

    pend = [k for k in (td.get("missing_fields") or [])
            if k in ("temp_hist", "temp_zone", "temp_components", "width_hist")]
    check("T3h missing_fields 不再含 temp_*/width_hist（待生成标记已清除）", not pend, str(pend))


def test_cross_source():
    print("\nT4 独立来源对拍（本地宽度底料 vs levistock 官方口径）", flush=True)
    from factors.policy import breadth_local as B

    db = BASE / "data" / "cache" / "sentiment_ext.db"
    if not db.exists():
        print("  [SKIP] sentiment_ext.db 不存在（独立来源未接入）")
        return
    try:
        import sqlite3
        from data.ro_connect import connect_ro
        con = connect_ro(db, timeout=30)
        try:
            ref = {str(r[0]): (r[1], r[2]) for r in con.execute(
                "SELECT as_of, rise_num, fall_num FROM market_breadth_kph")}
        finally:
            con.close()
    except Exception as e:                                        # noqa: BLE001
        print(f"  [SKIP] 独立来源读取失败（{str(e)[:60]}）")
        return
    cfg = dict(B.load_config(), snapshot_days=15)
    s, _ = B.series(days=15, cfg=cfg)
    ov = [d for d in s.index if str(d) in ref]
    if not ov:
        print("  [SKIP] 与 levistock 无重叠交易日")
        return
    worst, worst_d, rows = 0, None, []
    for d in ov:
        mine = int(s.loc[d, "n_up"])
        theirs = int(ref[str(d)][0])
        diff = mine - theirs
        rows.append((str(d), mine, theirs, diff))
        if abs(diff) > worst:
            worst, worst_d = abs(diff), str(d)
    # 容差：两边宇宙不同（本地含北交所 343 只；levistock 为沪深口径）+ 平盘/停牌判定差异
    tol = 0.02
    rel = worst / max(1, int(s.loc[worst_d, "n_total"])) if worst_d else 0
    check("T4a 上涨家数与独立来源逐日一致（相对误差 <2%）", rel < tol,
          f"最大差 {worst} 只于 {worst_d}（相对 {rel:.3%}）；样例 {rows[-3:]}")


def test_render_dom_stub():
    print("\nT5 择时面板渲染（node + DOM stub，真实接口载荷）", flush=True)
    node = _node()
    if not node:
        print("  [SKIP] 找不到 node 可执行 → 跳过渲染层")
        return
    td, from_, need_restart = _timing_payload()
    if td.get("_err") or not td.get("temp_hist") or not td.get("width_hist"):
        print("  [SKIP] 载荷无 temp_hist/width_hist（走待生成分支）→ 跳过渲染层")
        return
    if need_restart:
        print("  ⚠ 用**进程内**载荷渲染（运行中的 :8787 未重启）", flush=True)

    html = (BASE / "ui_v2/pages/pitch.html").read_text(encoding="utf-8")
    i = html.index("function loadTiming(box)")
    j = html.index("/* ── Tab 1：机会池 ── */", i)
    widget = html[i:j]

    js = f"""
const PAYLOAD = {json.dumps(td, ensure_ascii=False)};
let box = {{ innerHTML: '', querySelectorAll() {{ return []; }}, insertAdjacentHTML() {{}} }};
global.document = {{ getElementById(id) {{ return box; }}, querySelectorAll() {{ return []; }} }};
global.LW = {{ api: {{ get(p) {{
  if (p === '/api/live/timing_dash') return Promise.resolve(PAYLOAD);
  return Promise.reject(new Error('skip'));
}} }} }};
const R = {{
  esc(s) {{ return String(s == null ? '' : s); }},
  _f(v, dv) {{ return v == null || v === '' ? (dv != null ? dv : '—') : String(v); }},
  stripEmoji(s) {{ return String(s == null ? '' : s); }},
  dimColor(k) {{ return '#888'; }},
  styleColor(k) {{ return '#888'; }},
  spark() {{ return ''; }},
  countUp() {{}},
}};
{html[html.index("  function renderRotation(rc)"):j].replace("function loadTiming(box)", "function _loadTiming(box)")}
setTimeout(() => {{
  try {{
    _loadTiming(box);
  }} catch (e) {{
    console.log(JSON.stringify({{ ok: false, miss: ['渲染抛异常'], err: String(e && e.stack || e).slice(0, 400) }}));
    return;
  }}
  setTimeout(() => {{
    const h = box.innerHTML;
    const temp = PAYLOAD.temp_hist[PAYLOAD.temp_hist.length - 1];
    const width = PAYLOAD.width_hist[PAYLOAD.width_hist.length - 1];
    const want = [String(temp) + '/100',
                  (width * 100).toFixed(0) + '%',
                  PAYLOAD.temp_zone,
                  PAYLOAD.sentiment.source === 'vendor' ? '供应商' : '本地兜底',
                  '温度构成',
                  '市场宽度'];
    const miss = want.filter(w => h.indexOf(w) < 0);
    console.log(JSON.stringify({{ ok: miss.length === 0 && h.length > 500, miss, len: h.length,
                                  head: h.slice(0, 300) }}));
  }}, 60);
}}, 30);
"""
    with tempfile.TemporaryDirectory() as td_:
        f = Path(td_) / "render.mjs"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90)
    out = (r.stdout or "").strip().splitlines()
    got = None
    for line in reversed(out):
        try:
            got = json.loads(line)
            break
        except Exception:                                          # noqa: BLE001
            continue
    if got is None:
        check("T5a 面板渲染无运行时异常", False, (r.stderr or r.stdout or "")[-300:])
        return
    check("T5a 面板渲染无运行时异常", True)
    check("T5b DOM 含温度/宽度/分区/来源标注/温度构成", got["ok"], str(got.get("miss")))
    if not got["ok"]:
        print("      DOM 头部：" + str(got.get("head") or got.get("err") or "")[:280], flush=True)


def test_render_ticker():
    """T6 门户实时条渲染（node + DOM stub）：用户报障的另一半（`deck/live_ticker.js` 的
    「温度」「宽度」两条）——用**真实接口载荷**跑 `renderBar`，断言 DOM 出真实数字而不是 `—`。"""
    print("\nT6 门户实时条渲染（node + DOM stub，真实接口载荷）", flush=True)
    node = _node()
    if not node:
        print("  [SKIP] 找不到 node 可执行 → 跳过渲染层")
        return
    td, from_, need_restart = _timing_payload()
    if td.get("_err") or not td.get("temp_hist") or not td.get("width_hist"):
        print("  [SKIP] 载荷无 temp_hist/width_hist（走待生成分支）→ 跳过渲染层")
        return
    try:
        pd = _get("/api/live/portal_dash") if not need_restart else {}
    except Exception:                                             # noqa: BLE001
        pd = {}
    if need_restart:
        print("  ⚠ 用**进程内**载荷渲染（运行中的 :8787 未重启）", flush=True)

    js = (BASE / "deck/live_ticker.js").read_text(encoding="utf-8")
    harness = f"""
const TD = {json.dumps(td, ensure_ascii=False)};
const PD = {json.dumps(pd, ensure_ascii=False)};
const bar = {{ innerHTML: '', addEventListener() {{}}, querySelectorAll() {{ return []; }} }};
global.document = {{ querySelectorAll(sel) {{ return sel === '.lt-bar' ? [bar] : []; }} }};
global.fetch = (u) => Promise.resolve({{ json: () => Promise.resolve(
  String(u).indexOf('timing_dash') >= 0 ? TD : PD) }});
{js}
setTimeout(() => {{
  const h = bar.innerHTML;
  const temp = TD.temp_hist[TD.temp_hist.length - 1];
  const width = TD.width_hist[TD.width_hist.length - 1];
  // ★2026-11-07 断言口径校正：deck/live_ticker.js:55 用 `temp.toFixed(1) + '/100'` 渲染，
  //   而原断言用载荷原值 String(temp)（如 28.85）去比对 ⇒ 只要载荷是两位小数就必然假红。
  //   期望值改为**同一渲染口径**（toFixed(1)），断言强度不变（仍要求真实数字 + 来源标注）。
  const want = ['温度', Number(temp).toFixed(1) + '/100', '宽度', (width * 100).toFixed(0) + '%',
                '本地兜底', '市场宽度 width5'];
  const miss = want.filter(w => h.indexOf(w) < 0);
  const dash = (h.match(/<span class="lt-val"[^>]*>—<\\/span>/g) || []).length;
  console.log(JSON.stringify({{ ok: miss.length === 0, miss, dash, len: h.length }}));
  process.exit(0);   // ★live_ticker.js 里有 setInterval(30s/3s) 会吊住事件循环 ⇒ 断言后主动退出
}}, 120);
"""
    with tempfile.TemporaryDirectory() as td_:
        f = Path(td_) / "ticker.mjs"
        f.write_text(harness, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90)
    got = None
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            got = json.loads(line)
            break
        except Exception:                                          # noqa: BLE001
            continue
    if got is None:
        check("T6a 实时条渲染无运行时异常", False, (r.stderr or r.stdout or "")[-300:])
        return
    check("T6a 实时条渲染无运行时异常", True)
    check("T6b DOM 含温度/宽度真实数字 + 来源标注（不再是 '—'）", got["ok"], str(got.get("miss")))
    check("T6c 实时条无残留 '—' 占位（温度/宽度/拥挤度/择时均有值）",
          got.get("dash", 9) == 0, f"残留 '—' 数={got.get('dash')}")


if __name__ == "__main__":
    print("=" * 78)
    test_pit_no_lookahead()
    test_channel_priority()
    test_page_contract()
    test_cross_source()
    test_render_dom_stub()
    test_render_ticker()
    print("=" * 78)
    if FAILS:
        print(f"市场宽度/温度（本地兜底）：FAIL（{len(FAILS)} 项）")
        for f in FAILS:
            print("  ✗", f)
        sys.exit(1)
    print("市场宽度/温度（本地兜底）：PASS（口径 PIT / JSON 安全 / 双通道 / 页面契约 / 对拍 / 渲染 全部通过）")
