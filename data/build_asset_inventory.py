"""data/build_asset_inventory.py — 数据资产清单增强版（★2026-09-18）

回答三个问题（用户需求：「资产清单 · 源 / 冗余组 / 核心资产」）：

  1. **源**     —— 每个资产来自哪条上游通道（腾讯/东财/baostock/mootdx/新浪/申万/
                  quant_data迁移/本地派生/自建/合成），由 `config/data_provenance.yaml` 登记。
  2. **冗余组** —— 同域多库/多载体/多备份的**可替换性**分组（rg_*），并给出该组内
                  哪一个是权威、哪些是派生/备份/垃圾。分组规则见下方 RG_RULES。
  3. **核心资产** —— tier=core：决策链/因子引擎/回测**直接消费**、缺了系统跑不动。

与旧实现（`data/build_unified_db.py::build_inventory`）的差别
------------------------------------------------------------
| 维度 | 旧 | 新 |
|---|---|---|
| 扫描范围 | 只扫 `data/cache/*` **顶层**（67 文件 / 14.3GB）| 全 `data/**`（23k 文件 / 46GB）：cache(含子目录)+lake+minute+factorpool+其余 |
| 源 | 无 | 从 `config/data_provenance.yaml` 注入，未登记显式标 `unknown` |
| 冗余组 | 仅按文件名前缀（`_2026` 切割）| 按**角色/可替换性**分组，含"权威/派生/备份/垃圾"判定 |
| 核心资产 | 无 | tier 四级：core / support / derived / archive(+junk) |
| 血缘 | 全仓扫 `.db` 字符串 | 排除迁移留档与测试脚本（避免污染，见 lineage_scope）|

写入：`data/cache/unified.db::asset_inventory`（在原 5 列基础上**追加** 7 列，
旧消费方 `deck/live_api.py` 按列名映射，追加列向后兼容）。

用法：
    python data/build_asset_inventory.py              # 重建清单（含血缘修正）
    python data/build_asset_inventory.py --no-lineage # 只重建清单
    python data/build_asset_inventory.py --report     # 同时输出 Markdown 报告
"""
from __future__ import annotations

import argparse
import ast
import glob
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
from data.ro_connect import connect_ro as _connect_ro   # noqa: E402  ★R24：只读连接统一入口（WAL 安全）

DATA = BASE / "data"
CACHE = CACHE_DIR   # ★2026-09-17 路径锚定：原为 DATA/"cache"（不走 LWQUANT_CACHE_DIR 覆盖）
UNIFIED = CACHE / "unified.db"
REPORT = BASE / "report"
PROV = BASE / "config" / "data_provenance.yaml"

COLS = ["ts", "scope", "name", "kind", "size", "rows", "max_date",
        "source", "tier", "redundancy_group", "updater", "freq", "detail"]

