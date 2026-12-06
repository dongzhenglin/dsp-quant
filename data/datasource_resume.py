# -*- coding: utf-8 -*-
"""data/datasource_resume.py — 「数据源软件」日更的断点续跑状态与决策（★2026-12-03 新增）

为什么需要它（现场事实）
--------------------------------------------------------------------------
`LWQuant-DatasourceUpdate` 近 7 天 20 次运行 13 次 rc=1（65%），单次中位 57 分钟、
最长 126 分钟。失败面几乎全是**少数数据域上游当刻无数据**（degraded：
`0 行 / N 次请求`、`SourceUnavailableError`），而旧入口每次重试都整轮重跑
80 步 / 72 个域 —— 6 个域没数据，另外 66 个好域白跑一小时，还把 22:15 之后
的机器时间吃光。

本模块只做「状态 + 纯决策」，不碰子进程、不写业务日志（便于离线单测）：
  · `night_id()`：18:00 之后算当天，次日 12:00 之前仍算前一夜（口径照抄
    `scripts/daily_retry.py::_night_id`，保证"一夜最多续跑几次"与日链补跑同语义）；
  · `round_statuses()`：从数据源软件的 `state/state.json` 里取出**本轮真跑过**
    的域（`domain.run_ts == last_run.ts`）及 status —— 这是"哪几个域没完成"的
    唯一一手事实（数据源软件自己写的，我们不猜）；
  · `plan_round()`：判定本次该「整轮增量」还是「只续跑 pending 域」；
  · `absorb_round()`：一轮结束后把新的 pending / attempts / 时间戳落回状态；
  · `decide_rc()`：把域状态翻成本仓约定的退出码（rc=6 = 部分完成、下轮继续）。

状态文件（相对 DSHQuant 根，由调用方传入路径）：
  logs/datasource_update_resume.json
  {night, updated, last_full_ts, pending:[域id...], pending_kind:{域id: failed|degraded},
   attempts, last_rc, last_note}

为什么 pending 只认 failed/degraded、不认 blocked：
  `blocked` =「上游受限（缺凭据/未启用）」，重跑不会变好（要配 Key / 启用源），
  把它算 pending 只会让每一夜都空转续跑；failed/degraded 才是"再试一次可能好"的。
  同理 `ok`/`no_op` 一律从 pending 里移除（该域本轮已经跑过了）。

为什么整轮（full）会清 attempts：
  `attempts` 的语义是"**同一夜、同一批 pending 域**连续续跑了几次"，用来防止
  「上游整夜都不给数据」时把机器时间全耗在 6 个域上（上限 `MAX_ATTEMPTS=3`）。
  一旦跑整轮，pending 集合会被重新计算，旧计数就不再属于同一批域了。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ── 口径常量（会被验收脚本/单测直接断言，改这里就改了产品行为）──────────────
MAX_ATTEMPTS = 3                    # 同一夜最多续跑 3 次；第 3 次仍 degraded ⇒ 本夜收手
RESUME_TTL_SECONDS = 12 * 3600      # 续跑状态超过 12 小时不再信任（避免拿昨晚的坑续跑）
PENDING_STATUSES = ("failed", "degraded")   # 只有这两档"再试可能好"
EXIT_PARTIAL = 6                    # 本仓全局约定：rc=6 = 到达本轮预算、部分完成、下轮继续
RESUME_KEYS = ("night", "updated", "last_full_ts", "pending", "pending_kind",
               "attempts", "last_rc", "last_note")


# ── 时间/night ──────────────────────────────────────────────────────────────
def night_id(now: Optional[datetime] = None) -> str:
    """「今夜」标识：18:00 之后算当天，次日 12:00 之前仍算前一夜。

    照抄 `scripts/daily_retry.py::_night_id`（不 import 它：那个脚本 import 期会带
    一堆日链依赖，这里只要一个纯函数；两份实现必须同口径，单测守着）。
    这样 22:15 起跑、拖到次日凌晨的续跑都归到同一夜，"一夜最多 3 次"才成立。
    """
    now = now or datetime.now()
    if now.hour >= 18:
        return now.strftime("%Y-%m-%d")
    if now.hour < 12:
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return now.strftime("%Y-%m-%d")


def _parse_ts(s: Any) -> Optional[datetime]:
    """解析状态里自己写的 'YYYY-MM-DD HH:MM:SS'；解析不了返回 None（不猜）。"""
    try:
        return datetime.strptime(str(s or "").strip(), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _now_str(now: Optional[datetime] = None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def _as_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


# ── 状态文件读写 ────────────────────────────────────────────────────────────
def _blank(night: str) -> Dict[str, Any]:
    """全新的空状态（字段形状固定，页面/排障可以直接预期有哪些键）。"""
    return {
        "night": night,
        "updated": "",
        "last_full_ts": "",
        "pending": [],
        "pending_kind": {},
        "attempts": 0,
        "last_rc": None,
        "last_note": "",
    }


def _normalize(st: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """把磁盘上可能残缺/手改过的状态收敛成固定形状（坏字段一律当没有，不抛）。"""
    out = _blank(night_id(now))
    if not isinstance(st, dict):
        return out
    out["night"] = str(st.get("night") or out["night"])
    out["updated"] = str(st.get("updated") or "")
    out["last_full_ts"] = str(st.get("last_full_ts") or "")
    kinds_raw = st.get("pending_kind") if isinstance(st.get("pending_kind"), dict) else {}
    pending: List[str] = []
    kinds: Dict[str, str] = {}
    for did in (st.get("pending") or []):
        did = str(did or "").strip()
        if not did or did in kinds:
            continue
        kind = str(kinds_raw.get(did) or "").strip()
        if kind not in PENDING_STATUSES:
            kind = "degraded"          # 旧文件只记了 pending 没记 kind ⇒ 按最保守的"降级"续跑
        pending.append(did)
        kinds[did] = kind
    out["pending"] = pending
    out["pending_kind"] = kinds
    out["attempts"] = max(0, _as_int(st.get("attempts")))
    out["last_rc"] = st.get("last_rc")
    out["last_note"] = str(st.get("last_note") or "")
    return out


def load_resume(path: Path, now: Optional[datetime] = None) -> Dict[str, Any]:
    """读续跑状态；文件不存在/损坏都返回**空状态**（调用方据此走整轮，不猜）。"""
    try:
        with open(path, encoding="utf-8-sig") as fp:
            st = json.load(fp)
    except (OSError, ValueError):
        st = None
    return _normalize(st, now)


def save_resume(path: Path, st: Dict[str, Any]) -> bool:
    """原子写续跑状态；失败返回 False（由调用方打日志，绝不因此把更新判失败）。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        # 只落固定字段：手改/旧版多出来的键不往外带，保证对外形状唯一。
        payload = {k: st.get(k) for k in RESUME_KEYS}
        payload["night"] = str(payload.get("night") or night_id())
        payload["pending"] = list(payload.get("pending") or [])
        payload["pending_kind"] = dict(payload.get("pending_kind") or {})
        payload["attempts"] = max(0, _as_int(payload.get("attempts")))
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


