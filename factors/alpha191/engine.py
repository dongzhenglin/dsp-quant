# -*- coding: utf-8 -*-
"""factors/alpha191/engine.py — Alpha191 因子引擎（公式目录 → 可算面板因子）

定位：国泰君安 Alpha191（2017-06《基于短周期价量特征的多因子选股体系》）全 191 因子的
      统一入口。公式存放在 config/alpha191_factors.yaml（数据），本引擎负责读目录 → 解析 →
      在 OHLCV 面板上求值。**新增/修改/停用因子 = 改 YAML，不改代码**（遵守 AGENTS.md 动态化铁律）。

★ 数据来源与复现口径（可核查）：
  - 公式原文：国泰君安证券 2017-06 研报（191 条，含 GTJA 原始公式文字）
  - 消歧参照：DolphinDB `gtja191Alpha` 模块（docs.dolphindb.cn，逐因子核对算子语义与漏参）
              + JoinQuant `jqlib.alpha191` 公式字典（第二条独立转录，用于校对公式文字）
  - 本模块不复制上述实现的代码，只按其公开语义自研向量化算子（消歧记录见 ops.py）

★ 目录 schema（config/alpha191_factors.yaml）
    - id / formula / fields / ops / family / direction / needs / note
    - vars（可选）：{中间变量名: 子公式}，用于研报里"先定义 DTM/LD/HD/TR/A/B 再引用"的因子
      （如 a069 DTM/DBM、a146 A/B、a172/a186 LD/HD/TR）；变量按声明顺序求值，可引用前面的变量

★ 缺口（显式声明，不编造）：
  - alpha030 需 Fama-French 三因子收益（MKT/SMB/HML），本地无 HML 构造数据 → needs=ff3
  - alpha143 为自引用递归因子（SELF 依赖自身前期值），当前公式语言不支持递归 → needs=recursive
  - BANCHMARKINDEXOPEN/CLOSE（a75/a149/a181/a182）用 bars.db 的 SH.000300（沪深300）指数日线

★ 面板字段（build_panel 产出）：
  open/high/low/close/preclose/volume/amount/turn/vwap/ret/index_open/index_close
  其中 vwap = amount/volume（本地无现成 vwap，按成交额/成交量推导，与研报 VWAP 同义）

用法：
  from factors.alpha191.engine import load_catalog, compute, build_panel
  cat = load_catalog()                      # {alpha001: {formula, fields, ops, family, needs}, ...}
  panel = build_panel(sample_n=300, start="2024-01-01")
  s = compute("alpha001", panel)            # → DataFrame(日期 × 股票)
"""
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.alpha191 import ops as _ops
from factors.alpha191.parser import FormulaError, parse

__all__ = ["load_catalog", "ast_of", "compute", "compute_many", "build_panel",
           "close_only_funcs", "close_only_ids", "factor_ids", "family_of",
           "SOURCE", "CATEGORY", "MissingField"]

CATALOG_PATH = BASE / "config" / "alpha191_factors.yaml"
CATALOG_FALLBACK = BASE / "config" / "alpha191_factors.yaml.example"

CATEGORY = "alpha191"
SOURCE = ("国泰君安 Alpha191 (2017-06 短周期价量多因子) / 复现口径 "
          "DolphinDB gtja191Alpha + JoinQuant jqlib.alpha191")
VERSION = 1

# 指标字段 → 面板键
FIELD_MAP = {
    "SELF": "SELF",          # 自引用递归（alpha143）：由 _eval_recursive 逐日注入
    "MKT": "MKT", "SMB": "SMB", "HML": "HML",   # 本地 FF3（build_panel 注入）
    "OPEN": "open", "HIGH": "high", "LOW": "low", "CLOSE": "close",
    "VOLUME": "volume", "AMOUNT": "amount", "VWAP": "vwap", "RET": "ret",
    "BANCHMARKINDEXOPEN": "index_open", "BANCHMARKINDEXCLOSE": "index_close",
    "INDEXOPEN": "index_open", "INDEXCLOSE": "index_close",
}
# 本地无法提供的字段（对应因子标记 needs，不参与计算）
# 2026-09-15：MKT/SMB/HML 已由 data/build_ff3_factors.py 本地构造（ff3.db），
#   build_panel 注入面板列  不再是外部缺口（缺列时 _check_fields 抛 MissingField，不静默）
EXTERNAL_FIELDS = {}

