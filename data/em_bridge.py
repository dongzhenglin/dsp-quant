# -*- coding: utf-8 -*-
r"""data/em_bridge.py — 东方财富桥接（DSHQuant 侧统一入口）

■ 为什么单独一层
  DSHQuant 里已有 `data/eastmoney_source.py`（HTTP 行情/资金流/报表）与 `data/gm_source.py`
  （掘金量化 SDK：历史/快照/标的/指数成分）。但缺一个**统一入口**：一条命令看状态、取全市场截面、
  做条件筛选、查报表、调掘金、抓终端窗口——本模块把它们收在一起，供管线/任务/Deck 调用。

■ 通道与现状（2026-12-05 实测）
  1) 东方财富终端：`C:\eastmoney\dfcf\mainfree.exe`（窗口「东方财富终端」）在跑 → 可枚举/截图/前台。
  2) 东财 HTTP：push2/push2his 被本机 IP 的 WAF 直接断连；**datacenter-web 正常**（报表/估值表）。
     因此全市场截面的主路径是 datacenter 估值表（RPT_VALUEANALYSIS_DET，约 5,582 只/交易日）。
  3) 掘金量化 goldminer3（`C:\eastmoney\dfcf\EastMoneyGoldminer`）+ gm 3.0.193（D:\DEEPSEEK\gm-sdk-venv）：
     **需掘金终端登录**（本地服务 127.0.0.1:7001）。未登录时报「无法连接到终端服务」——本模块如实上报，
     并在可用时提供 history/current/instruments/index_constituents。
  4) 交易：东方财富证券交易走 `maintrade.exe`（独立客户端，无公开 API）；掘金 SDK 交易需绑券商账户。
     本模块**不提供自动下单**，只提供账户/交易能力的状态与人工路径说明（避免假装有接口）。

■ 单位口径：价格=元；成交额=元；市值=元；PE/PB=倍。

■ 用法
  python -m data.em_bridge status --json
  python -m data.em_bridge snapshot --page-size 20 --sort changePct --json
  python -m data.em_bridge screen --min-pct 2 --min-amount-yi 3 --max-pe 60 --board 半导体 --limit 20
  python -m data.em_bridge reports --kind balance --code 600300 --json
  python -m data.em_bridge valuation --sort totalMarketCap --desc --limit 20
  python -m data.em_bridge gm-bars --codes 600300 --start 2026-11-01 --end 2026-12-04
  python -m data.em_bridge screenshot --out logs/em_shot.png
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36"
TERMINAL_HOME = Path(os.environ.get("EM_HOME") or r"C:\eastmoney\dfcf")
GM_PYTHON = Path(os.environ.get("EM_GM_PYTHON") or r"D:\DEEPSEEK\gm-sdk-venv\Scripts\python.exe")


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _params() -> Dict[str, Any]:
    try:
        import yaml  # type: ignore
        p = BASE / "config" / "params.yaml"
        if p.exists():
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            return (d.get("data") or {}).get("em_bridge") or {}
    except Exception:
        pass
    return {}


CFG = _params() or {}
TIMEOUT = int(CFG.get("timeout") or 15)


# ------------------------------------------------------------------ HTTP

def _http_json(url: str, referer: str = "https://data.eastmoney.com/", timeout: Optional[int] = None) -> Any:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": referer, "Accept": "application/json, text/plain, */*"})
    with urllib.request.urlopen(req, timeout=timeout or TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _dc(report: str, columns: str = "ALL", filter_: str = "", page: int = 1, size: int = 100,
        sort_column: str = "", sort_type: int = -1, timeout: Optional[int] = None) -> Dict[str, Any]:
    q = [f"reportName={report}", f"columns={urllib.parse.quote(columns, safe=',')}",
         f"pageNumber={page}", f"pageSize={size}"]
    if filter_:
        q.append("filter=" + urllib.parse.quote(filter_))
    if sort_column:
        q += [f"sortColumns={sort_column}", f"sortTypes={sort_type}"]
    q += ["source=WEB", "client=WEB"]
    return _http_json("https://datacenter-web.eastmoney.com/api/data/v1/get?" + "&".join(q), timeout=timeout)


# ------------------------------------------------------------------ 状态

def _terminal() -> Dict[str, Any]:
    out: Dict[str, Any] = {"home": str(TERMINAL_HOME), "exists": TERMINAL_HOME.is_dir(), "pids": [], "title": ""}
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-Process mainfree -ErrorAction SilentlyContinue | Select-Object Id,MainWindowTitle | ConvertTo-Json -Compress"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        txt = (r.stdout or "").strip()
        if txt:
            data = json.loads(txt)
            items = data if isinstance(data, list) else [data]
            out["pids"] = [int(x.get("Id")) for x in items if x.get("Id")]
            out["title"] = next((x.get("MainWindowTitle") for x in items if x.get("MainWindowTitle")), "")
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)[:120]
    out["running"] = bool(out["pids"])
    return out


def _gm_state() -> Dict[str, Any]:
    out: Dict[str, Any] = {"python": str(GM_PYTHON), "pythonExists": GM_PYTHON.exists(), "serv": "127.0.0.1:7001"}
    try:
        sys.path.insert(0, str(BASE))
        from data import gm_source  # noqa: WPS433
        out["available"] = bool(gm_source.available())
        out["health"] = gm_source.health()
    except Exception as e:  # noqa: BLE001
        out["available"] = False
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
    try:
        out["tokenDir"] = str(Path(os.path.expanduser("~")) / ".emgm3")
        out["tokenDirExists"] = Path(out["tokenDir"]).is_dir()
    except Exception:
        pass
    return out


def _http_state() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        d = _dc("RPT_VALUEANALYSIS_DET", columns="TRADE_DATE", page=1, size=1, sort_column="TRADE_DATE", timeout=8)
        rows = (d.get("result") or {}).get("data") or []
        out["datacenter"] = {"ok": bool(rows), "tradeDate": str(rows[0].get("TRADE_DATE"))[:10] if rows else None}
    except Exception as e:  # noqa: BLE001
        out["datacenter"] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}
    for host, url in (("push2", "https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=1&np=1&fs=m:0+t:6&fields=f12"),
                      ("push2his", "https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=1.600300&klt=101&fqt=0&lmt=1&end=20500101&fields1=f1&fields2=f51")):
        try:
            _http_json(url, referer="https://quote.eastmoney.com/", timeout=6)
            out[host] = {"ok": True}
        except Exception as e:  # noqa: BLE001
            out[host] = {"ok": False, "error": type(e).__name__}
    return out


def status() -> Dict[str, Any]:
    out = {"ok": True, "terminal": _terminal(), "gm": _gm_state(), "http": _http_state(),
            "trade": {"autoApi": False,
                      "why": "东方财富证券交易为独立客户端 maintrade.exe，无公开 API；掘金交易需绑券商账户",
                      "manual": str(TERMINAL_HOME / "maintrade.exe")}}
    out["ok"] = bool(out["terminal"]["running"] or out["http"]["datacenter"].get("ok") or out["gm"]["available"])
    return out


# ------------------------------------------------------------------ 全市场截面

def _valuation_latest_date() -> Optional[str]:
    d = _dc("RPT_VALUEANALYSIS_DET", columns="TRADE_DATE", page=1, size=1, sort_column="TRADE_DATE")
    rows = (d.get("result") or {}).get("data") or []
    return str(rows[0].get("TRADE_DATE"))[:10] if rows else None


def snapshot(page: int = 1, page_size: int = 100, sort: str = "changePct") -> Dict[str, Any]:
    """全市场截面：先试 clist（多数网络被墙），回退 datacenter 估值表（实测可用）。"""
    attempts: List[Dict[str, str]] = []
    try:
        fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
        url = ("https://push2.eastmoney.com/api/qt/clist/get?pn=%d&pz=%d&po=1&np=1"
               "&ut=bd1d9ddb04089700cf9c27f6f7426281&fltt=2&invt=2&fid=f3&fs=%s"
               "&fields=f2,f3,f4,f5,f6,f8,f9,f12,f14,f15,f16,f17,f18,f20,f21,f23"
               % (page, min(page_size, 200), urllib.parse.quote(fs, safe="")))
        d = _http_json(url, referer="https://quote.eastmoney.com/", timeout=8)
        diff = (d.get("data") or {}).get("diff") or []
        rows = diff if isinstance(diff, list) else list(diff.values())
        return {"ok": True, "source": "eastmoney-clist", "total": (d.get("data") or {}).get("total"),
                "rows": [{"code": r.get("f12"), "name": r.get("f14"), "price": r.get("f2"),
                          "changePct": r.get("f3"), "amount": r.get("f6"), "turnoverRate": r.get("f8"),
                          "pe": r.get("f9"), "pb": r.get("f23"), "totalMarketCap": r.get("f20"),
                          "floatMarketCap": r.get("f21"), "board": None} for r in rows]}
    except Exception as e:  # noqa: BLE001
        attempts.append({"source": "eastmoney-clist", "error": f"{type(e).__name__}: {str(e)[:100]}"})

    trade_date = _valuation_latest_date()
    if not trade_date:
        raise RuntimeError(f"东财 HTTP 不可用：{attempts}")
    size = min(max(int(page_size), 1), 500)
    sort_map = {"changePct": "CHANGE_RATE", "amount": "TOTAL_MARKET_CAP", "totalMarketCap": "TOTAL_MARKET_CAP",
                "pe": "PE_TTM", "pb": "PB_MRQ", "price": "CLOSE_PRICE"}
    sort_col = sort_map.get(sort, "TOTAL_MARKET_CAP")
    d = _dc("RPT_VALUEANALYSIS_DET",
            columns="SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,CLOSE_PRICE,CHANGE_RATE,TOTAL_MARKET_CAP,TOTAL_SHARES,PE_TTM,PB_MRQ,BOARD_NAME",
            filter_=f"(TRADE_DATE='{trade_date}')", page=page, size=size, sort_column=sort_col)
    data = (d.get("result") or {}).get("data") or []
    if not data:
        raise RuntimeError(f"东财估值表无数据：{attempts}")
    return {"ok": True, "source": "eastmoney-valuation", "tradeDate": trade_date,
            "total": (d.get("result") or {}).get("count"), "attempts": attempts,
            "rows": [{"code": r.get("SECURITY_CODE"), "name": r.get("SECURITY_NAME_ABBR"),
                      "price": r.get("CLOSE_PRICE"), "changePct": r.get("CHANGE_RATE"),
                      "amount": None, "turnoverRate": None, "pe": r.get("PE_TTM"), "pb": r.get("PB_MRQ"),
                      "totalMarketCap": r.get("TOTAL_MARKET_CAP"), "floatMarketCap": None,
                      "board": r.get("BOARD_NAME"), "date": trade_date} for r in data]}


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return None if f != f else f
    except Exception:
        return None


def screen(min_pct: Optional[float] = None, max_pct: Optional[float] = None,
           min_price: Optional[float] = None, max_price: Optional[float] = None,
           max_pe: Optional[float] = None, min_pe: Optional[float] = None,
           min_mcap_yi: Optional[float] = None, max_mcap_yi: Optional[float] = None,
           board: str = "", limit: int = 30, pages: int = 3) -> Dict[str, Any]:
    """条件筛选（基于全市场截面，默认估值表）。返回命中列表 + 统计。"""
    rows: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {}
    for p in range(1, max(1, pages) + 1):
        snap = snapshot(page=p, page_size=500, sort="totalMarketCap")
        meta = {"source": snap.get("source"), "tradeDate": snap.get("tradeDate") or snap.get("total")}
        rows.extend(snap["rows"])
        if len(rows) >= 5000:
            break
    hits = []
    for r in rows:
        pct, price = _num(r.get("changePct")), _num(r.get("price"))
        pe, mcap = _num(r.get("pe")), _num(r.get("totalMarketCap"))
        if min_pct is not None and (pct is None or pct < min_pct):
            continue
        if max_pct is not None and (pct is None or pct > max_pct):
            continue
        if min_price is not None and (price is None or price < min_price):
            continue
        if max_price is not None and (price is None or price > max_price):
            continue
        if max_pe is not None and (pe is None or pe <= 0 or pe > max_pe):
            continue
        if min_pe is not None and (pe is None or pe < min_pe):
            continue
        if min_mcap_yi is not None and (mcap is None or mcap / 1e8 < min_mcap_yi):
            continue
        if max_mcap_yi is not None and (mcap is None or mcap / 1e8 > max_mcap_yi):
            continue
        if board and board not in str(r.get("board") or ""):
            continue
        hits.append(r)
    hits.sort(key=lambda x: (_num(x.get("totalMarketCap")) or 0), reverse=True)
    return {"ok": True, "scanned": len(rows), "hits": len(hits), "limit": limit,
            "meta": meta, "rows": hits[:max(1, int(limit))]}


def push_block(block: str, codes: Optional[List[str]] = None, min_pct: Optional[float] = None,
               max_pct: Optional[float] = None, min_price: Optional[float] = None,
               max_price: Optional[float] = None, max_pe: Optional[float] = None,
               min_mcap_yi: Optional[float] = None, max_mcap_yi: Optional[float] = None,
               board: str = "", limit: int = 30, pages: int = 3, allow_empty: bool = False) -> Dict[str, Any]:
    """把东财筛选结果直接落到通达信自定义板块（跨桥）：screen → tdx_bridge.block_write。"""
    sys.path.insert(0, str(BASE))
    from data import tdx_bridge as TDX  # noqa: WPS433

    meta: Dict[str, Any] = {}
    if codes:
        picked = [re.search(r"(\d{6})", str(c)).group(1) for c in codes if re.search(r"(\d{6})", str(c))]
        meta = {"source": "explicit"}
    else:
        r = screen(min_pct=min_pct, max_pct=max_pct, min_price=min_price, max_price=max_price,
                   max_pe=max_pe, min_mcap_yi=min_mcap_yi, max_mcap_yi=max_mcap_yi,
                   board=board, limit=limit, pages=pages)
        picked = [row["code"] for row in r["rows"]]
        meta = {"source": r["meta"].get("source"), "tradeDate": r["meta"].get("tradeDate"),
                "scanned": r["scanned"], "hits": r["hits"]}
    if not picked and not allow_empty:
        raise ValueError("筛选结果为空；确认条件或显式 allow_empty=True")

    res = TDX.block_write(block, "replace", picked, allow_empty=allow_empty)
    return {"ok": True, "block": res["block"], "after": res["after"], "backup": res["backup"],
            "codes": [c.get("full") or c.get("code") for c in res["codes"]], "screen": meta}


# ------------------------------------------------------------------ 报表 / 估值

REPORTS = {"balance": "RPT_DMSK_FN_BALANCE", "income": "RPT_DMSK_FN_INCOME", "cashflow": "RPT_DMSK_FN_CASHFLOW"}


def reports(kind: str = "balance", code: str = "", page_size: int = 8) -> Dict[str, Any]:
    name = REPORTS.get(kind)
    if not name:
        raise ValueError(f"kind 只支持 {list(REPORTS)}")
    m = re.search(r"(\d{6})", str(code or ""))
    if not m:
        raise ValueError("需要 6 位代码")
    c6 = m.group(1)
    d = _dc(name, columns="ALL", filter_=f'(SECURITY_CODE="{c6}")', page=1, size=min(page_size, 500),
            sort_column="REPORT_DATE")
    rows = (d.get("result") or {}).get("data") or []
    return {"ok": True, "kind": kind, "report": name, "code": c6, "count": (d.get("result") or {}).get("count"),
            "rows": rows}


# ------------------------------------------------------------------ 掘金量化

def _gm_call(fn: str, *args, **kwargs):
    sys.path.insert(0, str(BASE))
    from data import gm_source  # noqa: WPS433
    if not gm_source.available():
        raise RuntimeError("掘金终端未登录/未启动（本地服务 127.0.0.1:7001 不可用）；"
                           "先启动 C:\\eastmoney\\dfcf\\EastMoneyGoldminer\\gmstarter.exe 并登录")
    return getattr(gm_source, fn)(*args, **kwargs)


def gm_bars(codes: List[str], start: str, end: str, fields: str = "bob,open,high,low,close,volume,amount,pre_close",
            adjust: str = "none") -> Dict[str, Any]:
    df = _gm_call("history", codes, start, end, fields=fields)
    rows = df.to_dict("records") if hasattr(df, "to_dict") else (df or [])
    return {"ok": True, "n": len(rows), "rows": rows[:5000]}


def gm_current(codes: List[str]) -> Dict[str, Any]:
    df = _gm_call("current", codes)
    return {"ok": True, "rows": (df.to_dict("records") if hasattr(df, "to_dict") else (df or []))[:500]}


def gm_instruments(skip_st: bool = False, limit: int = 50) -> Dict[str, Any]:
    df = _gm_call("instruments", skip_st=skip_st)
    rows = df.to_dict("records") if hasattr(df, "to_dict") else []
    return {"ok": True, "n": len(rows), "rows": rows[:max(1, int(limit))]}


def gm_index(index: str = "SHSE.000300") -> Dict[str, Any]:
    df = _gm_call("index_constituents", index)
    return {"ok": True, "index": index, "n": len(df) if hasattr(df, "__len__") else 0,
            "rows": (df.to_dict("records") if hasattr(df, "to_dict") else [])[:1000]}


# ------------------------------------------------------------------ 终端窗口

PS_WIN = r"""
param([string]$Action='info',[string]$OutPath='')
$ErrorActionPreference='Stop'
try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName System.Drawing
if (-not ('EmWin' -as [type])) {
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices; using System.Text;
public struct RECT5 { public int Left, Top, Right, Bottom; }
public class EmWin {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT5 r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
}
"@
}
function Wins {
  $out=@()
  Get-Process mainfree -ErrorAction SilentlyContinue | ForEach-Object {
    $h=$_.MainWindowHandle; if($h -eq 0){ return }
    $r=New-Object RECT5; [EmWin]::GetWindowRect($h,[ref]$r) | Out-Null
    $out += [pscustomobject]@{ pid=$_.Id; hwnd=[int64]$h; title=$_.MainWindowTitle;
      width=($r.Right-$r.Left); height=($r.Bottom-$r.Top); left=$r.Left; top=$r.Top; minimized=[EmWin]::IsIconic($h) }
  }
  return $out
}
switch($Action){
  'info' { @{ ok=$true; windows=@(Wins) } | ConvertTo-Json -Depth 5 -Compress }
  'screenshot' {
    $w = @(Wins) | Sort-Object { $_.width*$_.height } -Descending | Select-Object -First 1
    if(-not $w){ throw '东方财富终端未运行' }
    if([EmWin]::IsIconic([IntPtr]$w.hwnd)){ [EmWin]::ShowWindow([IntPtr]$w.hwnd,9) | Out-Null; Start-Sleep -Milliseconds 200 }
    $r=New-Object RECT5; [EmWin]::GetWindowRect([IntPtr]$w.hwnd,[ref]$r)|Out-Null
    $wd=$r.Right-$r.Left; $ht=$r.Bottom-$r.Top
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutPath) | Out-Null
    $bmp=New-Object System.Drawing.Bitmap $wd,$ht; $g=[System.Drawing.Graphics]::FromImage($bmp); $dc=$g.GetHdc()
    try { $ok=[EmWin]::PrintWindow([IntPtr]$w.hwnd,$dc,2); if(-not $ok){ $ok=[EmWin]::PrintWindow([IntPtr]$w.hwnd,$dc,0) } } catch { $ok=$false }
    $g.ReleaseHdc($dc); $g.Dispose()
    if(-not $ok){ $bmp.Dispose(); $bmp=New-Object System.Drawing.Bitmap $wd,$ht; $g2=[System.Drawing.Graphics]::FromImage($bmp); $g2.CopyFromScreen($r.Left,$r.Top,0,0,(New-Object System.Drawing.Size $wd,$ht)); $g2.Dispose() }
    $bmp.Save($OutPath,[System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    @{ ok=$true; path=(Get-Item $OutPath).FullName; width=$wd; height=$ht; bytes=(Get-Item $OutPath).Length; window=$w } | ConvertTo-Json -Depth 5 -Compress
  }
  default { throw "未知动作: $Action" }
}
"""


def window(action: str = "info", out_path: str = "") -> Dict[str, Any]:
    tmp = Path(os.environ.get("TEMP", str(BASE))) / f"em_bridge_win_{os.getpid()}.ps1"
    tmp.write_text(PS_WIN, encoding="utf-8-sig")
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


# ------------------------------------------------------------------ CLI

def _codes(text: str) -> List[str]:
    return [x.strip() for x in re.split(r"[,，\s]+", text or "") if x.strip()]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="东方财富桥接（行情/截面/筛选/报表/掘金/窗口）")
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")

    sn = sub.add_parser("snapshot")
    sn.add_argument("--page", type=int, default=1)
    sn.add_argument("--page-size", type=int, default=50)
    sn.add_argument("--sort", default="changePct", choices=["changePct", "amount", "totalMarketCap", "pe", "pb", "price"])

    sc = sub.add_parser("screen")
    sc.add_argument("--min-pct", type=float, default=None)
    sc.add_argument("--max-pct", type=float, default=None)
    sc.add_argument("--min-price", type=float, default=None)
    sc.add_argument("--max-price", type=float, default=None)
    sc.add_argument("--min-pe", type=float, default=None)
    sc.add_argument("--max-pe", type=float, default=None)
    sc.add_argument("--min-mcap-yi", type=float, default=None)
    sc.add_argument("--max-mcap-yi", type=float, default=None)
    sc.add_argument("--board", default="")
    sc.add_argument("--limit", type=int, default=30)
    sc.add_argument("--pages", type=int, default=3)

    pb = sub.add_parser("push-block")
    pb.add_argument("--block", required=True)
    pb.add_argument("--codes", default="")
    pb.add_argument("--min-pct", type=float, default=None)
    pb.add_argument("--max-pct", type=float, default=None)
    pb.add_argument("--min-price", type=float, default=None)
    pb.add_argument("--max-price", type=float, default=None)
    pb.add_argument("--max-pe", type=float, default=None)
    pb.add_argument("--min-mcap-yi", type=float, default=None)
    pb.add_argument("--max-mcap-yi", type=float, default=None)
    pb.add_argument("--board", default="")
    pb.add_argument("--limit", type=int, default=30)
    pb.add_argument("--pages", type=int, default=3)
    pb.add_argument("--allow-empty", action="store_true")

    rp = sub.add_parser("reports")
    rp.add_argument("--kind", default="balance", choices=list(REPORTS))
    rp.add_argument("--code", required=True)
    rp.add_argument("--page-size", type=int, default=8)

    gm = sub.add_parser("gm-bars")
    gm.add_argument("--codes", required=True)
    gm.add_argument("--start", required=True)
    gm.add_argument("--end", required=True)
    gm.add_argument("--fields", default="bob,open,high,low,close,volume,amount,pre_close")

    gc = sub.add_parser("gm-current")
    gc.add_argument("--codes", required=True)

    gi = sub.add_parser("gm-instruments")
    gi.add_argument("--limit", type=int, default=30)
    gi.add_argument("--skip-st", action="store_true")

    gx = sub.add_parser("gm-index")
    gx.add_argument("--index", default="SHSE.000300")

    w = sub.add_parser("window")
    w.add_argument("--action", default="info", choices=["info", "screenshot"])
    w.add_argument("--out", default=str(BASE / "logs" / "em_shot.png"))

    for _sp in sub.choices.values():
        _sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    real = sys.stdout
    sys.stdout = sys.stderr
    out: Any
    try:
        if args.cmd == "status":
            out = status()
        elif args.cmd == "snapshot":
            out = snapshot(args.page, args.page_size, args.sort)
        elif args.cmd == "screen":
            out = screen(args.min_pct, args.max_pct, args.min_price, args.max_price, args.max_pe, args.min_pe,
                         args.min_mcap_yi, args.max_mcap_yi, args.board, args.limit, args.pages)
        elif args.cmd == "push-block":
            out = push_block(args.block, _codes(args.codes) or None, args.min_pct, args.max_pct,
                             args.min_price, args.max_price, args.max_pe, args.min_mcap_yi,
                             args.max_mcap_yi, args.board, args.limit, args.pages, args.allow_empty)
        elif args.cmd == "reports":
            out = reports(args.kind, args.code, args.page_size)
        elif args.cmd == "gm-bars":
            out = gm_bars(_codes(args.codes), args.start, args.end, args.fields)
        elif args.cmd == "gm-current":
            out = gm_current(_codes(args.codes))
        elif args.cmd == "gm-instruments":
            out = gm_instruments(args.skip_st, args.limit)
        elif args.cmd == "gm-index":
            out = gm_index(args.index)
        elif args.cmd == "window":
            out = window(args.action, args.out if args.action == "screenshot" else "")
        else:
            raise ValueError(f"未知命令：{args.cmd}")
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        sys.stdout = real
    if getattr(args, "json", False):
        print(_json(out))
    elif isinstance(out, dict) and out.get("ok") is False:
        print(f"[FAIL] {out.get('error')}")
    else:
        brief = {k: v for k, v in out.items() if k not in ("rows",)}
        print(_json(brief)[:1500])
        if out.get("rows"):
            print(f"rows({len(out['rows'])}): " + _json(out["rows"][:5])[:1200])
    return 0 if (isinstance(out, dict) and out.get("ok") is not False) else 1


if __name__ == "__main__":
    sys.exit(main())
