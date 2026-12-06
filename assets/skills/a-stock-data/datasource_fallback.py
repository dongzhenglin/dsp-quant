# -*- coding: utf-8 -*-
"""datasource_fallback.py — 把「数据源软件」接进 a-stock-data 技能的**降级/校验桥**。

技能里的代码块这样用（不改任何现有函数签名）：

    import datasource_fallback as FB

    if FB.available()["available"]:
        # ① 稳定性：主源被封时，这条链自动有备用源（腾讯 → 通达信盘后包 → baostock → 东财 → 新浪…）
        df = FB.fetch("daily_bar", codes=["600519", "000001"])
        print(df.attrs["source"], len(df))

        # ② 精确性：同名数据两个源到底一不一致（区分「口径差 / 单位差 / 真差异」）
        rep = FB.crosscheck("daily_bar", codes=["600519"], sources=["tencent_kline", "sina_kline"])
        print(rep["verdict"], rep.get("calibers"))

设计约束（刻意为之）：
  · **只用标准库 + pandas**，不引入任何新依赖；
  · **只用 subprocess 调数据源软件的 CLI**（`python -m datasource ...`），绝不 import 它的内部模块
    —— 两边各自升级都不会把对方带崩；
  · 路径发现：环境变量 `DSHQ_DATASOURCE_ROOT` → 常见同级目录 → 相对技能目录；解释器：
    环境变量 `DSHQ_PYTHON` → `sys.executable`；
  · 「确实没有数据」与「接口/环境坏了」分开：前者返回空 DataFrame（attrs 里带说明），
    后者抛可读异常（含指路信息），**绝不静默返回空表**。

已知边界（2026-10-02 实测）：
  · `fetch` 已支持 `--codes`（数据源软件侧 2026-10-02 新增）→ 本模块的 `codes` 会**原样传给 CLI**，
    **真的只取这几只**；抓到结果后仍按本地过滤兜底（老版本 CLI 不支持该参数时退化为
    "按软件自己的股票池取数 + 本地过滤"，池子＝sources.yaml 的 universe_files 前 max_codes 只，
    本机＝hs300 前 100 只、按代码序 → 600519 这类靠后的代码会进 attrs["codes_missing"]）。
  · `crosscheck --json` 的**退出码不是成功标志**：口径不一致（caliber_mismatch）时故意返回 1，
    所以本函数只要有合法 JSON 就返回 dict，不看 rc。
  · `crosscheck --json` 的报告里**嵌套对象也带 verdict 键**，取 JSON 时必须按「解码跨度最大」
    取最外层，否则会拿到某个 comparison 那一小块（实测丢过 calibers / note）。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:                                    # 技能本身依赖 pandas；这里只用于读回 parquet / 造空表
    import pandas as pd
except Exception:                       # pragma: no cover - 技能环境一定有 pandas
    pd = None  # type: ignore

__all__ = ["available", "domains", "sources", "fetch", "crosscheck", "run_cli",
           "DatasourceUnavailable", "DatasourceError", "DatasourceFetchError"]

ENV_ROOT = "DSHQ_DATASOURCE_ROOT"
ENV_PYTHON = "DSHQ_PYTHON"

# 技能目录：<...>/a-stock-data/datasource_fallback.py
SKILL_DIR = Path(__file__).resolve().parent

# 常见同级目录（本机实测路径），以及相对技能目录的兜底：
# 技能目录可能是 <root>/a-stock-data 或 <root>/harness/home/skills/a-stock-data，
# 所以把上溯 1~5 级的「数据源软件」都试一遍（等价于 ../../../数据源软件 这类相对路径）。
# ★R45：原列表首项是**主系统搬家前**的绝对路径（实测已不存在，只会白跑一次探测）⇒ 删除；
#   下面的「相对技能目录上溯 1~5 级」已覆盖本机与其它布局，另有 DSHQ_DATASOURCE_ROOT 环境变量。
COMMON_ROOTS: List[str] = []
COMMON_ROOTS += [str(p / "数据源软件") for p in SKILL_DIR.parents[1:6]]
COMMON_ROOTS += [str(SKILL_DIR / "数据源软件")]

_CACHE_TTL = 60.0                       # list/chain/available 的进程内缓存秒数
_cache: Dict[str, Tuple[float, Any]] = {}


# ------------------------------------------------------------------ 异常

class DatasourceError(RuntimeError):
    """本桥所有可读异常的基类。"""


class DatasourceUnavailable(DatasourceError):
    """数据源软件不可用（没找到目录 / CLI 跑不起来）。"""


class DatasourceFetchError(DatasourceError):
    """CLI 跑起来了，但这次取数失败（全部源都失败、被并发闸门拒绝、超时…）。"""


# ------------------------------------------------------------------ 路径 / 解释器发现

def _looks_like_root(p: Path) -> bool:
    """一个目录要像「数据源软件」根目录：有 datasource/__init__.py（或 core/base.py）。"""
    try:
        if not p.is_dir():
            return False
        return ((p / "datasource" / "__init__.py").is_file()
                or (p / "datasource" / "core" / "base.py").is_file())
    except OSError:
        return False


def _find_root() -> Tuple[Optional[Path], str]:
    """(root, 说明)。查找顺序：环境变量 → 常见同级目录 → 相对技能目录。"""
    checked: List[str] = []

    env = (os.environ.get(ENV_ROOT) or "").strip()
    if env:
        p = Path(env).expanduser()
        checked.append(f"{ENV_ROOT}={env}")
        if _looks_like_root(p):
            return p, f"环境变量 {ENV_ROOT}"
        checked.append(f"（该目录不像数据源软件根目录：缺 datasource/__init__.py）")

    for raw in COMMON_ROOTS:
        if not raw:
            continue
        p = Path(raw).expanduser()
        checked.append(str(p))
        if _looks_like_root(p):
            return p, "常见同级目录/相对技能目录"

    return None, "已查找：" + "；".join(checked)


def _find_python() -> Path:
    """解释器：环境变量 DSHQ_PYTHON → sys.executable（技能环境里的那个 python）。"""
    env = (os.environ.get(ENV_PYTHON) or "").strip()
    if env:
        p = Path(env).expanduser()
        if p.is_file():
            return p
    return Path(sys.executable)


def _child_env(root: Path) -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env[ENV_ROOT] = str(root)
    # 让子进程无论 cwd 都能 import datasource（cwd 已经设成 root，这里再加一道保险）
    prev = env.get("PYTHONPATH") or ""
    env["PYTHONPATH"] = str(root) + (os.pathsep + prev if prev else "")
    return env


# ------------------------------------------------------------------ 底层 CLI

def run_cli(args: List[str], timeout: float = 600) -> Tuple[int, str]:
    """执行 `python -m datasource <args>`，返回 (rc, stdout+stderr 合并文本)。

    约定：rc = -1 表示「数据源软件不可用」（附说明）；124 表示超时；其余为 CLI 真实退出码。
    本函数**不抛异常**（它是底层原语，available() 也依赖它）。
    """
    root, why = _find_root()
    if root is None:
        return -1, f"数据源软件不可用：{why}"
    py = _find_python()
    if not py.is_file():
        return -1, f"解释器不存在：{py}（可用环境变量 {ENV_PYTHON} 指定）"
    cmd = [str(py), "-X", "utf8", "-m", "datasource"] + [str(a) for a in args]
    try:
        proc = subprocess.run(cmd, cwd=str(root), env=_child_env(root), timeout=timeout,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 124, (f"`datasource {' '.join(str(a) for a in args)}` 超时（>{timeout}s）；"
                     f"可能是备用链在多个坏源上重试，可加大 timeout 或指定 --source")
    except FileNotFoundError as exc:
        return -1, f"无法启动解释器 {py}：{exc}"
    except OSError as exc:
        return -1, f"启动 `python -m datasource` 失败：{type(exc).__name__}: {exc}"
    return int(proc.returncode or 0), (proc.stdout or "")


def _extract_json(text: str) -> Optional[dict]:
    """从「日志行 + JSON」混合输出里把 CLI 的**最外层** JSON 对象捞出来。

    坑（实测踩过）：不能按「最后一个含 verdict 的 dict」取 —— crosscheck 报告里每个
    comparison 也带 verdict 键，那样会拿到嵌套的一小块，把 calibers / note / results 全丢掉。
    这里按「JSON 解码跨度最大」取外层对象，并只认 CLI 两种报告的标志键。
    """
    if not text:
        return None
    dec = json.JSONDecoder()
    best: Optional[dict] = None
    best_span = -1
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        looks_like_cli = (("ts" in obj and "steps_total" in obj)
                          or ("domain" in obj and ("sources" in obj or "results" in obj
                                                   or "verdict" in obj)))
        if not looks_like_cli:
            continue
        span = end - i
        if span > best_span:                 # 跨度最大＝最外层（外层一定包含内层）
            best, best_span = obj, span
    return best


def _cached(key: str, producer) -> Any:
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    val = producer()
    _cache[key] = (now, val)
    return val


# ------------------------------------------------------------------ 可用性 / 清单

def available() -> Dict[str, Any]:
    """{"available": bool, "root": str, "python": str, "reason": str}

    真的跑一次 `python -m datasource list` 来确认 CLI 能起（只判目录存在会把「装了一半」当可用）。
    """
    root, why = _find_root()
    py = _find_python()
    info: Dict[str, Any] = {"available": False, "root": str(root or ""), "python": str(py),
                            "reason": ""}
    if root is None:
        info["reason"] = f"找不到数据源软件根目录。{why}（可用环境变量 {ENV_ROOT} 指定）"
        return info
    if not py.is_file():
        info["reason"] = f"解释器不存在：{py}（可用环境变量 {ENV_PYTHON} 指定）"
        return info

    def probe() -> Tuple[int, str]:
        return run_cli(["list"], timeout=120)

    try:
        rc, out = _cached("__list__", probe)
    except Exception as exc:                                    # noqa: BLE001
        info["reason"] = f"`python -m datasource list` 异常：{type(exc).__name__}: {exc}"
        return info
    if rc != 0:
        info["reason"] = f"`python -m datasource list` 失败（rc={rc}）：{out.strip()[:300]}"
        return info
    info["available"] = True
    info["reason"] = f"ok（{why}）"
    return info


def _require() -> Dict[str, Any]:
    av = available()
    if not av["available"]:
        raise DatasourceUnavailable(
            f"数据源软件不可用：{av['reason']}\n"
            f"→ 修复：设置环境变量 {ENV_ROOT}=<数据源软件根目录>、{ENV_PYTHON}=<python 解释器>，"
            f"或确认 <技能目录>/../../../数据源软件 存在且能跑 `python -m datasource list`")
    return av


def _parse_list(text: str) -> Dict[str, Any]:
    """解析 `list` 的人类可读表格：域清单、源 id↔adapter、以及表里显示的链（前 4 个）。"""
    sources: List[Tuple[str, str]] = []
    for m in re.finditer(r"^\s*\[([^\]]+)\]\s+(.*)$", text, re.M):
        sid = m.group(1).strip()
        rest = m.group(2)
        am = re.search(r"adapter=([^\s|]+)", rest)
        sources.append((sid, am.group(1) if am else ""))
    sid_set = {s for s, _ in sources}

    lines = text.splitlines()
    dashes = [i for i, ln in enumerate(lines) if set(ln.strip()) == {"-"} and len(ln.strip()) >= 10]
    domains: List[str] = []
    chains: Dict[str, List[str]] = {}
    if len(dashes) >= 2:
        for ln in lines[dashes[0] + 1: dashes[-1]]:
            parts = ln.split()
            if not parts or not re.fullmatch(r"[a-z][a-z0-9_]*", parts[0]):
                continue                     # 表头 / 空行 / 说明行
            dom = parts[0]
            domains.append(dom)
            found: List[str] = []
            for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", " ".join(parts[1:])):
                if tok in sid_set and tok not in found:
                    found.append(tok)
            chains[dom] = found
    return {"domains": domains, "sources": sources, "source_ids": sorted(sid_set), "chains": chains}


def _list_info() -> Dict[str, Any]:
    _require()
    rc, out = _cached("__list__", lambda: run_cli(["list"], timeout=120))
    if rc != 0:
        raise DatasourceUnavailable(f"`python -m datasource list` 失败（rc={rc}）：{out.strip()[:300]}")
    return _parse_list(out)


def domains() -> List[str]:
    """数据域 id 清单（动态来自 `python -m datasource list`，不硬编码）。"""
    try:
        return list(_list_info()["domains"])
    except DatasourceError:
        raise
    except Exception:                                           # noqa: BLE001
        return []


def sources(domain: str) -> List[str]:
    """某数据域可取数的源 id（主源→备用源次序）。

    优先用 `chain <域>`（列**完整**链条），把它打印的 `模块:函数` 映射回源 id；
    失败则退回 `list` 表格里那列（只显示前 4 个）。解析不到返回 []。
    """
    dom = str(domain or "").strip()
    if not dom:
        return []
    try:
        info = _list_info()
    except Exception:                                           # noqa: BLE001
        return []
    ref2id = {ref: sid for sid, ref in info["sources"] if ref}
    ids = set(info["source_ids"])

    rc, out = run_cli(["chain", dom], timeout=60)
    if rc == 0:
        refs: List[str] = []
        for ln in out.splitlines():
            m = re.match(r"^\s*(主源|备\d+)\s+(\S+)\s*$", ln)
            if m:
                refs.append(m.group(2))
        ordered: List[str] = []
        for ref in refs:
            sid = ref2id.get(ref) or (ref if ref in ids else "")
            if sid and sid not in ordered:
                ordered.append(sid)
        if ordered:
            return ordered
    return list(info["chains"].get(dom, []))


# ------------------------------------------------------------------ 读回落地文件

def _store_dir(root: str, domain: str) -> Path:
    return Path(root) / "store" / domain


def _snapshot(store: Path) -> Dict[str, float]:
    snap: Dict[str, float] = {}
    try:
        for p in store.iterdir():
            if p.is_file():
                try:
                    snap[p.name] = p.stat().st_mtime
                except OSError:
                    continue
    except OSError:
        pass
    return snap


def _read_table(path: Path):
    """读回落地文件（parquet 优先，write_store 在缺 pyarrow 时会退回 json）。"""
    suffix = path.suffix.lower()
    if suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("rows") if isinstance(payload, dict) else payload
        return pd.DataFrame(rows or [])
    return pd.read_parquet(path)


def _state_domain(root: str, domain: str) -> Dict[str, Any]:
    """读数据源软件 state/state.json 里该域最近一次结果（含 targets/source/message）。"""
    p = Path(root) / "state" / "state.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                           # noqa: BLE001
        return {}
    dom = (data.get("domains") or {}).get(domain)
    return dom if isinstance(dom, dict) else {}


_EMPTY_ATTRS = {"source": "", "message": ""}


def _empty_frame(attrs: Dict[str, Any]):
    frame = pd.DataFrame()
    frame.attrs.update(dict(_EMPTY_ATTRS))
    frame.attrs.update(attrs)
    return frame


def _norm_code(value: Any) -> str:
    """600519 / SH600519 / 600519.SH / sh600519 → 600519；认不出就返回原字符串小写。"""
    s = str(value).strip().lower()
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else s


def _filter_codes(frame, codes: List[str]):
    """按 codes 过滤，返回 (frame, 命中的代码, 没命中的代码)。

    实测坑：pandas 3.0 的 code 列是 ArrowStringArray，`.map()` / `.isin()` 在这上面
    行为与普通 object 列不同；而且这里必须报出「哪些请求的代码根本不在池子里」，
    所以干脆用 list 逐值比对（既稳，又能给出缺失清单）。

    注：**代码过滤是本地行为，不是「取数时只取这几只」** —— CLI 的 fetch 没有 --codes，
    它按 sources.yaml 的股票池取数（本机＝hs300 前 max_codes=100 只，按代码序），
    池子里没有的代码就在这里被报成 missing。
    """
    wanted = [str(c) for c in codes if str(c).strip()]
    if frame is None or frame.empty or "code" not in frame.columns:
        return frame, [], wanted
    want = {_norm_code(c) for c in wanted}
    if not want:
        return frame, [], []
    present = {_norm_code(v) for v in frame["code"].tolist()}
    found = sorted(want & present)
    missing = sorted(want - present)
    mask = [_norm_code(v) in want for v in frame["code"].tolist()]
    return frame[mask].reset_index(drop=True), found, missing


# ------------------------------------------------------------------ 取数

def fetch(domain: str, codes: Optional[List[str]] = None, source: Optional[str] = None,
          timeout: float = 600):
    """走数据源软件的 `fetch`（主源→备用源链），读回本次新写的 parquet → DataFrame。

    · 成功：DataFrame，`attrs` 里带 source / message / targets / domain / rows / rc / summary；
    · 接口正常但本次确实没有数据（软件报 empty）：返回**空 DataFrame**，attrs["message"] 说明原因；
    · 数据源软件不可用 / 域不存在 / 被并发闸门拒绝 / 全部源失败：抛 `DatasourceError`（可读 + 指路），
      **不会**返回空表 —— 空表和「取不到」必须能分辨。

    codes：会**原样传给 CLI 的 --codes**（数据源软件 2026-10-02 起支持），即"真的只取这几只"；
           若 CLI 版本不支持该参数（老版本），自动退化为"按软件股票池取完 + 本地过滤"，
           并把取不到的代码点进 attrs["codes_missing"] / attrs["warn"]。
    """
    if pd is None:
        raise DatasourceUnavailable("本桥依赖 pandas 读回 parquet，但当前环境 import pandas 失败")
    av = _require()
    root = av["root"]
    dom = str(domain or "").strip()
    if not dom:
        raise DatasourceError("fetch() 需要 domain；可用域见 domains()（来自 `python -m datasource list`）")

    known = domains()
    if known and dom not in known:
        raise DatasourceError(
            f"数据源软件里没有数据域 {dom!r}。可用域（{len(known)} 个）：{', '.join(known)}")

    store = _store_dir(root, dom)
    before = _snapshot(store)
    t0 = time.time()

    args = ["fetch", dom]
    # ★2026-10-02：CLI 现已有 --codes（数据源软件侧新增），显式传参**真的只取这几只**，
    #   不再需要"按池子取完再本地过滤"。仍保留本地过滤作为兜底（老版本 CLI 或域不支持时）。
    if codes:
        wanted = [str(c).strip() for c in codes if str(c).strip()]
        if wanted:
            args += ["--codes", ",".join(wanted)]
    if source:
        args += ["--source", str(source)]
    rc, out = run_cli(args, timeout=timeout)
    if rc == 124:
        raise DatasourceFetchError(out.strip())
    if rc == -1:
        raise DatasourceUnavailable(out.strip())
    summary = _extract_json(out) or {}

    if summary.get("refused"):
        raise DatasourceFetchError(
            f"数据源软件拒绝启动本次取数：{summary.get('note') or out.strip()[-300:]}"
            f"（已有更新在跑；等它结束或停掉再重试）")

    # ---- 找出「本次新写」的落地文件：state.targets 优先，mtime 变化兜底
    state = _state_domain(root, dom)
    candidates: List[Path] = []
    for t in (state.get("targets") or []):
        p = Path(str(t))
        try:
            if p.is_file() and p.stat().st_mtime >= t0 - 5:
                candidates.append(p)
        except OSError:
            continue
    after = _snapshot(store)
    fresh = [store / name for name, mt in after.items()
             if mt >= t0 - 5 and (name not in before or mt > before[name])]
    for p in fresh:
        if p not in candidates:
            candidates.append(p)

    if not candidates:
        err = (state.get("error") or "").strip()
        if err:
            raise DatasourceFetchError(
                f"域 {dom} 这次没写出任何文件，数据源软件报错：{err}"
                f"（连续降级全部失败；可跑 `doctor` 看各源就绪情况，或指定 --source 换单个源重试）")
        if summary and summary.get("ok") is False:
            raise DatasourceFetchError(
                f"域 {dom} 取数失败：{summary.get('note') or ''} {out.strip()[-300:]}")
        return _empty_frame({"domain": dom, "rc": rc, "summary": summary,
                             "message": "本次没有写出任何落地文件（软件报 {rows} 为空或该域无数据）"})

    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name))
    target = candidates[-1]
    frame = _read_table(target)

    attrs: Dict[str, Any] = {
        "domain": dom,
        "source": state.get("source") or "",
        "message": state.get("message") or "",
        "targets": [str(p) for p in candidates],
        "target": str(target),
        "rows": int(len(frame)),
        "rc": rc,
        "summary": summary,
        "run_ts": state.get("run_ts") or summary.get("ts") or "",
        "empty": bool(state.get("empty")),
        "requested_source": source or "",
    }
    ref2id = {}
    try:
        ref2id = {ref: sid for sid, ref in _list_info()["sources"] if ref}
    except Exception:                                           # noqa: BLE001
        pass
    if attrs["source"]:
        attrs["source_id"] = ref2id.get(attrs["source"], "")
    if codes:
        wanted = [c for c in codes if str(c).strip()]
        frame, found, missing = _filter_codes(frame, wanted)
        attrs["codes_requested"] = [str(c) for c in wanted]
        attrs["codes_found"] = found
        attrs["codes_missing"] = missing
        attrs["codes_filtered"] = True
        attrs["rows_after_filter"] = int(len(frame))
        if missing:
            attrs["warn"] = (
                f"请求的代码里有 {len(missing)} 个不在数据源软件本次取的股票池里：{missing}"
                f"（池子来自 sources.yaml settings.universe_files / max_codes；"
                f"未过滤时 {attrs.get('rows')} 行，命中 {found}）。"
                f"要看全量请不传 codes，或把该代码加进股票池。")
    if state.get("empty") or len(frame) == 0:
        return _empty_frame(attrs)
    frame.attrs.update(attrs)
    return frame


# ------------------------------------------------------------------ 交叉校验

def crosscheck(domain: str, codes: Optional[List[str]] = None, sources: Optional[List[str]] = None,
               tol: float = 0.005, timeout: float = 900) -> Dict[str, Any]:
    """跑 `crosscheck --json`，直接返回它的报告 dict（含 verdict / comparisons / calibers）。

    注意：CLI 在口径不一致（caliber_mismatch）时**故意返回退出码 1**，所以这里只认 JSON，
    不把 rc 当失败。真正的失败（没有 JSON）才抛可读异常。
    """
    _require()
    dom = str(domain or "").strip()
    if not dom:
        raise DatasourceError("crosscheck() 需要 domain")
    args = ["crosscheck", dom, "--tol", str(tol), "--json"]
    if codes:
        args += ["--codes", ",".join(str(c) for c in codes)]
    if sources:
        args += ["--sources", ",".join(str(s) for s in sources)]
    rc, out = run_cli(args, timeout=timeout)
    if rc == 124:
        raise DatasourceFetchError(out.strip())
    if rc == -1:
        raise DatasourceUnavailable(out.strip())
    rep = _extract_json(out)
    if not isinstance(rep, dict):
        raise DatasourceFetchError(
            f"crosscheck 没有返回可解析的 JSON（rc={rc}）：{out.strip()[-500:]}")
    rep["_rc"] = rc                        # 保留真实退出码，便于调用方判断 CLI 口径
    return rep


if __name__ == "__main__":                 # 手工自检：python datasource_fallback.py
    _av = available()
    print(json.dumps(_av, ensure_ascii=False, indent=1))
    if _av["available"]:
        print("domains:", len(domains()), domains()[:8], "...")
        print("daily_bar 源链:", sources("daily_bar"))