# ─────────────────────────────────────────────────────────────
# 冗余组规则：组名 → (权威成员, 成员判定函数, 说明)
#   权威成员 = 该组应当保留/优先消费的那个；其余为派生/备份/垃圾。
#   规则基于本仓库实测事实（迁移报告 / 数据说明 / 需求清单），非按文件名猜测。
# ─────────────────────────────────────────────────────────────
RG_RULES = [
    # (组名, 权威, 成员匹配, 说明)
    ("rg_finance_multisource", "finance_ts.db",
     ["finance.db", "finance_ts.db", "finance_ext.db", "finance_quality.db"],
     "财务同域四库：finance_ts(Tushare PIT,元,累计) 为基本面因子首选；"
     "finance(baostock,亿元)、finance_ext(迁移,单季)、finance_quality(质量指标/排雷) 口径不同，"
     "**不可直接互替**，但同属一个业务域，改动需同步评估"),

    ("rg_margin_granularity", "rzrq_stock.db",
     ["rzrq_stock.db", "rzrq_full.db"],
     "两融两级粒度：rzrq_stock 逐票（494万行，可聚合出市场级）；"
     "rzrq_full 市场级（沪深北）。**单向可推导**：stock→full 可重算，反之不可"),

    ("rg_minute_carriers", "data/minute/backfill",
     ["minute.db", "data/minute/backfill", "data/minute/download"],
     "分钟同数据三载体：backfill 逐日 parquet（全市场，权威）；"
     "minute.db 为 SQLite 滚动缓存（子集）；download/*_zip 为供应商历史包（窄样本 263~300 只）。"
     "**三者的 1m/5m 语义相同**，读取优先 backfill"),

    ("rg_valuation_dual", "valuation.db",
     ["valuation.db", "data/lake/derived/valuation"],
     "估值双源：valuation.db(baostock) 与 lake(quant_data) **口径不同**"
     "（实测 close/pb 一致，但 pe_ttm 差 174%、ps_ttm 差 258%）。"
     "权威=valuation.db（引擎在读）；lake 版仅供对照，**禁止合并成一条序列**"),

    # ★2026-10-04 新增（审计 LOW-12 / 任务 C7）：两个库的 factor_agg/factor_pitch 是
    #   **逐行一致的冗余双写**（实测各 8 / 131 行），但此前不存在任何冗余组 ⇒ 盘点上显示为空。
    #   ★与 config/data_provenance.yaml 里同名的 `redundancy_group: rg_factor_perf` 成对存在：
    #     那边是"数据字典声明"，这里是"盘点器规则"。**两处都要有**（见 rg_of 的说明）。
    ("rg_factor_perf", "factor_pitch_perf.db",
     ["factor_pitch_perf.db", "unified.db"],
     "因子归因业绩双写：**权威 = factor_pitch_perf.db**（data/publish_factorpool.py 直写）；"
     "unified.db 里的 factor_pitch/factor_agg 是 data/build_unified_db.py:265-268 迁移的**副本**"
     "（实测逐行一致）。deck 层（live_db_view / live_factor_ranking）读副本，结果与权威等价；"
     "**改动任一侧都要同步评估另一侧**"),

    ("rg_lake_feature_overlap", "data/lake/factors/l1",
     ["data/lake/features/daily", "data/lake/features/daily_prepared",
      "data/lake/derived/technical_indicators", "data/lake/derived/market_sentiment"],
     "lake 衍生宽表**列级重叠**：derived/technical_indicators 的 ma/rsi/kdj/macd 与 "
     "features/daily 前 34 列同义（可重算）；features/daily_prepared 是 daily 的加工版。"
     "权威候选=l1（已接入引擎），其余为派生，**删了能重算但别当独立数据源**"),

    ("rg_bars_experiments", "cache/bars.db",
     ["bars.db", "data/cache_rebuild", "data/cache_scratch2"],
     "bars.db 主库 + 两次重建/实验残留（cache_rebuild / cache_scratch2 各含一份 bars.db）。"
     "残留可清理，但删除前确认无脚本再引用"),

    ("rg_factorpool_backups", "factor_pool.db",
     ["factor_pool.db.bak-20260915_215724", "factor_pool.db.bak-lake",
      "stock_basic.db.bak-p10", "unified.db.bak-inv"],
     "改造前的库备份（2026-09-17 迁移与本次盘点时留的安全垫）。确认无误后可清理"),

    ("rg_sqlite_sidecar", None,
     ["-shm", "-wal"],
     "SQLite WAL/SHM 边车文件：随主库存在、可安全重建，**不是独立资产**，"
     "列在清单里只为说明磁盘占用来源"),

    ("rg_migration_evidence", None,
     ["data/migration"],
     "迁移留档（脚本副本 + 校验日志）。价值是**可追溯**，但会污染 data_lineage 血缘，"
     "故血缘扫描已排除该目录；目录本身建议保留"),

    ("rg_demo_synthetic", None,
     ["data/demo"],
     "合成演示数据（随机游走生成），**与真实市场无关**，仅用于界面/流程演示"),
]

# 血缘扫描排除（避免把测试/留档脚本当成真实消费方）
LINEAGE_EXCLUDE_DIRS = ("/migration/", "/__pycache__/", "site-packages", "/evidence",
                        "/vendor/")
LINEAGE_EXCLUDE_FILES = ("audit_data_assets.py", "build_unified_db.py",
                         "build_factor_pitch_db.py", "build_asset_inventory.py")
# 文件名（不含扩展名）匹配这些模式才视为自测/基准脚本，不是真实消费方。
#   ★不要用裸 "test" 子串判断：`backtest_all_factors.py`、`build_factor_backtest_db.py`
#     里都含 "test"，会被误杀成"测试脚本"而丢掉真实血缘（2026-10-01 实测量出 43 个误杀）。
LINEAGE_SKIP_NAME_RE = re.compile(r"^(?:test_|.*_test$|.*selftest.*$|.*benchmark.*$)", re.I)

