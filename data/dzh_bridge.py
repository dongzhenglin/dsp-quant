# -*- coding: utf-8 -*-
r"""data/dzh_bridge.py — 大智慧（dzh2）桥接：状态/窗口/板块名表/证券主表

■ 本机事实（2026-12-06 实测）
  - 安装：`C:\dzh365(64)`，主进程 dzh2.exe（首页窗口），dzhbrowser 若干
  - 本地端口：1725(data_transfer) / 30718(ws) / 30719(http, 403) / 30768(data_service) / 30868(command_center)
  - 板块名表：`data\A$\Block\880xxx.BLK`（4 字节头 + 8 字节 ASCII 名，241 个文件）
  - 证券主表：`data\SH\Raw\cpxx.txt` / `data\SZ\...`（GBK，'|' 分隔：代码/名称/日期等）
  - 成员列表：Block 目录只有名表；成员为内部编码，未找到可靠映射 → 不做写入

■ 用法
  python -X utf8 data/dzh_bridge.py status --json
  python -X utf8 data/dzh_bridge.py names --limit 30 --json
  python -X utf8 data/dzh_bridge.py master --limit 20 --json
  python -X utf8 data/dzh_bridge.py window --action screenshot --out logs/dzh.png
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
DZH = Path(r"C:\dzh365(64)")
BLOCK = DZH / "data" / "A$" / "Block"
CPXX = {"SH": DZH / "data" / "SH" / "Raw" / "cpxx.txt",
        "SZ": DZH / "data" / "SZ" / "Raw" / "cpxx.txt"}

PS = r"""
param([string]$Action='info',[string]$OutPath='',[string]$Proc='dzh2')
$ErrorActionPreference='Stop'
try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName System.Drawing
if (-not ('DzhWin' -as [type])) {
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public struct RECT6 { public int Left, Top, Right, Bottom; }
public class DzhWin {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT6 r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
}
"@
}
function Wins {
  $out=@()
  Get-Process $Proc -ErrorAction SilentlyContinue | ForEach-Object {
    $h=$_.MainWindowHandle; if($h -eq 0){ return }
    $r=New-Object RECT6; [DzhWin]::GetWindowRect($h,[ref]$r) | Out-Null
    $out += [pscustomobject]@{ pid=$_.Id; hwnd=[int64]$h; title=$_.MainWindowTitle;
      width=($r.Right-$r.Left); height=($r.Bottom-$r.Top); minimized=[DzhWin]::IsIconic($h) }
  }
  return $out
}
switch($Action){
  'info' { @{ ok=$true; windows=@(Wins) } | ConvertTo-Json -Depth 5 -Compress }
  'screenshot' {
    $w = @(Wins) | Sort-Object { $_.width*$_.height } -Descending | Select-Object -First 1
    if(-not $w){ throw '未运行' }
    if([DzhWin]::IsIconic([IntPtr]$w.hwnd)){ [DzhWin]::ShowWindow([IntPtr]$w.hwnd,9) | Out-Null; Start-Sleep -Milliseconds 200 }
    $r=New-Object RECT6; [DzhWin]::GetWindowRect([IntPtr]$w.hwnd,[ref]$r)|Out-Null
    $wd=$r.Right-$r.Left; $ht=$r.Bottom-$r.Top
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutPath) | Out-Null
    $bmp=New-Object System.Drawing.Bitmap $wd,$ht; $g=[System.Drawing.Graphics]::FromImage($bmp); $dc=$g.GetHdc()
    try { $ok=[DzhWin]::PrintWindow([IntPtr]$w.hwnd,$dc,2); if(-not $ok){ $ok=[DzhWin]::PrintWindow([IntPtr]$w.hwnd,$dc,0) } } catch { $ok=$false }
    $g.ReleaseHdc($dc); $g.Dispose()
    $bmp.Save($OutPath,[System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    @{ ok=$true; path=(Get-Item $OutPath).FullName; width=$wd; height=$ht; bytes=(Get-Item $OutPath).Length } | ConvertTo-Json -Compress
  }
  'focus' { $w=@(Wins)|Select-Object -First 1; if($w){ [DzhWin]::SetForegroundWindow([IntPtr]$w.hwnd)|Out-Null }; @{ ok=$true } | ConvertTo-Json -Compress }
  default { throw "未知动作: $Action" }
}
"""


def window(proc: str = "dzh2", action: str = "info", out_path: str = "") -> Dict[str, Any]:
    tmp = Path(__import__("os").environ.get("TEMP", str(BASE))) / f"dzh_win_{__import__('os').getpid()}.ps1"
    tmp.write_text(PS, encoding="utf-8-sig")
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(tmp),
           "-Action", action, "-Proc", proc]
    if out_path:
        cmd += ["-OutPath", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90000)
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            return json.loads(line)
        except Exception:
            continue
    return {"ok": False, "error": (r.stderr or r.stdout or "窗口操作无返回")[:300]}


def status() -> Dict[str, Any]:
    procs = []
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-Process | Where-Object { $_.ProcessName -match '^(dzh2|dzhbrowser)$' } | "
                            "Group-Object ProcessName | ForEach-Object { '{0}:{1}' -f $_.Name, $_.Count }"],
                           capture_output=True, text=True, timeout=20)
        procs = [x for x in (r.stdout or "").splitlines() if x.strip()]
    except Exception:
        pass
    ports = {}
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in 1725,30718,30719,30768,30868 } | "
                            "ForEach-Object { '{0}:{1}' -f $_.LocalPort, $_.OwningProcess }"],
                           capture_output=True, text=True, timeout=20)
        for line in (r.stdout or "").splitlines():
            if ":" in line:
                p, pid = line.strip().split(":", 1)
                ports[p] = pid
    except Exception:
        pass
    return {"ok": True, "installExists": DZH.is_dir(),
            "processes": procs, "ports": ports,
            "blockFiles": len(list(BLOCK.glob("*.BLK"))) if BLOCK.is_dir() else 0,
            "cpxx": {k: v.exists() for k, v in CPXX.items()},
            "trade": {"autoApi": False, "why": "大智慧行情/交易协议封闭，本地 HTTP(30719) 返回 403"},
            "windows": window("dzh2", "info")}


def block_names(limit: int = 0) -> Dict[str, Any]:
    """解析 Block/*.BLK 名表：4 字节头 + 8 字节 ASCII 名。"""
    out: List[Dict[str, Any]] = []
    if not BLOCK.is_dir():
        return {"ok": False, "error": "Block 目录不存在"}
    for f in sorted(BLOCK.glob("*.BLK")):
        try:
            b = f.read_bytes()
        except OSError:
            continue
        body = b[4:]
        names = []
        for i in range(0, len(body) - 7, 8):
            s = body[i:i + 8].split(b"\x00")[0].decode("ascii", "ignore").strip()
            if s and re.match(r"^[A-Z0-9_]{2,8}$", s):
                names.append(s)
        if names:
            out.append({"file": f.name, "codes": names[:20], "count": len(names)})
        if limit and len(out) >= limit:
            break
    return {"ok": True, "files": len(out), "items": out[:limit or 50]}


def master(limit: int = 20) -> Dict[str, Any]:
    """解析 cpxx.txt（GBK，'|' 分隔）：代码/名称/日期。"""
    rows = []
    for mk, p in CPXX.items():
        if not p.exists():
            continue
        try:
            txt = p.read_bytes()[: 3_000_000].decode("gbk", "ignore")
        except Exception:
            continue
        for line in txt.splitlines()[:20000]:
            parts = line.split("|")
            if len(parts) < 14:
                continue
            code = parts[5].strip() if len(parts) > 5 else ""
            name = parts[3].strip() if len(parts) > 3 else ""
            if len(code) == 6 and code.isdigit() and name:
                rows.append({"market": mk, "code": code, "name": name, "date": parts[13].strip()})
            if len(rows) >= limit:
                break
        if len(rows) >= limit:
            break
    return {"ok": bool(rows), "rows": len(rows), "items": rows[:limit]}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="大智慧桥接")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    n = sub.add_parser("names")
    n.add_argument("--limit", type=int, default=30)
    m = sub.add_parser("master")
    m.add_argument("--limit", type=int, default=20)
    w = sub.add_parser("window")
    w.add_argument("--action", default="info", choices=["info", "screenshot", "focus"])
    w.add_argument("--out", default=str(BASE / "logs" / "dzh_shot.png"))
    a = ap.parse_args(argv)
    if a.cmd == "status":
        out = status()
    elif a.cmd == "names":
        out = block_names(a.limit)
    elif a.cmd == "master":
        out = master(a.limit)
    else:
        out = window("dzh2", a.action, a.out if a.action == "screenshot" else "")
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