# 窗口参数在各算子参数列表中的位置（-1 = 末位）；窗口必须是数字字面量
LAYOUT = {
    "DELAY": -1, "DELTA": -1, "SUM": -1, "MEAN": -1, "MA": -1, "STD": -1,
    "TSMIN": -1, "TSMAX": -1, "TSRANK": -1, "PROD": -1, "COUNT": -1,
    "DECAYLINEAR": -1, "WMA": -1, "SUMAC": -1, "HIGHDAY": -1, "LOWDAY": -1,
    "CORR": -1, "COVARIANCE": -1, "REGBETA": -1, "REGRESI": -1,
    "SUMIF": 1,        # SUMIF(X, N, cond) → 窗口在索引 1
    "SMA": None,       # SMA(X, N, M) 特殊
}

# 缺省窗口：研报里 `DELAY(CLOSE)` 这类省略写法等价于窗口 1（GTJA 简写）
DEFAULT_WINDOW = {"DELAY": 1}


class MissingField(KeyError):
    """公式引用了面板里没有的字段"""


# ============================================================
# 1. 目录加载
# ============================================================

_CATALOG = None
_AST_CACHE = {}


def _read_yaml(path: Path):
    """只依赖 PyYAML；缺失时回退示例模板（缺省不崩溃）"""
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_catalog(force: bool = False) -> dict:
    """读 config/alpha191_factors.yaml（缺失回退 .example）→ {因子id: 元数据}"""
    global _CATALOG
    if _CATALOG is not None and not force:
        return _CATALOG
    path = CATALOG_PATH if CATALOG_PATH.exists() else CATALOG_FALLBACK
    if not path.exists():
        raise FileNotFoundError(f"Alpha191 因子目录缺失：{CATALOG_PATH}（也未见 .example 模板）")
    doc = _read_yaml(path) or {}
    items = doc.get("factors") if isinstance(doc, dict) else doc
    out = {}
    for it in items or []:
        fid = str(it.get("id") or "").strip()
        if not fid:
            continue
        f = (it.get("formula") or "").strip()
        vars_ = it.get("vars") or {}
        rec = {
            "id": fid,
            "formula": f,
            "vars": {str(k): str(v) for k, v in vars_.items()},
            "fields": list(it.get("fields") or []),
            "ops": list(it.get("ops") or []),
            "family": it.get("family") or "量价",
            "direction": it.get("direction"),        # None = 未评估（不假设方向）
            "needs": it.get("needs"),                # None = 本地可算
            "note": it.get("note") or "",
            "source": it.get("source") or SOURCE,
        }
        needs = rec["needs"]
        if not needs:
            for fl in rec["fields"]:
                if fl in EXTERNAL_FIELDS:
                    needs = EXTERNAL_FIELDS[fl]
                    break
        # 2026-09-15 本地化修正：needs=ff3 的因子在 ff3.db 存在时视为可算
        if needs == "ff3" and (BASE / "data" / "cache" / "ff3.db").exists():
            needs = None
        rec["needs"] = needs
        rec["computable"] = bool(f) and not needs
        out[fid] = rec
    _CATALOG = out
    return out


def factor_ids(computable_only: bool = True):
    """全部因子 id（默认只返回本地可算的）"""
    cat = load_catalog()
    return [k for k, v in sorted(cat.items()) if (v["computable"] or not computable_only)]


def family_of(fid: str) -> str:
    cat = load_catalog()
    rec = cat.get(_norm(fid))
    return rec["family"] if rec else "其他"


def ast_of(fid: str):
    """因子 id → 表达式树（带缓存）；非法公式抛 FormulaError"""
    fid = _norm(fid)
    if fid not in _AST_CACHE:
        cat = load_catalog()
        if fid not in cat:
            raise KeyError(f"未知 Alpha191 因子：{fid}")
        _AST_CACHE[fid] = parse(cat[fid]["formula"])
    return _AST_CACHE[fid]


def _norm(name) -> str:
    """因子名归一：alpha191_1 / alpha_191_001 / 1 / alpha1  alpha191_001

    命名：GTJA 第 NNN 号因子 = `alpha191_NNN`（加前缀是为了与本工作区已有的
      WorldQuant Alpha101 因子 alpha001~alpha101 区分，避免重名覆盖）。
    """
    s = str(name).strip().lower().replace("alpha_191_", "alpha191_")
    m = re.fullmatch(r"alpha191_?(\d{1,3})", s)
    if m:
        return f"alpha191_{int(m.group(1)):03d}"
    if re.fullmatch(r"\d{1,3}", s):                 # 纯编号（1~191）
        return f"alpha191_{int(s):03d}"
    m = re.fullmatch(r"alpha(\d{1,3})", s)
    if m:                                           # 兼容 alpha001 写法（按 GTJA 编号解释）
        return f"alpha191_{int(m.group(1)):03d}"
    return s


