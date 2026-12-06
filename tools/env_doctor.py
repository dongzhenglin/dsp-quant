# -*- coding: utf-8 -*-
r"""tools/env_doctor.py — 运行环境自检 / 自愈（2026-11-15）

【为什么有这个工具】
2026-11-13 22:3x、11-14 03:2x 两次不明原因的批量文件清理，把 `.venv/Lib/site-packages`
里**大半个包**的 `.py` 删掉了（pandas 本身完好，但它依赖的 python-dateutil 只剩空目录）
⇒ 任何 `import pandas` 都在 `pandas._libs.tslibs.timezones` 抛：

    ImportError: cannot import name gettz

⇒ 所有计划任务都死在 import 阶段，门户「数据决策链」一屏红，但**报错只出现在任务日志尾部**
（页面拿不到一句能行动的话）。

【这个工具做什么】
  1. 体检：解释器 / venv 自洽 / 核心依赖能否导入 / site-packages 文件完整性（RECORD 对账）
  2. 报告：人话表格（默认）；`--json` 另存 `logs/env_doctor_latest.json` 供页面/巡检消费
  3. 自愈：`--repair` 按每包**当前锁定版本**补装**缺失的文件**（--force-reinstall --no-deps
     --only-binary=:all:，只补坏的包，不升级、不动好的包，不需要联网装整套依赖）

【用法】
    .venv\Scripts\python.exe -X utf8 tools\env_doctor.py              # 只体检
    .venv\Scripts\python.exe -X utf8 tools\env_doctor.py --repair     # 体检 + 自愈
    .venv\Scripts\python.exe -X utf8 tools\env_doctor.py --json       # 机器可读

【退出码】0 = 健康；2 = 有缺口（未修或修不好）；3 = 自愈本身失败（pip 非零退出）
"""
import argparse
import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:                 # 让 `from data.xxx import` 在 tools/ 下也能用
    sys.path.insert(0, str(BASE))
SP = Path(sys.prefix) / "Lib" / "site-packages"
LOCK = BASE / "config" / "requirements.lock.txt"
REPORT = BASE / "logs" / "env_doctor_latest.json"
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"

# 决策链 / 日链真正会用到的顶层模块 → pip 包名（用于把「导入失败」翻译成「该装哪个包」）
#   heavy=True 的包导入要数秒（sklearn 4s / vectorbt 8s），默认不试，`--full` 才试：
#   体检要能在 10 秒内跑完（启动器里也会调），完整性缺口由 RECORD 对账兜住。
CORE_MODULES = [
    ("pandas", "pandas", False), ("numpy", "numpy", False),
    ("pyarrow", "pyarrow", False), ("yaml", "PyYAML", False),
    ("dateutil", "python-dateutil", False), ("requests", "requests", False),
    ("httpx", "httpx", False), ("akshare", "akshare", False),
    ("tushare", "tushare", False), ("baostock", "baostock", False),
    ("adata", "adata", False), ("duckdb", "duckdb", False),
    ("sklearn", "scikit-learn", True), ("matplotlib", "matplotlib", False),
    ("polars", "polars", False), ("bs4", "beautifulsoup4", False),
    ("lxml", "lxml", False), ("openpyxl", "openpyxl", False),
    ("backtrader", "backtrader", False), ("vectorbt", "vectorbt", True),
    ("fastapi", "fastapi", False), ("dotenv", "python-dotenv", False),
    ("tqdm", "tqdm", False),
]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _ver_tuple(s: str):
    return tuple(int(x) for x in re.findall(r"\d+", s)[:4])


def parse_dist_dirs():
    """从 dist-info 目录名解析 (包名, 版本, 目录)；不读 METADATA（它也可能被清空）。"""
    out = []
    for di in SP.glob("*.dist-info"):
        stem = di.name[: -len(".dist-info")]
        m = re.match(r"^(?P<n>.+?)-(?P<v>\d[^-]*)$", stem)
        if not m:
            continue
        out.append((m.group("n"), m.group("v"), di))
    return out


