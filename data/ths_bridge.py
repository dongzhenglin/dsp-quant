# -*- coding: utf-8 -*-
r"""data/ths_bridge.py — 同花顺 / 同花顺远航版 桥接（DSHQuant 侧统一入口）

■ 本机事实（2026-12-06 实测）
  - 同花顺：`C:\同花顺软件\同花顺\hexin.exe`（9.70.20），监听 127.0.0.1:9500（JSON-RPC 2.0 端点）
  - 同花顺远航版：`C:\同花顺远航版`（Electron/CefSharp），板块数据在
    `bin\users\internal\Stock\block_content_*.ini`（20 个，UTF-8，`[block_content]` 下 `CODE=41:xxx,...`）
  - 交易：`xiadan.exe` / `embeddedtrade.dll`（UI 内嵌，无公开 API）；`thosttraderapi.dll` 为期货 CTP 接口（需账户）

■ 能做什么
  status    进程/窗口/9500 探活/数据目录
  blocks    解析远航版板块文件（板块数、成分股数、板块名来自 block_tree.xml）
  window    枚举/聚焦/截图/SendKeys（PowerShell PrintWindow）
  probe     9500 JSON-RPC 探测（当前返回 -32700，协议需进一步确认）
  quote     THS HTTP 行情（实测被反爬拦截，标称不可用）

■ 用法
  python -X utf8 data/ths_bridge.py status --json
  python -X utf8 data/ths_bridge.py blocks --json
  python -X utf8 data/ths_bridge.py window --action screenshot --out logs/ths_shot.png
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
THS_MAIN = Path(r"C:\同花顺软件\同花顺")
THS_YH = Path(r"C:\同花顺远航版")
BLOCK_DIR = THS_YH / "bin" / "users" / "internal" / "Stock"
TREE = THS_YH / "bin" / "users" / "internal" / "block_tree.xml"


def _json(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, default=str)


def status() -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True}
    # 进程
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-Process | Where-Object { $_.ProcessName -match '^(hexin|HxDataService|hxdaemonprocess|HxExternal)$' } | "
                            "Select-Object ProcessName,Id,MainWindowTitle | ConvertTo-Json -Compress"],
                           capture_output=True, text=True, timeout=20)
        procs = json.loads(r.stdout) if (r.stdout or "").strip() else []
        if isinstance(procs, dict):
            procs = [procs]
    except Exception:
        procs = []
    out["processes"] = procs
    out["hexinPids"] = [p["Id"] for p in procs if p.get("ProcessName") == "hexin"]
    out["windowTitle"] = next((p.get("MainWindowTitle") for p in procs if p.get("MainWindowTitle")), "")
    # 9500
    try:
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:9500/", data=b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}',
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=6) as resp:
            body = resp.read().decode("utf-8", "replace")
        out["rpc9500"] = {"ok": True, "status": resp.status, "body": body[:200]}
    except Exception as e:
        out["rpc9500"] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
    # 数据
    out["dirs"] = {"main": str(THS_MAIN), "mainExists": THS_MAIN.is_dir(),
                   "yh": str(THS_YH), "yhExists": THS_YH.is_dir(),
                   "blockDir": str(BLOCK_DIR), "blockFiles": len(list(BLOCK_DIR.glob("block_content_*.ini"))),
                   "treeExists": TREE.exists()}
    out["trade"] = {"autoApi": False,
                    "why": "同花顺交易为内嵌客户端（xiadan.exe / embeddedtrade.dll），无公开 API",
                    "futuresCtp": str(THS_MAIN / "thosttraderapi.dll")}
    out["ok"] = bool(out["hexinPids"] or out["dirs"]["yhExists"])
    return out


def _load_tree() -> Dict[str, str]:
    """block_tree.xml → {板块代码: 板块名}（尽力解析）。"""
    out: Dict[str, str] = {}
    try:
        txt = TREE.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    # 形如 <block code="881101" name="..."> / name= 属性
    for m in re.finditer(r'<[^>]*?(?:code|id)\s*=\s*"([^"]+)"[^>]*?(?:name|title)\s*=\s*"([^"]+)"', txt):
        out[m.group(1)] = m.group(2)
    for m in re.finditer(r'<[^>]*?(?:name|title)\s*=\s*"([^"]+)"[^>]*?(?:code|id)\s*=\s*"([^"]+)"', txt):
        out[m.group(2)] = m.group(1)
    return out


def rpc(method: str, params: Optional[List[Any]] = None, timeout: int = 6) -> Dict[str, Any]:
    """调用 9500 JSON-RPC（params 必须是数组，否则服务端回 -32700）。"""
    import urllib.request
    body = json.dumps({"jsonrpc": "2.0", "method": method,
                       "params": params if params is not None else [], "id": 1},
                      separators=(",", ":"), ensure_ascii=False).encode()
    req = urllib.request.Request("http://127.0.0.1:9500/", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": True, "raw": resp.read().decode("utf-8", "replace")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def rpc_scan(methods: List[str]) -> Dict[str, Any]:
    out = {}
    for m in methods:
        out[m] = rpc(m)
    return {"ok": True, "results": out}


def tree_blocks(limit: int = 0, only_stocks: bool = True) -> List[Dict[str, Any]]:
    """解析 block_tree.xml：板块名 + 成分股（6 位代码，按代码段判断交易所）。"""
    try:
        raw = TREE.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for m in re.finditer(r'<block_tree\s+BlockId="([^"]+)"\s+DisplayName="([^"]+)"(.*?)(?=<block_tree\s|\Z)', raw, re.S):
        bid, name, body = m.group(1), m.group(2), m.group(3)
        codes: List[str] = []
        for sc in re.findall(r'SecuritieCodes="([^"]*)"', body):
            for pair in sc.split(","):
                if ":" not in pair:
                    continue
                code = pair.split(":", 1)[1].strip().rstrip("*")
                if len(code) == 6 and code.isdigit():
                    codes.append(code)
        codes = list(dict.fromkeys(codes))
        if only_stocks and not codes:
            continue
        out.append({"blockId": bid, "name": name, "count": len(codes), "codes": codes})
        if limit and len(out) >= limit:
            break
    return out


def export_all(keywords: List[str] | None = None, min_members: int = 20,
               max_members: int = 400, max_blocks: int = 80) -> Dict[str, Any]:
    """批量导出 THS 板块 → 通达信（THS_<名称>），按关键词/成分数过滤。"""
    sys.path.insert(0, str(BASE))
    from data import tdx_bridge as TB
    tb = tree_blocks(only_stocks=True)
    kws = keywords or ["行业", "概念", "指数", "题材", "板块"]
    picked, skipped = [], []
    for b in tb:
        if not (min_members <= b["count"] <= max_members):
            continue
        if not any(k in b["name"] for k in kws):
            continue
        picked.append(b)
    picked = picked[:max_blocks]
    written = []
    for b in picked:
        name = f"THS_{b['name']}"[:20]
        try:
            r = TB.block_write(name, "replace", b["codes"])
            written.append({"block": name, "count": b["count"], "ok": bool(r.get("ok"))})
        except Exception as e:  # noqa: BLE001
            written.append({"block": name, "count": b["count"], "ok": False, "error": str(e)[:80]})
    return {"ok": True, "candidates": len(picked), "written": written,
            "okCount": sum(1 for w in written if w["ok"]), "skipped": len(tb) - len(picked)}


def export_to_tdx(name: str, tdx_block: str = "", limit: int = 200) -> Dict[str, Any]:
    """把 THS 板块导出为通达信自定义板块（调用 tdx_bridge.block_write）。"""
    tt = tdx_block or f"THS_{name}"
    blocks = tree_blocks(only_stocks=True)
    hit = next((b for b in blocks if b["name"] == name), None)
    if not hit:
        hit = next((b for b in blocks if name in b["name"]), None)
    if not hit:
        return {"ok": False, "error": f"未找到板块: {name}"}
    codes = hit["codes"][:limit]
    try:
        sys.path.insert(0, str(BASE))
        from data import tdx_bridge as TB
        r = TB.block_write(tt, "replace", codes) if False else TB.block_write(tt, "add", codes)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "thsBlock": hit["name"], "count": len(codes), "tdxBlock": tt, "result": r}


def blocks(limit: int = 50) -> Dict[str, Any]:
    names = _load_tree()
    items: List[Dict[str, Any]] = []
    for p in sorted(BLOCK_DIR.glob("block_content_*.ini")):
        txt = p.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"\[block_content\](.*?)(?:\n\[|\Z)", txt, re.S)
        body = m.group(1) if m else ""
        blocks_map: Dict[str, int] = {}
        for line in body.splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if re.match(r"^[0-9A-Z]{2,8}$", k):
                blocks_map[k] = len([x for x in v.split(",") if x.strip()])
        items.append({"file": p.name, "blocks": len(blocks_map),
                      "stocks": sum(blocks_map.values()),
                      "sample": [{"code": k, "name": names.get(k, ""), "n": n}
                                 for k, n in list(blocks_map.items())[:8]]})
    return {"ok": True, "blockFiles": len(items), "naming": "板块名来自 block_tree.xml（可能不完整）",
            "items": items[:limit]}


PS = r"""
param([string]$Action='info',[string]$OutPath='')
$ErrorActionPreference='Stop'
try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName System.Drawing
if (-not ('ThsWin' -as [type])) {
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices; using System.Text;
public struct RECT6 { public int Left, Top, Right, Bottom; }
public class ThsWin {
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
  Get-Process hexin -ErrorAction SilentlyContinue | ForEach-Object {
    $h=$_.MainWindowHandle; if($h -eq 0){ return }
    $r=New-Object RECT6; [ThsWin]::GetWindowRect($h,[ref]$r) | Out-Null
    $out += [pscustomobject]@{ pid=$_.Id; hwnd=[int64]$h; title=$_.MainWindowTitle;
      width=($r.Right-$r.Left); height=($r.Bottom-$r.Top); minimized=[ThsWin]::IsIconic($h) }
  }
  return $out
}
switch($Action){
  'info' { @{ ok=$true; windows=@(Wins) } | ConvertTo-Json -Depth 5 -Compress }
  'screenshot' {
    $w = @(Wins) | Sort-Object { $_.width*$_.height } -Descending | Select-Object -First 1
    if(-not $w){ throw '同花顺未运行' }
    if([ThsWin]::IsIconic([IntPtr]$w.hwnd)){ [ThsWin]::ShowWindow([IntPtr]$w.hwnd,9) | Out-Null; Start-Sleep -Milliseconds 200 }
    $r=New-Object RECT6; [ThsWin]::GetWindowRect([IntPtr]$w.hwnd,[ref]$r)|Out-Null
    $wd=$r.Right-$r.Left; $ht=$r.Bottom-$r.Top
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutPath) | Out-Null
    $bmp=New-Object System.Drawing.Bitmap $wd,$ht; $g=[System.Drawing.Graphics]::FromImage($bmp); $dc=$g.GetHdc()
    try { $ok=[ThsWin]::PrintWindow([IntPtr]$w.hwnd,$dc,2); if(-not $ok){ $ok=[ThsWin]::PrintWindow([IntPtr]$w.hwnd,$dc,0) } } catch { $ok=$false }
    $g.ReleaseHdc($dc); $g.Dispose()
    $bmp.Save($OutPath,[System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    @{ ok=$true; path=(Get-Item $OutPath).FullName; width=$wd; height=$ht; bytes=(Get-Item $OutPath).Length } | ConvertTo-Json -Compress
  }
  'focus' { $w=@(Wins)|Select-Object -First 1; if($w){ [ThsWin]::SetForegroundWindow([IntPtr]$w.hwnd)|Out-Null }; @{ ok=$true } | ConvertTo-Json -Compress }
  default { throw "未知动作: $Action" }
}
"""


def window(action: str = "info", out_path: str = "") -> Dict[str, Any]:
    tmp = Path(__import__("os").environ.get("TEMP", str(BASE))) / f"ths_win_{__import__('os').getpid()}.ps1"
    tmp.write_text(PS, encoding="utf-8-sig")
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(tmp), "-Action", action]
    if out_path:
        cmd += ["-OutPath", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90000)
    lines = (r.stdout or "").strip().splitlines()
    if lines:
        try:
            return json.loads(lines[-1])
        except Exception:
            pass
    return {"ok": False, "error": (r.stderr or r.stdout or "窗口操作无返回")[:300]}


def probe() -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "rpc9500": None, "http": {}}
    try:
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:9500/",
                                     data=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}',
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=8) as resp:
            out["rpc9500"] = {"status": resp.status, "body": resp.read().decode("utf-8", "replace")[:300]}
    except Exception as e:
        out["rpc9500"] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    for name, url in (("quote", "https://d.10jqka.com.cn/v6/line/hs_600300/01/today.js"),
                      ("rank", "https://q.10jqka.com.cn/index/index/board/all/field/zdf/order/desc/page/1/ajax/1/")):
        try:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                out["http"][name] = {"status": resp.status, "bytes": len(resp.read(200))}
        except Exception as e:
            out["http"][name] = {"error": f"{type(e).__name__}: {str(e)[:80]}"}
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="同花顺桥接")
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    b = sub.add_parser("blocks")
    b.add_argument("--limit", type=int, default=50)
    w = sub.add_parser("window")
    w.add_argument("--action", default="info", choices=["info", "screenshot", "focus"])
    w.add_argument("--out", default=str(BASE / "logs" / "ths_shot.png"))
    sub.add_parser("probe")
    tr = sub.add_parser("tree")
    tr.add_argument("--limit", type=int, default=0)
    exa = sub.add_parser("export-all")
    exa.add_argument("--keywords", default="行业,概念,指数,题材,板块")
    exa.add_argument("--min-members", type=int, default=20)
    exa.add_argument("--max-members", type=int, default=400)
    exa.add_argument("--max-blocks", type=int, default=80)
    ex = sub.add_parser("export")
    ex.add_argument("--name", default="")
    ex.add_argument("--tdx-block", default="")
    ex.add_argument("--all", action="store_true", default=False)
    ex.add_argument("--limit", type=int, default=200)
    r = sub.add_parser("rpc")
    r.add_argument("--method", required=True)
    r.add_argument("--params", default="[]")
    rs = sub.add_parser("rpc-scan")
    rs.add_argument("--methods", default="")
    for sp in sub.choices.values():
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        if a.cmd == "status":
            out = status()
        elif a.cmd == "blocks":
            out = blocks(a.limit)
        elif a.cmd == "tree":
            tb = tree_blocks(a.limit)
            out = {"ok": True, "blocks": len(tb),
                   "items": [{k: v for k, v in b.items() if k != "codes"} | {"sample": b["codes"][:6]}
                             for b in tb[:max(10, a.limit or 10)]]}
        elif a.cmd == "export-all":
            out = export_all([x.strip() for x in a.keywords.split(",") if x.strip()],
                             a.min_members, a.max_members, a.max_blocks)
        elif a.cmd == "export":
            out = export_to_tdx(a.name, a.tdx_block, a.limit)
        elif a.cmd == "rpc":
            import json as _j
            out = rpc(a.method, _j.loads(a.params))
        elif a.cmd == "rpc-scan":
            ms = [x.strip() for x in a.methods.split(",") if x.strip()] or [
                "ping", "version", "get_version", "initialize", "tools/list", "tools/call",
                "get_quote", "quote", "get_market_data", "get_kline", "get_stock_list",
                "get_block_list", "get_zxg", "search", "query"]
            out = rpc_scan(ms)
        elif a.cmd == "window":
            out = window(a.action, a.out if a.action == "screenshot" else "")
        else:
            out = probe()
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    print(_json(out) if getattr(a, "json", False) else _json(out)[:2000])
    return 0 if out.get("ok") is not False else 1


if __name__ == "__main__":
    sys.exit(main())
