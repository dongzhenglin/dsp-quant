"""Loader for the `a-stock-data` skill's embedded Python (SKILL.md → importable module).

The skill ships as a single Markdown file whose 60 endpoints live in ~62 fenced
```python blocks. Each block is self-contained (it repeats its own imports), and
several blocks end with *usage examples* that would hit the network if executed.

This module extracts only the **library** part of every block:

  keep  : import / from-import / def / class / try-blocks / module constants
  drop  : example statements (bare calls, prints, example loops and conditionals,
          and example variables such as `recent_20 = data[-20:]`)
  except: call-valued setup constants that real code needs (EM_SESSION,
          _em_adapter, IWENCAI_*, CN_TZ, _ctx, _TICKER_RE), including the
          attribute tweaks applied to them (`_ctx.verify_mode = ...`)

A module constant is recognised by name: `UPPER_CASE` or `_leading_underscore`.
Nothing here performs I/O: `load()` only compiles and execs definitions, so it is
safe to import. Every endpoint is then reachable as a module attribute:

    >>> import astock_skill as sk
    >>> sk.norm_ticker("600519.SH")
    '600519'
    >>> sk.tencent_quote(["600519"])          # doctest: +SKIP

The SKILL.md path is resolved dynamically (DSH_HOME first, then the project's
skill mirrors) so the file is never copied into the codebase.
"""

from __future__ import annotations

import ast
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "SKILL_NAME",
    "skill_path",
    "extract_library_code",
    "load",
    "available",
    "endpoints",
]

SKILL_NAME = "a-stock-data"

# Call-valued module constants that are setup, not examples (see module docstring).
_KEEP_CONSTANTS = frozenset({
    "_TICKER_RE",      # re.compile  — ticker grammar used by norm_ticker()
    "EM_SESSION",      # requests.Session — connection pooling for 东财
    "_em_adapter",     # HTTPAdapter(Retry) — 东财 throttling/retry policy
    "IWENCAI_BASE",    # env-derived base URL
    "IWENCAI_KEY",     # env-derived API key
    "CN_TZ",           # timezone(timedelta(hours=8)) — A 股本地时间
    "_ctx",            # ssl.create_default_context() — 官方源 TLS
})

# A module constant is UPPER_CASE or _leading_underscore; example variables are not.
_CONSTANT_NAME_RE = re.compile(r"^_?[A-Z][A-Z0-9_]*$")

_DEF_NODES = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_BLOCK_RE = re.compile(r"```python\n(.*?)\n```", re.S)

_lock = threading.Lock()
_cache: Optional[Dict[str, Any]] = None
_source: Optional[Tuple[str, str]] = None


def _candidate_paths() -> List[Path]:
    """SKILL.md locations, newest-first: DSH_HOME, then the project skill mirrors."""
    here = Path(__file__).resolve()
    project = here.parents[1] if len(here.parents) > 1 else here.parent
    roots: List[Path] = []
    dsh_home = os.environ.get("DSH_HOME")
    if dsh_home:
        roots.append(Path(dsh_home) / "skills")
    roots += [
        project / "harness" / "home" / "skills",
        project / "assets" / "skills",
    ]
    return [r / SKILL_NAME / "SKILL.md" for r in roots]


def skill_path() -> Path:
    """Absolute path of the installed SKILL.md (raises if the skill is missing)."""
    for path in _candidate_paths():
        if path.is_file():
            return path
    raise FileNotFoundError(
        "a-stock-data skill not found. Looked in:\n  "
        + "\n  ".join(str(p) for p in _candidate_paths())
    )


