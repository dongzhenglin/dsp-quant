# -*- coding: utf-8 -*-
"""validation/stress_decide_api.py — /api/decide 压力/契约测试（2026-09-25 重写：数据无关 + 生产写保护）

原版（重写前）的三个问题：
  1) **惰性断言**：C2 组把「生产此刻处于非防御期」当断言前提（实例测生产 timing score=31.2
     仍在防御期）→ 原 C2e「恢复正常期 revalue 放行 → 200」**改动前后都必挂**，且一旦变红
     无法区分「真回归」还是「又踩了生产瞬时状态」，等于废掉 C 组的告警能力。
  2) 硬编码 `URL = http://127.0.0.1:8787/api/decide`，无法指向测试实例。
  3) 直接打生产实例并**真实写/撤决策记录**（污染 `logs/deck_decisions_*.json`），且 buy 会触发
     后台持仓/远期池联动 → 连带写生产 `logs/portfolio.json`、`logs/pitch_track_pool_*.json`。

现设计（四组，语义与安全性写明）：
  · A 组｜L0 门控契约（**进程内**直调 `deck_server._l0_gate`，OUTPUT/LOGS 指向临时目录）：
    **数据无关** —— 每个场景的择时分数与候选池都由本脚本自己造；期望值取自 `_l0_gate` 的
    真实契约（`deck/deck_server.py::_l0_gate` docstring + `_audit/verify_l0_gate.py` 的 13 场景）。
    零 HTTP、零落盘。（原 C2e 由 A1「自造非防御期 + revalue 在池 → 放行」取代。）
  · B 组｜HTTP 端到端（**沙箱临时实例**：本进程内起 deck_server，LOGS/OUTPUT 指向临时目录，
    并给「持仓/远期池联动」装桩）—— 只发**非法输入**与**会被拒绝**的请求，断言「拒绝即零写入」。
  · C 组｜真实实例（端口可配置：`--port` > `DSH_DECK_PORT` > 8787）—— **只读**：三条非法输入
    必须 400（写操作在校验之前就被挡掉）；核对调用前后生产决策/持仓/远期池文件**字节未变**；
    另打印「当前真实择时档位」**仅供参考，不作为任何断言前提**。实例不可达 → 显式 SKIP（不算失败）。
  · D 组｜写路径（放行 200 / 并发 / 重复 / undo 清理）—— **本质必须写**，故默认不执行：
    需显式 `--write` 或 `DSH_STRESS_WRITE=1`；且永远只写**沙箱临时实例**的临时决策文件，绝不写生产。
  · 收尾｜生产 `logs/deck_decisions*.json + portfolio.json + pitch_track_pool_*.json`
    前后快照（大小 + sha256）必须完全一致（不变量断言）。

退出码：0 全过 / 1 有挂 / 3 环境缺口（无法导入 deck_server 或起沙箱实例）。
"""
import glob as _glob
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent   # 项目根（原 BASE="." 依赖 CWD；BRIEF2 §4）
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _argv_value(flag):
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


_raw_port = _argv_value("--port") or os.environ.get("DSH_DECK_PORT")
try:
    PORT = int(_raw_port) if _raw_port else 8787
except (TypeError, ValueError):
    print(f"★ --port/DSH_DECK_PORT 需要整数值（收到 {_raw_port!r}）→ 退回默认 8787")
    PORT = 8787
URL = f"http://127.0.0.1:{PORT}/api/decide"
WRITE = ("--write" in sys.argv) or os.environ.get("DSH_STRESS_WRITE") == "1"

PASS, FAIL, SKIP, NOTES = [], [], [], []
_GROUP = "?"


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(f"[{_GROUP}] {name}")
    print(("  ✅ " if cond else "  ❌ ") + name + (" " + detail if detail else ""))


def skip(name, why):
    SKIP.append(f"[{_GROUP}] {name}（{why}）")
    print(f"  ⏭  SKIP {name} —— {why}")


def post(payload, url=None, timeout=30):
    req = urllib.request.Request(url or URL, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body[:200]}
    except Exception as e:
        return -1, {"error": str(e)[:100]}


