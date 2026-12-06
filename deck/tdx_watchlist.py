# -*- coding: utf-8 -*-
r"""deck/tdx_watchlist.py — 把股票加入通达信自选股（zxg.blk）

■ 文件格式（本机实测 2026-12-01）
  `C:\new_tdx64\T0002\blocknew\zxg.blk`：每行 7 位 ASCII
      `<market><6位代码>`，market：1=上海、0=深圳、2=北京
  实测内容：`1999999`（上证指数）、`1880003`（880003）；CRLF 换行。
  本模块只追加/去重，**保留原文件所有其它行**；写前在同目录留 `.dsh_bak_*` 备份。

■ 注意
  · 通达信运行中可能把 zxg.blk 缓存在内存，写文件后需在终端「自选股」刷新/重启；
    本模块只负责落盘，不注入进程。
  · 只允许 6 位 A 股代码；代码不存在于 stock_basic 时拒绝，避免把错码写进自选股。
"""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT = Path(r"C:\new_tdx64\T0002\blocknew\zxg.blk")
ALT = Path(r"C:\new_tdx\T0002\blocknew\zxg.blk")


def block_file() -> Path:
    p = os.environ.get("DSH_TDX_BLOCK_FILE")
    if p:
        return Path(p)
    for c in (DEFAULT, ALT):
        if c.parent.is_dir():
            return c
    return DEFAULT


def norm(code: str) -> str:
    c = str(code or "").strip().upper()
    m = re.search(r"(\d{6})", c)
    if not m:
        raise ValueError("需要 6 位股票代码（可带 .SH/.SZ/.BJ 后缀）")
    return m.group(1)


def market(code6: str) -> str:
    if code6.startswith(("6", "9")):
        return "1"          # 上海
    if code6.startswith(("4", "8")) or code6.startswith("92"):
        return "2"          # 北京
    return "0"              # 深圳


def _name(code6: str) -> str:
    try:
        p = BASE / "data" / "cache" / "stock_basic.db"
        con = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=10)
        try:
            r = con.execute(
                "SELECT name FROM stock_basic WHERE code LIKE ? LIMIT 1",
                (code6 + ".%",)).fetchone()
            return str(r[0]) if r else ""
        finally:
            con.close()
    except Exception:
        return ""


def _lines(p: Path) -> list:
    if not p.exists():
        return []
    txt = p.read_bytes().decode("ascii", "ignore")
    return [x.strip() for x in txt.splitlines() if x.strip()]


def _tdx_running() -> bool:
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq TdxW.exe"],
                           capture_output=True, text=True, encoding="gbk",
                           errors="replace", timeout=5)
        return "TdxW.exe" in (r.stdout or "")
    except Exception:
        return False


def status() -> dict:
    p = block_file()
    lines = _lines(p)
    return {"ok": True, "file": str(p), "exists": p.exists(), "lines": len(lines),
            "codes": [x[1:] for x in lines if re.fullmatch(r"[012]\d{6}", x)]}


def add(code: str) -> dict:
    code6 = norm(code)
    name = _name(code6)
    if not name:
        return {"ok": False, "error": f"{code6} 不在 stock_basic 中，拒绝写入自选股"}
    p = block_file()
    if not p.parent.is_dir():
        return {"ok": False, "error": f"通达信自选股目录不存在：{p.parent}"}
    line = market(code6) + code6
    lines = _lines(p)
    if line in lines:
        return {"ok": True, "code": code6, "name": name, "added": False,
                "total": len(lines), "file": str(p), "line": line,
                "tdx_running": _tdx_running(), "note": "已在自选股中"}
    raw = p.read_bytes() if p.exists() else b""
    running = _tdx_running()
    backup = ""
    try:
        if raw:
            b = p.with_name(p.name + ".dsh_bak_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
            b.write_bytes(raw)
            backup = str(b)
        lines.append(line)
        tmp = p.with_name(p.name + ".dsh_tmp")
        tmp.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
        os.replace(tmp, p)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"写入失败：{type(e).__name__}: {str(e)[:120]}"}
    return {"ok": True, "code": code6, "name": name, "added": True,
            "total": len(lines), "file": str(p), "line": line, "backup": backup,
            "tdx_running": running,
            "note": ("已写入；通达信正在运行，退出时可能覆盖该文件，建议关闭终端后重写或重启终端"
                     if running else "已写入；打开通达信即可看到自选股")}
