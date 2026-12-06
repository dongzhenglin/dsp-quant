# -*- coding: utf-8 -*-
r"""scripts/ensure_tdxapi_gateway.py — 保证 tdx-api 网关（127.0.0.1:8080）在线。

■ 为什么需要
  2026-12-06 已把上游 `github.com/oficcejo/tdx-api` 的预编译 `web/server.exe` 跑起来，
  实测 9/9 端点可用（五档盘口、日K、分时、逐笔、交易日、代码表、指数）。
  但它是个**常驻进程**：机器重启后 8080 不再监听，`data.tdxapi.enabled=true` 会静默失效
  （系统会降级到其它源，不报错，但五档盘口这类独有能力就没了）。所以要有个"确保在线"的入口。

■ 行为
  1. 探 127.0.0.1:8080 → 已在跑：校验 `/api/server-status` 后直接退出 0；
  2. 未在跑：以分离进程启动 `<gateway>/web/server.exe`（工作目录必须是 web/，
     否则找不到 data/database/{codes,workday}.db），等就绪；
  3. 就绪判定：`/api/server-status` 返回 status=running；
  4. 首次启动要拉全市场代码表，实测约 95 秒 —— 默认等 180 秒。

■ 用法
  python -X utf8 scripts/ensure_tdxapi_gateway.py             # 需要才启动，等就绪
  python -X utf8 scripts/ensure_tdxapi_gateway.py --check     # 只看状态，不启动
  python -X utf8 scripts/ensure_tdxapi_gateway.py --gateway D:\DEEPSEEK\_tdxapi

■ 退出码
  0 在线（含"本次启起来了"） / 1 起不来或超时
"""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_GATEWAY = Path(r"D:\DEEPSEEK\_tdxapi")
LOG = BASE / "logs" / "tdxapi_gateway.log"


def _log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass
    print(msg)


def port_open(host: str = "127.0.0.1", port: int = 8080, t: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=t):
            return True
    except OSError:
        return False


def status_ok(host: str = "127.0.0.1", port: int = 8080, t: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/server-status", timeout=t) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        return str(((d or {}).get("data") or {}).get("status") or "") == "running"
    except Exception:
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="确保 tdx-api 网关在线")
    ap.add_argument("--gateway", default=str(DEFAULT_GATEWAY))
    ap.add_argument("--check", action="store_true", help="只检查，不启动")
    ap.add_argument("--wait", type=float, default=180.0, help="等就绪的秒数")
    a = ap.parse_args(argv)

    gw = Path(a.gateway)
    exe = gw / "web" / "server.exe"

    if port_open() and status_ok():
        _log(f"网关已在线（{gw}），无需启动")
        return 0
    if a.check:
        _log(f"网关未就绪：port_open={port_open()} status_ok={status_ok()}")
        return 1

    if not exe.exists():
        _log(f"✗ 找不到 {exe}（先 clone github.com/oficcejo/tdx-api 到 {gw}）")
        return 1

    _log(f"启动网关：{exe}（cwd={exe.parent}）")
    out = exe.parent / "run_stdout.log"
    err = exe.parent / "run_stderr.log"
    try:
        subprocess.Popen(
            [str(exe)],
            cwd=str(exe.parent),
            stdout=open(out, "ab"),
            stderr=open(err, "ab"),
            creationflags=0x00000008,          # DETACHED_PROCESS：脱离父进程，父退出不带走
            close_fds=True,
        )
    except Exception as exc:                              # noqa: BLE001
        _log(f"✗ 启动失败：{type(exc).__name__}: {exc}")
        return 1

    t0 = time.time()
    while time.time() - t0 < a.wait:
        time.sleep(3)
        if status_ok():
            _log(f"✓ 网关就绪，用时 {time.time()-t0:.0f}s")
            return 0
    _log(f"✗ 等了 {a.wait:.0f}s 仍未就绪；看 {err}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