# 运行时自建库：首次使用时由代码创建，磁盘上暂时没有 ≠ 缺资产
RUNTIME_CREATED_DBS = {
    "pools.db": "strategy/pool_manager.py 首次使用时自建（SQLite 自动建库）",
    "execution.db": "execution/store.py 运行时自建",
    "paper.db": "execution/paper_broker.py 运行时自建账本",
}


# ─────────────────────────────────────────────────────────────
def load_prov() -> dict:
    """config/data_provenance.yaml → 扁平 {key: meta}；key 支持 'cache/bars.db' 与 'bars.db'。

    支持**通配**（用 fnmatch）：键含 `*` 时按模式匹配，例如 `cache/etf/*.csv`。
    这样同类小文件（49 个 ETF CSV）不必逐条登记。
    """
    if not PROV.exists():
        return {}
    try:
        import yaml
        raw = yaml.safe_load(PROV.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    flat = {}
    for section, items in raw.items():
        if section in ("version",) or not isinstance(items, dict):
            continue
        for name, meta in items.items():
            if not isinstance(meta, dict):
                continue
            key = f"{section}/{name}" if section not in ("cache", "other") else name
            flat[key] = meta
            flat.setdefault(name, meta)          # 允许只用 basename 命中
    return flat


def prov_of(prov: dict, *candidates) -> dict:
    """精确命中优先；未命中再按 fnmatch 通配匹配（键含 * 时）。"""
    import fnmatch
    for c in candidates:
        if c and c in prov:
            return prov[c]
    pats = [k for k in prov if "*" in k]
    for c in candidates:
        if not c:
            continue
        for k in pats:
            if fnmatch.fnmatch(c, k) or fnmatch.fnmatch(c.split("/")[-1], k.split("/")[-1]):
                return prov[k]
    return {}


def rg_of(name: str, scope: str, prov: dict = None):
    """返回 (组名, 是否权威)。

    ★2026-10-04 修两处（审计 LOW-12 / 任务 C7 实测）：
      ① **本表声明优先**：原实现**只**查 `RG_RULES`、完全不读
         `config/data_provenance.yaml` 里的 `redundancy_group` / `authoritative` 字段 ⇒
         只在 YAML 里登记会出现「声明了却不显示」（本次就是这样踩到的）。
         现在顺序为：**YAML 声明 → RG_RULES 规则**（规则仍兜住"只在代码里登记"的旧条目）。
      ② **成员匹配路径上的 `[:-1]` 缺括号**：原为
         `m.split("/")[-1] if "/" in m else m[:-1]` —— 三元表达式的 else 分支被解析成 `m[:-1]`，
         即"不含 `/` 的成员名会被**砍掉最后一个字符**"⇒ `factor_pitch_perf.db` 变成
         `factor_pitch_perf.d`，永远匹配不上。现改为 `(m[:-1] if ... else m)` 的正确写法。
    """
    base = name.split("/")[-1] if "/" in name else name
    # ① YAML 声明优先
    if prov:
        meta = prov_of(prov, f"cache/{name}", name, base)
        grp = (meta or {}).get("redundancy_group")
        if grp:
            return grp, bool((meta or {}).get("authoritative"))
    # ② 兜底：代码内的规则表
    for grp, auth, members, _ in RG_RULES:
        for m in members:
            mb = m.split("/")[-1] if "/" in m else m
            if name == m or base == mb or name.startswith(m + "/"):
                return grp, (auth is not None and (name == auth or base == auth.split("/")[-1]))
    return None, False


def db_stats(path: Path, budget_end: float) -> tuple:
    """(rows, max_date, detail)。超时/失败返回 (None, None, 原因)"""
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=8)
        tabs = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        tabs = [t for t in tabs if not t.startswith("sqlite_")]
        if not tabs:
            con.close(); return 0, None, "空库"
        total = 0
        maxd = None
        detail = []
        truncated = False
        for t in tabs[:12]:
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                total += n or 0
                cols = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")').fetchall()]
                for c in ("date", "trade_time", "period", "month", "ann_date", "end_date"):
                    if c in cols:
                        v = con.execute(f'SELECT MAX("{c}") FROM "{t}"').fetchone()[0]
                        if v and (maxd is None or str(v) > str(maxd)):
                            maxd = str(v)[:10]
                        break
                detail.append(f"{t}:{n:,}")
            except Exception:
                continue
            if time.time() > budget_end:
                # ★2026-11-28 R708：预算截断时**不能把"前几张表之和"当成整库行数**。
                #   现场：moneyflow_board.db 有 2.88 GB / 12,305,806 行，但 db_stats 在数完
                #   一张小表后被预算截断 ⇒ asset_inventory.rows=2,887，页面「库级」口径
                #   差了 4,000 倍。行数未知就返回 None（水位仍可用），绝不返回半个和。
                detail.append("…(超预算截断：行数未知)")
                truncated = True
                break
        con.close()
        return (None if truncated else total), maxd, " ".join(detail[:6])
    except Exception as e:
        return None, None, f"读取失败: {type(e).__name__}"


