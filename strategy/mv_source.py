# -*- coding: utf-8 -*-
"""strategy/mv_source.py — ★流通市值**唯一取数入口**（权威 PIT 源 = `data/cache/hist_mv.db`）

为什么有这个模块（2026-10-06 收敛，数据边界第 38 条）：
  原先全仓 **13 文件 / 22 处**引用静态快照 `data/cache/circ_mv_map.csv`(`code,mv_yi` 亿元) 与
  `circ_mv_map_full.csv`(`ts_code,circ_mv` 万元)，而这两个文件**本机不存在、全仓含 git 均无生产者**
  ⇒ `bt_engine` 的 CS-03 市值分池整段跳过、8 个 `validation/` 脚本的市值档失效。
  静态 CSV 本身就是「无生产者 + 会过期」的口径缺口来源 ⇒ **不再生成静态 CSV**，
  所有市值取数统一走 `hist_mv.db`（PIT 月度）。

口径（**实测** 2026-10-06，`_tmp/circmv/probe_hist_mv.py`）：
  · 表 `hist_mv(month TEXT, code TEXT, circ_mv REAL)`，PK=(month, code)
  · **828,501 行 / 5,823 只 / 321 个月 / 2000-01~2026-09**，**月度零缺口**
  · `circ_mv` 单位 = **亿元**；`code` **带后缀**（`600519.SH`；无后缀行 0，后缀 SH 2,433 / SZ 3,047 / BJ 343）
  · 2020-12：3,965 只，第 300 名 = **351.62 亿**，中位 41.25 亿
  · 生产者：`data/build_hist_mv.py`（换手率反推 `amount/(turn/100)/1e8`）、`data/fetcher_hist_mv.py`（Tushare 精确版）

单位/代码格式显式转换（**跨源合并前先对拍**，数据边界第 12 条纪律）：
  · `yi`  : 亿元 = hist_mv 原值（本模块默认）
  · `wan` : 万元 = 亿元 × 1e4 —— 与旧 `circ_mv_map_full.csv`(circ_mv 万元) 的同量纲
  · `key="code6"` → 6 位裸代码（旧 `circ_mv_map.csv` 的键）；`key="full"` → `600519.SH` 带后缀
  ★双源对拍（`_tmp/circmv/probe_dualsource.py`，2026-09 月末）：
    与独立源 `instrument.db::instrument.ActiveCapital`（**万股**）× `bars.db` 不复权 close ÷1e4 比，
    比值中位 **0.9986**（600519=0.9886 / 000001=0.9828）⇒ 单位（亿元）与代码格式对齐成立；
    同源恒等式复算（bars 月末 `amount/(turn/100)/1e8`）比值 = **1.000000**（600519/000001/002456/300750）。

PIT 语义（**严格**）：
  `load_asof(date)` 取 `month < date[:7]` 的**最近完整月**（月内不使用当月快照 ⇒ 无月内前视），
  与 `docs/数据边界全量明细.md` 第 12/38 条一致。要「当月」请显式传 `allow_current=True`。

只读纪律：全部查询走 `data.ro_connect.connect_ro`（WAL 守卫；不写库、不建表）。
"""
from __future__ import annotations

import functools
import sqlite3
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
try:                                    # 规范解析器：env LWQUANT_CACHE_DIR > params.yaml > <repo>/data/cache
    from data.cache import CACHE_DIR as _CACHE_DIR
except Exception:                       # 导入失败退回仓库内相对目录（不硬编码绝对路径）
    _CACHE_DIR = BASE / "data" / "cache"
try:
    from data.ro_connect import connect_ro as _connect_ro
except Exception:                       # 极端兜底：ro_connect 不可用时退回 mode=ro URI（不写库）
    _connect_ro = None