# ---------------------------------------------------------------- 生产只读快照
#   覆盖 decide/undo 与后台联动会碰到的全部生产文件：
#   · deck_decisions*（决策留痕，本次测试的主目标）
#   · portfolio_*（持仓池真实存储；portfolio.json 是 _latest_glob 的缺省回退名）
#   · pitch_track_pool_*（远期池，buy/undo 联动会写）
#   · stock_risk_map_* / decide_sync_*.log（联动读取与写日志）
_PROD_PATS = ("deck_decisions_*.json", "deck_decisions.json",
              "portfolio_*.json", "portfolio.json",
              "pitch_track_pool_*.json",
              "stock_risk_map_*.json", "decide_sync_*.log")


def prod_snapshot():
    """生产受影响文件的 {相对路径: (大小, sha256[:16])}（写保护用，不读大文件时也不改任何东西）。"""
    snap = {}
    logs = BASE / "logs"
    for pat in _PROD_PATS:
        for p in sorted(logs.glob(pat)):
            try:
                snap[str(p.relative_to(BASE))] = (p.stat().st_size,
                                                  hashlib.sha256(p.read_bytes()).hexdigest()[:16])
            except Exception as e:
                snap[str(p.relative_to(BASE))] = ("ERR", str(e)[:40])
    return snap


def _snap_unchanged(before, after):
    add = sorted(set(after) - set(before))
    rm = sorted(set(before) - set(after))
    ch = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    return (not add and not rm and not ch), f"新增={add} 消失={rm} 变更={ch}"


def decisions_in(logs_dir):
    """读指定目录里最新的 deck_decisions_*.json（沙箱用临时目录，生产用 logs/）。"""
    fs = sorted(_glob.glob(os.path.join(str(logs_dir), "deck_decisions_*.json")),
                key=os.path.getmtime)
    if not fs:
        return []
    try:
        d = json.load(open(fs[-1], encoding="utf-8"))
        return d if isinstance(d, list) else []
    except Exception:
        return []


def count_codes(logs_dir, codes):
    return sum(1 for r in decisions_in(logs_dir) if r.get("code") in codes)


# ---------------------------------------------------------------- 沙箱临时实例
def _tmp_root():
    """临时根：优先 DSH_STRESS_TMP（受限沙箱下 tempfile.mkdtemp 的目录自身不可写/不可删，
    见 _audit/report2b_stress_D1_D2.md D2 实测）→ 用普通 mkdir 自建唯一子目录。"""
    r = os.environ.get("DSH_STRESS_TMP")
    if r:
        root = Path(r)
        root.mkdir(parents=True, exist_ok=True)
        base = root / f"dsh_decide_{os.getpid()}_{time.time_ns()}"
        base.mkdir(parents=True, exist_ok=False)
        print(f"（临时目录根来自 DSH_STRESS_TMP={r}）")
        return base
    return Path(tempfile.mkdtemp(prefix="dsh_decide_"))


def _install_stubs():
    """给 buy/undo 的**后台联动**装桩。

    这些联动写的是 `logs/portfolio.json` 与 `logs/pitch_track_pool_*.json`，而它们的 BASE
    锚在仓库根（不随 deck_server.LOGS 变）→ 沙箱实例也必须装桩，否则一放行 buy 就污染生产。
    桩只记录调用，不落盘、不读生产库。
    """
    calls = []
    import strategy.portfolio as _pf
    import factors.opportunities.pitch_track as _pt
    _pf.sync_from_decisions = lambda *a, **k: calls.append("portfolio.sync_from_decisions")
    _pf._load = lambda *a, **k: {"positions": []}
    _pf._save = lambda *a, **k: calls.append("portfolio._save")
    _pt.append_pitch = lambda *a, **k: calls.append("pitch_track.append_pitch")
    _pt.load_latest = lambda *a, **k: {"entries": []}
    _pt._write = lambda *a, **k: calls.append("pitch_track._write")
    return calls