# ============================================================
# 2. 求值
# ============================================================

def _as_df(v, panel):
    """标量/序列 → 面板（保持与面板同 index/columns，便于逐元素运算）"""
    if isinstance(v, pd.DataFrame):
        return v
    ref = next(iter(panel.values()))
    if isinstance(v, pd.Series):
        return pd.DataFrame(np.tile(v.values.reshape(-1, 1), (1, ref.shape[1])),
                            index=ref.index, columns=ref.columns)
    return pd.DataFrame(v, index=ref.index, columns=ref.columns)


def _window_of(arg, op_name=None):
    """取窗口参数：必须是数字字面量；部分算子（DELAY）允许省略并用缺省窗口"""
    if isinstance(arg, tuple) and arg[0] == "num":
        return float(arg[1])
    if op_name and op_name in DEFAULT_WINDOW:
        return float(DEFAULT_WINDOW[op_name])
    return None


def _is_int_literal(node):
    return isinstance(node, tuple) and node[0] == "num" and float(node[1]).is_integer()


def _eval(node, panel, fid, env=None):
    k = node[0]
    if k == "num":
        return float(node[1])
    if k == "field":
        name = node[1]
        if env and name in env:                     # ★目录 vars 中间变量优先
            return env[name]
        key = FIELD_MAP.get(name)
        if key and key in panel:
            return panel[key]
        if name in EXTERNAL_FIELDS:
            raise MissingField(f"{fid} 需要外部字段 {name}（needs={EXTERNAL_FIELDS[name]}）")
        raise MissingField(f"{fid} 引用未知字段 {name}")
    if k == "un":
        return -_eval(node[2], panel, fid, env)
    if k == "bin":
        return _eval_bin(node, panel, fid, env)
    if k == "ternary":
        c = _eval(node[1], panel, fid, env)
        a = _eval(node[2], panel, fid, env)
        b = _eval(node[3], panel, fid, env)
        c = c.astype(bool) if isinstance(c, pd.DataFrame) else _as_df(c, panel).astype(bool)
        a = _as_df(a, panel)
        b = _as_df(b, panel)
        a, b = _ops._align(a, b)
        return a.where(c, b)
    if k == "call":
        return _eval_call(node, panel, fid, env)
    raise FormulaError(f"未知节点类型 {k}")


def _eval_bin(node, panel, fid, env=None):
    op = node[1]
    if op in ("&&", "||"):
        l = _eval(node[2], panel, fid, env)
        r = _eval(node[3], panel, fid, env)
        l = l.astype(bool) if isinstance(l, pd.DataFrame) else _as_df(l, panel).astype(bool)
        r = r.astype(bool) if isinstance(r, pd.DataFrame) else _as_df(r, panel).astype(bool)
        l, r = _ops._align(l, r)
        return (l & r) if op == "&&" else (l | r)
    l = _eval(node[2], panel, fid, env)
    r = _eval(node[3], panel, fid, env)
    if op == "+":
        return l + r
    if op == "-":
        return l - r
    if op == "*":
        return l * r
    if op == "/":
        with np.errstate(divide="ignore", invalid="ignore"):
            return _ops._clean(l / r)
    if op == "^":
        with np.errstate(divide="ignore", invalid="ignore"):
            return _ops._clean(l ** r)
    if op in ("=", "!=", ">", "<", ">=", "<="):
        a, b = _ops._align(l, r) if isinstance(l, pd.DataFrame) and isinstance(r, pd.DataFrame) else (l, r)
        return {"=": lambda: a == b, "!=": lambda: a != b, ">": lambda: a > b,
                "<": lambda: a < b, ">=": lambda: a >= b, "<=": lambda: a <= b}[op]()
    raise FormulaError(f"{fid} 未知运算符 {op}")