# ── 从数据源软件 state.json 提取"本轮结果" ─────────────────────────────────
def round_statuses(state_json: Any) -> Dict[str, str]:
    """本轮**真跑过**的域 → status。

    判据只有一条：`domains[域].run_ts == last_run.ts`。数据源软件在
    `RunSession.finish()` 里给每个跑过的域写 `run_ts`，没跑过的域保留上一次的
    `run_ts` —— 所以这个比较天然把"本轮"和"历史"分开（`--only` 轮尤其重要：
    没被 `--only` 点到的域 run_ts 还是旧的，绝不能算进本轮 pending）。
    """
    if not isinstance(state_json, dict):
        return {}
    last = state_json.get("last_run")
    last = last if isinstance(last, dict) else {}
    ts = str(last.get("ts") or "").strip()
    doms = state_json.get("domains")
    if not ts or not isinstance(doms, dict):
        return {}
    out: Dict[str, str] = {}
    for did, rec in doms.items():
        if not isinstance(rec, dict):
            continue
        if str(rec.get("run_ts") or "") != ts:
            continue
        status = str(rec.get("status") or "").strip()
        if status:
            out[str(did)] = status
    return out


def split_pending(statuses: Dict[str, str]) -> Tuple[List[str], Dict[str, str]]:
    """把本轮状态拆成 (pending 列表, pending_kind)；blocked/ok 不算 pending。"""
    pending = sorted(d for d, s in (statuses or {}).items() if s in PENDING_STATUSES)
    kinds = {d: statuses[d] for d in pending}
    return pending, kinds


