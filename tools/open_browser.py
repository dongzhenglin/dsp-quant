# -*- coding: utf-8 -*-
"""tools/open_browser.py — 用 360 极速浏览器X 打开量化门户（:8787）；没在跑就先拉起 Deck。

★2026-11-19：业主指定用 360 极速浏览器打开。浏览器探测/回退逻辑复用 `launcher._browser_exe()` /
`launcher._open_url()`（环境变量 `LWQUANT_BROWSER` 可覆盖，找不到 360 回退系统默认浏览器）。

用法：
    python tools/open_browser.py                  # 打开 http://127.0.0.1:8787（必要时先起 Deck）
    python tools/open_browser.py http://127.0.0.1:3080   # 打开指定地址
    python tools/open_browser.py --no-start       # 只打开，不负责拉起 Deck
"""
from __future__ import annotations

import argparse
import socket
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def _deck_up(port: int = 8787) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except OSError:
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="用 360 极速浏览器打开量化门户")
    ap.add_argument("url", nargs="?", default="http://127.0.0.1:8787")
    ap.add_argument("--no-start", action="store_true", help="门户没在跑也不拉起 Deck")
    ap.add_argument("--wait", type=int, default=20, help="拉起 Deck 后最多等多少秒")
    a = ap.parse_args(argv)

    import launcher  # 复用浏览器探测（360 优先）

    if not _deck_up():
        if a.no_start:
            print("[open] 门户未运行（--no-start：不拉起，仍尝试打开页面）")
        else:
            print("[open] 门户未运行 → 后台拉起 deck_server.py …")
            import subprocess
            py = str(BASE / ".venv" / "Scripts" / "python.exe")
            if not Path(py).is_file():
                py = sys.executable
            subprocess.Popen([py, "-X", "utf8", str(BASE / "deck" / "deck_server.py")],
                             cwd=str(BASE), close_fds=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            t0 = time.time()
            while time.time() - t0 < a.wait and not _deck_up():
                time.sleep(1.0)
            print("[open] 门户就绪" if _deck_up() else "[open] 等待超时，仍尝试打开")

    exe = launcher._browser_exe()
    print("[open] 浏览器：%s" % (exe or "系统默认浏览器"))
    ok = launcher._open_url(a.url)
    print("[open] 已打开：%s（360=%s）" % (a.url, ok))
    return 0 if ok or exe == "" else 0


if __name__ == "__main__":
    raise SystemExit(main())