def record_gaps(di: Path):
    """RECORD 对账：返回 (缺失文件数, 总数, 头几个样例)。"""
    rec = di / "RECORD"
    if not rec.exists():
        return 0, 0, []
    miss, tot, samples = 0, 0, []
    try:
        with rec.open("r", encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.reader(f):
                if not row or not row[0]:
                    continue
                rel = row[0].replace("\\", "/")
                if rel.endswith(".pyc") or "/__pycache__/" in rel or rel.startswith("../"):
                    continue
                tot += 1
                if not (SP / rel).exists():
                    miss += 1
                    if len(samples) < 3:
                        samples.append(rel)
    except Exception:                                              # noqa: BLE001
        return 0, 0, []
    return miss, tot, samples


def import_probe(mod: str) -> dict:
    """在**当前进程**里试导入：只判「能不能用」，失败原因原样带回。"""
    t0 = time.time()
    try:
        m = __import__(mod)
        # 名字空间包（只剩空目录）也算坏：真包一定有 __file__
        if getattr(m, "__file__", None) is None and "." not in mod:
            return {"module": mod, "ok": False, "ms": 0,
                    "error": "name-space package（目录里没有 __init__.py，文件被删过）"}
        return {"module": mod, "ok": True, "ms": int((time.time() - t0) * 1000)}
    except BaseException as e:                                     # noqa: BLE001
        return {"module": mod, "ok": False, "ms": int((time.time() - t0) * 1000),
                "error": "%s: %s" % (type(e).__name__, str(e)[:200])}


def integrity_scan():
    """site-packages 完整性（只报**有证据**的缺口，不猜）。

    判据两条：
      ① RECORD 里登记过、磁盘上却没有（`X/__init__.py` 单独判，避免把
         google/mpl_toolkits/opentelemetry 这类**正常名字空间包**误报成损坏）；
      ② 整个 RECORD 是空的（文件被清得连清单都没了，如本机 akshare 那次）
         且同名包目录里一个 .py 都没有。
    """
    damaged = {}
    for name, ver, di in parse_dist_dirs():
        key = _norm(name)
        reason = None
        paths = _record_paths(di)
        miss, tot, samples = record_gaps(di)
        if miss:
            reason = "缺 %d/%d 个文件（如 %s）" % (miss, tot, samples[0])
        else:
            for r in paths:
                # 只认「顶层包的 __init__.py」——名字空间包本来就没有，不能算坏
                if r.startswith("../") or not r.endswith("/__init__.py"):
                    continue
                if r.count("/") != 1:
                    continue
                if not (SP / r).exists():
                    reason = "%s 不见了" % r
                    break
        if reason is None and not paths:
            cand = SP / name.replace("-", "_")
            for d in (cand, SP / name):
                if d.is_dir() and not any(d.rglob("*.py")):
                    reason = "清单(RECORD)被清空且 %s/ 里没有任何 .py" % d.name
                    break
        if reason:
            old = damaged.get(key)
            if old is None or _ver_tuple(ver) > _ver_tuple(old["version"]):
                damaged[key] = {"name": name, "version": ver, "reason": reason}
    return damaged


def _record_paths(di: Path):
    rec = di / "RECORD"
    if not rec.exists():
        return []
    try:
        with rec.open("r", encoding="utf-8", errors="replace", newline="") as f:
            return [r[0].replace("\\", "/") for r in csv.reader(f) if r and r[0]
                    and not r[0].replace("\\", "/").startswith("../")]
    except Exception:                                              # noqa: BLE001
        return []


def venv_state():
    cfg = Path(sys.prefix) / "pyvenv.cfg"
    out = {"prefix": str(sys.prefix), "python": sys.version.split()[0],
           "pyvenv_cfg": cfg.exists(), "home_ok": None, "home": None}
    if cfg.exists():
        try:
            for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.lower().startswith("home"):
                    home = line.split("=", 1)[1].strip()
                    out["home"] = home
                    out["home_ok"] = Path(home, "python.exe").exists()
        except Exception:                                          # noqa: BLE001
            pass
    return out


def lock_specs(damaged):
    """自愈清单：优先按 config/requirements.lock.txt 的锁定版本，其次用 dist-info 版本。"""
    want = {k: v["version"] for k, v in damaged.items()}
    if LOCK.exists():
        fixed = {}
        for line in LOCK.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "==" not in line:
                continue
            n, v = line.split("==", 1)
            if _norm(n) in want:
                fixed[_norm(n)] = (n, v)
        if fixed:
            return ["%s==%s" % (n, v) for n, v in fixed.values()]
    return ["%s==%s" % (v["name"], v["version"]) for v in damaged.values()]


def repair(specs, apply=True):
    if not specs:
        return {"attempted": 0, "rc": 0, "output": "无需补装"}
    # ★必须用 --ignore-installed：本机这次的损坏包里，有的连 RECORD 都被清空了，
    #   `--force-reinstall` 会先尝试 uninstall → "Cannot uninstall X: no RECORD file" 直接中止
    #   （2026-11-15 实测：bs4 就卡在这一步，整批 47 个包一个都没装上）。
    cmd = [sys.executable, "-m", "pip", "install", "--ignore-installed", "--no-deps",
           "--only-binary=:all:", "--disable-pip-version-check", "--no-warn-script-location",
           "--progress-bar", "off", "--retries", "5", "--timeout", "30",
           "-i", MIRROR] + specs
    if not apply:
        return {"attempted": len(specs), "rc": None, "cmd": cmd, "output": "预演"}
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=1800)
    tail = (p.stdout or "")[-3000:] + (p.stderr or "")[-2000:]
    return {"attempted": len(specs), "rc": p.returncode, "cmd": cmd, "output": tail}