def _eval_call(node, panel, fid, env=None):
    name = node[1]
    raw_args = list(node[2])

    def val(i):
        return _eval(raw_args[i], panel, fid, env)

    # ---- 截面 / 单参逐元素 ----
    if name in _ops.CS_OPS:
        if len(raw_args) != 1:
            raise FormulaError(f"{fid} {name} 只接受 1 个参数")
        return _ops.CS_OPS[name](val(0))
    if name in _ops.UNARY_OPS:
        if len(raw_args) != 1:
            raise FormulaError(f"{fid} {name} 只接受 1 个参数")
        return _ops.UNARY_OPS[name](val(0))
    if name in _ops.BIN_ELEM_OPS:
        if len(raw_args) != 2:
            raise FormulaError(f"{fid} {name} 需 2 个参数")
        return _ops.BIN_ELEM_OPS[name](val(0), val(1))
    if name == "SEQUENCE":
        if len(raw_args) != 1 or not _is_int_literal(raw_args[0]):
            raise FormulaError(f"{fid} SEQUENCE(N) 需整数常量")
        return ("__seq__", int(float(raw_args[0][1])))

    # ---- MIN / MAX：无参(截面) / 字面量≥2(时序窗口) / 序列(逐元素) ----
    if name in ("MIN", "MAX"):
        if len(raw_args) == 1:
            return _ops.CS_UNARY_OPS[name](val(0))
        if len(raw_args) == 2 and _is_int_literal(raw_args[1]) and float(raw_args[1][1]) >= 2:
            n = _window_of(raw_args[1])
            x = val(0)
            return _ops.ts_min(x, n) if name == "MIN" else _ops.ts_max(x, n)
        if len(raw_args) != 2:
            raise FormulaError(f"{fid} {name} 参数个数不支持：{len(raw_args)}")
        return _ops.ELEM_OPS[name](val(0), val(1))

    # ---- 时序算子 ----
    if name in LAYOUT:
        pos = LAYOUT[name]
        if name == "SMA":
            if len(raw_args) != 3:
                raise FormulaError(f"{fid} SMA(X,N,M) 需 3 个参数")
            return _ops.sma_cn(val(0), val(1), val(2))
        a0 = val(0)
        if name == "SUMIF":
            return _ops.ts_sumif(a0, _window_of(raw_args[pos], name), val(2))
        if name in ("CORR", "COVARIANCE", "REGBETA", "REGRESI"):
            a1 = val(1)
            if isinstance(a1, tuple) and a1 and a1[0] == "__seq__":
                # REGBETA(X, SEQUENCE(N))：X 对时间序号 1..N 的滚动回归斜率
                if name != "REGBETA":
                    raise FormulaError(f"{fid} {name} 尚不支持 SEQUENCE 自变量")
                return _ops.regbeta_seq(a0, int(a1[1]))
            n = _window_of(raw_args[pos], name)
            if n is None:
                raise FormulaError(f"{fid} {name} 缺少窗口参数")
            return _ops.TS_OPS[name][0](a0, a1, n)
        n = _window_of(raw_args[pos], name)
        if n is None:
            raise FormulaError(f"{fid} {name} 缺少窗口参数")
        return _ops.TS_OPS[name][0](a0, n)

    raise FormulaError(f"{fid} 未知算子 {name}")


def _check_fields(fid, panel):
    """按公式实际引用字段做前置校验（缺字段给明确错误，而非算出一片 NaN）"""
    cat = load_catalog()
    for fl in cat[fid]["fields"]:
        if fl in EXTERNAL_FIELDS:
            raise MissingField(f"{fid} 需要外部字段 {fl}（needs={EXTERNAL_FIELDS[fl]}）")
        key = FIELD_MAP.get(fl)
        if key is None or key not in panel:
            raise MissingField(f"{fid} 需要面板字段 {fl}→{key}，当前面板缺少")


def _build_env(fid, panel, rec):
    """求值目录 vars（中间变量）：按声明顺序，后声明可引用前面已算出的变量"""
    env = {}
    for name, expr in (rec.get("vars") or {}).items():
        env[name] = _eval(parse(expr), panel, f"{fid}.{name}", env)
    return env


def _is_recursive(rec) -> bool:
    """公式含 SELF  自引用递归因子（逐日迭代求值）"""
    return "SELF" in (rec.get("formula") or "") or "SELF" in (rec.get("fields") or [])


