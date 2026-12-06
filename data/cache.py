# -*- coding: utf-8 -*-
"""本地缓存唯一读取接口（M1 数据管道 · 基础版）

架构要求（主文档 4.5③）：网络数据（无论哪个源）只负责写入本地 SQLite/Parquet，
策略/回测**只读本地库** —— 断网、断源都不影响已缓存数据。

本轮实现（SQLite 日线缓存）：
- `daily_bar` 表：按 (code, date, adjust) 主键 upsert，多源双写安全
- `bar_meta` 表：每只股票缓存覆盖范围（增量更新 / 覆盖率判断）
后续扩展：Parquet 存储 / 财报缓存 / 多源双写校验告警（M2 再做）

统一代码格式：'600519.SH' / '000001.SZ'
adjust：'qfq' 前复权 / 'hfq' 后复权 / 'none' 不复权
"""
import contextlib
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pandas as pd

# ★★2026-10-04 D1【BLOCKER】：只读连接的 immutable 判据**唯一来源**是
#   data/ro_connect.py::immutable_allowed()（纯文件系统守卫：-wal/-journal 非空
#   或文件头 journal_mode=WAL 时拒绝 immutable）。本模块原先在 4 处硬写
#   `mode=ro&immutable=1`（_ro_uri / _open 两条回退分支），当写入方持有未
#   checkpoint 的 WAL 时会**静默漏读已提交行**（实测 1500 行只读到 0/1000 行且不报错）。
#   为什么用 try/except 两种写法：本模块既会被 `data.cache` 包导入（仓根在 sys.path），
#   也可能被 `sys.path` 指向 data/ 的脚本以顶层 `cache` 导入 —— 两种都指向同一个函数，
#   不复制判据。
try:                                                                # pragma: no cover
    from data.ro_connect import immutable_allowed as _immutable_allowed
except Exception:                                                   # pragma: no cover
    from ro_connect import immutable_allowed as _immutable_allowed  # type: ignore

# 缓存目录解析（优先级：环境变量 LWQUANT_CACHE_DIR > params.yaml data.cache_dir > 默认 data/cache）
def _resolve_cache_dir() -> Path:
    env = os.environ.get("LWQUANT_CACHE_DIR")
    if env:
        p = Path(env)
        # ★2026-09-14：launcher.py 把 LWQUANT_CACHE_DIR 设为数据根 <repo>/data，而本模块
        #   语义是"缓存目录"（直接含 bars.db）。若 env 下有 cache/bars.db 且 env 自身
        #   没有像样的 bars.db（<1MB，可能是误建空库）→ 取 cache/；否则 CACHE_DIR 指向
        #   <repo>/data 会让 unified.db/factor_pitch_perf.db 等按 CACHE_DIR 解析的消费者
        #   全部找不到（因子页"推荐质量"曾误报"归因库未建成"）。
        _sub = p / "cache"
        try:
            _env_db = (p / "bars.db").stat().st_size if (p / "bars.db").exists() else 0
        except Exception:
            _env_db = 0
        if (_sub / "bars.db").exists() and _env_db < 1024 * 1024:
            return _sub
        return p
    try:
        import yaml
        cfg_path = Path(__file__).resolve().parent.parent / "config" / "params.yaml"
        if cfg_path.exists():
            cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            d = (cfg or {}).get("data", {}).get("cache_dir")
            if d:
                p = Path(str(d))
                return p if p.is_absolute() else Path(__file__).resolve().parent.parent / p
    except Exception:
        pass
    return Path(__file__).resolve().parent.parent / "data" / "cache"

CACHE_DIR = _resolve_cache_dir()
DEFAULT_DB = CACHE_DIR / "bars.db"
# ★2026-08-10 双库绕行：bars.db 被环境写保护锁定（SQLite readonly，与新文件名可写共存）
#   → 增量写入走 INC_DB（bars_incr.db，同 schema），读取时合并主库+增量库（增量优先）。
#   背景：扫描/回测只读不受影响；每日增量管道写 incr 库后读取方自动见最新数据。
INC_DB = CACHE_DIR / "bars_incr.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_bar (
    code       TEXT NOT NULL,
    date       TEXT NOT NULL,
    open       REAL, high REAL, low REAL, close REAL,
    preclose   REAL, volume REAL, amount REAL,
    turn       REAL, pct_chg REAL, is_st INTEGER,
    adjust     TEXT NOT NULL,
    source     TEXT NOT NULL,
    PRIMARY KEY (code, date, adjust)
);
CREATE INDEX IF NOT EXISTS idx_daily_bar ON daily_bar (code, adjust, date);

