# -*- coding: utf-8 -*-
"""deck/deck_supervise.py — ★2026-11-24 R542：Deck 退出码取证包装器

背景
----
Deck（8787）在本机**反复无故死亡**（11-19/20/21/23/24 共 5+ 次自愈记录，见 logs/deck_ensure.log），
但排查时发现三条硬事实：
  ① 输出早已重定向到 logs/deck_ensure.log ⇒ **Python 异常本应留 Traceback，但全日志一条都没有**；
  ② 内存充足（31.5 GB 总 / 19.2 GB 可用）；
  ③ 近 40 分钟 Windows 应用错误事件为空。
⇒ 结论：**进程是被外部硬终止的**，而不是 Python 崩溃。但"没有退出码"就无法进一步分辨：
   · rc=0    ⇒ 自己正常退出（被谁要求？）
   · rc=1    ⇒ 可能是 taskkill /F，也可能是 Python 异常（后者会在日志里留 Traceback）
   · 0xC0000005 等负值 ⇒ 原生崩溃（访问冲突/栈溢出）

本包装器就是把这件事记下来：**起一个子进程跑 deck_server.py，等它退出，把 returncode 写进
logs/deck_supervise.log，再以同一 rc 退出**。

★它不改变 Deck 的任何行为，只补一条"死亡记录"。
★由 deck/ensure_deck.py 调用（原先直接 Popen deck_server.py）。
"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOG = BASE / "logs" / "deck_supervise.log"
SERVER = BASE / "deck" / "deck_server.py"


def _log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def main() -> int:
    if not SERVER.exists():
        _log("deck_server.py 不存在：%s" % SERVER)
        return 2
    py = sys.executable
    t0 = time.time()
    _log("supervise 启动｜pid=%d｜python=%s" % (__import__("os").getpid(), py))
    # 子进程输出继续并入 deck_ensure.log（保持原有取证路径不变）
    out = None
    try:
        out = open(BASE / "logs" / "deck_ensure.log", "a", encoding="utf-8")
        p = subprocess.Popen(
            [py, "-u", str(SERVER)],
            cwd=str(BASE),
            stdout=out, stderr=out,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        _log("deck_server 已起｜pid=%d" % p.pid)
        rc = p.wait()
    except KeyboardInterrupt:
        _log("supervise 收到 Ctrl-C，转发终止")
        return 130
    except Exception as e:
        _log("supervise 异常：%s: %s" % (type(e).__name__, str(e)[:200]))
        return 3
    finally:
        try:
            if out is not None:
                out.close()
        except Exception:
            pass
    dt = time.time() - t0
    # ★关键一行：下次再挂，这里就有退出码可查
    _log("deck_server 退出｜rc=%s｜运行 %.0fs" % (rc, dt))
    if rc != 0:
        _log("  ⇒ 非 0 退出：0xC0000005(-1073741819)=访问冲突；1=taskkill/Python异常；"
             "0xC000013A(-1073741510)=被 Ctrl-C/关闭")
    return int(rc) if isinstance(rc, int) else 1


if __name__ == "__main__":
    sys.exit(main())