def _eval_recursive(fid, rec, panel) -> pd.DataFrame:
    """自引用递归因子求值：SELF 注入「当前值恒等于上一日结果」的常数面板

    alpha143 口径（研报原文）：CLOSE>DELAY(CLOSE,1)
        ? (CLOSE-DELAY(CLOSE,1))/DELAY(CLOSE,1)*SELF : SELF
    语义：上涨日以当日收益率更新因子，平/下跌日保持前值。

    实现（为什么不是向量化下三角）：
       SELF 语义要求「任何日期位置取到的都是**上一日**结果」而 DELAY(因子,1) 在
        逐日 `iloc[[i]]` 时会退化为 NaN（单行无历史），条件恒假  必须保留完整历史面板；
       于是把 SELF 注入为**常数面板**（每一行每一列都 = prev），历史算子（DELAY/CLOSE）
        仍拿到完整序列，而 SELF 恒等于上一日结果  对本式严格成立；
       逐行推进，只取当前行输出作为新的 prev（其余行丢弃）。
    复杂度 O(交易日  股票)，单因子一次性求值可接受；结果与逐日手工递推严格一致。
    """
    ast_ = ast_of(fid)
    for _n, _e in (rec.get("vars") or {}).items():
        if "SELF" in str(_e):
            raise FormulaError(f"{fid}: vars[{_n}] 引用 SELF，递归只支持主公式")
    idx = panel["close"].index
    cols = list(panel["close"].columns)
    n = len(idx)
    base = {k: v for k, v in panel.items() if isinstance(v, pd.DataFrame)}
    if not n:
        return pd.DataFrame(index=idx, columns=cols, dtype=float)

    # seed：首日无前值  用 1.0 进入首个上涨日（等价于「首日按当日收益起算」），
    #   与研报递推式在无前值时的取值一致；避免 NaN 顺着乘法链传染整列。
    rows = []
    prev = pd.Series(1.0, index=cols, dtype=float)
    for i in range(n):
        d = idx[i]
        const = pd.DataFrame(np.tile(prev.values, (n, 1)), index=idx, columns=cols)
        local = dict(base)
        local["SELF"] = const
        val = _as_df(_eval(ast_, local, fid, None), local).iloc[i]
        val = pd.to_numeric(val, errors="coerce").reindex(cols)
        rows.append(val)
        # 保持前值语义：本日 NaN（条件无解/停牌）沿用前值
        prev = val.where(val.notna(), prev)
    out = pd.DataFrame(rows, index=idx, columns=cols)
    return _ops._clean(out.astype(float))


def compute(fid, panel, check: bool = True) -> pd.DataFrame:
    """算单个因子  DataFrame(日期  股票)"""
    fid = _norm(fid)
    cat = load_catalog()
    if fid not in cat:
        raise KeyError(f"未知 Alpha191 因子：{fid}")
    rec = cat[fid]
    if not rec["computable"]:
        raise MissingField(f"{fid} 本地不可算（needs={rec['needs']}）：{rec['note']}")
    if check:
        _check_fields(fid, panel)
    if _is_recursive(rec):
        return _eval_recursive(fid, rec, panel)
    env = _build_env(fid, panel, rec) if rec.get("vars") else None
    out = _eval(ast_of(fid), panel, fid, env)
    out = out if isinstance(out, pd.DataFrame) else _as_df(out, panel)
    return _ops._clean(out.astype(float))


def compute_many(panel, ids=None, progress=None):
    """批量算因子 → {因子id: DataFrame}；单个失败不中断，失败项记入 '__failed__'"""
    ids = ids or factor_ids(computable_only=True)
    out, failed = {}, {}
    for i, fid in enumerate(ids, 1):
        try:
            out[fid] = compute(fid, panel)
        except Exception as e:                        # noqa: BLE001 — 逐因子隔离
            failed[fid] = f"{type(e).__name__}: {e}"
        if progress:
            progress(i, len(ids), fid)
    if failed:
        out["__failed__"] = failed
    return out


# ============================================================
# 3. 面板构建（bars.db）
# ============================================================

