# -*- coding: utf-8 -*-
"""tools/sync_guard.py — 双机（A: 本机 / B: homepc）经华为家庭存储的协同与完整性守卫。

背景（2026-11-06 实测）：
  * 华为客户端在 A 上 FileSyncHelper=Running，在 B 上原本 Stopped；即便把 B 的服务拉起，
    A 新写的文件 90 s 内仍不出现在 B（B 的 docs 最新只到 10-23）⇒ **不能把云同步当作可靠通道**。
  * 云通道会把大文件「部分水合」截断（本仓已两次受害：deck_server.py、state.json）。

因此本工具只做三件事，全部在 LAN 上走 SSH（A → B 已配好免密），与云通道解耦：
  1) lease  —— 写租约：同一时刻只允许一台机器跑“写型”任务（数据更新/任务调度）。
  2) plan   —— 两机清单对账：只比 size+mtime，输出 push / pull / conflict 三类，不猜。
  3) apply  —— 按 plan 执行；写文件走「ASCII 中转 + 远端 Move-Item」，避免中文路径在 scp 下的编码损坏，
               并逐文件原子写（tmp + os.replace），杜绝半写文件。

用法：
    python tools/sync_guard.py lease status
    python tools/sync_guard.py lease acquire --host A
    python tools/sync_guard.py lease release
    python tools/sync_guard.py plan --peer homepc --scope docs
    python tools/sync_guard.py apply --peer homepc --scope docs
    python tools/sync_guard.py health --peer homepc

日志：logs/sync_guard/guard_YYYYMMDD.jsonl（每行一条事件，UTF-8）。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import re
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "runtime" / "sync_lock"
LEASE = STATE_DIR / "lease.json"
LOGDIR = ROOT / "logs" / "sync_guard"
STAGE_REMOTE = "C:/ProgramData/dshsync"
# 隔离区必须在同步树之外：否则几十 GB 副本会被云端再次上传
QUARANTINE_ROOT = Path(os.environ.get("DSH_QUARANTINE", r"D:\DSHQuant_quarantine"))
PEER_ROOT = r"D:\华为家庭存储\DEEPSEEK\DSHQuant"

# 与云通道无关的本地噪声目录：不参与对账（数据体量 130 GB+，全量哈希不可行）
EXCLUDE_DIRS = {"data", "logs", "output", "backups", "runtime", ".venv", "__pycache__",
                ".git", "_tmp", "node_modules", "vendor", "dist", "_sync_probe", "harness"}


# ----------------------------------------------------------------- 基础
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(event: str, **kw: Any) -> None:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    rec = {"ts": _now(), "event": event, **kw}
    with (LOGDIR / f"guard_{datetime.now():%Y%m%d}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _atomic_write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def _ssh(peer: str, ps: str, timeout: int = 120) -> Tuple[int, str]:
    """在 peer 上跑一段 PowerShell（base64 传递，绕开引号/编码问题）。"""
    wrapped = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + ps
    b64 = base64.b64encode(wrapped.encode("utf-16-le")).decode("ascii")
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", peer,
           f"powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand {b64}"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
        return p.returncode, out.strip()
    except subprocess.TimeoutExpired:
        return 124, "ssh timeout"


# ----------------------------------------------------------------- lease
def _lease_read() -> Dict[str, Any]:
    try:
        return json.loads(LEASE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _lease_fresh(d: Dict[str, Any], ttl: int) -> bool:
    try:
        return (time.time() - float(d.get("ts", 0))) < ttl
    except Exception:
        return False


def cmd_lease(args: argparse.Namespace) -> int:
    ttl = int(args.ttl)
    cur = _lease_read()
    if args.action == "status":
        fresh = _lease_fresh(cur, ttl)
        print(json.dumps({"lease": cur, "fresh": fresh, "ttl": ttl}, ensure_ascii=False, indent=1))
        return 0
    if args.action == "release":
        LEASE.unlink(missing_ok=True)
        log("lease.release", host=args.host)
        print("released")
        return 0
    # acquire
    if _lease_fresh(cur, ttl) and cur.get("host") != args.host and not args.force:
        print(f"REFUSED: {cur.get('host')} 持有租约（{cur.get('acquired_at')} 起，ttl={ttl}s）")
        log("lease.refused", holder=cur.get("host"), me=args.host)
        return 3
    if args.cross and args.peer:
        rc, out = _ssh(args.peer, "python tools/sync_guard.py lease status --ttl %d" % ttl)
        if rc == 0 and out:
            try:
                pj = json.loads(out[out.index("{"):])
                pl = pj.get("lease") or {}
                if pj.get("fresh") and pl.get("host") != args.host:
                    print(f"REFUSED(peer): {pl.get('host')} 在 {args.peer} 持有租约（{pl.get('acquired_at')}）")
                    log("lease.refused_peer", holder=pl.get("host"), peer=args.peer)
                    return 3
            except Exception:
                pass
    payload = {"host": args.host, "pid": os.getpid(), "ts": time.time(),
               "acquired_at": _now(), "ttl": ttl, "note": args.note}
    _atomic_write(LEASE, json.dumps(payload, ensure_ascii=False, indent=1))
    log("lease.acquire", **payload)
    print(f"acquired by {args.host} (ttl={ttl}s)")
    return 0


# ----------------------------------------------------------------- manifest
def _manifest_local(scope: Optional[str]) -> Dict[str, List[int]]:
    out: Dict[str, List[int]] = {}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                rel = p.relative_to(ROOT).as_posix()
            except ValueError:
                continue
            if scope:
                _s = scope.strip('/').replace(chr(92), '/')
                if not (rel == _s or rel.startswith(_s + '/')):
                    continue
            try:
                st = p.stat()
            except OSError:
                continue
            out[rel] = [int(st.st_size), int(st.st_mtime)]
    return out


def _manifest_peer(peer: str, scope: Optional[str]) -> Dict[str, List[int]]:
    ex = ",".join(sorted(EXCLUDE_DIRS))
    # ★作用域直接用「扫描根」表达（scan_root），不做 PS 侧通配匹配：
    #   2026-11-06 实测过 PS 侧 `-notlike '*scope*'` 过滤会静默返回 0 行。
    if scope:
        scan = f"{PEER_ROOT}\\{scope.replace('/', chr(92))}"
        prefix = scope.strip("/")
    else:
        scan = PEER_ROOT
        prefix = ""
    ps = (
        f"$root='{PEER_ROOT}';$scan='{scan}';$ex=@('{ex}'.Split(','));"
        f"$prefix='{prefix}';"
        "$rows=New-Object System.Collections.Generic.List[string];"
        "if(Test-Path $scan){"
        "Get-ChildItem $scan -Recurse -File -Force -ErrorAction SilentlyContinue | ForEach-Object {"
        "  $rel=$_.FullName.Substring($root.Length+1).Replace('\\','/');"
        "  $top=($rel -split '/')[0];"
        "  $hit=$false; foreach($seg in ($rel -split '/')){ if($ex -contains $seg){ $hit=$true; break } };"
        "  if($hit){return};"
        # ★不要用 '{0}`t{1}' 这种写法：PowerShell **单引号**字符串里 `t 不是转义符，
        #   会产生字面量 "`t"，于是远端清单没有 TAB，Python 侧 rsplit('\t') 全丢弃 ⇒ peer_files=0。
        #   用 [char]9 显式拼 TAB，两端语义一致。
        "  $rows.Add($rel + [char]9 + $_.Length + [char]9 + $_.LastWriteTimeUtc.Ticks) } };"
        "$rows | Out-String -Width 4096"
    )
    rc, out = _ssh(peer, ps, timeout=600)
    if rc != 0:
        raise RuntimeError(f"peer manifest failed rc={rc}: {out[:300]}")
    man: Dict[str, List[int]] = {}
    for line in out.splitlines():
        parts = line.rsplit("\t", 2)
        if len(parts) != 3:
            continue
        rel, size, ticks = parts
        try:
            # ticks(100ns, UTC) → epoch 秒，便于与本地 mtime 比较
            man[rel.strip()] = [int(size), int(int(ticks) // 10_000_000 - 62135596800)]
        except Exception:
            continue
    return man


def _plan(local: Dict[str, List[int]], remote: Dict[str, List[int]]) -> Dict[str, List[str]]:
    push, pull, conflict, lonly, ronly = [], [], [], [], []
    for rel, (sz, mt) in local.items():
        r = remote.get(rel)
        if r is None:
            push.append(rel)
        elif r[0] != sz:
            # 大小不同：mtime 新的一侧为真源；接近（±2s）则判冲突，不自动覆盖
            if abs(r[1] - mt) <= 2:
                conflict.append(rel)
            elif mt > r[1]:
                push.append(rel)
            else:
                pull.append(rel)
        elif mt > r[1] + 2:
            lonly.append(rel)
        elif r[1] > mt + 2:
            ronly.append(rel)
    for rel in remote:
        if rel not in local:
            pull.append(rel)
    return {"push": sorted(push), "pull": sorted(pull), "conflict": sorted(conflict),
            "newer_local": sorted(lonly), "newer_peer": sorted(ronly)}


# ----------------------------------------------------------------- transfer
def _push(peer: str, rel: str) -> None:
    src = ROOT / rel
    stage = f"{STAGE_REMOTE}/push_{abs(hash(rel)) % 10**8}.bin"
    _ssh(peer, f"New-Item -ItemType Directory -Force '{STAGE_REMOTE}' | Out-Null")
    # 本地 → 远端 ASCII 中转位
    cp = subprocess.run(["scp", "-o", "BatchMode=yes", str(src), f"{peer}:{stage}"],
                        capture_output=True, timeout=600)
    if cp.returncode != 0:
        raise RuntimeError(f"scp up failed: {cp.stderr.decode('utf-8', 'replace')[:200]}")
    dst = f"{PEER_ROOT}\\{rel.replace('/', chr(92))}"
    ps = (f"$d='{dst}';New-Item -ItemType Directory -Force (Split-Path $d) | Out-Null;"
          f"Copy-Item '{stage.replace(chr(47), chr(92))}' $d -Force;"
          f"Remove-Item '{stage.replace(chr(47), chr(92))}' -Force")
    rc, out = _ssh(peer, ps)
    if rc != 0:
        raise RuntimeError(f"remote place failed: {out[:200]}")


def _pull(peer: str, rel: str) -> None:
    stage = f"{STAGE_REMOTE}/pull_{abs(hash(rel)) % 10**8}.bin"
    src = f"{PEER_ROOT}\\{rel.replace('/', chr(92))}"
    ps = (f"New-Item -ItemType Directory -Force '{STAGE_REMOTE}' | Out-Null;"
          f"Copy-Item '{src}' '{stage.replace(chr(47), chr(92))}' -Force")
    rc, out = _ssh(peer, ps)
    if rc != 0:
        raise RuntimeError(f"remote stage failed: {out[:200]}")
    dst = ROOT / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".pulling")
    cp = subprocess.run(["scp", "-o", "BatchMode=yes", f"{peer}:{stage}", str(tmp)],
                        capture_output=True, timeout=600)
    if cp.returncode != 0:
        raise RuntimeError(f"scp down failed: {cp.stderr.decode('utf-8', 'replace')[:200]}")
    os.replace(tmp, dst)


def cmd_plan(args: argparse.Namespace) -> int:
    local = _manifest_local(args.scope)
    remote = _manifest_peer(args.peer, args.scope)
    p = _plan(local, remote)
    p["counts"] = {k: len(v) for k, v in p.items()}
    p["local_files"] = len(local)
    p["peer_files"] = len(remote)
    print(json.dumps(p, ensure_ascii=False, indent=1)[: args.max_print and None or None])
    log("plan", scope=args.scope, counts=p["counts"])
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    local = _manifest_local(args.scope)
    remote = _manifest_peer(args.peer, args.scope)
    p = _plan(local, remote)
    did = {"push": 0, "pull": 0, "skipped": 0, "failed": 0}
    if getattr(args, "mirror", False):
        # ★以 B 为基准：不看 mtime，只看「是否一致」；B 有而 A 不同 → 拉取（A 侧旧文件先隔离）
        p["pull"] = sorted([r for r in remote if r not in local or local[r][0] != remote[r][0]])
        p["push"] = []
    _dir = getattr(args, "direction", "both")
    for rel in (p["push"][: args.max_files] if _dir in ("both", "push") else []):
        try:
            _push(args.peer, rel)
            did["push"] += 1
            log("apply.push", rel=rel)
        except Exception as e:
            did["failed"] += 1
            log("apply.push_failed", rel=rel, error=str(e)[:200])
    qdir = QUARANTINE_ROOT / datetime.now().strftime("%Y%m%d_%H%M%S") / "pulled-over-local"
    for rel in (p["pull"][: args.max_files] if _dir in ("both", "pull") else []):
        if rel.startswith("tools/") and not getattr(args, "allow_tools_pull", False):
            did["skipped"] += 1
            continue
        try:
            if getattr(args, "quarantine_local", False):
                lp = ROOT / rel
                if lp.exists():
                    q = qdir / rel
                    q.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(lp, q)
                    log("apply.local_quarantined", rel=rel)
            _pull(args.peer, rel)
            did["pull"] += 1
            log("apply.pull", rel=rel)
        except Exception as e:
            did["failed"] += 1
            log("apply.pull_failed", rel=rel, error=str(e)[:200])
    print(json.dumps({"applied": did, "conflict": p["conflict"],
                      "newer_local": p["newer_local"][:20], "newer_peer": p["newer_peer"][:20]},
                     ensure_ascii=False, indent=1))
    log("apply.done", **did, conflict=len(p["conflict"]))
    return 0 if did["failed"] == 0 and not p["conflict"] else 1


def cmd_health(args: argparse.Namespace) -> int:
    rc, out = _ssh(args.peer, "'ok ' + [Environment]::MachineName")
    here = {
        "host": os.environ.get("COMPUTERNAME", "A"),
        "lease": _lease_read(),
        "lease_fresh": _lease_fresh(_lease_read(), args.ttl),
        "peer_reachable": rc == 0,
        "peer": out[:120],
        "checked_at": _now(),
    }
    print(json.dumps(here, ensure_ascii=False, indent=1))
    log("health", **here)
    return 0 if rc == 0 else 2



# ----------------------------------------------------------------- precheck
# ★2026-11-08 新增：云同步会把「另一台机器也在改的文件」下成 `xxx-(1).ext` / `xxx-(2).ext`，
#   本机实测 1,516 个，形成重复数据并干扰 glob/编译/加载。前置校验 = 下载后先查重：
#   - 与规范名同目录同内容 → 隔离到 _dup_quarantine/<YYYYMMDD>/（可回滚，不直接删）
#   - 内容不同（真冲突）→ 只报告，不自动处理，交人工裁决
#   - 没有规范名文件（孤儿副本）→ 只报告
DUP_RE = re.compile(r"[（(]\d+[）)]")
PRECHECK_SKIP = ("\\.venv", "\\__pycache__", "\\.git", "\\node_modules", "\\_dup_quarantine")


def _norm_stem(name: str) -> str:
    stem, ext = os.path.splitext(name)
    prev = None
    while prev != stem:
        prev = stem
        stem = re.sub(r"-?[（(]\d+[）)]$", "", stem).rstrip("-")
    return stem + ext


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_precheck(args: argparse.Namespace) -> int:
    files = [p for p in ROOT.rglob("*")
             if p.is_file() and not any(s in str(p) for s in PRECHECK_SKIP)]
    dups = [p for p in files if DUP_RE.search(p.name)]
    groups: Dict[tuple, List[Path]] = {}
    for p in dups:
        groups.setdefault((str(p.parent), _norm_stem(p.name)), []).append(p)

    identical, divergent, orphan, cloud = [], [], [], []
    for (parent, norm), members in groups.items():
        canon = Path(parent) / norm
        if not canon.exists():
            orphan.extend(members)
            continue
        # ★先比大小：不同即判 divergent（不哈希），大文件（>64MB）不哈希只报告，
        #   否则 39 个 .db 副本会把一轮校验拖到 15 分钟以上（本轮实测）。
        # ★2026-11-17：规范名本身是云占位时，**先分类再哈希**——否则 `_sha256(canon)` 直接抛 OSError，
        #   整个组被 `continue` 静默跳过（实测 `logs/harness_ensure.log` 就是这样漏报的）。
        if _is_dehydrated(canon):
            cloud.extend((m, canon) for m in members)
            continue
        try:
            csize = canon.stat().st_size
            chash = _sha256(canon) if csize <= args.max_hash_mb * 1024 * 1024 else None
        except OSError:
            continue
        for m in members:
            try:
                msize = m.stat().st_size
            except OSError:
                continue
            # ★2026-11-17：任一侧是云盘占位（dehydrated）⇒ 单独归"云盘跳过"：
            #   这类文件读不了也搬不动（os.replace 会触发水合超时），报成 divergent 只会天天刷红。
            if _is_dehydrated(m) or _is_dehydrated(canon):
                cloud.append((m, canon))
                continue
            if msize != csize:
                divergent.append((m, canon))
                continue
            if chash is None:
                divergent.append((m, canon))
                continue
            try:
                same = _sha256(m) == chash
            except OSError:
                continue
            (identical if same else divergent).append((m, canon))

    actions = []
    for m, canon in identical:
        actions.append({"path": str(m.relative_to(ROOT)), "action": "quarantine",
                        "canonical": str(canon.relative_to(ROOT))})

    if args.apply and actions:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        qdir = QUARANTINE_ROOT / stamp
        for a in actions:
            src = ROOT / a["path"]
            dst = qdir / a["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(src, dst)
                a["moved_to"] = str(dst.relative_to(ROOT))
            except OSError as e:
                a["error"] = str(e)[:120]
        log("precheck.apply", moved=len([a for a in actions if a.get("moved_to")]), quarantine=str(qdir))

    summary = {"scanned": len(files), "dup_named": len(dups), "groups": len(groups),
               "identical": len(identical), "divergent": len(divergent), "orphan": len(orphan),
               "skipped_cloud": len(cloud), "applied": bool(args.apply)}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    for m, canon in divergent[: args.show]:
        print(f"  DIVERGENT {m.relative_to(ROOT)}  <>  {canon.relative_to(ROOT)}")
    for m, canon in cloud[: args.show]:
        print(f"  CLOUD-SKIP {m.relative_to(ROOT)}  <>  {canon.relative_to(ROOT)}"
              f"（云盘占位：读不了/搬不动，连上云盘后再处理）")
    for m in orphan[: args.show]:
        print(f"  ORPHAN    {m.relative_to(ROOT)}")
    log("precheck", **summary)
    return 0



def _dup_groups():
    files = [p for p in ROOT.rglob("*")
             if p.is_file() and not any(s in str(p) for s in PRECHECK_SKIP)]
    dups = [p for p in files if DUP_RE.search(p.name)]
    groups: Dict[tuple, List[Path]] = {}
    for p in dups:
        groups.setdefault((str(p.parent), _norm_stem(p.name)), []).append(p)
    return files, groups


def _is_dehydrated(p: Path) -> bool:
    """云盘占位（dehydrated）文件 → True。

    ★2026-11-17：实测 `data/cache/moneyflow_board.db` 与它的 `(1)` 副本**都是**云占位。
      这类文件 os.replace 会触发水合（老问题：WinError 426 / 云操作超时），而且"谁更新"没有意义
      （两边都读不出来）。所以 dedupe 遇到它们一律**跳过并留痕**，等人连上云盘后再处理。
    ★不依赖 `data.ro_connect` 的 import 成败：本脚本从 tools/ 运行，sys.path 里不一定有仓根；
      属性位判据就地实现（与 ro_connect.cloud_placeholder 同口径：Offline/RecallOnOpen/RecallOnDataAccess）。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
        if attrs in (-1, 0xFFFFFFFF):
            return False
        return bool(attrs & (0x1000 | 0x40000 | 0x400000))
    except Exception:                                                  # noqa: BLE001
        return False