def _ensure_skill_importable(skill_dir: Path) -> None:
    """把技能自己的目录放上 sys.path —— 技能自带模块必须能被 `import`。

    ★2026-10-14 R345（业主报障「LWQuant-TickCollect 天天 rc=0 却 0 行入库」）：
    `extract_library_code()` 保留了 SKILL.md 里 `from datasource_fallback import available,
    domains, fetch, crosscheck, run_cli` 这一行 —— 它写在一个 ```python **用法示例**块里，
    但语法上是 Import 语句，所以不被「丢示例」规则丢弃；而技能目录**不在 sys.path 上**
    ⇒ `load()` 直接抛 `ModuleNotFoundError: No module named 'datasource_fallback'`
    ⇒ 任何 `sk.<端点>` 调用都失败（`data/fetch_tick_astock.py` 于是 10 只全部 `[FAIL]`、
    0 行入库，却因为脚本只统计 per-code 异常、收尾 `return 0` 而**退出码仍是 0**，页面上
    看起来是「成功」）。实测该行 import 在提取码里是唯一一处 datasource_fallback 引用
    （`FB.` 用法 0 处），所以失败纯粹由「技能目录不可导入」引起。

    技能目录里确实有 `datasource_fallback.py`（SKILL.md 明文「随本 skill 一起分发」），
    所以正确修法是让这个目录可导入，而不是丢掉那一行 import。

    为什么 insert(0)：技能自带的同名模块必须优先于任何第三方同名包。
    为什么只插不清：技能的函数在**调用期**（不是 load 期）还会 import/使用它。
    """
    target = str(skill_dir)
    if target not in sys.path:
        sys.path.insert(0, target)


def _ensure_datasource_root(skill_dir: Path) -> None:
    """让技能自带的降级桥找得到本机「数据源软件」。

    `datasource_fallback.py` 按 `SKILL_DIR.parents[1:6] / "数据源软件"` 猜根目录，
    支持环境变量 `DSHQ_DATASOURCE_ROOT` 覆盖。而实测实际加载的技能来自
    `C:\\Users\\Administrator\\.dsh\\skills\\a-stock-data\\SKILL.md`（`_candidate_paths()`
    的 DSH_HOME 优先），它的上溯路径**够不到** `D:\\华为家庭存储\\DEEPSEEK\\数据源软件`
    ⇒ 降级桥会一直报「不可用」。这里补一个默认值：只有调用方没设、且候选目录确实
    像数据源软件根目录（`datasource/__init__.py` 或缺省 `config/dshquant_map.yaml`）时才设。
    """
    if os.environ.get("DSHQ_DATASOURCE_ROOT"):
        return
    candidates = [Path(__file__).resolve().parents[1].parent / "数据源软件"]   # 仓外同级目录
    candidates += [p / "数据源软件" for p in skill_dir.parents[1:6]]
    for cand in candidates:
        try:
            if (cand / "datasource" / "__init__.py").is_file() or (cand / "config" / "dshquant_map.yaml").is_file():
                os.environ["DSHQ_DATASOURCE_ROOT"] = str(cand)
                return
        except OSError:
            continue


def _ensure_ca_bundle() -> None:
    """Point `requests` at a CA bundle that includes 申万's missing intermediate.

    www.swsresearch.com sends only its leaf certificate (verified 2026-09-12:
    chain length 1), so OpenSSL reports "unable to get local issuer certificate"
    and §6.7 申万行业变迁史 fails. `scripts/build_astock_ca.py` fetches the issuer
    from the leaf's AIA URL and concatenates it with certifi.

    Only applies when the caller has not set REQUESTS_CA_BUNDLE, so an explicit
    choice always wins. Verification stays ON — this adds a CA, never disables TLS.
    """
    if os.environ.get("REQUESTS_CA_BUNDLE"):
        return
    bundle = Path(__file__).resolve().parent / "cache" / "astock_ca" / "ca-bundle.pem"
    if bundle.is_file():
        os.environ["REQUESTS_CA_BUNDLE"] = str(bundle)


def _is_literalish(node: ast.AST) -> bool:
    """True when an assignment value cannot perform I/O (no calls, no awaits)."""
    return not any(isinstance(n, (ast.Call, ast.Await)) for n in ast.walk(node))


def _is_constant_name(name: str) -> bool:
    """Module constants are UPPER_CASE or _leading_underscore; example vars are not."""
    return name.startswith("_") or bool(_CONSTANT_NAME_RE.match(name))


def _assignment_targets(node: ast.stmt) -> Tuple[List[str], List[str]]:
    """Split an assignment's targets into plain names and attribute-root names."""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    names: List[str] = []
    roots: List[str] = []
    for target in targets:
        if isinstance(target, ast.Name):
            names.append(target.id)
        elif isinstance(target, ast.Attribute):
            base = target
            while isinstance(base, ast.Attribute):
                base = base.value
            if isinstance(base, ast.Name):
                roots.append(base.id)
    return names, roots