def _connect_ro(db, timeout=60):
    """以**只读**方式打开行情库（★2026-10-04 复核：已统一到 `data/ro_connect.connect_ro`）。

    ★本函数保留为薄包装（调用方 3 处不变）——**多级回退的意图由 connect_ro 实现**：
      先试普通 `mode=ro`（走正常读锁，并发写入时按 timeout 等待、且**能看到未 checkpoint 的
      `-wal` 里已提交的行**）；仅当它**打不开**时才考虑 `immutable=1` 兜底，且必须先过
      `data/ro_connect.immutable_allowed()` 守卫（ro_connect.py:71：`-wal`/`-journal` 非空或
      库文件头第 18/19 字节=2 ⇒ 拒绝 immutable）。即 immutable 只作"打不开"的兜底、
      **不作常规路径**，WAL 库永远不会用 immutable（避免静默少读已提交行）。

    ★订正**过期前提**：原 docstring 称"本机沙箱下 7.5GB bars.db 用普通 `mode=ro` 会直接抛
      `unable to open database file`，故 immutable 是沙箱必需"——该现象是**只读目录下建不了
      `-shm`**（WAL 库常态）；`data/ro_connect.py:31-34` 记录 2026-10-04 实测 `mode=ro` 能正常
      打开 bars.db（`MAX(date)='2026-09-30'`）⇒ 该前提已不成立，immutable 属过度使用。

    ★安全边界（仍然有效，勿改成"默认 immutable"）：本仓 `data/rank_live.py:89-93` 记录过
      bars.db 写入期间用 immutable 读会绕过锁与变更检测、读到撕裂页
      （`database disk image is malformed`）。
    """
    from data.ro_connect import connect_ro
    return connect_ro(db, timeout=timeout)