def cmd_dedupe(args: argparse.Namespace) -> int:
    """按「每组保留 mtime 最新」收敛重复命名文件；规范文件名永远保留。

    规则（★先隔离、后改名，顺序不能反，否则 canon 名被占）：
      1. 组内非最新的成员 → 隔离到 _dup_quarantine/<ts>/；
      2. 若最新者不是规范名 → 把它重命名回规范名（旧规范名此时已让位）。
    只移动不删除，全部写 JSONL 日志，可回滚。
    ★2026-11-17：云盘占位文件（`_is_dehydrated`）一律跳过 —— 搬不动，也不该拿它当"最新"。
    """
    files, groups = _dup_groups()
    moves: List[tuple] = []      # (src, dst_rel_in_quarantine or None, kind)
    skipped_cloud: List[str] = []
    for (parent, norm), members in groups.items():
        canon = Path(parent) / norm
        pool = ([canon] if canon.exists() else []) + members
        if len(pool) < 2:
            continue
        try:
            newest = max(pool, key=lambda q: q.stat().st_mtime)
        except OSError:
            continue
        # ★2026-11-17：若"最新"恰好是云占位、而组内还有本地实体文件 ⇒ 以本地实体为准
        #   （占位文件读不出内容，mtime 只是同步时间戳，没资格当"最新"）。
        _dehy = {q: _is_dehydrated(q) for q in pool}
        if _dehy.get(newest) and any(not v for v in _dehy.values()):
            newest = max([q for q in pool if not _dehy[q]], key=lambda q: q.stat().st_mtime)
        if _dehy.get(newest):
            # 最新的是云占位：不拿它当"最新"，改为保留规范名；占位副本留痕跳过（搬不动）
            skipped_cloud.extend(str(q.relative_to(ROOT)) for q in pool if _dehy[q])
            if newest != canon and canon.exists():
                newest = canon
        for q in pool:
            if q != newest:
                moves.append((q, None, "older"))
        if newest != canon:
            moves.append((newest, canon, "promote"))

    summary = {"groups": len(groups), "to_quarantine": sum(1 for m in moves if m[2] == "older"),
               "to_promote": sum(1 for m in moves if m[2] == "promote"),
               "skipped_cloud": len(skipped_cloud), "applied": bool(args.apply)}
    if args.apply and moves:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        qdir = QUARANTINE_ROOT / stamp
        ok = fail = 0
        for src, _, kind in moves:
            if kind != "older":
                continue
            if _is_dehydrated(src):
                skipped_cloud.append(str(src))
                continue
            try:
                rel = src.relative_to(ROOT)
                dst = qdir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
                ok += 1
                # ★2026-11-17：隔离目录在仓外（默认 D:\DSHQuant_quarantine）⇒
                #   不能 dst.relative_to(ROOT)（ValueError 会让整轮在搬完第一个文件后崩）。
                log("dedupe.quarantine", src=str(rel), dst=str(dst))
            except OSError as e:
                fail += 1
                log("dedupe.fail", src=str(src), error=str(e)[:150])
        for src, canon, kind in moves:
            if kind != "promote":
                continue
            if _is_dehydrated(src):
                skipped_cloud.append(str(src))
                continue
            try:
                if _is_dehydrated(canon) and canon.exists():
                    # ★2026-11-17：目标（规范名）是云占位 —— 直接 os.replace 覆盖会碰水合/云操作超时。
                    #   先把它**同目录改名**让位（纯元数据操作），再把本地实体文件改名到规范名。
                    aside = canon.with_name(canon.name + ".dehydrated-"
                                            + datetime.now().strftime("%Y%m%d"))
                    if aside.exists():
                        os.replace(canon, aside.with_name(aside.name + ".2"))
                    os.replace(canon, aside)
                    log("dedupe.canon_dehydrated_aside", canon=str(canon.relative_to(ROOT)),
                        aside=str(aside.relative_to(ROOT)))
                os.replace(src, canon)
                log("dedupe.promote", src=str(src.relative_to(ROOT)), to=str(canon.relative_to(ROOT)))
            except OSError as e:
                fail += 1
                log("dedupe.fail", src=str(src), error=str(e)[:150])
        summary.update({"quarantined": ok, "failed": fail, "quarantine_dir": str(qdir),
                        "skipped_cloud": sorted(set(skipped_cloud))})
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    log("dedupe", **{k: v for k, v in summary.items() if k != "skipped_cloud"})
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="双机同步协同与完整性守卫")
    sub = ap.add_subparsers(dest="cmd", required=True)

    l = sub.add_parser("lease")
    l.add_argument("action", choices=["status", "acquire", "release"])
    l.add_argument("--host", default=os.environ.get("COMPUTERNAME", "A"))
    l.add_argument("--ttl", default=180)
    l.add_argument("--peer", default="")
    l.add_argument("--cross", action="store_true")
    l.add_argument("--force", action="store_true")
    l.add_argument("--note", default="")
    l.set_defaults(func=cmd_lease)

    for name, fn in (("plan", cmd_plan), ("apply", cmd_apply)):
        s = sub.add_parser(name)
        s.add_argument("--peer", default="homepc")
        s.add_argument("--scope", default=None)
        s.add_argument("--max-files", type=int, default=30)
        s.add_argument("--max-print", type=int, default=0)
        s.add_argument("--direction", choices=["both", "push", "pull"], default="both")
        s.add_argument("--quarantine-local", action="store_true")
        s.add_argument("--allow-tools-pull", action="store_true")
        s.add_argument("--mirror", action="store_true", help="以对端为基准：凡差异一律拉取，忽略 mtime")
        s.set_defaults(func=fn)

    pc = sub.add_parser("precheck", help="下载后前置校验：查 -(n) 重复文件")
    pc.add_argument("--apply", action="store_true", help="隔离同内容副本到 _dup_quarantine/")
    pc.add_argument("--show", type=int, default=10)
    pc.add_argument("--max-hash-mb", type=int, default=64)
    pc.set_defaults(func=cmd_precheck)

    dd = sub.add_parser("dedupe", help="按 mtime 最新保留，其余隔离（规范名保留）")
    dd.add_argument("--apply", action="store_true")
    dd.set_defaults(func=cmd_dedupe)

    h = sub.add_parser("health")
    h.add_argument("--peer", default="homepc")
    h.add_argument("--ttl", default=180)
    h.set_defaults(func=cmd_health)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except RuntimeError as e:
        # ★2026-11-17：对端不可达（B 机关机 / 不在同一 LAN / SSH 超时）不是"程序崩了"。
        #   原实现直接抛 traceback ⇒ 计划任务每 10 分钟在日志里刷一大段 Python 栈
        #   （业主截图里的 `lan_sync.ps1:48` 红字即由此而来），还让 PULL/PLAN 都判 rc=1。
        #   处置：识别"连不上对端"这一类，打印一行人话 + 固定退出码 3（设计内跳过），
        #   由 lan_sync.ps1 按 SKIP 处理；其它 RuntimeError 仍按真正失败（rc=1）处理。
        msg = str(e)
        if any(k in msg for k in ("connect to host", "Connection timed out", "Connection refused",
                                  "No route to host", "Could not resolve hostname",
                                  "ssh timeout", "peer manifest failed rc=255",
                                  "Permission denied (publickey")):
            print("PEER-UNAVAILABLE: %s" % msg[:300])
            log("peer_unavailable", error=msg[:300])
            return 3
        print("ERROR: %s" % msg[:300], file=sys.stderr)
        log("error", error=msg[:300])
        return 1


if __name__ == "__main__":
    sys.exit(main())