def merge_pending(old_pending: List[str], old_kinds: Dict[str, str],
                  statuses: Dict[str, str]) -> Tuple[List[str], Dict[str, str]]:
    """把本轮结果**合并**进旧 pending（用于 `--only` / 续跑这种"只跑了子集"的轮次）。

    为什么要合并而不是直接替换：续跑轮只跑 pending 域、人工 `--only` 只跑指定域，
    本轮没碰到的域必须保留它们上一轮的 pending 状态；只有**本轮真的跑过且已 ok/blocked**
    的域才从 pending 里移除。整轮（full）不用这个函数——整轮覆盖所有域，直接重算。
    """
    kinds: Dict[str, str] = {}
    order: List[str] = []
    for did in list(old_pending or []):
        did = str(did or "").strip()
        if did and did not in kinds:
            k = str((old_kinds or {}).get(did) or "")
            kinds[did] = k if k in PENDING_STATUSES else "degraded"
            order.append(did)
    for did, status in (statuses or {}).items():
        did = str(did or "").strip()
        if not did:
            continue
        if status in PENDING_STATUSES:
            if did not in kinds:
                order.append(did)
            kinds[did] = status
        elif status in ("ok", "blocked"):
            # 本轮跑过了、且已经好了/不是我们的问题 ⇒ 从 pending 移除
            kinds.pop(did, None)
            if did in order:
                order.remove(did)
    return sorted(order), kinds


# ── 决策：本次整轮还是续跑 ─────────────────────────────────────────────────
def _plan(mode: str, only: List[str], reason: str, st: Dict[str, Any],
          night: str, age: Optional[float]) -> Dict[str, Any]:
    return {
        "mode": mode,                       # "resume" | "full"
        "only": list(only),
        "reason": reason,
        "pending": list(st.get("pending") or []),
        "kinds": dict(st.get("pending_kind") or {}),
        "attempts": _as_int(st.get("attempts")),
        "night": night,
        "age_seconds": age,
        "state_night": str(st.get("night") or ""),
        "updated": str(st.get("updated") or ""),
    }