def scan(prov: dict, budget_s: float = 180.0) -> list:
    rows = []
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    deadline = time.time() + budget_s

    def emit(scope, name, kind, size, rows_n, maxd, detail, provsel=()):
        meta = prov_of(prov, *provsel)
        src = meta.get("source") or "unknown"
        tier = meta.get("tier") or "unknown"
        upd = meta.get("updater") or ""
        fq = meta.get("freq") or ""
        grp, is_auth = rg_of(name, scope, prov)
        if grp and not tier or tier == "unknown":
            # 未登记但命中冗余组 → 至少给出组信息
            pass
        note = meta.get("note") or ""
        d = detail or ""
        if note:
            d = (d + " | " if d else "") + note
        if grp:
            d = (d + " | " if d else "") + (f"[{grp}]" + (" 权威" if is_auth else " 同组成员"))
        rows.append((ts, scope, name, kind, size, rows_n, maxd, src, tier, grp or "", upd, fq, d))

    # ---- 1. data/cache（含子目录）----
    for f in sorted(CACHE.rglob("*")):
        if f.is_dir():
            continue
        # ★2026-12-03 R730：**rglob 之后文件可能已被写库方删掉**（SQLite 的 `*.db-journal`
        #   在事务收尾时删除是常态）⇒ 旧实现直接 `f.stat()` 抛
        #   `FileNotFoundError: ... futures.db-journal`，整步 unified.db 判失败
        #   （2026-12-03 08:41 现场）。清单是"资产快照"，瞬时消失的边车文件跳过即可，不能因此中断。
        try:
            if not f.exists():
                continue
            _st = f.stat()
        except OSError:
            continue
        _size = _st.st_size
        # 名称统一为 'cache/<相对 cache 的路径>'，如 cache/bars.db、cache/policy/epu.db
        # （旧实现在此处错误地按 'data/' 前缀截断，产出 '/bars.db' 这类残缺名）
        nm = "cache/" + f.relative_to(CACHE).as_posix()
        base = f.name
        if (f.suffix in (".db-shm", ".db-wal", ".db-journal")
                or base.endswith(("-shm", "-wal", "-journal"))):
            # SQLite 边车文件：随主库存在，单独列出会淹没清单 → 归为 junk 并聚合说明
            emit("cache", nm, "sqlite_sidecar", _size, None, None,
                 "SQLite WAL/SHM/回滚日志边车（随主库存在，可安全重建）", (base, nm))
            continue
        kind = "db" if f.suffix == ".db" else ("csv" if f.suffix == ".csv" else "other")
        if kind == "db":
            n, maxd, det = db_stats(f, deadline)
        else:
            n, maxd, det = None, None, ""
        emit("cache", nm, kind, _size, n, maxd, det,
             (base, nm, nm[len("cache/"):]))

    # ---- 2. data/lake（数据集级聚合）----
    LAKE = DATA / "lake"
    if LAKE.exists():
        for d in sorted(LAKE.rglob("*")):
            if not (d.is_dir() and any(d.glob("*.parquet"))):
                continue
            if any(x.is_dir() for x in d.iterdir()):
                continue
            fs = list(d.glob("*.parquet"))
            sz = sum(x.stat().st_size for x in fs)
            key = d.relative_to(LAKE).as_posix()
            nm = f"data/lake/{key}"
            emit("lake", nm, "lake_dataset", sz, None, None, f"{len(fs)} 文件", (key, nm))

    # ---- 3. data/minute（目录级聚合）----
    MIN = DATA / "minute"
    if MIN.exists():
        for d in sorted(MIN.rglob("*")):
            if not d.is_dir():
                continue
            fs = list(d.glob("*"))
            fs = [x for x in fs if x.is_file()]
            if not fs:
                continue
            sz = sum(x.stat().st_size for x in fs)
            key = d.relative_to(MIN).as_posix()
            nm = f"data/minute/{key}"
            exts = sorted({x.suffix for x in fs})
            emit("minute", nm, "minute_dir", sz, None, None,
                 f"{len(fs)} 文件 {'/'.join(exts)}", (key, nm))

    # ---- 4. factorpool ----
    FP = DATA / "factorpool"
    if FP.exists():
        for d in sorted(FP.rglob("*")):
            if not d.is_dir():
                continue
            fs = [x for x in d.glob("*") if x.is_file()]
            if not fs:
                continue
            sz = sum(x.stat().st_size for x in fs)
            key = d.relative_to(DATA).as_posix()
            emit("factorpool", key, "dir", sz, None, None, f"{len(fs)} 文件", (key, "factorpool/output"))

    # ---- 5. 其余（demo / cache_rebuild / cache_scratch2 / migration）----
    for sub in ("demo", "cache_rebuild", "cache_scratch2", "migration"):
        p = DATA / sub
        if not p.exists():
            continue
        fs = [x for x in p.rglob("*") if x.is_file()]
        sz = sum(x.stat().st_size for x in fs)
        emit("other", f"data/{sub}", "dir", sz, None, None, f"{len(fs)} 文件",
             (sub, f"data/{sub}", sub.split("/")[0]))

    # ---- 6. vendor/（第三方引擎与数据源；2026-10-01 新增）----
    # 本地安装的第三方程序（free-stockdb / hithink-finance）连同其数据仓库，
    # 不位于 data/ 下，旧扫描范围看不到——这里按「包 → 顶层子目录」两级登记。
    VENDOR = BASE / "vendor"
    if VENDOR.exists():
        for pkg in sorted(VENDOR.iterdir()):
            if not pkg.is_dir():
                continue
            loose = [x for x in pkg.iterdir() if x.is_file()]
            if loose:
                nm = f"vendor/{pkg.name}"
                emit("vendor", nm, "vendor_files",
                     sum(x.stat().st_size for x in loose), None, None, f"{len(loose)} 文件",
                     (pkg.name, nm))
            for sub in sorted(x for x in pkg.iterdir() if x.is_dir()):
                sfs = [x for x in sub.rglob("*") if x.is_file()]
                if not sfs:
                    continue
                nm = f"vendor/{pkg.name}/{sub.name}"
                emit("vendor", nm, "vendor_dir",
                     sum(x.stat().st_size for x in sfs), None, None, f"{len(sfs)} 文件",
                     (f"{pkg.name}/{sub.name}", nm, pkg.name))
    return rows