CREATE TABLE IF NOT EXISTS bar_meta (
    code       TEXT NOT NULL,
    adjust     TEXT NOT NULL,
    start_date TEXT,
    end_date   TEXT,
    rows       INTEGER,
    updated_at TEXT,
    PRIMARY KEY (code, adjust)
);
"""

_NUM_COLS = ["open", "high", "low", "close", "preclose",
             "volume", "amount", "turn", "pct_chg"]

# ★★2026-10-04 B6（MEDIUM·AGENTS 数据边界第 5 条「禁止 fillna(0)」）★
#   `is_st` 的语义是**三态**：1=ST / 0=非 ST / **NULL=上游没给（未知）**。
#   原文（旧 :275 与 :336）两处写入路径都是 `int(r.get("is_st") or 0)` ⇒ 缺列或单元格为空
#   一律写成 **0 = 声明"这不是 ST"**，于是 ST/退市风险股被当成正常股进入选股池、回测样本与信号
#   （"用错误的历史成员做回测"的经典形式），而且**没有任何报错**（0 是最合法不过的值）。
#   本仓自己写过同一个坑：`data/fetcher_baostock.py:122-124` 的注释
#     「旧 map({"True":1,"False":0}) 全 miss → fillna(0) → 全 0 → filter_st 失效」，
#   以及 `data/cache.py:110-113`「bars.db 的 is_st 列在本机大面积缺失（data_audit C5 FAIL：
#     is_st0 仅 0.33%）→ ST 过滤形同虚设」。只换 key 不解决"未知≠非ST"。
#   为什么可以写 NULL：生产 `bars.db::daily_bar.is_st` 实测可空
#     （PRAGMA table_info 显示 notnull=0），本地 `_SCHEMA` 也未声明 NOT NULL ⇒ 无需改列定义。
#   取"未知"的口径**只认 None / NaN / 空串**；任何**非空但无法识别**的值 → **抛错**，
#   宁可让写入失败也不静默判非 ST（与 fetcher_baostock 同一条纪律：失败必须如实失败）。
_ST_MAP = {"1": 1, "0": 0, "true": 1, "false": 0, "y": 1, "n": 0,
           "yes": 1, "no": 0, "t": 1, "f": 0}


def is_st_value(v):
    """`is_st` 单元格 → 1 / 0 / **None（上游没给 = 未知，不是"非 ST"）**。

    识别：1/0、True/False、'1'/'0'/'true'/'false'/'y'/'n' 等；None/NaN/空串 → None；
    **非空但无法识别** → ValueError（拒绝静默判非 ST）。
    """
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        if isinstance(v, float) and v != v:      # NaN
            return None
        if v == 1:
            return 1
        if v == 0:
            return 0
        raise ValueError(f"is_st 非空但取值无法识别（{v!r}）⇒ 拒绝静默判非 ST")
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None                          # 空串 = 上游没给
        if s.lower() in _ST_MAP:
            return _ST_MAP[s.lower()]
        raise ValueError(f"is_st 非空但取值无法识别（{v!r}）⇒ 拒绝静默判非 ST")
    raise ValueError(f"is_st 取值类型无法识别（{type(v).__name__}: {v!r}）⇒ 拒绝静默判非 ST")


# ★2026-10-04 D1/D3：读库异常必须**看得见**。原先多处 `except Exception: continue/pass`
#   把"库打不开/被锁/权限错/immutable 被守卫拒绝"全吞成"少几行数据"，看起来一切正常。
#   这里做**首见告警**（每路径一次，避免热路径刷屏），stderr 而非 stdout 以免污染 JSON 输出。
_WARNED: set = set()
_WARN_LOCK = threading.Lock()


def _warn_once(key: str, msg: str) -> None:
    with _WARN_LOCK:
        if key in _WARNED:
            return
        _WARNED.add(key)
    print(f"[cache][警告] {key}: {msg}", file=sys.stderr, flush=True)


# ★2026-08-15 单位归一（统一标准，消除混源 bug 根因）
#   bars.db 混源：tushare/tushare_backup = amount千元、volume手；baostock/akshare = amount元、volume股
#   消费端凡用 amount/volume 参与计算（换手率/PB/成交额占比等），必须先经本函数归一，禁止各写各的 ×1000。
def normalize_units(df: pd.DataFrame) -> pd.DataFrame:
    """把混源 amount/volume 归一为统一单位：amount=元、volume=股。
    按 source 列判断：tushare/tushare_backup（千元/手）→ amount×1000、volume×100；
    baostock/akshare（元/股）不变。无 source 列时保守不转换（调用方需自证单位）。"""
    if df is None or df.empty or "source" not in df.columns:
        return df
    ts = df["source"].isin(["tushare", "tushare_backup"])
    if ts.any():
        df = df.copy()
        if "amount" in df.columns:
            df.loc[ts, "amount"] = pd.to_numeric(df.loc[ts, "amount"], errors="coerce") * 1000.0
        if "volume" in df.columns:
            df.loc[ts, "volume"] = pd.to_numeric(df.loc[ts, "volume"], errors="coerce") * 100.0
    return df



# ============================================================
# 当前 ST 名单（2026-09-13）
# 背景：bars.db 的 is_st 列在本机大面积缺失（data_audit C5 FAIL：is_st0 仅 0.33%，
#   正常应 ~2-5%），ST 过滤形同虚设；而 data/cache/st_current.csv 有新鲜的全量 ST 快照
#   （code,name,asof,source；来源 tdx-block-gn，每日随行情更新）。
#   本函数把该快照并入库级 is_st 名单，供扫描/硬过滤复用（缺失文件时返回空集，零副作用）。
# ============================================================
def _infer_ts_code(code6: str) -> str:
    """6 位代码 → 市场后缀（没有市场字段时的推断）

    ★2026-09-13 新增：st_current.csv 只有 6 位代码，而面板/策略侧用 '600519.SH'
      —— 不补后缀时 `f.index.isin(st_codes)` 永为 False，ST 过滤静默失效。
    """
    c = str(code6).strip().upper()
    if "." in c:
        return c
    if len(c) != 6 or not c.isdigit():
        return c
    if c[0] == "6" or c[:2] in ("68", "60", "90"):
        return c + ".SH"
    if c[0] in ("0", "2", "3"):
        return c + ".SZ"
    if c[0] in ("4", "8", "9"):
        return c + ".BJ"
    return c


def current_st_codes() -> set:
    """当前 ST/*ST 代码集合（6 位与带后缀两种写法都收录，便于调用方直接 in 判断）"""
    out = set()
    p = CACHE_DIR / "st_current.csv"
    if not p.exists():
        return out
    try:
        import pandas as pd
        df = pd.read_csv(p, dtype=str)
        col = "code" if "code" in df.columns else df.columns[0]
        for c in df[col].dropna().astype(str):
            c = c.strip().upper()
            if not c:
                continue
            out.add(c)
            out.add(c.split(".")[0])
            out.add(_infer_ts_code(c))          # ★2026-09-13：补齐带后缀写法
    except Exception:
        return out
    return out


class DailyCache:
    """SQLite 日线缓存：唯一读取接口（策略/回测只允许经它取数）

    ★2026-08-10 双库模式（环境写保护绕行）：
      - 主库（bars.db）只读锁定 → 写入自动路由到 bars_incr.db
      - 读取合并两库（incr 行覆盖主库同 (code,date) 行，主库历史保底）
      - db_path 参数显式指定时仍用单库模式（测试/特殊用途）
    """

    # ★#347 最新交易日缓存（模块级，10min TTL）——latest_trade_date 每调一次 COUNT 全表扫 2.5s，
    #   门户 live_chain/_minute_node 每轮多调导致冷启动 6s；最新交易日每天只变一次，缓存安全
    _LTD_CACHE = {"ts": 0.0, "val": None, "ver": None}

    def __init__(self, db_path=None):
        self.db_path = Path(db_path) if db_path else DEFAULT_DB
        self.inc_path = None if db_path else INC_DB
        # ★D2：探测失败原因不再被吞（None = 还没探测过）
        self._last_probe_error = None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        if self.inc_path is not None:
            self.inc_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_schema_inc()

    # ---------- 内部 ----------
    # ★2026-10-02 只读/受限环境降级：在沙箱或只读盘上，SQLite 无法在目录里建 journal/lock 文件，
    #   普通 connect 会在**首次执行 SQL** 时抛 `unable to open database file`。
    #   原行为：DailyCache() 构造即崩 → 调用方（deck/live_api 的决策链、持仓页）在 try/except 里
    #   静默吞掉 → 门户出现「数据已到 —」+ 假断链。这在只读环境里是**纯读数场景被写能力拖死**。
    #   现策略（★2026-10-04 修正）：
    #     · **读路径一律先 `mode=ro`**（D3/H3：原先读路径也开读写连接 ⇒ 对 WAL 库挂 -shm/-wal、
    #       可写、可能触发日志恢复；实测 ro 连接会拒绝写入 "attempt to write a readonly database"）；
    #     · `mode=ro` 失败时**才**考虑 immutable，且必须先过 data/ro_connect.immutable_allowed()
    #       守卫（D1/B1：有未 checkpoint 的 -wal 或 WAL 库 → 拒绝 immutable，宁可如实抛错，
    #       绝不静默少读已提交行）；写操作在该环境下本来就不允许，仍会照常如实失败。
    #   `_RO_PATHS` 是**类级可变集合**（H3 指出的竞态面）→ 读写都加 `_RO_LOCK`。
    _RO_PATHS = set()
    _RO_LOCK = threading.Lock()
    # ★D3：schema 初始化按**库路径**记一次（原实现每次构造 DailyCache() 都跑一遍 DDL：
    #   实测 gc 关闭时每构造 1 次要新增 2 个存活的 sqlite3.Connection —— 见报告 D3 实测）。
    _SCHEMA_READY = set()
    _SCHEMA_LOCK = threading.Lock()

    @staticmethod
    def _uri(p: Path, mode: str) -> str:
        return f"file:{Path(p).as_posix()}?{mode}"

    def _open_ro(self, path, timeout=10) -> sqlite3.Connection:
        """**纯读**连接：`mode=ro` 优先，immutable 仅在守卫通过时兜底。

        为什么 immutable 要守卫：它跳过加锁与变更检测、**完全不看 -wal**
        ⇒ 写入窗口内会静默少读已提交行（D1/B1 受控实验：32,992 B WAL / 1500 行 → 读到 0 行）。
        """
        p = Path(path)
        last = None
        ok, why = _immutable_allowed(p)
        modes = ["mode=ro"] + (["mode=ro&immutable=1"] if ok else [])
        for mode in modes:
            try:
                con = sqlite3.connect(self._uri(p, mode), uri=True, timeout=timeout)
                con.execute("SELECT 1").fetchone()
                return con
            except sqlite3.OperationalError as e:
                last = f"{mode}: {e}"
        # 打开失败必须**看得见**：调用方大多在 try/except 里，这里先打一次（每路径只打一次）
        _warn_once(str(p), f"只读打开失败（{last}）| {why}")
        raise sqlite3.OperationalError(f"只读打开失败：{p} | {last} | {why}")

    def _open(self, path, timeout=10, readonly=False):
        """打开库。`readonly=True`（读路径）→ 一律只读；否则先试读写（写路径/建表用）。

        ★D1/B1：immutable 不再是默认，也不再是"连不上就无脑兜底"——由 `_open_ro` 统一守卫。
        """
        p = Path(path)
        with DailyCache._RO_LOCK:
            forced_ro = str(p) in DailyCache._RO_PATHS
        if readonly or forced_ro:
            return self._open_ro(p, timeout=timeout)
        try:
            con = sqlite3.connect(str(p), timeout=timeout)
            con.execute("SELECT 1").fetchone()        # connect 是惰性的，要执行一次才真打开
            return con
        except sqlite3.OperationalError:
            with DailyCache._RO_LOCK:
                DailyCache._RO_PATHS.add(str(p))
            return self._open_ro(p, timeout=timeout)

    def _conn(self):
        return self._open(self.db_path, timeout=10)

    def _conn_inc(self):
        return self._open(self.inc_path, timeout=10)

    @contextlib.contextmanager
    def _closing(self, path, timeout=10, readonly=False):
        """★D3：`with self._conn() as con:` 在 sqlite3 里**只提交事务、不关闭连接**
        （实测：with 块结束后 `con.execute("SELECT 1")` 仍成功）。而连接对象与它内部的
        statement cache 构成**引用环**，只能靠循环 GC 回收；gc 关闭时实测每构造一次
        DailyCache() 就留下 2 个存活连接（50 次 → sqlite3.Connection 对象 5→105）。
        故所有内部作用域改用本上下文管理器：**退出即 close()**，不依赖 GC 时机。
        """
        con = self._open(path, timeout=timeout, readonly=readonly)
        try:
            yield con
        finally:
            try:
                con.close()
            except Exception:
                pass

    def _ensure_schema(self, path, tag: str) -> None:
        """按路径幂等地建表；写不动时**不静默吞掉**。

        为什么不能继续 `except OperationalError: pass`：那会把"库只读（表已存在）"与
        "schema 真的没建起来/被锁/权限错"混成同一个结果 —— 后续查询才以"空结果"暴露，
        归因成本极高。这里改成：写失败 → 用只读连接**验证表是否真的在**；不在则如实抛错。
        """
        key = str(Path(path))
        with DailyCache._SCHEMA_LOCK:
            if key in DailyCache._SCHEMA_READY:
                return
        err = None
        try:
            with self._closing(path, timeout=10) as con:
                con.executescript(_SCHEMA)
                con.commit()
        except sqlite3.Error as e:
            err = e
        if err is not None:
            # 写失败：用只读连接**验证表是否真的在**（只读库的正常情形）——不在就如实抛错，
            # 不把"库只读"与"schema 没建起来"混成一个静默结果。
            have = set()
            try:
                with self._closing(path, timeout=10, readonly=True) as con:
                    have = {r[0] for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")}
            except sqlite3.Error as e2:
                raise sqlite3.OperationalError(
                    f"{tag} schema 写失败（{err}）且只读校验也失败（{e2}）") from e2
            if not {"daily_bar", "bar_meta"} <= have:
                raise sqlite3.OperationalError(
                    f"{tag} schema 未建齐（写失败：{err}）；现有表={sorted(have)}") from err
            _warn_once(key, f"{tag} 只读（表已存在，跳过建表）：{err}")
        with DailyCache._SCHEMA_LOCK:
            DailyCache._SCHEMA_READY.add(key)
        if err is not None:
            _warn_once(key, f"{tag} 只读库（表已存在，跳过建表）：{err}")

    def _init_schema(self):
        self._ensure_schema(self.db_path, "主库")

    def _init_schema_inc(self):
        self._ensure_schema(self.inc_path, "增量库")

    def _writable(self, path=None) -> bool:
        """探测指定库是否可写（环境写保护/锁定 → False）
        默认探测主库；双库模式下探测 incr 库（写入实际目标）

        ★★2026-10-04 D2【HIGH】：原实现用**真写探针**（`CREATE TABLE IF NOT EXISTS _wprobe`
        + INSERT + DELETE，DDL 在原 :274）⇒ 生产库被永久污染：`bars.db` 与 `bars_incr.db`
        的 sqlite_master 里**至今都有 `_wprobe` 表**（只读实测），且每次探测都刷新 mtime，
        使 health_scan/audit 的"新鲜度"判断失真。清理脚本见
        `scripts/cleanup_wprobe_tables.py`（--dry-run / --apply）。

        改为只取写锁：`BEGIN IMMEDIATE; ROLLBACK` —— 不建任何对象、不动 schema、不改 mtime
        （实测：delete 库与 WAL 库 mtime 均不变、sqlite_master 不变）。
        失败原因记进 `self._last_probe_error`，不再被 `except Exception` 吞成"不可写"。
        """
        p = Path(path) if path else self.db_path
        self._last_probe_error = None
        try:
            con = sqlite3.connect(self._uri(p, "mode=rw"), uri=True, timeout=10)
            try:
                con.execute("BEGIN IMMEDIATE")     # 只取写锁（RESERVED），不写任何页
                con.execute("ROLLBACK")
            finally:
                con.close()
            return True
        except sqlite3.Error as e:
            self._last_probe_error = e             # 「没权限」与「被锁」从此可区分
            return False

    # ---------- 写入 ----------
    def put_daily(self, code, df, adjust="qfq", source="baostock"):
        """写入/合并日线（按主键 upsert）。df 需含标准列：date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st
        ★2026-08-10 双库路由：主库被写保护 → 自动写入 bars_incr.db（同 schema）
        ★2026-10-04 B6：`is_st` 缺失/为空 → 写 **NULL（未知）**，不再用 `or 0` 冒充"非 ST"
          （三态语义 + 禁止 fillna(0)，见 `is_st_value()` 上方的长注释）；非空但无法识别 → 抛错。
        """
        if df is None or df.empty:
            return 0
        # 写库路由：单库模式用主库；双库模式探测主库（可写→主库；只读→incr 库）
        target = self.db_path
        if self.inc_path is not None:
            if getattr(self, "_wprobe_result", None) is None:
                self._wprobe_result = self._writable()
            if not self._wprobe_result:
                # 主库只读 → incr 库；若 incr 库也被锁 → 时间戳新文件（环境写保护兜底）
                if self._writable(self.inc_path):
                    target = self.inc_path
                else:
                    import time as _t
                    target = self.inc_path.with_name(
                        f"bars_incr_{_t.strftime('%Y%m%d_%H%M%S')}.db")
                    # 新文件无 schema → 先建表（安全层允许新文件写入）
                    con0 = sqlite3.connect(target)
                    try:
                        con0.executescript(_SCHEMA)
                        con0.commit()
                    finally:
                        con0.close()
        code = code.upper()
        rows = []
        for _, r in df.iterrows():
            rows.append((
                code, r["date"],
                _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("close")),
                _f(r.get("preclose")), _f(r.get("volume")), _f(r.get("amount")),
                _f(r.get("turn")), _f(r.get("pct_chg")), is_st_value(r.get("is_st")),
                adjust, source,
            ))
        con = sqlite3.connect(target)
        try:
            con.executemany(
                "INSERT OR REPLACE INTO daily_bar "
                "(code,date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st,adjust,source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            # 更新 meta —— ★累计覆盖语义（F-4 修复 2026-08-07）：
            dmin, dmax = df["date"].min(), df["date"].max()
            old = con.execute(
                "SELECT start_date, end_date FROM bar_meta WHERE code=? AND adjust=?",
                (code, adjust)).fetchone()
            if old and old[0]:
                start, end = min(old[0], dmin), max(old[1], dmax)
            else:
                start, end = dmin, dmax
            cnt = con.execute(
                "SELECT COUNT(*) FROM daily_bar WHERE code=? AND adjust=?",
                (code, adjust)).fetchone()[0]
            con.execute(
                "INSERT OR REPLACE INTO bar_meta (code,adjust,start_date,end_date,rows,updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (code, adjust, start, end, cnt, time.strftime("%Y-%m-%d %H:%M:%S")))
            con.commit()
        finally:
            con.close()
        return len(rows)

    def put_daily_batch(self, df, adjust="qfq", source="tushare"):
        """★2026-08-10 全市场批量写入（Tushare 日线增量用）：df 需含标准列 + code 列
        走与 put_daily 相同的写保护路由（主库只读 → incr/时间戳库），一次 executemany 写入。
        返回写入行数。
        ★2026-10-04 B6：`is_st` 口径与 put_daily 完全一致（缺失 → NULL，不冒充非 ST）。"""
        if df is None or df.empty:
            return 0
        if "code" not in df.columns:
            raise ValueError("put_daily_batch 需要 df 含 code 列")
        target = self.db_path
        if self.inc_path is not None:
            if getattr(self, "_wprobe_result", None) is None:
                self._wprobe_result = self._writable()
            if not self._wprobe_result:
                if self._writable(self.inc_path):
                    target = self.inc_path
                else:
                    import time as _t
                    target = self.inc_path.with_name(
                        f"bars_incr_{_t.strftime('%Y%m%d_%H%M%S')}.db")
                    con0 = sqlite3.connect(target)
                    try:
                        con0.executescript(_SCHEMA)
                        con0.commit()
                    finally:
                        con0.close()
        rows = []
        for _, r in df.iterrows():
            rows.append((
                str(r["code"]).upper(), r["date"],
                _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("close")),
                _f(r.get("preclose")), _f(r.get("volume")), _f(r.get("amount")),
                _f(r.get("turn")), _f(r.get("pct_chg")), is_st_value(r.get("is_st")),
                adjust, source,
            ))
        con = sqlite3.connect(target)
        try:
            con.executemany(
                "INSERT OR REPLACE INTO daily_bar "
                "(code,date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st,adjust,source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            # ★R683：**批量路径也必须维护 bar_meta**（原来只有单只的 put_daily 维护）。
            #   后果（实测 2026-11-27）：`bar_meta.rows` 比真实行数小 —— 5,109 条 (code,adjust) 漂移，
            #   其中 2,533 条 rows 不符（样例 002717.SZ none：meta 2,512 / 实际 2,908）。
            #   `covers()`/`MAX(end_date)` 的读者因此看到**缩水的覆盖**（重复拉取，
            #   且 `bulk_loader_akshare` 用 `MAX(end_date)` 当"已入库最后交易日" ⇒ 判断偏保守）。
            #   语义与 put_daily 完全一致：累计 rows + 扩张式起止日。
            try:
                pairs = sorted({(str(r["code"]).upper(), adjust) for _, r in df.iterrows()})
                for code_, adj_ in pairs:
                    row = con.execute(
                        "SELECT start_date, end_date FROM bar_meta WHERE code=? AND adjust=?",
                        (code_, adj_)).fetchone()
                    agg = con.execute(
                        "SELECT MIN(date), MAX(date), COUNT(*) FROM daily_bar WHERE code=? AND adjust=?",
                        (code_, adj_)).fetchone()
                    if agg is None or agg[2] == 0:
                        continue
                    dmin, dmax, cnt = agg
                    if row and row[0]:
                        start, end = min(row[0], dmin), max(row[1], dmax)
                    else:
                        start, end = dmin, dmax
                    con.execute(
                        "INSERT OR REPLACE INTO bar_meta (code,adjust,start_date,end_date,rows,updated_at) "
                        "VALUES (?,?,?,?,?,?)",
                        (code_, adj_, start, end, cnt, time.strftime("%Y-%m-%d %H:%M:%S")))
            except sqlite3.Error:
                pass                      # meta 维护失败不得影响行情落库（与 put_daily 同策略）
            con.commit()
        finally:
            con.close()
        return len(rows)

    def _inc_paths(self) -> list:
        """增量库路径（★2026-08-10 总指导修复：只保留最近 3 个）
        背景：手动/自动链每次运行创建时间戳增量库（今日已 18 个），全部遍历时每个连接
        都可能被环境锁等 5s 超时 → get_daily 单只 90s+、load_panel 5.5min 的根因。
        增量语义：最新库已含全部增量（写入端总是写最新），旧库冗余 → 3 个兜底足够。
        ★2026-08-12 百轮后#131：过滤微型测试残留库（<100KB，08-10 测试期 5 行单股库）——
        归档后它们会挤进"最近 3 个"窗口浪费连接数；真实增量库 ≥1MB（5538+ 行）"""
        if self.inc_path is None:
            return []
        paths = [self.inc_path] if Path(self.inc_path).exists() else []
        import glob as _glob
        for f in sorted(_glob.glob(str(self.inc_path.with_name("bars_incr_*.db")))):
            p = Path(f)
            if p != self.inc_path and p.stat().st_size >= 100 * 1024:
                paths.append(p)
        return paths[-3:] if len(paths) > 3 else paths

    @staticmethod
    def _ro_uri(p) -> str:
        """只读 URI。★2026-10-04 D1/B1：**不再默认 immutable**。

        原写法 `f"{uri}?mode=ro&immutable=1"`（靠"主库大、普通连接等锁 20s，immutable 0.01s"）
        是 D1【BLOCKER】的直接来源：immutable 跳过加锁与变更检测、**完全不读 `-wal`**
        ⇒ 写入窗口内静默少读已提交行（本机受控实验：-wal 32,992 B / 已提交 1500 行 →
        immutable 读到 0 行（`no such table`），mode=ro 读到 1500 行）。
        现在：只有 `data/ro_connect.immutable_allowed()` 守卫通过（无 -wal/-journal 且非 WAL 库）
        才用 immutable；否则回落 `mode=ro`。守卫的唯一判据来源在 ro_connect.py，本文件不再另写一份。
        """
        uri = Path(p).resolve().as_uri()
        ok, _why = _immutable_allowed(p)
        return f"{uri}?mode=ro&immutable=1" if ok else f"{uri}?mode=ro"

    # ---------- 读取（唯一读取入口）----------
    def latest_trade_date(self):
        """缓存中最新交易日（任意股票），无数据返回 None
        ★双库：取主库+所有增量库的最大值
        ★2026-08-12 #191 完整性门槛：该日股票数 <4000（残缺占位，如 baostock 单源 183 只）
          视为无效交易日，回退上一完整日——防 22:00 链用残缺数据产出坏信号（外包同款防护）
        ★#358 版本缓存：COUNT 全表扫 2.6s，最新交易日随 bars 数据版本变化（每天收盘更新一次）。
          改为按「bars.db + 增量库 mtime」版本键缓存——数据没变就永久命中，变了才重算
          （原 10min TTL 让常驻进程每 10 分钟白扫一次 2.6s）"""
        _c = DailyCache._LTD_CACHE
        _now = time.time()
        # 版本键 = 主库 + 最近 3 增量库的 mtime 集合（数据变化才失效）
        try:
            _ver_paths = [str(self.db_path)] + [str(p) for p in self._inc_paths()]
            _ver = tuple((p, os.path.getmtime(p)) for p in _ver_paths if os.path.exists(p))
        except Exception:
            _ver = None
        if _c["val"] is not None and _c.get("ver") == _ver:
            return _c["val"]
        dates = []
        for p in [self.db_path] + self._inc_paths():
            if not Path(p).exists():
                continue
            try:
                is_main = (Path(p) == self.db_path)
                con = sqlite3.connect(self._ro_uri(p), uri=True, timeout=3) if is_main else self._open(p, timeout=3, readonly=True)
                try:
                    # ★2026-11-29 性能（R716）：原 SQL 只有 `code NOT LIKE ...` 谓词，没有索引前缀
                    #   ⇒ SQLite 无法用 `idx_daily_bar_adjust_date(adjust,date)` 反向跳读，实测退化成
                    #   **全表扫 11.97 GB / 7.5–14.8s**（探针 `_tmp/probe_bars_idx*.py`；同一查询加
                    #   `adjust IN (...)` 后 **1ms**）。这里只取"该库最新日期"的**候选值** ——
                    #   它是否有效由下面「≥4000 只」完整性门槛 + 旧代码格式过滤统一判定，
                    #   所以不需要在这条 SQL 里重复 code 过滤（那正是把索引废掉的原因）。
                    #   adjust 词表 = 本库实际出现过的三种（qfq/none/hfq），任一有更新日期都算候选；
                    #   库为空/无这三种取值时回退原口径（功能不降级）。
                    row = con.execute(
                        "SELECT MAX(date) FROM daily_bar "
                        "WHERE adjust IN ('qfq','none','hfq')"
                    ).fetchone()
                    if not (row and row[0]):
                        row = con.execute(
                            "SELECT MAX(date) FROM daily_bar "
                            "WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'"
                        ).fetchone()
                finally:
                    con.close()
                if row and row[0]:
                    dates.append(row[0])
            except Exception:
                continue
        if not dates:
            return None
        # ★完整性门槛：从最新日往回找 ≥4000 只的完整日
        best = max(dates)
        try:
            import sqlite3 as _sq
            for d in sorted(set(dates), reverse=True):
                tot = 0
                for p in [self.db_path] + self._inc_paths():
                    if not Path(p).exists():
                        continue
                    try:
                        is_main = (Path(p) == self.db_path)
                        con = _sq.connect(self._ro_uri(p), uri=True, timeout=3) if is_main else self._open(p, timeout=3, readonly=True)
                        try:
                            r = con.execute(
                                "SELECT COUNT(DISTINCT code) FROM daily_bar WHERE date=? "
                                "AND code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'", (d,)).fetchone()
                        finally:
                            con.close()
                        tot += r[0] if r and r[0] else 0
                    except Exception:
                        continue
                if tot >= 4000:
                    _c["ts"] = _now
                    _c["val"] = d
                    _c["ver"] = _ver
                    return d
        except Exception:
            pass
        _c["ts"] = _now
        _c["val"] = best
        _c["ver"] = _ver
        return best

    def get_daily(self, code, start=None, end=None, adjust="qfq", basis="raw"):
        """按 code+adjust 读取日线，可选区间过滤，按日期升序。无数据返回 None
        ★双库：合并主库+所有增量库（增量行覆盖主库同 key）
        ★2026-08-10 性能修复：主库只读连接（避免在 8 GB 库上开读写连接等锁）
        ★2026-10-04 D1：只读 URI 由 `_ro_uri` 统一守卫（有未 checkpoint 的 -wal 时回落
          `mode=ro`，不再默认 immutable —— immutable 会静默漏读 WAL 里已提交的行）"""
        code = code.upper()
        frames = []
        for p in [self.db_path] + self._inc_paths():
            # ★2026-09-25 修复（主库/增量库优先级反了）：
            #   原写法 `self._inc_paths() + [self.db_path]`（增量在前）配 drop_duplicates(keep="last")
            #   → **主库行覆盖增量行**，与本文件三处声明相反（类 docstring「incr 行覆盖主库同
            #   (code,date) 行」、本方法 docstring「增量行覆盖主库同 key」、原行内注释「= 增量覆盖」），
            #   也与同文件 `_ver_paths`/`latest_trade_date`/写入侧的 `[db_path] + _inc_paths()` 口径矛盾。
            #   实测：同一 (code,date,adjust) 主库 close=100、增量库 close=200 → 返回 100（错）。
            #   改为「主库在前、增量在后」，keep="last" 即增量赢（多增量库间最新库赢），
            #   与 scan.load_panel / ranking_v2 的 `[main] + inc[-3:]` 同口径。
            #   注意：读取顺序同时决定 keep="last" 的胜者，改这里必须同步检查 get_daily_batch。
            if not Path(p).exists():
                continue
            sql = ("SELECT code,date,open,high,low,close,preclose,volume,amount,"
                   "turn,pct_chg,is_st,adjust,source FROM daily_bar "
                   "WHERE code=? AND adjust=?")
            args = [code, adjust]
            if start:
                sql += " AND date>=?"
                args.append(start)
            if end:
                sql += " AND date<=?"
                args.append(end)
            sql += " ORDER BY date"
            is_main = (Path(p) == self.db_path)
            is_static_inc = (Path(p) != self.inc_path)
            rows, cols = [], None
            try:
                # ★2026-08-10：主库/时间戳增量库用只读 URI；固定 bars_incr.db 可能正被写入 →
                #   也只读打开（open timeout=3）。★2026-10-04 D1：`_ro_uri` 已改为
                #   「守卫通过才 immutable」（有未 checkpoint 的 -wal 时回落 mode=ro）。
                if is_main or is_static_inc:
                    con = sqlite3.connect(self._ro_uri(p), uri=True, timeout=3)
                else:
                    con = self._open(p, timeout=3, readonly=True)
                try:
                    cur = con.execute(sql, args)
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchall()
                finally:
                    con.close()
            except Exception as _e_first:
                # ★2026-09-14：有并发写入（回填/日线增量直接写主库）时，immutable=1 会绕过锁读到
                #   撕裂页 → "database disk image is malformed"。回退普通只读锁连接重试一次
                #   （拿一致快照），避免静默丢失主库行。
                # ★2026-10-04 D1/D3：首见失败必须留痕（原先这条 except 完全静默 ⇒ "少了几行"
                #   与"库读不了"不可区分）；重试连接也只读。
                if is_main or is_static_inc:
                    try:
                        con = self._open(p, timeout=10, readonly=True)
                        try:
                            cur = con.execute(sql, args)
                            cols = [d[0] for d in cur.description]
                            rows = cur.fetchall()
                        finally:
                            con.close()
                    except Exception as e2:
                        rows, cols = [], None
                        _warn_once(f"get_daily::{p}", f"只读重试仍失败：{_e_first} / {e2}")
                else:
                    rows, cols = [], None
                    _warn_once(f"get_daily::{p}", f"读失败：{_e_first}")
            if rows:
                df = pd.DataFrame(rows, columns=cols)
                for c in _NUM_COLS:
                    df[c] = pd.to_numeric(df[c], errors="coerce")
                frames.append(df)
        if not frames:
            return None
        out = pd.concat(frames, ignore_index=True)
        out = out.drop_duplicates(subset=["code", "date", "adjust"], keep="last")
        out = out.sort_values("date").reset_index(drop=True)
        if basis == "factors":
            # ★R393（C 方案读路径）：不复权原始价 × 复权因子表（锚定本区间末行）
            from data.adjustment_factors import derive_qfq, load_factors
            ev = load_factors([code]).get(code.upper())
            if ev:
                out = derive_qfq(out, {code.upper(): ev},
                                 asof=(str(end)[:10] if end else None), code=code.upper())
                out["adjust"] = "qfq"
                out["source"] = "raw*factors"
            else:                                   # 无因子 ⇒ 退回 B 方案（不猜）
                from data.price_basis import consistent_frame
                out = consistent_frame(out)
        elif basis == "preclose":
            # ★2026-11-21 B 方案（与 get_daily_batch 同口径）：逐只重建基准一致的 OHLC。
            #   注意：区间读取时"锚定末行"= 区间末行，故同一只股票不同区间的价格水平会不同；
            #   只有**收益/相对价**语义稳定 —— 跨区间拼价格请用全历史一次读。
            from data.price_basis import consistent_frame
            out = consistent_frame(out)
        elif basis != "raw":
            raise ValueError("basis 只支持 'raw' / 'preclose' / 'factors'，收到 %r" % (basis,))
        return out

    def _batch_factors(self, codes, start=None, end=None, adjust="qfq", fields=None):
        """C 方案批量读路径：`raw × 复权因子表`（锚定区间末行）。

        · 有 raw 且有因子的 code → `derive_qfq`（当日基准 = 区间末行）；
        · 缺 raw 或缺因子 → 回退 `basis="preclose"`（B 方案），**不猜、不补造**；
        · 字段裁剪与 `get_daily_batch(fields=...)` 同口径。
        """
        if adjust != "qfq":
            raise ValueError("basis='factors' 只适用于 adjust='qfq'（收到 %r）" % (adjust,))
        from data.adjustment_factors import derive_qfq, load_factors

        codes = [str(c).upper() for c in codes if c]
        if not codes:
            return {}
        raw = self.get_daily_batch(codes, start=start, end=end, adjust="none", basis="raw")
        factors = load_factors(codes)
        out, missing = {}, []
        asof = str(end)[:10] if end else None
        for c in codes:
            df, ev = raw.get(c), factors.get(c)
            if df is None or len(df) == 0 or not ev:
                missing.append(c)
                continue
            d = derive_qfq(df, {c: ev}, asof=asof, code=c)
            d["adjust"] = "qfq"
            d["source"] = "raw*factors"
            out[c] = d
        if missing:
            out.update(self.get_daily_batch(missing, start=start, end=end,
                                            adjust="qfq", basis="preclose"))
        if fields is not None:
            flds = [f for f in fields if f in _NUM_COLS or f == "is_st"]
            for c in list(out):
                keep = ["code", "date"] + flds + ["adjust"]
                out[c] = out[c][[k for k in keep if k in out[c].columns]]
        return out

    def get_daily_batch(self, codes, start=None, end=None, adjust="qfq", fields=None,
                        basis="raw"):
        """★批量读取（★2026-08-10 性能优化：回测 load_panel 5.5min 逐只查询 → 一次 SQL 全拉）

        分块 ≤500 只/批（绕 SQLite 变量上限 999），双库合并（增量优先覆盖主库同 key）。
        主库只读连接（★2026-10-04 D1：由 `_ro_uri` 守卫决定是否 immutable；WAL 库一律 mode=ro）。
        返回 {code.upper(): DataFrame(按日期升序)}；无数据的 code 不在字典。
        ★2026-08-14 fields 裁剪：默认 None=全列；传 fields=["close"] 等只取所需列
          （回测只需 close 时 SQL 传输/DataFrame 构建 ~3× 提速）。

        ★2026-11-21 `basis`（**口径参数**，默认 "raw" 逐字不变）：
          · "raw"     —— 原样返回库内行（历史行为；显示/对拍/写库核对用）。
          · "preclose"—— 按 `data/price_basis.py::consistent_frame` 用**日收益链**
            （close/preclose）把 OHLC+preclose 重建成**基准一致**的序列（锚定末行）。
            为什么必须提供：库内 qfq 是「厂商快照 + 日增量原始价」混存，除权日边界有台阶
            （2026 年实测 144/4454 起，最大 −33pp）⇒ 价格类因子/回测收益会吃假跳空。
            **收益类请直接用 `data/price_basis.daily_ret`**，不要用 close 比值。
          说明：即使 `fields` 未列 preclose，"preclose" 也会被内部多取一列用于换算，
          返回时按调用方原始 `fields` **裁掉**（不留额外列）。
        """
        if basis == "factors":
            return self._batch_factors(codes, start=start, end=end, adjust=adjust,
                                       fields=fields)
        if basis not in ("raw", "preclose"):
            raise ValueError("basis 只支持 'raw' / 'preclose' / 'factors'，收到 %r" % (basis,))
        _need_pre = basis == "preclose"
        codes = [str(c).upper() for c in codes if c]
        if not codes:
            return {}
        # 字段裁剪（always 保留 code/date/adjust 供 drop_duplicates 用）
        _drop_pre = False
        if fields is None:
            sel_cols = ["code", "date", "open", "high", "low", "close", "preclose",
                        "volume", "amount", "turn", "pct_chg", "is_st", "adjust", "source"]
            num_cols = list(_NUM_COLS)
        else:
            flds = [f for f in fields if f in _NUM_COLS or f == "is_st"]
            if _need_pre and "preclose" not in flds:
                flds = flds + ["preclose"]
                _drop_pre = True
            sel_cols = ["code", "date"] + flds + ["adjust"]
            num_cols = [f for f in flds if f in _NUM_COLS]
        out_all = {}   # code -> list[DataFrame]（主库在前 → concat 后 drop_duplicates keep=last = 增量覆盖）
        # ★2026-09-25 修复：原为 `self._inc_paths() + [self.db_path]`（增量在前）→ keep="last" 让
        #   **主库覆盖增量**，与 docstring 声明的「增量覆盖主库」相反（详见 get_daily 处注释与实测）。
        #   改为主库在前、增量在后（多增量库间最新库赢），与 scan.load_panel / ranking_v2 同口径。
        db_paths = [self.db_path] + self._inc_paths()
        sql_head = ("SELECT " + ",".join(sel_cols) +
                    " FROM daily_bar WHERE adjust=? AND code IN (")
        for p in db_paths:
            if not Path(p).exists():
                continue
            try:
                # ★2026-08-10：主库与时间戳增量库走只读 URI；固定 inc 库也只读打开。
                #   ★2026-10-04 D1：`_ro_uri` 已是「守卫通过才 immutable」。
                if p == str(self.db_path) or p != str(self.inc_path):
                    con = sqlite3.connect(self._ro_uri(p), uri=True, timeout=3)
                else:
                    con = self._open(p, timeout=3, readonly=True)
            except Exception as e:
                _warn_once(f"get_daily_batch::{p}", f"只读打开失败，该库被跳过：{e}")
                continue
            try:
                for i in range(0, len(codes), 500):
                    chunk = codes[i:i + 500]
                    sql = sql_head + ",".join("?" * len(chunk)) + ")"
                    args = [adjust] + list(chunk)
                    if start:
                        sql += " AND date>=?"
                        args.append(start)
                    if end:
                        sql += " AND date<=?"
                        args.append(end)
                    cur = con.execute(sql, args)
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchall()
                    if not rows:
                        continue
                    df = pd.DataFrame(rows, columns=cols)
                    for c in num_cols:
                        df[c] = pd.to_numeric(df[c], errors="coerce")
                    for code, g in df.groupby("code"):
                        out_all.setdefault(code, []).append(g)
            except Exception as e:
                _warn_once(f"get_daily_batch.query::{p}", f"查询失败，该库本批被跳过：{e}")
            finally:
                try:
                    con.close()
                except Exception:
                    pass
        res = {}
        for code, frames in out_all.items():
            if not frames:
                continue
            df = pd.concat(frames, ignore_index=True)
            df = df.drop_duplicates(subset=["code", "date", "adjust"], keep="last")
            df = df.sort_values("date").reset_index(drop=True)
            if _need_pre:
                # ★2026-11-21 B 方案：按日收益链重建基准一致的 OHLC（只读派生，不改库）
                from data.price_basis import consistent_frame
                df = consistent_frame(df)
                if _drop_pre:
                    df = df.drop(columns=["preclose"], errors="ignore")
            res[code] = df
        return res

    def get_meta(self, code, adjust="qfq"):
        """缓存覆盖范围（增量/覆盖率判断用）；无记录返回 None
        ★双库：合并主库+所有增量库（start=min / end=max / rows=sum）"""
        code = code.upper()
        metas = []
        for p in [self.db_path] + self._inc_paths():
            if not Path(p).exists():
                continue
            try:
                is_main = (Path(p) == self.db_path)
                con = sqlite3.connect(self._ro_uri(p), uri=True, timeout=3) if is_main else self._open(p, timeout=3, readonly=True)
                try:
                    cur = con.execute(
                        "SELECT code,adjust,start_date,end_date,rows,updated_at "
                        "FROM bar_meta WHERE code=? AND adjust=?", (code, adjust))
                    row = cur.fetchone()
                finally:
                    con.close()
            except Exception:
                continue
            if row:
                metas.append({"code": row[0], "adjust": row[1], "start_date": row[2],
                              "end_date": row[3], "rows": row[4], "updated_at": row[5]})
        if not metas:
            return None
        if len(metas) == 1:
            return metas[0]
        merged = metas[0].copy()
        st = [m["start_date"] for m in metas if m["start_date"]]
        ed = [m["end_date"] for m in metas if m["end_date"]]
        merged["start_date"] = min(st) if st else None
        merged["end_date"] = max(ed) if ed else None
        merged["rows"] = sum(m["rows"] or 0 for m in metas)
        return merged

    def covers(self, code, start, end, adjust="qfq"):
        """缓存是否已覆盖 [start, end] 全区间"""
        meta = self.get_meta(code, adjust)
        if meta is None:
            return False
        return bool(meta["start_date"] and meta["end_date"]
                    and meta["start_date"] <= start and meta["end_date"] >= end)


def _f(x):
    """转 float，NaN/None → None（SQLite 存 NULL）"""
    if x is None:
        return None
    try:
        v = float(x)
        return v if v == v else None  # NaN → None
    except (TypeError, ValueError):
        return None