#: 显示用路径（导入时解析）。★**所有取数走 `db_path()`（调用时动态解析）**：
#:   项目纪律「数据目录动态解析」+ `validation/test_immutable_guard_a.py::cache_dir()` 会在**运行中**
#:   改写 `data.cache.CACHE_DIR`（Ga-6 用它证明 WAL 里的最新月可读）⇒ 若把路径钉死在导入时，
#:   受控实验会读到真实库（实测会从 500 行变 5,550 行而 FAIL）。
MV_DB = Path(_CACHE_DIR) / "hist_mv.db"
YI_PER_WAN = 1e4                        # 1 亿元 = 1e4 万元
_UNITS = ("yi", "wan")
_KEYS = ("code6", "full")

__all__ = ["MV_DB", "db_path", "available", "latest_month", "months", "month_before", "load_month",
           "load_asof", "asof_map", "asof_table", "asof_panel", "code6", "lookup", "clear_cache"]


def db_path() -> Path:
    """权威源路径（★**每次调用**按 `data.cache.CACHE_DIR` 动态解析：env / params / monkeypatch 均生效）。"""
    try:
        from data.cache import CACHE_DIR as _cd
        return Path(_cd) / "hist_mv.db"
    except Exception:
        return Path(_CACHE_DIR) / "hist_mv.db"


def _conn(path=None):
    p = Path(path) if path else db_path()
    if _connect_ro is not None:
        return _connect_ro(p, timeout=5)
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)


def available() -> bool:
    """权威源是否可用（文件存在）。**不**在这里判表；空库由调用方按 `{}` 处理。"""
    return db_path().exists()


def clear_cache() -> None:
    """清空本进程的月份→市值缓存（长驻进程跨月/换库后可调）。"""
    _max_month_cached.cache_clear()
    _months_cached.cache_clear()
    _month_rows.cache_clear()
    _derived_cache.clear()


@functools.lru_cache(maxsize=8)
def _max_month_cached(path: str) -> str | None:
    if not Path(path).exists():
        return None
    con = _conn(path)
    try:
        row = con.execute("SELECT MAX(month) FROM hist_mv").fetchone()
        return row[0] if row else None
    finally:
        con.close()


def latest_month() -> str | None:
    """库内最新月份（'YYYY-MM'）；库缺失/空 → None。"""
    return _max_month_cached(str(db_path()))


@functools.lru_cache(maxsize=8)
def _months_cached(path: str) -> tuple:
    if not Path(path).exists():
        return ()
    con = _conn(path)
    try:
        return tuple(r[0] for r in con.execute("SELECT DISTINCT month FROM hist_mv ORDER BY month"))
    finally:
        con.close()


def months() -> tuple:
    """全部月份（升序元组）。"""
    return _months_cached(str(db_path()))


def month_before(date, allow_current: bool = False) -> str | None:
    """PIT：`date`（'YYYY-MM-DD' 或 'YYYY-MM'）**之前**的最近完整月；allow_current=True 时允许当月。"""
    path = db_path()
    if not path.exists():
        return None
    if not date:
        return _max_month_cached(str(path))     # date 缺省 = 库内最新月（非 PIT 场景：展示/最新快照）
    m = str(date)[:7]
    if not m:
        return None
    con = _conn(path)
    try:
        if allow_current:
            row = con.execute("SELECT MAX(month) FROM hist_mv WHERE month <= ?", (m,)).fetchone()
        else:
            row = con.execute("SELECT MAX(month) FROM hist_mv WHERE month < ?", (m,)).fetchone()
        return row[0] if row and row[0] else None
    finally:
        con.close()


@functools.lru_cache(maxsize=512)
def _month_rows(path: str, month: str) -> dict:
    if not Path(path).exists() or not month:
        return {}
    con = _conn(path)
    try:
        return {str(c).upper(): float(v)
                for c, v in con.execute("SELECT code, circ_mv FROM hist_mv WHERE month=?", (str(month),))
                if v is not None}
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def load_month(month: str) -> dict:
    """某月全部个股流通市值 → `{code 带后缀大写: 亿元}`（**只读缓存，勿原地修改**）。"""
    return _month_rows(str(db_path()), str(month))