def plan_round(st: Dict[str, Any], forced: str = "auto",
               now: Optional[datetime] = None) -> Dict[str, Any]:
    """判定本次运行模式。

    `forced`：
      · "auto"   —— 计划任务/页面默认：同一夜 + 12h 内 + pending 非空 + attempts<3 ⇒ 续跑；
      · "resume" —— 显式 `--resume`：有 pending 就续跑（不看 night/12h，人已明确要求）；
      · "full"   —— 显式 `--no-resume` / `--full`：强制整轮。
    返回 dict（mode/only/reason/pending/kinds/attempts/night/age_seconds/...），
    调用方拿 `only` 拼 `--only`，拿 `reason` 写日志（**不允许静默换路径**）。
    """
    now = now or datetime.now()
    night = night_id(now)
    st = _normalize(st, now)
    pending = list(st["pending"])
    attempts = _as_int(st["attempts"])
    updated_dt = _parse_ts(st["updated"])
    age = None
    if updated_dt is not None:
        age = max(0.0, (now - updated_dt).total_seconds())

    if forced == "full":
        return _plan("full", [], "显式 --no-resume（或 --full）：强制整轮增量", st, night, age)
    if forced == "resume":
        if pending:
            return _plan("resume", pending,
                         f"显式 --resume：强制只续跑 {len(pending)} 个未完成域（不设 night/12h 限制）",
                         st, night, age)
        return _plan("full", [], "显式 --resume，但续跑状态里没有 pending 域 ⇒ 整轮增量",
                     st, night, age)
    if forced != "auto":
        raise ValueError(f"未知 forced={forced!r}（只支持 auto/resume/full）")

    # ── 默认口径 ──
    if str(st["night"]) != night:
        return _plan("full", [],
                     f"续跑状态属于另一夜（state.night={st['night'] or '—'}，当前 night={night}）"
                     f" ⇒ 整轮增量", st, night, age)
    if not pending:
        why = ("续跑状态不存在（首次运行 / 上次运行没落盘）" if not st["updated"]
               else "续跑状态里没有未完成域（上一轮全部完成）")
        return _plan("full", [], why + " ⇒ 整轮增量", st, night, age)
    if age is None:
        return _plan("full", [],
                     "续跑状态缺 updated 时间戳、无法证明在 12 小时内 ⇒ 整轮增量",
                     st, night, age)
    if age > RESUME_TTL_SECONDS:
        return _plan("full", [],
                     f"续跑状态已过期（上次更新 {st['updated']}，距今 {age / 3600:.1f} 小时 > 12 小时）"
                     f" ⇒ 整轮增量", st, night, age)
    if attempts >= MAX_ATTEMPTS:
        return _plan("full", [],
                     f"已达本夜续跑上限（{MAX_ATTEMPTS} 次）⇒ 本次整轮增量"
                     f"（旧 pending {len(pending)} 个域的计数作废、按整轮重新算）",
                     st, night, age)
    return _plan("resume", pending,
                 f"同一夜（night={night}）· 上次更新 {st['updated']}（{age / 60:.0f} 分钟前，"
                 f"< 12 小时）· 已续跑 {attempts}/{MAX_ATTEMPTS} 次 ⇒ 只重跑未完成域",
                 st, night, age)


# ── 一轮结束：把结果写回状态 ───────────────────────────────────────────────
def absorb_round(st: Dict[str, Any], statuses: Dict[str, str], mode: str,
                 now: Optional[datetime] = None, last_run: Optional[Dict[str, Any]] = None,
                 rc: Any = None, note: str = "") -> Dict[str, Any]:
    """一轮结束后的新状态。

    `mode`：本轮是 "full"（整轮）/ "resume"（断点续跑）/ "manual"（人工 --only）。
      · full：pending 直接重算（本轮覆盖所有域）；attempts 清零；记 last_full_ts；
      · resume：合并 pending（本轮只碰 pending 子集）；attempts+1；pending 清空则计数归零；
      · manual：合并 pending；**不**算一次续跑尝试（人工指定域不是自动重试）。
    换夜时旧 pending 一律作废（新一轮只认本轮结果）——否则昨晚的坑会拿来续今天的跑。
    """
    if mode not in ("full", "resume", "manual"):
        raise ValueError(f"未知 mode={mode!r}（只支持 full/resume/manual）")
    now = now or datetime.now()
    night = night_id(now)
    st = _normalize(st, now)
    last_run = last_run if isinstance(last_run, dict) else {}
    same_night = str(st["night"]) == night

    if mode == "full" or not same_night:
        # 整轮覆盖所有域；换夜后旧 pending 属于上一夜，不能再续。
        pending, kinds = split_pending(statuses)
    else:
        pending, kinds = merge_pending(st["pending"], st["pending_kind"], statuses)

    if mode == "full":
        attempts = 0
    elif mode == "resume":
        attempts = st["attempts"] + 1 if same_night else 1
    else:                                   # manual
        attempts = st["attempts"] if same_night else 0
    if not pending:
        attempts = 0                        # 没有"下一轮要继续的域" ⇒ 计数没有意义

    if mode == "full":
        last_full_ts = str(last_run.get("started") or last_run.get("ts") or _now_str(now))
    elif same_night:
        last_full_ts = st["last_full_ts"]
    else:
        last_full_ts = ""                   # 新一夜还没跑过整轮

    return {
        "night": night,
        "updated": _now_str(now),
        "last_full_ts": last_full_ts,
        "pending": pending,
        "pending_kind": kinds,
        "attempts": attempts,
        "last_rc": rc,
        "last_note": str(note or "")[:300],
    }