def _global_reads(trees: List[ast.Module]) -> frozenset:
    """Module-scope names that the shipped definitions actually read.

    Pinning constants by use keeps the loader correct across skill upgrades: a new
    release can add a call-valued constant (`_CN_TZ`, `_OPTION_CODE`, ...) that the
    old name whitelist does not know, and without this it would be dropped and only
    surface much later as a NameError at call time.
    """
    names: set = set()
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, _DEF_NODES):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                        names.add(sub.id)
    return frozenset(names)


def _library_nodes(tree: ast.Module, needed_globals: frozenset = frozenset()) -> List[ast.stmt]:
    kept: List[ast.stmt] = []
    for node in tree.body:
        if isinstance(node, _DEF_NODES):
            kept.append(node)
        elif isinstance(node, ast.Try):
            kept.append(node)                      # _em_adapter setup lives in one
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            names, roots = _assignment_targets(node)
            if not names and not roots:
                continue                           # subscript/example target
            if _is_literalish(node.value):
                if names and all(_is_constant_name(n) for n in names):
                    kept.append(node)              # SH_INDEX, _TDX_SERVERS, ...
            elif _KEEP_CONSTANTS.intersection(names + roots):
                kept.append(node)                  # EM_SESSION, _ctx.verify_mode = ...
            elif names and all(_is_constant_name(n) for n in names) and needed_globals.intersection(names):
                kept.append(node)                  # _CN_TZ, _OPTION_CODE, ... (value is pure)
    return kept


def extract_library_code(text: str) -> str:
    """Return the concatenated, example-free Python source of a SKILL.md."""
    blocks: List[ast.Module] = []
    for match in _BLOCK_RE.finditer(text):
        try:
            blocks.append(ast.parse(match.group(1)))
        except SyntaxError:                        # a non-runnable illustration
            continue
    needed = _global_reads(blocks)
    chunks: List[str] = []
    for tree in blocks:
        if not tree.body:
            continue
        kept = _library_nodes(tree, needed)
        if not kept:
            continue
        for node in kept:
            node.lineno = 1                        # decouple from original offsets
            node.end_lineno = 1
            node.col_offset = 0
            node.end_col_offset = 0
        module = ast.Module(body=kept, type_ignores=[])
        chunks.append(ast.unparse(ast.fix_missing_locations(module)))
    if not chunks:
        raise ValueError("no runnable python blocks found in SKILL.md")
    return "\n\n".join(chunks)


def load(force: bool = False) -> Dict[str, Any]:
    """Exec the skill's library code once and return its namespace."""
    global _cache, _source
    with _lock:
        if _cache is not None and not force:
            return _cache
        path = skill_path()
        source = extract_library_code(path.read_text(encoding="utf-8"))
        _ensure_ca_bundle()
        # ★R345：技能目录必须可导入（SKILL.md 的用法块里有 `from datasource_fallback import …`），
        #   并顺手把降级桥的数据源根目录补上 —— 顺序无所谓，但必须在 exec 之前。
        _ensure_skill_importable(path.parent)
        _ensure_datasource_root(path.parent)
        namespace: Dict[str, Any] = {
            "__name__": f"{SKILL_NAME}.skillmd",
            "__file__": str(path),
        }
        exec(compile(source, f"{path}#extracted", "exec"), namespace)
        _cache, _source = namespace, (str(path), source)
        return namespace


def available() -> bool:
    """True when the skill file can be located (no compilation attempted)."""
    try:
        skill_path()
    except FileNotFoundError:
        return False
    return True


def endpoints() -> List[str]:
    """Public callables the extracted code *defines* (not the names it imports)."""
    ns = load()
    origin = ns.get("__name__")
    return sorted(
        name for name, value in ns.items()
        if not name.startswith("__") and callable(value)
        and getattr(value, "__module__", None) == origin
    )


def __getattr__(name: str) -> Any:                 # pragma: no cover - thin proxy
    """Expose every skill function as an attribute of this module."""
    if name.startswith("__"):
        raise AttributeError(name)
    try:
        return load()[name]
    except KeyError as exc:
        raise AttributeError(f"{name!r} is not provided by {SKILL_NAME}") from exc