def load_asof(date, allow_current: bool = False) -> tuple:
    """PIT 取数 → `(month, {code 带后缀大写: 亿元})`；取不到 → `(None, {})`（**不**静默造数）。"""
    m = month_before(date, allow_current=allow_current)
    if not m:
        return None, {}
    return m, load_month(m)


_derived_cache: dict = {}


def asof_map(date, key: str = "code6", unit: str = "yi",
             allow_current: bool = False) -> dict:
    """PIT 市值映射（供旧调用方直接替换 CSV 读取）。

    key  : 'code6'（'000001'，旧 `circ_mv_map.csv` 口径）| 'full'（'000001.SZ'，hist_mv 原样）
    unit : 'yi'（亿元，hist_mv 原值）| 'wan'（万元 = 亿元×1e4，旧 `circ_mv_map_full.csv` 口径）
    """
    if key not in _KEYS:
        raise ValueError(f"key 只支持 {_KEYS}")
    if unit not in _UNITS:
        raise ValueError(f"unit 只支持 {_UNITS}")
    path = str(db_path())
    month, raw = load_asof(date, allow_current=allow_current)
    if not raw:
        print(f"!! 市值缺口：{Path(path).name} 无 {str(date)[:7]} 之前的月份数据 → 本次市值档不可用"
              f"（不静默当作'无市值'）")
        return {}
    ck = (path, month, key, unit)
    if ck not in _derived_cache:
        f = 1.0 if unit == "yi" else YI_PER_WAN
        if key == "code6":
            _derived_cache[ck] = {str(k).split(".")[0]: v * f for k, v in raw.items()}
        else:
            _derived_cache[ck] = {k: v * f for k, v in raw.items()}
    return _derived_cache[ck]


def asof_table(date, codes=None, allow_current: bool = False) -> dict:
    """`{code6: 亿元}` 仅取 `codes`（可含带后缀/裸 6 位，自动归一）；缺市值的个股不在表内。"""
    raw = asof_map(date, key="code6", unit="yi", allow_current=allow_current)
    if codes is None or not raw:
        return raw
    out = {}
    for c in codes:
        v = raw.get(code6(c))
        if v is not None:
            out[code6(c)] = v
    return out


def code6(code) -> str:
    """任意代码写法 → 6 位裸代码大写（'600519.SH'/'sh.600519'/'600519' → '600519'）。"""
    s = str(code).strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if s.startswith(pre):
            s = s[3:]
            break
    return s.split(".")[0]


def lookup(mv_map: dict, code, default=float("nan")) -> float:
    """在任意键制的市值表里取值（带后缀 / 6 位 / 大小写混用皆可）。"""
    if not mv_map:
        return default
    if code in mv_map:
        return mv_map[code]
    c6 = code6(code)
    if c6 in mv_map:
        return mv_map[c6]
    up = str(code).upper()
    if up in mv_map:
        return mv_map[up]
    if "." not in str(code):              # 罕见路径：裸 6 位查「带后缀键」的表（O(n)，仅此处兜底）
        for k, v in mv_map.items():
            if str(k).split(".")[0] == c6:
                return v
    return default


def asof_panel(date, codes, allow_current: bool = False) -> tuple:
    """★CS-03「按当期可见市值分档」的**唯一**取数实现（月度 PIT + 面板中位数）。

    返回 `(PIT 月, {code6: 亿元}（仅面板内可取到的）, 面板市值中位数)`；
    取不到月份 → `(None, {}, None)`。中位数 = 面板内**有市值**个股的中位数
    （缺市值的个股不参与，与旧实现 `np.nanmedian` 等价 ⇒ 迁移前后可比）。
    """
    month, raw = load_asof(date, allow_current=allow_current)
    if not raw:
        return None, {}, None
    out = {}
    for c in codes:
        v = lookup(raw, c)
        if v == v and v is not None:          # v==v ⇒ 非 NaN
            out[code6(c)] = float(v)
    med = float(np.median(list(out.values()))) if out else None
    return month, out, med