def build_panel(start=None, end=None, codes=None, sample_n=None, adjust="qfq",
                db=None, index_code="SH.000300", include_index=True):
    """从 data/cache/bars.db 构建 OHLCV 面板

    codes: 指定股票代码列表；None → 按 bar_meta 行数（≈数据完整度）取前 sample_n 只
    start/end: 'YYYY-MM-DD' 或 None（全区间）

    ★连接方式：走 `_connect_ro` → `data/ro_connect.connect_ro`（`mode=ro` 优先，
      immutable 须过 `-wal`/文件头守卫，见该函数说明）。
    """
    import sqlite3
    if db is None:
        db = BASE / "data" / "cache" / "bars.db"
    db = Path(db)
    if not db.exists():
        raise FileNotFoundError(f"行情库缺失：{db}")

    if codes is None:
        con = _connect_ro(db, timeout=30)
        try:
            pool = [r[0] for r in con.execute(
                "SELECT code FROM bar_meta WHERE adjust=? AND rows>=250 ORDER BY rows DESC LIMIT ?",
                (adjust, int(sample_n or 300)))]
        finally:
            con.close()
        if not pool:
            raise ValueError("bar_meta 无可选股票池（行情库未初始化？）")
        codes = pool

    ph = ",".join("?" * len(codes))
    where = ["adjust=?", f"code IN ({ph})"]
    args = [adjust] + list(codes)
    if start:
        where.append("date>=?")
        args.append(str(start))
    if end:
        where.append("date<=?")
        args.append(str(end))
    sql = ("SELECT code,date,open,high,low,close,preclose,volume,amount,turn "
           f"FROM daily_bar WHERE {' AND '.join(where)}")
    con = _connect_ro(db, timeout=60)
    try:
        df = pd.read_sql(sql, con, params=args)
    finally:
        con.close()
    if df.empty:
        raise ValueError("bars.db 无数据（未接入行情？）")

    df = df.drop_duplicates(subset=["code", "date"], keep="last")
    panel = {}
    for col in ["open", "high", "low", "close", "preclose", "volume", "amount", "turn"]:
        panel[col] = df.pivot(index="date", columns="code", values=col).sort_index()
    panel["volume"] = panel["volume"].astype(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        panel["vwap"] = (panel["amount"] / panel["volume"]).replace([np.inf, -np.inf], np.nan)
    pre = panel["preclose"]
    ret = panel["close"].div(pre) - 1.0
    ret = ret.where(pre.notna(), panel["close"].pct_change())
    panel["ret"] = _ops._clean(ret)

    if include_index:
        try:
            con = _connect_ro(db, timeout=30)
            try:
                ix = pd.read_sql("SELECT date,open,close FROM daily_bar WHERE code=? AND adjust='none'",
                                 con, params=[index_code])
            finally:
                con.close()
            if not ix.empty:
                ix = ix.drop_duplicates(subset=["date"]).set_index("date").sort_index()
                cols = panel["close"].columns
                for key, col in (("index_open", "open"), ("index_close", "close")):
                    panel[key] = pd.DataFrame(
                        np.repeat(ix[col].values.reshape(-1, 1), len(cols), axis=1),
                        index=ix.index, columns=cols).reindex(panel["close"].index)
        except Exception:                                   # 指数缺失只影响 4 个因子
            pass


    # 2026-09-15 解除 alpha191_030 的 needs=ff3：注入本地构造的 Fama-French 三因子
    #   （data/build_ff3_factors.py  data/cache/ff3.db，月频；按月份映射到面板每个交易日）
    try:
        _ff3p = BASE / "data" / "cache" / "ff3.db"
        if _ff3p.exists():
            import sqlite3 as _sq
            _c = _sq.connect(f"file:{_ff3p.as_posix()}?mode=ro", uri=True, timeout=30)
            _f = pd.read_sql_query("SELECT month, mkt, smb, hml FROM ff3_monthly", _c)
            _c.close()
            if len(_f):
                _f = _f.set_index("month")
                _ym = pd.Index([str(d)[:7] for d in panel["close"].index])
                for _col in ("mkt", "smb", "hml"):
                    _v = _f[_col].reindex(_ym)
                    panel[_col.upper()] = pd.DataFrame(
                        np.tile(_v.values.reshape(-1, 1).astype(float),
                                (1, panel["close"].shape[1])),
                        index=panel["close"].index, columns=panel["close"].columns)
    except Exception:
        pass          # ff3 缺失  MKT/SMB/HML 不可用（compute 会抛 MissingField，不静默）
    return panel


# ============================================================
# 4. 与 FACTOR_FUNCS 对接（只用 close 的因子可无缝进回测/排序链）
# ============================================================

def close_only_ids():
    """只依赖 CLOSE（+RET）的因子 id（含截面类）"""
    cat = load_catalog()
    return [k for k, v in sorted(cat.items())
            if v["computable"] and set(v["fields"]) <= {"CLOSE", "RET"}]


def close_series_ids():
    """**单序列可用**的因子 id：只依赖 CLOSE 且不含截面算子 RANK

    为什么排除 RANK：RANK 是**截面**算子，在单只股票序列上恒等于同一个值（1 只股票排名=1），
      因子退化成常数、毫无信息量。截面类因子必须走 compute(面板) 口径。
    """
    cat = load_catalog()
    return [k for k, v in sorted(cat.items())
            if v["computable"] and set(v["fields"]) <= {"CLOSE", "RET"}
            and "RANK" not in set(v["ops"])]


def close_only_funcs():
    """{因子id: f(close: Series) -> Series}  单序列可用因子（回测/排序链可直接用）"""
    funcs = {}
    for fid in close_series_ids():
        def _f(close, _fid=fid):
            return _eval_close_series(_fid, close)
        _f.__name__ = fid
        funcs[fid] = _f
    return funcs


def _eval_close_series(fid, close):
    """收盘价序列（或整块面板）→ 因子值（只用 CLOSE 类因子）

    ★2026 审计修复：`factor_engine.compute_factor_panel` / `bt_engine.backtest_direction` /
      `bt_runner` 按契约传**整块** close 面板（DataFrame: index=日期, columns=股票），
      原实现无条件 `pd.Series(close)` → `ValueError: Data must be 1-dimensional`
      （一旦在方向表里声明任一 alpha191_* 因子，整条评分链直接崩）。
      改为：DataFrame 直接按面板口径求值并原样返回（形状与入参一致）；
      Series 仍走原单序列路径（validation/factor_evaluator.py 等逐列调用方不变）。
    """
    if isinstance(close, pd.DataFrame):
        df = close.astype(float)
        panel = {"close": df, "ret": _ops._clean(df.pct_change())}
        return compute(fid, panel, check=False)
    close = pd.Series(close).astype(float)
    df = pd.DataFrame({"x": close.values}, index=close.index)
    panel = {"close": df, "ret": _ops._clean(df["x"].pct_change().to_frame())}
    out = compute(fid, panel, check=False)
    return out["x"]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cat = load_catalog()
    comp = [k for k, v in cat.items() if v["computable"]]
    print(f"Alpha191 目录：{len(cat)} 条，本地可算 {len(comp)} 条，缺口 {len(cat) - len(comp)} 条")
    for k, v in cat.items():
        if not v["computable"]:
            print(f"  缺口 {k}: needs={v['needs']} {v['formula'][:70]}")
    print(f"只用 CLOSE 的因子：{len(close_only_ids())} 条（其中单序列可直接用 {len(close_series_ids())} 条）")