def note_no_round(st: Dict[str, Any], rc: Any, note: str,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """子进程**没写回 state.json** 时（启动即崩/被外部杀掉）只记这一笔。

    为什么不改 pending/attempts：没有一手域结果，拿旧 state 重算会把上一轮的
    pending 当成这一轮的（更糟：会把一次没跑成的调用算成一次续跑尝试、白烧上限）。
    只更新时间戳 + last_rc/last_note，让页面和排障能看到"这一枪哑了"。
    """
    now = now or datetime.now()
    night = night_id(now)
    st = _normalize(st, now)
    if str(st["night"]) != night:
        out = _blank(night)
        out["updated"] = _now_str(now)
        out["last_rc"] = rc
        out["last_note"] = str(note or "")[:300]
        return out
    # ★刻意**不**刷新 `updated`：它是"最后一轮真有一手结果的时间"，plan_round 的 12h 信任窗口
    #   靠它判。一次启动即崩的哑枪如果把 updated 顶到当前时刻，会把已经放凉的 pending 又续命
    #   12 小时（越崩越"新鲜"）。这里只记 last_rc/last_note，pending/attempts/updated 原样。
    st["last_rc"] = rc
    st["last_note"] = str(note or "")[:300]
    return st


# ── 退出码决策 ──────────────────────────────────────────────────────────────
def decide_rc(statuses: Dict[str, str]) -> Tuple[int, Dict[str, int]]:
    """把本轮域状态翻成本仓退出码约定，返回 (rc, 各状态计数)。

    口径（关键：不能把"上游当刻没数据"渲染成红色任务失败，也不能掩盖真失败）：
      · 有 failed                        ⇒ 1（真失败，要修）
      · 没有 failed、有 degraded         ⇒ 6（部分完成、下轮继续，页面显示 partial 而非红）
      · 只有 ok/blocked（或本轮无域）    ⇒ 0（blocked = 上游受限，重跑无意义、不算失败）
    注意：`blocked` **不计 pending**，与这里 rc=0 是同一套判断——"没配凭据"不是失败。
    """
    counts = {"ok": 0, "degraded": 0, "failed": 0, "blocked": 0, "other": 0}
    for status in (statuses or {}).values():
        if status in counts:
            counts[status] += 1
        else:
            counts["other"] += 1
    if counts["failed"]:
        return 1, counts
    if counts["degraded"]:
        return EXIT_PARTIAL, counts
    return 0, counts


# ── 子命令拼装 / 文案（纯函数，单测直接断言）────────────────────────────────
def build_child_cmd(python_exe: str, only: Optional[List[str]] = None, full: bool = False,
                    dry_run: bool = False, trigger: str = "sched:daily") -> List[str]:
    """拼 `python -m datasource update ...`；`--only` 保序去重、空列表不下发。"""
    cmd = [python_exe, "-X", "utf8", "-m", "datasource", "update", "--trigger", str(trigger)]
    picked: List[str] = []
    for d in (only or []):
        d = str(d or "").strip()
        if d and d not in picked:
            picked.append(d)
    if picked:
        cmd += ["--only", ",".join(picked)]
    if full:
        cmd += ["--full"]
    if dry_run:
        cmd += ["--dry-run"]
    return cmd


def last_brief(last_run: Any) -> str:
    """「上次 74 ok / 6 degraded」这类一句话摘要（续跑日志里要说清为什么只跑这几个域）。"""
    if not isinstance(last_run, dict) or not last_run:
        return "上次：无记录"
    parts = [f"{_as_int(last_run.get('steps_ok'))} ok"]
    if _as_int(last_run.get("steps_degraded")):
        parts.append(f"{_as_int(last_run.get('steps_degraded'))} degraded")
    if _as_int(last_run.get("steps_failed")):
        parts.append(f"{_as_int(last_run.get('steps_failed'))} failed")
    if _as_int(last_run.get("steps_blocked")):
        parts.append(f"{_as_int(last_run.get('steps_blocked'))} blocked")
    return "上次 " + " / ".join(parts)
