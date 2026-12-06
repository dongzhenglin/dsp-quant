# -*- coding: utf-8 -*-
r"""data/sandbox_run.py — 不可信策略的**Python 级沙箱**执行器（借鉴 QuantDinger `strategy_v2/sandbox.py`）

═══ 为什么（2026-11-27，QuantDinger 评审 P0-1）═══
HARNESS / AlphaGPT / 社区策略都能生成 Python，而 `data/task_run.py` 至今用**当前用户权限**直接
`--script` 执行 ⇒ 坏脚本可删 `data/cache/*.db`、读 `.env`、外联。
本工具把「AI 生成/第三方策略」放进**子进程 + 审计钩子**里跑：
  · 仅 **JSON 传输**（stdin/stdout，前缀 `<<<SANDBOX_JSON>>>`）；
  · **禁写工作区外**、**禁网络**（socket.*）、**禁起子进程**（subprocess/os.system/exec/spawn）；
  · **超时硬顶**（默认 60s，回测可放到 900s）；
  · 子进程 `python -I -B`（隔离模式、不写字节码），env 只留 `PATH/PYTHONPATH/TEMP/PYTHONIOENCODING`，
    **剥离所有 token/key/secret/password/proxy 环境变量**。

★**边界（不夸大）**：这是 **Python 级**沙箱（PEP 578 审计钩子），不是内核级隔离；
  ctypes 直调系统调用、原生扩展、以及审计钩子未覆盖的 API 仍可能绕过。Windows 上无 seccomp，
  要真隔离需 Job Object/受限 token/ACL（P1 再做）。**它挡的是"脚本级"事故，不是国家级对手。**

契约：被执行的脚本必须导出 `def run(payload: dict) -> dict`。

用法：
    python data/sandbox_run.py --script X.py --payload-json p.json [--timeout 60] [--out r.json]
    python data/sandbox_run.py --script X.py --payload '{"a":1}'
退出码：0 成功 / 1 脚本报错或越权 / 2 参数错误 / 3 超时
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CHILD = BASE / "data" / "_sandbox_child.py"
SENTINEL = "<<<SANDBOX_JSON>>>"
SENSITIVE = ("TOKEN", "KEY", "SECRET", "PASSWORD", "PROXY", "COOKIE")


def _log(msg: str) -> None:
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def _clean_env() -> dict:
    env = {}
    for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PYTHONIOENCODING",
              "PYTHONUTF8", "NUMBER_OF_PROCESSORS", "COMSPEC"):
        if k in os.environ:
            env[k] = os.environ[k]
    env["PYTHONPATH"] = str(BASE)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["DSQ_SANDBOX"] = "1"
    env["DSQ_SANDBOX_BASE"] = str(BASE)
    for k in list(env):
        if any(s in k.upper() for s in SENSITIVE):
            env.pop(k, None)
    return env


def run(script: str, payload: dict, timeout: float = 60.0) -> dict:
    """在沙箱里执行 script 的 run(payload)，返回 {ok, result|error, timed_out, elapsed_s}。"""
    s = Path(script)
    if not s.is_absolute():
        s = (BASE / s).resolve()
    if not s.exists():
        raise FileNotFoundError("脚本不存在：%s" % s)
    work = Path(tempfile.mkdtemp(prefix="dsq_sandbox_%s_" % uuid.uuid4().hex[:8]))
    req = json.dumps({"script": str(s), "payload": payload, "allow_write_dir": str(work)},
                     ensure_ascii=False)
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, "-I", "-B", str(CHILD)],
                           input=req, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=max(1.0, float(timeout)), cwd=str(work), env=_clean_env())
        elapsed = time.time() - t0
        line = ""
        for ln in (p.stdout or "").splitlines():
            if ln.startswith(SENTINEL):
                line = ln[len(SENTINEL):]
        if not line:
            return {"ok": False, "error": "child 无 JSON 输出（rc=%s）：%s"
                    % (p.returncode, (p.stderr or "")[-300:]), "timed_out": False,
                    "elapsed_s": round(elapsed, 3)}
        out = json.loads(line)
        out["timed_out"] = False
        out["elapsed_s"] = round(elapsed, 3)
        out["rc"] = p.returncode
        return out
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "沙箱超时（>%.0fs）" % timeout, "timed_out": True,
                "elapsed_s": round(time.time() - t0, 3)}


def main() -> int:
    ap = argparse.ArgumentParser(description="不可信策略沙箱（Python 级）")
    ap.add_argument("--script", required=True)
    ap.add_argument("--payload", default="{}")
    ap.add_argument("--payload-json", default="")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.payload_json:
        payload = json.loads(Path(a.payload_json).read_text(encoding="utf-8"))
    else:
        payload = json.loads(a.payload)
    if not isinstance(payload, dict):
        raise SystemExit(2)
    r = run(a.script, payload, timeout=a.timeout)
    _log(json.dumps({k: r.get(k) for k in ("ok", "timed_out", "elapsed_s", "rc")},
                    ensure_ascii=False))
    if a.out:
        Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if r.get("ok"):
        print(json.dumps(r.get("result"), ensure_ascii=False))
        return 0
    print(r.get("error"), file=sys.stderr)
    return 3 if r.get("timed_out") else 1


if __name__ == "__main__":
    raise SystemExit(main())