def sandbox():
    """本进程内起沙箱 deck_server（临时 OUTPUT/LOGS + 联动装桩），返回 (ds, srv, root, port, stubs)。"""
    sys.path.insert(0, str(BASE / "deck"))
    sys.path.insert(0, str(BASE))
    import deck_server as ds
    root = _tmp_root()
    ds.LOGS = root / "logs"
    ds.OUTPUT = root / "output"
    ds.LOGS.mkdir(parents=True, exist_ok=True)
    ds.OUTPUT.mkdir(parents=True, exist_ok=True)
    stubs = _install_stubs()
    srv = ds._DeckServer(("127.0.0.1", 0), ds.Handler)   # 端口 0 = 由系统分配，避开 8787
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return ds, srv, root, port, stubs


def _sbox_files(ds, *, timing=None, timing_corrupt=False, pitch=None, pitch_corrupt=False, tech=None):
    """重建沙箱的择时/候选池文件（清空后重建 → 用例间不靠文件残留传状态）。"""
    for d in (ds.OUTPUT, ds.LOGS):
        for p in list(d.glob("*.json")):
            p.unlink()
    if timing_corrupt:
        (ds.OUTPUT / "timing_system_SBOX.json").write_text("{not json", encoding="utf-8")
    elif timing is not None:
        (ds.OUTPUT / "timing_system_SBOX.json").write_text(
            json.dumps({"level": "测试档位", "score": timing}, ensure_ascii=False), encoding="utf-8")
    if pitch_corrupt:
        (ds.LOGS / "pitch_v2_SBOX.json").write_text("{broken", encoding="utf-8")
    elif pitch is not None:
        (ds.LOGS / "pitch_v2_SBOX.json").write_text(
            json.dumps({"pitch": [{"code": c, "otype": o} for c, o in pitch]}, ensure_ascii=False),
            encoding="utf-8")
    if tech is not None:
        (ds.LOGS / "tech_pitch_SBOX.json").write_text(
            json.dumps({"entries": [{"code": c, "otype": o} for c, o in tech]}, ensure_ascii=False),
            encoding="utf-8")
    time.sleep(0.05)


def _reachable(port, timeout=3.0):
    for p in ("/api/build_mode", "/"):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{p}", timeout=timeout) as r:
                if r.status == 200:
                    return True
        except Exception:
            continue
    return False


def _prod_timing_info():
    """当前真实择时档位（**仅供参考，不作断言前提**）。"""
    fs = [p for p in sorted((BASE / "output").glob("timing_system_*.json"),
                            key=lambda x: x.stat().st_mtime) if "test" not in p.name.lower()]
    if not fs:
        return "无 output/timing_system_*.json（择时未产出）"
    try:
        d = json.loads(fs[-1].read_text(encoding="utf-8"))
        return f"{fs[-1].name} level={d.get('level')!r} score={d.get('score')!r}"
    except Exception as e:
        return f"{fs[-1].name} 解析失败：{str(e)[:60]}"


# ================================================================ 开跑
print("=" * 78)
print(f"=== /api/decide 契约/压力测试（端口={PORT} 来自 --port/DSH_DECK_PORT/缺省；"
      f"写路径={'执行' if WRITE else '默认不执行（--write / DSH_STRESS_WRITE=1 才跑）'}）===")
print("=" * 78)

_prod_before = prod_snapshot()
print(f"生产受影响文件快照：{len(_prod_before)} 个"
      f"（deck_decisions* / portfolio.json / pitch_track_pool_*）")
print(f"当前真实择时档位（仅信息，非断言前提）：{_prod_timing_info()}")

env_gap = None
try:
    DS, SRV, ROOT, SBOX_PORT, STUBS = sandbox()
    SBOX_URL = f"http://127.0.0.1:{SBOX_PORT}/api/decide"
    print(f"沙箱临时实例：http://127.0.0.1:{SBOX_PORT}（LOGS/OUTPUT → {ROOT}，联动已装桩）")
except Exception as e:
    env_gap = f"无法起沙箱 deck_server 实例：{type(e).__name__}: {e}"
    DS = SRV = ROOT = SBOX_PORT = SBOX_URL = STUBS = None
    print(f"❌ 环境缺口：{env_gap}", file=sys.stderr)

