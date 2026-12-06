# -*- coding: utf-8 -*-
r"""data/ym_bridge.py — 益盟操盘手（emSuperStock）桥接：状态/窗口/板块清单

■ 本机事实（2026-12-06 实测）
  - 安装：`D:\emoney\emSuperStock`，主进程 emSuperStock.exe（窗口「益盟操盘手2026」）
  - 数据目录：`data\group`（概念/自选板块 .BLK，内部编码 8 字节/条）、`data\L2Data`、`data\MC`
  - 板块文件例：`data\group\二级概念\5G概念Ⅱ.BLK`（1512 字节 = 189 条 8 字节记录，内部 ID 非股票代码）
  - 交易：`data\broker\EmTrade.exe`（内嵌交易端，无公开 API）

■ 能力边界
  益盟板块文件是**内部编码**，需益盟主表映射才能还原股票代码；本桥接只做只读清单（文件名/大小估算成分数）
  与窗口控制，不做写入、不做行情。

■ 用法
  python -X utf8 data/ym_bridge.py status --json
  python -X utf8 data/ym_bridge.py groups --limit 30 --json
  python -X utf8 data/ym_bridge.py window --action screenshot --out logs/ym.png
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
YM = Path(r"D:\emoney\emSuperStock")
GROUP = YM / "data" / "group"

PS = r"""
param([string]$Action='info',[string]$OutPath='')
$ErrorActionPreference='Stop'
try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName System.Drawing
if (-not ('YmWin' -as [type])) {
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public struct RECT6Y { public int Left, Top, Right, Bottom; }
public class YmWin {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT6Y r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
}
"@
}
function Wins {
  $out=@()
  Get-Process emSuperStock -ErrorAction SilentlyContinue | ForEach-Object {
    $h=$_.MainWindowHandle; if($h -eq 0){ return }
    $r=New-Object RECT6Y; [YmWin]::GetWindowRect($h,[ref]$r) | Out-Null
    $out += [pscustomobject]@{ pid=$_.Id; hwnd=[int64]$h; title=$_.MainWindowTitle;
      width=($r.Right-$r.Left); height=($r.Bottom-$r.Top); minimized=[YmWin]::IsIconic($h) }
  }
  return $out
}
switch($Action){
  'info' { @{ ok=$true; windows=@(Wins) } | ConvertTo-Json -Depth 5 -Compress }
  'screenshot' {
    $w = @(Wins) | Sort-Object { $_.width*$_.height } -Descending | Select-Object -First 1
    if(-not $w){ throw '未运行' }
    if([YmWin]::IsIconic([IntPtr]$w.hwnd)){ [YmWin]::ShowWindow([IntPtr]$w.hwnd,9) | Out-Null; Start-Sleep -Milliseconds 200 }
    $r=New-Object RECT6Y; [YmWin]::GetWindowRect([IntPtr]$w.hwnd,[ref]$r)|Out-Null
    $wd=$r.Right-$r.Left; $ht=$r.Bottom-$r.Top
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutPath) | Out-Null
    $bmp=New-Object System.Drawing.Bitmap $wd,$ht; $g=[System.Drawing.Graphics]::FromImage($bmp); $dc=$g.GetHdc()
    try { $ok=[YmWin]::PrintWindow([IntPtr]$w.hwnd,$dc,2); if(-not $ok){ $ok=[YmWin]::PrintWindow([IntPtr]$w.hwnd,$dc,0) } } catch { $ok=$false }
    $g.ReleaseHdc($dc); $g.Dispose()
    $bmp.Save($OutPath,[System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    @{ ok=$true; path=(Get-Item $OutPath).FullName; width=$wd; height=$ht; bytes=(Get-Item $OutPath).Length } | ConvertTo-Json -Compress
  }
  'focus' { $w=@(Wins)|Select-Object -First 1; if($w){ [YmWin]::SetForegroundWindow([IntPtr]$w.hwnd)|Out-Null }; @{ ok=$true } | ConvertTo-Json -Compress }
  default { throw "未知动作: $Action" }
}
"""


def window(action: str = "info", out_path: str = "") -> Dict[str, Any]:
    tmp = Path(__import__("os").environ.get("TEMP", str(BASE))) / f"ym_win_{__import__('os').getpid()}.ps1"
    tmp.write_text(PS, encoding="utf-8-sig")
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(tmp), "-Action", action]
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
    proc = []
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-Process emSuperStock -ErrorAction SilentlyContinue | ForEach-Object { '{0}|{1}' -f $_.Id, $_.MainWindowTitle }"],
                           capture_output=True, text=True, timeout=20)
        proc = [x for x in (r.stdout or "").splitlines() if x.strip()]
    except Exception:
        pass
    return {"ok": True, "installExists": YM.is_dir(),
            "processes": proc,
            "dirs": {"group": GROUP.is_dir(), "l2": (YM / "data" / "L2Data").is_dir(),
                     "mc": (YM / "data" / "MC").is_dir(),
                     "broker": (YM / "data" / "broker" / "EmTrade.exe").exists()},
            "trade": {"autoApi": False, "why": "交易为内嵌 EmTrade.exe，无公开 API"},
            "windows": window("info")}


def groups(limit: int = 30) -> Dict[str, Any]:
    """益盟板块清单：按 .BLK 文件大小/8 估算成分数（内部编码，非股票代码）。"""
    out: List[Dict[str, Any]] = []
    if not GROUP.is_dir():
        return {"ok": False, "error": "group 目录不存在"}
    for f in sorted(GROUP.rglob("*.BLK")):
        try:
            sz = f.stat().st_size
        except OSError:
            continue
        out.append({"group": f.parent.name, "name": f.stem, "bytes": sz,
                    "estMembers": round(sz / 8)})
        if limit and len(out) >= limit:
            break
    return {"ok": bool(out), "count": len(out), "items": out[:limit or 50],
            "note": "成分是益盟内部编码，需主表映射；本桥接不还原股票代码"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="益盟操盘手桥接")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    g = sub.add_parser("groups")
    g.add_argument("--limit", type=int, default=30)
    w = sub.add_parser("window")
    w.add_argument("--action", default="info", choices=["info", "screenshot", "focus"])
    w.add_argument("--out", default=str(BASE / "logs" / "ym_shot.png"))
    a = ap.parse_args(argv)
    if a.cmd == "status":
        out = status()
    elif a.cmd == "groups":
        out = groups(a.limit)
    else:
        out = window(a.action, a.out if a.action == "screenshot" else "")
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
