# -*- coding: utf-8 -*-
r"""data/tdx_bridge.py — 通达信终端桥接（DSHQuant 侧统一入口）

■ 这个模块解决什么
  把「DSH × 通达信」的全部能力收进 DSHQuant 一条 CLI，供管线、计划任务、Deck 命令调用：
    1) 状态：客户端进程 / TdxQuant 可用性 / 板块与信号文件
    2) 行情：TQ K 线、快照、基础信息、更多信息、股本、除权、交易日历（价格=元、量=股、额=元）
    3) 公式：枚举客户端公式、批量跑指标/条件选股（229 指标 + 108 选股）
    4) 板块：读 / 建 / 增 / 删 / 覆盖 T0002/blocknew（含备份、原子写、回读校验）
    5) 自选股：读 / 加 / 删 / 覆盖 zxg.blk（同上安全流程）
    6) 外部数据：读写 T0002/signals/extern_user.txt（GBK，公式侧 EXTERNSTR/EXTERNVALUE）
    7) 交易：账户/持仓/委托查询，下单两段式（prepare 出票 → commit 提交）、撤单（护栏+审计）
    8) 窗口：枚举、截图、SendKeys、剪贴板（PowerShell + Win32）
    9) 东财补充：全市场快照（clist → datacenter 估值表 → 新浪回退，source 字段标明来源）

■ 与既有模块的关系（不重复造轮子）
  · 数据域适配层仍是 data/tdxquant_source.py（本模块只补它没有的公式/账户/交易/写入能力）
  · 自选股已有 deck/tdx_watchlist.py（add-only、带 stock_basic 校验）；本模块的 watchlist 提供
    list/remove/replace，安全流程与板块一致
  · 7709 行情仍走 data/tdx_source.py / eltdx；本模块的 quote 走 TQ 快照（单只秒级）

■ 单位口径（与 data/tdxquant_source.py 一致）
  价格=元；成交量=股；成交额=元（TQ 原始 amount 单位是万元，这里 ×1e4）

■ 用法
  python -m data.tdx_bridge status --json
  python -m data.tdx_bridge formula-run --type 1 --name UPN --codes 600300,000001 --json
  python -m data.tdx_bridge block-write --block DSH今日 --action add --codes 600300,000001
  python -m data.tdx_bridge signals-write --entries "600300|事件|0.87,000001|事件|0.62"
  python -m data.tdx_bridge trade-prepare --code 600300 --side buy --volume 100 --price 2.5
  python -m data.tdx_bridge trade-commit --ticket ABC123
  python -m data.tdx_bridge screenshot --out logs/tdx_shot.png
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE = Path(__file__).resolve().parent.parent

# ------------------------------------------------------------------ 路径与配置


def _tdx_home() -> Path:
    env = os.environ.get("TDX_HOME") or os.environ.get("TDX_DIR")
    cands = [Path(env)] if env else []
    try:
        cfg_home = (globals().get("CFG") or {}).get("tdx_home")
        if cfg_home:
            cands.insert(0, Path(str(cfg_home)))
    except Exception:
        pass
    cands += [Path(r"C:\new_tdx64"), Path(r"C:\new_tdx"), Path(r"D:\new_tdx64")]
    # 运行中的客户端优先
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Process TdxW -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Path"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)
        p = (r.stdout or "").strip().splitlines()
        if p and p[0].lower().endswith(".exe"):
            cands.insert(0, Path(p[0]).parent)
    except Exception:
        pass
    for c in cands:
        if c and (c / "T0002").is_dir():
            return c
    return Path(r"C:\new_tdx64")


def _params() -> Dict[str, Any]:
    try:
        import yaml  # type: ignore
        p = BASE / "config" / "params.yaml"
        if p.exists():
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            return (d.get("data") or {}).get("tdx_bridge") or (d.get("tdx_bridge") or {})
    except Exception:
        pass
    return {}


CFG = _params() or {}
TDX_HOME = _tdx_home()
BLOCKNEW = TDX_HOME / "T0002" / "blocknew"
SIGNALS = TDX_HOME / "T0002" / "signals" / "extern_user.txt"
BACKUP_ROOT = BLOCKNEW / "backups" / "dsh-quant"
TQ_DIR = Path(str(CFG.get("tqcenter_dir") or (TDX_HOME / "PYPlugins" / "sys")))
TRADE_STATE = BASE / "data" / "cache" / "tdx_trade_tickets.json"
TRADE_AUDIT = BASE / "logs" / "tdx_trade_audit.jsonl"

CFG_NAMES = ("blockname", "blocknew", "block")  # 兼容不同版本命名，下面用固定名


# ------------------------------------------------------------------ 小工具


def _ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _backup(files: List[Path]) -> str:
    d = BACKUP_ROOT / _ts()
    d.mkdir(parents=True, exist_ok=True)
    for f in files:
        if f.exists():
            shutil.copy2(f, d / f.name)
    (d / "_manifest.json").write_text(_json({"at": datetime.now().isoformat(), "files": [str(x) for x in files]}), encoding="utf-8")
    return str(d)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".dsh_tmp_{os.getpid()}")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def norm_code(code: str) -> str:
    m = re.search(r"(\d{6})", str(code))
    if not m:
        raise ValueError(f"证券代码不合法：{code}")
    return m.group(1)


def market_of(code6: str) -> int:
    if code6.startswith("92") or code6.startswith(("83", "87", "88")):
        return 2          # 北交所（920xxx/83xxxx/87xxxx/88xxxx）
    if code6.startswith(("6", "9", "5")):
        return 1          # 沪市（含 900 沪B、5xx 沪基金）
    if code6.startswith("4"):
        return 2          # 北交所 43xxxx
    return 0              # 深市


def tq_code(code: str) -> str:
    c = norm_code(code)
    return f"{c}.{'SH' if market_of(c) == 1 else ('BJ' if market_of(c) == 2 else 'SZ')}"


def _client_pid() -> Optional[int]:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq TdxW.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, encoding="gbk", errors="replace", timeout=8).stdout or ""
        m = re.search(r'"TdxW\.exe","(\d+)"', out, re.I)
        return int(m.group(1)) if m else None
    except Exception:
        return None


# ------------------------------------------------------------------ TdxQuant


_TQ = None


def tq(force: bool = False):
    """惰性加载 tqcenter（类级单例，进程内只初始化一次）。"""
    global _TQ
    if _TQ is not None and not force:
        return _TQ
    sys.path.insert(0, str(TQ_DIR))
    from tqcenter import tq as _tq  # noqa: WPS433
    _tq.initialize(str(BASE / "data" / "tdx_bridge.py"))
    _TQ = _tq
    return _TQ


def tq_status() -> Dict[str, Any]:
    out: Dict[str, Any] = {"tdxHome": str(TDX_HOME), "tqDir": str(TQ_DIR), "clientPid": _client_pid()}
    try:
        t = tq()
        out["tq"] = {"ok": True, "version": _safe(t.get_version)}
    except Exception as e:  # noqa: BLE001
        out["tq"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    for name, fn in (("formulas", lambda: {"indicator": len(tq().formula_get_all(0)), "picker": len(tq().formula_get_all(1))}),
                     ("sectors", lambda: len(tq().get_sector_list(0)))):
        try:
            out[name] = fn()
        except Exception as e:  # noqa: BLE001
            out[name] = {"error": str(e)[:120]}
    try:
        out["blocknew"] = {"exists": BLOCKNEW.is_dir(), "files": len([p for p in BLOCKNEW.glob("*.blk")]) if BLOCKNEW.is_dir() else 0}
        out["signals"] = {"exists": SIGNALS.exists(), "bytes": SIGNALS.stat().st_size if SIGNALS.exists() else 0}
    except Exception:
        pass
    out["ok"] = bool(out.get("tq", {}).get("ok"))
    return out


def _safe(fn, *a, **kw):
    try:
        v = fn(*a, **kw)
        return v if isinstance(v, (dict, list, str, int, float, bool, type(None))) else str(v)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def tq_bars(codes: List[str], period: str = "1d", count: int = 10, start: str = "", end: str = "",
            adjust: str = "none") -> Dict[str, Any]:
    t = tq()
    dfm = t.get_market_data(field_list=[], stock_list=[tq_code(c) for c in codes], period=period,
                            start_time=start, end_time=end, count=int(count), dividend_type=adjust)
    rows: List[Dict[str, Any]] = []
    if isinstance(dfm, dict):
        for code in [tq_code(c) for c in codes]:
            frame = dfm.get("Close")
            if frame is None or code not in getattr(frame, "columns", []):
                continue
            for stamp in list(frame.index):
                row: Dict[str, Any] = {"code": code, "datetime": str(stamp)}
                for field, table in dfm.items():
                    try:
                        if code in table.columns:
                            row[str(field).lower()] = _num(table.at[stamp, code])
                    except Exception:
                        continue
                if row.get("volume") is not None:
                    row["volume_shares"] = row["volume"]
                if row.get("amount") is not None:
                    row["amount_yuan"] = round(row["amount"] * 10000, 2)
                rows.append(row)
    return {"ok": True, "period": period, "count": len(rows), "rows": rows}


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return None if f != f else f
    except Exception:
        return None


def tq_snapshot(codes: List[str]) -> Dict[str, Any]:
    t = tq()
    data = t.get_market_snapshot_batch([tq_code(c) for c in codes]) if len(codes) > 1 else t.get_market_snapshot(stock_code=tq_code(codes[0]))
    return {"ok": True, "rows": _safe(lambda: data)}


def tq_formula_list(kind: int = 0) -> Dict[str, Any]:
    items = tq().formula_get_all(int(kind))
    return {"ok": True, "type": int(kind), "count": len(items), "items": items}


def tq_formula_run(name: str, codes: List[str], kind: int = 0, arg: str = "", period: str = "1d",
                   count: int = 0, return_count: int = 1, start: str = "", end: str = "",
                   back_test: bool = False) -> Dict[str, Any]:
    res = tq().formula_process_mul(
        formula_name=name, formula_arg=arg, formula_type=int(kind),
        return_count=int(return_count), stock_list=[tq_code(c) for c in codes],
        stock_period=period, start_time=start, end_time=end, count=int(count),
        back_test=bool(back_test))
    ok = not (isinstance(res, dict) and str(res.get("ErrorId")) not in ("0", "None"))
    return {"ok": ok, "name": name, "type": int(kind), "result": _safe(lambda: res)}


ACCOUNT_TYPES = ("stock", "credit")


def _account_handle(account_id: Optional[int] = None, account: str = "", account_type: Optional[str] = None) -> Tuple[int, str]:
    """取交易账户句柄。

    ★2026-12-05 实测：本机券商是**信用账户**，`stock_account('', 'stock')` 返回 -1，
      `stock_account('', 'credit')` 返回 1。所以默认按 stock → credit 顺序自动探测；
      显式给 account_type 时只试那一种。
    """
    t = tq()
    if account_id not in (None, ""):
        return int(account_id), (account_type or "")
    for typ in ([account_type] if account_type else list(ACCOUNT_TYPES)):
        try:
            aid = t.stock_account(account, typ)
        except Exception:
            continue
        if aid is not None and int(aid) >= 0:
            return int(aid), typ
    return -1, ""


def tq_account(kind: str = "asset", account_id: Optional[int] = None,
               account: str = "", account_type: Optional[str] = None) -> Dict[str, Any]:
    t = tq()
    aid, typ = _account_handle(account_id, account, account_type)
    if aid < 0:
        return {"ok": False, "error": "资金账户未登录或不存在（需在通达信金融终端里登录券商交易）", "accountId": aid}
    fn = {"asset": t.query_stock_asset, "positions": t.query_stock_positions,
          "orders": t.query_stock_orders, "history": t.query_history_trade}[kind]
    return {"ok": True, "accountId": aid, "accountType": typ, "kind": kind, "data": _safe(lambda: fn(aid))}


# ------------------------------------------------------------------ 板块 / 自选股

CFG_RECORD, NAME_LEN = 120, 50


def _gbk_fixed(text: str, length: int) -> bytes:
    raw = str(text).encode("gbk", "replace")[:length]
    return raw + b"\x00" * (length - len(raw))


def _gbk_strip(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("gbk", "replace").strip()


def _parse_cfg(raw: bytes) -> List[Dict[str, Any]]:
    out = []
    for i in range(len(raw) // CFG_RECORD):
        rec = raw[i * CFG_RECORD:(i + 1) * CFG_RECORD]
        name = _gbk_strip(rec[:NAME_LEN])
        fname = _gbk_strip(rec[NAME_LEN:])
        if name or fname:
            out.append({"name": name, "filename": fname or name, "index": i})
    return out


def _parse_blk(raw: bytes) -> List[Dict[str, Any]]:
    out = []
    for line in raw.decode("ascii", "ignore").splitlines():
        line = line.strip()
        m = re.fullmatch(r"([012])(\d{6})", line)
        if m:
            out.append({"market": int(m.group(1)), "code": m.group(2), "full": ("SH" if m.group(1) == "1" else ("BJ" if m.group(1) == "2" else "SZ")) + m.group(2)})
        elif re.fullmatch(r"\d{6}", line):
            out.append({"market": None, "code": line, "full": line})
    return out


def _serialize_blk(entries: List[Dict[str, Any]]) -> bytes:
    lines = [f"{e['market'] if e.get('market') is not None else market_of(e['code'])}{e['code']}" for e in entries]
    return (("\r\n".join(lines) + "\r\n") if lines else "").encode("ascii")


def block_list() -> Dict[str, Any]:
    cfg = BLOCKNEW / "blocknew.cfg"
    raw = cfg.read_bytes() if cfg.exists() else b""
    blocks = []
    for b in _parse_cfg(raw):
        f = BLOCKNEW / f"{b['filename']}.blk"
        codes = _parse_blk(f.read_bytes()) if f.exists() else []
        blocks.append({**b, "codes": codes, "count": len(codes), "fileExists": f.exists(), "orphan": False})
    known = {b["filename"].lower() for b in blocks}
    for f in sorted(BLOCKNEW.glob("*.blk")):
        if f.stem.lower() in known:
            continue
        codes = _parse_blk(f.read_bytes())
        blocks.append({"name": f.stem, "filename": f.stem, "codes": codes, "count": len(codes), "fileExists": True, "orphan": True})
    return {"ok": True, "dir": str(BLOCKNEW), "cfgBytes": len(raw), "blocks": blocks}


def block_write(block: str, action: str, codes: List[str], allow_empty: bool = False) -> Dict[str, Any]:
    if action not in ("create", "add", "remove", "replace", "delete"):
        raise ValueError(f"不支持的 action：{action}")
    BLOCKNEW.mkdir(parents=True, exist_ok=True)
    cfg_path = BLOCKNEW / "blocknew.cfg"
    blocks = _parse_cfg(cfg_path.read_bytes()) if cfg_path.exists() else []
    target = next((b for b in blocks if b["name"] == block or b["filename"] == block), None)

    if action == "delete":
        if not target:
            raise ValueError(f"板块不存在：{block}")
        keep = [b for b in blocks if b is not target]
        backup = _backup([cfg_path, BLOCKNEW / f"{target['filename']}.blk"])
        _atomic_write(cfg_path, b"".join(_gbk_fixed(b["name"], NAME_LEN) + _gbk_fixed(b["filename"], 120 - NAME_LEN) for b in keep))
        blk = BLOCKNEW / f"{target['filename']}.blk"
        moved = ""
        if blk.exists():
            moved = str(Path(backup) / blk.name)
            shutil.move(str(blk), moved)
        return {"ok": True, "action": action, "removed": target, "backup": backup, "movedFile": moved}

    requested = [{"code": norm_code(c), "market": market_of(norm_code(c))} for c in codes]
    if action != "replace" and not requested:
        raise ValueError("add/remove 至少需要一个代码")
    if action == "replace" and not requested and not allow_empty:
        raise ValueError("replace 会清空板块，需要 allow_empty=True")

    created = False
    if not target:
        base = re.sub(r"[^0-9A-Za-z_]", "", block)
        if base and len(base) >= 4 and not re.search(r"[^0-9A-Za-z_]", block):
            filename = base
        else:
            # 中文名只保留在 cfg 显示名里；文件名加短哈希避免「DSH东财筛选」与「DSH通达信筛选」撞名
            h = 0
            for ch in block:
                h = (h * 31 + ord(ch)) & 0xFFFFFFFF
            filename = f"{base or 'DSH'}{h:x}"[-40:]
        if any(b["filename"].lower() == filename.lower() for b in blocks):
            raise ValueError(f"板块文件名冲突：{filename}")
        target = {"name": block, "filename": filename}
        blocks.append(target)
        created = True

    blk = BLOCKNEW / f"{target['filename']}.blk"
    before = _parse_blk(blk.read_bytes()) if blk.exists() else []
    if action in ("create", "replace"):
        after = requested
    elif action == "add":
        seen = {f"{e['market'] if e.get('market') is not None else market_of(e['code'])}{e['code']}" for e in before}
        after = list(before)
        for e in requested:
            k = f"{e['market']}{e['code']}"
            if k not in seen:
                seen.add(k)
                after.append(e)
    else:
        drop = {f"{e['market']}{e['code']}" for e in requested}
        after = [e for e in before if f"{e['market'] if e.get('market') is not None else market_of(e['code'])}{e['code']}" not in drop]

    backup = _backup([cfg_path, blk])
    cfg_bytes = b"".join(_gbk_fixed(b["name"], NAME_LEN) + _gbk_fixed(b["filename"], 120 - NAME_LEN) for b in blocks)
    try:
        _atomic_write(blk, _serialize_blk(after))
        _atomic_write(cfg_path, cfg_bytes)
    except Exception as e:  # noqa: BLE001
        for f in (cfg_path, blk):
            src = Path(backup) / f.name
            if src.exists():
                shutil.copy2(src, f)
        raise RuntimeError(f"写入失败已回滚：{e}") from e

    verify = _parse_blk(blk.read_bytes())
    expect = [f"{e['market'] if e.get('market') is not None else market_of(e['code'])}{e['code']}" for e in after]
    got = [f"{e['market'] if e.get('market') is not None else market_of(e['code'])}{e['code']}" for e in verify]
    if expect != got:
        raise RuntimeError(f"回读校验失败，备份：{backup}")
    return {"ok": True, "action": action, "block": {"name": target["name"], "filename": target["filename"], "created": created},
            "before": len(before), "after": len(verify), "codes": verify, "backup": backup, "verified": True}


def watchlist(action: str = "list", codes: Optional[List[str]] = None, allow_empty: bool = False) -> Dict[str, Any]:
    f = BLOCKNEW / "zxg.blk"
    entries = _parse_blk(f.read_bytes()) if f.exists() else []
    if action == "list":
        return {"ok": True, "file": str(f), "count": len(entries), "codes": entries}
    requested = [{"code": norm_code(c), "market": market_of(norm_code(c))} for c in (codes or [])]
    if action == "add":
        if not requested:
            raise ValueError("add 至少需要一个代码")
        seen = {f"{e['market'] if e.get('market') is not None else market_of(e['code'])}{e['code']}" for e in entries}
        after = list(entries)
        for e in requested:
            k = f"{e['market']}{e['code']}"
            if k not in seen:
                seen.add(k)
                after.append(e)
    elif action == "remove":
        drop = {f"{e['market']}{e['code']}" for e in requested}
        after = [e for e in entries if f"{e['market'] if e.get('market') is not None else market_of(e['code'])}{e['code']}" not in drop]
    elif action == "replace":
        if not requested and not allow_empty:
            raise ValueError("replace 会清空自选股，需要 allow_empty=True")
        after = requested
    else:
        raise ValueError(f"不支持的 action：{action}")
    backup = _backup([f])
    try:
        _atomic_write(f, _serialize_blk(after))
    except Exception as e:  # noqa: BLE001
        src = Path(backup) / f.name
        if src.exists():
            shutil.copy2(src, f)
        raise RuntimeError(f"写入失败已回滚：{e}") from e
    verify = _parse_blk(f.read_bytes())
    if len(verify) != len(after):
        raise RuntimeError(f"回读校验失败，备份：{backup}")
    return {"ok": True, "action": action, "file": str(f), "before": len(entries), "after": len(verify),
            "codes": verify, "backup": backup, "verified": True}


# ------------------------------------------------------------------ 外部数据


def signals_parse() -> List[Dict[str, Any]]:
    if not SIGNALS.exists():
        return []
    rows = []
    for line in SIGNALS.read_bytes().decode("gbk", "replace").splitlines():
        parts = line.strip().split("|")
        if len(parts) < 5:
            continue
        try:
            rows.append({"market": int(parts[0]), "code": parts[1].strip(), "signalId": int(parts[2]),
                         "text": parts[3], "value": float(parts[4])})
        except Exception:
            continue
    return rows


def signals(action: str = "list", entries: Optional[List[Dict[str, Any]]] = None, mode: str = "merge",
            allow_empty: bool = False) -> Dict[str, Any]:
    before = signals_parse()
    if action == "list":
        return {"ok": True, "file": str(SIGNALS), "count": len(before), "rows": before}
    if action == "clear":
        if not allow_empty:
            raise ValueError("clear 会清空外部数据，需要 allow_empty=True")
        rows = []
    else:
        rows = list(before) if mode == "merge" else []
        index = {(r["market"], r["code"], r["signalId"]): i for i, r in enumerate(rows)}
        for e in entries or []:
            item = {"market": int(e.get("market") if e.get("market") is not None else market_of(norm_code(e["code"]))),
                    "code": norm_code(e["code"]), "signalId": int(e.get("signalId") or 1),
                    "text": str(e.get("text") or ""), "value": float(e["value"])}
            if "|" in item["text"] or "\n" in item["text"]:
                raise ValueError("文字串不能包含 | 或换行")
            key = (item["market"], item["code"], item["signalId"])
            if key in index:
                rows[index[key]] = item
            else:
                index[key] = len(rows)
                rows.append(item)
    payload = "\r\n".join(f"{r['market']}|{r['code']}|{r['signalId']}|{r['text']}|{r['value']}" for r in rows)
    payload = (payload + "\r\n") if rows else ""
    SIGNALS.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup([SIGNALS])
    try:
        _atomic_write(SIGNALS, payload.encode("gbk", "replace"))
    except Exception as e:  # noqa: BLE001
        src = Path(backup) / SIGNALS.name
        if src.exists():
            shutil.copy2(src, SIGNALS)
        raise RuntimeError(f"写入失败已回滚：{e}") from e
    verify = signals_parse()
    return {"ok": True, "action": action, "file": str(SIGNALS), "before": len(before), "after": len(verify),
            "rows": verify, "backup": backup, "verified": len(verify) == len(rows)}


# ------------------------------------------------------------------ 交易（两段式）


def _trade_cfg() -> Dict[str, Any]:
    c = CFG.get("trade") or {}
    return {"enabled": bool(c.get("enabled", False)),
            "maxAmount": float(c.get("max_amount", 20000)),
            "maxOrdersPerDay": int(c.get("max_orders_per_day", 10)),
            "whitelist": [str(x) for x in (c.get("whitelist") or [])],
            "minIntervalSec": float(c.get("min_interval_sec", 30))}


def _audit(event: Dict[str, Any]) -> None:
    TRADE_AUDIT.parent.mkdir(parents=True, exist_ok=True)
    with open(TRADE_AUDIT, "a", encoding="utf-8") as fh:
        fh.write(_json({"at": datetime.now(timezone.utc).isoformat(), **event}) + "\n")


def _tickets() -> Dict[str, Any]:
    try:
        return json.loads(TRADE_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_tickets(d: Dict[str, Any]) -> None:
    TRADE_STATE.parent.mkdir(parents=True, exist_ok=True)
    TRADE_STATE.write_text(_json(d), encoding="utf-8")


def _today_commits() -> int:
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        n = 0
        for line in TRADE_AUDIT.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("action") == "commit" and r.get("ok") and str(r.get("at", ""))[:10] == today:
                n += 1
        return n
    except Exception:
        return 0


def _check_caps(payload: Dict[str, Any]) -> None:
    c = _trade_cfg()
    if not c["enabled"]:
        raise ValueError("交易开关未开（config/params.yaml → data.tdx_bridge.trade.enabled）")
    if payload["amount"] > c["maxAmount"]:
        raise ValueError(f"单笔金额 {payload['amount']:.2f} 元超过上限 {c['maxAmount']} 元")
    if _today_commits() >= c["maxOrdersPerDay"]:
        raise ValueError(f"今日已提交 {_today_commits()} 笔，达到上限 {c['maxOrdersPerDay']}")
    if c["whitelist"] and payload["code"] not in c["whitelist"]:
        raise ValueError(f"代码 {payload['code']} 不在交易白名单")


def trade_prepare(code: str, side: str, volume: int, price: float = 0.0, price_type: str = "limit",
                  reference_price: float = 0.0, account_id: Optional[int] = None,
                  account: str = "", account_type: Optional[str] = None) -> Dict[str, Any]:
    c6 = norm_code(code)
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy 或 sell")
    if int(volume) <= 0 or int(volume) % 100:
        raise ValueError("A 股委托股数必须是 100 的正整数倍")
    ptypes = {"limit": 0, "market": 1, "zt": 2, "dt": 3}
    if price_type not in ptypes:
        raise ValueError("price_type 只支持 limit/market/zt/dt")
    ref = float(reference_price or price)
    if price_type == "limit" and price <= 0:
        raise ValueError("限价单必须给出正的 price")
    if ref <= 0:
        ref = _last_price(c6)
    if ref <= 0:
        raise ValueError("缺少 reference_price，且取不到最新价")
    aid, typ = _account_handle(account_id, account, account_type)
    if aid < 0:
        raise ValueError("资金账户未登录或不存在（需在通达信金融终端里登录券商交易）")
    payload = {"accountId": aid, "accountType": typ, "code": c6, "side": side, "volume": int(volume),
               "priceType": ptypes[price_type], "priceTypeName": price_type,
               "price": float(price) if price_type == "limit" else ref, "referencePrice": ref,
               "amount": round(ref * int(volume), 2)}
    _check_caps(payload)
    ticket = os.urandom(6).hex().upper()
    d = _tickets()
    d[ticket] = {"payload": payload, "expiresAt": time.time() + 180, "used": False,
                 "createdAt": datetime.now().isoformat()}
    _save_tickets(d)
    _audit({"action": "prepare", "ok": True, "ticket": ticket, **payload})
    return {"ok": True, "ticket": ticket, "expiresInSec": 180, "order": payload,
            "summary": f"{'买入' if side == 'buy' else '卖出'} {c6} {volume} 股，{price_type}，参考价 {ref} 元，金额约 {payload['amount']:.2f} 元（账户 {payload['accountId']}/{payload.get('accountType') or '?'}）",
            "warning": "尚未下单。请把 summary 读给用户确认，用户同意后用同一 ticket 调 trade-commit（180 秒、一次性）。"}


def _last_price(code6: str) -> float:
    try:
        snap = tq().get_market_snapshot(stock_code=tq_code(code6))
        for k in ("Close", "Price", "close", "price", "LastClose"):
            if isinstance(snap, dict) and snap.get(k):
                return float(snap[k])
    except Exception:
        pass
    return 0.0


def trade_commit(ticket: str) -> Dict[str, Any]:
    d = _tickets()
    ent = d.get(str(ticket).strip().upper())
    if not ent:
        raise ValueError("ticket 不存在或已被清理，请重新 prepare")
    if ent.get("used"):
        raise ValueError("ticket 已使用过")
    if time.time() > float(ent.get("expiresAt", 0)):
        d.pop(ticket, None)
        _save_tickets(d)
        raise ValueError("ticket 已过期（180 秒），请重新 prepare")
    payload = ent["payload"]
    _check_caps(payload)
    res = tq().order_stock(account_id=payload["accountId"], stock_code=tq_code(payload["code"]),
                           order_type=0 if payload["side"] == "buy" else 1,
                           order_volume=payload["volume"], price_type=payload["priceType"],
                           price=payload["price"])
    ent["used"] = True
    d.pop(ticket, None)
    _save_tickets(d)
    ok = not (isinstance(res, dict) and str(res.get("ErrorId")) not in ("0", "None"))
    _audit({"action": "commit", "ok": ok, "ticket": ticket, "order": payload, "result": _safe(lambda: res)})
    return {"ok": ok, "ticket": ticket, "order": payload, "result": _safe(lambda: res),
            "warning": "委托已提交，请到通达信交易界面核对委托与成交。"}


def trade_cancel(order_id: str) -> Dict[str, Any]:
    res = tq().cancel_order_stock(str(order_id))
    _audit({"action": "cancel", "ok": True, "orderId": order_id, "result": _safe(lambda: res)})
    return {"ok": True, "orderId": order_id, "result": _safe(lambda: res)}


# ------------------------------------------------------------------ 窗口 / 截图

PS_WINDOW = r"""
param([string]$Action='info',[string]$Target='',[string]$OutPath='',[string]$Keys='')
$ErrorActionPreference='Stop'
try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
if (-not ('TdxWin2' -as [type])) {
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices; using System.Text;
public struct RECT { public int Left, Top, Right, Bottom; }
public class TdxWin2 {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool f);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
}
"@
}
function Get-Wins {
  $out=@()
  Get-Process TdxW -ErrorAction SilentlyContinue | ForEach-Object {
    $h=$_.MainWindowHandle; if($h -eq 0){ return }
    $r=New-Object RECT; [TdxWin2]::GetWindowRect($h,[ref]$r) | Out-Null
    $out += [pscustomobject]@{ pid=$_.Id; hwnd=[int64]$h; title=$_.MainWindowTitle;
      width=($r.Right-$r.Left); height=($r.Bottom-$r.Top); left=$r.Left; top=$r.Top;
      minimized=[TdxWin2]::IsIconic($h); foreground=([TdxWin2]::GetForegroundWindow() -eq $h) }
  }
  return $out
}
function Resolve-Win([string]$t){
  $w=@(Get-Wins); if($w.Count -eq 0){ throw '没有找到通达信窗口' }
  if([string]::IsNullOrWhiteSpace($t)){
    $fg = $w | Where-Object {$_.foreground} | Select-Object -First 1
    if($fg){ return $fg }
    return ($w | Sort-Object { $_.width*$_.height } -Descending | Select-Object -First 1)
  }
  foreach($x in $w){ if("$($x.pid)" -eq $t -or "$($x.hwnd)" -eq $t -or $x.title -like "*$t*"){ return $x } }
  throw "没有匹配的窗口: $t"
}
switch($Action){
  'info' { @{ ok=$true; windows=@(Get-Wins) } | ConvertTo-Json -Depth 5 -Compress }
  'focus' { $w=Resolve-Win $Target; [TdxWin2]::BringWindowToTop([IntPtr]$w.hwnd)|Out-Null; [TdxWin2]::SetForegroundWindow([IntPtr]$w.hwnd)|Out-Null; @{ ok=$true; window=$w } | ConvertTo-Json -Depth 5 -Compress }
  'screenshot' {
    $w=Resolve-Win $Target
    if([TdxWin2]::IsIconic([IntPtr]$w.hwnd)){ [TdxWin2]::ShowWindow([IntPtr]$w.hwnd,9)|Out-Null; Start-Sleep -Milliseconds 200 }
    $r=New-Object RECT; [TdxWin2]::GetWindowRect([IntPtr]$w.hwnd,[ref]$r)|Out-Null
    $wd=$r.Right-$r.Left; $ht=$r.Bottom-$r.Top
    if($wd -le 0 -or $ht -le 0){ throw '窗口尺寸无效' }
    if([string]::IsNullOrWhiteSpace($OutPath)){ throw '缺少 OutPath' }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutPath) | Out-Null
    $bmp=New-Object System.Drawing.Bitmap $wd,$ht; $g=[System.Drawing.Graphics]::FromImage($bmp); $dc=$g.GetHdc()
    try { $ok=[TdxWin2]::PrintWindow([IntPtr]$w.hwnd,$dc,2); if(-not $ok){ $ok=[TdxWin2]::PrintWindow([IntPtr]$w.hwnd,$dc,0) } } catch { $ok=$false }
    $g.ReleaseHdc($dc); $g.Dispose()
    if(-not $ok){ $bmp.Dispose(); $bmp=New-Object System.Drawing.Bitmap $wd,$ht; $g2=[System.Drawing.Graphics]::FromImage($bmp); $g2.CopyFromScreen($r.Left,$r.Top,0,0,(New-Object System.Drawing.Size $wd,$ht)); $g2.Dispose() }
    $bmp.Save($OutPath,[System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    @{ ok=$true; path=(Get-Item $OutPath).FullName; width=$wd; height=$ht; bytes=(Get-Item $OutPath).Length; window=$w } | ConvertTo-Json -Depth 5 -Compress
  }
  'sendkeys' { $w=Resolve-Win $Target; [TdxWin2]::SetForegroundWindow([IntPtr]$w.hwnd)|Out-Null; Start-Sleep -Milliseconds 150; [System.Windows.Forms.SendKeys]::SendWait($Keys); @{ ok=$true; sent=$Keys } | ConvertTo-Json -Depth 5 -Compress }
  default { throw "未知动作: $Action" }
}
"""


def _ps(action: str, target: str = "", out_path: str = "", keys: str = "") -> Dict[str, Any]:
    tmp = Path(os.environ.get("TEMP", str(BASE))) / f"tdx_bridge_win_{os.getpid()}.ps1"
    tmp.write_text(PS_WINDOW, encoding="utf-8-sig")
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(tmp),
           "-Action", action]
    if target:
        cmd += ["-Target", target]
    if out_path:
        cmd += ["-OutPath", out_path]
    if keys:
        cmd += ["-Keys", keys]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60000)
    out = (r.stdout or "").strip().splitlines()
    if out:
        try:
            return json.loads(out[-1])
        except Exception:
            pass
    return {"ok": False, "error": (r.stderr or r.stdout or "窗口操作无返回")[:300]}


# ------------------------------------------------------------------ 东财快照


UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36"


def _http_json(url: str, referer: str = "https://quote.eastmoney.com/", timeout: int = 12) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer, "Accept": "application/json,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def em_snapshot(page: int = 1, page_size: int = 100, sort_field: str = "f3") -> Dict[str, Any]:
    attempts = []
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
    url = ("https://push2.eastmoney.com/api/qt/clist/get?pn=%d&pz=%d&po=1&np=1"
           "&ut=bd1d9ddb04089700cf9c27f6f7426281&fltt=2&invt=2&fid=%s&fs=%s"
           "&fields=f2,f3,f4,f5,f6,f7,f8,f9,f10,f12,f14,f15,f16,f17,f18,f20,f21,f23"
           % (page, min(page_size, 200), sort_field, urllib.parse.quote(fs, safe="")))
    try:
        j = _http_json(url)
        diff = j["data"]["diff"]
        rows = diff if isinstance(diff, list) else list(diff.values())
        return {"ok": True, "source": "eastmoney-clist", "total": j["data"].get("total"), "rows": rows}
    except Exception as e:  # noqa: BLE001
        attempts.append({"source": "eastmoney-clist", "error": f"{type(e).__name__}: {str(e)[:120]}"})
    try:
        head = _http_json("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_VALUEANALYSIS_DET"
                          "&columns=TRADE_DATE&pageNumber=1&pageSize=1&sortTypes=-1&sortColumns=TRADE_DATE",
                          referer="https://data.eastmoney.com/")
        trade_date = str(head["result"]["data"][0]["TRADE_DATE"])[:10]
        q = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_VALUEANALYSIS_DET"
             "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,CLOSE_PRICE,CHANGE_RATE,TOTAL_MARKET_CAP,TOTAL_SHARES,PE_TTM,PB_MRQ,BOARD_NAME"
             "&filter=" + urllib.parse.quote(f"(TRADE_DATE='{trade_date}')") +
             f"&pageNumber={page}&pageSize={min(page_size, 500)}&sortTypes=-1&sortColumns=TOTAL_MARKET_CAP")
        j = _http_json(q, referer="https://data.eastmoney.com/")
        return {"ok": True, "source": "eastmoney-valuation", "tradeDate": trade_date,
                "total": j["result"].get("count"), "attempts": attempts,
                "rows": [{"code": r["SECURITY_CODE"], "name": r["SECURITY_NAME_ABBR"], "price": r.get("CLOSE_PRICE"),
                          "changePct": r.get("CHANGE_RATE"), "pe": r.get("PE_TTM"), "pb": r.get("PB_MRQ"),
                          "totalMarketCap": r.get("TOTAL_MARKET_CAP"), "board": r.get("BOARD_NAME")}
                         for r in j["result"]["data"]]}
    except Exception as e:  # noqa: BLE001
        attempts.append({"source": "eastmoney-valuation", "error": f"{type(e).__name__}: {str(e)[:120]}"})
    raise RuntimeError(f"东财快照不可用：{attempts}")


# ------------------------------------------------------------------ CLI


def _codes(text: str) -> List[str]:
    return [x.strip() for x in re.split(r"[,，\s]+", text or "") if x.strip()]


def _entries(text: str) -> List[Dict[str, Any]]:
    out = []
    for chunk in (text or "").split(","):
        parts = chunk.split("|")
        if len(parts) >= 3:
            out.append({"code": parts[0], "text": parts[1], "value": float(parts[2])})
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="通达信终端桥接（DSHQuant）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")

    for name in ("quote", "snapshot"):
        q = sub.add_parser(name)
        q.add_argument("--codes", required=True)

    k = sub.add_parser("bars")
    k.add_argument("--codes", required=True)
    k.add_argument("--period", default="1d")
    k.add_argument("--count", type=int, default=10)
    k.add_argument("--start", default="")
    k.add_argument("--end", default="")
    k.add_argument("--adjust", default="none")

    fl = sub.add_parser("formula-list")
    fl.add_argument("--type", type=int, default=0)

    fr = sub.add_parser("formula-run")
    fr.add_argument("--name", required=True)
    fr.add_argument("--codes", required=True)
    fr.add_argument("--type", type=int, default=0)
    fr.add_argument("--arg", default="")
    fr.add_argument("--period", default="1d")
    fr.add_argument("--count", type=int, default=0)
    fr.add_argument("--return-count", type=int, default=1)
    fr.add_argument("--start", default="")
    fr.add_argument("--end", default="")
    fr.add_argument("--back-test", action="store_true")

    sl = sub.add_parser("sector-list")
    sl.add_argument("--type", type=int, default=0)
    ss = sub.add_parser("sector-stocks")
    ss.add_argument("--block", required=True)

    sub.add_parser("block-list")
    bw = sub.add_parser("block-write")
    bw.add_argument("--block", required=True)
    bw.add_argument("--action", required=True, choices=["create", "add", "remove", "replace", "delete"])
    bw.add_argument("--codes", default="")
    bw.add_argument("--allow-empty", action="store_true")

    wl = sub.add_parser("watchlist")
    wl.add_argument("--action", default="list", choices=["list", "add", "remove", "replace"])
    wl.add_argument("--codes", default="")
    wl.add_argument("--allow-empty", action="store_true")

    sg = sub.add_parser("signals")
    sg.add_argument("--action", default="list", choices=["list", "write", "clear"])
    sg.add_argument("--entries", default="", help='形如 "600300|事件|0.87,000001|事件|0.62"')
    sg.add_argument("--mode", default="merge", choices=["merge", "replace"])
    sg.add_argument("--allow-empty", action="store_true")

    ac = sub.add_parser("account")
    ac.add_argument("--kind", default="asset", choices=["asset", "positions", "orders", "history"])
    ac.add_argument("--account-id", type=int, default=None)
    ac.add_argument("--account", default="", help="资金账号（一般不用给，自动探测）")
    ac.add_argument("--account-type", default=None, choices=["stock", "credit"], help="账户类型，默认自动探测 stock→credit")

    tp = sub.add_parser("trade-prepare")
    tp.add_argument("--code", required=True)
    tp.add_argument("--side", required=True, choices=["buy", "sell"])
    tp.add_argument("--volume", type=int, required=True)
    tp.add_argument("--price", type=float, default=0.0)
    tp.add_argument("--price-type", default="limit", choices=["limit", "market", "zt", "dt"])
    tp.add_argument("--reference-price", type=float, default=0.0)
    tp.add_argument("--account-id", type=int, default=None)
    tp.add_argument("--account", default="")
    tp.add_argument("--account-type", default=None, choices=["stock", "credit"])

    tc = sub.add_parser("trade-commit")
    tc.add_argument("--ticket", required=True)
    tcl = sub.add_parser("trade-cancel")
    tcl.add_argument("--order-id", required=True)

    wi = sub.add_parser("window")
    wi.add_argument("--action", default="info", choices=["info", "focus", "sendkeys"])
    wi.add_argument("--target", default="")
    wi.add_argument("--keys", default="")
    sc = sub.add_parser("screenshot")
    sc.add_argument("--out", default=str(BASE / "logs" / "tdx_shot.png"))
    sc.add_argument("--target", default="")

    em = sub.add_parser("em-snapshot")
    em.add_argument("--page", type=int, default=1)
    em.add_argument("--page-size", type=int, default=100)
    em.add_argument("--sort-field", default="f3")
    # ★2026-12-05：--json 允许写在子命令后面（计划任务/launcher 两种顺序都兼容）
    for _sp in sub.choices.values():
        _sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    real_out = sys.stdout
    sys.stdout = sys.stderr  # tqcenter 会往 stdout 打中文横幅，全部赶到 stderr，保证 --json 纯净
    out: Any
    try:
        if args.cmd == "status":
            out = tq_status()
        elif args.cmd in ("quote", "snapshot"):
            out = tq_snapshot(_codes(args.codes))
        elif args.cmd == "bars":
            out = tq_bars(_codes(args.codes), args.period, args.count, args.start, args.end, args.adjust)
        elif args.cmd == "formula-list":
            out = tq_formula_list(args.type)
        elif args.cmd == "formula-run":
            out = tq_formula_run(args.name, _codes(args.codes), args.type, args.arg, args.period,
                                 args.count, args.return_count, args.start, args.end, args.back_test)
        elif args.cmd == "sector-list":
            out = {"ok": True, "sectors": tq().get_sector_list(args.type)}
        elif args.cmd == "sector-stocks":
            out = {"ok": True, "block": args.block, "stocks": tq().get_stock_list_in_sector(args.block)}
        elif args.cmd == "block-list":
            out = block_list()
        elif args.cmd == "block-write":
            out = block_write(args.block, args.action, _codes(args.codes), args.allow_empty)
        elif args.cmd == "watchlist":
            out = watchlist(args.action, _codes(args.codes), args.allow_empty)
        elif args.cmd == "signals":
            out = signals(args.action, _entries(args.entries), args.mode, args.allow_empty)
        elif args.cmd == "account":
            out = tq_account(args.kind, args.account_id, args.account, args.account_type)
        elif args.cmd == "trade-prepare":
            out = trade_prepare(args.code, args.side, args.volume, args.price, args.price_type,
                                args.reference_price, args.account_id, args.account, args.account_type)
        elif args.cmd == "trade-commit":
            out = trade_commit(args.ticket)
        elif args.cmd == "trade-cancel":
            out = trade_cancel(args.order_id)
        elif args.cmd == "window":
            out = _ps(args.action, args.target, "", args.keys)
        elif args.cmd == "screenshot":
            out = _ps("screenshot", args.target, args.out)
        elif args.cmd == "em-snapshot":
            out = em_snapshot(args.page, args.page_size, args.sort_field)
        else:
            raise ValueError(f"未知命令：{args.cmd}")
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        if _TQ is not None:
            try:
                _TQ.close()
            except Exception:
                pass
        sys.stdout = real_out
    if getattr(args, "json", False):
        print(_json(out))
    elif isinstance(out, dict) and out.get("ok") is False:
        print(f"[FAIL] {out.get('error')}")
    else:
        print(_json({k: v for k, v in out.items() if k not in ("rows", "blocks", "codes", "sectors")}))
        for key in ("rows", "blocks", "codes", "sectors"):
            if key in out:
                print(f"{key}: {_json(out[key])[:2000]}")
    return 0 if (isinstance(out, dict) and out.get("ok") is not False) else 1


if __name__ == "__main__":
    sys.exit(main())