def data_caches():
    """数据缓存体检：找出**云盘占位（dehydrated）**与**打不开**的数据库。

    ★2026-11-16 事故：华为云盘「空间优化」把 `data/cache/` 的
      `finance.db / tick.db / moneyflow_board.db / etf_nt.db / avg_price.db` 与
      `data/migration/migration_manifest.json` 变成占位文件 ⇒ `open()` 抛
      `OSError: [Errno 22] / disk I/O error`，表现为「库坏了」「任务失败」，但真因是
      **云盘客户端没联网、文件没下回来**。这里把两类证据一起收集：
        ① Windows 属性位含 RecallOnDataAccess / RecallOnOpen / Offline；
        ② sqlite 打不开（`connect_ro` 报错）。
    """
    from data.ro_connect import cloud_placeholder          # 判据单一来源
    out = {"dehydrated": [], "unreadable": [], "checked": 0}
    for sub in ("data/cache", "data/migration"):
        d = BASE / sub
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*")):
            if not p.is_file() or p.suffix not in (".db", ".json", ".parquet", ".csv"):
                continue
            if p.name.endswith(("-wal", "-shm")):
                continue
            out["checked"] += 1
            why = cloud_placeholder(p)
            if why:
                out["dehydrated"].append({"file": str(p.relative_to(BASE)),
                                          "size": p.stat().st_size, "why": why})
                continue
            if p.suffix == ".db":
                try:
                    con = sqlite3.connect("file:%s?mode=ro&immutable=1" % p.as_posix(),
                                          uri=True, timeout=3)
                    con.execute("SELECT count(*) FROM sqlite_master").fetchone()
                    con.close()
                except Exception as e:                       # noqa: BLE001
                    out["unreadable"].append({"file": str(p.relative_to(BASE)),
                                              "error": "%s: %s" % (type(e).__name__, str(e)[:120])})
    return out


def main():
    ap = argparse.ArgumentParser(description="DSHQuant 运行环境自检 / 自愈")
    ap.add_argument("--repair", action="store_true", help="发现缺失就按锁定版本补装")
    ap.add_argument("--json", action="store_true", help="打印 JSON（同时落 logs/env_doctor_latest.json）")
    ap.add_argument("--no-mirror", action="store_true", help="预演：不真的跑 pip")
    ap.add_argument("--full", action="store_true", help="连 sklearn/vectorbt 等重包也试导入")
    ap.add_argument("--no-data", action="store_true", help="跳过数据缓存体检（默认做）")
    a = ap.parse_args()

    t0 = time.time()
    venv = venv_state()
    probes = [import_probe(m) for m, _pkg, heavy in CORE_MODULES if a.full or not heavy]
    damaged = integrity_scan()
    bad_mods = [p for p in probes if not p["ok"]]
    data = {"dehydrated": [], "unreadable": [], "checked": 0} if a.no_data else data_caches()

    report = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              "venv": venv, "python_ok": _ver_tuple(sys.version.split()[0]) >= (3, 10),
              "probes": probes, "damaged": list(damaged.values()),
              "bad_modules": bad_mods, "data": data, "repair": None, "ok": False}

    if (bad_mods or damaged) and a.repair:
        specs = lock_specs(damaged)
        report["repair"] = repair(specs, apply=not a.no_mirror)
        # 复检：子进程里重跑一次导入（本进程已缓存失败的模块，不能复用）
        code = "import sys\n" + "\n".join(
            "try:\n import %s\nexcept BaseException as e:\n print('FAIL %s:', e)\n sys.exit(2)" % (m, m)
            for m, _pkg, heavy in CORE_MODULES if a.full or not heavy)
        chk = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        report["post_repair_rc"] = chk.returncode
        report["post_repair_output"] = ((chk.stdout or "") + (chk.stderr or ""))[-2000:]
        damaged = integrity_scan()
        report["damaged"] = list(damaged.values())
        report["bad_modules"] = [] if chk.returncode == 0 else [{"module": "-", "ok": False,
                                                                 "error": "复检未通过"}]

    data_bad = bool((report.get("data") or {}).get("dehydrated")
                    or (report.get("data") or {}).get("unreadable"))
    report["data_bad"] = data_bad
    report["ok"] = ((not report["bad_modules"]) and (not report["damaged"])
                    and bool(report["python_ok"]) and not data_bad)
    report["duration_ms"] = int((time.time() - t0) * 1000)

    try:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:                                              # noqa: BLE001
        pass

    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        _print_human(report)

    if report.get("repair") and report["repair"].get("rc") not in (0, None):
        return 3
    return 0 if report["ok"] else 2