if env_gap is None:
    def BUY(c):
        """构造 buy 请求（测试用）。"""
        return {"code": c, "action": "buy"}

    # ---------------- A 组：L0 门控契约（数据无关，进程内）----------------
    _GROUP = "A"
    print("\n--- A 组：_l0_gate 契约（本脚本自造择时/候选池；期望值取自 _l0_gate 真实契约）---")
    # (说明, 文件场景 kwargs, 请求, 期望拒绝?, 期望 reason)
    A_CASES = [
        ("A1 非防御期(自造 score=55)+revalue 在池 → 放行（原 C2e 的数据无关版）",
         dict(timing=55, pitch=[("600000.SH", "revalue")]), BUY("600000.SH"), False, None),
        ("A2 防御期(自造 score=30)+revalue 在池 → 拒绝",
         dict(timing=30, pitch=[("600000.SH", "revalue")]), BUY("600000.SH"), True, "otype_gated"),
        ("A3 防御期+tech_sentiment 在池 → 拒绝",
         dict(timing=30, pitch=[("600000.SH", "tech_sentiment")]), BUY("600000.SH"), True, "otype_gated"),
        ("A4 防御期+非受控类型(value)在池 → 放行",
         dict(timing=30, pitch=[("600000.SH", "value")]), BUY("600000.SH"), False, None),
        ("A5 防御期+代码不在任何候选池 → 放行（无受控类型）",
         dict(timing=30, pitch=[("600519.SH", "revalue")]), BUY("600000.SH"), False, None),
        ("A6 防御期+无候选池文件 → 放行（文件不存在≠类型未知）",
         dict(timing=30), BUY("600000.SH"), False, None),
        ("A7 无择时文件+revalue 在池 → 拒绝（fail-closed）",
         dict(pitch=[("600000.SH", "revalue")]), BUY("600000.SH"), True, "score_unreadable"),
        ("A8 无择时文件+value 在池 → 放行（限制不扩大到全部买单）",
         dict(pitch=[("600000.SH", "value")]), BUY("600000.SH"), False, None),
        ("A9 择时文件损坏+revalue → 拒绝（fail-closed）",
         dict(timing_corrupt=True, pitch=[("600000.SH", "revalue")]), BUY("600000.SH"),
         True, "score_unreadable"),
        ("A10 择时 score 非数值+revalue → 拒绝",
         dict(timing="abc", pitch=[("600000.SH", "revalue")]), BUY("600000.SH"),
         True, "score_unreadable"),
        ("A11 防御期+pitch_v2 损坏 → 拒绝（无法排除受控类型）",
         dict(timing=30, pitch_corrupt=True), BUY("600000.SH"), True, "pitch_unreadable"),
        ("A12 防御期+tech_sentiment 仅在 tech_pitch（fallback 查找）→ 拒绝",
         dict(timing=30, pitch=[], tech=[("600000.SH", "tech_sentiment")]), BUY("600000.SH"),
         True, "otype_gated"),
        ("A13 非 buy 动作(drop) → 一律放行",
         dict(timing=30, pitch=[("600000.SH", "revalue")]),
         {"code": "600000.SH", "action": "drop"}, False, None),
        ("A14 非 buy 动作(undo) → 一律放行",
         dict(timing=30, pitch=[("600000.SH", "revalue")]),
         {"code": "600000.SH", "action": "undo"}, False, None),
    ]
    for i, (name, kw, rec, expect_reject, expect_reason) in enumerate(A_CASES, 1):
        _sbox_files(DS, **kw)
        try:
            got = DS._l0_gate(dict(rec))
        except Exception as e:
            check(name, False, f"抛异常 {type(e).__name__}: {str(e)[:80]}")
            continue
        rejected = got is not None
        ok = (rejected == expect_reject)
        detail = f"reject={rejected} expect={expect_reject}"
        if ok and rejected:
            g = got.get("gate") or {}
            detail += f" reason={g.get('reason')} otype={g.get('otype')!r} score={g.get('score')}"
            ok = ok and (g.get("reason") == expect_reason)
            # 契约：defensive 反映"分数是否可读"，与拒绝与否**不是**同一件事（fail-closed 时 defensive=False）
            _score_readable = kw.get("timing") is not None and kw.get("timing") != "__absent__" \
                and not kw.get("timing_corrupt") and not isinstance(kw.get("timing"), str)
            ok = ok and (g.get("defensive") == bool(_score_readable))
            ok = ok and (isinstance(g.get("score"), (int, float)) or g.get("score") is None)
            ok = ok and bool(got.get("error"))
        check(name, ok, detail)

    # ---------------- B 组：HTTP 端到端（沙箱，只发拒绝/非法请求 → 零写入）----------------
    _GROUP = "B"
    print("\n--- B 组：沙箱实例 HTTP 端到端（仅非法输入 + 会被拒绝的请求；断言拒绝即零写入）---")
    _sbox_files(DS, timing=30, pitch=[("603929.SH", "revalue")],
                tech=[("603163.SH", "tech_sentiment")])
    st, _b = post({"code": "TEST001"}, SBOX_URL)
    check("B1a 缺 action → 400（写操作之前就被挡掉）", st == 400, f"st={st}")
    st, _b = post({"action": "buy"}, SBOX_URL)
    check("B1b 缺 code → 400", st == 400, f"st={st}")
    st, _b = post({"code": "TEST001", "action": "explode"}, SBOX_URL)
    check("B1c 非法 action → 400", st == 400, f"st={st}")
    st, body = post({"code": "603929.SH", "action": "buy", "note": "sbox-defensive"},
                    SBOX_URL)
    g = body.get("gate") or {}
    check("B2 防御期(30)+revalue → 403 且 gate 结构完整",
          st == 403 and g.get("reason") == "otype_gated" and g.get("defensive") is True
          and g.get("score") == 30, f"st={st} gate={g}")
    st, body = post({"code": "603163.SH", "action": "buy", "note": "sbox-tech"}, SBOX_URL)
    g2 = body.get("gate") or {}
    check("B3 防御期+tech_sentiment → 403（otype 取自 tech_pitch）",
          st == 403 and g2.get("otype") == "tech_sentiment", f"st={st} gate={g2}")
    _sbox_files(DS, pitch=[("603929.SH", "revalue")])       # 无择时文件
    st, body = post({"code": "603929.SH", "action": "buy", "note": "sbox-noscore"}, SBOX_URL)
    check("B4 无择时文件+revalue → 403 reason=score_unreadable（fail-closed 端到端）",
          st == 403 and (body.get("gate") or {}).get("reason") == "score_unreadable",
          f"st={st} gate={body.get('gate')}")
    _n_dec = len(_glob.glob(str(DS.LOGS / "deck_decisions_*.json")))
    check("B5 被拒请求零写入（沙箱决策文件 0 个）", _n_dec == 0, f"deck_decisions 文件数={_n_dec}")
    check("B6 后台联动未被触发（装桩调用 0 次）", list(STUBS) == [], f"stub calls={list(STUBS)}")

    # ---------------- C 组：真实实例（只读）----------------
    _GROUP = "C"
    print(f"\n--- C 组：真实实例 http://127.0.0.1:{PORT}（只读：非法输入 + 零写入核对）---")
    if not _reachable(PORT):
        skip("C1-C4 真实实例只读核对", f"127.0.0.1:{PORT} 无健康实例（可 --port 指定或先启动 deck）")
    else:
        st, _b = post({"code": "TEST001"})
        c1 = st == 400
        st, _b = post({"action": "buy"})
        c2 = st == 400
        st, _b = post({"code": "TEST001", "action": "explode"})
        c3 = st == 400
        check("C1 真实实例：三条非法输入均 400（未触达写入分支）", c1 and c2 and c3,
              f"缺action={c1} 缺code={c2} 非法action={c3}")
        _mid = prod_snapshot()
        same, why = _snap_unchanged(_prod_before, _mid)
        check("C2 真实实例：只读探测未改动生产文件", same, why)

    # ---------------- D 组：写路径（默认不执行；仅沙箱）----------------
    _GROUP = "D"
    print("\n--- D 组：写路径（本质必须写；默认不执行，需 --write / DSH_STRESS_WRITE=1）---")
    if not WRITE:
        skip("D1-D6 放行/并发/重复/undo 清理", "写路径默认关闭（只写沙箱临时目录，需显式开关）")
    else:
        _sbox_files(DS, timing=55, pitch=[("600000.SH", "revalue")])
        st, _b = post({"code": "600000.SH", "action": "buy", "note": "sbox-allow"}, SBOX_URL)
        check("D1 非防御期(自造 55)+revalue → 200（放行路径端到端）", st == 200, f"st={st}")
        _sbox_files(DS, timing=30, pitch=[("600000.SH", "value")])
        st, _b = post({"code": "600000.SH", "action": "buy", "note": "sbox-value"}, SBOX_URL)
        check("D2 防御期+非受控类型(value) → 200", st == 200, f"st={st}")

        _sbox_files(DS, timing=55)
        N = 10
        codes = [f"TEST{i:03d}" for i in range(N)]
        results = [None] * N
        barrier = threading.Barrier(N)

        def _worker(i):
            barrier.wait()
            results[i] = post({"code": codes[i], "action": "buy", "note": "sbox-conc"}, SBOX_URL)

        ths = [threading.Thread(target=_worker, args=(i,)) for i in range(N)]
        for t in ths:
            t.start()
        for t in ths:
            t.join(timeout=60)
        oks = sum(1 for r in results if r and r[0] == 200)
        present = count_codes(DS.LOGS, codes)
        check("D3a 并发 10 请求全部成功", oks == N, f"ok={oks}/{N}")
        check("D3b 并发无丢记录（读-改-写锁）", present == N, f"记录 {present}/{N}")
        if present != N:
            missing = [c for c in codes if c not in {r.get("code") for r in decisions_in(DS.LOGS)}]
            NOTES.append(f"并发丢失: {missing}")
        for c in codes:
            post({"code": c, "action": "undo"}, SBOX_URL)

        _sbox_files(DS, timing=55)
        post({"code": "TEST999", "action": "buy", "note": "sbox-dup-1"}, SBOX_URL)
        st2, _b = post({"code": "TEST999", "action": "buy", "note": "sbox-dup-2"}, SBOX_URL)
        n_dup = count_codes(DS.LOGS, {"TEST999"})
        check("D4 重复 buy 同 code：两次均 200", st2 == 200, f"记录 {n_dup} 条")
        NOTES.append(f"重复 buy 同 code → {n_dup} 条记录（无去重；状态取最近，属设计行为）")
        post({"code": "TEST999", "action": "undo"}, SBOX_URL)
        leftover = count_codes(DS.LOGS, set(codes) | {"TEST999", "600000.SH"})
        check("D5 undo 后沙箱残留清零", leftover == 0, f"残留 {leftover} 条")
        check("D6 联动装桩已生效（buy 确实触发了后台联动）", len(STUBS) > 0,
              f"stub calls={len(STUBS)} 次")

    # ---------------- 收尾：生产不变量 ----------------
    _GROUP = "Z"
    print("\n--- Z 组：生产写保护不变量（全程前后字节一致）---")
    if SRV is not None:
        try:
            SRV.shutdown()
        except Exception:
            pass
    try:
        _prod_after = prod_snapshot()
        same, why = _snap_unchanged(_prod_before, _prod_after)
        check("Z1 生产 deck_decisions*/portfolio/pitch_track_pool 前后一致", same, why)
    finally:
        if ROOT is not None:
            shutil.rmtree(ROOT, ignore_errors=True)
            check("Z2 沙箱临时目录已清理", not Path(ROOT).exists(), str(ROOT))
else:
    print("\n（环境缺口：A/B/D 组未执行）")

print("\n" + "=" * 78)
print(f"总计: {len(PASS)} 过 / {len(FAIL)} 挂 / {len(SKIP)} SKIP")
for n in SKIP:
    print("   ⏭ ", n)
for n in NOTES:
    print("   注:", n)
if FAIL:
    print("失败项:")
    for n in FAIL:
        print("   ❌", n)
if env_gap:
    print(f"环境缺口: {env_gap}")
print("=" * 78)
sys.exit(3 if env_gap else (1 if FAIL else 0))
