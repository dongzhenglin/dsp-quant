# -*- coding: utf-8 -*-
"""data/provider_probe.py — 取数提供方**探测与择优**（★2026-11-24 R556，业主需求）

业主需求（原话）
----------------
「所有下载数据的任务，在下载数据前，对数据链软件及数据源软件做一个测试，
  优先选用下载速度快的软件下载数据；下载后的数据要做一次校验，符合入库标准后再入库。」

本文件 = 需求的**第一半**：下载前探测 + 按速度择优。
校验入库那一半见 `data/ingest_gate.py`。

已知提供方（2026-11-24 勘察）
----------------------------
  · datasource：D:/DEEPSEEK/数据源软件，CLI `python -m datasource fetch <domain>` —— ★可自动化、已验证
  · cnequity  ：PyPI 包 cnequity 0.16.0，可从本仓 venv 导入 —— ★可导入，但**取数契约未接**
  · datatool  ：D:/DEEPSEEK/datatool/v4，ini 驱动（VIPDOC 指向 Administrator 桌面）—— **不可自动化**

用法
----
    # 探测 moneyflow 域（默认 3 只票、每家有 1 次机会）
    .venv/Scripts/python.exe -B -X utf8 data/provider_probe.py --domain moneyflow

    # 只探测指定提供方
    ... --providers datasource

    # 结果同时写 logs/provider_probe.json（供下载任务读取"该选谁"）
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DS_ROOT = Path("D:/DEEPSEEK/数据源软件")
OUT = BASE / "logs" / "provider_probe.json"

#: 探测用的小样本（越小越快；只证明"通不通、多快"）
DEFAULT_CODES = ("000001", "600519", "000002")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def probe_datasource(domain: str, codes, timeout: int = 120) -> dict:
    """经「数据源软件」fetch 一个域的小样本，测通不通与耗时。"""
    if not DS_ROOT.exists():
        return {"ok": False, "seconds": None, "detail": "数据源软件目录不存在"}
    py = DS_ROOT / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        py = BASE / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        return {"ok": False, "seconds": None, "detail": "找不到可用解释器"}
    cmd = [str(py), "-B", "-X", "utf8", "-m", "datasource", "fetch", domain,
           "--codes", ",".join(codes)]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=str(DS_ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "seconds": timeout, "detail": "超时 %ds" % timeout}
    dt = round(time.time() - t0, 2)
    tail = [l for l in ((r.stdout or "") + (r.stderr or "")).splitlines() if l.strip()]
    ok = (r.returncode == 0) and any("ok=True" in l for l in tail)
    return {"ok": ok, "seconds": dt, "rc": r.returncode,
            "detail": (tail[-1][:160] if tail else "")}


def probe_cnequity(domain: str, codes, timeout: int = 60) -> dict:
    """cnequity 目前只做"可导入 + 版本"探测（取数契约未接，不假装能取）。"""
    t0 = time.time()
    try:
        import importlib.util as u
        if not u.find_spec("cnequity"):
            return {"ok": False, "seconds": None, "detail": "未安装"}
        import cnequity  # noqa: F401
        ver = getattr(cnequity, "__version__", "?")
        dt = round(time.time() - t0, 2)
        return {"ok": False, "seconds": dt,
                "detail": "可导入 v%s，但**取数契约未接**（仅探测，不参与择优）" % ver}
    except Exception as e:
        return {"ok": False, "seconds": None, "detail": "%s: %s" % (type(e).__name__, str(e)[:80])}


def probe_datatool(domain: str, codes, timeout: int = 0) -> dict:
    """datatool 是 ini 驱动（VIPDOC 指向 Administrator 桌面）⇒ **不可自动化**，只登记。"""
    p = Path("D:/DEEPSEEK/datatool/v4/datatool.ini")
    return {"ok": False, "seconds": None,
            "detail": ("存在 ini，但为图形/ini 驱动，无法在脚本里计时调用（不可自动化）"
                       if p.exists() else "未找到 datatool.ini")}


PROVIDERS = {
    "datasource": ("数据源软件（CLI）", probe_datasource),
    "cnequity": ("cnequity（PyPI 包）", probe_cnequity),
    "datatool": ("datatool（ini 驱动）", probe_datatool),
}


def main() -> int:
    ap = argparse.ArgumentParser(description="取数提供方探测与择优（下载前测速）")
    ap.add_argument("--domain", default="moneyflow", help="数据域 id（默认 moneyflow）")
    ap.add_argument("--codes", default=",".join(DEFAULT_CODES), help="探测用小样本代码")
    ap.add_argument("--providers", default="", help="只探测这些（逗号分隔；默认全部）")
    a = ap.parse_args()
    codes = [c for c in a.codes.split(",") if c.strip()]
    want = [x for x in (a.providers or "").split(",") if x.strip()] or list(PROVIDERS)

    print("=== 提供方探测 · domain=%s · 样本 %d 只 · %s ===" % (a.domain, len(codes), _now()))
    results = {}
    for key in want:
        if key not in PROVIDERS:
            print("  ? 未知提供方：%s" % key)
            continue
        label, fn = PROVIDERS[key]
        print("  [%s] %s ..." % (key, label), end="", flush=True)
        r = fn(a.domain, codes)
        results[key] = dict(r, label=label)
        print(" ok=%s %.2fs %s" % (r.get("ok"), (r.get("seconds") or 0), str(r.get("detail"))[:90]))

    # 择优：只考虑 ok=True 且有时耗的
    cand = [(k, v) for k, v in results.items() if v.get("ok") and v.get("seconds") is not None]
    best = min(cand, key=lambda kv: kv[1]["seconds"])[0] if cand else None
    print()
    print("=== 结论 ===")
    if best:
        print("  ★最优：%s（%s，%ss）" % (best, results[best]["label"], results[best]["seconds"]))
    else:
        print("  ★无可用提供方（全部失败或未接取数契约）—— 下载任务应回退到既有脚本")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ts": _now(), "domain": a.domain, "codes": codes,
               "providers": results, "best": best}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print("  记录 → %s" % OUT)
    return 0 if best else 1


def pick_best(domain: str, codes=None, max_age_minutes: int = 30,
              probe_if_stale: bool = False) -> dict:
    """给**下载任务**用的择优入口：返回 {best, seconds, reason}。

    先看缓存（logs/provider_probe.json，同 domain 且足够新）⇒ 直接用；
    否则现探一次并写缓存。★探不到可用提供方时 best=None（调用方应回退既有脚本）。
    """
    codes = list(codes or DEFAULT_CODES)
    cached = None
    try:
        if OUT.exists():
            cached = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        cached = None
    if cached and cached.get("domain") == domain:
        try:
            age = (datetime.now() - datetime.strptime(cached["ts"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60.0
            if 0 <= age <= max_age_minutes:
                b = cached.get("best")
                secs = ((cached.get("providers") or {}).get(b) or {}).get("seconds") if b else None
                return {"best": b, "seconds": secs,
                        "reason": "缓存（%.0f 分钟前）" % age}
        except Exception:
            pass
    # ★R560：★下载器内**不得现探** —— 探测本身要调 fetch，会与真正的下载抢
    #   「数据源软件」的单会话锁（实测：21:40 那批 fetch 被锁挡成"非 0 跳过"，
    #   21:47 那批直接挂死 484s 被杀）。所以下载路径只吃缓存，缓存缺失也**不现探**。
    if not probe_if_stale:
        return {"best": None, "seconds": None,
                "reason": "无缓存（下载路径禁止现探，避免抢锁）"}

    # 现探
    results, best = {}, None
    for key, (label, fn) in PROVIDERS.items():
        try:
            results[key] = dict(fn(domain, codes), label=label)
        except Exception as e:
            results[key] = {"ok": False, "seconds": None, "detail": "%s: %s" % (type(e).__name__, str(e)[:60])}
    cand = [(k, v) for k, v in results.items() if v.get("ok") and v.get("seconds") is not None]
    if cand:
        best = min(cand, key=lambda kv: kv[1]["seconds"])[0]
    try:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps({"ts": _now(), "domain": domain, "codes": codes,
                                   "providers": results, "best": best},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    return {"best": best,
            "seconds": (results.get(best) or {}).get("seconds") if best else None,
            "reason": "现探"}


if __name__ == "__main__":
    sys.exit(main())