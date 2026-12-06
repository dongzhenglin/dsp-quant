# -*- coding: utf-8 -*-
r"""data/_sandbox_child.py — 沙箱子进程的**内部**执行器（只由 `data/sandbox_run.py` 调用）

职责：读 stdin 的 `{script, payload, allow_write_dir}` → 安装 **Python 审计钩子**（PEP 578）
→ 按路径加载目标脚本 → 校验它必须导出 `run(payload)` → 调用 → 把结果以 `<<<SANDBOX_JSON>>>`
前缀写 stdout。

★这是 **Python 级沙箱**（不是内核级）：能挡住"脚本级"的越权写/联网/起子进程；
挡不住 ctypes 直接系统调用、原生扩展绕过。边界写在 `sandbox_run.py` 文档里，不夸大。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path

SENTINEL = "<<<SANDBOX_JSON>>>"


def _inside(path: str, root: str) -> bool:
    try:
        p = Path(path).resolve()
        r = Path(root).resolve()
        return p == r or r in p.parents
    except Exception:                                            # noqa: BLE001
        return False


def install_hooks(allow_write_dir: str) -> None:
    allowed = str(Path(allow_write_dir).resolve())
    tmp = os.environ.get("TEMP") or os.environ.get("TMP") or ""

    def hook(event, args):
        if event == "open":
            path, mode, flags = (list(args) + [None, None, None])[:3]
            if path is None:
                return
            writing = False
            if isinstance(mode, str) and any(c in mode for c in "wax+"):
                writing = True
            if mode is None and isinstance(flags, int):
                writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT))
            if writing and not (_inside(str(path), allowed) or (_inside(str(path), tmp) and tmp)):
                raise PermissionError("sandbox: 禁止写工作区外文件: %s" % path)
        elif event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname"):
            raise PermissionError("sandbox: 禁止网络访问（%s）" % event)
        elif event in ("subprocess.Popen", "os.system", "os.exec", "os.spawn"):
            raise PermissionError("sandbox: 禁止起子进程（%s）" % event)

    sys.addaudithook(hook)


def _bootstrap_path() -> None:
    base = os.environ.get("DSQ_SANDBOX_BASE") or ""
    if base and base not in sys.path:
        sys.path.insert(0, base)


def load_run(script: str):
    p = Path(script).resolve()
    if not p.exists() or p.suffix != ".py":
        raise FileNotFoundError("脚本不存在或不是 .py：%s" % script)
    spec = importlib.util.spec_from_file_location("_sandbox_target", str(p))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, "run", None)
    if not callable(fn):
        raise AttributeError("脚本必须导出可调用 run(payload) —— 这是沙箱契约")
    return fn


def main() -> int:
    try:
        # ★必须走 **byte** 通道：`-I`（隔离模式）会忽略 PYTHONIOENCODING，文本 stdin 会按 GBK 解码，
        #   路径里的中文用户名会变 mojibake ⇒ 脚本明明存在却 FileNotFoundError。
        cfg = json.loads((sys.stdin.buffer.read() or b"{}").decode("utf-8"))
    except Exception as e:                                       # noqa: BLE001
        sys.stdout.buffer.write((SENTINEL + json.dumps(
            {"ok": False, "error": "bad stdin: %s" % e}, ensure_ascii=False)).encode("utf-8"))
        sys.stdout.buffer.flush()
        return 2
    script = cfg.get("script") or ""
    payload = cfg.get("payload") or {}
    allow_write_dir = cfg.get("allow_write_dir") or os.getcwd()
    _bootstrap_path()
    install_hooks(allow_write_dir)
    try:
        fn = load_run(script)
        result = fn(payload)
        if not isinstance(result, dict):
            raise TypeError("run(payload) 必须返回 dict（沙箱只回传 JSON）")
        sys.stdout.buffer.write((SENTINEL + json.dumps({"ok": True, "result": result},
                                                       ensure_ascii=False)).encode("utf-8"))
        sys.stdout.buffer.flush()
        return 0
    except Exception as e:                                       # noqa: BLE001
        sys.stdout.buffer.write((SENTINEL + json.dumps(
            {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
             "trace": traceback.format_exc(limit=3)[-800:]}, ensure_ascii=False)).encode("utf-8"))
        sys.stdout.buffer.flush()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