def _db_literals(src: str) -> set:
    """★2026-10-01 修 C：只从**字符串字面量**里取 `.db` 库名（AST 解析）。

    原实现是对源码文本跑正则 `([A-Za-z0-9_]+\\.db)`，于是把三类非引用当成依赖：
      · 注释/文档里的举例（如 sector_research.py 注释里的 `CACHE / 'x.db'`）
      · 代码里的属性访问（`self.db`、`pb.acc.db_path` → 被截成 `self.db` / `acc.db`）
      · tempfile 拼出来的自测库名
    AST 只遍历常量节点，注释天然不会出现；再剔除文档字符串（module/class/function docstring）。
    末尾加 `\\b` 断言，避免把 `acc.db_path` 里的 `acc.db` 截出来（`_` 是单词字符，不会误配）。
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docstrings:
            out.update(re.findall(r"([A-Za-z0-9_\-]+\.db)\b", node.value))
    return out


def build_lineage(con) -> int:
    """db → 消费代码；排除迁移留档/测试脚本，避免血缘污染。"""
    con.execute("""CREATE TABLE IF NOT EXISTS data_lineage (
        db_name TEXT PRIMARY KEY, consumers TEXT, updated TEXT)""")
    con.execute("DELETE FROM data_lineage")
    refs = {}
    for root in (BASE, DATA / "factorpool"):
        for p in root.rglob("*.py"):
            sp = str(p).replace("\\", "/")
            if any(x in sp for x in LINEAGE_EXCLUDE_DIRS):
                continue
            if p.name in LINEAGE_EXCLUDE_FILES:
                continue
            if LINEAGE_SKIP_NAME_RE.match(p.stem):
                continue                      # ★修 C：自测/基准脚本不是真实消费方
            try:
                src = p.read_text(encoding="utf-8")
            except Exception:
                continue
            try:
                rel = str(p.relative_to(root)).replace("\\", "/")
            except Exception:
                rel = p.name
            for dbn in _db_literals(src):
                refs.setdefault(dbn, set()).add(rel)
    upd = datetime.now().strftime("%Y-%m-%d")
    for dbn, cons in sorted(refs.items()):
        con.execute("INSERT INTO data_lineage VALUES (?,?,?)",
                    (dbn, ";".join(sorted(cons)[:15]), upd))
    return len(refs)


def write_table(rows: list) -> int:
    # ★2026-10-09：本函数要建表/迁移/删除/写入，必须是**可写**连接。
    #   原先误用 _connect_ro（= data.ro_connect.connect_ro，按构造 file:…?mode=ro 只读）
    #   ⇒ 日链「统一查询库 unified.db」步必抛
    #   sqlite3.OperationalError: attempt to write a readonly database（抛在下面 DELETE 那行），
    #   且失败发生在 build_asset_inventory.scan() 已跑完 180s 预算之后，白烧 5-7 分钟。
    con = sqlite3.connect(str(UNIFIED), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")   # 与全仓写者口径一致（unified.db 也有别的写者）
    con.execute("PRAGMA journal_mode=WAL")
    cur_cols = [c[1] for c in con.execute("PRAGMA table_info(asset_inventory)").fetchall()]
    if cur_cols and set(cur_cols) - set(COLS):
        # 旧 5 列结构（ts,name,kind,size,detail）→ 迁移到新表
        con.execute("ALTER TABLE asset_inventory RENAME TO asset_inventory_legacy")
        cur_cols = []
    con.execute(f"""CREATE TABLE IF NOT EXISTS asset_inventory (
        {", ".join(c + " " + ("INTEGER" if c in ("size", "rows") else "TEXT") for c in COLS)})""")
    for c in COLS:                                   # 追加缺失列（向后兼容）
        if c not in [x[1] for x in con.execute("PRAGMA table_info(asset_inventory)").fetchall()]:
            con.execute(f'ALTER TABLE asset_inventory ADD COLUMN "{c}"')
    con.execute("DELETE FROM asset_inventory")
    con.executemany(f'INSERT INTO asset_inventory ({",".join(COLS)}) '
                    f'VALUES ({",".join("?" * len(COLS))})', rows)
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM asset_inventory").fetchone()[0]
    con.close()
    return n


def write_report(con_path: Path, rows: list) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = REPORT / f"数据资产清单_{ts}.md"
    import collections
    by_scope = collections.defaultdict(lambda: [0, 0])
    by_tier = collections.defaultdict(lambda: [0, 0])
    by_src = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        _, scope, name, kind, size, rn, md, src, tier, grp, upd, fq, det = r
        for d, k in ((by_scope, scope), (by_tier, tier), (by_src, src)):
            d[k][0] += 1; d[k][1] += (size or 0)
    L = [f"# DSHQuant 数据资产清单（源 / 冗余组 / 核心资产）", "",
         f"> 生成 {datetime.now():%Y-%m-%d %H:%M:%S}　|　共 {len(rows)} 项　|　"
         f"合计 {sum((r[4] or 0) for r in rows)/2**30:.2f} GB", "",
         "## 一、按扫描范围", "", "| 范围 | 项数 | 大小 |", "|---|---|---|"]
    for k, (n, b) in sorted(by_scope.items(), key=lambda x: -x[1][1]):
        L.append(f"| {k} | {n} | {b/2**30:.2f} GB |")
    L += ["", "## 二、按资产等级（核心资产）", "", "| 等级 | 项数 | 大小 |", "|---|---|---|"]
    TIER_CN = {"core": "★ 核心", "support": "支撑", "derived": "派生",
               "archive": "归档", "junk": "可清理", "unknown": "未登记"}
    for k, (n, b) in sorted(by_tier.items(), key=lambda x: -x[1][1]):
        L.append(f"| {TIER_CN.get(k, k)} ({k}) | {n} | {b/2**30:.2f} GB |")
    L += ["", "## 三、按数据来源（源）", "", "| 来源 | 项数 | 大小 |", "|---|---|---|"]
    for k, (n, b) in sorted(by_src.items(), key=lambda x: -x[1][1]):
        L.append(f"| {k} | {n} | {b/2**30:.2f} GB |")
    L += ["", "## 四、冗余组（可替换性分组）", ""]
    groups = collections.defaultdict(list)
    for r in rows:
        if r[9]:
            groups[r[9]].append(r)
    for grp, members in sorted(groups.items()):
        desc = next((d for g, a, m, d in RG_RULES if g == grp), "")
        auth = next((a for g, a, m, d in RG_RULES if g == grp), None)
        L += [f"### {grp}" + (f"　权威：`{auth}`" if auth else "　（无权威，全部可清理）"),
              "", f"{desc}", "", "| 成员 | 大小 | 等级 | 来源 |", "|---|---|---|---|"]
        for r in sorted(members, key=lambda x: -(x[4] or 0)):
            L.append(f"| `{r[2]}` | {(r[4] or 0)/2**20:.1f} MB | {TIER_CN.get(r[8], r[8])} | {r[7]} |")
        L.append("")
    L += ["## 五、核心资产明细（tier=core）", "", "| 资产 | 大小 | 来源 | 维护脚本 | 频率 |", "|---|---|---|---|---|"]
    for r in sorted([x for x in rows if x[8] == "core"], key=lambda x: -(x[4] or 0)):
        L.append(f"| `{r[2]}` | {(r[4] or 0)/2**20:.1f} MB | {r[7]} | `{r[10]}` | {r[11]} |")

    # ---- 六、悬空血缘：代码引用但磁盘不存在（多为 selftest 残留引用）----
    try:
        con = sqlite3.connect(f"file:{UNIFIED.as_posix()}?mode=ro", uri=True)
        lin = {r[0]: (r[1] or "") for r in con.execute(
            "SELECT db_name, consumers FROM data_lineage").fetchall()}
        con.close()
        present = {r[2] for r in rows if r[3] == "db"}
        present_base = {p.split("/")[-1] for p in present}
        dangling = []
        for db, cons in sorted(lin.items()):
            if db in present_base:
                continue
            cons_l = [x for x in cons.split(";") if x]
            junk = cons_l and all(("selftest" in x) or ("migration" in x) for x in cons_l)
            dangling.append((db, cons_l, junk))
        L += ["", "## 六、悬空血缘（代码引用但磁盘不存在）", "",
              f"共 {len(dangling)} 个库名被代码引用却不在 `data/cache/`。",
              "★2026-10-01 修 C：血缘改为 **AST 只取字符串字面量**（注释/属性访问/tempfile 自测库不再误入），"
              "且跳过 selftest/test/benchmark 脚本 → 数字比旧版显著下降，剩下的才需要真正看一眼。", "",
              "| 库名 | 引用方 | 性质 |", "|---|---|---|"]
        for db, cons_l, junk in dangling:
            if db in RUNTIME_CREATED_DBS:
                tag = f"运行时自建（{RUNTIME_CREATED_DBS[db]}）"
            elif ("test" in db.lower()) or junk:
                tag = "测试残留引用"
            else:
                tag = "**需核查**"
            L.append(f"| `{db}` | {len(cons_l)} 处：{', '.join(cons_l[:3])} | {tag} |")
    except Exception as e:
        L += ["", f"（悬空血缘统计失败：{e}）"]

    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="数据资产清单（源/冗余组/核心资产）")
    ap.add_argument("--no-lineage", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--budget", type=float, default=180.0)
    args = ap.parse_args()

    prov = load_prov()
    print(f"[inv] 画像登记表 {PROV.name}: {len(prov)} 条")
    t0 = time.time()
    rows = scan(prov, budget_s=args.budget)
    print(f"[inv] 扫描 {len(rows)} 项（{time.time()-t0:.0f}s）")
    n = write_table(rows)
    print(f"[inv] 写入 unified.db::asset_inventory {n} 行")
    if not args.no_lineage:
        con = _connect_ro(str(UNIFIED), timeout=60)
        m = build_lineage(con)
        con.commit(); con.close()
        print(f"[inv] 重建 data_lineage {m} 个库（已排除迁移留档/测试脚本）")
    if args.report:
        con = sqlite3.connect(str(UNIFIED), timeout=30)
        p = write_report(UNIFIED, rows)
        con.close()
        print(f"[inv] 报告 -> {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