def _print_human(r):
    v = r["venv"]
    print("=" * 68)
    print(" DSHQuant 运行环境体检 · %s" % r["ts"])
    print("=" * 68)
    print("解释器 : %s (%s)" % (v["prefix"], v["python"]))
    if v["pyvenv_cfg"]:
        print("venv   : home=%s %s" % (v["home"], "OK" if v["home_ok"] else "★基础解释器不存在"))
    print("-" * 68)
    print("核心依赖：")
    for p in r["probes"]:
        if p["ok"]:
            print("  ✅ %-14s %4d ms" % (p["module"], p["ms"]))
        else:
            print("  ❌ %-14s %s" % (p["module"], p["error"]))
    if r["damaged"]:
        print("-" * 68)
        print("site-packages 文件缺失（%d 个包）：" % len(r["damaged"]))
        for d in r["damaged"]:
            print("  ❌ %-22s %-12s %s" % (d["name"], d["version"], d["reason"]))
    dat = r.get("data") or {}
    if dat.get("dehydrated") or dat.get("unreadable"):
        print("-" * 68)
        print("数据缓存（检查 %d 个文件）：" % dat.get("checked", 0))
        for d in dat.get("dehydrated") or []:
            print("  ❌ %-34s %12d B  %s" % (d["file"], d["size"], d["why"]))
        for d in dat.get("unreadable") or []:
            print("  ❌ %-34s 打不开：%s" % (d["file"], d["error"]))
        print("  ★云盘占位 = 华为家庭存储客户端**没联网/没下回来**：打开客户端并连上网，或从")
        print("    本地副本替换（本机 2026-11-16 用 _tmp/backup_r354/finance.db 与 avg_price(1).db 救回）")
    rp = r.get("repair")
    if rp:
        print("-" * 68)
        print("自愈：补装 %d 个包 → pip rc=%s" % (rp.get("attempted") or 0, rp.get("rc")))
        if rp.get("rc") not in (0, None):
            print((rp.get("output") or "")[-1200:])
        print("复检 rc=%s" % r.get("post_repair_rc"))
        if r.get("post_repair_output"):
            print((r["post_repair_output"] or "")[-800:])
    print("-" * 68)
    print("结论：%s（%.1f s）" % ("✅ 环境健康" if r["ok"] else "❌ 有缺口，见上", r["duration_ms"] / 1000))
    if not r["ok"]:
        if (r.get("bad_modules") or r.get("damaged")) and not r.get("data_bad"):
            print("修：.venv\\Scripts\\python.exe -X utf8 tools\\env_doctor.py --repair")
            print("   或双击 诊断修复_运行环境.cmd")
        elif r.get("data_bad"):
            print("修（数据缓存/云盘占位，**--repair 不管这类**）：")
            print("   ① 打开「华为家庭存储」客户端并保持联网，让占位文件回本地；或")
            print("   ② 用本地副本替换（本机 2026-11-16 用 avg_price(1).db / _tmp/backup_r354/finance.db 救回）")
            if r.get("bad_modules") or r.get("damaged"):
                print("   另：site-packages 也有缺口 → 再跑一次 --repair")
    print("报告：%s" % REPORT)


if __name__ == "__main__":
    raise SystemExit(main())
