# -*- coding: utf-8 -*-
"""deck/live_api.py — 实时 API 层（任务包 F1，2026-08-10 总指导自接）

★目标：页面从"静态 HTML 快照"升级为"JS 拉实时接口"。
  /api/live/forward  → 远期收益池实时（update_fwd 重算 + 数据源状态）
  /api/live/factors  → 因子池聚合（档案/增强/拥挤度/裁决 + 生成时间）
  /api/live/audit    → 数据审计实时（logs/audit 最新）
  /api/live/pools    → 各池状态汇总（机会/Pitch/科技/止损/待处理计数）
"""
import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))



# ·★2026-10-07 R6：`/api/live/opp` 的**轻量投影**（默认行字段）。
#   实测原始响应 **1,409,871 B / 973 条**，其中 `factor_eff` 占 **44.7%**（303 KB）、`evidence` 17.3%，
#   而这两个字段**只在用户点开某一行展开时才渲染**（见 deck/live_patch.js 的 feHtml/eviHtml）。
#   ⇒ 加 opt-in `?lite=1`：只发改这些行，供「列表/轮询/导航」类消费方用。
#   ★**默认不变**（不带 `lite=1` 仍返回完整字段）—— 展开视图没有被悄悄弄坏。
_OPP_LITE_ROW_KEYS = (
    "code", "name", "industry", "otype", "otype_name", "trigger",
    "score", "gains", "prob", "risk", "risk_level", "risk_flags",
    "signal_family", "signal_score", "n_invalid", "eff_note",
    "in_pitch", "track", "rank_signal", "rank_in_type", "rank_global",
    "upside_est", "winrate_est", "total_mv_yi", "size_tier", "also_types",
    "down_type", "n_types_hit", "consensus_bonus", "safety_pad", "note",
)

def _js_round(x, nd: int = 0):
    """★2026-10-06 展示口径：与浏览器 `Math.round` 一致的四舍五入（`.5` 向上 / 远离零）。

    **为什么需要它**：Python 内建 `round()` 是**银行家舍入**（`.5` → 偶数），
    实测 `round(62.5) == 62` 而浏览器 `Math.round(62.5) == 63` ⇒ **同一份数据在服务端与页面上显示差 1**
    （2026-10-06 实测：同一份 pitch 数据，一份快照写「评分 102 | 胜率 62%」、控制页口径写「103 | 63%」）。

    **算法刻意与 JS 等价**：`floor(x * 10**nd + 0.5) / 10**nd`
      —— 与 `Math.round(x * 10**nd) / 10**nd` 同式，**连浮点误差行为都一致**（例：`2.675`）
      ⇒ 页面若用同一算法复算，结果必然相同；这不是"更准"，而是"**与展示端一致**"。
    **用途边界（严格）**：**只用于展示字段**（整数/固定小数的展示值、展示字符串）；
      **计算、判据、落盘/存储一律继续用 Python `round()`**（保持数值语义与既有统计口径不变）。
    """
    import math
    _m = 10 ** int(nd)
    _v = math.floor(float(x) * _m + 0.5) / _m
    return int(_v) if nd == 0 else _v

# ★2026-10-04 G-a：只读连接统一入口（★唯一判据来源 = data/ro_connect.immutable_allowed()）。
#   为什么必须换（task-7 / D1 同款 BLOCKER）：本文件原有 16 处硬写
#   `?mode=ro&immutable=1`；`immutable=1` 让 SQLite 跳过加锁与变更检测、**完全不读 `-wal`**
#   ⇒ 生产库（bars.db / unified.db 都是 WAL 库、且随时可能持有未 checkpoint 的 -wal）会
#   **静默少读已提交行**（受控实验：主库 1000 行 + -wal 500 行 ⇒ immutable 读到 1000 行且不报错；
#   `mode=ro` 读到 1500 行。见 _verify/audit_reports/fixes_D.md §D1）。
#   即命中 data/ro_connect.py:71 immutable_allowed() 的「-wal 非空 / 文件头第 18/19 字节=2」拒绝条件
#   ⇒ 这些生产读路径一律回落 `mode=ro`，不再静默错数据；非 WAL 的只读副本（如 bars_incr_*.db）
#   守卫仍放行 immutable，不损失那部分收益。
from data.ro_connect import connect_ro as _connect_ro    # noqa: E402

# ★R359（业主「恢复加载」）：`data/build_moneyflow.py` 原先只在 `live_moneyflow()` **函数内**导入，
#   所以 Deck 启动后 `sys.modules` 里没有它 ⇒ 任何「运行态加载集」比对（如守卫
#   `test_page_route_inventory.py` 的 G1b）都会判它「未被加载」。这里**启动即预热导入**
#   （实测零导入期副作用、约 0.6~0.9 s 一次性成本），失败时与 `live_moneyflow()` 同口径降级。
try:
    import data.build_moneyflow as _mf_warm  # noqa: F401
except Exception:                       # 模块不可用时不影响进程启动，接口仍返回可读错误
    _mf_warm = None


# ══════════════════════════════════════════════════════════════════
# ★2026-09-24 相对路径治理：本文件原有多处 cwd 相对路径（"data/cache/…"、"data/factorpool/…"、
#   "data/minute"），仓库的两条启动路径恰好都把 cwd 设成仓库根，所以平时看不出来；一旦换方式
#   拉起（快捷方式/计划任务）就静默连错库、静默取不到文件（面板空白而非报错）。
#   统一口径 = 本文件已有的 BASE 锚定 + live_factor_perf（2026-09-13）的数据库写法：
#     数据库类路径优先走 data/cache.py 的 CACHE_DIR（保留 LWQUANT_CACHE_DIR 覆盖，
#     launcher/演示模式依赖它），找不到再回退仓库标准路径 <repo>/data/cache。
# ══════════════════════════════════════════════════════════════════
def _cache_db(name: str) -> Path:
    """缓存库规范路径（优先级同 data/cache.py：env LWQUANT_CACHE_DIR > params.yaml
    data.cache_dir > <repo>/data/cache）。库不存在时返回首选候选，由调用方按连接失败降级。"""
    _cands = []
    try:
        from data.cache import CACHE_DIR as _CD
        _cands.append(Path(_CD) / name)
    except Exception:
        pass                                   # 无 pandas / 无 params.yaml 均回退仓库标准路径
    _cands.append(BASE / "data" / "cache" / name)
    return next((p for p in _cands if p.exists()), _cands[0])


def _cache_dir() -> Path:
    """缓存目录（与 _cache_db 同源；用于 bars_incr_*.db 之类 glob）。"""
    return _cache_db("bars.db").parent


def _factor_db_candidates() -> list:
    """因子业绩/权重类表的**候选库**（按可信度排序：unified.db 优先，回退同结构小库）。

    ★2026-10-04 新增（修 BLOCKER）：`factor_agg` / `factor_pitch` 这两张表在**两个库里都有**
      （`unified.db` 由 data/build_unified_db.py 建，`factor_pitch_perf.db` 由
      data/build_factor_pitch_db.py 建，结构逐行一致——见 build_asset_inventory 的 rg_* 冗余组，
      `data_provenance.yaml` 登记）。而 `evidence_weights` / `market_daily` 这类**由
      data/build_market_kb.py 建的扩展表只存在于 unified.db**。
      原实现把"读可选配置表"和"读实战业绩表"放进**同一个 try + 同一个连接**，于是
      `unified.db` 缺 `evidence_weights` 时连 `factor_agg` 都读不到 ⇒ 实测量化加权整列失效
      （实测 n_pitch>0 由 8 变 0）。这里给调用方一个候选列表，让每张表各自找得到自己的库。
    ★连接口径（★2026-10-04 G-a 更正）：原注释称"`immutable=1` + `mode=ro`：只读、不触 WAL"——
      **"不触 WAL"正是缺陷**：immutable 让 SQLite 完全不读未 checkpoint 的 `-wal`，写入窗口内
      会**静默少读已提交行**（fixes_D.md §D1）。现已统一走 `_connect_ro`（守卫决定，
      `unified.db` 是 WAL 库 ⇒ 恒 `mode=ro` 且能看到 `-wal` 里的已提交行）。
    """
    cands = []
    for nm in ("unified.db", "factor_pitch_perf.db"):
        try:
            p = _cache_db(nm)
        except Exception:
            continue
        if p is not None and p not in cands:
            cands.append(p)
    return cands


def _bars_db_paths(n_incr: int = 3) -> list:
    """主库 + 最近 n 个增量库（bars 主库被写保护，新交易日只落在增量库；
    单读主库会漏最新日/漏最新交易日——与 DailyCache 双库合并口径一致）。"""
    _d = _cache_dir()
    _inc = sorted(_d.glob("bars_incr_*.db"))[-n_incr:] if _d.is_dir() else []
    return [_cache_db("bars.db")] + _inc


_fwd_cache = {"ts": 0, "data": None}
_cal_cache = {"ts": 0, "data": None}   # ★#150 日历缓存（数据源版本 5min）
_alrt_cache = {"ts": 0, "data": None}  # ★#150 预警缓存（数据源版本 2min）
_chain_cache = {"ts": 0, "data": None} # ★#150 决策链缓存（数据源版本 2min）


# ══════════════════════════════════════════════════════════════════
# ★2026-11-29 性能（R716）：目录索引 —— 消灭「一个响应里 glob 十几次」的重复全目录扫描
#   实测（`logs/` = **7,331** 个文件；cProfile 见 `_tmp/perf_profile.py`）：
#     单次 `glob.glob(logs/xxx_*.json)` ≈ **30–60ms**（scandir 7,331 条 + fnmatch）；
#     `live_holdings` 一次响应 **glob 14 次 = 1.19s**、`live_funnel` 10 次 = 0.66s、
#     `live_db_view` 12 次 = 0.73s —— 这就是这些端点「几百 ms ~ 几秒」的主体，
#     与业务计算无关（它们读的都是同几个 JSON）。
#   做法：①同一目录的 scandir 结果按 **目录 mtime_ns** 缓存（NTFS 上新建/删除/改名才变；
#     文件名都带时间戳 ⇒ 新产物必然改目录 mtime），另设 5s 兜底 TTL；
#     ②匹配结果再按 (目录, pattern) 记忆一层 —— 同一个 pattern 会被 funnel/pool/opp/brief
#     等**多个端点重复请求**（实测一轮 47 端点探测里 `opp_pool_*.json` 被要 6 次）；
#     ③目录条目名预存小写，匹配走 `fnmatchcase`（避免每条目一次 `ntpath.normcase`
#     → `LCMapStringEx`：73k 次 ≈ 0.26s，实测占 `_fast_glob` 一半以上）。
#   等价性边界（刻意保守）：
#     · 只在「pattern = 单层文件名通配」时走缓存；含 `**`、路径分隔符、目录段通配（`*` 出现在
#       目录部分）时**一律回退原生 `glob.glob`** —— 顺序与异常语义都不变；
#     · 文件**内容**变化由 `_READ_CACHE`（按 mtime）与调用方各自的 `stat()` 负责，不靠本缓存。
_DIR_IDX = {}      # normcase(dir) -> (dir_mtime_ns, ts, names, names_lower)
_GLOB_IDX = {}     # (normcase(dir), pattern) -> (dir_mtime_ns, ts, files)
_DIR_IDX_TTL = 5.0


def _dir_entries(d: str):
    """目录条目（scandir 结果缓存）：返回 (dir_mtime_ns, names, names_lower)；不存在 ⇒ (0, (), ())。"""
    try:
        st = os.stat(d)
    except OSError:
        return (0, (), ())
    key = os.path.normcase(d)
    ent = _DIR_IDX.get(key)
    now = time.time()
    if ent and ent[0] == st.st_mtime_ns and (now - ent[1]) < _DIR_IDX_TTL:
        return (ent[0], ent[2], ent[3])
    try:
        names = tuple(e.name for e in os.scandir(d))
    except OSError:
        return (0, (), ())
    if len(_DIR_IDX) > 64:          # 防内存膨胀（本进程最多几十个热目录）
        _DIR_IDX.clear()
    low = tuple(n.lower() for n in names)
    _DIR_IDX[key] = (st.st_mtime_ns, now, names, low)
    return (st.st_mtime_ns, names, low)


def _fast_glob(pattern) -> list:
    """`glob.glob(pattern)` 的目录索引版（只加速「单层文件名通配」，其余原样回退）。"""
    _p = str(pattern)
    try:
        _d, _name = os.path.split(_p)
        if (not _d) or (not _name) or ("**" in _name) or ("/" in _name) \
                or ("\\" in _name) or any(_c in _d for _c in "*?["):
            return glob.glob(_p)
        _sig, _names, _low = _dir_entries(_d)
        if not _sig:
            return []
        _key = (os.path.normcase(_d), _name)
        _now = time.time()
        _ent = _GLOB_IDX.get(_key)
        if _ent and _ent[0] == _sig and (_now - _ent[1]) < _DIR_IDX_TTL:
            return list(_ent[2])
        import fnmatch as _fn
        _pat = _name.lower()
        _files = [os.path.join(_d, _n) for _n, _nl in zip(_names, _low)
                  if _fn.fnmatchcase(_nl, _pat)]
        if len(_GLOB_IDX) > 256:
            _GLOB_IDX.clear()
        _GLOB_IDX[_key] = (_sig, _now, _files)
        return list(_files)
    except Exception:
        return glob.glob(_p)


def _latest_file(pattern: str, subdir: str = "logs") -> Path:
    files = sorted(_fast_glob(str(BASE / subdir / pattern)), key=os.path.getmtime)
    return Path(files[-1]) if files else None


# ★2026-08-14 效率优化：_read mtime 版本缓存（live_opp 读 1.7MB opp_pool + pitch_v2 每次全解析 75ms）
#   数据文件 mtime 不变 → 直接命中缓存（0ms）；文件更新 → 自动失效重读。
#   与 live_forward 的"数据源版本缓存"模式一致；内存上限受文件数约束（时间戳文件不累积）。
_READ_CACHE = {}


def _read(pattern: str, subdir: str = "logs") -> dict:
    f = _latest_file(pattern, subdir)
    if f:
        try:
            _key = f"{subdir}/{pattern}|{f.name}"
            _mt = f.stat().st_mtime
            _hit = _READ_CACHE.get(_key)
            if _hit and _hit[0] == _mt:
                return _hit[1]
            _data = json.loads(f.read_text(encoding="utf-8"))
            # 缓存上限保护：>64 条清空（防时间戳文件累积导致内存膨胀）
            if len(_READ_CACHE) > 64:
                _READ_CACHE.clear()
            _READ_CACHE[_key] = (_mt, _data)
            return _data
        except Exception:
            pass
    return {}


def _bars_version() -> float:
    """数据源版本 = bars.db + 增量库的最新 mtime（★0.01s；MAX(date) 全表扫 900 万行要 1s+）
    ★2026-09-24：原 r"data\\cache\\bars.db" 依赖 cwd（非仓库根启动时版本恒 0 → 缓存永不过期）"""
    try:
        mt = [p.stat().st_mtime for p in _bars_db_paths() if p.exists()]
        return max(mt) if mt else 0.0
    except Exception:
        return 0.0


# ══════════════════════════════════════════════════════════════════
# ★2026-09-14：外部因子池（data/factorpool/，供应商交付）接入状态。
#   未接入是设计内的"正常降级"（详见 data/refresh_after_data.py），不是系统故障。
#   统一给前端一个可执行的说明，避免裸 Errno / 硬编码数字误导用户。
# ══════════════════════════════════════════════════════════════════
_EXT_POOL_DIR = BASE / "data" / "factorpool"


# ══════════════════════════════════════════════════════════════════
# ★2026-10-04 修（C2 静默空白）：可选外包产物的「缺字段」契约
#   背景（D:\DEEPSEEK\_verify\audit_reports\db_page_mapping.md MEDIUM-4/5）：因子页/决策页读取的
#   crowding / temp_* / width_hist 等字段由**外部因子池**产物（data/factorpool/output/）派生，
#   该目录为空时后端**静默省略这些键**（原实现是条件 `if _fs: out[...] = ...`），于是页面永久
#   显示裸 `—`（ui_v2/pages/factors.html:162-166「市场拥挤度 — · — · 拥挤 — 只 · —」、
#   ui_v2/pages/pitch.html:497-520 温度构成/宽度/拥挤三块空白），用户看不到任何"未接入"提示。
#   本仓既有规范是**标待定而非留空**（ui_v2/pages/factors.html:180-186 `dirCell`：方向未交付时
#   渲染「待定」+ title 说明）。这里把该规范下沉到后端：接口显式下发
#   `missing_fields` / `missing_detail{字段:{label,hint}}` / `pending` / `pending_note`，
#   页面据此渲染「未接入/待生成 + 修复命令」，不再猜。
# ══════════════════════════════════════════════════════════════════
# ★2026-10-20 R357：日链时刻**不再写死**。
#   原实现把 "18:30"（提示文案）与 `1830`（「数据管道更新中」的时间阈值）硬编码在 8 处；
#   R357 把日链改到 20:05 后，这些文案会继续教用户"18:30 更新"、阈值也会提前 1.5 小时宣布
#   "今日数据已更新" ⇒ 统一改为从 config/tasks.yaml（唯一真源）读
#   `LWQuant-DailyPipeline.schedule.time`，读不到才用回落值（回落值只在 yaml/调度模块不可读时生效）。
_PIPE_HH_FALLBACK = "20:05"


def _pipeline_hhmm() -> str:
    """日链 LWQuant-DailyPipeline 的计划时刻 "HH:MM"（config/tasks.yaml 单一真源）。"""
    try:
        from data import sched_tasks as _st
        for _t in _st.tasks():
            if str(_t.get("name")) == "LWQuant-DailyPipeline":
                _v = str((_t.get("schedule") or {}).get("time") or "").strip()
                if ":" in _v:
                    _h, _m = _v.split(":")[:2]
                    return "%02d:%02d" % (int(_h), int(_m))
    except Exception:                                            # noqa: BLE001
        pass
    return _PIPE_HH_FALLBACK


_PIPE_HH = _pipeline_hhmm()                                      # "HH:MM"（文案用）
_PIPE_HM = int(_PIPE_HH[:2]) * 100 + int(_PIPE_HH[3:5])          # 与 930/1500 同口径比较用
_HINT_CROWD = ("拥挤度两条通道都没有：① 供应商 data/factorpool/output/crowding_*.json（未交付）；"
               "② 本地兜底 data/cache/crowding/（缺 → 跑 "
               "「.venv\\Scripts\\python.exe scripts/build_crowding_cache.py」，"
               f"{_PIPE_HH} 日链 LWQuant-DailyPipeline 亦含同一步）。口径与边界见 docs/数据说明.md「市场拥挤度」")
_HINT_TEMP = ("两条通道都没有：① 供应商 data/factorpool/output/market_emotion_temp*.json（未交付）；"
              "② 本地兜底 data/cache/sentiment/（缺 → 跑 "
              "「.venv\\Scripts\\python.exe scripts/build_sentiment_cache.py」，"
              f"{_PIPE_HH} 日链 LWQuant-DailyPipeline 亦含同一步）。口径与边界见 docs/数据说明.md「市场温度」")
_HINT_SNAP = ("两条通道都没有：① 供应商 data/factorpool/output/market_snapshot_ext*.json（未交付）；"
              "② 本地兜底 data/cache/breadth/（缺 → 跑 "
              "「.venv\\Scripts\\python.exe scripts/build_breadth_cache.py」，"
              f"{_PIPE_HH} 日链 LWQuant-DailyPipeline 亦含同一步）。口径与边界见 docs/数据说明.md「市场宽度」")
_HINT_SCORE_HIST = ("择时历史归档 logs/timing_history_*.json 未生成"
                    f"（跑 factors/policy/timing_history.py 或等 {_PIPE_HH} 日链）")
_PENDING_NOTE = "🕓 外部因子池产物未接入：相关字段未下发（见 missing_detail 的修复命令），非本系统故障"

# ══════════════════════════════════════════════════════════════════
# ★2026-10-04 修（拥挤度仪表「待生成」）：拥挤度产物**双通道解析**
#   背景：`ui_v2/pages/factors.html:158-178` 的拥挤度仪表、`pitch.html` 择时 KPI、
#   门户实时条（deck/live_ticker.js 取 timing_dash.crowd_hist 末值）全部依赖
#   `data/factorpool/output/crowding_*.json`——供应商从未交付该产物 ⇒ 仪表恒「待生成」。
#   修法（与五福轮动 global_rotation.py 同一条纪律）：**先供应商、后本地兜底**，
#   本地兜底由 scripts/build_crowding_cache.py 生成到 `data/cache/crowding/`；
#   供应商目录**不写不冒充**（产物自带 source=local_fallback，前端标注「本地兜底」）。
#   两处实现缺陷一并修：① 原按 **mtime** 排序取最新/拼历史序列——回填历史或补跑时会错序，
#   现按文件名 8 位日期排序；② 原只下发 5 个字段，页面无法判断数据来源与滞后，现补
#   source/stale/lag_days/n_stocks/n_imputed/imputed_ratio 等（缺失一律 None，不臆造）。
# ══════════════════════════════════════════════════════════════════
_CROWD_VENDOR_DIR = BASE / "data" / "factorpool" / "output"
_CROWD_LOCAL_DIR = BASE / "data" / "cache" / "crowding"


def _crowding_files() -> tuple:
    """拥挤度逐日产物：(文件列表, 通道)。先供应商、后本地兜底；都没有 → ([], "none")。

    排序按**文件名里的 8 位日期**（缺日期才回落 mtime）——历史回填/补跑时 mtime 顺序
    ≠ 日期顺序，原实现按 mtime 取末值会拿到错的一天。
    """
    import re as _re

    def _key(p):
        m = _re.search(r"crowding_(\d{8})", os.path.basename(p))
        return (0, m.group(1)) if m else (1, f"{os.path.getmtime(p):.0f}")

    for _d, _ch in ((_CROWD_VENDOR_DIR, "vendor"), (_CROWD_LOCAL_DIR, "local_fallback")):
        try:
            # ★只要 crowding_<8 位日期>.json：`crowding_*.json` 会把 crowding_meta.json 也捞进来
            #   （本地兜底的覆盖度元数据文件，无 date/pctile 字段）→ 曾把"最新文件"顶成 meta，
            #   仪表字段全 None。`?` 通配精确限定 8 位日期名。
            _fs = _fast_glob(str(_d / "crowding_????????.json"))
        except Exception:
            _fs = []
        if _fs:
            return sorted(_fs, key=_key), _ch
    return [], "none"


def _crowding_dict(path, channel: str) -> dict:
    """一份 crowding 产物 → 前端契约 dict（读失败 → {}）。字段缺失一律 None，不填 0。"""
    try:
        _cd = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    _date = _cd.get("date")
    _lf = _lag_fields(_date, _cd.get("lag_days"))   # ★按当前交易日历实算，不轻信产物里的 lag_days
    return {
        "mkt": _cd.get("crowding_mkt"), "pctile": _cd.get("crowding_pctile_252"),
        "zone": _cd.get("zone"), "n_crowded": _cd.get("n_crowded_stocks"),
        "date": _date,
        # ↓ 来源与新鲜度（★2026-10-04 新增：页面据此标注「本地兜底 / 滞后 N 日」）
        "source": _cd.get("source") or channel,
        "source_label": _cd.get("source_label") or ("供应商交付" if channel == "vendor" else ""),
        "stale": _lf["stale"],
        "lag_days": _lf["lag_days"],
        "n_stocks": _cd.get("n_stocks"),
        "n_imputed": _cd.get("n_imputed"),
        "imputed_ratio": _cd.get("imputed_ratio"),
        "backfill_note": _cd.get("backfill_note"),
        "window": _cd.get("window"),
        "formula_version": _cd.get("formula_version"),
        "generated_at": _cd.get("generated_at") or _cd.get("built_at"),
    }


def _crowding_latest():
    """(最新一日 dict, 通道, 文件列表)——双通道解析的统一读取点。"""
    _fs, _ch = _crowding_files()
    if not _fs:
        return {}, "none", []
    return _crowding_dict(_fs[-1], _ch), _ch, _fs


def _crowding_hist(files: list, limit: int = 260) -> list:
    """逐日分位序列（crowd_hist）——按文件名日期升序，缺值的日子**跳过而不是填 0**。"""
    out = []
    for p in files[-limit:]:
        try:
            j = json.loads(Path(p).read_text(encoding="utf-8"))
        except Exception:
            continue
        v = j.get("crowding_pctile_252")
        if v is None:
            continue
        try:
            out.append(round(float(v), 4))
        except Exception:
            continue
    return out



def _lag_of(date, fallback=None):
    """内容滞后（交易日数）：**按当前交易日历实算**（不用系统日期）。

    ★不能只信产物里存的 `lag_days`：那是"生成当天"的滞后值，若日链停跑，文件会永远写着
      lag_days=0 而实际已滞后数日（正是本仓反复强调的"滞后必须显性化"）。算不出来才回落产物值。
    ★2026-10-04 从 `_crowding_dict` 原内联逻辑抽出：拥挤度 / 宽度 / 温度三个域共用同一语义，
      避免三份实现各自漂移。
    """
    if date:
        try:
            _days = _trade_days()
            _idx = {str(d): i for i, d in enumerate(_days)}
            if str(date) in _idx:
                return len(_days) - 1 - _idx[str(date)]
        except Exception:
            pass
    return fallback


def _lag_fields(date, fallback=None) -> dict:
    """(lag_days, stale) 两字段（stale = 滞后 > 0；算不出滞后 → stale=None，不谎报"已最新"）。"""
    _lag = _lag_of(date, fallback)
    return {"lag_days": _lag, "stale": (None if _lag is None else bool(_lag > 0))}


def _dated_files(vendor_dir, vendor_pat: str, local_dir, local_pat: str) -> tuple:
    """逐日产物双通道解析：(文件列表, 通道)。**先供应商、后本地兜底**；都没有 → ([], "none")。

    ★排序按**文件名里的 8 位日期**（缺日期才回落 mtime）——历史回填/补跑时 mtime 顺序
      ≠ 日期顺序，按 mtime 取末值会拿到错的一天（`_crowding_files` 踩过同一个坑）。
    ★两通道**用不同的通配**：供应商侧放宽（历史命名如 `market_emotion_temp_v2.json` 不含日期，
      严格通配会把它漏掉 ⇒ 供应商一交付反而看不到）；本地兜底侧严格（同目录还有
      `breadth_meta.json` / `sentiment_meta.json` 等同前缀干扰件）。
    """
    import re as _re

    def _key(p):
        m = _re.search(r"(\d{8})", os.path.basename(p))
        return (0, m.group(1)) if m else (1, f"{os.path.getmtime(p):.0f}")

    for _d, _pat, _ch in ((vendor_dir, vendor_pat, "vendor"), (local_dir, local_pat, "local_fallback")):
        try:
            _fs = _fast_glob(str(_d / _pat))
        except Exception:
            _fs = []
        if _fs:
            return sorted(_fs, key=_key), _ch
    return [], "none"


def _hist_of(files: list, field: str, limit: int = 260) -> list:
    """逐日序列（sparkline 用）——按文件名日期升序，缺值/非数值的日子**跳过而不是填 0**。"""
    out = []
    for p in files[-limit:]:
        try:
            j = json.loads(Path(p).read_text(encoding="utf-8"))
        except Exception:
            continue
        v = j.get(field)
        if v is None:
            continue
        try:
            out.append(round(float(v), 4))
        except Exception:
            continue
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-04 修（C2 静默空白 · 宽度/温度一半）：**市场宽度**与**市场温度**双通道解析
#   背景：门户实时条（`deck/live_ticker.js` 的「温度」「宽度」两条）+ 择时面板
#   （`ui_v2/pages/pitch.html` 的「行业宽度」「市场温度」「温度构成」+ 风格状态的
#   `行业宽度/分化` 两行）读的 `width_hist` / `temp_hist` / `temp_zone` / `temp_components`，
#   全部派生自**外部因子池交付件** `market_snapshot_ext*.json` / `market_emotion_temp*.json`；
#   该目录本机从未收到这两类产物（实测 2026-10-04 只有本仓自产的
#   manifest / health / daily_scores / ui_data）⇒ 页面永久 '—'/'待生成'，
#   且 `live_alerts` / `live_brief` 的「大小盘分化」提示整条静默消失。
#   修法与拥挤度**同一条纪律**（见上）：先供应商、后本地兜底
#   （`scripts/build_breadth_cache.py` → `data/cache/breadth/`；
#     `scripts/build_sentiment_cache.py` → `data/cache/sentiment/`），
#   供应商目录**不写不冒充**；产物自带 `source=local_fallback`，页面标注「本地兜底」。
# ══════════════════════════════════════════════════════════════════
_BREADTH_VENDOR_DIR = BASE / "data" / "factorpool" / "output"
_BREADTH_LOCAL_DIR = BASE / "data" / "cache" / "breadth"
_TEMP_VENDOR_DIR = BASE / "data" / "factorpool" / "output"
_TEMP_LOCAL_DIR = BASE / "data" / "cache" / "sentiment"
_BREADTH_VENDOR_PAT = "market_snapshot_ext*.json"
_BREADTH_LOCAL_PAT = "market_snapshot_ext_????????.json"
_TEMP_VENDOR_PAT = "market_emotion_temp*.json"
_TEMP_LOCAL_PAT = "market_emotion_temp_????????.json"


def _breadth_files() -> tuple:
    """市场宽度逐日产物：(文件列表, 通道)。供应商 `market_snapshot_ext*.json` → 本地兜底 breadth/。"""
    return _dated_files(_BREADTH_VENDOR_DIR, _BREADTH_VENDOR_PAT,
                        _BREADTH_LOCAL_DIR, _BREADTH_LOCAL_PAT)


def _temp_files() -> tuple:
    """市场温度逐日产物：(文件列表, 通道)。供应商 `market_emotion_temp*.json` → 本地兜底 sentiment/。"""
    return _dated_files(_TEMP_VENDOR_DIR, _TEMP_VENDOR_PAT,
                        _TEMP_LOCAL_DIR, _TEMP_LOCAL_PAT)


def _breadth_dict(path, channel: str) -> dict:
    """一份宽度快照 → 前端契约 dict（读失败 → {}）。字段缺失一律 None，**不填 0**。"""
    try:
        _bd = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    _date = _bd.get("date")
    return {
        "date": _date,
        "width5": _bd.get("width5"),
        "ind_breadth_60": _bd.get("ind_breadth_60"),
        "divergence_60": _bd.get("divergence_60"),
        "mkt_mom60": _bd.get("mkt_mom60"),
        "up_ratio": _bd.get("up_ratio"),
        "n_up": _bd.get("n_up"), "n_total": _bd.get("n_total"),
        "n_ind": _bd.get("n_ind"), "n_ind_up": _bd.get("n_ind_up"),
        "mv_month": _bd.get("mv_month"), "top_n_used": _bd.get("top_n_used"),
        "source": _bd.get("source") or channel,
        "source_label": _bd.get("source_label") or ("供应商交付" if channel == "vendor" else ""),
        "formula_version": _bd.get("formula_version"),
        "generated_at": _bd.get("generated_at") or _bd.get("built_at"),
        **_lag_fields(_date, _bd.get("lag_days")),
    }


def _temp_dict(path, channel: str) -> dict:
    """一份温度快照 → 前端契约 dict（读失败 → {}）。字段缺失一律 None，**不填 0**。"""
    try:
        _td = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    _date = _td.get("date")
    return {
        "date": _date,
        "temp": _td.get("temp"),
        "temp_raw": _td.get("temp_raw"),
        "zone": _td.get("zone"),
        "components": _td.get("components") or {},
        "indicator_heat": _td.get("indicator_heat") or {},
        "weights": _td.get("weights") or {},
        "indicators_used": _td.get("indicators_used"),
        "n_limit": _td.get("n_limit"), "limit_ratio": _td.get("limit_ratio"),
        "source": _td.get("source") or channel,
        "source_label": _td.get("source_label") or ("供应商交付" if channel == "vendor" else ""),
        "formula_version": _td.get("formula_version"),
        "generated_at": _td.get("generated_at") or _td.get("built_at"),
        **_lag_fields(_date, _td.get("lag_days")),
    }


def _breadth_latest():
    """(最新一日 dict, 通道, 文件列表)——宽度双通道解析的统一读取点。"""
    _fs, _ch = _breadth_files()
    if not _fs:
        return {}, "none", []
    return _breadth_dict(_fs[-1], _ch), _ch, _fs


def _temp_latest():
    """(最新一日 dict, 通道, 文件列表)——温度双通道解析的统一读取点。"""
    _fs, _ch = _temp_files()
    if not _fs:
        return {}, "none", []
    return _temp_dict(_fs[-1], _ch), _ch, _fs


def _pending_fields(out: dict, spec: dict) -> dict:
    """给聚合接口标注「哪些字段因上游产物缺失而未下发」（原地修改并返回 out）。

    spec: {字段名: (中文名, 修复命令/产出脚本说明)}；只登记**当前响应里确实不存在**的字段，
    存在的一律不动（字段一旦有值，pending 标记自动消失——不需要前端改代码）。
    """
    miss = [k for k in spec if k not in out]
    if not miss:
        return out
    out["missing_fields"] = miss
    out["missing_detail"] = {k: {"label": spec[k][0], "hint": spec[k][1]}
                             for k in miss if isinstance(spec[k], (tuple, list)) and len(spec[k]) >= 2}
    out["pending"] = True
    out["pending_note"] = _PENDING_NOTE
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-04 修（C5 硬编码业务值）：回测默认区间「按数据日动态」
#   原实现把 `2021-01-01 ~ 2025-12-31` 写死在两处页面
#   （ui_v2/pages/factors.html:637-638、ui_v2/pages/backtest.html:56-57）与 deck_server.py:1116-1117
#   的服务端兜底；实测数据日已到 2026-09-30（/api/live/calendar.last_trade_day，bars 双库合并）
#   ⇒ 默认回测**漏掉 2026 全年**。口径：end=最新交易日；start=end 往前 _BT_DEFAULT_YEARS 年的
#   首个交易日（不足则取库内首日）。区间由后端下发（live_calendar.backtest_default），页面只消费。
# ══════════════════════════════════════════════════════════════════
_BT_DEFAULT_YEARS = 5
_trade_days_cache = {"ts": 0.0, "ver": None, "days": None}


def _trade_days() -> list:
    """交易日序列（去重升序，`YYYY-MM-DD`）。供 live_calendar 与 backtest_default_range 共用。

    ·★2026-10-07 R23：**改读规范日历表**（`sector.db::trading_calendar`），不再扫 `daily_bar`。
      原实现是 `SELECT DISTINCT date FROM daily_bar`（主库 + 增量库）：`daily_bar` **38,940,417 行 /
      8.5 GB**、且**没有 date 前导索引**（只有 `(code,adjust,date)` 与 `(adjust,date)`）⇒
      这条查询要**全表（覆盖索引）扫 + TEMP B-TREE 去重**，实测 **8.87s**（中位，5 次）。
      而 `trading_calendar` **有专用索引 `ux_trading_calendar_date`** ⇒ 同一条序列 **0.006s**（**约 1400×**）。

      ★**等价性是实测过的，不是推断**：两组日期**归一化后逐位比对** ——
        `trading_calendar`(is_trading_day=1) **8736** 条 vs `bars DISTINCT date` **8736** 条，
        差集 **0**、**逐位不一致 0 条**、范围同为 `1990-12-19 ~ 2026-09-30`。

      ★**为什么不给 `daily_bar.date` 建索引**（原本的候选方案）：实测强制走现有索引反而**更慢**
        （`INDEXED BY idx_daily_bar_adjust_date` 9.03s、`INDEXED BY idx_daily_bar` 13.27s vs 自动 8.66s），
        而新索引要占**约 250 MB + 一次全量重建**（8.5 GB 库）—— 用现成的日历表**零成本**达到同样效果，
        且更符合本仓「统一走 `data/trade_calendar.py`」的单一真源约定。

      ★**为什么不用 `WHERE adjust='qfq'` 那个「快形式」**：它只要 0.038s，但只返回 **6482** 条
        （**丢掉整个 1990 年代** —— 那些日子没有 qfq 复权数据）⇒ 会**静默截断历史**。已在报告里登记该陷阱。

    注：缓存变量名 `_trade_days_cache`——live_timing_dash 已占用 `_td_cache`，不要重名。
    """
    _now = time.time()
    _ver = _bars_version()
    if _trade_days_cache["days"] is not None and _trade_days_cache["ver"] == _ver \
            and _now - _trade_days_cache["ts"] < 300:
        return _trade_days_cache["days"]
    _dayset = set()
    # ★2026-10-07 R23：**主路径 = 规范日历表**（有 `ux_trading_calendar_date` 索引，实测 0.006s）。
    #   仅当日历不可用时才回退到 bars 扫表（保住原行为，不让本函数变成新的单点）。
    try:
        from data.trade_calendar import cache_db as _cal_db, LOCAL_TABLE as _CAL_TBL
        _cal = Path(_cal_db())
        if _cal.exists():
            _cc = _connect_ro(_cal, timeout=10)
            try:
                _rows = _cc.execute("SELECT date FROM %s WHERE is_trading_day=1" % _CAL_TBL).fetchall()
            finally:
                _cc.close()
            for _r in _rows:
                _d = str(_r[0])
                _dayset.add(_d if "-" in _d else "%s-%s-%s" % (_d[:4], _d[4:6], _d[6:8]))
    except Exception:
        pass
    if not _dayset:
        # 回退：原 bars 扫表逻辑（★2026-09-24 cwd 相对路径 → _bars_db_paths()；
        # ★2026-10-04 G-a 改走 _connect_ro，必须看到增量库最新已提交日）
        for _p in _bars_db_paths():
            try:
                con = _connect_ro(_p, timeout=3)
                _dayset.update(r[0] for r in con.execute("SELECT DISTINCT date FROM daily_bar").fetchall())
                con.close()
            except Exception:
                continue
    days = sorted(d for d in _dayset if d)
    _trade_days_cache.update({"ts": _now, "ver": _ver, "days": days})
    return days


def backtest_default_range(days: list = None) -> dict:
    """回测默认区间（数据日驱动；无交易日序列时 start/end 为 None，调用方回落引擎默认）。"""
    days = _trade_days() if days is None else list(days)
    if not days:
        return {"start": None, "end": None, "window_years": _BT_DEFAULT_YEARS,
                "source": "无交易日序列（bars 不可读）"}
    end = days[-1]
    try:
        cut = "%04d%s" % (int(str(end)[:4]) - _BT_DEFAULT_YEARS, str(end)[4:])
    except Exception:
        cut = days[0]
    start = next((d for d in days if d >= cut), days[0])
    return {"start": start, "end": end, "window_years": _BT_DEFAULT_YEARS,
            "source": "bars.db daily_bar 去重交易日（主库+增量库合并）"}


def ext_pool_status() -> dict:
    """外部因子池接入状态（只做存在性探测，不读大数据文件）。"""
    d = _EXT_POOL_DIR
    present = d.is_dir()
    missing = []
    if not present:
        missing = ["data/factorpool/"]
    else:
        for rel in ("output", "output/daily_scores", "output/health", "output/ui_data"):
            if not (d / rel).exists():
                missing.append("data/factorpool/" + rel)
    if not present:
        hint = ("外部因子池（供应商交付 data/factorpool/）未接入："
                "把因子池目录放到仓库根目录 data/factorpool/ 后，本面板自动出榜。")
    elif missing:
        hint = "外部因子池已接入，但缺少：" + "、".join(missing) + "（对应面板产出后自动出榜）"
    else:
        hint = "外部因子池已接入"
    # ══════════════════════════════════════════════════════════════════
    # ★R342 机器强因子池（machine_top01）**按件**探测（2026-10-10 修）
    #   缺陷（用户报障）：只探 `data/factorpool/` 目录是否存在 ⇒ 本机本地发布器会产出
    #   daily/manifest/health 三件，目录必然存在 ⇒ 此处恒报「外部因子池已接入」，
    #   决策页机器池卡在池恒空时把原因写成「外部因子池已接入，但当前无 ext_hits 共识
    #   top0.1% 命中（产出后自动入池）」。
    #   实测事实：`output/daily_scores/ext_hits_*.json` 是**供应商契约件**，
    #   **本仓/本机没有任何生产者**（`data/publish_factorpool.py` 只发布 daily/manifest/health；
    #   `factors/opportunities/pitch_track.py::append_machine_top01` 与 `risk/ext_review.py`
    #   都只读不写）⇒ 机器池结构性恒空，那句「产出后自动入池」永远不成立（假承诺）。
    #   这里逐件下发 `machine{ready,items[],conclusion,hint}`，页面只渲染不再自己编原因。
    # ══════════════════════════════════════════════════════════════════
    _msr = d / "output" / "daily_scores"

    def _newest(pat: str):
        try:
            _fs = sorted(_msr.glob(pat), key=lambda p: p.stat().st_mtime)
        except Exception:
            _fs = []
        return _fs[-1] if _fs else None

    _vend = _newest("ext_hits_*.json")
    _daily = _newest("daily_*.csv")
    _lcon = _newest("machine_consensus_*.json")
    _rk_cols = 0
    if _daily is not None:
        try:
            with _daily.open(encoding="utf-8") as _fh:
                _rk_cols = sum(1 for c in _fh.readline().split(",") if c.strip().endswith("_rank"))
        except Exception:
            _rk_cols = 0
    _items = [
        {"label": "供应商输入件", "pattern": "output/daily_scores/ext_hits_*.json",
         "present": _vend is not None,
         "note": ("已交付 " + _vend.name) if _vend is not None else
                 "未交付（供应商契约件；本机 data/publish_factorpool.py 只发布 daily/manifest/health，不产出此件）"},
        {"label": "本地日榜（本地因子 rank）", "pattern": "output/daily_scores/daily_*.csv",
         "present": _daily is not None,
         "note": (f"{_daily.name} · {_rk_cols} 个因子 rank 列") if _daily is not None else
                 "未产出（跑 .venv\\Scripts\\python.exe data\\publish_factorpool.py）"},
        {"label": "本地共识回退件（可选口径）", "pattern": "output/daily_scores/machine_consensus_*.json",
         "present": _lcon is not None,
         "note": ("已生成 " + _lcon.name) if _lcon is not None else
                 "未生成（可选通道：需先定本地口径，见 docs/数据边界全量明细.md「机器强因子池」）"},
    ]
    if _vend is not None:
        _mcn = "机器池输入件已就绪（供应商口径 " + _vend.name + "）"
        _mht = ""
    elif _lcon is not None:
        _mcn = "机器池输入件已就绪（本地口径 " + _lcon.name + "）"
        _mht = "供应商件到位后自动优先供应商口径（本机回退不覆盖）"
    else:
        _mcn = "机器池不会自动入池：输入件 ext_hits_*.json 本机无人产出（目录存在 ≠ 输入件存在）"
        _mht = ("二选一：① 接入供应商交付件 output/daily_scores/ext_hits_*.json；"
                "② 启用本地口径（本地因子 rank 共识，需先定口径名与阈值；"
                "实测 2026-10-09 日榜仅 12 个本地因子 rank 列、按既有引擎口径"
                "（hits≥6 且有效权重和≥5）今日 0 只）")
    machine = {"pool": "machine_top01", "ready": bool(_vend is not None or _lcon is not None),
               "vendor_present": _vend is not None, "items": _items,
               "conclusion": _mcn, "hint": _mht,
               "consumer": "factors/opportunities/pitch_track.py::append_machine_top01"}
    return {"present": present, "dir": "data/factorpool", "missing": missing, "hint": hint,
            "machine": machine}


# ══════════════════════════════════════════════════════════════════
# ★2026-09-14：内部因子池（factors/pool/registry → data/cache/factor_pool.db）
#   外部供应商因子池（data/factorpool/）未接入时，因子页以内部注册表为数据源。
#   只呈现真实入池元数据（状态/族/类型/评分），不虚构 ICIR / 相关性。
# ══════════════════════════════════════════════════════════════════
_FACTOR_POOL_DB = BASE / "data" / "cache" / "factor_pool.db"
#: 池状态 → 前端中文（**必须与 pool 的语义一致**，别把准入档说成"有效"）
_INREPO_STATUS_CN = {
    "active": "有效",
    # ★2026-10-05 修：原把 monitoring 也映射成「有效」—— 而 monitoring 是因子链**准入档**
    #   （六门全过但只作低权重参考、**不产生买入指令**，升 active 须人工裁决）。
    #   映射成"有效"会让页面高估其可用性，与本仓"入池 ≠ 可用"的铁律直接冲突。
    "monitoring": "监控（低权重参考）",
    "candidate": "候选",
    "evaluating": "评估中",
    "needs_extra": "实现/数据未收敛（冻结）",
    "retired": "失效",
}
_INREPO_KIND_CN = {"cross_sectional": "横截面", "time_series": "时序"}


def _inrepo_factors() -> list:
    """内部因子池全量（读取失败返回 []，零副作用）。"""
    if not _FACTOR_POOL_DB.exists():
        return []
    try:
        con = _connect_ro(_FACTOR_POOL_DB, timeout=3)
        keys = ("name", "family", "kind", "source", "freq", "direction", "status",
                "score", "added_at", "last_eval_at", "last_eval_detail", "note", "locked")
        rows = con.execute(
            "SELECT name, family, kind, source, freq, direction, status, score, "
            "added_at, last_eval_at, last_eval_detail, note, locked FROM factors").fetchall()
        con.close()
    except Exception:
        return []
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        try:
            detail = json.loads(d.get("last_eval_detail") or "{}") or {}
        except Exception:
            detail = {}
        icir = detail.get("icir120")
        if icir is None:
            icir = detail.get("ic_h1")
        if icir is None:
            icir = (detail.get("ic") or {}).get("icir")   # validation/evaluate_alpha191 的嵌套 schema
        _rank_ic = detail.get("rank_ic_mean")
        if _rank_ic is None:
            _rank_ic = (detail.get("ic") or {}).get("rank_ic_mean")
        _layer = detail.get("layer") or {}
        _evaluated = d["score"] is not None
        _raw = str(d["status"])
        _status_cn = ("数据不足（待评估）" if (_raw == "candidate" and not _evaluated)
                      else _INREPO_STATUS_CN.get(_raw, _raw))
        out.append({
            "name": d["name"], "code": d["name"], "name_cn": d["name"],
            "family": d["family"] or "其他", "category": d["family"] or "其他",
            "kind": d["kind"], "source": d["source"] or "", "freq": d["freq"] or "",
            "direction": d["direction"], "raw_status": d["status"],
            "status": _status_cn,
            "score": d["score"], "added_at": d["added_at"],
            "last_eval_at": d["last_eval_at"], "note": d["note"] or "",
            "locked": bool(d["locked"]), "evaluated": _evaluated,
            "icir_60": icir, "icir120": icir, "t120": None,
            "rank_ic_mean": _rank_ic,
            "ic_win_rate": (detail.get("ic") or {}).get("ic_win_rate"),
            "n_months": (detail.get("ic") or {}).get("n_months"),
            "ls_t": _layer.get("ls_t"),
            "verdict": detail.get("verdict") or (detail.get("scorecard") or {}).get("verdict"),
            "icir120_chg": None,
        })
    # 已评估优先（分数高在前），其余按族/名称
    out.sort(key=lambda f: (0 if f["evaluated"] else 1,
                            -(f["score"] or 0), f["family"], f["name"]))
    return out


def _inrepo_summary(factors: list = None) -> dict:
    fs = _inrepo_factors() if factors is None else factors
    by_kind, by_family, by_status = {}, {}, {}
    for f in fs:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
        by_family[f["family"]] = by_family.get(f["family"], 0) + 1
        by_status[f["status"]] = by_status.get(f["status"], 0) + 1
    n_eval = sum(1 for f in fs if f["evaluated"])
    note = (f"内部因子池已入池 {len(fs)} 个（横截面 {by_kind.get('cross_sectional', 0)} / "
            f"时序 {by_kind.get('time_series', 0)}）；已评估 {n_eval} 个。"
            f"来自 factors/pool/registry（data/cache/factor_pool.db）。"
            if fs else
            "内部因子池为空：先跑 python factors/pool/lifecycle.py "
            "--register-epu / --register-alpha191 入池。")
    return {"present": bool(fs), "n": len(fs), "n_evaluated": n_eval,
            "by_kind": by_kind, "by_family": by_family, "by_status": by_status,
            "kind_cn": _INREPO_KIND_CN, "db": "data/cache/factor_pool.db", "note": note}


def live_forward(force: bool = False) -> dict:
    """远期池实时：update_fwd 重算（无变化不写文件）+ 数据源状态
    ★2026-08-10 性能优化：缓存键 = 数据文件版本（mtime）——数据源不变则 1h 内直接命中
    （重算 2.3s 只发生一次；命中 0ms 不查库）"""
    now = time.time()
    ver = _bars_version()
    if not force and _fwd_cache["data"] is not None \
            and _fwd_cache.get("ver") == ver \
            and now - _fwd_cache["ts"] < 3600:
        return _fwd_cache["data"]
    try:
        from factors.opportunities.pitch_track import update_fwd, summary
        pool = update_fwd()
        s = summary()
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    # 数据源状态（仅在重算时查一次——★#102 双库合并探测最新交易日）
    # ★2026-08-13 #218：改用 DailyCache.latest_trade_date()（≥4000 只完整性门槛，
    #   残缺占位日回退上一完整日）——原裸 MAX(date) 会虚标 08-12（183 只 baostock 残缺）
    mx = None
    try:
        import sys as _sp4
        if str(BASE) not in _sp4.path:
            _sp4.path.insert(0, str(BASE))
        from data.cache import DailyCache
        mx = DailyCache().latest_trade_date()
    except Exception:
        mx = None
    if not mx:
        mx = None
        try:
            # ★2026-09-24：cwd 相对路径 → _bars_db_paths()（BASE/CACHE_DIR 锚定）
            # ★2026-10-04 G-a：MAX(date) 是"数据日"判据，必须看到增量库/主库最新已提交行 → _connect_ro
            for _p in _bars_db_paths():
                try:
                    con = _connect_ro(_p, timeout=3)
                    _m = con.execute("SELECT MAX(date) FROM daily_bar").fetchone()[0]
                    con.close()
                    if _m and (_m > (mx or "")):
                        mx = _m
                except Exception:
                    continue
        except Exception:
            pass
    out = {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "pool_ts": pool.get("ts", ""),
        "n_entries": len(pool.get("entries", [])),
        # 2026-09-15 显示层防御：任何非法 entry_date（'0000-00-00'/''/None）一律置空，
        #   前端渲染为占位「」避免历史脏数据在页面上显示 0000-00-00
        #   （数据层已由 pitch_track._recover_entry_dates/load_latest 修复，此处仅兜底）
        "entries": [({**e, "entry_date": (str(e.get("entry_date"))[:10]
                                         if str(e.get("entry_date") or "")[:2] in ("19", "20") else "")}
                     if isinstance(e, dict) else e) for e in pool.get("entries", [])],
        "summary": s,
        "bars_latest": mx,
        "note": f"数据源（bars.db）最新 {mx}；下一交易日收盘后 T+1 自动填充" if mx else "",
        "ext_pool": ext_pool_status(),
    }
    _fwd_cache.update({"ts": now, "data": out, "ver": ver})
    return out


def live_factors() -> dict:
    """因子池聚合：档案（或最新生成）+ 增强报告 + 拥挤度 + 裁决 + 各文件生成时间"""
    out = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "sources": {}}
    # 档案（★F3：glob 时间戳版优先；_2* 排除旧的 _h120/_h20 变体）
    arch_f = _latest_file("因子档案_2*.json", "output")
    if arch_f:
        try:
            out["archive"] = json.loads(arch_f.read_text(encoding="utf-8"))
            out["sources"]["archive"] = time.strftime("%Y-%m-%d %H:%M",
                                                      time.localtime(arch_f.stat().st_mtime))
        except Exception:
            pass
    # 增强报告
    enh = _read("factor_pool_report_enhanced_*.json", "report")
    if enh:
        out["enhanced"] = enh
        ef = _latest_file("factor_pool_report_enhanced_*.json", "report")
        out["sources"]["enhanced"] = time.strftime("%Y-%m-%d %H:%M",
                                                   time.localtime(ef.stat().st_mtime)) if ef else ""
    # 拥挤度（★F5：glob 时间戳版）
    crowd = _read("factor_crowding_*.json", "report")
    if crowd:
        out["crowding"] = crowd
    # 裁决
    verdict = _read("factor_pool_report_verdict_*.json", "report")
    if verdict:
        out["verdict"] = verdict
    # 基本面因子（★F5：glob 时间戳版）
    fund = _read("fundamental_factor_report_*.json", "report")
    if fund:
        out["fundamental"] = fund
    # 因子池报告（基础版固定名 factor_pool_report.json；enhanced/verdict 由各自 _read 独立读取，
    #   ★#357 勿用宽 glob 会错拿 enhanced/verdict 文件）
    fp = _read("factor_pool_report.json", "report")
    if fp:
        out["pool"] = fp
    # ★因子池回测全景（外包 60 因子全历史回测，2026-08-10 15:59 → 解析器 factor_pool_backtest.py）
    btf = _latest_file("factor_pool_backtest_*.json", "report")
    if btf:
        try:
            bt = json.loads(btf.read_text(encoding="utf-8"))
            st = bt.get("reports", {}).get("stats", {})
            out["backtest"] = {
                "ts": bt.get("ts", ""),
                "n_reports": st.get("n_reports", 0),
                "n_ok": st.get("n_ok", 0),
                "n_fail": st.get("n_fail", 0),
                "n_mono": st.get("n_mono", 0),
                "n_strong": st.get("n_strong", 0),
                "n_neg": st.get("n_neg", 0),
                "top": [{"factor": r["factor"], "cn": r.get("cn", ""), "icir": r["icir"],
                         "ls_sharpe": r.get("ls_sharpe"), "mono": r.get("mono")}
                        for r in sorted([x for x in bt.get("reports", {}).get("reports", [])
                                         if x.get("ok") and x.get("icir") and abs(x["icir"]) >= 0.5
                                         and x["factor"] not in {u["factor"] for u in bt.get("short_term", {}).get("future_func", [])}],
                                        key=lambda x: -abs(x["icir"]))[:8]],
                "leak": [u["factor"] for u in bt.get("short_term", {}).get("future_func", [])],
                "usable_event": [u["factor"] for u in bt.get("short_term", {}).get("usable", [])],
                "fund_top": [{"factor": r["factor"], "hold": r["hold"], "icir": r["icir"]}
                             for r in bt.get("fundamental", {}).get("top", [])],
                "p2_sharpe": (bt.get("combo", {}).get("p2") or {}).get("main", {}).get("sharpe"),
            }
            out["sources"]["backtest"] = time.strftime("%Y-%m-%d %H:%M",
                                                       time.localtime(btf.stat().st_mtime))
        except Exception:
            pass
    # ★2026-10-05 整合关联：把「工厂」侧的因子链成绩单挂到因子页数据包（互链出口）
    try:
        out["chain"] = live_chain_digest()
    except Exception as e:                                       # noqa: BLE001
        out["chain"] = {"available": False, "error": f"{type(e).__name__}: {e}"[:120]}
    return out


def live_audit() -> dict:
    """数据审计实时（report/data_audit_report_*.json 最新——时间戳文件名，写保护免疫）"""
    f = _latest_file("data_audit_report_*.json", "report")
    if f:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            d["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f.stat().st_mtime))
            d["file"] = f.name
            return d
        except Exception:
            pass
    return {"ok": False, "error": "审计文件缺失"}


def live_opp(lite: bool = False) -> dict:
    """机会池全量（★F5：Python 端预打双轨标记 track=科技/价值，JS 端纯渲染）"""
    d = _read("opp_pool_*.json")
    if not d:
        return {"ok": False, "error": "opp_pool 未生成"}
    # ★2026-09-24：_read() 返回 _READ_CACHE 里的**同一对象**——原实现在它上面 append「系统建议」
    #   补位条目并逐条打标（in_pitch/down_type/track/suggested），等于把缓存里的原始文件数据
    #   就地改写成业务视图；任何按原始语义读同一缓存的消费方（live_strong_hits 的 in_pool、
    #   live_validation 的 _opp_cnt）看到的都是改写后版本，ThreadingHTTPServer 下并发写同一
    #   列表也无锁保护。→ 逐条浅拷贝（只改顶层字段、嵌套值不写，故不必深拷贝 1.7MB）。
    ops = [dict(o) for o in d.get("opportunities", [])]
    # ★2026-08-12 百轮#74 修复：in_pitch 标记（第 45 轮功能——scan 从未写该字段，
    #   机会池"✅ 审批"绿标一直失效）→ live_opp 响应时按 pitch 列表补标
    # ★2026-08-12 百轮#75：改用 pitch_v2（过滤后）——与 Pitch 展示一致（opp_pool 原始未过滤 11 vs 展示 10）
    try:
        _pv = _read("pitch_v2_*.json")
        _pcodes = {p.get("code") for p in _pv.get("pitch", [])} if _pv else \
                  {p.get("code") for p in d.get("pitch", [])}
        for o in ops:
            o["in_pitch"] = o.get("code") in _pcodes
    except Exception:
        pass
    # ★2026-08-12 百轮#103：降权类型标记（实盘裁决体系落池——浏览机会池即知哪些类型降权）
    #   按 otype_name 匹配 down_warn label（短线情绪/价值重估 → 🔻 降权提示中）
    try:
        _dwl = {x["label"] for x in ((live_validation().get("diagnosis") or {}).get("down_warn") or [])}
        for o in ops:
            _otn = o.get("otype_name") or ""
            o["down_type"] = _otn if _otn in _dwl else None
    except Exception:
        pass
    cards = {}
    try:
        cf = _latest_file("策略标注卡片*.json", "output")
        if cf:
            cd = json.loads(cf.read_text(encoding="utf-8"))
            if isinstance(cd, dict):
                cd = cd.get("cards", [])
            for c in cd:
                if isinstance(c, dict) and c.get("id"):
                    cards[c["id"]] = c
    except Exception:
        pass
    # 双轨标记（复用 stock_check._is_tech：行业白名单 + 创业板/科创板）
    try:
        import sys as _s
        if str(BASE) not in _s.path:
            _s.path.insert(0, str(BASE))
        from factors.opportunities.stock_check import _is_tech
        for o in ops:
            o["track"] = "科技" if _is_tech(o.get("code", ""), o.get("industry", "")) else "价值"
    except Exception:
        for o in ops:
            o["track"] = "价值"
    # 摘要
    # ★2026-08-14 #423 修复：stats 口径与 opportunities 一致——原 d.get("stats") 是"扫描候选"564 只
    #   （阈值筛选前），而 opportunities 是"筛选后入池"449 只 → 前端类型统计条数字与标题 449 对不上
    #   （用户"机会分类改没了"的观感根因）。改用 opportunities 实算 otype 分布。
    from collections import Counter as _Counter
    # ★2026-08-14 stats 排除 suggest 补位（系统建议非机会类型，不混入类型分布统计）
    stats = dict(_Counter(o.get("otype") for o in ops
                          if o.get("otype") and o.get("otype") != "suggest"))
    n_tech = sum(1 for o in ops if o.get("track") == "科技")
    n_value = sum(1 for o in ops if o.get("track") == "价值")
    # ★F5：总览摘要数据（gate 闸门/审计/择时——JS 端重建 overview 用）
    overview = {}
    try:
        ds = _read("daily_signal_*.json", "output")   # ★2026-08-10 时间戳版 glob（固定名被锁）
        af = _latest_file("data_audit_report_*.json", "report")
        da = json.loads(af.read_text(encoding="utf-8")) if af else {}
        overview = {
            "gate_ok": ds.get("gate", {}).get("ok", True),
            "gate_reason": ds.get("gate", {}).get("reason", ""),
            "audit_blocked": da.get("blocked", False),
            "audit_block_reason": da.get("block_reason", ""),
            "audit_health": da.get("health", 0),
            "audit_pass": da.get("n_pass", 0),
            "audit_fail": da.get("n_fail", 0),
            "regime_cn": {"strong_uptrend": "强势上行", "uptrend": "上行", "choppy": "震荡",
                          "downtrend": "下行", "strong_downtrend": "深度下行"}.get(
                              ds.get("regime_label", ""), ds.get("regime_label", "—")),
            "regime_level": {"full": "满仓", "half": "减仓", "exit": "离场"}.get(
                ds.get("regime_level", ""), "—"),
            "regime_cash": ds.get("regime_cash_ratio", 0),
            "n_passed": ds.get("n_passed", "—"),
            "advice": str(ds.get("advice", "—"))[:60],
        }
    except Exception:
        pass
    # ★2026-08-11 百轮#46：Pitch 一致性——机会池页展示的 pitch 用 pitch_v2（已过持有期过滤），
    #   与 Pitch 决策台同源（opp_pool.pitch 11 只未过滤 vs pitch_v2 10 只会让两页数字不一致）
    pitch_show = d.get("pitch", [])
    try:
        _pv = _read("pitch_v2_*.json")
        if _pv and _pv.get("pitch"):
            pitch_show = _pv.get("pitch")
    except Exception:
        pass
    # ★2026-08-12 用户需求#180：系统建议标记 + 补位——daily_signal 的 hold_plan（策略决策池 20 只）
    #   与 scan 触发信号（196 只）是两条管线，建议里不在机会池的补进来（📌 建议标记），
    #   用户机会池一屏看全系统建议
    n_suggested = 0
    try:
        _sdg = _read("daily_signal_*.json", "output")
        _holds = _sdg.get("hold_plan") or []
        if _holds:
            _hmap = {x.get("code"): x for x in _holds}
            _have = {o.get("code") for o in ops}
            for o in ops:
                if o.get("code") in _hmap:
                    o["suggested"] = True
                    n_suggested += 1
            for _c, _h in _hmap.items():
                if _c not in _have:
                    # ★2026-08-14 补位条目标记修复：otype 用 "suggest"（非有效机会类型），
                    #   避免 stats 类型分布统计出"今日信号"8 条污染（用户"机会分类"观感）；
                    #   前端按 suggested=True 显示"系统建议"标记，不混入正常机会统计
                    ops.append({"code": _c, "name": _h.get("name") or _c, "otype": "suggest",
                                "score": None, "suggested": True, "track": "价值",
                                "note": "系统建议（策略决策池）", "industry": ""})
                    _have.add(_c)
                    n_suggested += 1
    except Exception:
        pass
    # ★2026-09-24：同一 glob 原求值两次（每次两遍 glob + 全量 stat 排序）→ 只取一次
    _opp_f = _latest_file("opp_pool_*.json")
    out = {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": d.get("date", ""),
        "n": d.get("n", len(ops)),
        "n_suggested": n_suggested,
        "thresholds": d.get("thresholds", {}),
        "stats": stats,
        "n_tech": n_tech, "n_value": n_value,
        "opportunities": ops,
        "pitch": pitch_show,
        "cards": cards,
        "overview": overview,
        "file": _opp_f.name if _opp_f else "",
    }
    if lite:
        # ·★2026-10-07 R6：只发列表/轮询/导航需要的字段（opt-in，默认行为不变）。
        #   `factor_eff`（44.7%）与 `evidence`（17.3%）只在展开时才渲染 ⇒ 从投影里去掉；
        #   `thresholds/stats/pitch` 供机会池页的统计块用，导航与轮询不需要 ⇒ 一并去掉。
        #   响应里**显式声明**自己是被裁剪过的（`lite`/`dropped_fields`），免得消费方误以为字段缺失=无数据。
        out["opportunities"] = [{k: o[k] for k in _OPP_LITE_ROW_KEYS if k in o} for o in ops]
        for _k in ("thresholds", "stats", "pitch"):
            out.pop(_k, None)
        out["lite"] = True
        out["dropped_fields"] = ["factor_eff", "evidence", "factors", "thresholds", "stats", "pitch"]
    return out


def live_watch() -> dict:
    """观察池三层（output/pool_layers_*.json 最新，★U1-3 固定名被锁改 glob）
    ★2026-08-12 百轮#103：decision 层加 down_type 降权标记（实盘裁决体系落池）"""
    d = _read("pool_layers_*.json", "output")
    # 降权类型标记（按 otype 匹配 down_warn label）
    try:
        _dwl = {x["label"] for x in ((live_validation().get("diagnosis") or {}).get("down_warn") or [])}
        for _layer in ("watch", "candidate", "decision"):
            for it in d.get(_layer, []):
                _otn = it.get("otype_name") or it.get("otype") or ""
                it["down_type"] = _otn if _otn in _dwl else None
    except Exception:
        pass
    return {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": d.get("date", ""),
        "capital": d.get("capital", ""),
        "regime_cash": d.get("regime_cash", ""),
        "n_watch": len(d.get("watch", [])), "n_candidate": len(d.get("candidate", [])),
        "n_decision": len(d.get("decision", [])),
        "watch": d.get("watch", []), "candidate": d.get("candidate", []),
        "decision": d.get("decision", []),
        "rules": d.get("rules", {}),
    }


def live_holdings() -> dict:
    """持有池聚合：组合风控 + 模拟盘双轨 + 今日清单 + 真实持仓 + ★止盈状态（2026-08-11 百轮#4）"""
    pr = _read("position_risk_*.json", "report")   # ★2026-08-11 百轮#11 时间戳版 glob（固定名被锁）
    st = _read("sim_tracks*.json")   # ★#357 时间戳 glob（固定名 sim_tracks.json 是 08-09 旧文件，读它=3 天滞后）
    ds = _read("daily_signal_*.json", "output")   # ★2026-08-10 时间戳版 glob
    tp = _read("take_profit_signals_*.json")      # ★2026-08-11 止盈引擎（持仓止盈状态）
    sa = _read("stop_alerts_*.json")              # ★2026-08-11 止损预警（池级监测）
    pf = {}
    try:
        import sys as _s
        if str(BASE) not in _s.path:
            _s.path.insert(0, str(BASE))
        from strategy.portfolio import _load
        pf = _load()
    except Exception:
        pass
    # ★止盈状态挂到持仓条目（按 code 匹配）
    tp_map = {}
    if tp and isinstance(tp.get("positions"), list):
        for _s2 in tp["positions"]:
            tp_map[_s2.get("code")] = _s2
    for _p in pf.get("positions", []):
        _t = tp_map.get(_p.get("code"))
        if _t:
            _p["take_profit"] = _t
    # ★2026-08-12 百轮后#116：持仓降权类型标注（#104 复盘发现 3/4 持仓属降权提示类型——
    #   持仓页显示"所持类型降权观察中"，提醒持有者理解类型状态；降权针对新审批从严）
    try:
        _vt = live_validation().get("diagnosis") or {}
        _type_map = {t.get("otype"): t for t in _vt.get("by_type") or []}
        _down_set = {t.get("otype") for t in _vt.get("by_type") or [] if t.get("action") == "降权提示"}
        # 远期池补 otype（tech 线持仓 portfolio 可能无类型字段）
        _pool_map = {}
        _pool0 = _read("pitch_track_pool_*.json", "logs")
        if _pool0:
            for _e in _pool0.get("entries", []):
                if _e.get("code") and _e.get("otype"):
                    _pool_map[_e["code"]] = _e["otype"]
        for _p in pf.get("positions", []):
            _ot = _p.get("otype") or _pool_map.get(_p.get("code"))
            _p["otype"] = _ot
            _ti = _type_map.get(_ot)
            _p["otype_name"] = (_ti or {}).get("label")
            if _ot in _down_set:
                _p["down_type"] = (_ti or {}).get("label") or _ot
    except Exception:
        pass
    # ★2026-08-12 百轮后#119：持仓名称/行业补全（portfolio 无 name/industry 字段——
    #   stock_basic 匹配；名称缺失曾导致持仓显示为裸 code）
    try:
        # ★2026-09-24：cwd 相对路径 → _cache_db（BASE/CACHE_DIR 锚定；非仓库根时原实现硬失败）
        # ★2026-10-04 G-a：stock_basic.db 名表读路径（生产库）→ _connect_ro（守卫后 mode=ro）
        _con = _connect_ro(_cache_db('stock_basic.db'), timeout=3)
        for _p in pf.get("positions", []):
            _c = _p.get("code", "")
            if not _p.get("name") or _p["name"] == _c:
                _r = _con.execute("SELECT name, industry FROM stock_basic WHERE code=?", (_c,)).fetchone()
                if _r:
                    _p["name"] = _r[0] or _c
                    _p["industry"] = _r[1]
        _con.close()
    except Exception:
        pass
    # ══════════════════════════════════════════════════════════════════
    # ★2026-10-04 修（C1/HIGH-3：同一响应内 4 个互相矛盾的持仓计数 + 重复 exit 记录）
    #   实测修前（D:\DEEPSEEK\_verify\audit_reports\db_page_mapping.md HIGH-3，2026-10-04 15:2x）：
    #     portfolio.n_holding=4 / len(positions)=7 / perf.n_pos=5 / pnl.n_holdings=4 /
    #     position_risk.n_holdings=6；positions 里 002902.SZ(status=exit) **重复两条**
    #     （logs/portfolio_20261004_110849.json 第 2/7 条，exit.date 分别 2026-09-15 / 2026-10-04）；
    #     风控矩阵 position_risk.per_stock 还在评估已清仓的 002902.SZ（与超限 600177.SH）。
    #   口径统一（**单一真源**）：本函数内所有 n_* 一律从下面这份去重后的持仓集合派生——
    #     ① 终态记录（status=exit/closed/sold）**出表**：进 pf["exited"]，同一 code 只留一条
    #        （取 exit.date 最新者）。原实现把它们留在 positions 里，导致 len(positions)=7 与
    #        n_holding=4 自相矛盾，且"已卖出"标的仍出现在持仓/风控展示里；
    #     ② 活跃记录按 code 去重（holding 优先于 over_limit）：同一 code 多状态时只留一条；
    #     ③ position_risk 只统计 status=='holding'（已清仓不进风控矩阵）。
    #   为什么在 deck 层修而不是改产出方：写盘方 strategy/portfolio.py 与 logs/portfolio_*.json
    #     历史数据不在本任务写入范围（logs 由交易流程写），而**页面口径的真源就是这个函数**。
    # ══════════════════════════════════════════════════════════════════
    _COUNTS_SRC = ("logs/portfolio_*.json（最新）→ strategy.portfolio._load() → "
                   "终态出表 + 按 code 去重（live_holdings 单一真源）")
    _TERMINAL_ST = ("exit", "closed", "sold", "cleared")
    _pos_raw = list(pf.get("positions") or [])
    _n_raw_pos = len(_pos_raw)
    try:
        def _exit_date(_p):
            _e = _p.get("exit")
            return str((_e.get("date") if isinstance(_e, dict) else "") or _p.get("exit_date") or "")
        _active, _seen_codes, _exited = [], set(), {}
        for _p in _pos_raw:
            _c = str(_p.get("code") or "")
            if not _c:
                continue
            if str(_p.get("status") or "") in _TERMINAL_ST:
                _old = _exited.get(_c)
                if _old is None or _exit_date(_p) >= _exit_date(_old):
                    _exited[_c] = _p            # 同 code 只留 exit 日期最新的一条
                continue
            if _c in _seen_codes:               # 同一 code 多条活跃记录 → 只留首条
                continue
            _seen_codes.add(_c)
            _active.append(_p)
        pf["positions"] = _active
        pf["exited"] = list(_exited.values())   # 终态记录（已出表，去重后；供审计/历史展示）
        pf["_held"] = [p for p in _active if p.get("status") == "holding"]
        pf["_over"] = [p for p in _active if p.get("status") == "over_limit"]
        pf["n_holding"] = len(pf["_held"])
        pf["n_over_limit"] = len(pf["_over"])
        pf["n_active"] = len(_active)
        pf["n_exit"] = len(pf["exited"])
        pf["counts_source"] = _COUNTS_SRC
        # 去重审计（页面/报告可自查"为什么是这些数"）：原始条数 → 出表几条、去重几条
        pf["dedup"] = {"raw_positions": _n_raw_pos, "n_active": len(_active),
                       "n_exited_unique": len(pf["exited"]),
                       "dropped_terminal": _n_raw_pos - len(_active) - len(pf["exited"]),
                       "note": "exit/closed 记录出表（同 code 留最新 exit 日期一条）；活跃按 code 去重"}
    except Exception:
        pf.setdefault("_held", [p for p in pf.get("positions", []) if p.get("status") == "holding"])
        pf.setdefault("_over", [p for p in pf.get("positions", []) if p.get("status") == "over_limit"])
    # ★2026-08-11 百轮#38：盈亏总览（持仓有 entry_price 才能算；缺失尝试回填）
    pnl = portfolio_pnl()
    # ★2026-08-12 百轮后#119：行业敞口（持仓行业分布——集中度风险可视化；Pitch 候选分布对照）
    # ★2026-10-04 修（C1 口径联动）：只统计**真实持仓 holding**（与 pnl.n_holdings 同口径）——
    #   live_patch.js:412 用 pnl.n_holdings 当分母算占比，原实现把 exit/over_limit 也计进来
    #   ⇒ 占比合计可 >100%、且含已清仓标的（已清仓不该出现在"我的行业敞口"）。
    # ★2026-10-09 R333 修（CHANGELOG O-2「持仓页行业敞口恒为空/恒未知」）：上面那次
    #   stock_basic 补全拿到的 industry **实测全表为空串**（非空 0 / 5904 行）⇒ 旧实现 100% 落「未知」。
    #   这里对仍未归类的持仓补一次 **PIT 申万**（data/industry_asof.py；口径同
    #   risk/portfolio_attribution.py 与 risk/position_monitor.py），仍查不到才记「未归类」。
    _ind_expo = {}
    try:
        _held = list(pf.get("_held") or [])
        _missing = [_p.get("code") for _p in _held if not _p.get("industry") and _p.get("code")]
        if _missing:
            try:
                from data.industry_asof import resolve_industry
                _pit = resolve_industry(_missing, pf.get("date"))
                for _p in _held:
                    _c = _p.get("code")
                    if _c in _pit and not _p.get("industry"):
                        _p["industry"] = _pit[_c]      # 持仓表与 industry_exposure 共用同一标签
                        _p["industry_source"] = "pit_sw"
            except Exception:
                pass
        for _p in _held:
            _ind = _p.get("industry") or "未归类"
            _ind_expo[_ind] = _ind_expo.get(_ind, 0) + 1
    except Exception:
        pass
    # ★2026-08-11 百轮#40：组合绩效（净值曲线 + 回撤 + 交易统计）
    perf = portfolio_perf()
    # ★2026-08-12 百轮后#124：pnl 由 portfolio_pnl() 独立 _load() 原始文件（name=裸 code）——
    #   用补全后的 pf 同步修正 pnl.rows 的 name（#119 补全只作用于 pf 内存副本）
    try:
        _name_map = {_p.get("code"): (_p.get("name") or _p.get("code")) for _p in pf.get("positions", [])}
        for _r in (pnl or {}).get("rows", []):
            _n = _name_map.get(_r.get("code"))
            if _n and _n != _r.get("code"):
                _r["name"] = _n
    except Exception:
        pass
    # ★#354 数据流通：pnl.rows 的 last_price/ret 回填到 pf.positions——持仓卡直接用现价
    #   （原 pf 原始 JSON 无 last_price 字段，前端持仓卡"现价"永远 —，盈亏/现价不通）
    try:
        _prow = {_r.get("code"): _r for _r in (pnl or {}).get("rows", [])}
        for _p in pf.get("positions", []):
            _pr = _prow.get(_p.get("code"))
            if _pr:
                if _pr.get("last_price") is not None:
                    _p["last_price"] = _pr["last_price"]
                if _pr.get("ret") is not None:
                    _p["ret"] = _pr["ret"]
                if _pr.get("price_src"):
                    _p["price_src"] = _pr["price_src"]
    except Exception:
        pass
    # ★2026-08-14 持仓页超限透明：over_limit 记录（超 5 只纪律拒绝）与 holding 分离——
    #   前端 KPI 只数 holding，over_limit 单独列"超限待处理"（原混在一起显示 6/5 且无标注）
    # ★2026-10-04 修（C1）：_held/_over/n_holding/n_over_limit 已在上面「单一真源」块派生
    #   （旧实现在这里从 pf["positions"] 重算一遍 → 两处口径易漂移）；此处只取回本地名。
    _held = pf.get("_held") or []
    _over = pf.get("_over") or []
    # ★2026-08-14 效率优化：stop_alerts 全池监测（114 条）仅持仓页使用其中持仓相关几条——
    #   裁剪为持仓相关条目（前端只用这些），payload 130KB→小，且语义聚焦"我的持仓预警"
    try:
        _held_codes = {p.get("code") for p in _held}
        if isinstance(sa, dict) and isinstance(sa.get("entries"), list):
            sa = dict(sa)
            sa["entries"] = [e for e in sa["entries"] if e.get("code") in _held_codes]
    except Exception:
        pass
    # ══════════════════════════════════════════════════════════════════
    # ★2026-10-04 修（C1-②③：所有 n_* 同源 + 已清仓不进风控矩阵）
    #   ① position_risk（report/position_risk_*.json，生产者是风控脚本）实测含 6 条 per_stock：
    #      4 只 holding + 超限 600177.SH + **已清仓的 002902.SZ** —— 风控矩阵在评估一个已卖出标的，
    #      且 n_holdings=6 与页面 KPI 的 4 自相矛盾（control.html:616 / live_patch.js:372 直接显示它）。
    #      修：只保留上面「单一真源」里的 holding，并写明 scope；被剔除的行留在 per_stock_dropped 里可审计。
    #   ② pnl/perf 两个兄弟块各自 _load() 了原始文件，计数口径与 portfolio 不同 → 统一改写为
    #      同一份 canonical 计数（并显式标注 scope），页面不再看到互相矛盾的数字。
    #   ③ 浅拷贝 pr：position_risk 来自 _read 的**进程级 mtime 缓存**，直接在缓存对象上删行会
    #      污染后续请求（价格叠加那步是就地写字段，删除是结构性变更，必须拷副本）。
    # ══════════════════════════════════════════════════════════════════
    _n_hold = len(_held)
    _n_active = len(pf.get("positions") or [])
    _n_over = len(_over)
    _n_exit = len(pf.get("exited") or [])
    _hold_codes = {p.get("code") for p in _held}
    try:
        if isinstance(pr, dict):
            _pr_ps = [dict(r) for r in (pr.get("per_stock") or [])]      # 行级浅拷贝（隔离 _read 缓存）
            _ps_keep = [r for r in _pr_ps if r.get("code") in _hold_codes]
            pr = dict(pr)
            pr["per_stock_dropped"] = [
                {"code": r.get("code"), "reason": "非 holding（已清仓/超限不入风控矩阵）"}
                for r in _pr_ps if r.get("code") not in _hold_codes]
            pr["per_stock"] = _ps_keep
            pr["n_holdings"] = len(_ps_keep)
            pr["n_holdings_scope"] = "status=='holding'（已清仓/超限不进风控矩阵）"
            pr["counts_source"] = _COUNTS_SRC
    except Exception:
        pass
    try:
        if isinstance(pnl, dict):
            pnl["n_holdings"] = _n_hold                     # portfolio_pnl() 自身口径已是 holding（保一致）
            pnl["n_holdings_scope"] = "status=='holding'"
            pnl["n_over_limit"] = _n_over
            pnl["counts_source"] = _COUNTS_SRC
    except Exception:
        pass
    try:
        if isinstance(perf, dict):
            # 净值曲线口径 = holding + over_limit（两者都有真实持仓价序列）→ n_pos 保留该口径，
            # 但把 holding-only 的计数一并给出，两个数字都能对上游定义（不再是无解释的矛盾）
            perf["n_pos"] = _n_active
            perf["n_pos_scope"] = "status in ('holding','over_limit')（净值曲线所用持仓集合）"
            perf["n_holding"] = _n_hold
            perf["counts_source"] = _COUNTS_SRC
    except Exception:
        pass
    _counts = {
        "source": _COUNTS_SRC,
        "n_holding": _n_hold,          # 真实持仓（status=='holding'）
        "n_over_limit": _n_over,       # 超 5 只纪律拒绝、独立展示的待处理记录
        "n_active": _n_active,         # holding + over_limit（= len(portfolio.positions)，已去重）
        "n_exit": _n_exit,             # 终态记录（已出表，按 code 去重，见 portfolio.exited）
        "n_positions_raw": _n_raw_pos, # 原始文件条数（修前 len(positions)=7 的来源）
        "definitions": {
            "n_holding": "status=='holding'（KPI/盈亏/风控矩阵共用）",
            "n_active": "holding + over_limit（持仓页 positions 数组长度）",
            "perf.n_pos": "同 n_active（净值曲线含超限待处理）",
            "n_exit": "status in ('exit','closed','sold','cleared')，同 code 只留最新 exit 日期一条",
        },
    }
    # ★2026-09-16 持仓「现价」统一为**盘中快照**（用户要求：现价不要用每日盘后收盘价）
    #   portfolio_pnl() 已把实时价写进 pnl.rows/pf.positions（见上 #354 回填）；
    #   这里再把 position_risk.per_stock[].close（盘后日线，实测可能滞后数日）叠加一份实时价，
    #   前端持仓/风控表都显示 price，同时保留 close 供 vol20/atr 等历史指标对照。
    _px_snap = {"src": "", "n": 0, "want": 0, "err": None, "market_open": _market_open_now()}
    try:
        _codes = [p.get("code") for p in (pf.get("positions") or []) if p.get("code")]
        _uniq = []
        for _c in _codes:                       # 去重：portfolio 里同一代码可能同时有 holding/exit 记录
            _k = str(_c).split(".")[0]
            if _k and _k not in _uniq:
                _uniq.append(_k)
        _codes = _uniq
        _px = _spot_quotes(_codes)
        _px_snap.update({"src": _spot_cache.get("src") or "", "n": len(_px),
                         "want": len(_codes), "err": _spot_cache.get("err")})
        _hit = 0
        for _row in ((pr or {}).get("per_stock") or []):
            _q = _px.get(str(_row.get("code") or "").split(".")[0]) or {}
            if _q.get("price"):
                _row["price"] = _q["price"]
                _row["price_src"] = "realtime"
                _row["quote_pct"] = _q.get("pct")
                _row["quote_time"] = _q.get("time")
                # 距 50 日线 / 60 日回撤等指标若要按实时价重算，历史均线仍来自日线（口径不混）
                _hit += 1
        _px_snap["n_risk_overlaid"] = _hit
    except Exception as _e:
        _px_snap["err"] = str(_e)[:120]
    return {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        # ★#144 UI 联动补全：持仓页数据更新 toast（原无 date/file → 前端"数据已更新"提示失效）
        "date": (pnl or {}).get("date") or (pr or {}).get("date") or "",
        "file": (pnl or {}).get("file") or "",
        "price_snapshot": _px_snap,        # ★2026-09-16 快照溯源（源/只数/是否盘中/错误）
        # ★2026-10-04 修（C1）：持仓计数**唯一口径表**（页面/报告直接引用，不再各自 _load 后各算一套）
        "counts": _counts,
        "counts_source": _COUNTS_SRC,
        "position_risk": pr,
        "sim_tracks": st,
        "daily_signal": ds,
        "portfolio": pf,
        "pnl": pnl,           # ★2026-08-11 百轮#38 持仓盈亏总览（组合/个股）
        "industry_exposure": _ind_expo,   # ★2026-08-12 百轮后#119 行业敞口（持仓分布）
        "perf": perf,         # ★2026-08-11 百轮#40 组合绩效（净值/回撤/交易统计）
        "take_profit": tp,   # ★2026-08-11 止盈信号总览（alerts 触发列表）
        "stop_alerts": sa,   # ★2026-08-11 止损预警（池级监测 triggered/near）
    }


def portfolio_pnl() -> dict:
    """★2026-08-11 百轮#38：持仓盈亏总览——每只持仓现价/成本/收益率/盈亏 + 组合汇总
    entry_price 缺失（历史审批未记价）→ 尝试回填审批日收盘价并落盘"""
    import sys as _s
    if str(BASE) not in _s.path:
        _s.path.insert(0, str(BASE))
    try:
        from strategy.portfolio import _load, _save, _entry_price_of, _latest_close_of
        pf = _load()
    except Exception:
        return {"ok": False, "error": "portfolio 加载失败"}
    positions = [p for p in pf.get("positions", [])
                 if p.get("status") == "holding"]
    changed = False
    # ★2026-08-14 持仓页实时收益：盘中用实时行情源价，非交易时段/拉取失败自动回落日线最新收盘
    # ★2026-09-16 改为**按持仓代码清单**取盘中快照（_spot_quotes：腾讯主/新浪备，60s 缓存）：
    #   ① 不再要求 market_open —— 盘后/开盘前同样显示"最近一次盘中快照价"，
    #      而原实现非交易时段一律回落日线，日链未跑时价格可能滞后一天；
    #   ② 不再拉全市场快照（仅 5 只持仓也要走全市场分页/本地池，代价大且易失败）。
    _hold_codes = [p.get("code", "") for p in positions if p.get("code")]
    _px_map, _px_meta = {}, {}
    try:
        _px_map = _spot_quotes(_hold_codes)
        _px_meta = {"src": _spot_cache.get("src") or "", "err": _spot_cache.get("err"),
                    "n": len(_px_map), "want": len(_hold_codes)}
    except Exception as _e:
        _px_map, _px_meta = {}, {"err": str(_e)[:120], "n": 0, "want": len(_hold_codes)}
    rows, total_cost, total_val = [], 0.0, 0.0
    for p in positions:
        code = p.get("code", "")
        entry = p.get("entry_price")
        if entry is None:
            entry = _entry_price_of(code, p.get("entry_date", ""))
            if entry is not None:
                p["entry_price"] = entry
                changed = True
        # 盘中快照优先，否则日线最新收盘
        last = None
        _px_src = "daily"
        _q = _px_map.get(str(code).split(".")[0]) or {}
        if _q.get("price"):
            last = _q["price"]
            _px_src = "realtime"
        if last is None:
            last = _latest_close_of(code)
        ret = (last / entry - 1) if (entry and last) else None
        # 收益率基准：无股数 → 按 1 股等权展示（收益率即可，金额按 cost 或现值）
        cost = (p.get("cost") or entry) if entry else None
        val = cost * (1 + ret) if (cost and ret is not None) else None
        if cost:
            total_cost += cost
        if val:
            total_val += val
        rows.append({
            "code": code, "name": p.get("name", code),
            "entry_date": p.get("entry_date"), "entry_price": entry,
            "last_price": last, "ret": ret,
            "status": p.get("status"),
            "price_src": _px_src,   # ★2026-08-14 价格来源标注（realtime/daily）
            "quote_pct": _q.get("pct") if _px_src == "realtime" else None,
            "quote_time": _q.get("time") if _px_src == "realtime" else None,
            "quote_src": _q.get("src") if _px_src == "realtime" else None,
        })
    if changed:
        try:
            _save(pf)
        except Exception:
            pass
    total_ret = (total_val / total_cost - 1) if total_cost else None
    return {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "n_holdings": len(rows),
        "total_cost": round(total_cost, 2) if total_cost else None,
        "total_value": round(total_val, 2) if total_val else None,
        "total_ret": round(total_ret, 4) if total_ret is not None else None,
        # ★2026-09-16 快照溯源：页面可显示"盘中快照 腾讯 14:32 / 或 日线收盘"
        "price_snapshot": {
            "src": _px_meta.get("src") or ("daily" if not _px_map else ""),
            "market_open": _market_open_now(),
            "n_quotes": _px_meta.get("n", 0), "n_holdings": _px_meta.get("want", len(rows)),
            "err": _px_meta.get("err"),
        },
        "rows": rows,
    }


def live_tech() -> dict:
    """科技突破池全量（logs/tech_pitch_*.json 最新）"""
    d = _read("tech_pitch_*.json")
    if not d:
        return {"ok": False, "error": "tech_pitch 未生成"}
    # ★2026-09-24：同一 glob 原求值两次（每次两遍 glob + 全量 stat 排序）→ 只取一次
    _tp_f = _latest_file("tech_pitch_*.json")
    return {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "threshold": d.get("threshold", 62),
        "pool_date": d.get("pool_date", ""),
        "entries": d.get("entries", []),
        "new_codes": d.get("new_codes", []),
        "file": _tp_f.name if _tp_f else "",
    }


def live_pools() -> dict:
    """各池状态汇总（待处理面板数据源）"""
    pool = _read("opp_pool_*.json")
    pitch = _read("pitch_v2_*.json")
    tech = _read("tech_pitch_*.json")
    stop = _read("stop_alerts_*.json")
    track = _read("pitch_track_pool_*.json")
    # ★#347 持仓止损预警：只统计真实持仓（holding）的临近/触发——远期池全量监测（monitored 86 只）
    #   不是"我的持仓预警"，门户 KPI 应显示持仓维度（机器池/自动池自动止损止盈不在此提醒，#340 精神）
    held_trig = held_near = held_n = 0
    try:
        # ★2026-08-14 口径修复：只算真实持仓（holding），排除 over_limit（超 5 只纪律拒绝非持仓）
        #   （原 positions() 含 over_limit → 门户 KPI"持仓 6"与实际 5 不符）
        from strategy.portfolio import _load as _pl
        _pos_codes = {p.get("code") for p in _pl().get("positions", [])
                      if p.get("status") == "holding" and p.get("code")}
        held_n = len(_pos_codes)
        for _e in (stop.get("entries") or []):
            if _e.get("code") in _pos_codes:
                if _e.get("status") == "TRIGGERED":
                    held_trig += 1
                elif _e.get("status") == "NEAR":
                    held_near += 1
    except Exception:
        pass
    # ★#348 类型分布（top 3 类型 + 数量）——前端动态显示，不写死"价值/重估/质量"这类文字
    def _otype_dist(items, key="otype"):
        from collections import Counter
        c = Counter()
        for it in items:
            ot = it.get(key) or it.get("otype_name") or ""
            if ot:
                c[ot] += 1
        return [{"otype": k, "n": v} for k, v in c.most_common(3)]
    return {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "opp_pool": {"n": len(pool.get("opportunities", [])), "date": pool.get("date", "")},
        "pitch": {"n": len(pitch.get("pitch", [])), "date": pitch.get("date", ""),
                  "types": _otype_dist(pitch.get("pitch", []))},
        "tech_pitch": {"n": len(tech.get("entries", [])), "new": len(tech.get("new_codes", [])),
                       "date": tech.get("pool_date", ""),
                       "types": _otype_dist(tech.get("entries", []), key="otype")},
        "stop_alerts": {"triggered": stop.get("triggered", 0), "near": stop.get("near", 0),
                        "monitored": stop.get("monitored", 0), "ts": stop.get("ts", ""),
                        "held_triggered": held_trig, "held_near": held_near, "held_n": held_n},
        "forward_track": {"n": len(track.get("entries", [])), "ts": track.get("ts", "")},
    }


def live_pool() -> dict:
    """★2026-08-10 池子总览聚合（UI 合并设计：观察池+机会池+科技池一页 tab 切换）"""
    return {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "opp": live_opp(), "watch": live_watch(), "tech": live_tech()}


# 轻量口每条的**白名单字段**——必须是全量端（GET /api/pool，即 opp_pool_*.json 原文）同名同值的子集。
BRIEF_FIELDS = ("code", "name", "otype", "otype_name", "score",
                "rank_global", "rank_in_type")
BRIEF_DEFAULT_LIMIT = 20
BRIEF_MAX_LIMIT = 200


def live_opportunities_brief(pool_path=None, limit=BRIEF_DEFAULT_LIMIT) -> dict:
    """★2026-10-06 F-13（后端侧）：机会池**轻量只读**口 —— `GET /api/live/opportunities_brief?limit=N`。

    为什么：控制页 `buildSnapshot()` 的机会池段只用于**拼一段 LLM 文本**（`code/name/otype_name/score`
    各取前 15 条），却拉了 `GET /api/pool` 整包 **1,338,620 B**（973 条 × 每条带 factors/factor_eff/
    evidence/trigger 等重字段）。

    口径（与 /api/pool **完全同源同序**）：
      · 文件 = 调用方传入的 `deck_server._latest_pool_path()`（与 /api/pool 是同一个解析器、同一个文件）；
      · 条目顺序 = 该文件 `opportunities[]` 的**原序**，不重排、不筛选、不补位（live_opp 的
        in_pitch/track/suggested 补标属于另一条更重的口径，这里**不做**，避免两端口径分叉）；
      · `rank` = 该数组内的 1-based 下标（= 全量端同一下标可复算的**位置**，非新业务字段）；
        另有 `rank_global` / `rank_in_type` 是原文自带的真实字段，逐字复制。
      · 其余字段一律 `o.get(...)` 原值复制，**不重算**。

    参数：limit 非法/越界**一律夹紧**到 [1, BRIEF_MAX_LIMIT]（缺省 20），任何情况都不 500；
    文件缺失/损坏 ⇒ `{ok:false, ...}`（HTTP 200 + 空 items，页面按空列表兜底）。
    """
    # ---- limit 夹紧（不 500）----
    try:
        lim = int(limit)
    except (TypeError, ValueError):
        lim = BRIEF_DEFAULT_LIMIT
    lim = max(1, min(BRIEF_MAX_LIMIT, lim))
    try:
        d = json.loads(Path(pool_path).read_text(encoding="utf-8")) if pool_path else None
        if not isinstance(d, dict):
            return {"ok": False, "error": "机会池未生成/不可解析",
                    "hint": "先运行 python factors/opportunities/scan.py --pitch",
                    "limit": lim, "n": 0, "n_total": 0, "items": []}
    except Exception as e:
        return {"ok": False, "error": "机会池读取失败: " + str(e)[:120],
                "limit": lim, "n": 0, "n_total": 0, "items": []}
    ops = d.get("opportunities") or []
    if not isinstance(ops, list):
        ops = []
    items = []
    for i, o in enumerate(ops[:lim], 1):
        if not isinstance(o, dict):
            continue
        it = {"rank": i}
        for k in BRIEF_FIELDS:
            if k in o:
                it[k] = o[k]
        items.append(it)
    return {"ok": True,
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "date": d.get("date", ""),
            "limit": lim, "n": len(items), "n_total": len(ops),
            "fields": list(BRIEF_FIELDS),
            "note": "轻量口：与 GET /api/pool 同源同序（同一文件同一数组原序）；"
                    "字段为该响应同名同值的子集 + rank(=数组下标，全量端可复算)。",
            "items": items}


def _sched_fix_hint() -> str:
    """计划任务未注册时给用户的**可执行**修复提示（config/params.yaml::health.sched_fix_hint）。

    ★2026-10-06 用户报障「今日要点 · 系统健康：计划任务 4 项未注册」。实测本机非管理员身份下
    `schtasks /Create` 与 `Register-ScheduledTask` 均返回 `Access is denied` ⇒ 只丢一句
    「跑 scripts/install_tasks.py --install」会让用户在普通终端里反复失败。提示语属于会变文案，
    按架构铁律放 config（代码只读取），缺省回落命令行写法。
    """
    try:
        import yaml as _yaml
        _p = BASE / "config" / "params.yaml"
        _h = ((_yaml.safe_load(_p.read_text(encoding="utf-8")) or {}).get("health") or {})
        _t = str(_h.get("sched_fix_hint") or "").strip()
        if _t:
            return _t
    except Exception:
        pass
    return "管理员运行 scripts/install_tasks.py --install"


def _health_bad_text(hs: dict) -> tuple:
    """健康扫描 bad[] → (通过面, [逐条短句 ≤2], 另有N项尾注)。

    ★2026-10-06 抽成**单一实现**：原 live_alerts 与 live_brief 各写一遍同款重整逻辑，
    2026-10-05 只修了一处、另一处靠回归测试 D3 才发现 ⇒ 抽公共函数，两处不可能再分叉。
    设计要点：
      ① 计划任务项**动作前置**——门户「今日要点」是 2 行截断（portal.html 的 .brief-clamp），
         动作放句尾会被裁掉，用户就只剩「计划任务 4 项未注册」这一句可看（正是报障场景）；
      ② 修复动作来自配置（_sched_fix_hint()），代码不写死；
      ③ 内部记号翻译：`→ 0` 是 HTTP 码 0 = 无响应，不是"返回 0 条"。
    """
    import re as _re
    _pg = hs.get("pages") or {}
    _ap = hs.get("apis") or {}
    done = "页面 %s/%s · API %s/%s" % (_pg.get("ok", "?"), _pg.get("n", "?"),
                                       _ap.get("ok", "?"), _ap.get("n", "?"))
    _items = []
    for _b in [str(x) for x in (hs.get("bad") or [])]:
        _b = _re.sub(r"\s*→\s*0(?:\s|$)", " 无响应", _b)
        _b = _re.sub(r"\s*→\s*(\d{3})", lambda m: " HTTP " + m.group(1), _b)
        if _b.startswith("计划任务"):
            _names = _re.findall(r"(LWQuant-[A-Za-z0-9_]+)\(", _b)
            _cnt = len(_names) or 1
            _items.append("修复：%s｜计划任务 %d 项未注册（%s%s）" % (
                _sched_fix_hint(), _cnt, "、".join(_names[:2]),
                " 等" if _cnt > 2 else ""))
        else:
            _t = _b.split(": ", 1)[-1].strip()
            _items.append(_t[:56] + ("…" if len(_t) > 56 else ""))
    _tail = ("，另有 %d 项" % (len(_items) - 2)) if len(_items) > 2 else ""
    return done, _items[:2], _tail


def live_alerts() -> dict:
    """★2026-08-11 百轮#41：全局预警中心——聚合需要人注意的信号
    止盈触发 / 止损临近触发 / 择时不适合 / 组合风控告警 / 数据断链
    ★2026-08-12 #150 性能：数据源 mtime 版本缓存（原每次 2.3s → 命中 5ms）"""
    import glob as _g
    import os as _os
    from pathlib import Path as _P
    _now = time.time()
    _ver = _bars_version()
    if _alrt_cache["data"] is not None and _alrt_cache.get("ver") == _ver \
            and _now - _alrt_cache["ts"] < 120:
        return _alrt_cache["data"]
    alerts = []

    def _latest(pat, sub):
        fs = sorted([_P(p) for p in _fast_glob(str(BASE / sub / pat))], key=lambda x: x.stat().st_mtime)
        return fs[-1] if fs else None

    # 1) 止盈触发
    _tp = _latest("take_profit_signals_*.json", "logs")
    if _tp:
        try:
            tp = json.loads(_tp.read_text(encoding="utf-8"))
            for a in (tp.get("alerts") or []):
                alerts.append({"_src": _tp, "level": "high", "cat": "止盈",
                               "msg": f"{a.get('code')} {a.get('name','')} 触发止盈（{a.get('type','')}）",
                               "code": a.get("code")})
        except Exception:
            pass
    # ★2026-08-16 止损预警条整体删除（已触发/接近，用户要求）
    # 3) 择时不适合
    _tm = _latest("timing_system_*.json", "output")
    if _tm:
        try:
            tm = json.loads(_tm.read_text(encoding="utf-8"))
            if "不适合" in str(tm.get("level", "")):
                alerts.append({"_src": _tm, "level": "high", "cat": "择时",
                               "msg": f"市场择时判定不适合买入（{tm.get('score')} 分）"})
            elif "谨慎" in str(tm.get("level", "")):
                alerts.append({"_src": _tm, "level": "mid", "cat": "择时",
                               "msg": f"市场择时谨慎买入（{tm.get('score')} 分）"})
        except Exception:
            pass
    # 4) 组合风控告警
    _pr = _latest("position_risk_*.json", "report")
    if _pr:
        try:
            pr = json.loads(_pr.read_text(encoding="utf-8"))
            fl = pr.get("flags") or {}
            if fl.get("industry_high"):
                pct = pr.get("concentration_industry")
                alerts.append({"_src": _pr, "level": "mid", "cat": "风控",
                               "msg": f"单行业超限 {pr.get('top_industry','')}"
                                      + (f" {float(pct)*100:.0f}%" if isinstance(pct, (int, float)) else "")})
            if fl.get("high_corr"):
                alerts.append({"_src": _pr, "level": "mid", "cat": "风控", "msg": "组合高相关（伪分散）"})
            if fl.get("deep_drawdown"):
                alerts.append({"_src": _pr, "level": "mid", "cat": "风控",
                               "msg": f"{fl.get('deep_drawdown')} 只持仓深回撤（-60日>阈值）"})
        except Exception:
            pass
    # 5) 数据断链（决策链非绿）——★#392 supplier-lag（note 含"内容滞后/供应商"）不算断链（竞价信号供应商缺口非系统故障）
    #    ★2026-10-01：补上"这环断了谁来补"（chain_map 的环节→数据域映射），并新增数据源软件影响面预警。
    _node_domains = {}
    try:
        from data.datasource_bridge import chain_impact as _ci
        _node_domains = _ci() or {}
    except Exception:
        _node_domains = {}
    try:
        chain = live_chain().get("chain", [])
        for n in chain:
            # ★R158：state=updating（完整管道运行中 · 该环节待重算）不是断链，不报警——
            #   否则用户一点「更新全域数据」就要看 1~2 小时的假"数据断链"预警。
            if n.get("state") == "updating":
                continue
            if not n.get("ok") and not ("内容滞后" in (n.get("note") or "") or "供应商" in (n.get("note") or "")):
                _doms = _node_domains.get(n.get("name")) or []
                alerts.append({"level": "high", "cat": "数据",
                               "msg": f"{n['name']} 数据断链（{n.get('file') or '无文件'}）"
                                      + (f" → 可补域：{'、'.join(_doms[:3])}" if _doms else "")})
    except Exception:
        pass
    # 5b) ★2026-10-01 数据源软件影响面：更新失败的域 → 点名它牵连的决策链环节
    #   措辞区分「真失败」与「降级（已用备用源取到数据）」——两者都要让人看见，但严重度不同。
    try:
        from data.datasource_bridge import domain_impact as _di, failed_domains as _fd
        _bad = _fd() or {}                       # status == failed
        _deg_all = _fd(include_degraded=True) or {}
        _deg_only = {k: v for k, v in _deg_all.items() if k not in _bad}
        if _bad or _deg_only:
            _imp = _di() or {}
            _hit = []
            for _d in list(_bad) + list(_deg_only):
                _hit += _imp.get(_d, [])
            _hit = sorted(set(_hit))
            if _bad:
                _names = list(_bad)
                _msg = (f"数据源软件：{len(_bad)} 个域更新失败"
                        f"（{'、'.join(_names[:4])}{'…' if len(_names) > 4 else ''}）")
                _lvl = "high"
            else:
                _names = list(_deg_only)
                _msg = (f"数据源软件：{len(_deg_only)} 个域走了备用源"
                        f"（数据已取到、非失败：{'、'.join(_names[:4])}{'…' if len(_names) > 4 else ''}）")
                _lvl = "mid"
            if _hit:
                _msg += f" → 可能影响决策链：{'、'.join(_hit[:5])}"
            alerts.append({"level": _lvl, "cat": "数据源", "msg": _msg})
    except Exception:
        pass
    # 6) 因子池面板质量（★百轮#70：08-11 真发生过——daily CSV 五强 rank 缺失自动回退旧文件）
    try:
        import pandas as _pd
        _F5 = ("turn_mid_prox", "sentiment", "turnover", "reversal20", "lowvol")
        # ★2026-08-12 百轮后#130：mtime 排序（#124 同款免疫——文件名排序会选中半成品 v2 文件
        #   五强 2/5 导致误报"面板退化"；与 scan.py _best_daily_file 语义对齐）
        _fs = sorted(_fast_glob(str(BASE / "data" / "factorpool" / "output"
                                 / "daily_scores" / "daily_*.csv")),
                     key=lambda p: _P(p).stat().st_mtime)
        if _fs:
            # ★2026-08-12 百轮后#130：nrows=3000 采样误判（#101 同款——新面板 turn 类列头部缺失
            #   但全列非空率 1.0 → 五强误判 2/5 假预警）→ 全量判定（5816 行可接受）
            _df = _pd.read_csv(_fs[-1])
            _ok5 = sum(1 for f in _F5 if f"{f}_rank" in _df.columns
                       and _df[f"{f}_rank"].notna().mean() >= 0.5)
            if _ok5 < 4:
                alerts.append({"_src": _fs[-1], "level": "high", "cat": "数据",
                               "msg": f"因子池面板退化（{_P(_fs[-1]).name} 五强仅 {_ok5}/5 列可用）→ 已回退旧文件"})
            # ★2026-08-15 覆盖率告警（08-14 案例：turnover_rank 58% 静默通过 0.5 门槛 → 五强共识降级、候选宇宙收窄）
            #   五强任一因子覆盖 <75% → 门户 mid 告警，决策链使用者可见而非静默降级
            _cov_low = []
            for _f5 in _F5:
                _c = f"{_f5}_rank"
                if _c in _df.columns:
                    _cov = float(_df[_c].notna().mean())
                    if _cov < 0.75:
                        _cov_low.append(f"{_f5} {_cov*100:.0f}%")
            if _cov_low:
                alerts.append({"_src": _fs[-1], "level": "mid", "cat": "数据",
                               "msg": f"因子池五强覆盖偏低：{'、'.join(_cov_low)}（<75% → 决策链共识降级，待外包重生成）"})
        # ★2026-10-04：市场宽度 / 市场温度 / FRC 风控系数三类外包件的"缺失"告警。
        #   ★宽度与温度已接**本地兜底**（data/cache/breadth/ · sentiment/）⇒ 不能再只看供应商目录
        #   （那会在本地兜底已生效时继续喊"外包缺失"，让用户去追一个不存在的问题）；
        #   改为走统一的双通道读取点，缺/滞后各发一条能直接照做的命令。
        _wide = (_breadth_latest()[0], _temp_latest()[0])
        for _key, _label, _cmd, _hint in (
                ("breadth", "市场宽度", "scripts/build_breadth_cache.py", _HINT_SNAP),
                ("sentiment", "市场温度", "scripts/build_sentiment_cache.py", _HINT_TEMP)):
            _d = _wide[0] if _key == "breadth" else _wide[1]
            if not _d:
                alerts.append({"level": "mid", "cat": "数据",
                               "msg": f"{_label}未接入（供应商产物未交付 + 本地兜底未生成）"
                                      f"→ 跑 {_cmd}"})
            elif _d.get("stale"):
                alerts.append({"level": "mid", "cat": "数据",
                               "msg": f"{_label}滞后 {_d.get('lag_days')} 个交易日"
                                      f"（{'本地兜底' if _d.get('source') == 'local_fallback' else '供应商'}，"
                                      f"数据日 {_d.get('date')}）→ 跑 {_cmd}"})
        for _pat, _label, _dir in (("risk_multiplier_*.json", "FRC 风控系数", "risk"),):
            # ★2026-09-24：cwd 相对 → BASE 锚定（非仓库根启动时恒判"外包缺失"→ 假告警）
            _sd = BASE / "data" / "factorpool" / "output"
            _base = (_sd.parent / _dir) if _dir else _sd   # risk 在 因子池/risk/（output 的父级）
            if not _fast_glob(str(_base / _pat)) and not _fast_glob(str(_sd / _pat)):
                alerts.append({"level": "mid", "cat": "数据", "msg": f"外包 {_label} 缺失（择时/风控降级 bars 兜底）"})
        # ★2026-10-04：市场拥挤度（供应商未交付 → 本地兜底 data/cache/crowding/）——缺失/滞后
        #   必须看得见：原实现静默空白，仪表恒「待生成」而无人知道该跑哪条命令。
        _csn, _cch_a, _ = _crowding_latest()
        if not _csn:
            alerts.append({"level": "mid", "cat": "数据",
                           "msg": "市场拥挤度未接入（供应商 crowding_*.json 未交付 + 本地兜底未生成）"
                                  "→ 跑 scripts/build_crowding_cache.py"})
        elif _csn.get("stale"):
            alerts.append({"level": "mid", "cat": "数据",
                           "msg": f"市场拥挤度滞后 {_csn.get('lag_days')} 个交易日"
                                  f"（{'本地兜底' if _cch_a == 'local_fallback' else '供应商'}，"
                                  f"数据日 {_csn.get('date')}）→ 跑 scripts/build_crowding_cache.py"})
    except Exception:
        pass
    # 7) 日历窗口（H16/H17 实证，★百轮#70）
    try:
        from data.calendar_hook import get_window, upcoming
        _cw = get_window()
        if _cw:
            alerts.append({"level": "mid" if _cw["bonus"] < 0 else "ok", "cat": "日历",
                           "msg": f"{_cw['label']}（{'减分' if _cw['bonus']<0 else '加分'} {_cw['bonus']}，{_cw['evidence']}）"})
        else:
            for _up in upcoming(horizon_days=7):
                alerts.append({"level": "ok", "cat": "日历",
                               "msg": f"{_up['days_to']} 天后 {_up['label']}（{'+' if _up['bonus']>=0 else ''}{_up['bonus']} 分）"})
    except Exception:
        pass
    # 8) FRC 因子风控生效（★百轮#70）
    try:
        # ★2026-08-14 #434：取「因子数最多」而非文件名最新（#268 同款——外包 --only 增量
        #   重算覆盖主文件，文件名最新可能是残缺 5 因子版；与 scan.py load_risk_multiplier 对齐）
        _rmfs = sorted(_fast_glob(str(BASE / "data" / "factorpool" / "risk"
                                   / "risk_multiplier_*.json")),
                       key=lambda x: _os.path.getmtime(x))
        if _rmfs:
            _rm, _best_n, _rm_p = None, -1, _rmfs[-1]
            for _rp in _rmfs:
                try:
                    _d = json.loads(_P(_rp).read_text(encoding="utf-8"))
                    _f = _d.get("factors", {})
                    _n_eff = sum(1 for v in _f.values() if isinstance(v, dict) and "eff" in v)
                    if _n_eff > _best_n:
                        _rm, _best_n, _rm_p = _d, _n_eff, _rp
                except Exception:
                    continue
            if _rm is None:
                _rm = json.loads(_P(_rmfs[-1]).read_text(encoding="utf-8"))
            _facs = _rm.get("factors", {})
            _n0 = sum(1 for v in _facs.values() if v.get("eff", 1) == 0)
            _nlt = sum(1 for v in _facs.values() if 0 < v.get("eff", 1) < 1)
            _tot = len(_facs)
            if _tot and (_n0 + _nlt) / _tot >= 0.30:
                alerts.append({"_src": _rm_p, "level": "mid", "cat": "风控",
                               "msg": f"FRC 因子风控生效中（{_n0} 禁用/{_nlt} 降权，共 {_tot} 因子）"})
    except Exception:
        pass
    # 9) 大小盘分化（H27，★百轮#70）
    try:
        # ★2026-10-04：改走**双通道读取点**（原实现只 glob 供应商目录 ⇒ 供应商未交付时
        #   这条风控提示整条静默消失；现本地兜底 data/cache/breadth/ 也能供数）。
        _sp, _sch, _sfs = _breadth_latest()
        if _sp:
            _dv = _sp.get("divergence_60")
            _m60 = _sp.get("mkt_mom60")
            if _dv is not None and abs(float(_dv)) >= 0.095:
                # ★2026-09-24：mkt_mom60 缺失（外包快照字段不全——timing_system 同字段亦按
                #   可能为 None 处理）时原 float(_m60) 抛 TypeError → 被本块 except 吞掉 →
                #   分化告警静默消失（本该出现的风控提示看不到）。缺失改为显示「—」。
                _m60s = f"{float(_m60)*100:+.1f}%" if _m60 is not None else "—"
                _srct = "本地兜底" if _sch == "local_fallback" else "供应商"
                alerts.append({"_src": (_sfs[-1] if _sfs else None), "level": "mid", "cat": "风控",
                               "msg": f"大小盘分化 {abs(float(_dv))*100:.0f}pp（等权 {_m60s}，{_srct} "
                                      f"{_sp.get('date')}）——结构性行情，注意风格"})
    except Exception:
        pass
    # 10) 强因子直通极强（≥6 家族，机会参考——★百轮#70）
    try:
        _sh = live_strong_hits()
        if _sh.get("ok") and _sh.get("n_extreme"):
            alerts.append({"level": "ok", "cat": "机会",
                           "msg": f"强因子直通极强 {_sh['n_extreme']} 只（≥6 家族独立证据，见机会池💪直通榜）"})
    except Exception:
        pass
    # 11) ★全站健康扫描（2026-08-12 百轮#82：页面/API/一致性——dev_auto 8.59 每 4h 产出）
    # ★2026-10-04 修（C4/MEDIUM-8：把昨天的扫描结果当"当前故障"展示且条目无时效标注）：
    #   实测 report/health_scan_latest.json ts=2026-10-03 09:55:26（请求时刻距今 ≈29h），其 bad 里的
    #   「API /api/live/calendar → 0」「API /api/stock_check?code=003010 → 0」用 health_scan.py::_http
    #   同语义（15s 超时/异常记 0）复跑当前 38 个 API → **0 个非 200**（见 fixes_C.md C4 实测）
    #   ⇒ 该失败已不可复现，属**陈旧预警**：保留条目但必须带扫描时刻 + 年龄，并在 msg 里点名"陈旧 N h"。
    #   （消费方 deck/chain_status.js:59-83 只渲染 [cat] msg，故"陈旧"字样随 msg 下发即用户可见；
    #     结构化 ts/age_minutes/stale 由本函数末尾统一补齐，供新消费方使用。）
    try:
        _hs = _latest_file("health_scan_*.json", "report")
        if _hs:
            hs = json.loads(_hs.read_text(encoding="utf-8"))
            _hs_mt = _os.path.getmtime(_hs)
            _age = round((datetime.now().timestamp() - _hs_mt) / 3600, 1)
            _scan_ts = str(hs.get("ts") or datetime.fromtimestamp(_hs_mt).strftime("%Y-%m-%d %H:%M:%S"))
            _stale = _age > 24
            if not hs.get("all_ok", True):
                # ★2026-10-05 可读性重写 / ★2026-10-06 与 live_brief **共用同一实现**：
                #   重整逻辑（内部记号翻译、计划任务项压行、修复动作前置）见 _health_bad_text()。
                #   原注释记录的三个问题（内部记号外泄、措辞过重、计划任务项字墙）随之根治。
                _done, _items, _tail = _health_bad_text(hs)
                _cue = ("（%s 的扫描，已过 %.1fh）" % (_scan_ts[:16], _age)) if _stale else ""
                alerts.append({"_src": _hs, "level": "high", "cat": "系统",
                               "msg": "%s%s——扫描未全过（%s）%s" % (
                                   "；".join(_items), _tail, _done, _cue)})
            elif _age > 26:
                # ★2026-10-09 修（test_page_mapping_fixes C4）：本条与上面失败分支同属「陈旧预警」，
                #   消费方 deck/chain_status.js 只渲染 [cat] msg ⇒ 陈旧字样必须随 msg 下发
                #   （旧文案只写"未更新"，用户看不到"这是旧扫描"，与 10-04 那条修复意图不一致）。
                alerts.append({"_src": _hs, "level": "mid", "cat": "系统",
                               "msg": f"健康扫描已陈旧：{_age}h 未更新（最近一次 {_scan_ts[:16]}，"
                                      f"dev_auto 可能异常）"})
    except Exception:
        pass
    # 12) ★类型降权提示（2026-08-12 百轮#89/#93：实盘归因 → 触发建议——数据驱动决策）
    try:
        _vw = live_validation().get("diagnosis") or {}
        for _dw in (_vw.get("down_warn") or [])[:3]:
            _rs = _dw.get("reason", "低于基准")
            alerts.append({"level": "mid", "cat": "类型",
                           "msg": f"⚠️ {_dw.get('text')} {_rs} → 降权提示（Pitch 中该类型审批从严）"})
    except Exception:
        pass
    # ★2026-08-12 十轮#175：管道健康告警（data/pipeline_health.py 落盘——每日信号/机会池等
    #   产物超过阈值未更新 → high 告警，防管道静默中断无人知，如日链 exit=143 案例）
    try:
        _phf = sorted(_fast_glob(str(BASE / "logs" / "pipeline_health_*.json")),
                      key=os.path.getmtime)
        if _phf:
            _ph = json.loads(_P(_phf[-1]).read_text(encoding="utf-8"))
            for _pa in (_ph.get("alerts") or []):
                alerts.append({"_src": _phf[-1], "level": _pa.get("level", "mid"),
                               "cat": _pa.get("cat", "管道"), "msg": _pa.get("msg", "")})
    except Exception:
        pass
    # ★2026-10-04 修（C4/需求"每条告警带 ts 与 age_minutes"）：统一补齐时效字段——
    #   _src = 产生该告警的数据文件（上面各源就地标注）；无文件来源（如日历规则/断链聚合）则用响应时刻。
    #   过期阈值 24h：stale=true 的条目在页面上应显示"（陈旧）"（health_scan 那条已在 msg 里点名）。
    for _a in alerts:
        _sp = _a.pop("_src", None)
        try:
            _t = _os.path.getmtime(_sp) if _sp else None
        except Exception:
            _t = None
        _age_min = int((time.time() - _t) // 60) if _t else 0
        _a["ts"] = (datetime.fromtimestamp(_t).strftime("%Y-%m-%d %H:%M:%S") if _t
                    else datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        _a["age_minutes"] = _age_min
        _a["stale"] = bool(_t is not None and _age_min > 24 * 60)
    alerts.sort(key=lambda x: {"high": 0, "mid": 1, "ok": 2}.get(x.get("level"), 2))
    _out = {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "n": len(alerts),
        "n_high": sum(1 for a in alerts if a.get("level") == "high"),
        "n_mid": sum(1 for a in alerts if a.get("level") == "mid"),
        # ★2026-10-04 修（C4）：陈旧条目单独计数（页面/自检可一眼看出"当前故障"与"历史残留"）
        "n_stale": sum(1 for a in alerts if a.get("stale")),
        "stale_threshold_hours": 24,
        "alerts": alerts,
    }
    _alrt_cache.update({"ts": _now, "data": _out, "ver": _ver})
    return _out


_FUNNEL_BARS = {"sig": None, "ts": 0.0, "v": None, "loading": False, "loaded": False}
_FUNNEL_BARS_FILE = BASE / "data" / "cache" / "live_funnel_bars.json"
_FUNNEL_BARS_TTL = 3600.0


def _funnel_bars_load() -> None:
    """冷启动恢复上次的源头行数快照（落盘见 _funnel_bars_refresh；文件缺失/坏 JSON 一律忽略）。"""
    if _FUNNEL_BARS["loaded"]:
        return
    _FUNNEL_BARS["loaded"] = True
    try:
        d = json.loads(_FUNNEL_BARS_FILE.read_text(encoding="utf-8"))
        _FUNNEL_BARS.update({"sig": d.get("sig"), "ts": float(d.get("ts") or 0.0),
                             "v": d.get("v")})
    except Exception:
        pass


def _funnel_bars_refresh() -> None:
    """后台重算（单飞）：全表 COUNT 实测 ~2.9–4s，绝不能在请求线程里跑。"""
    try:
        _c = _connect_ro(_cache_db('bars.db'), timeout=5)
        try:
            v = _c.execute(
                "SELECT COUNT(*) FROM daily_bar WHERE adjust='qfq' AND code != 'SH.000300'"
            ).fetchone()[0]
        finally:
            _c.close()
        _sig = _bars_version()
        _FUNNEL_BARS.update({"sig": _sig, "ts": time.time(), "v": v})
        try:
            _FUNNEL_BARS_FILE.parent.mkdir(parents=True, exist_ok=True)
            _FUNNEL_BARS_FILE.write_text(
                json.dumps({"sig": _sig, "ts": _FUNNEL_BARS["ts"], "v": v}),
                encoding="utf-8")
        except Exception:
            pass
    except Exception:
        pass
    finally:
        _FUNNEL_BARS["loading"] = False


def _funnel_bars_rows():
    """漏斗「源头数据」= bars.db 的 qfq 全市场行数（18.7M 行）。

    ★2026-11-29 性能（R716）：原实现**每次请求**都跑
      `SELECT COUNT(*) FROM daily_bar WHERE adjust='qfq' AND code != 'SH.000300'`，
    实测 **2.89–4.0s**（全表扫；8 路并发探测时更差 —— 截图里 funnel 9.1s 的主因就在这）。
    行数只随 bars.db/增量库变化 ⇒ 判新旧用 `_bars_version()`（主库+增量库 mtime），
    另设 1h 兜底 TTL；**过期即后台重算、先回上一份值**（与 `live_endpoints` 的 SWR 同模式）。
    为什么必须异步：一个 4s 全表扫会拖住整个 `/api/live/funnel`，也会和并发探测抢磁盘。
    **不是估算**：算出来的就是精确行数；只是允许它「比库晚一次刷新」——
    进程内 `sig`/`ts` 与响应无损，落盘快照让重启后也立即有值。
    """
    _funnel_bars_load()
    try:
        sig = _bars_version()
    except Exception:
        sig = 0.0
    now = time.time()
    fresh = (_FUNNEL_BARS["v"] is not None and _FUNNEL_BARS["sig"] == sig
             and (now - float(_FUNNEL_BARS["ts"] or 0.0)) < _FUNNEL_BARS_TTL)
    if not fresh and not _FUNNEL_BARS["loading"]:
        _FUNNEL_BARS["loading"] = True
        try:
            import threading as _th
            _th.Thread(target=_funnel_bars_refresh, daemon=True).start()
        except Exception:
            _FUNNEL_BARS["loading"] = False
    return _FUNNEL_BARS["v"]


def live_funnel() -> dict:
    """★2026-08-11 百轮#42：决策漏斗——机会池 → Pitch 候选 → 已审批（"为什么只推这几个"）
    ★百轮#71 升级：加淘汰原因统计（分数未达门槛 vs 达标但名额/子分类受限）+ Pitch 类型分布"""
    import glob as _g
    import os as _os
    from pathlib import Path as _P
    from collections import Counter as _Cnt
    def _latest(pat, sub):
        fs = sorted([_P(p) for p in _fast_glob(str(BASE / sub / pat))], key=lambda x: x.stat().st_mtime)
        return fs[-1] if fs else None

    opp_n, pitch_n, tech_n, approved_n = 0, 0, 0, 0
    opp_date = None
    elim, pitch_types = None, []
    _opp = _latest("opp_pool_*.json", "logs")
    if _opp:
        try:
            od = json.loads(_opp.read_text(encoding="utf-8"))
            ops = od.get("opportunities", [])
            opp_n = len(ops)
            pitch_list = od.get("pitch", [])
            pitch_n = len(pitch_list)
            opp_date = od.get("date")
            # ★#71 淘汰原因统计：未进 Pitch 的 = 分数未达门槛 or 达标但同类名额/子分类受限
            pitch_codes = {p.get("code") for p in pitch_list}
            n_gate, n_quota = 0, 0
            for o in ops:
                if o.get("code") in pitch_codes:
                    continue
                if (o.get("score") or 0) < (o.get("pitch_gate") or 70):
                    n_gate += 1
                else:
                    n_quota += 1
            elim = {"n_gate": n_gate, "n_quota": n_quota,
                    "gate_desc": "分数未达门槛(≥70 全局/≥80 同类)",
                    "quota_desc": "达标但同类型名额满(每类≤5)/子分类上限"}
            _tc = _Cnt((p.get("otype_name") or p.get("otype") or "?") for p in pitch_list)
            pitch_types = [{"name": k, "n": v} for k, v in _tc.most_common()]
        except Exception:
            pass
    _tp = _latest("tech_pitch_*.json", "logs")
    if _tp:
        try:
            tech_n = len(json.loads(_tp.read_text(encoding="utf-8")).get("entries", []))
        except Exception:
            pass
    _dc = _latest("deck_decisions_*.json", "logs")
    if _dc:
        try:
            decs = json.loads(_dc.read_text(encoding="utf-8"))
            if isinstance(decs, list):
                approved_n = len({r.get("code") for r in decs if r.get("action") == "buy"})
        except Exception:
            pass
    pitch_total = pitch_n + tech_n
    # ★2026-08-15 全流程漏斗扩展（说明页动态决策流）：源头 → 硬过滤 → 机会池 → Pitch → 待审批 → 持仓 → 远期池
    #   1) 源头：bars.db 全市场行数（qfq）—— ★按库版本缓存（见 _funnel_bars_rows）
    bars_rows = _funnel_bars_rows()
    #   2) 硬过滤通过（daily_signal n_passed）
    n_passed = None
    _ds = _latest("daily_signal_*.json", "output")
    if _ds:
        try:
            n_passed = json.loads(_ds.read_text(encoding="utf-8")).get("n_passed")
        except Exception:
            pass
    #   3) 待审批（pitch_v2 + tech 中未 buy/drop 的）
    _decided = set()
    if _dc:
        try:
            _decs = json.loads(_dc.read_text(encoding="utf-8"))
            if isinstance(_decs, list):
                _decided = {r.get("code") for r in _decs if r.get("action") in ("buy", "drop")}
        except Exception:
            pass
    n_pending = 0
    for _pat, _sub in (("pitch_v2_*.json", "pitch"), ("tech_pitch_*.json", "entries")):
        _f2 = _latest(_pat, "logs")
        if not _f2:
            continue
        try:
            _dd = json.loads(_f2.read_text(encoding="utf-8"))
            n_pending += sum(1 for p in _dd.get(_sub, []) if p.get("code") not in _decided)
        except Exception:
            pass
    #   4) 持仓 + 远期池
    n_held = n_forward = None
    try:
        # ★2026-08-15 修复：固定名 portfolio.json 可能是空残留 → 优先取时间戳最新版
        _pf = _latest("portfolio_*.json", "logs") or _latest("portfolio.json", "logs")
        if _pf:
            _pd = json.loads(_pf.read_text(encoding="utf-8"))
            n_held = sum(1 for p in _pd.get("positions", []) if p.get("status") == "holding")
    except Exception:
        pass
    try:
        _pt = _latest("pitch_track_pool_*.json", "logs")
        if _pt:
            n_forward = len(json.loads(_pt.read_text(encoding="utf-8")).get("entries", []))
    except Exception:
        pass
    #   5) 因子数（manifest）
    n_factors = None
    try:
        import glob as _gf
        _mf = sorted(_fast_glob(str(BASE / "logs" / "factor_manifest*.json")), key=_os.path.getmtime)
        if not _mf:
            _mf = sorted(_fast_glob(str(BASE / "data" / "factorpool" / "output"
                                     / "factor_manifest_*.json")),
                         key=_os.path.getmtime)
        if _mf:
            with open(_mf[-1], encoding="utf-8") as _fh:
                _md = json.load(_fh)
            _lst = _md.get("factors") if isinstance(_md.get("factors"), list) else _md.get("manifest")
            if _lst is None and isinstance(_md, dict):
                _lst = [k for k in _md if k not in ("date", "n_factors", "health_date", "note")]
            n_factors = len(_lst) if _lst else _md.get("n_factors")
    except Exception as _e:
        print(f"[live_funnel] manifest 读取失败: {_e}", flush=True)
        pass
    # ★2026-09-14：原 desc 硬编码"123 因子"→ 未接入时显示一个不存在的数字。
    #   改为按实际 manifest 动态生成；缺失时明确说明外部因子池未接入。
    _ext = ext_pool_status()
    if n_factors:
        _factor_desc = f"因子池 manifest（{n_factors} 因子）"
    elif _ext["present"]:
        _factor_desc = "外部因子池已接入，未找到 factor_manifest_*.json（产出后自动出榜）"
    else:
        _factor_desc = "外部因子池未接入（data/factorpool/）——接入后自动出榜"
    return {
        "ok": True,
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "opp_date": opp_date,
        "ext_pool": _ext,
        "funnel": [
            {"name": "源头数据", "n": bars_rows, "desc": "bars.db qfq 全市场日线行数（2010-2026，5818 只）"},
            {"name": "因子库", "n": n_factors, "desc": _factor_desc},
            {"name": "硬过滤通过", "n": n_passed, "desc": "非ST/退市/市值≥50亿/流动性≥0.1亿（daily_signal）"},
            {"name": "机会池", "n": opp_n, "desc": "全市场信号机会（长线）"},
            {"name": "Pitch 候选", "n": pitch_total, "desc": f"长线 {pitch_n} + 短线 {tech_n}，通过门槛/直通/共识"},
            {"name": "待审批", "n": n_pending, "desc": "Pitch 候选 - 已 buy/drop（决策台待你审批）"},
            {"name": "持仓", "n": n_held, "desc": "真实持仓（≤5 纪律）"},
            {"name": "远期池", "n": n_forward, "desc": "入池后追踪 T+1/5/20/60 实盘验证"},
        ],
        "ratio_pitch": round(pitch_total / opp_n, 3) if opp_n else None,
        "elimination": elim,        # ★#71 淘汰原因（为什么 443 → 10）
        "pitch_types": pitch_types, # ★#71 Pitch 类型分布（长线侧重哪些类型）
    }


def live_turnlow_top(top_n: int = 20) -> dict:
    """★2026-08-15 turn_low 防守主力参考：daily_scores 最新 CSV 的 turnover_rank topN（rank 大=低换手）
    定位：L1 参考（主力组合候选，非买入指令）；40日调仓、T+1、无止损无择时（定稿形态）。
    数据边界：turn 2019+ 唯一可验证；当前文件覆盖 88.9%（周一 19:15 链后 100%）。"""
    import glob as _g
    import os as _os
    # ★2026-09-24：原为 cwd 相对 + 反斜杠字面量（非仓库根启动时取不到文件 → 面板静默空白），
    #   与 scan.py EXT_POOL_DIR「2026-09-15 绝对锚定」保持一致
    fs = sorted(_fast_glob(str(BASE / "data" / "factorpool" / "output" / "daily_scores" / "daily_*.csv")),
                key=os.path.getmtime)
    if not fs:
        return {"ok": False, "error": "无 daily_scores 文件"}
    try:
        import pandas as pd
        d = pd.read_csv(fs[-1])
        # ★2026-09-24 修复：daily CSV 首列是 code（不是 date）——原 str(d.iloc[0, 0]) 把
        #   股票代码当"数据日"返回（前端 Pitch 页渲染成「数据 000001.SZ」，实测复现）。
        #   发布器命名 = daily_<数据日8位>_<生成时间戳>.csv（data/publish_factorpool.py）；
        #   CSV 本身无 date 列 → 数据日从文件名解析，解析不到则留空（不回退首列）。
        _stem = os.path.basename(fs[-1])
        _d8 = _stem.split("_")[1] if _stem.startswith("daily_") else ""
        date = f"{_d8[:4]}-{_d8[4:6]}-{_d8[6:]}" if len(_d8) == 8 and _d8.isdigit() else ""
        tr = [c for c in d.columns if "turnover_rank" in str(c).lower()]
        if not tr:
            return {"ok": False, "error": "无 turnover_rank 列", "file": os.path.basename(fs[-1])}
        col = tr[0]
        cov = float(d[col].notna().mean())
        top = d.nlargest(top_n, col)[["code", col]].dropna(subset=[col])
        # 名字映射
        names = {}
        try:
            # ★2026-09-24：cwd 相对 → _cache_db（非仓库根时名字映射静默全空）
            # ★2026-10-04 G-a：名表读路径（生产库）→ _connect_ro
            con = _connect_ro(_cache_db('stock_basic.db'))
            names = dict(con.execute("SELECT code, name FROM stock_basic").fetchall())
            con.close()
        except Exception:
            pass
        items = [{"code": str(row["code"]), "name": names.get(str(row["code"]), ""),
                  "rank": float(row[col])} for _, row in top.iterrows()]
        return {"ok": True, "date": date, "file": os.path.basename(fs[-1]),
                "coverage_pct": _js_round(cov * 100, 1), "top_n": len(items), "items": items,
                "note": "turn_low 防守主力参考：40日调仓 top20、T+1、无止损无择时（+15.9%/-8.7%/1.11 · 2019+ 唯一可验证）"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def portfolio_perf() -> dict:
    """★2026-08-11 百轮#40：组合绩效——持仓逐日等权收益串成净值曲线 + 回撤 + 交易统计
    ★百轮#69 升级：① bars 读取合并增量库（主库 + 最近 3 个增量库——原只读主库，
    增量写入后曲线缺最新日，load_panel 同类隐患）② 基准对比 SH.000300（沪深300 同期净值 + 超额）。
    数据源：持仓 entry_date→最新 逐日收盘（bars 只读，★2026-10-04 G-a 改走 connect_ro 守卫）+ portfolio.history"""
    import sys as _s
    if str(BASE) not in _s.path:
        _s.path.insert(0, str(BASE))
    try:
        from strategy.portfolio import _load
        pf = _load()
        positions = [p for p in pf.get("positions", [])
                     if p.get("status") in ("holding", "over_limit")]
        if not positions:
            return {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "n_pos": 0, "series": [], "stats": {}, "note": "无持仓"}
        # ★#69 双库合并（主库 + 最近 3 个增量库）
        # ★2026-09-24：cwd 相对路径 → _bars_db_paths()（BASE/CACHE_DIR 锚定）
        # ★2026-10-04 G-a：改走 _connect_ro —— 增量库正是"未 checkpoint 的 WAL"最可能出现的地方，
        #   immutable=1 会让当日收盘价读不到（净值曲线缺最新日）；守卫对非 WAL 的 bars_incr_*.db
        #   仍放行 immutable（data/ro_connect.py:71）。
        def _dbs():
            return _bars_db_paths()
        def _fetch(code, ed, adjust="qfq"):
            out = {}
            for db in _dbs():
                try:
                    con = _connect_ro(db, timeout=3)
                    rows = con.execute(
                        "SELECT date, close FROM daily_bar WHERE code=? AND date>=? AND adjust=? ORDER BY date",
                        (code, ed, adjust)).fetchall()
                    con.close()
                    for dt, cl in rows:
                        if cl is not None:
                            out[dt] = float(cl)   # 增量库覆盖主库（同 key 后写覆盖）
                except Exception:
                    continue
            return out
        daily = {p.get("code", ""): _fetch(p.get("code", ""), p.get("entry_date") or "2000-01-01")
                 for p in positions}
        # 基准：沪深300（从最早持仓日对齐）
        ed0 = min((p.get("entry_date") or "2000-01-01") for p in positions)
        bench = _fetch("SH.000300", ed0, adjust="none")
        # 等权组合日收益 → 净值
        date_set = sorted(set().union(*[set(d.keys()) for d in daily.values()]))
        nav, dates, cum = 1.0, [], []
        prev = {c: None for c in daily}
        daily_rows = []   # ★#109 逐日明细（组合日收益/基准日收益——T+1 首日起自动填充）
        for dt in date_set:
            rets = []
            for c, m in daily.items():
                if dt in m and prev[c] is not None:
                    rets.append(m[dt] / prev[c] - 1)
            for c, m in daily.items():
                if dt in m:
                    prev[c] = m[dt]
            if rets:
                nav *= (1 + sum(rets) / len(rets))
            dates.append(dt)
            cum.append(nav)
            daily_rows.append({
                "date": dt,
                "comb_ret": round(sum(rets) / len(rets), 4) if rets else None,
            })
        # 基准净值（对齐组合日期序列）
        b_prev = None
        b_nav, bench_cum = 1.0, []
        for dt in dates:
            if dt in bench:
                if b_prev is not None:
                    b_nav *= bench[dt] / b_prev
                b_prev = bench[dt]
            bench_cum.append(b_nav)
        # 回撤
        peak, dd = 1.0, []
        for v in cum:
            peak = max(peak, v)
            dd.append(v / peak - 1)
        max_dd = min(dd) if dd else 0.0
        total_ret = cum[-1] - 1 if cum else 0.0
        bench_ret = bench_cum[-1] - 1 if bench_cum else None
        excess = (total_ret - bench_ret) if bench_ret is not None else None
        # 交易统计
        hist = pf.get("history", [])
        wins = [h for h in hist if h.get("entry_price") and h.get("exit_price")
                and h["exit_price"] > h["entry_price"]]
        trades = [h for h in hist if h.get("entry_price") and h.get("exit_price")]
        avg_trade = (sum(h["exit_price"] / h["entry_price"] - 1 for h in trades) / len(trades)
                     if trades else None)
        return {
            "ok": True,
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "n_pos": len(positions),
            "dates": dates[-120:],        # 最近 120 个交易日（曲线显示）
            "nav": [round(v, 4) for v in cum[-120:]],
            "drawdown": [round(v, 4) for v in dd[-120:]],
            "bench_nav": [round(v, 4) for v in bench_cum[-120:]],   # ★#69 沪深300 同期
            "daily_rows": daily_rows[-20:],   # ★#109 逐日明细（最近 20 日：date/组合日收益）
            "stats": {
                "total_ret": round(total_ret, 4),
                "max_dd": round(max_dd, 4),
                "days": len(dates),
                "n_trades": len(trades),
                "winrate": round(len(wins) / len(trades), 3) if trades else None,
                "avg_trade": round(avg_trade, 4) if avg_trade is not None else None,
                "bench_ret": round(bench_ret, 4) if bench_ret is not None else None,
                "excess": round(excess, 4) if excess is not None else None,   # ★#69 超额
            },
        }
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def live_actions() -> dict:
    """★2026-08-11 百轮#51：待处理面板动态化——止损触发 / 待审批 Pitch / 新突破（与 dashboard_actions 同构）"""
    import glob as _g
    import os as _os
    from pathlib import Path as _P
    def _latest(pat, sub):
        fs = sorted([_P(p) for p in _fast_glob(str(BASE / sub / pat))], key=lambda x: x.stat().st_mtime)
        return fs[-1] if fs else None

    # ① 止损预警（stop_alerts：TRIGGERED 高优先 / NEAR 关注）
    stop_list, n_stop = [], 0
    _sa = _latest("stop_alerts_*.json", "logs")
    if _sa:
        try:
            sa = json.loads(_sa.read_text(encoding="utf-8"))
            es = sa.get("entries", [])
            for e in es:
                st = e.get("status")
                if st not in ("TRIGGERED", "NEAR"):
                    continue
                al = e.get("alerts") or []
                msg = "、".join(f"{a.get('rule')}({a.get('detail','')})" for a in al[:2]) or st
                stop_list.append({"code": e.get("code"), "name": e.get("name"),
                                  "status": st, "level": "high" if st == "TRIGGERED" else "mid",
                                  "msg": msg})
            n_stop = len(stop_list)
        except Exception:
            pass
    # ② 待审批 Pitch（未在 decisions）
    decided = set()
    _dc = _latest("deck_decisions_*.json", "logs")
    if _dc:
        try:
            decs = json.loads(_dc.read_text(encoding="utf-8"))
            if isinstance(decs, list):
                decided = {r.get("code") for r in decs if r.get("action") in ("buy", "drop")}
        except Exception:
            pass
    pending = []
    for pat, sub in (("pitch_v2_*.json", "pitch"), ("tech_pitch_*.json", "entries")):
        _f = _latest(pat, "logs")
        if not _f:
            continue
        try:
            d = json.loads(_f.read_text(encoding="utf-8"))
            items = d.get(sub, [])
            for p in items:
                if p.get("code") not in decided:
                    pending.append({"code": p.get("code"), "name": p.get("name"),
                                    "score": p.get("score"), "line": p.get("pitch_line", "long"),
                                    "tier": p.get("tier", "")})
        except Exception:
            pass
    # ③ 新突破（tech_pitch NEW）
    new_tech = []
    _tp = _latest("tech_pitch_*.json", "logs")
    if _tp:
        try:
            for e in json.loads(_tp.read_text(encoding="utf-8")).get("entries", []):
                if e.get("is_new"):
                    new_tech.append({"code": e.get("code"), "name": e.get("name"), "score": e.get("score")})
        except Exception:
            pass
    return {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "n_stop": n_stop, "n_pending": len(pending), "n_new": len(new_tech),
            "stop": stop_list, "pending": pending, "new_tech": new_tech}


def live_brief() -> dict:
    """★2026-08-11 百轮#52：每日操作简报——择时/待审批/止损/止盈/组合风险 5 项聚合
    "今天该做什么"一屏结论（actions 页顶部 + 门户）"""
    import glob as _g
    import os as _os
    from pathlib import Path as _P
    def _latest(pat, sub):
        fs = sorted([_P(p) for p in _fast_glob(str(BASE / sub / pat))], key=lambda x: x.stat().st_mtime)
        return fs[-1] if fs else None

    items = []
    # 1) 择时
    _tm = _latest("timing_system_*.json", "output")
    if _tm:
        try:
            tm = json.loads(_tm.read_text(encoding="utf-8"))
            items.append({"cat": "择时", "level": "high" if "不适合" in str(tm.get("level", "")) else
                          ("mid" if "谨慎" in str(tm.get("level", "")) else "ok"),
                          "msg": f"市场择时 {tm.get('level')}（{tm.get('score')} 分）"})
        except Exception:
            pass
    # 1.5) 日历窗口（H16/H17 实证，2026-08-11 百轮#65 接入）
    try:
        from data.calendar_hook import get_window, upcoming
        _cw = get_window()
        if _cw:
            _lv = "mid" if _cw["bonus"] < 0 else "ok"
            items.append({"cat": "日历窗口", "level": _lv,
                          "msg": f"📅{_cw['label']}（{_cw['start']}~{_cw['end']}，全局 {'+' if _cw['bonus']>=0 else ''}{_cw['bonus']} 分，{_cw['evidence']}）"})
        else:
            for _up in upcoming(horizon_days=14):
                items.append({"cat": "日历窗口", "level": "ok",
                              "msg": f"⏳{_up['days_to']} 天后进入 {_up['label']}（{'+' if _up['bonus']>=0 else ''}{_up['bonus']} 分）"})
    except Exception:
        pass
    # 1.6) 大小盘分化度（H27，2026-08-11 百轮#65 接入；|divergence|>10pp 降档提示）
    try:
        # ★2026-10-04：改为双通道读取点（供应商 → 本地兜底 data/cache/breadth/）。
        #   原实现只 glob 供应商目录（且还要 cwd 锚定）⇒ 供应商未交付时这条简报整条静默消失。
        sp, _bch_b, _bfs_b = _breadth_latest()
        if sp:
            dv = sp.get("divergence_60")
            if dv is not None:
                dvpp = abs(float(dv)) * 100
                m60 = sp.get("mkt_mom60")
                # ★2026-09-24：mkt_mom60 缺失时原 m60*100 抛 TypeError → 被本块 except 吞掉 →
                #   简报"大小盘分化"提示整条消失；缺失改为显示「—」
                _m60s = f"{m60*100:+.1f}%" if m60 is not None else "—"
                _srct = "本地兜底" if _bch_b == "local_fallback" else "供应商"
                _tail = f"（{_srct} {sp.get('date')}）"
                if dvpp >= 10:
                    items.append({"cat": "大小盘分化", "level": "mid",
                                  "msg": f"⚠分化 {dvpp:.0f}pp（等权 {_m60s}）——>10pp 建议降档观察{_tail}"})
                elif dvpp >= 5:
                    items.append({"cat": "大小盘分化", "level": "ok",
                                  "msg": f"分化 {dvpp:.0f}pp（等权 {_m60s}）——结构性行情，注意风格{_tail}"})
    except Exception:
        pass
    # 1.7) 全站健康扫描（★百轮#84：dev_auto 8.59 每 4h 产出，页面/API/一致性）
    # ★2026-10-04 修（C4/MEDIUM-8）：同 live_alerts——简报里的"系统健康"条目也必须带扫描时刻，
    #   过期（>24h）显式标"（陈旧）"，否则用户把 29 小时前、当前复跑不可复现的失败当成当前故障。
    try:
        _hs = _latest("health_scan_*.json", "report")
        if _hs:
            hs = json.loads(_hs.read_text(encoding="utf-8"))
            _hs_mt = _hs.stat().st_mtime
            _age_h = round((datetime.now().timestamp() - _hs_mt) / 3600, 1)
            _hs_ts = str(hs.get("ts") or datetime.fromtimestamp(_hs_mt).strftime("%Y-%m-%d %H:%M:%S"))
            _stale = _age_h > 24
            _as_of = {"as_of": _hs_ts, "age_minutes": int((time.time() - _hs_mt) // 60), "stale": _stale}
            if not hs.get("all_ok", True):
                # ★2026-10-05 可读性重写 / ★2026-10-06 与 live_alerts **共用同一实现**
                #   （_health_bad_text()）：原实现两处各写一遍、2026-10-05 只修了一处。
                #   ★2026-10-06 用户报障补修：计划任务项改为**动作前置**——门户「今日要点」
                #   是 2 行截断（.brief-clamp），动作放句尾会被裁掉，用户只剩"4 项未注册"。
                _done, _items, _tail = _health_bad_text(hs)
                _staleCue = ("（该结果为 %s 的旧扫描，当前复跑未复现）" % _hs_ts[:16]) if _stale else ""
                _msg = "%s%s——扫描未全过（%s）%s" % (
                    "；".join(_items), _tail, _done, _staleCue)
                items.append({"cat": "系统健康", "level": "high", "msg": _msg, **_as_of})
            else:
                items.append({"cat": "系统健康", "level": "ok",
                              "msg": f"全站健康（{hs.get('pages',{}).get('ok','?')}/{hs.get('pages',{}).get('n','?')} 页 · {hs.get('apis',{}).get('ok','?')}/{hs.get('apis',{}).get('n','?')} API · 一致性{'✅' if hs.get('consistency') else '❌'}）",
                              **_as_of})
    except Exception:
        pass
    # 1.8) T+5 批次就绪（★百轮#84：#80 预研落地——08-14 首批）
    try:
        _v = live_validation()
        if _v.get("ok") and _v.get("t5_first_due"):
            _d = _v.get("t5_first_due_days")
            items.append({"cat": "验证进度", "level": "ok",
                          "msg": f"T+5 首批 {_v['t5_first_due']} 就绪" + (f"（还有 {_d} 天，{_v['batches'][0]['n']} 只）" if _d and _d > 0 and _v.get('batches') else "已到期可验证")})
    except Exception:
        pass
    # 1.9) 类型降权 + 审批指引（★百轮#94：长短线实盘偏弱类型 → 今日审批从严）
    try:
        _dg = (live_validation().get("diagnosis") or {})
        _dw = _dg.get("down_warn") or []
        if _dw:
            _labels = "、".join(x["label"] for x in _dw)
            items.append({"cat": "类型降权", "level": "mid",
                          "msg": f"{len(_dw)} 类降权提示：{_labels} 实盘偏弱 → 审批从严（卡片带 🔻 标记）"})
            # 审批指引：可关注类型 = 有实盘样本且非降权（value/quality_gap 等观察级）
            _ok_ty = [t["label"] for t in _dg.get("by_type", [])
                      if t["action"] not in ("降权提示", "降权候选") and t["n"] >= 3]
            if _ok_ty:
                items.append({"cat": "审批指引", "level": "ok",
                              "msg": f"实盘健康类型：{'、'.join(_ok_ty)}（正常路径审批）——revalue/短线情绪从严"})
            else:
                items.append({"cat": "审批指引", "level": "mid",
                              "msg": "当前所有有实盘样本的类型均处降权/观察——宁缺毋滥，仅质量折价等新样本类型可审"})
    except Exception:
        pass
    # ★2026-08-16「待审批」提示卡片整体删除（用户要求，与止损条同处理）
    # ★2026-08-16 止损提示条整体删除（含已触发/接近止损，用户要求）
    # 4) 止盈
    _tp = _latest("take_profit_signals_*.json", "logs")
    n_tp = 0
    if _tp:
        try:
            for p in json.loads(_tp.read_text(encoding="utf-8")).get("positions", []):
                if any(s.get("type") in ("target", "pullback", "time") for s in p.get("signals", [])):
                    n_tp += 1
        except Exception:
            pass
    if n_tp:
        items.append({"cat": "止盈", "level": "mid", "msg": f"{n_tp} 只触发止盈信号"})
    # 5) 组合风险
    _pr = _latest("position_risk_*.json", "report")
    if _pr:
        try:
            pr = json.loads(_pr.read_text(encoding="utf-8"))
            fl = pr.get("flags") or {}
            risk_msgs = []
            if fl.get("industry_high"):
                risk_msgs.append(f"单行业超限 {pr.get('top_industry','')}")
            if fl.get("high_corr"):
                risk_msgs.append("组合高相关")
            if fl.get("deep_drawdown"):
                risk_msgs.append(f"{fl.get('deep_drawdown')} 只深回撤")
            if risk_msgs:
                items.append({"cat": "组合风险", "level": "mid", "msg": "、".join(risk_msgs)})
        except Exception:
            pass
    # ★2026-10-09 R333：区分「**需要你动作**的条目」与「**市场级状态**」——
    #   门户状态条原先把 `level in (high|mid)` 的**条数**直接叫「N 条待处理」，
    #   于是「市场择时 不适合买入」（市场级判断，用户无从"处理"）也被算成待处理
    #   （实测 2026-10-09：提示条「今日要点 5 条 · 2 条待处理」中 1 条就是它）。
    #   2026-10-06 已决策「市场判断交回『市场择时』卡独占展示」（见 portal.html 同段注释）
    #   ⇒ 市场级条目在门户计数里标记 todo=False（条目本身仍保留，不隐藏信息）。
    _NON_ACTION_CATS = ("择时",)
    for _it in items:
        _it["todo"] = _it.get("cat") not in _NON_ACTION_CATS
    n_todo = sum(1 for i in items if i.get("todo") and i.get("level") in ("high", "mid"))
    items.sort(key=lambda x: {"high": 0, "mid": 1, "ok": 2}.get(x.get("level"), 2))
    return {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "n": len(items), "n_high": sum(1 for i in items if i["level"] == "high"),
            "n_todo": n_todo,          # ★R333 门户「N 条待处理」的单一真源（== items 里 todo 且 high/mid 的条数）
            "items": items}


def live_calendar() -> dict:
    """★2026-08-11 百轮#53：数据就绪日历——远期池各 horizon（T+1/T+5/T+20/T+60）当前样本数 + 就绪进度
    用户等待数据时的确定性：今天哪些入池股到了哪个 horizon？下一个就绪日是哪天、届时新增多少？
    ★2026-08-12 #150 性能：数据源 mtime 版本缓存（原每次 5.7s 全量重算 → 命中 5ms）"""
    import glob as _g
    import os as _os
    _now = time.time()
    _ver = _bars_version()
    if _cal_cache["data"] is not None and _cal_cache.get("ver") == _ver \
            and _now - _cal_cache["ts"] < 300:
        return _cal_cache["data"]
    from pathlib import Path as _P
    # 交易日历（★#102 双库合并——主库写保护后新交易日只在增量库，单读主库会漏最新日）
    # ★2026-10-04：原内联 DISTINCT 全表扫抽成 _trade_days()（与 backtest_default_range 共用 + 300s 缓存）
    days = _trade_days()
    # 远期池
    fs = sorted([_P(p) for p in _fast_glob(str(BASE / "logs" / "pitch_track_pool_*.json"))],
                key=lambda x: x.stat().st_mtime)
    entries = []
    if fs:
        try:
            entries = json.loads(Path(fs[-1]).read_text(encoding="utf-8")).get("entries", [])
        except Exception:
            entries = []
    horizons = {"t1": 1, "t5": 5, "t20": 20, "t60": 60}

    def _fwd_days(from_date, n):
        """从 from_date 起第 n 个未来交易日（工作日预估：跳周末；bars 未覆盖的未来用日历推）"""
        import datetime as _dt
        try:
            d = _dt.date.fromisoformat(from_date)
        except Exception:
            return None
        cnt = 0
        while cnt < n:
            d += _dt.timedelta(days=1)
            if d.weekday() < 5:
                cnt += 1
        return d.isoformat()

    out = {}
    for h, n in horizons.items():
        have = 0
        rets = []
        due_dates = set()
        for e in entries:
            ed = e.get("entry_date")
            fw = e.get("fwd", {}) or {}
            if fw.get(h) and fw[h].get("ret") is not None:
                have += 1
                rets.append(fw[h]["ret"])   # ★#87 收集已就绪样本收益
                continue
            if ed and ed in days:
                i = days.index(ed)
                j = i + n
                if j < len(days):
                    due_dates.add(days[j])
                else:
                    est = _fwd_days(days[-1], n - (len(days) - 1 - i))
                    if est:
                        due_dates.add(est)   # ★未来日期预估（bars 未覆盖）
        # 下一个就绪日（最早的未来到期日）
        next_due = None
        if due_dates:
            today = days[-1]
            future = sorted(d for d in due_dates if d > today)
            next_due = future[0] if future else sorted(due_dates)[0]
        out[h] = {
            "label": f"T+{n}",
            "have": have,
            "total": len([e for e in entries if e.get("entry_date") in days]),
            "pending": len(due_dates),
            "next_due": next_due,
            # ★#87 已就绪样本平均收益（红涨绿跌口径，UI 用：正=红/负=绿）
            "avg_ret": round(sum(rets) / len(rets), 4) if rets else None,
            "win": round(sum(1 for r in rets if r > 0) / len(rets), 3) if rets else None,
            "n_done": len(rets),
        }
    _out = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "last_trade_day": days[-1] if days else None,
            # ★2026-10-04 修（C5）：回测默认区间由后端下发（页面不再写死 2021-01-01~2025-12-31）
            "backtest_default": backtest_default_range(days),
            "n_entries": len(entries), "horizons": out}
    _cal_cache.update({"ts": _now, "data": _out, "ver": _ver})
    return _out


def live_validation() -> dict:
    """★2026-08-11 百轮#63：策略验证对照——远期池实际 T+1 vs 17 年基准（1 月 horizon）
    "历史说有效，实盘验证中"——各类型实际表现相对基准的超/低预期标记
    ★2026-08-12 百轮#80：双 horizon（T+1/T+5）+ T+5 批次就绪预告（首批 08-14 到期）
    ★2026-08-13 #308 加 120s 缓存（键 = pitch_track_pool mtime，消除 live_brief 内 2 次重复计算）"""
    import glob as _g
    import os as _os
    import datetime as _dt
    from pathlib import Path as _P
    from collections import defaultdict
    def _latest(pat, sub):
        fs = sorted([_P(p) for p in _fast_glob(str(BASE / sub / pat))], key=lambda x: x.stat().st_mtime)
        return fs[-1] if fs else None

    entries = []
    _pool = _latest("pitch_track_pool_*.json", "logs")
    if _pool:
        try:
            entries = json.loads(_pool.read_text(encoding="utf-8")).get("entries", [])
        except Exception:
            entries = []
    # ★#308 缓存：pitch_track_pool 未变（mtime 相同）且 120s 内 → 直接返回
    _pool_ver = _pool.stat().st_mtime if _pool else 0.0
    if _validation_cache["data"] is not None and _validation_cache.get("ver") == _pool_ver \
            and time.time() - _validation_cache["ts"] < 120:
        return _validation_cache["data"]
    # ★#80 实际（双 horizon）
    act = {h: defaultdict(list) for h in ("t1", "t5")}
    for e in entries:
        for h in ("t1", "t5"):
            f = e.get("fwd", {}).get(h)
            if f and f.get("ret") is not None:
                act[h][e.get("otype", "?")].append(f["ret"])
    # 基准（17 年 1 月 horizon）
    # ★2026-09-24 修复（原「高·静默失效」）：原写 `_latest("opportunity_winrates_full_2011_2026.json")`
    #   ——该文件名全库无任何生产者（唯一出现即本行）→ bench 恒空 → 每行 bench_avg/bench_win/diff
    #   全 null → _verdict/_action 永远走"无基准"分支，"低于 17 年基准 → 降权提示/降权候选"这条
    #   规则从未生效（连带 live_opp.down_type、预警中心"类型降权"、live_review.type_status）。
    #   改为与其它同源消费方对齐（deck_server.py /api/winrates、scan.py:2055、registry.py、
    #   strategy/sim_tracks.py:289 都读规范名）：优先 glob logs/opportunity_winrates*.json
    #   （生产者 factors/opportunities/backtest_winrate.py；结构
    #   {results: {otype: {horizon: {winrate, avg_ret, …}}}}，horizon "1" = 1 月持有），
    #   排除 test/_old/calib 旁支文件（同 /api/winrates 口径）；取不到则回退 registry.DEFAULT_WINRATES
    #   （17 年滚动回测实证胜率，唯一真源），并在响应里标明基准来源，不再静默降级。
    bench = {}
    bench_src = "none"
    try:
        _wcs = [Path(x) for x in _fast_glob(str(BASE / "logs" / "opportunity_winrates*.json"))
                + _fast_glob(str(BASE / "logs" / "opp_winrates_*.json"))]
        _wcs = [c for c in _wcs if not any(t in c.name for t in ("test", "_old", "calib"))]
        _wcs.sort(key=lambda x: x.stat().st_mtime)
        if _wcs:
            for ot, r in json.loads(_wcs[-1].read_text(encoding="utf-8")).get("results", {}).items():
                v = r.get("1") or {}
                if v:
                    bench[ot] = {"winrate": v.get("winrate"), "avg_ret": v.get("avg_ret")}
            if bench:
                bench_src = "rolling_backtest:" + _wcs[-1].name
        if not bench:
            # 17 年实证基准（registry 唯一真源）：只有胜率，**没有**平均收益 →
            #   avg_ret 显式留空（不编造）。缺 avg_ret 时 diff 不可算，_action 仍走「实盘胜率」分支，
            #   但 bench_win 不再为 null，且来源可查（数据缺口已声明，非静默）。
            from factors.opportunities.registry import DEFAULT_WINRATES as _DWR
            bench = {ot: {"winrate": wr, "avg_ret": None} for ot, wr in _DWR.items()}
            bench_src = "registry_default_calibrated"
    except Exception:
        bench, bench_src = {}, "none"
    def _horizon_rows(h, hname):
        rows = []
        for ot, vals in sorted(act[h].items()):
            n = len(vals)
            act_avg = sum(vals) / n
            act_win = sum(1 for v in vals if v > 0) / n
            b = bench.get(ot) or {}
            b_avg = b.get("avg_ret")
            diff = (act_avg - b_avg) if (b_avg is not None and n >= 3) else None
            rows.append({
                "otype": ot, "n": n,
                "act_avg": round(act_avg, 4), "act_win": round(act_win, 3),
                "bench_avg": round(b_avg, 4) if b_avg is not None else None,
                "bench_win": b.get("winrate"),
                "diff": round(diff, 4) if diff is not None else None,
            })
        rows.sort(key=lambda x: -(x["diff"] if x["diff"] is not None else -9))
        return rows
    # ★#88 实盘 T+1 归因（为什么偏弱——按类型 + 评分段）
    diag = None
    try:
        from collections import defaultdict as _dd
        by_ot = _dd(list); by_score = _dd(list); by_ot_t5 = _dd(list)   # ★#106 加 t5 样本统计
        for e in entries:
            fw = e.get("fwd") or {}
            t1 = fw.get("t1") or {}
            r = t1.get("ret")
            if r is None:
                continue
            by_ot[e.get("otype", "?")].append(r)
            sc = e.get("score") or 0
            band = "≥90" if sc >= 90 else ("80-90" if sc >= 80 else ("70-80" if sc >= 70 else "<70"))
            by_score[band].append(r)
            # ★#106 T+5 样本（就绪才计入——08-14 首批后自动积累）
            t5 = fw.get("t5") or {}
            if t5.get("ret") is not None:
                by_ot_t5[e.get("otype", "?")].append(t5["ret"])
        # ★#89 类型触发建议（数据驱动决策规则，宁缺毋滥）：
        #   n<3 → 数据不足（继续观察）；diff 无基准 → 中性
        #   diff>+0.01 → 维持；-0.01≤diff≤0.01 → 观察
        #   diff<-0.01 且 n≥3 → 降权候选；diff<-0.02 且 n≥5 → 降权提示（入预警）
        def _verdict(diff, n, bench_ok, win=None):
            if bench_ok and n >= 3:
                if diff > 0.01:
                    return "超预期"
                if diff < -0.01:
                    return "低于预期"
                return "持平"
            if n >= 3:
                return "无基准"
            return "数据不足"
        def _action(diff, n, bench_ok, win=None):
            # 有 17 年基准：diff 判定（#89 规则）
            if bench_ok and n >= 3:
                if diff > 0.01:
                    return "维持"
                if diff < -0.02 and n >= 5:
                    return "降权提示"
                if diff < -0.01:
                    return "降权候选"
                return "观察"
            # ★#93 无基准类型：实盘自身胜率判定（样本足够时——实盘就是参考）
            #   短线情绪等无 17 年日基准，但实盘样本 n≥10 已可统计 → 用实盘胜率
            if n >= 14 and win is not None and win < 0.28:
                return "降权提示"
            if n >= 10 and win is not None and win < 0.35:
                return "降权候选"
            return "观察"
        _TYPE_LABEL = {"value": "低估值", "revalue": "价值重估", "quality_gap": "质量折价",
                       "pv_consensus": "量价共识", "breakout": "突破", "reversal": "反转",
                       "event": "事件", "tech_sentiment": "短线情绪", "momentum": "动量"}
        # 当前触发状态（机会池内该类型数量——按 otype 计）
        _opp_cnt = defaultdict(int)
        try:
            _oppd = json.loads(_latest("opp_pool_*.json", "logs").read_text(encoding="utf-8"))
            for _o in _oppd.get("opportunities", []):
                _opp_cnt[_o.get("otype") or "?"] += 1
        except Exception:
            pass
        diag = {
            "by_type": [],
            "by_score": [{"band": b, "n": len(v), "avg": round(sum(v) / len(v), 4),
                          "win": round(sum(1 for x in v if x > 0) / len(v), 3)}
                         for b, v in sorted(by_score.items())],
        }
        for ot, v in sorted(by_ot.items()):
            n = len(v)
            avg = sum(v) / n
            win = sum(1 for x in v if x > 0) / n
            b = bench.get(ot) or {}
            b_avg = b.get("avg_ret")
            bench_ok = b_avg is not None
            diff = (avg - b_avg) if bench_ok else None
            # ★#106 T+5 自动复核：T+1 降权提示的类型，T+5 样本就绪后复审
            #   t5_n≥5 且 t5_avg>0 且 t5_win≥0.5 → 降权解除（"T+5 恢复"，08-14 首批后自动生效）
            _t5v = by_ot_t5.get(ot) or []
            _t5_n = len(_t5v)
            _t5_avg = (sum(_t5v) / _t5_n) if _t5_n else None
            _t5_win = (sum(1 for x in _t5v if x > 0) / _t5_n) if _t5_n else None
            _action0 = _action(diff, n, bench_ok, win)
            _verdict0 = _verdict(diff, n, bench_ok, win)
            _review_tag = ""
            if _action0 == "降权提示" and _t5_n >= 5:
                if _t5_avg > 0 and _t5_win >= 0.5:
                    _action0 = "观察"      # 降权解除
                    _verdict0 = "T+5 恢复"
                    _review_tag = "｜T+5 恢复（样本" + str(_t5_n) + "，降权解除）"
                else:
                    _review_tag = f"｜T+5 确认偏弱（{_t5_n} 样本 {_t5_avg*100:+.2f}%），维持降权"
            diag["by_type"].append({
                "otype": ot, "label": _TYPE_LABEL.get(ot, ot), "n": n,
                "avg": round(avg, 4), "win": round(win, 3),
                "bench_avg": round(b_avg, 4) if bench_ok else None,
                "bench_win": b.get("winrate"),
                "diff": round(diff, 4) if diff is not None else None,
                "verdict": _verdict0, "action": _action0,
                "t5_n": _t5_n,
                "t5_avg": round(_t5_avg, 4) if _t5_avg is not None else None,
                "t5_win": round(_t5_win, 3) if _t5_win is not None else None,
                "review_tag": _review_tag,
                "trigger_n": _opp_cnt.get(ot, 0),
            })
        diag["by_type"].sort(key=lambda x: (x["diff"] if x["diff"] is not None else -9))
        # 降权提示级类型 → 汇总（供预警/横幅消费；reason 区分"低于基准"vs"实盘胜率偏低"）
        _down_types = [t for t in diag["by_type"] if t["action"] == "降权提示"]
        if _down_types:
            diag["down_warn"] = [{
                "label": t["label"], "n": t["n"], "avg": t["avg"],
                "reason": "低于17年基准" if t["bench_avg"] is not None else "实盘胜率偏低",
                "text": f"{t['label']}({t['n']}只 {t['avg']*100:+.2f}%)",
            } for t in _down_types]
    except Exception:
        pass
    # ★#80 T+5 批次就绪预告（首批 08-14）
    batches = []
    try:
        by_date = defaultdict(list)
        for e in entries:
            by_date[e.get("entry_date") or ""].append(e)
        for ed, es in sorted(by_date.items()):
            n_t5_done = sum(1 for e in es if (e.get("fwd") or {}).get("t5"))
            # ★2026-08-12 百轮后#118：首批样本明细（让 08-14 复核"从抽象变具体"——
            #   用户看到哪几只即将进入复核、当前 T+1 表现如何）
            _samples = []
            if not batches:   # 只给最早批次附明细
                for e in es:
                    _f = e.get("fwd") or {}
                    _t1 = _f.get("t1") or {}
                    _lt = _f.get("latest") or {}
                    _samples.append({
                        "code": e.get("code"), "name": e.get("name"),
                        "otype": e.get("otype"), "t1": _t1.get("ret"),
                        "latest": _lt.get("ret"),
                    })
            batches.append({"entry_date": ed, "n": len(es), "n_t5_done": n_t5_done,
                            "samples": _samples})
    except Exception:
        pass
    t5_due = None
    try:
        # 从最早批次算 T+5 到期日（工作日推算——bars 未覆盖未来交易日，索引法会越界）
        _ed0 = min((b["entry_date"] for b in batches if b["entry_date"]), default=None)
        if _ed0:
            _d0 = _dt.date.fromisoformat(_ed0)
            _cnt, _cur = 0, _d0
            while _cnt < 5:
                _cur += _dt.timedelta(days=1)
                if _cur.weekday() < 5:
                    _cnt += 1
            t5_due = _cur.isoformat()
    except Exception:
        pass
    _res = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "note": ("T+1/T+5 实际 vs 17 年 1 月基准（diff = 实际-基准，n≥3 判超/低预期；"
                     "T+5 无 17 年日基准，对照 T+1 参考）"),
            # ★2026-09-24：基准来源必须可查（原实现无生产者文件 → 静默无基准，页面却标注"vs 17 年基准"）
            "bench_source": bench_src,
            "bench_note": (f"基准 = 滚动回测产物 {bench_src.split(':', 1)[1]}（含 avg_ret，diff 可算）"
                           if bench_src.startswith("rolling_backtest") else
                           ("基准 = registry 17 年实证胜率（2011-2026 / 188 期 / 6 月持有）；"
                            "该真源只有胜率、无 avg_ret → diff 不可算，类型裁决按实盘胜率分支执行"
                            if bench_src == "registry_default_calibrated" else "基准缺失（无法判定超/低预期）")),
            "rows": _horizon_rows("t1", "T+1"),
            "rows_t5": _horizon_rows("t5", "T+5"),
            "batches": batches,
            "t5_first_due": t5_due,
            "t5_first_due_days": max(0, (_dt.date.fromisoformat(t5_due) - _dt.date.today()).days) if t5_due else None,
            "diagnosis": diag,   # ★#88 实盘 T+1 归因（类型/评分段）
            # ★2026-08-12 百轮#102/#106：降权复核计划 + T+5 自动复核状态
            #   08-14 T+5 首批到期 → t5 样本自动积累 → 降权解除/维持自动判定（预埋已生效）
            "review": {
                "note": (f"降权复核：{t5_due} T+5 到期后样本加厚自动复审（解除条件：t5≥5 样本且均值为正胜率≥50%）"
                         if (diag or {}).get("down_warn") and t5_due else
                         "无降权类型（或 T+5 未排期）"),
                "t5_due": t5_due,
                "down_types": [x["label"] for x in ((diag or {}).get("down_warn") or [])],
                "recovered": [t["label"] for t in ((diag or {}).get("by_type") or [])
                              if t.get("verdict") == "T+5 恢复"],
                # ★2026-09-24：t5_avg 为 None 时原写法 `t.get('t5_avg') and round(...)` 短路得 None，
                #   拼出 "质量折价(None%)"；改为无值不拼百分比（保留 label）
                "confirmed": [t["label"] + (f"({_js_round(t['t5_avg']*100, 1)}%)"
                                            if t.get("t5_avg") is not None else "")
                              for t in ((diag or {}).get("by_type") or [])
                              if t.get("review_tag", "").startswith("｜T+5 确认")],
            },
            # ★2026-08-13 #231：批次级复核 + 市场对照（08-14 首批到期的展示层——
            #   pitch_review.py 的批次表/三池/市场基准对照接入 API，pitchtrack 页直接渲染；
            #   复用 risk.pitch_review.review_batch/_pool_stats（异常不阻断，降级空对象））
            "batches_review": _batch_review_payload(entries),
            # ★2026-08-12 百轮后#115：裁决历史（快照仓聚合——降权/观察/维持演进 + 持续天数，
            #   数据底座 = #114 verdict_snapshot 每日落盘）
            "history": _verdict_history(),
            }
    _validation_cache.update({"ver": _pool_ver, "ts": time.time(), "data": _res})
    return _res


# ★2026-08-13 #308：市场基准中位数缓存（_mkt_median 结果确定，跨请求复用——
#   原 JOIN daily_bar 自连接 1866 万行全表扫 1.5s/次，_batch_review_payload 6 次 = 9s 是 portal_dash 慢的根源）
_mkt_median_cache = {}
# 磁盘持久化：跨重启复用（deck_server 重启后冷启动免 6 次全表扫 ≈17s）
_MKT_CACHE_FILE = BASE / "logs" / "mkt_median_cache.json"
try:
    if _MKT_CACHE_FILE.exists():
        _loaded = json.loads(_MKT_CACHE_FILE.read_text(encoding="utf-8"))
        for _k, _v in _loaded.items():
            _parts = str(_k).split("|")
            if len(_parts) == 2:
                _mkt_median_cache[(_parts[0], _parts[1])] = _v
except Exception:
    pass
# live_validation 缓存（键 = pitch_track_pool mtime，消除 live_brief 内 2 次重复计算）
_validation_cache = {"ver": None, "ts": 0.0, "data": None}


def _batch_review_payload(entries: list) -> dict:
    """★2026-08-13 #231：批次复核 + 市场对照（pitch_review 逻辑轻量版，供 /api/live/validation 展示）
    按入池批次聚合：T+1 平均/胜率 + 全市场 T+1 中位对照（选股超额）+ T+5 进度 + 三池分布。
    08-14 首批到期后 t5 自动填充——页面无需改版即可呈现批次质量（alpha vs beta 解读）。"""
    out = {"batches": [], "pool_stats": {}, "note": ""}
    try:
        from collections import defaultdict, Counter
        import sqlite3 as _sq4
        import statistics as _st4
        groups = defaultdict(list)
        for e in entries:
            d = str(e.get("entry_date") or "")[:10]
            if d:
                groups[d].append(e)
        def _mkt_median(d0: str, d1: str):
            """全市场 入池日→次交易日 收益中位数（★#308：两子查询+dict 对齐替代 JOIN 全表扫 + 模块缓存）"""
            _key = (d0, d1)
            if _key in _mkt_median_cache:
                return _mkt_median_cache[_key]
            try:
                # ★2026-10-04 G-a：全市场入池日→次日收益中位数（生产库 bars.db=WAL）→ _connect_ro
                _c4 = _connect_ro(_cache_db('bars.db'), timeout=3)
                _a = dict(_c4.execute(
                    "SELECT code, close FROM daily_bar WHERE date=? AND adjust='qfq'", (d0,)).fetchall())
                _b = dict(_c4.execute(
                    "SELECT code, close FROM daily_bar WHERE date=? AND adjust='qfq'", (d1,)).fetchall())
                _c4.close()
                _v = sorted((_b[c] / _a[c] - 1) for c in _a.keys() & _b.keys() if _a[c])
                _res = round(_st4.median(_v), 4) if _v else None
            except Exception:
                _res = None
            _mkt_median_cache[_key] = _res
            # 落盘（历史 (d0,d1) 收益中位数永久确定，追加复用；异常不阻断）
            try:
                _MKT_CACHE_FILE.write_text(json.dumps({f"{k[0]}|{k[1]}": v for k, v in _mkt_median_cache.items()},
                                                      ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            return _res
        for d0 in sorted(groups):
            ents = groups[d0]
            t1s = [(e.get("fwd") or {}).get("t1") for e in ents if (e.get("fwd") or {}).get("t1")]
            t5s = [(e.get("fwd") or {}).get("t5") for e in ents if (e.get("fwd") or {}).get("t5")]
            r1 = [v["ret"] for v in t1s] if t1s else []
            r5 = [v["ret"] for v in t5s] if t5s else []
            _d1 = t1s[0].get("date") if t1s else None
            _mkt = _mkt_median(d0, _d1) if _d1 and _d1 > d0 else None
            out["batches"].append({
                "batch": d0, "n": len(ents),
                "t1_avg": round(sum(r1) / len(r1), 4) if r1 else None,
                "t1_win": round(sum(1 for r in r1 if r > 0) / len(r1), 4) if r1 else None,
                "t5_avg": round(sum(r5) / len(r5), 4) if r5 else None,
                "t5_win": round(sum(1 for r in r5 if r > 0) / len(r5), 4) if r5 else None,
                "n_t5_done": len(r5),
                "mkt_t1_median": _mkt,
                "excess": round(round(sum(r1) / len(r1), 4) - _mkt, 4) if r1 and _mkt is not None else None,
                # ★2026-08-13 #264：类型构成（otype Counter）——批次双维度解读（类型归因 × 入池时点市场环境）
                "types": dict(Counter(str(e.get("otype") or "?") for e in ents)),
            })
        # 三池分布
        _pc = {"auto_pitch": "🅰", "machine_top01": "🅱", "human_select": "🅲"}
        pgrp = defaultdict(list)
        for e in entries:
            _pt = e.get("pool_type") or "unmarked"
            pgrp[_pt].append(e)
        for pt, pes in pgrp.items():
            t5s = [(e.get("fwd") or {}).get("t5") for e in pes if (e.get("fwd") or {}).get("t5")]
            r5 = [v["ret"] for v in t5s] if t5s else []
            out["pool_stats"][pt] = {
                "name": _pc.get(pt, "🅾" if pt == "unmarked" else pt),
                "n": len(pes), "n_t5_done": len(r5),
                "t5_avg": round(sum(r5) / len(r5), 4) if r5 else None,
                "t5_win": round(sum(1 for r in r5 if r > 0) / len(r5), 4) if r5 else None,
            }
        out["note"] = "选股超额 = 批次 T+1 平均 − 全市场中位（正=选股优于市场）；08-14 首批 T+5 到期自动填充"
    except Exception as e:
        out["note"] = f"批次复核暂不可用（{str(e)[:60]}）"
    return out


def _verdict_history(days: int = 60) -> dict:
    """读裁决快照仓 → 类型演进时间线 + 降权持续天数（同日期多份去重取最新）"""
    import glob as _g
    import os as _os
    _snaps = []
    for _f in sorted(_fast_glob(str(BASE / "logs" / "verdict_snapshot_*_*.json")))[-days * 6:]:
        try:
            _snaps.append(json.loads(Path(_f).read_text(encoding="utf-8")))
        except Exception:
            continue
    if not _snaps:
        return {"n": 0, "timeline": {}, "down_days": {}}
    _by_d = {}
    for _s in _snaps:
        _by_d[_s.get("date", "")] = _s
    _snaps = [_by_d[d] for d in sorted(_by_d)]
    _timeline = {}
    for _s in _snaps:
        _d = _s.get("date", "")
        for _t in _s.get("by_type") or []:
            _ot = _t.get("otype") or "?"
            _timeline.setdefault(_ot, []).append({"d": _d[5:], "a": _t.get("action"), "n": _t.get("n")})
    _down_days = {}
    for _ot, _seq in _timeline.items():
        _n = 0
        for _x in reversed(_seq):
            if _x["a"] in ("降权提示", "降权候选"):
                _n += 1
            else:
                break
        if _n:
            _down_days[_ot] = _n
    return {"n": len(_snaps), "first": _snaps[0].get("date", ""), "last": _snaps[-1].get("date", ""),
            "timeline": _timeline, "down_days": _down_days}


def live_review() -> dict:
    """★2026-08-11 百轮#37 审批复盘：历史审批 buy 记录 × 远期池实际收益交叉
    回答"审批过的买入实际表现如何"（t1/t5/t20 + 环境留痕），决策质量闭环"""
    import glob as _g
    import os as _os
    _dcur = None
    _dfs = sorted(_fast_glob(str(BASE / "logs" / "deck_decisions_*.json")), key=_os.path.getmtime)
    if _dfs:
        try:
            _dcur = json.loads(Path(_dfs[-1]).read_text(encoding="utf-8"))
        except Exception:
            _dcur = None
    buys = []
    if isinstance(_dcur, list):
        seen = set()
        for x in _dcur:
            if x.get("action") != "buy":
                continue
            k = (x.get("code"), x.get("date"))
            if k in seen:
                continue
            seen.add(k)
            buys.append(x)
    # 远期池 fwd（最新）
    pool_map = {}
    _pfs = sorted(_fast_glob(str(BASE / "logs" / "pitch_track_pool_*.json")), key=_os.path.getmtime)
    if _pfs:
        try:
            _pool = json.loads(Path(_pfs[-1]).read_text(encoding="utf-8"))
            for e in _pool.get("entries", []):
                pool_map[e.get("code")] = e
        except Exception:
            pass
    rows = []
    # ★2026-08-12 百轮#104：类型当前状态映射（该审批股类型现在是否降权——复盘时知道
    #   "这笔 revalue 买入的类型现处降权提示"——实盘裁决体系延伸到历史视图）
    #   注：远期池 entry 只有 otype（英文），by_type 以 otype 为键
    _ts_map = {}
    try:
        for _t in ((live_validation().get("diagnosis") or {}).get("by_type") or []):
            _ts_map[_t.get("otype")] = {"label": _t.get("label"), "action": _t.get("action")}
    except Exception:
        pass
    for b in buys:
        code = b.get("code", "")
        pe = pool_map.get(code, {})
        fw = pe.get("fwd", {}) or {}
        _ot = pe.get("otype") or ""
        _ts = _ts_map.get(_ot)
        row = {
            "code": code, "name": pe.get("name", code),
            "decide_date": b.get("date"), "env_level": b.get("env_level") or "—",
            "env_score": b.get("env_score"),
            "entry_date": pe.get("entry_date"),
            "otype": _ot,
            "otype_name": (_ts or {}).get("label", _ot),
            "type_status": _ts["action"] if _ts else None,
            "t1": (fw.get("t1") or {}).get("ret"),
            "t5": (fw.get("t5") or {}).get("ret"),
            "t20": (fw.get("t20") or {}).get("ret"),
            "latest": (fw.get("latest") or {}).get("ret"),
            "in_pool": bool(pe),
        }
        rows.append(row)
    # ★2026-08-11 百轮#60：审批质量分层统计——按环境档位（适合/谨慎/不适合/历史未记）× T+1 表现
    #   样本积累后回答"我在什么环境下审批的质量最高"（env_level 08-11 起留痕，历史审批归"未记"）
    env_groups = {}
    for r in rows:
        if r.get("t1") is None:
            continue
        env = r.get("env_level") or "历史未记"
        g = env_groups.setdefault(env, {"n": 0, "win": 0, "sum_ret": 0.0})
        g["n"] += 1
        if r["t1"] > 0:
            g["win"] += 1
        g["sum_ret"] += r["t1"]
    env_summary = []
    for env, g in sorted(env_groups.items()):
        env_summary.append({"env": env, "n": g["n"],
                            "winrate": round(g["win"] / g["n"], 3),
                            "avg_ret": round(g["sum_ret"] / g["n"], 4)})
    return {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "n_approved": len(rows), "rows": rows,
            "env_summary": env_summary}


_minute_meta_cache = {"ts": 0, "k5": "", "i1": ""}


def _minute_node() -> dict:
    """★#341 分钟数据环节自检；★2026-09-12 改为「可选能力」语义（未接入不再当断链）。

    因子产物（上游/外部交付；本开源包**不含生成器**，分钟原始数据也不随包分发）：
      - 5 分钟因子：data/minute/kline5m_factors.parquet
      - 1 分钟因子：data/minute/intraday_factors_v2.parquet
    状态 state：ready（覆盖最新交易日）/ stale（滞后）/ pending（原始分钟数据已就绪、因子未生成）/ off（未接入）
    ★关键：内容日期检查（读 parquet date max，10min 缓存）只靠 mtime 会误判"文件新鲜但内容滞后"（#123 竞价信号教训）。"""
    from pathlib import Path as _P
    # ★2026-09-24：cwd 相对 "data/minute" → BASE 锚定（非仓库根时分钟环节误判 off/未接入）
    _root = BASE / "data" / "minute"
    _k5 = _root / "kline5m_factors.parquet"
    _i1 = _root / "intraday_factors_v2.parquet"
    # 最新交易日（完整交易日门槛 4000 只，双库合并与 live_chain 同基准）
    _latest_td = None
    try:
        from data.cache import DailyCache
        _latest_td = str(DailyCache().latest_trade_date() or "") or None
    except Exception:
        pass
    # 内容日期缓存（10min）；★#347 性能：pyarrow 读 parquet statistics 秒级（0.1s），
    #   替代 pandas read_parquet 全读单列（689w/1443w 行  3.3s）门户冷启动 6s 主凶
    _now = time.time()
    # ★2026-09-14：缓存键加入两产物的 (exists, mtime)——原纯 10min TTL，
    #   产物刚生成时旧空值会继续缓存 10 分钟 → 门户短时仍显示
    #   「内容日期未知/待生成」（实测新建产物后误报）。
    try:
        _cache_key = tuple((str(_p2), _p2.exists(), _p2.stat().st_mtime if _p2.exists() else 0)
                           for _p2 in (_k5, _i1))
    except Exception:
        _cache_key = None
    if (_now - _minute_meta_cache.get("ts", 0) < 600
            and _minute_meta_cache.get("key") == _cache_key):
        _k5cov, _i1cov = _minute_meta_cache["k5"], _minute_meta_cache["i1"]
    else:
        _k5cov, _i1cov = "", ""

        def _parquet_max_date(path):
            try:
                import pyarrow.parquet as _pq
                _pf = _pq.ParquetFile(str(path))
                _md2 = _pf.metadata
                # ★#358 只扫最后一个 row group（date 按时间升序分块，最大值在最后一块），
                #   避免遍历全部 row group（172MB 全市场 5min 因子有数百 row group  2.4s 慢点）
                _date_col = None
                for _j in range(_md2.schema.num_columns if hasattr(_md2.schema, 'num_columns') else 0):
                    if _md2.schema.column(_j).name == "date":
                        _date_col = _j
                        break
                if _date_col is None:
                    # 回退：从 row group 0 的列名找
                    _rg0 = _md2.row_group(0)
                    for _j in range(_rg0.num_columns):
                        if _rg0.column(_j).path_in_schema == "date":
                            _date_col = _j
                            break
                _last_rg = _md2.row_group(_md2.num_row_groups - 1)
                if _date_col is not None and _date_col < _last_rg.num_columns:
                    _col = _last_rg.column(_date_col)
                    if _col.statistics and _col.statistics.max is not None:
                        return str(_col.statistics.max)
                # 兜底：全扫（极少触发）
                _maxes = []
                for _i in range(_md2.num_row_groups):
                    _rg = _md2.row_group(_i)
                    for _j in range(_rg.num_columns):
                        _col = _rg.column(_j)
                        if _col.path_in_schema == "date" and _col.statistics and _col.statistics.max is not None:
                            _maxes.append(str(_col.statistics.max))
                return max(_maxes) if _maxes else ""
            except Exception:
                return ""
        try:
            if _k5.exists():
                _k5cov = _parquet_max_date(_k5)
            if _i1.exists():
                _i1cov = _parquet_max_date(_i1)
            _minute_meta_cache.update({"ts": _now, "k5": _k5cov, "i1": _i1cov, "key": _cache_key})
        except Exception:
            pass
    # 统一日期格式（8 位 YYYYMMDD  YYYY-MM-DD，与 bars.db / DailyCache 对齐比较）
    def _fmt8(s):
        s = str(s or "")
        return f"{s[:4]}-{s[4:6]}-{s[6:]}" if len(s) == 8 and s.isdigit() else s
    _k5cov, _i1cov = _fmt8(_k5cov), _fmt8(_i1cov)

    # 原始分钟数据（用户自行获取）：区分「没数据」与「有数据但没生成因子」
    _raw_files = []
    try:
        _raw_files += list((_root / "download" / "1m_price_zip").glob("*.zip"))
        _raw_files += list((_root / "download" / "5m_price_zip").glob("*.zip"))
        _raw_files += list((_root / "incr_parquet").glob("*.parquet"))
    except Exception:
        pass

    _note, _ok, _age, _state = [], False, None, "off"

    def _src_cov(sub: str) -> str:
        """分钟**供应商数据**最近一次「本机回填动作」的时间（"" = 近 24h 没跑过）。

        ★2026-11-16：分钟因子的真源是**供应商分钟数据**（minute.db 近端面板 + 数据源软件回填），
          不是 `data/minute/backfill/*.parquet`（历史归档，实测只到 20261105、无 date 列）。
          所以「因子滞后」要拆两类：
            ① 本机 24h 内**已经跑过/正在跑**回填仍没有最新交易日的数据 ⇒ **供应商未交付**
               （supplier_lag，不进断链 —— 与竞价信号同口径）；
            ② 24h 内根本没跑过回填 ⇒ 我们自己的问题（真 stale）。
          判据只读日志文件名与末行 rc，不读 26 GB 的 minute.db（trade_time 无索引，全扫不可接受）。
        """
        try:
            fs = sorted((BASE / "logs").glob("task_*LWQuant-MinuteBackfill_*.log"),
                        key=lambda p: p.stat().st_mtime)
            if not fs:
                return ""
            newest = fs[-1]
            age = time.time() - newest.stat().st_mtime
            if age > 86400:
                return ""
            tail = newest.read_text(encoding="utf-8", errors="replace")[-4000:]
            # ★2026-11-17：区分「真的还在跑」与「跑过但没记 rc（被强杀/机器睡眠）」——
            #   原实现只看有没有 rc=0，被杀的进程会永远显示「（进行中）」（实测凌晨kill后仍显示）。
            _idle_min = (time.time() - newest.stat().st_mtime) / 60
            if "rc=0" in tail:
                _st = "rc=0"
            elif _idle_min <= 10:
                _st = "进行中"
            else:
                _st = "未记 rc（终态未知）"
            return "%s（%s）" % (datetime.fromtimestamp(newest.stat().st_mtime).strftime("%m-%d %H:%M"), _st)
        except Exception:                                            # noqa: BLE001
            pass
        return ""

    if _k5.exists() or _i1.exists():
        if _k5.exists():
            _age = round((datetime.now().timestamp() - os.path.getmtime(_k5)) / 3600, 1)
            if _k5cov:
                _ok5 = (not _latest_td) or _k5cov >= _latest_td
                _note.append(("5m因子至%s（当日✓）" % _k5cov) if _ok5
                             else ("5m因子至%s（最新交易日%s，滞后）" % (_k5cov, _latest_td)))
            else:
                # ★读不到内容日期（缺 pyarrow / 非标准 parquet）→ 退回文件新鲜度，别误报“滞后”
                _ok5 = _age is not None and _age < 48
                _note.append("5m因子文件已就位（%.1fh 前更新）；内容日期未知（缺 pyarrow 或非标准 parquet），按文件时间判断" % (_age or 0))
            _ok = _ok5
        else:
            _note.append("5m因子缺失")
        if _i1.exists():
            # 2026-09-14：原写死「（数据，滞后3-5天）」那是上游私有产物口径。
            #   现本地生成器（data/build_minute_factors.py）随日链更新，改与 5m 同样
            #   按「内容日期 vs 最新交易日」判新鲜度，避免误报滞后。
            if _i1cov:
                _ok1 = (not _latest_td) or _fmt8(_i1cov) >= _latest_td
                _note.append(("1m因子至%s（当日）" % _i1cov) if _ok1
                             else ("1m因子至%s（最新交易日%s，滞后）" % (_i1cov, _latest_td)))
            else:
                _note.append("1m因子文件已就位（内容日期未知）")
        else:
            _note.append("1m因子缺失")
        _state = "ready" if _ok else "stale"
    elif _raw_files:
        _state = "pending"
        _note.append("待生成：原始分钟数据已就绪（%d 个文件），但缺因子产物 "
                     "data/minute/kline5m_factors.parquet / intraday_factors_v2.parquet" % len(_raw_files))
    else:
        _state = "off"
        _note.append("未接入（可选能力）：分钟原始数据与因子产物都不随包分发——"
                     "把数据放 data/minute/download/ 下的 1m_price_zip / 5m_price_zip 后，"
                     "由上游分钟因子管道产出 data/minute/*.parquet 即自动生效")
    # ★2026-11-16：区分「供应商未交付」与「我们没生成因子」——前者不进断链（与竞价信号同口径），
    #   后者才是真 stale。判据：24h 内是否跑过分钟回填且成功（见 _src_cov）。
    if _state == "stale" and _latest_td:
        _last_ok = _src_cov("5m") or _src_cov("1m")
        if _last_ok:
            _state = "supplier_lag"
            _note.append("★供应商未交付：本机 %s 已触发分钟回填，仍没有覆盖 %s 的分钟数据；"
                         "补到后跑 data/build_minute_factors.py 即可刷新" % (_last_ok, _latest_td))
    return {"name": "分钟数据", "ok": _ok, "optional": True, "state": _state,
            "age_h": _age, "file": _k5.name if _k5.exists() else None,
            "date": _k5cov, "date_kind": "data", "note": "；".join(_note)}


def _extract_content_date(name: str, data) -> str:
    """★#345 从各环节 JSON 提取「数据内容日期」（YYYY-MM-DD）——判断数据是否覆盖到最新交易日。
    各环节字段：date / pool_date（数据日）；updated_at / ts / generated_at（生成时间，取日期）。
    竞价信号顶层 keys 是 8 位日期（如 20260506）。"""
    if not isinstance(data, dict):
        return ""
    try:
        if name == "竞价信号":
            keys = [k for k in data.keys() if isinstance(k, str) and k.isdigit() and len(k) == 8]
            if keys:
                m = max(keys)
                return f"{m[:4]}-{m[4:6]}-{m[6:]}"
            return ""
        for k in ("date", "pool_date", "updated_at", "ts", "generated_at"):
            v = data.get(k)
            if isinstance(v, str) and len(v) >= 10:
                return v[:10]
    except Exception:
        pass
    return ""


# ══════════════════════════════════════════════════════════════════════════════
# ★R158（2026-10-08）：决策链 ×「完整数据管道」的**运行中口径**
#
# 用户报障（原样）：门户「更新全域数据」点了以后，决策链仍是一屏红——
#   「4/13 环节数据已到 2026-10-08 · 1 供应商滞后 · 8 断链(观察池、新择时、今日信号、机会池、
#     Pitch 长线、Pitch 短线、止盈引擎、分钟数据)」，互补视图还劝「建议更新 daily_bar,
#     valuation, moneyflow, …」16 个数据域。
# 实测根因（2026-10-08 21:03）：**完整管道正在跑**（手动链 19:17:05 启动，2 小时后仍停在
#   第 10 步「分钟数据回填」），而 8 个"断链"环节里有 7 个正是本次运行**后面的步骤**要重算的
#   （三层池 / 新择时系统 / 今日信号 / 机会扫描 / Pitch v2 / 科技线 Pitch / 实盘止盈扫描），
#   剩下 1 个（分钟数据）当时正在被第 10 步重算。⇒ 不是链断了，是**这条链还没跑到**。
#
# 处置：引入 state=updating（**只影响"运行中"的展示口径**）——
#   覆盖它的管道步骤还没跑完 ⇒ 不计入断链；ok 仍为 false（数据确实还没到最新交易日，不粉饰）。
#   ★覆盖步已经跑完（成功或失败）产物却仍旧 ⇒ 仍是真断链，如实标红（不许拿"在跑"当免罪牌）。
# ══════════════════════════════════════════════════════════════════════════════
_PIPE_CACHE = {"ts": 0.0, "data": None}
_PIPE_MAP_CACHE = {"ts": 0.0, "data": None}


def _parse_pipeline_log(text: str) -> dict:
    """从管道日志文本解析**步骤进度**（★纯函数：守卫可直接喂合成文本，不碰真实运行现场）。

    实测日志形状（logs/manual_update_20261008_191705.log）::

        ▶ 分钟 7z 增量 → parquet ...
        [2026-10-08 19:17:06] ▶ 分钟 7z 增量 → parquet ...
          ✓ 分钟 7z 增量 → parquet 完成 (1s) | ...
          ✗ 个股资金流日更 失败: 子步骤返回失败（见上方 run_step 输出） (5400s)

    ⇒ 同一步骤会以**两种前缀各出现一次**（worker 的 step() 与 daily_pipeline.run_step()
      各打一遍）⇒ 只对**相邻**重名去重即可（实测两行紧邻）。
    返回 {steps(按序), steps_done, step(当前), step_index}；解析不到就返回空（调用方兜底）。
    """
    import re as _re
    steps: list = []
    done = set()
    for line in (text or "").splitlines():
        _s = _re.match(r"^\s*(?:\[[^\]]*\]\s*)?▶\s*(.+?)\s*\.\.\.\s*$", line)
        if _s:
            _nm = _s.group(1).strip()
            if _nm and (not steps or steps[-1] != _nm):
                steps.append(_nm)
            continue
        _d = _re.match(r"^\s*(?:\[[^\]]*\]\s*)?[✓✗]\s*(.+?)\s*(?:完成|失败)", line)
        if _d:
            done.add(_d.group(1).strip())
    return {"steps": steps, "steps_done": sorted(done),
            "step": (steps[-1] if steps else ""), "step_index": (len(steps) or None)}


def _pipeline_progress(ttl: float = 20.0) -> dict:
    """正在运行的**完整数据管道**进度快照（门户手动链 / 定时日链）。

    运行态取自 data/manual_update.py::check_busy()（**单一事实来源**：状态文件 + pid 存活 +
    自动程序进程扫描），进度取自该次运行的日志 ⇒ **不写死任何步骤清单**；
    步骤总数取**上一次完成的同类运行**（manual_update_*_done.json 的 summary 长度）。
    20s 缓存：门户 60s 轮询一次，避免每轮都做一次 psutil 进程扫描。
    """
    _now = time.time()
    if _PIPE_CACHE["data"] is not None and _now - _PIPE_CACHE["ts"] < ttl:
        return _PIPE_CACHE["data"]
    out = {"running": False, "kind": "", "reason": "", "started_at": "", "elapsed_min": None,
           "step": "", "step_index": None, "steps_total": None, "steps": [], "steps_done": []}
    try:
        from data.manual_update import check_busy
        _busy, _reason, _detail = check_busy()
    except Exception:
        _busy, _reason, _detail = False, "", {}
    if _busy:
        out["running"] = True
        out["reason"] = _reason
        _ts = str((_detail or {}).get("ts") or "")
        out["kind"] = "manual" if _ts else "auto"
        out["started_at"] = str((_detail or {}).get("started_at") or "")
        _log = None
        try:
            if _ts:
                _c = BASE / "logs" / f"manual_update_{_ts}.log"
                _log = _c if _c.exists() else None
            if _log is None:                       # 触发锁阶段（worker 还没建日志）→ 取最新一份
                _ls = sorted(_fast_glob(str(BASE / "logs" / "manual_update_2*.log")),
                             key=os.path.getmtime)
                _log = Path(_ls[-1]) if _ls else None
            if _log is None:                       # 自动程序运行中（定时日链，时刻见 tasks.yaml）
                _ls = sorted(_fast_glob(str(BASE / "logs" / "daily_pipeline_2*.log")),
                             key=os.path.getmtime)
                _log = Path(_ls[-1]) if _ls else None
            if _log is not None:
                # 只读尾部 400KB（日志可能很长，链路 60s 轮询一次；步骤名都在尾部附近）
                _sz = _log.stat().st_size
                with open(_log, "r", encoding="utf-8", errors="replace") as _fh:
                    if _sz > 400_000:
                        _fh.seek(_sz - 400_000)
                        _fh.readline()                 # 丢弃被截断的首行
                    out.update(_parse_pipeline_log(_fh.read()))
                out["log"] = _log.name
        except Exception:
            pass
        try:
            _dones = sorted(_fast_glob(str(BASE / "logs" / "manual_update_*_done.json")),
                            key=os.path.getmtime)
            if _dones:
                _sm = json.loads(Path(_dones[-1]).read_text(encoding="utf-8")).get("summary") or []
                if _sm:
                    out["steps_total"] = len(_sm)
        except Exception:
            pass
        if out["started_at"]:
            try:
                out["elapsed_min"] = int((datetime.now() - datetime.strptime(
                    out["started_at"], "%Y-%m-%d %H:%M:%S")).total_seconds() // 60)
            except Exception:
                pass
    _PIPE_CACHE.update({"ts": _now, "data": out})
    return out


def _chain_pipeline_map(ttl: float = 300.0) -> dict:
    """环节 → 覆盖它的管道步骤**子串**（config/chain_pipeline.yaml，缺失回退 .example）。

    ★"会变的东西放配置"（铁律 #2）：步骤名/环节覆盖关系不进代码。
      映射缺失 ⇒ 返回 {} ⇒ 决策链**不做任何猜测**（保持"数据日 vs 最新交易日"原判）。
    """
    if _PIPE_MAP_CACHE["data"] is not None and time.time() - _PIPE_MAP_CACHE["ts"] < ttl:
        return _PIPE_MAP_CACHE["data"]
    _out: dict = {}
    for _nm in ("chain_pipeline.yaml", "chain_pipeline.yaml.example"):
        _p = BASE / "config" / _nm
        if not _p.exists():
            continue
        try:
            import yaml as _y
            _d = _y.safe_load(_p.read_text(encoding="utf-8")) or {}
            _out = {str(k): [str(x) for x in (v or [])]
                    for k, v in (_d.get("nodes") or {}).items()}
        except Exception:
            _out = {}
        break
    _PIPE_MAP_CACHE.update({"ts": time.time(), "data": _out})
    return _out


def _mark_pipeline_updating(nodes: list, pipe: dict, mapping: dict) -> list:
    """把「本次运行还没跑到、但会重算它」的非最新环节标成 state=updating，返回被标环节名。

    ★纯函数（不读盘、不碰缓存）⇒ 守卫可喂合成数据直接断言（新增用例见
      validation/check_chain_semantics.py 的 ④）。
    判据（三条同时成立）：
      ① 管道正在跑；
      ② 该环节**不在** ok / flat / off / pending / supplier_lag 之列（后四类各有一套既有口径）；
      ③ 映射表里**登记了**覆盖步，且这些覆盖步**尚未跑完**（未启动，或已启动但没打完成标记）。
        覆盖步全都跑完了（成功或失败）⇒ 产物仍旧 = **真断链**，如实标红。
    ★映射表里没登记的环节不做猜测（保持原判）；ok 一律不改（updating 不是"已最新"）。
    """
    if not (pipe or {}).get("running"):
        return []
    started = list((pipe or {}).get("steps") or [])
    done = set((pipe or {}).get("steps_done") or [])
    idx, tot = (pipe or {}).get("step_index"), (pipe or {}).get("steps_total")
    cur = (pipe or {}).get("step") or ""
    marked = []
    for nd in (nodes or []):
        if nd.get("ok") or nd.get("state") in ("flat", "off", "pending", "supplier_lag"):
            continue
        toks = [t for t in (mapping.get(nd.get("name")) or []) if t]
        if not toks:
            continue
        hit = [s for s in started if any(t in s for t in toks)]
        pend = [s for s in hit if s not in done]
        if hit and not pend:
            continue                                   # 覆盖步都跑完了 → 真断链，不豁免
        cover = pend[0] if pend else "、".join(toks)    # 未启动时给出"待跑"的步骤特征
        nd["state"] = "updating"
        nd["updating_step"] = cover
        nd["note_raw"] = nd.get("note") or ""
        nd["note"] = ("待重算：完整管道运行中（第 %s/%s 步%s），本环节由「%s」重算，完成后自动判定"
                      % (idx or "?", tot or "?", (f" · {cur}" if cur else ""), cover))
        marked.append(nd.get("name"))
    return marked


def live_chain() -> dict:
    """★2026-08-11 百轮#16 决策链状态：数据管道 → 各环节最新数据日期/新鲜度（一条链看全系统）
    环节：观察池 → 择时 → 今日信号 → 机会池 → Pitch 长线/短线 → 持仓 → 止盈 → 风控 → 远期池
    ★2026-08-12 #150 性能：数据源 mtime 版本缓存（原每次 1.9s → 命中 5ms）
    ★#345 改造：每环节返回「数据内容日期 date」，对照最新交易日 latest_td 判定是否覆盖到最新
    （原只返回 age_h 文件新鲜度，用户点开看到"几小时前"无法判断数据到底新不新）"""
    import glob as _g
    import os as _os
    from pathlib import Path as _P
    _now = time.time()
    _ver = _bars_version()
    if _chain_cache["data"] is not None and _chain_cache.get("ver") == _ver \
            and _now - _chain_cache["ts"] < 120:
        return _chain_cache["data"]
    # ★#345 最新交易日（完整交易日门槛 ≥4000 只，双库合并）——统一各环节对照基准
    _latest_td = ""
    try:
        from data.cache import DailyCache
        _latest_td = str(DailyCache().latest_trade_date() or "")
    except Exception:
        pass
    # ★2026-10-03：产物内**没有数据日期字段**的环节（date 只能来自生成时刻 ts/generated_at）
    _CHAIN_DATE_GENERATED = {"止盈引擎", "风控", "远期池", "实盘裁决"}
    CHAIN = [
        ("观察池", "output", "pool_layers_*.json"),
        ("新择时", "output", "timing_system_*.json"),
        ("今日信号", "output", "daily_signal_*.json"),
        # ★2026-10-03 修复：原 pattern `auction_signal_*.json` 同时命中
        #   logs/auction_signal_sina_*.json（数据源软件 auction 域每天固定 30 只的窄回填），
        #   因 mtime 最新被选为「本环节文件」→ 链上看到的是 8 天 × 30 只，而原生文件是
        #   82 天 × 每日中位 300 只（09-30 有 388 只）。改为只匹配原生时间戳文件
        #   （`auction_signal_<8位日期>_<6位时刻>.json`），排除 `auction_signal_sina_*`。
        ("竞价信号", "logs", "auction_signal_[0-9]*.json"),
        ("机会池", "logs", "opp_pool_*.json"),
        ("Pitch 长线", "logs", "pitch_v2_*.json"),
        ("Pitch 短线", "logs", "tech_pitch_*.json"),
        ("持仓", "logs", "portfolio_*.json"),
        ("止盈引擎", "logs", "take_profit_signals_*.json"),
        ("风控", "logs", "stock_risk_map_*.json"),
        ("远期池", "logs", "pitch_track_pool_*.json"),
        ("实盘裁决", "logs", "pitch_track_pool_*.json"),   # ★2026-08-12 百轮#97：实盘裁决体系（样本+基准双源，pitch_track_pool 主）
    ]
    nodes = []
    for name, sub, pat in CHAIN:
        fs = sorted([_P(p) for p in _fast_glob(str(BASE / sub / pat))],
                    key=lambda x: x.stat().st_mtime)
        # ★2026-08-11 百轮#57 → ★#341 分钟数据环节（修复：检查根目录分钟因子 parquet，非旧 incr_parquet）
        if name == "远期池":
            try:
                nodes.append(_minute_node())
            except Exception:
                nodes.append({"name": "分钟数据", "ok": False, "age_h": None, "file": None, "date": ""})
        if not fs:
            nodes.append({"name": name, "ok": False, "age_h": None, "file": None, "date": ""})
            continue
        f = fs[-1]
        try:
            mt = _os.path.getmtime(f)
        except Exception:
            mt = None
        age_h = round((datetime.now().timestamp() - mt) / 3600, 1) if mt else None
        # ★#345 内容日期（数据覆盖到哪天）；读不到 → 回退文件新鲜度（age_h < 48）
        _cdate = ""
        try:
            _cdate = _extract_content_date(name, json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            pass
        if _cdate and _latest_td:
            _ok = _cdate >= _latest_td
        else:
            _ok = age_h is not None and age_h < 48
        _nd = {"name": name, "ok": _ok, "age_h": age_h, "file": f.name, "date": _cdate}
        # ★2026-10-03：这 4 个环节的产物**没有数据日期字段**，`_extract_content_date` 只能
        #   回退到 ts/generated_at（生成时刻）。假期重跑会得到 date=放假当天，看着像"最新"。
        #   实测证据：logs/stock_risk_map 的 4 个版本（09-29/09-30/10-03×2）剔除 date 后
        #   内容指纹完全相同 ⇒ date 是生成戳。此处**如实标注** date_kind=generated，
        #   不再让人误把它当数据日期（判 ok 的依据仍是 latest_td 对照，不变）。
        #   ★2026-11-21：原实现把这段口径塞进 note ⇒ 每行 50+ 字、前端只能硬截 34 字，
        #   实测窄屏截成「…为生成…」且把名称/日期挤到换行。口径改放 date_note（前端只做
        #   title / 「生成于」标签），note 留给真正有信息量的状态（如实盘裁决的降权结论）。
        if name in _CHAIN_DATE_GENERATED:
            _nd["date_kind"] = "generated"
            _nd["date_note"] = (f"产物内无数据日期字段；date={_cdate} 为生成时刻而非数据日期，"
                                f"判新基准为最新交易日 {_latest_td or '（未知）'}")
        else:
            _nd["date_kind"] = "data"
        # ★#123 → #345 竞价信号：内容日期 < 最新交易日 → 明确滞后（1 分钟竞价数据未更新）
        #   ★#381 note 加"供应商"关键词——check_consistency 按"内容滞后/供应商"过滤判定 supplier-lag（非系统断链），
        #   原"1分钟竞价数据未更新"不含关键词被误判 hard failure → 每晚 health_scan 假 ❌
        if name == "竞价信号" and _cdate and _latest_td and _cdate < _latest_td:
            _nd["ok"] = False
            _nd["state"] = "supplier_lag"        # ★2026-10-01：与 check_consistency 的 supplier-lag 口径一致
            _nd["note"] = f"数据至 {_cdate}，滞后于最新交易日 {_latest_td}（供应商1分钟竞价数据未交付，需数据新版或 Tushare 分钟权限）"
        # ★2026-10-01 修复「持仓永久显示滞后 + 无法自证正常」：
        #   logs/portfolio_*.json 是**成交驱动**的快照（买入/卖出才写）——空仓或长期无成交时它必然停在
        #   最后一次成交日（实测 2026-09-16，链上显示滞后 374h），用户会误以为引擎断更。
        #   真正「每个交易日都必须更新」的是持仓盯市产物：report/position_risk_*.json（有 date/n_holdings）
        #   与 logs/take_profit_signals_*.json（有 ts）。因此持仓环节按**盯市数据**判新鲜度，
        #   组合快照日期只作为说明；空仓则明确标 flat（正常），不再算断链。
        if name == "持仓":
            _mark_date, _n_hold = "", None
            try:
                _pr = _read("position_risk_*.json", "report") or {}
                _mark_date = str(_pr.get("date") or "")[:10]
                if _pr.get("n_holdings") is not None:
                    _n_hold = int(_pr.get("n_holdings"))
            except Exception:
                pass
            try:
                _tp = _read("take_profit_signals_*.json") or {}
                _td = str(_tp.get("ts") or "")[:10]
                if _td > _mark_date:
                    _mark_date = _td
                if _n_hold is None and _tp.get("n_positions") is not None:
                    _n_hold = int(_tp.get("n_positions"))
            except Exception:
                pass
            if _n_hold is None:
                try:
                    import sys as _s2
                    if str(BASE) not in _s2.path:
                        _s2.path.insert(0, str(BASE))
                    from strategy.portfolio import _load as _pf_load
                    _n_hold = len((_pf_load() or {}).get("positions") or [])
                except Exception:
                    _n_hold = None
            _nd["positions"] = _n_hold
            if _mark_date:
                _nd["date"] = _mark_date                       # 用盯市日期做「是否最新」判据
                _nd["snapshot_date"] = _cdate                  # 组合快照（成交驱动）日期，仅说明用
                if _latest_td:
                    _nd["ok"] = _mark_date >= _latest_td
            if _n_hold == 0:
                _nd["ok"] = True
                _nd["state"] = "flat"
                _nd["note"] = (f"当前空仓（无持仓 → 组合快照无需更新；最后一次成交快照 {_cdate or '—'}）")
            elif _nd.get("ok"):
                _nd["note"] = (f"持仓 {_n_hold} 只，盯市/风控数据至 {_mark_date or '—'}"
                               f"（组合快照为成交驱动，末次成交 {_cdate or '—'}）")
            else:
                _nd["note"] = (f"持仓 {_n_hold} 只，但盯市数据停在 {_mark_date or '—'}，"
                               f"落后最新交易日 {_latest_td}（需跑组合风控/持仓更新）")
        # ★2026-08-12 百轮#97：实盘裁决环节附降权状态（门户/Pitch 决策链直接看到裁决结论）
        if name == "实盘裁决":
            try:
                _dw = (live_validation().get("diagnosis") or {}).get("down_warn") or []
                if _dw:
                    _nd["note"] = f"降权中：{'、'.join(x['label'] for x in _dw)}（{len(_dw)} 类审批从严）"
                    _nd["down_n"] = len(_dw)
                else:
                    _nd["note"] = "无降权类型"
                    _nd["down_n"] = 0
            except Exception:
                pass
        nodes.append(_nd)
    # ★R158（2026-10-08）：管道正在跑 → 把「本次运行还没跑到、但会重算它」的环节标成 updating
    #   （判据见 _mark_pipeline_updating；覆盖步已跑完仍滞后 ⇒ 照样是真断链，不豁免）。
    _pipe = _pipeline_progress()
    # ★2026-11-16 护栏：管道卡死超过 4 小时就不再享受「更新中」豁免（否则真故障会被永远盖住）。
    _pipe_alive = bool(_pipe.get("running")) and (
        _pipe.get("elapsed_min") is None or (_pipe.get("elapsed_min") or 0) < 240)
    _marked = _mark_pipeline_updating(nodes, _pipe, _chain_pipeline_map()) if _pipe_alive else []
    # ★2026-11-16 追加（业主报障「管道跑到第 27/38 步时链上 5 个断链」）：
    #   上面那条规则只豁免「覆盖步**还没跑**」的环节；实测一轮里覆盖步跑过但**该步失败**
    #   （如当晚 .venv 被云盘删掉 ⇒ 机会扫描/Pitch/三层池整批 ImportError），于是链上同时出现
    #   「3 更新中 + 5 断链」——用户在管道还没跑完时就以为数据坏了。
    #   口径修正：**完整管道运行期间，非 ok 的环节一律按"本轮重算中"呈现**（不计入断链），
    #   运行结束后再如实判红/绿（结束态的不豁免逻辑不变）。加 4 小时护栏：管道若卡死超 4h，
    #   恢复如实呈现（避免"永远更新中"掩盖真故障）。
    if _pipe.get("running") and (_pipe.get("elapsed_min") is None or _pipe.get("elapsed_min") < 240):
        _still = [n for n in nodes
                  if not n.get("ok") and n.get("state") not in ("flat", "off", "pending",
                                                                "supplier_lag", "updating")]
        for _n in _still:
            _n["state"] = "updating"
            _n["note_raw"] = _n.get("note") or ""
            _n["note"] = ("完整管道运行中（第 %s/%s 步%s）→ 本环节待本轮重算/复核，结束后自动判定"
                          % (_pipe.get("step_index") or "?", _pipe.get("steps_total") or "?",
                             (" · " + (_pipe.get("step") or "")) if _pipe.get("step") else ""))
            if _n.get("name") not in _marked:
                _marked.append(_n.get("name"))
    # ★2026-10-01 汇总口径（门户「N 环节」标签直接用）：把「空仓」「供应商滞后」从"断链"里分出来，
    #   避免用户看到一片黄红就以为系统坏了（实测：11 最新 + 1 空仓 + 1 供应商滞后 = 0 断链）。
    #   ★R158：updating（完整管道运行中 · 该环节待重算）同样不计入断链。
    _n_fresh = sum(1 for n in nodes if n.get("ok") and n.get("state") != "flat")
    _n_flat = sum(1 for n in nodes if n.get("state") == "flat")
    _n_sup = sum(1 for n in nodes if n.get("state") == "supplier_lag")
    _upd = [n.get("name") for n in nodes if n.get("state") == "updating"]
    _stale = [n.get("name") for n in nodes
              if not n.get("ok") and n.get("state") not in ("supplier_lag", "flat", "off", "updating")]
    _pipe_txt = ""
    if _upd:
        _i, _t = _pipe.get("step_index"), _pipe.get("steps_total")
        _pipe_txt = (" · %d 更新中（完整管道运行中%s）" % (len(_upd), (
            f" 第 {_i}/{_t} 步" if _i and _t else (f" 第 {_i} 步" if _i else ""))))
    _out = {"ok": not _stale, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "latest_td": _latest_td, "chain": nodes, "pipeline": _pipe,
            "summary": {"total": len(nodes), "fresh": _n_fresh, "flat": _n_flat,
                        "supplier_lag": _n_sup, "updating": len(_upd), "updating_nodes": _upd,
                        "stale": len(_stale), "stale_nodes": _stale,
                        "text": (f"{_n_fresh}/{len(nodes)} 环节数据已到 {_latest_td or '—'}"
                                 + (f" · {_n_flat} 空仓" if _n_flat else "")
                                 + (f" · {_n_sup} 供应商滞后" if _n_sup else "")
                                 + _pipe_txt
                                 + (f" · {len(_stale)} 断链({('、'.join(_stale))})" if _stale else " · 无断链"))}}
    _chain_cache.update({"ts": _now, "data": _out, "ver": _ver})
    return _out


def live_chain_refresh() -> dict:
    """★2026-08-13 #339 决策链实时更新：清决策链 + 门户聚合缓存，强制重扫 13 环节
    （live_chain 只是检查各数据文件 mtime/新鲜度，秒级完成，无副作用）"""
    _chain_cache["data"] = None
    _chain_cache["ver"] = None
    _chain_cache["ts"] = 0.0
    _pd_cache["data"] = None
    _pd_cache["ts"] = 0.0
    return live_chain()


def live_factor_perf() -> dict:
    """★2026-08-13 用户需求#272/#273：因子归因业绩（unified.db factor_agg + factor_pitch）
    因子推荐质量：每个因子参与过多少 pitch + 这些 pitch 的 T+1/T+5 实际业绩。
    数据源 unified.db（dev_auto 8.67/8.68 每日重建）。"""
    import time as _t
    _c = getattr(live_factor_perf, "_cache", None)
    if _c and _t.time() - _c[0] < 300:
        return _c[1]
    # ★2026-09-13 修复：
    #    原写死相对路径 data/cache/unified.db（cwd 变化就找不到）→ 走 data.cache.CACHE_DIR。
    #    unified.db 缺失时直接返“未建成”导致因子页「推荐质量」整块报错；
    #      事实上 factor_pitch_perf.db（同表结构）已足够回答该问题 → 回退。
    #    两库都无时给出可执行的修复命令（hint），而非一句无下文的 err。
    try:
        from data.cache import CACHE_DIR as _CD
        _cands = [_CD / "unified.db", _CD / "factor_pitch_perf.db"]
    except Exception:
        _cands = []
    # ★2026-09-14：CACHE_DIR 受 LWQUANT_CACHE_DIR 影响（launcher 曾设为数据根 <repo>/data）→
    #   再兜底仓库标准路径，保证 unified.db / factor_pitch_perf.db 一定被找到。
    _cands += [BASE / "data" / "cache" / "unified.db",
               BASE / "data" / "cache" / "factor_pitch_perf.db"]
    db = next((p for p in _cands if p.exists()), None)
    _hint = ("跑 python data/build_factor_pitch_db.py（因子归因）→ "
             "python data/build_unified_db.py（统一库）； "
             f"{_PIPE_HH} 日链已内置这两步，每日自动刷新")
    if db is None:
        out = {"ok": False, "err": "因子归因库未建成", "hint": _hint}
        live_factor_perf._cache = (_t.time(), out)
        return out
    try:
        # ★2026-10-04 G-a：因子归因库（unified.db 等，生产库）→ _connect_ro（守卫后 mode=ro）
        con = _connect_ro(db, timeout=3)
        aggs = [{"factor": r[0], "n_pitch": r[1], "n_done_t5": r[2],
                 "t1_avg": r[3], "t5_avg": r[4], "t5_win": r[5], "excess_avg": r[6]}
                for r in con.execute(
                    "SELECT factor, n_pitch, n_done_t5, t1_avg, t5_avg, t5_win, excess_avg "
                    "FROM factor_agg ORDER BY n_pitch DESC, t5_avg DESC NULLS LAST").fetchall()]
        detail = [{"factor": r[0], "code": r[1], "entry_date": r[2], "pool_type": r[3],
                   "t1": r[4], "t5": r[5]}
                  for r in con.execute(
                      "SELECT factor, code, entry_date, pool_type, t1, t5 "
                      "FROM factor_pitch ORDER BY t5 IS NOT NULL DESC, t5 DESC NULLS LAST LIMIT 80").fetchall()]
        con.close()
        out = {"ok": True,
               "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "source": db.name,
               "n_factors": len(aggs), "n_rows": len(detail),
               "factors": aggs, "detail": detail}
    except Exception as e:
        out = {"ok": False, "err": str(e)[:120], "hint": _hint}
    live_factor_perf._cache = (_t.time(), out)
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-08-13 #313：因子综合排名（Pitch v3 落地——回测 ICIR + 实测远期加权增强）
# 综合排名分 = 回测排名 ×(1-live_eff) + 实战排名 ×live_eff
#   live_eff = live_w × min(1, n_pitch/min_live_samples)  实测样本越多，实战权重越大
#   实战强（正收益）的因子排名被拉前 → 影响 pitch 优先级（实测优先于回测的 Pitch v3 精神）
# ══════════════════════════════════════════════════════════════════
def live_factor_ranking() -> dict:
    import sqlite3 as _sq
    out = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ranking": [],
           "config": {}, "ext_pool": ext_pool_status()}
    try:
        # 1. 读证据权重配置（evidence_weights 表）
        backtest_w, live_w, min_live, boost = 1.0, 0.4, 20.0, 1.2
        # ★★2026-10-04 修（BLOCKER：因子页「综合排名」实战加权全线失效）：
        #   根因是**两个独立的数据读取被塞进了同一个 try**（原 :2680-:2695）。`evidence_weights`
        #   是**可选配置表**（由 data/build_market_kb.py 建；当日日链还没跑到、或该表从未建过时
        #   它不存在）⇒ `SELECT ... FROM evidence_weights` 抛 `no such table` ⇒ 被同一个 except
        #   吞掉，连带把**已经写好、必定成功**的 `factor_agg` 读取一起跳过 ⇒ `perf={}` ⇒
        #   实测证据整列失效：381 行 `n_pitch` 全 0、`live_metric` 全 null，因子页「实测」列恒 `—`。
        #   实测（本机 2026-10-04 15:2x）：`SELECT COUNT(*) FROM factor_agg WHERE n_pitch>0` = 8，
        #   而 API 返回 `n_pitch>0` = 0；`/api/live/factor_ranking` 的 config 回显的是源码硬编码默认值。
        #   修法两条：
        #     ① **拆开 try**：配置读取失败 → 用默认值；实战业绩读取失败 → `perf={}`。两者互不牵连。
        #     ② 配置表**跨库兜底**：unified.db 没有时，去 factor_pitch_perf.db 等同族库找（它只有
        #        factor_agg/factor_pitch，找不到也无妨）—— 读不到就用源码缺省，并如实写明来源。
        _ew_src = ""
        for _p in _factor_db_candidates():
            try:
                # ★2026-10-04 G-a：生产库读路径 → _connect_ro（unified.db/factor_pitch_perf.db 是 WAL 库）
                _c = _connect_ro(_p, timeout=3)
                try:
                    for k, v in _c.execute("SELECT key, value FROM evidence_weights").fetchall():
                        try:
                            if k == "backtest_w": backtest_w = float(v)
                            elif k == "live_w": live_w = float(v)
                            elif k == "min_live_samples": min_live = float(v)
                            elif k == "live_strong_boost": boost = float(v)
                        except (TypeError, ValueError):
                            continue
                    _ew_src = _p.name
                finally:
                    _c.close()
                if _ew_src:
                    break
            except Exception:
                # 该库没有 evidence_weights（或读不了）→ 继续找下一个；**绝不能**因此跳过 factor_agg
                continue
        # 2. 实战业绩（factor_agg）—— 独立 try，任何配置表问题都不得影响它
        perf = {}
        _agg_src = ""
        for _p in _factor_db_candidates():
            try:
                # ★2026-10-04 G-a：生产库读路径 → _connect_ro（in-pitch 业绩，必须看到最新已提交行）
                _c = _connect_ro(_p, timeout=3)
                try:
                    _rows = _c.execute(
                        "SELECT factor, n_pitch, t1_avg, t5_avg, t5_win FROM factor_agg").fetchall()
                finally:
                    _c.close()
                if _rows:
                    for r in _rows:
                        perf[r[0]] = {"n": r[1] or 0, "t1": r[2], "t5": r[3], "t5w": r[4]}
                    _agg_src = _p.name
                    break
            except Exception:
                continue
        out["perf_source"] = _agg_src
        out["weights_source"] = _ew_src or "源码缺省（evidence_weights 表不存在）"
        out["config"] = {"backtest_w": backtest_w, "live_w": live_w, "min_live_samples": min_live,
                         "live_strong_boost": boost,
                         "note": ("综合排名分=回测排名×(1-实测权重)+实战排名×实测权重；"
                                  "实测权重=live_w×min(1,pitch样本/min_live_samples)"),
                         "weights_source": out["weights_source"],
                         "perf_source": _agg_src or "无（factor_agg 无数据或库不存在）"}
        # 3. 回测 ICIR120（factor_health）
        try:
            from factors.risk.factor_risk import load_health
            health = {}
            for r in load_health():
                try:
                    health[str(r.get("factor") or "")] = float(r.get("icir120") or 0)
                except Exception: pass
        except Exception:
            health = {}
        # 4. ★别名映射（主系统财务/技术因子名 → 外包因子名，如 pe_pct→bp / sq_nyoy→sue / roe→f_score）
        #    factor_agg 是主系统因子名，factor_health 是外包因子名——需 alias_of 对齐后匹配实战业绩
        try:
            from factors.signal_family import alias_of
        except Exception:
            alias_of = lambda x: x
        perf_ext = {}
        for f, p in perf.items():
            m = alias_of(f)
            d = perf_ext.setdefault(m, {"n": 0, "t1s": [], "t5s": [], "t5ws": [], "src": []})
            d["n"] += p.get("n", 0)
            if p.get("t1") is not None: d["t1s"].append(p["t1"])
            if p.get("t5") is not None: d["t5s"].append(p["t5"])
            if p.get("t5w") is not None: d["t5ws"].append(p["t5w"])
            d["src"].append(f)
        import statistics as _st
        for m, d in perf_ext.items():
            d["t1"] = _st.mean(d["t1s"]) if d["t1s"] else None
            d["t5"] = _st.mean(d["t5s"]) if d["t5s"] else None
            d["t5w"] = _st.mean(d["t5ws"]) if d["t5ws"] else None
        # 5. 构建因子行（以 factor_health 为主，perf_ext 按外包名关联实战业绩）
        rows = []
        for f, icir in health.items():
            p = perf_ext.get(f) or {}
            n = p.get("n", 0)
            live_metric = p.get("t5") if p.get("t5") is not None else p.get("t1")  # 优先 T+5，未到期用 T+1
            rows.append({"factor": f, "icir120": icir, "n_pitch": n, "live_metric": live_metric,
                         "t1_avg": p.get("t1"), "t5_avg": p.get("t5"), "t5_win": p.get("t5w"),
                         "src_factors": p.get("src", []),
                         "bt_rank": None, "live_rank": None, "composite": None, "live_eff": 0.0})
        # 回测排名（icir120 降序 → 排名 1=最强）
        rows.sort(key=lambda x: -x["icir120"])
        for i, r in enumerate(rows): r["bt_rank"] = i + 1
        # 实战排名（live_metric 降序，仅有 pitch 样本的因子）
        live_rows = [r for r in rows if r["n_pitch"] > 0]
        live_rows.sort(key=lambda x: -(x["live_metric"] if x["live_metric"] is not None else -9))
        for i, r in enumerate(live_rows): r["live_rank"] = i + 1
        # 综合排名分
        for r in rows:
            r["live_eff"] = round(live_w * min(1.0, r["n_pitch"] / max(1.0, min_live)), 3)
            bt_rank = r["bt_rank"]
            lv_rank = r["live_rank"]
            if lv_rank is None:
                r["composite"] = float(bt_rank)   # 无实战样本 → 纯回测
            else:
                r["composite"] = round(bt_rank * (1 - r["live_eff"]) + lv_rank * r["live_eff"], 2)
        # 最终排名（composite 升序）
        rows.sort(key=lambda x: x["composite"])
        for i, r in enumerate(rows): r["rank"] = i + 1
        # ★2026-10-21（业主报障「综合分实际等于回测排名」）：把「融合为什么没发生」**结构化交底**，
        #   不让页面去猜原因。实测根因 = `evidence_weights.live_w=0` ⇒ live_eff 恒 0 ⇒ composite≡bt_rank。
        #   ★注意与 R340 的差别：R340 只让警告「显示出来」，文案仍写「实战样本为空 / 全为 null」——
        #   实测并不成立（factor_pitch 有样本、3 行 live_metric 非空）⇒ 归因错了。
        #   ★2026-11-18 R367：把「样本够不够」写进 reason —— live_w=0 时页面必须能区分
        #   「配置关闭（样本已够，调 live_w 即可）」与「样本不足（先攒样本）」，不能一律说"样本不足"。
        _n_metric = sum(1 for r in rows if r.get("live_metric") is not None)
        _n_eff = sum(1 for r in rows if (r.get("live_eff") or 0) > 0)
        _max_np = max([(r.get("n_pitch") or 0) for r in rows], default=0)
        if live_w <= 0:
            _mode = "off"
            _why = ("live_w=%g（配置显式关闭实战加权）⇒ 综合分恒等于回测排名；"
                    "当前单因子最多 %d 条样本（门槛 %g）%s"
                    % (live_w, _max_np, min_live,
                       "，**已达门槛**：把 live_w 调到 >0 即可融合" if _max_np >= min_live
                       else "，未达门槛：先积累样本"))
        elif _n_eff == 0:
            _mode = "insufficient"
            _why = ("样本不足：单因子最多 %d 条 < min_live_samples=%g；"
                    "已有 %d 个因子有 live_metric" % (_max_np, min_live, _n_metric))
        else:
            _mode = "on"
            _why = ("实战加权已生效（%d 个因子实测权重>0；%d 个有样本，最多 %d 条）"
                    % (_n_eff, _n_metric, _max_np))
        out["live_state"] = {
            "mode": _mode, "reason": _why, "live_w": live_w, "min_live_samples": min_live,
            "weights_source": _ew_src or "源码缺省", "n_rows": len(rows),
            "n_with_metric": _n_metric, "n_eff_pos": _n_eff, "max_n_pitch": _max_np}
        out["ranking"] = rows
    except Exception as e:
        out["ok"] = False
        out["err"] = str(e)[:120]
    # ★2026-09-14：空榜时给出原因（区分"外部因子池未接入"与"已接入但无数据"）
    if not out.get("ranking"):
        # 外部 ICIR/health 缺位 → 退化为「内部因子池清单」（按评估分/族排序；无 ICIR 即留空，不编造）
        _inr = _inrepo_factors()
        if _inr:
            out["ranking"] = [
                {"rank": _i, "factor": _f["name"], "family": _f["family"], "kind": _f["kind"],
                 "status": _f["status"], "score": _f["score"], "icir120": _f.get("icir120"),
                 "n_pitch": 0, "live_metric": None, "bt_rank": None, "live_rank": None,
                 "composite": None, "live_eff": 0.0, "evaluated": _f["evaluated"]}
                for _i, _f in enumerate(_inr, 1)]
            out["mode"] = "inrepo"
            out["inrepo"] = _inrepo_summary(_inr)
    if not out.get("ranking"):
        _ext = out.get("ext_pool") or ext_pool_status()
        out["reason"] = (_ext["hint"] if not _ext.get("present")
                         else "因子池已接入，但 ICIR/因子档案暂无可用数据（产出后自动出榜）")
    return out


# ★2026-08-13 #319：数据库面板（unified.db 关键表内容浏览——因子实战库 + 加权结果）
# 总指挥诉求：实战远期效果入数据库（factor_agg/factor_pitch）→ 面板直接看数据 + 加权结果
def live_db_view() -> dict:
    import sqlite3 as _sq
    out = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "tables": {}, "ranking": [],
           "db": ""}
    # ★2026-10-04 修（违反架构铁律 2「会变的东西不许写死在代码里」+ 静默空白）：
    #   原实现在这里**硬编码 5 张表名**并要求它们全部存在；其中 `factor_backtest` / `market_daily` /
    #   `evidence_weights` 由 `data/build_factor_backtest_db.py` / `data/build_market_kb.py` 建立，
    #   当日日链未跑到时**根本不存在** ⇒ 三个面板区块渲染成"空表"，而页面**无法区分
    #   「表不存在」与「表是空的」**（两者都表现为 columns=[]/rows=[]），看的人会以为"库里没数据"。
    #   现在改为：① 表清单从 `sqlite_master` **动态枚举**（库里有什么就展示什么，不写死）；
    #            ② 保留几张"关键表"的中文名与期望标注，缺失时明确标 `missing: true` + 给修复命令；
    #            ③ 每张表带 `n` 与 `updated`（有 date/ts 列时取最大值），让"空"与"陈旧"可分辨。
    # ★2026-10-04（C3 收尾）每表下发行数上限（页面只渲染前若干行；n/rows_total 仍是全量行数）
    _DBVIEW_ROW_CAP = 200
    _KNOWN = {"factor_agg": "因子实战聚合", "factor_pitch": "因子×Pitch 明细",
              "factor_backtest": "因子全量回测（top20%→T+1）", "evidence_weights": "证据权重配置",
              "market_daily": "市场日线快照", "market_style_daily": "市场风格反推",
              "factor_health_snap": "因子健康快照", "timing_series": "择时历史序列",
              "asset_inventory": "数据资产清单", "data_lineage": "数据链路映射",
              "macro_series": "宏观序列", "event_series": "事件索引",
              "minute_factors": "分钟因子索引", "dual_source": "双源对照"}
    try:
        # ★2026-09-24：cwd 相对路径 → BASE 锚定（同 live_factor_perf 的 2026-09-13 修复口径；
        #   非仓库根启动时原实现连不上库，数据页整块降级）
        # ★2026-09-24：统一走 _cache_db（= data/cache.py 的 CACHE_DIR 口径，保留 LWQUANT_CACHE_DIR
        #   覆盖；与 live_factor_perf / build_unified_db / build_asset_inventory 的解析一致）
        _dbp = _cache_db("unified.db")
        out["db"] = str(_dbp)
        # ★2026-10-04 G-a：db_view 整表枚举/读取（生产库）→ _connect_ro（守卫后 mode=ro）
        con = _connect_ro(_dbp, timeout=3)
        try:
            # ① 动态枚举真实存在的表（不写死）
            present = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name").fetchall()]
            missing = [t for t in _KNOWN if t not in present]
            for tbl in present:
                try:
                    cols = [c[1] for c in con.execute(f"PRAGMA table_info('{tbl}')").fetchall()]
                    _all = [list(r) for r in con.execute(f'SELECT * FROM "{tbl}"').fetchall()]
                    # ★2026-10-04（C3 收尾）：动态枚举后 macro_series(12504 行)/factor_health_snap(1096)/
                    #   asset_inventory(513) 等**页面从不渲染的表**也整表下发 → /api/live/db_view 实测响应
                    #   138KB→698KB，而 data.html(:1007-1082) 只消费 factor_agg/factor_pitch/evidence_weights/
                    #   factor_backtest、holdings.html:385 也只是顺带拉一份。这里给 rows 加上限，并显式给出
                    #   n/rows_total/rows_truncated/row_cap —— 行数不丢（n 仍是全量），页面不再白拉几百 KB。
                    rows = _all[:_DBVIEW_ROW_CAP]
                    _upd = None
                    for _c in ("ts", "date", "updated", "as_of"):
                        if _c in cols and _all:
                            _vals = [r[cols.index(_c)] for r in _all if r[cols.index(_c)] not in (None, "")]
                            if _vals:
                                _upd = str(max(_vals))
                                break
                    out["tables"][tbl] = {"name": _KNOWN.get(tbl, tbl), "columns": cols,
                                          "rows": rows, "n": len(_all), "updated": _upd,
                                          "rows_total": len(_all),
                                          "rows_truncated": len(_all) > _DBVIEW_ROW_CAP,
                                          "row_cap": _DBVIEW_ROW_CAP,
                                          "missing": False}
                except Exception as e:                       # noqa: BLE001
                    out["tables"][tbl] = {"name": _KNOWN.get(tbl, tbl), "columns": [], "rows": [],
                                          "n": 0, "updated": None, "missing": False,
                                          "err": f"{type(e).__name__}: {str(e)[:120]}"}
            # ② 缺失的关键表：如实标 missing（页面据此提示"待生成"而不是显示空表）
            _GEN_HINT = f"该表由日链产出（{_PIPE_HH} 链）；先跑 python data/build_unified_db.py 重建统一库"
            for tbl in missing:
                _hint = ""
                if tbl in ("market_daily", "market_style_daily", "factor_health_snap",
                           "timing_series", "evidence_weights"):
                    _hint = f"跑 python data/build_market_kb.py --dump（{_PIPE_HH} 日链 8.70 步已内置）"
                elif tbl == "factor_backtest":
                    # ★2026-11-18 R363：原 hint 错写成「日链已内置」——日链里没有这一步；
                    #   真正的产出者是 dev_auto（8.685 子步，每 4h）。
                    #   照旧 hint 去日链里找，只会得到"已内置却永远没表"的假结论。
                    _hint = ("跑 python data/build_factor_backtest_db.py"
                             "（由 dev_auto 每 4h 的 8.685 子步生成；不在 20:05 日链里）")
                # ★2026-10-04 修（C3 残留）：未映射的表也给**可执行**的兜底 hint（原为空串，
                #   页面拿到 hint="" 等于没有修复指引；铁律要求"指向下一步动作"）
                out["tables"][tbl] = {"name": _KNOWN.get(tbl, tbl), "columns": [], "rows": [],
                                      "n": 0, "updated": None, "missing": True,
                                      "hint": _hint or _GEN_HINT}
            out["n_present"] = len(present)
            out["n_missing"] = len(missing)
        finally:
            con.close()
    except Exception as e:
        out["ok"] = False
        out["err"] = str(e)[:120]
        return out
    # 加权结果（复用 live_factor_ranking 的动态加权——回测排名依赖 factor_health 每日更新）
    # ★2026-10-04 修（C3 残留/效率）：原实现调了**两次** live_factor_ranking()（同一次请求里
    #   把 381 行排名 + factor_agg 跨库读 + factor_health 加载各做两遍）→ 只调一次，两份取同一结果。
    try:
        _fr = live_factor_ranking()
        out["ranking"] = _fr.get("ranking", [])
        out["config"] = _fr.get("config", {})
        # ★2026-11-18 R367：页面必须拿到 live_state 才能区分「配置关闭 / 样本不足 / 已生效」；
        #   原实现只透传 ranking/config ⇒ data.html 的 `d.live_state` 恒为 undefined，
        #   于是无论 live_w=0 还是样本不足，都被渲染成「实战权重未生效（样本不足）」。
        out["live_state"] = _fr.get("live_state")
        out["weights_source"] = _fr.get("weights_source")
    except Exception:
        out["ranking"] = []
        out["live_state"] = None
    # ★#332 持仓数据同步到数据页（复盘：当前持仓 + 止盈 + 历史决策）
    try:
        h = live_holdings()
        pf = h.get("portfolio") or {}
        out["holdings"] = {
            "positions": pf.get("positions") or [],
            "take_profit": (h.get("take_profit") or {}).get("positions") or [],
            "pnl": h.get("pnl") or {},
            "position_risk": h.get("position_risk") or {},
        }
    except Exception:
        out["holdings"] = {}
    try:
        # ★#361 读时间戳 glob（固定名 deck_decisions.json 是旧残留 1 条，实际最新是时间戳版 5 条）
        _dcd = _read("deck_decisions_*.json", "logs")
        out["decisions"] = _dcd if isinstance(_dcd, list) else (_dcd.get("entries") or [])
    except Exception:
        out["decisions"] = []
    return out


# ★2026-08-13 #323：因子池 UI 数据包接入（外包 output/ui_data/ 5 个 JSON）
#   用途分层/生命周期/相关性/FRC 规则/数据时效——总指挥"因子池做好了就等你接入"
#   ★2026-09-24：原为 cwd 相对路径（import 时即固化）——非仓库根启动时 _latest() 恒空，
#     因子池 UI 包全字段降级；改为 BASE 锚定（同 _EXT_POOL_DIR / scan.py 绝对锚定口径）
_UI_DATA_DIR = BASE / "data" / "factorpool" / "output" / "ui_data"

# ★2026-10-06：重型**只读**端点的「输入文件版本键」进程内缓存（架构铁律允许的内存性能缓存例外）。
#   为什么：(1) /api/live/factor_ui_pack 实测 1,395 ms / 2.98 MB —— 每次开因子页都要把
#   2.9 MB 生命周期 JSON 读盘 + _clean_nan 全量递归遍历；文件本身一天才更新一次。
#   版本键 = 输入文件的 (路径, st_mtime_ns, st_size) 元组 ⇒ 文件一变**立即失效**（因此不存在陈旧数据风险，
#   不需要靠 TTL 猜新鲜度）；ttl 只是兜底防内存常驻。命中时仅刷新响应 ts 字段。
_TTL_CACHE: dict = {}


def _ver_key(paths) -> tuple:
    out = []
    for p in paths:
        try:
            st = p.stat()
            out.append((str(p), st.st_mtime_ns, st.st_size))
        except Exception:
            out.append((str(p), 0, 0))
    return tuple(out)


def _ttl_cached(key: str, ver, ttl: float, fn):
    now = time.time()
    ent = _TTL_CACHE.get(key)
    if ent and ent[0] == ver and (now - ent[1]) < ttl:
        return ent[2]
    val = fn()
    _TTL_CACHE[key] = (ver, now, val)
    return val


def _clean_nan(o):
    """★2026-08-13 #326：递归清洗 NaN/Infinity → None。
    factor_corr 矩阵含 676 个 NaN，Python json.dumps 默认输出非法字面量 `NaN`，
    前端浏览器 JSON.parse 会抛 SyntaxError → 整个 factor_ui_pack（含生命周期）加载失败。
    必须清洗成 null，前端才能解析。"""
    import math
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {k: _clean_nan(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean_nan(v) for v in o]
    return o


def _live_factor_ui_pack_raw() -> dict:
    out = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "usage": {}, "lifecycle": {}, "corr": {}, "frc_rules": {}, "freshness": {},
           "style_rotation": {}, "alert_rules": {}, "ext_pool": ext_pool_status()}
    def _latest(prefix):
        try:
            fs = sorted(_UI_DATA_DIR.glob(f"{prefix}_*.json"), key=lambda p: p.stat().st_mtime)
            return fs[-1] if fs else None
        except Exception:
            return None
    for key, prefix in (("usage", "factor_usage"), ("lifecycle", "factor_lifecycle"),
                        ("corr", "factor_corr"), ("frc_rules", "frc_mine_rules"),
                        ("freshness", "factor_data_freshness"),
                        ("style_rotation", "factor_style_rotation"),
                        ("alert_rules", "factor_alert_rules")):
        f = _latest(prefix)
        if f:
            try:
                out[key] = _clean_nan(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                pass
    # ★2026-08-15 数据即时性修复：factor_data_freshness 是因子池清晨快照（反映前一收盘），
    #   傍晚链更新后该文件不重建 → 因子页"健康/清单日期"滞后 1 天。
    #   用实际最新文件覆写 updated/manifest/health_csv 日期（显示真实消费口径，消除观感滞后）。
    try:
        import csv as _csv
        # ★2026-09-24：cwd 相对 Path("data/factorpool/output") → BASE 锚定
        _SD = BASE / "data" / "factorpool" / "output"
        fr = out.get("freshness") or {}
        _mf = sorted(_SD.glob("factor_manifest_*.json"), key=lambda p: p.stat().st_mtime)
        if _mf:
            _mj = json.loads(_mf[-1].read_text(encoding="utf-8"))
            fr["manifest"] = {"coverage": f"{len(_mj.get('factors', []))} 因子",
                              "date": _mj.get("date", "")}
            if _mj.get("date"):
                fr["updated"] = _mj["date"]
        _hf = sorted(_SD.glob("health/health_*.csv"), key=lambda p: p.stat().st_mtime)
        if _hf:
            _rows = list(_csv.DictReader(_hf[-1].read_text(encoding="utf-8").splitlines()))
            _hd = _hf[-1].stem.split("_")[-1] if "_" in _hf[-1].stem else ""
            fr["health_csv"] = {"coverage": f"{len(_rows)} 因子", "date": _hd}
        if fr:
            out["freshness"] = fr
    except Exception:
        pass
    # ★2026-09-14：外部 ui_data 缺位时，给出内部因子池状态与"待评估"说明（不虚构时序/矩阵）
    _inr = _inrepo_factors()
    out["inrepo"] = _inrepo_summary(_inr)
    if not out.get("lifecycle") and _inr:
        _k = out["inrepo"]["by_kind"]
        out["lifecycle"] = {
            "source": "inrepo_pending", "pending": True,
            "note": (f"内部因子池已入池 {len(_inr)} 个（横截面 {_k.get('cross_sectional', 0)} / "
                     f"时序 {_k.get('time_series', 0)}），但尚未产生滚动 ICIR 月度时序；"
                     f"跑 python factors/pool/lifecycle.py --evaluate 完成评估后自动出图。"),
        }
    if not out.get("corr") and _inr:
        out["corr"] = {
            "source": "inrepo_pending", "pending": True,
            "note": (f"相关性矩阵需先计算因子值并评估（外部 factor_corr 未接入）；"
                     f"内部因子池 {len(_inr)} 个因子待评估，补齐后自动出热力图。"),
        }
    return out


def live_factor_ui_pack() -> dict:
    """★2026-10-06：对外入口 = 原始读取 + 输入文件版本键缓存（实测 1,395 ms → 命中约 1 ms）。
    版本键覆盖本函数真正读取的全部输入：ui_data/*.json、factor_manifest_*.json、health/health_*.csv
    ⇒ 链路一更新文件即失效，命中时只刷新 ts（数据本身来自同一批未变文件）。"""
    _files = []
    try:
        _files += sorted(_UI_DATA_DIR.glob("*.json"))
        _outdir = BASE / "data" / "factorpool" / "output"
        _files += sorted(_outdir.glob("factor_manifest_*.json"))
        _files += sorted(_outdir.glob("health/health_*.csv"))[-1:]
    except Exception:
        pass
    out = dict(_ttl_cached("factor_ui_pack", _ver_key(_files), 600.0, _live_factor_ui_pack_raw))
    out["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return out


# ★2026-08-13 #329 A股择时轮动日历（总指挥"还欠我"）——F3 风格状态机数据源
#   ★2026-09-24：同 _UI_DATA_DIR——cwd 相对改为 BASE 锚定（非仓库根启动时风格日历恒空）
_STYLE_STATE_CSV = BASE / "data" / "factorpool" / "output" / "f3_style_state.csv"


def live_rotation_calendar() -> dict:
    """★2026-08-13 #329 A股择时轮动日历：F3 月度风格状态机（dominant 历史）+
    factor_style_rotation（当前风格 + boost/trim 因子族）+ 日历效应窗口（H16/H17/CAL）。
    一次 fetch 全渲染：当前风格徽章 + 近 24 月风格轮动时间轴 + 未来日历节点。"""
    import csv as _csv
    from collections import Counter as _Counter
    out = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "current_style": None, "style_history": [], "style_dist": {},
           "weights": {}, "cal_win": None, "cal_month": {}, "cal_upcoming": []}
    # 1) F3 月度风格历史（dominant 序列）
    try:
        if _STYLE_STATE_CSV.exists():
            rows = list(_csv.DictReader(_STYLE_STATE_CSV.read_text(encoding="utf-8-sig").splitlines()))
            if rows:
                out["style_dist"] = {k: v for k, v in _Counter(r.get("dominant") for r in rows if r.get("dominant")).items()}
                out["style_history"] = [{"date": r.get("date", "")[:7], "dominant": r.get("dominant")}
                                        for r in rows[-24:]]
                out["current_style"] = rows[-1].get("dominant")
    except Exception:
        pass
    # 2) factor_style_rotation（当前风格 + boost/trim 权重）
    try:
        fs = sorted(_UI_DATA_DIR.glob("factor_style_rotation_*.json"), key=lambda p: p.stat().st_mtime)
        if fs:
            sr = _clean_nan(json.loads(fs[-1].read_text(encoding="utf-8")))
            if sr.get("current_style"):
                out["current_style"] = sr["current_style"]
            out["weights"] = sr.get("weights", {})
    except Exception:
        pass
    # 3) 日历效应窗口（复用 timing_dash）
    try:
        td = live_timing_dash()
        out["cal_win"] = td.get("cal_win")
        out["cal_month"] = td.get("cal_month") or {}
        out["cal_upcoming"] = td.get("cal_upcoming") or []
    except Exception:
        pass
    return out


def live_strong_hits() -> dict:
    """★2026-08-11 百轮#68：强因子直通展示（用户"强因子直通 Deck"完整形态）
    跨家族≥2 的原始直通榜（factor_risk 家族代表 × daily CSV rank≤0.10）：
    分级（极强≥6 家族 / 强 4-5 / 一般 2-3）+ Top20（家族数降序 + min_rank 升序）
    + 机会池内标记。5min 缓存（load_strong_hits 重算约 1-2s）。"""
    import time as _t
    _c = getattr(live_strong_hits, "_cache", None)
    if _c and _t.time() - _c[0] < 300:
        return _c[1]
    try:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        from factors.opportunities.scan import load_strong_hits
        hits = load_strong_hits()
        # ★2026-09-24：cwd 相对 → _cache_db（非仓库根时 "unable to open database file" 硬失败）
        # ★2026-10-04 G-a：名表读路径（生产库）→ _connect_ro
        con = _connect_ro(_cache_db('stock_basic.db'))
        meta = {r[0]: (r[1], r[2] or "") for r in con.execute(
            "SELECT code, name, industry FROM stock_basic").fetchall()}
        con.close()
        rows = []
        for c, fs in hits.items():
            fams = sorted({v["family"] for v in fs.values()})
            rows.append({
                "code": c,
                "name": (meta.get(c) or ("", ""))[0],
                "industry": (meta.get(c) or ("", ""))[1],
                "n_family": len(fams),
                "families": fams,
                "factors": list(fs.keys()),
                "min_rank": round(min(v["rank"] for v in fs.values()), 3),
            })
        rows.sort(key=lambda x: (-x["n_family"], x["min_rank"]))
        try:
            d = _read("opp_pool_*.json")
            in_pool = {o["code"] for o in d.get("opportunities", [])} if d else set()
        except Exception:
            in_pool = set()
        for r in rows:
            r["in_pool"] = r["code"] in in_pool
        out = {
            "ok": True,
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "n": len(rows),
            "n_extreme": sum(1 for r in rows if r["n_family"] >= 6),
            "n_strong": sum(1 for r in rows if 4 <= r["n_family"] <= 5),
            "n_common": sum(1 for r in rows if r["n_family"] <= 3),
            "n_in_pool": sum(1 for r in rows if r["in_pool"]),
            "top": rows[:20],
            # ★百轮#86：全量 code→n_family 映射（卡片 💪 徽章用——top 20 覆盖不到全部 Pitch 候选）
            "all": {r["code"]: r["n_family"] for r in rows},
        }
        live_strong_hits._cache = (_t.time(), out)
        return out
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def live_auction() -> dict:
    """★2026-08-14 #424 竞价因子展示（用户"竞价因子界面没有"）
    当日竞价强度排名 + 过热回避标记（strength≥6 高开放量 → 机会池减分防追高）
    + 机会池内过热股（auction_heat）。5min 缓存。"""
    import time as _t
    _c = getattr(live_auction, "_cache", None)
    if _c and _t.time() - _c[0] < 300:
        return _c[1]
    try:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        from factors.opportunities.scan import load_auction_signals
        sig = load_auction_signals()
        if not sig:
            return {"ok": False, "error": "无竞价信号数据（供应商 1 分钟未交付，待新浪降级补拉）"}
        d8 = sorted(sig.keys())[-1]
        day = sig[d8]
        # ★2026-09-24：cwd 相对 → _cache_db（非仓库根时 "unable to open database file" 硬失败）
        # ★2026-10-04 G-a：名表读路径（生产库）→ _connect_ro
        con = _connect_ro(_cache_db('stock_basic.db'))
        meta = {r[0]: (r[1], r[2] or "") for r in con.execute(
            "SELECT code, name, industry FROM stock_basic").fetchall()}
        con.close()
        rows = []
        for c, s in day.items():
            if not isinstance(s, dict):
                continue
            rows.append({
                "code": c,
                "name": (meta.get(c) or ("", ""))[0],
                "industry": (meta.get(c) or ("", ""))[1],
                "gap": round(float(s.get("gap") or 0), 4),
                "v30_ratio": round(float(s.get("v30_ratio") or 0), 3),
                "first5_ratio": round(float(s.get("first5_ratio") or 0), 3),
                "strength": round(float(s.get("strength") or 0), 1),
            })
        rows.sort(key=lambda x: -x["strength"])
        try:
            _d = _read("opp_pool_*.json")
            in_pool = {o["code"] for o in _d.get("opportunities", [])} if _d else set()
        except Exception:
            in_pool = set()
        for r in rows:
            r["in_pool"] = r["code"] in in_pool
            r["hot"] = r["strength"] >= 6
        hot = [r for r in rows if r["hot"]]
        out = {
            "ok": True,
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "date": d8,
            "n": len(rows),
            "n_hot": len(hot),
            "hot_in_pool": [r for r in hot if r["in_pool"]],
            "top": rows[:30],
            "hot": hot[:30],
        }
        live_auction._cache = (_t.time(), out)
        return out
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


# ══════════════════════════════════════════════════════════════════
# ★2026-08-12 #155 择时面板深度打磨（timing_dash）
# 聚合：/api/timing 全字段 + regime 近12月序列（sparkline）+ calendar_hook
# 当前窗口/未来预告 + CAL 月收益 bonus（#154 补落地）+ 拥挤度/温度 + 新鲜度
# ══════════════════════════════════════════════════════════════════
_td_cache = {"ts": 0, "data": None, "ver": None}


def live_timing_dash() -> dict:
    """择时面板单 API 聚合（60s 缓存 + 数据源版本失效）：
    score/dims/regime_fit/style_state + spark 序列（regime 近12月 pos）+
    cal_win 当前窗口 + cal_upcoming 未来预告 + cal_month CAL 月收益 +
    温度/拥挤度 + fresh 新鲜度。页面一次 fetch 全渲染。"""
    _now = time.time()
    _ver = _bars_version()
    if _td_cache["data"] is not None and _td_cache["ver"] == _ver \
            and _now - _td_cache["ts"] < 60:
        return _td_cache["data"]
    out = {"ok": True, "schema_version": "1.0", "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        # 1) 主数据：最新 timing_system_*.json（mtime 取最新）
        _fs = sorted(_fast_glob(str(BASE / "output" / "timing_system_*.json")),
                     key=os.path.getmtime)
        if _fs:
            out["timing"] = json.loads(Path(_fs[-1]).read_text(encoding="utf-8"))
        # 2) sparkline 序列（★#155 深度打磨：真实历史，按时间序取全部历史文件）
        #    ① score_hist：★#172 优先读 timing_history 跨日序列（择时历史归档器），
        #       fallback timing_system_*.json 当日多次评估走势
        #    ② temp_hist：市场温度 temp（低=恐慌买入区）★2026-10-04 起双通道（供应商→本地兜底）
        #    ③ width_hist：宽度 width5（近 5 日上涨家数占比）★同上双通道
        #    ④ crowd_hist：crowding pctile_252（冷清=机会区）
        #    ⑤ temp_components：温度计五指标构成（有符号贡献点）
        #    ⑥ ind_hist / snapshot：行业宽度 ind_breadth_60 序列 + 最新快照（供风格状态块与算法/告警消费）
        try:
            _ths = []
            _thf = sorted(_fast_glob(str(BASE / "logs" / "timing_history_*.json")),
                          key=os.path.getmtime)
            if _thf:
                try:
                    _thd = json.loads(Path(_thf[-1]).read_text(encoding="utf-8"))
                    _ths = _thd.get("score_series") or []
                except Exception:
                    _ths = []
            if not _ths:
                for _f in sorted(_fast_glob(str(BASE / "output" / "timing_system_*.json")),
                                 key=os.path.getmtime):
                    try:
                        _tj = json.loads(Path(_f).read_text(encoding="utf-8"))
                        _ths.append(round(_tj.get("score", 0), 1))
                    except Exception:
                        continue
            if _ths:
                out["score_hist"] = _ths
        except Exception:
            pass
        try:
            # ★2026-10-04：温度历史改走**双通道解析**（供应商 market_emotion_temp*.json →
            #   本地兜底 data/cache/sentiment/），不再只 glob 供应商目录。
            _tfs, _tch = _temp_files()
            _ths2 = _hist_of(_tfs, "temp") if _tfs else []
            if _ths2:
                out["temp_hist"] = _ths2
                out["temp_source"] = _tch
            _tnew, _tch2, _ = _temp_latest()
            if _tnew:
                out["sentiment"] = _tnew                       # 最新温度（含 zone/components/source/stale）
        except Exception:
            pass
        try:
            # ★2026-10-04：宽度历史改走**双通道解析**（供应商 market_snapshot_ext*.json →
            #   本地兜底 data/cache/breadth/）；另下发行业宽度序列与最新快照。
            _bfs, _bch = _breadth_files()
            _whs = _hist_of(_bfs, "width5") if _bfs else []
            if _whs:
                out["width_hist"] = _whs
                out["width_source"] = _bch
            _ihs = _hist_of(_bfs, "ind_breadth_60") if _bfs else []
            if _ihs:
                out["ind_hist"] = _ihs
            _bnew, _bch2, _ = _breadth_latest()
            if _bnew:
                out["snapshot"] = _bnew                        # 最新宽度快照（含 divergence_60/mkt_mom60）
        except Exception:
            pass
        try:
            # ★2026-10-04：拥挤度历史序列改走**双通道解析**（供应商→本地兜底），
            #   不再只 glob 供应商目录；顺序按文件名日期（回填历史时 mtime 会错序）。
            _cfs, _cch = _crowding_files()
            _chs = _crowding_hist(_cfs) if _cfs else []
            if _chs:
                out["crowd_hist"] = _chs
                out["crowd_source"] = _cch
        except Exception:
            pass
        try:
            # ★2026-10-04：温度构成/分区不再只读供应商目录 —— 从上面已被双通道解析出的
            #   `out["sentiment"]` 取（同一份产物，避免"历史走了本地兜底、最新构成却读供应商空目录"
            #   的**半接入**错位）。
            _tnew2 = out.get("sentiment") or {}
            if _tnew2.get("components") is not None:
                out["temp_components"] = _tnew2.get("components") or {}
            if _tnew2.get("zone"):
                out["temp_zone"] = _tnew2.get("zone") or ""
        except Exception:
            pass
        # 3) 日历窗口 + 未来预告（H16/H17）
        try:
            from data.calendar_hook import get_window, upcoming
            out["cal_win"] = get_window()
            out["cal_upcoming"] = upcoming(horizon_days=90)
        except Exception:
            pass
        # 4) CAL 月收益（#154：2月+5/11月+5/10月+3/1月4月12月-5）
        try:
            import datetime as _dt
            _mon = _dt.datetime.now().month
            _mb = 0
            if _mon == 2:
                _mb = 5
            elif _mon == 11:
                _mb = 5
            elif _mon == 10:
                _mb = 3
            elif _mon in (1, 4, 12):
                _mb = -5
            out["cal_month"] = {
                "month": _mon,
                "bonus": _mb,
                "label": {2: "2月春季躁动", 11: "11月Q4核心", 10: "10月Q4起始",
                          1: "1月弱月", 4: "4月弱月", 12: "12月弱月"}.get(_mon, ""),
                "note": "CAL 月收益日历（2015-2026 实证：2月+4.89%/75% 春季躁动、1月-3.11%/25% 全年第二弱、4月-0.67%/33%、11月+3.9%/73%、10月+2.5%；CAL-4 12月小切大已推翻）" if _mb else "CAL 月收益日历：当前月无显著日历效应（中性）",
            }
        except Exception:
            pass
        # 5) 拥挤度/温度（★2026-10-04：拥挤度走 供应商→本地兜底 双通道；温度仍是外包产物）
        try:
            _cnew, _cch2, _ = _crowding_latest()
            if _cnew:
                _cnew["channel"] = _cch2
                out["crowding"] = _cnew
        except Exception:
            pass
        # 6) ★2026-08-13 跨日评分走势（timing_history 每日归档——"择时动起来"数据源）
        try:
            _th = sorted(_fast_glob(str(BASE / "logs" / "timing_history_*.json")),
                         key=os.path.getmtime)
            if _th:
                _thd = json.loads(Path(_th[-1]).read_text(encoding="utf-8"))
                out["score_series"] = _thd.get("score_series", [])
                out["score_days"] = _thd.get("days", [])
                out["level_series"] = _thd.get("level_series", [])
        except Exception:
            pass
        # ★2026-10-04 修（C2 静默空白 + 既有规范 ui_v2/pages/factors.html:180-186「标待定而非留空」）：
        #   下面 7 个字段全部由**外部因子池产物**（data/factorpool/output/ 与 logs/timing_history_*.json）
        #   派生。★2026-10-04 续修：拥挤度/宽度/温度三域已接**本地兜底**
        #   （data/cache/crowding/ · breadth/ · sentiment/，先供应商后本地兜底）⇒ 这三域的键
        #   现在通常都**存在**，pending 只在"两条通道都没有"时才亮；
        #   仍未接入的只有 `score_series`（logs/timing_history_*.json，由 timing_history.py / 日链产出）。
        _pending_fields(out, {
            "crowding": ("市场拥挤度分位", _HINT_CROWD),
            "crowd_hist": ("拥挤度历史序列", _HINT_CROWD),
            "temp_components": ("市场温度构成（五指标）", _HINT_TEMP),
            "temp_hist": ("市场温度历史序列", _HINT_TEMP),
            "temp_zone": ("市场温度分区", _HINT_TEMP),
            "score_series": ("择时评分跨日序列", _HINT_SCORE_HIST),
            "width_hist": ("市场宽度历史序列（width5）", _HINT_SNAP),
        })
        _td_cache.update({"ts": _now, "data": out, "ver": _ver})
        return out
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


# ══════════════════════════════════════════════════════════════════
# ★2026-08-12 #158 S8 因子池页聚合（factor_dash）
# 全景区：manifest 全因子（category/direction/icir/status/usage）
# 健康：health CSV（六态状态机 有效/弱有效/衰减/反向漂移/失效/数据不足
#   + icir60/icir120/ic60_short/t120 —— 口径见 data/publish_factorpool.py 头注释）
# 反向信号：daily CSV 6 flag 命中数 + crowding + FRC risk_multiplier
# 衰减预警：health ⚠️ 因子列表 + 新因子培育（manifest 最近 2 周）
# ══════════════════════════════════════════════════════════════════
_fd_cache = {"ts": 0, "data": None}


def live_factor_dash() -> dict:
    """因子池全景单 API 聚合（60s 缓存）：
    manifest（95 因子全量）+ health（83 体检）+ flags（6 反向信号命中数）+
    crowding（拥挤度仪表盘）+ risk（FRC 系数）+ decay（衰减预警）+
    new（新因子培育）+ categories（分类计数）。页面一次 fetch 全渲染。"""
    _now = time.time()
    if _fd_cache["data"] is not None and _now - _fd_cache["ts"] < 60:
        return _fd_cache["data"]
    out = {"ok": True, "schema_version": "1.0", "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    # ★2026-09-24：cwd 相对 → BASE 锚定（非仓库根启动时外部池取不到 → 静默切内部注册表数据源）
    _SD = BASE / "data" / "factorpool" / "output"
    try:
        # 1) manifest 全因子（mtime 取最新）
        _mf = sorted(_fast_glob(str(_SD / "factor_manifest_*.json")), key=os.path.getmtime)
        if _mf:
            _mj = json.loads(Path(_mf[-1]).read_text(encoding="utf-8"))
            out["manifest"] = {
                "date": _mj.get("date"), "n": len(_mj.get("factors", [])),
                "factors": _mj.get("factors", []),
                "health_date": _mj.get("health_date", ""),
                # ★2026-09-15：六态分布 + ICIR 多窗口口径说明（因子页表头直接消费，免前端硬编码）
                "health_states": _mj.get("health_states", {}),
                "icir_windows": _mj.get("icir_windows", {}),
            }
            # ★#338 防漂移：health_date 非当天 → 清单状态基于旧体检，前端提示等待
            _hd = _mj.get("health_date", "")
            out["manifest"]["health_stale"] = (datetime.now().strftime("%Y-%m-%d") not in _hd)
            out["categories"] = {}
            for f in _mj.get("factors", []):
                c = f.get("category", "其他")
                out["categories"][c] = out["categories"].get(c, 0) + 1
        # 2) health 体检（mtime 取最新）
        _hf = sorted(_fast_glob(str(_SD / "health" / "health_*.csv")), key=os.path.getmtime)
        if _hf:
            import csv as _csv
            # ★2026-09-24：原 open() 未用 with（句柄依赖引用计数回收）→ 补 with
            with open(_hf[-1], encoding="utf-8") as _fh:
                _rows = list(_csv.DictReader(_fh))
            # ★2026-10-06 修（因子页「净化」页签的「变化」列恒不显示）：补**上一期体检**的期差。
            #   为什么：loadPurify 读 `r.icir120_chg`，而原接口从不下发该键 ⇒ 列头写着「变化」，
            #   行里永远是「—」，用户无从判断某个因子是在变好还是在衰减。
            #   口径：**同一体检 CSV 口径**的 icir120 期比（本期 − 上一期，按 factor 名对齐），
            #   与因子链的 ICIR（h20 / 全量回测口径）**不混用**；上一期缺该因子 → chg=None（不填 0）。
            _prev_ic, _prev_date = {}, ""
            if len(_hf) >= 2:
                _pnm = os.path.basename(_hf[-2])
                _prev_date = (_pnm[len("health_"):-len(".csv")]
                              if _pnm.startswith("health_") and _pnm.endswith(".csv") else "")
                try:
                    with open(_hf[-2], encoding="utf-8") as _fp:
                        for _pr in _csv.DictReader(_fp):
                            _pf, _pv = _pr.get("factor"), _pr.get("icir120")
                            if not _pf or _pv in (None, ""):
                                continue
                            try:
                                _prev_ic[_pf] = float(_pv)
                            except (TypeError, ValueError):
                                continue
                except Exception:                                # noqa: BLE001
                    _prev_ic = {}
            for _r in _rows:
                try:
                    _cur = float(_r.get("icir120"))
                except (TypeError, ValueError):
                    _cur = None
                _pv = _prev_ic.get(_r.get("factor"))
                _r["icir120_chg"] = (round(_cur - _pv, 4)
                                    if (_cur is not None and _pv is not None) else None)
                _r["icir120_prev"] = _pv
            _cnm = os.path.basename(_hf[-1])
            out["health"] = {
                "date": _rows[0].get("test_date") or _rows[0].get("last_date") if _rows else "",
                "file": _cnm,
                "prev_file": (os.path.basename(_hf[-2]) if len(_hf) >= 2 else None),
                "prev_date": _prev_date or None,
                "chg_note": ("icir120_chg = 本期体检 icir120 − 上一期同名因子（同体检口径）",
                             "上一期缺该因子时为空，不按 0 计")[0] if _prev_ic else
                            "无上一期体检 CSV，icir120_chg 全部为空",
                "n": len(_rows), "rows": _rows,
            }
        # 3) 反向 flag 命中（daily CSV 最新，flag_ 列计数）
        _df = sorted(_fast_glob(str(_SD / "daily_scores" / "daily_*.csv")), key=os.path.getmtime)
        if _df:
            import csv as _csv2
            _cnt = {}
            _tot = 0
            _rowdate = ""
            with open(_df[-1], encoding="utf-8", newline="") as _f:
                _rd = _csv2.DictReader(_f)
                for _r in _rd:
                    _tot += 1
                    if not _rowdate and _r.get("date"):
                        _rowdate = str(_r["date"])
                    for _k, _v in _r.items():
                        if _k.startswith("flag_") and str(_v).strip() in ("1", "true", "True"):
                            _cnt[_k] = _cnt.get(_k, 0) + 1
            # ★2026-09-24：原此处有三处脏逻辑：① _fcodes 逐列累积 code 却从不被读取（死代码，
            #   白扫全表 5816 行 × 每列）② flags.date 写死 "" 恒空 ③ 紧随其后的
            #   `if _cols and "date" in _cols: pass` 是空分支（显然想从列里取日期但没写完）。
            #   现按发布器命名（data/publish_factorpool.py: daily_<数据日8位>_<时间戳>.csv）解析
            #   数据日（同 live_turnlow_top 口径）；CSV 若真带 date 列则优先用列值。
            _stem = os.path.basename(_df[-1])
            _d8 = _stem.split("_")[1] if _stem.startswith("daily_") else ""
            _fdate = _rowdate or (f"{_d8[:4]}-{_d8[4:6]}-{_d8[6:]}"
                                  if len(_d8) == 8 and _d8.isdigit() else "")
            out["flags"] = {"date": _fdate, "total": _tot, "counts": _cnt}
        # 4) crowding 拥挤度仪表（★2026-10-04：供应商 → 本地兜底 双通道，见 _crowding_latest）
        _cnew2, _cch3, _ = _crowding_latest()
        if _cnew2:
            _cnew2["channel"] = _cch3
            out["crowding"] = _cnew2
        # 5) FRC 风控系数
        _rf = sorted(_fast_glob(str(_SD / "risk" / "risk_multiplier_*.json")), key=os.path.getmtime)
        if _rf:
            _rj = json.loads(Path(_rf[-1]).read_text(encoding="utf-8"))
            out["risk"] = _rj
        # ★2026-08-12 用户需求#177：因子实战归因（factor_attribution 报告 → 因子池页"实战 T+5"列）
        try:
            _af = sorted(_fast_glob(str(BASE / "output" / "factor_attribution_*.json")),
                         key=os.path.getmtime)
            if _af:
                _ad = json.loads(Path(_af[-1]).read_text(encoding="utf-8"))
                _attr_map = {}
                for _r in (_ad.get("factors") or []):
                    _attr_map[_r.get("factor")] = {
                        "n": _r.get("n_pitch", 0),
                        "t5_avg": _r.get("t5_avg"),
                        "t5_win": _r.get("t5_win"),
                        "t1_avg": _r.get("t1_avg"),
                    }
                out["attribution"] = _attr_map
        except Exception:
            pass
        # ★2026-09-14：外部因子池缺位时，用内部注册表（factors/pool/registry）当数据源，
        #   让「净化 / 当前因子 / 风控层」显示真实入池因子（只呈现元数据，不虚构 ICIR）。
        if "manifest" not in out:
            _inr = _inrepo_factors()
            if _inr:
                _today = datetime.now().strftime("%Y-%m-%d")
                out["manifest"] = {"date": _today, "n": len(_inr), "factors": _inr,
                                   "source": "inrepo", "health_stale": False}
                out["categories"] = {}
                for _f in _inr:
                    _c = _f.get("family") or "其他"
                    out["categories"][_c] = out["categories"].get(_c, 0) + 1
                out["health"] = {"date": _today, "n": len(_inr), "source": "inrepo",
                                 "rows": [{"factor": _f["name"], "status": _f["status"],
                                           "icir120": _f.get("icir120"), "t120": _f.get("t120"),
                                           "icir120_chg": None, "kind": _f["kind"],
                                           "family": _f["family"], "score": _f["score"]}
                                          for _f in _inr]}
                out["inrepo"] = _inrepo_summary(_inr)
        # ★2026-10-04 修（C2 静默空白）：crowding 仪表盘（ui_v2/pages/factors.html:159-166）读 d.crowding，
        #   而原实现仅在 crowding_*.json 存在时才下发该键 ⇒ 仪表恒渲染「市场拥挤度 — · — · 拥挤 — 只 · —」。
        #   缺失时改为显式登记（页面据此渲染「待生成 + 修复命令」），一律不留裸 '—'。
        _pending_fields(out, {
            "crowding": ("市场拥挤度仪表", _HINT_CROWD),
        })
        # ★2026-10-05 整合关联：工厂产出在因子链里的成绩单（因子页「当前因子」旁可展开）
        try:
            out["chain"] = live_chain_digest()
        except Exception as e:                                   # noqa: BLE001
            out["chain"] = {"available": False, "error": f"{type(e).__name__}: {e}"[:120]}
        _fd_cache.update({"ts": _now, "data": out})
        return out
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


# ══════════════════════════════════════════════════════════════════
# ★2026-08-12 #163 阶段 3：门户 1 API 聚合（portal_dash）
# 门户 JS 原 3 次 fetch（chain/timing/pools）→ 1 次，全部走缓存（4ms 级）
# ══════════════════════════════════════════════════════════════════
_pd_cache = {"ts": 0, "data": None}


def live_portal_dash() -> dict:
    """门户单 API 聚合（★#308 缓存 30s→300s：门户数据日链（时刻见 config/tasks.yaml）才更新，非实时；30s 太短导致频繁重算）：
    pools（5 池状态）+ timing（择时）+ chain（决策链）+ brief（简报）。页面一次 fetch 全渲染。"""
    _now = time.time()
    if _pd_cache["data"] is not None and _now - _pd_cache["ts"] < 300:
        return _pd_cache["data"]
    out = {"ok": True, "schema_version": "1.0", "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        out["pools"] = live_pools()
    except Exception:
        pass
    try:
        out["timing"] = live_timing_dash()
    except Exception:
        pass
    try:
        out["chain"] = live_chain()
    except Exception:
        pass
    try:
        out["brief"] = live_brief()
    except Exception:
        pass
    try:
        # ★2026-08-14 跨资产轮动防守信号（a_share_weak + global_rotation，因子池 P0 落地）
        _gr = BASE / "output" / "global_rotation.json"
        if _gr.exists():
            import json as _jgr
            out["global_rotation"] = _jgr.loads(_gr.read_text(encoding="utf-8"))
    except Exception:
        pass
    try:
        # ★2026-08-14 择时红绿灯（贪婪/观望/恐慌，系统性风险三档状态机）
        _tl = BASE / "output" / "traffic_light.json"
        if _tl.exists():
            import json as _jtl
            out["traffic_light"] = _jtl.loads(_tl.read_text(encoding="utf-8"))
    except Exception as _e_tl:
        # ★2026-09-13：原静默 pass → 红绿灯缺失时无任何线索（改为可见警告）
        print(f"[portal_dash] traffic_light 跳过: {type(_e_tl).__name__}: {str(_e_tl)[:120]}", flush=True)
    try:
        # ★#347 数据日（顶层，供门户摘要条"数据日"显示——完整交易日门槛）
        from data.cache import DailyCache
        _td = DailyCache().latest_trade_date()
        if not _td:
            # ★2026-09-13 防御：极偶感知（库瞬时不可读/被占）时 latest_trade_date 返 None
            #   → 原实现直接丢掉 data_date/data_semantic（门户摘要条空白，
            #   health_scan/verify_evening_chain 报 FAIL）。改为向上回退到池产物里的数据日。
            try:
                _p_req = (out.get("pools") or {}).get("opp_pool") or {}
                _td = _p_req.get("date") or ((out.get("pools") or {}).get("pitch") or {}).get("date")
                if _td:
                    print(f"[portal_dash] latest_trade_date() 返空 → 回退池产物数据日 {_td}", flush=True)
            except Exception:
                _td = None
        if _td:
            out["data_date"] = str(_td)
            # ★2026-08-14 数据即时性优化：数据日语义（盘中/盘后/周末 + 下次更新说明）
            #   ——解决"看到 13 号不知道是正常还是卡住"的观感痛点
            #   ★修复：变量名用 _dnow（勿覆盖函数顶部 float `_now = time.time()`，
            #     否则缓存 ts 变 datetime → 下次 `_now - ts` 报 TypeError 500）
            import datetime as _dt
            _dnow = _dt.datetime.now()
            _wk = _dnow.weekday()
            _hm = _dnow.hour * 100 + _dnow.minute
            _td_ts = _dt.datetime.strptime(str(_td), "%Y-%m-%d")
            _td_wk = _td_ts.weekday()
            _is_td = (_td_ts.date() == _dnow.date())
            if _is_td:
                if _hm < 930:
                    _sem = f"盘前 · 今日数据待 {_PIPE_HH} 日链更新"
                elif _hm < 1500:
                    _sem = f"盘中 · 实时数据为上一交易日（今日 {_PIPE_HH} 日链更新）"
                elif _hm < _PIPE_HM:
                    _sem = f"已收盘 · 数据 {_PIPE_HH} 管道更新中"
                else:
                    _sem = "今日数据已更新"
            else:
                _days = (_dnow.date() - _td_ts.date()).days
                if _wk >= 5:
                    _sem = f"周末 · 最新完整交易日 {_td}（周一 {_PIPE_HH} 更新）"
                elif _days >= 1:
                    _sem = f"最新完整交易日 {_td} · 今日数据 {_PIPE_HH} 日链更新"
                else:
                    _sem = f"最新完整交易日 {_td}"
            out["data_semantic"] = _sem
    except Exception as _e_dd:
        # ★2026-09-13：原静默 pass → data_date/data_semantic 为 None 时无法定位（实测运行中实例就是这么丢的）
        print(f"[portal_dash] 数据日/语义 跳过: {type(_e_dd).__name__}: {str(_e_dd)[:160]}", flush=True)
    try:
        # ★2026-08-14 数据即时性优化：下次计划运行（门户运行状态窗口数据源）
        from deck.system_live import _next_schedule
        out["next_schedule"] = _next_schedule()
    except Exception:
        pass
    try:
        # ★2026-10-09 修（check_ui_fields 报「有字段覆盖页: portal.html /api/live/portal_dash
        #   用 sched_registry 但 API 无此字段」）：ui_v2/pages/portal.html:555/559/601 的运行状态
        #   窗口读 portal_dash 的 sched_registry / sched_drift，而这两个字段只有 /api/system_live
        #   下发 ⇒ 门户恒按兜底渲染（漂移数恒 0、注册表来源恒显示"未提供"）。
        #   这里取**同一真源**（deck/system_live.py 的模块级 SCHED_REGISTRY + _sched_drift()），
        #   不另写一套解析（避免同一判据两份实现）。
        from deck.system_live import SCHED_REGISTRY, _sched_drift
        out["sched_registry"] = dict(SCHED_REGISTRY)
        out["sched_drift"] = _sched_drift()
    except Exception:
        pass
    try:
        # ★#347 API/数据源健康（各关键数据文件新鲜度——门户"当前 API 状态"）
        from deck.system_live import _api_health
        out["api_health"] = _api_health()
    except Exception:
        pass
    try:
        # ★2026-11-18 R362：dev_auto 熔断状态（解释 audit/factor_pool 为什么停更；
        #   实测 2026-11-07 熔断后审计报告停更 8 天，卡片只写「1 项滞后：audit」= 无因可查）
        from deck.system_live import dev_auto_state
        out["dev_auto"] = dev_auto_state()
    except Exception:
        pass
    try:
        # ★#289 KPI 历史序列（sparkline 数据源）：从历史文件聚合最近 12 个时点的
        #   机会池 n / Pitch长 n / Pitch短 n（按文件名 mtime 排序取最新 12 个）
        import glob as _gl, os as _os, json as _js
        out["kpi_series"] = {}
        _logs_dir = BASE / "logs"
        _series_map = {
            "opp": (sorted(_fast_glob(str(_logs_dir / "opp_pool_*.json")), key=os.path.getmtime)[-12:], lambda d: (d.get("n") if isinstance(d, dict) and isinstance(d.get("n"), int) else (len(d.get("items") or d.get("opps") or []) if isinstance(d, dict) else None))),
            "pitch": (sorted(_fast_glob(str(_logs_dir / "pitch_v2*.json")), key=os.path.getmtime)[-12:], lambda d: len(d.get("pitch") or []) if isinstance(d, dict) else None),
            "tech": (sorted(_fast_glob(str(_logs_dir / "tech_pitch*.json")), key=os.path.getmtime)[-12:], lambda d: len(d.get("pitch") or d.get("tech") or d.get("entries") or []) if isinstance(d, dict) else None),
        }
        for _k, (_fs, _fn) in _series_map.items():
            _ser = []
            for _f in _fs:
                try:
                    # ★2026-09-24：原 open() 未用 with（循环最多 36 个文件，句柄靠引用计数回收）
                    with open(_f, encoding="utf-8") as _fh:
                        _d = _js.load(_fh)
                    _v = _fn(_d)
                    if _v is not None:
                        _ser.append(_v)
                except Exception:
                    pass
            out["kpi_series"][_k] = _ser[-12:]
    except Exception:
        pass
    _pd_cache.update({"ts": _now, "data": out})
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-08-12 #165 阶段 3.5：枚举动态下发（enums）
# 前端不硬编码类型/分类中文名——registry + manifest + signal_family 动态构建，
# 新因子/新类型自动出现（可塑性设计，免改前端）
# ══════════════════════════════════════════════════════════════════
_enums_cache = {"ts": 0, "data": None}


def live_enums() -> dict:
    """枚举动态下发（60s 缓存）：
    otypes（registry 7 类 + tech_sentiment）+ categories（manifest 分类 + 中文名）+
    families（signal_family 族 + 中文名）。前端 fetch 后动态建映射，无匹配回退原文。"""
    _now = time.time()
    if _enums_cache["data"] is not None and _now - _enums_cache["ts"] < 60:
        return _enums_cache["data"]
    out = {"ok": True, "schema_version": "1.0",
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        from factors.opportunities.registry import OPPORTUNITY_TYPES
        otypes = {}
        for ot, spec in OPPORTUNITY_TYPES.items():
            otypes[ot] = spec.get("name") or ot
        otypes["tech_sentiment"] = "短线情绪"  # tech_pitch_v3 专类（registry 外）
        # ★#377 池类型中文名（四池归属，非机会类型——machine_top01 因子强/auto_pitch 自动/ai_select AI精选，
        #   否则持仓页/决策页渲染回退英文 key）
        otypes["machine_top01"] = "机器强因子"
        otypes["auto_pitch"] = "自动 Pitch"
        otypes["ai_select"] = "AI 精选"
        # ★2026-08-14 suggest 补位中文名（系统建议补位股，非机会类型，避免前端显示英文 key）
        otypes["suggest"] = "系统建议"
        out["otypes"] = otypes
    except Exception:
        pass
    try:
        from factors.signal_family import CATEGORY_TO_FAMILY, SIGNAL_FAMILY_CN, SIGNAL_FAMILY_COLOR
        out["families"] = SIGNAL_FAMILY_CN
        out["family_colors"] = SIGNAL_FAMILY_COLOR   # ★#348 族色动态下发（前端不写死颜色）
        cat_cn = {}
        for cat, fam in CATEGORY_TO_FAMILY.items():
            cat_cn[cat] = SIGNAL_FAMILY_CN.get(fam, fam)
        out["categories"] = cat_cn
    except Exception:
        pass
    try:
        # ★#348 择时四维（维度中文名 + 权重 + 颜色——前端不写死 DIM_COLORS）
        _dim_w = {"政策": 0.40, "宏观": 0.25, "情绪": 0.20, "宽度": 0.15}
        _dim_colors = {"政策": "#2563eb", "宏观": "#7c3aed", "情绪": "#0891b2", "宽度": "#ea580c"}
        out["timing_dims"] = {k: {"weight": w, "color": _dim_colors.get(k, "#64748b")}
                              for k, w in _dim_w.items()}
    except Exception:
        pass
    try:
        # ★#348 因子风格颜色（F3 风格状态机 dominant：低波/动量/反转/质量/价值——前端不写死 STYLE_COLORS）
        out["style_colors"] = {"低波": "#16a34a", "动量": "#dc2626", "反转": "#2563eb",
                               "质量": "#8b5cf6", "价值": "#f59e0b"}
    except Exception:
        pass
    try:
        # ★R341 环境-类型适配档位（regime_fit 的 ++/+/0/-/-- → 中文语义 + 展示排序权重）
        #   ★单一事实来源 = factors/policy/timing_system.py::FIT_LEVELS（不在前端写死档位文案与次序，
        #   与 otypes/style_colors/timing_dims 同一条动态下发通道；判据改档只改那一个常量）。
        from factors.policy.timing_system import FIT_LEVELS
        out["regime_fit_levels"] = FIT_LEVELS
    except Exception:
        pass
    try:
        # ★#351 短线四维打分（tech_pitch_v3 score_breakdown 维度名 + 颜色——前端不写死 sbDims）
        out["tech_dims"] = {"短线表现": {"color": "#2563eb", "weight": 40},
                            "止损安全": {"color": "#16a34a", "weight": 30},
                            "情绪": {"color": "#ea580c", "weight": 20},
                            "龙虎榜": {"color": "#7c3aed", "weight": 10}}
    except Exception:
        pass
    try:
        # ★2026-08-14 #427 FRC 排雷红旗中文名（r1_cfo_np_low/r4_roe_no_cfo 等 → 中文说明）
        #   前端短线卡原直接渲染英文 id，用户看不懂——动态从 stock_risk_map 提取 id→desc 映射下发
        _rm = _read("stock_risk_map*.json")
        _flag_cn = {}
        for _r in (_rm.get("results") or []):
            for _f in (_r.get("flags") or []):
                _fid = _f.get("id")
                if _fid and _fid not in _flag_cn and _f.get("desc"):
                    _flag_cn[_fid] = _f.get("desc")
        if _flag_cn:
            out["risk_flags"] = _flag_cn
    except Exception:
        pass
    _enums_cache.update({"ts": _now, "data": out})
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-08-13 #310：数据资产概览（unified.db asset_inventory + data_lineage + 表统计）
# 供"数据"页可读——动态数据库（整合库）的可视化入口
# ══════════════════════════════════════════════════════════════════
_data_assets_cache = {"ts": 0.0, "data": None}


def live_data_assets() -> dict:
    """数据资产概览：unified.db 各表统计 + asset_inventory（资产清单）+ data_lineage（消费链路）"""
    _now = time.time()
    if _data_assets_cache["data"] is not None and _now - _data_assets_cache["ts"] < 120:
        return _data_assets_cache["data"]
    out = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "tables": [], "inventory": [], "lineage": []}
    try:
        # ★2026-09-24：同 live_db_view——统一走 _cache_db（CACHE_DIR 口径，保留 env 覆盖）
        # ★2026-10-04 G-a：unified.db 只读枚举（生产库）→ _connect_ro
        _con = _connect_ro(_cache_db('unified.db'), timeout=3)
        _cur = _con.cursor()
        for (t,) in _cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            try:
                n = _cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                out["tables"].append({"name": t, "rows": n})
            except Exception:
                pass
        _ci = [c[1] for c in _cur.execute("PRAGMA table_info(asset_inventory)").fetchall()]
        for r in _cur.execute("SELECT * FROM asset_inventory").fetchall():
            out["inventory"].append(dict(zip(_ci, r)))
        _cl = [c[1] for c in _cur.execute("PRAGMA table_info(data_lineage)").fetchall()]
        for r in _cur.execute("SELECT * FROM data_lineage").fetchall():
            out["lineage"].append(dict(zip(_cl, r)))
        _con.close()
    except Exception as e:
        out["error"] = str(e)[:120]
    _data_assets_cache.update({"ts": _now, "data": out})
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-08 数据湖概览（「数据」页新 Tab，位于「因子实战库」之后）
#   用户需求：参照 CNEquity 概览页，做三块 —— 运行正常 / 覆盖热力 / 数据层。
#   ★架构（AGENTS.md 铁律 6「先建数据通道再建 UI」）：
#     data/build_lake_matrix.py（离线算）→ data/cache/lake_matrix.json
#       → 本接口（只读 + 切片）→ ui_v2/pages/data.html 的新 Tab。
#   ★为什么矩阵必须离线算：它是「数据集 × 交易日」的 DISTINCT 扫描（bars.db::daily_bar
#     1,735 万行(where qfq) / |minute.db| 25.5 GB），实测冷跑 49.9s、热跑 6~9s
#     ⇒ 放进 HTTP 请求路径必然把页面拖死。
#   本接口**只读文件**：不打库、不抓取、不触发构建；矩阵由日更任务刷新（config/tasks.yaml）。
#   ★产物新鲜度 = 页面可信度的前提：文件超过 _LAKE_STALE_HOURS 没刷新，hero 一律降级
#     「需要关注」并写明生成时间 —— 绝不让一份过期矩阵声称"运行正常"。
# ══════════════════════════════════════════════════════════════════
_LAKE_STALE_HOURS = 26.0            # 日更产物；超过一天多没刷新即视为过期
_LAKE_MIN_DAYS = 7                  # 最少可看交易日数（防 days=1 把热力压成一条线）
_lake_cache = {"key": None, "data": None, "meta": None}


def _lake_matrix_path() -> Path:
    """矩阵路径 = config/data_coverage.yaml::lake_overview.matrix（缺失回退标准路径）。

    ★路径也是"会变的东西"，所以走配置（铁律 2），不在代码里写死 —— 构建器与接口读同一份配置。
    """
    rel = "data/cache/lake_matrix.json"
    try:
        import yaml as _yaml
        _p = BASE / "config" / "data_coverage.yaml"
        if _p.exists():
            _lv = ((_yaml.safe_load(_p.read_text(encoding="utf-8")) or {})
                   .get("lake_overview") or {})
            rel = str(_lv.get("matrix") or rel)
    except Exception:
        pass
    _q = Path(rel)
    return _q if _q.is_absolute() else (BASE / _q)


def _lake_matrix() -> dict:
    """读矩阵 JSON（按 mtime+size 缓存解析结果）。返回 {'data': dict|None, 'meta': dict}。

    ★构建器用「写 .tmp → replace」原子替换 ⇒ 任何读者看到的都是完整文件，不会读到半个 JSON。
    """
    p = _lake_matrix_path()
    meta = {"path": str(p), "name": p.name, "exists": p.exists(), "bytes": None,
            "mtime": None, "age_hours": None, "stale": True, "error": None}
    if not p.exists():
        meta["error"] = f"矩阵不存在：{p}"
        return {"data": None, "meta": meta}
    try:
        _st = p.stat()
        meta["bytes"] = _st.st_size
        meta["mtime"] = datetime.fromtimestamp(_st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        meta["age_hours"] = round((time.time() - _st.st_mtime) / 3600.0, 1)
        meta["stale"] = meta["age_hours"] > _LAKE_STALE_HOURS
    except Exception as e:                                     # noqa: BLE001
        meta["error"] = f"文件信息读不到：{type(e).__name__}: {str(e)[:80]}"
    _key = (str(p), meta.get("bytes"), meta.get("mtime"))
    if _lake_cache["data"] is not None and _lake_cache["key"] == _key:
        return {"data": _lake_cache["data"], "meta": meta}
    try:
        _d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(_d, dict) or not _d.get("days"):
            raise ValueError("矩阵结构异常（没有 days）")
        _lake_cache.update({"key": _key, "data": _d, "meta": meta})
        return {"data": _d, "meta": meta}
    except Exception as e:                                     # noqa: BLE001
        meta["error"] = f"矩阵解析失败：{type(e).__name__}: {str(e)[:120]}"
        return {"data": None, "meta": meta}


def live_lake_overview(days=None) -> dict:
    """数据湖概览：运行正常（hero）/ 覆盖热力（数据集 × 交易日矩阵）/ 数据层（7 列清单）。

    参数 `days`：只回矩阵尾部 N 个交易日（缺省取矩阵 window.default_days）——
    矩阵一次算好最多 max_days 天，页面换窗口不需要重算，**只切片**。
    非法/越界输入一律夹紧到 [7, 可用天数]，绝不 500（缺省兜底）。
    """
    out: dict = {"ok": False, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        _got = _lake_matrix()
        data, meta = _got["data"], _got["meta"]
        out["file"] = meta
        if data is None:
            out["error"] = meta.get("error") or "矩阵不可用"
            out["hint"] = "先跑：python data/build_lake_matrix.py（离线生成矩阵；页面不现算）"
            return out

        _all = list(data.get("days") or [])
        _win = data.get("window") or {}
        try:
            _n = int(days)
        except (TypeError, ValueError):
            _n = int(_win.get("default_days") or 90)
        _n = max(_LAKE_MIN_DAYS, min(_n, len(_all) or _LAKE_MIN_DAYS))
        _days = _all[-_n:]

        out.update({
            "ok": True,
            "generated_at": data.get("generated_at"),
            "elapsed_ms": data.get("elapsed_ms"),
            "anchor": data.get("anchor"),
            "anchor_source": data.get("anchor_source"),
            "calendar_anchor": data.get("calendar_anchor"),
            "anchor_boost": data.get("anchor_boost") or {},
            "asof_note": data.get("asof_note"),
            "days": _days,
            "window": {"days": len(_days), "start": _days[0] if _days else None,
                       "end": _days[-1] if _days else None,
                       "default_days": _win.get("default_days"), "max_days": _win.get("max_days"),
                       "available_days": len(_all),
                       "stale_grace_days": _win.get("stale_grace_days")},
            # ★cells 与 days 一一对应 ⇒ 切片必须同步裁 cells，否则热力与横轴错位
            "rows": [dict(r, cells=list(r.get("cells") or [])[-_n:])
                     for r in (data.get("rows") or [])],
            "layers": data.get("layers") or [],
            "legend": data.get("legend") or [],
            "heat_modes": data.get("heat_modes") or {},
            "semantics_vocab": data.get("semantics_vocab") or {},
            "stats": data.get("stats") or {},
            "inventory": data.get("inventory") or {},
            "config_problems": data.get("config_problems") or [],
        })

        # ── 实时补充⓪：每行挂「补下载」通道元数据（★2026-10-15 R347，用户需求）──
        #   通道真源 = config/data_coverage.yaml::refill；接口**不写死任何脚本名**（铁律 1/2）。
        #   ★为什么挂在这里而不是让构建器写进矩阵：矩阵是**数据快照**（日更），补下载通道是
        #     **运行能力** —— 改了配置不该等下一次矩阵重建才生效，页面按钮要立刻跟着变。
        _rf = _refill_map()
        _specs = _rf.get("map") or {}
        for _r in (out.get("rows") or []):
            _r["refill"] = refill_info(_r.get("key"))
        out["refill_meta"] = {
            "source": "config/data_coverage.yaml::refill",
            "path": _rf.get("meta", {}).get("path"),
            "error": _rf.get("meta", {}).get("error"),
            "n": len(_specs),
            "n_available": sum(1 for _v in _specs.values()
                               if (_v.get("task") or _v.get("cmd")) and not _v.get("unavailable")),
            "n_unavailable": sum(1 for _v in _specs.values() if _v.get("unavailable")),
        }
        # ── 实时补充⓪′：一键补下载（滞后项批量）的进度（★2026-10-16 R348）──
        #   与逐行「补下载」同一份状态机；纯读、无副作用、绝不抛（页面靠它显示 k/N）。
        try:
            out["refill_batch"] = refill_batch_state()
        except Exception as e:                                 # noqa: BLE001
            out["refill_batch"] = {"state": "idle", "error": f"{type(e).__name__}: {str(e)[:80]}"}

        # ── 实时补充①：完整管道进度（★R160 口径：单一事实来源 data.manual_update.check_busy）──
        _pipe = {"running": False}
        try:
            _p = _pipeline_progress()
            _pipe = {"running": bool(_p.get("running")), "kind": _p.get("kind") or "",
                     "step": _p.get("step") or "", "step_index": _p.get("step_index"),
                     "steps_total": _p.get("steps_total"), "elapsed_min": _p.get("elapsed_min"),
                     "log": _p.get("log") or ""}
        except Exception as e:                                 # noqa: BLE001
            _pipe = {"running": False, "error": f"{type(e).__name__}: {str(e)[:80]}"}
        out["pipeline"] = _pipe

        # ── hero：以构建结果为准，再按**文件新鲜度 / 管道在跑**两件事动态校正 ──
        hero = dict(data.get("hero") or {})
        notes = list(hero.get("notes") or [])
        if meta.get("stale") and meta.get("age_hours") is not None:
            notes.append({"level": "warn",
                          "text": f"矩阵是 {meta['age_hours']:.1f} 小时前生成的（{data.get('generated_at')}）"
                                  f"⇒ 下面每一行都只代表那一刻；刷新命令："
                                  f"python data/build_lake_matrix.py"})
        if _pipe.get("running"):
            _txt = (f"第 {_pipe['step_index']}/{_pipe['steps_total']} 步：{_pipe['step']}"
                    if _pipe.get("step_index") else (_pipe.get("step") or _pipe.get("kind") or "运行中"))
            notes.append({"level": "info",
                          "text": f"★完整数据管道正在运行（{_txt}）—— 标为滞后/缺口的数据集"
                                  f"可能正被这次运行重算，跑完再看（R160 口径）"})
        if _rf.get("meta", {}).get("error"):
            notes.append({"level": "warn",
                          "text": f"补下载通道配置读不到（{_rf['meta']['error']}）⇒ 数据层的"
                                  f"「补下载」按钮会缺失；检查 config/data_coverage.yaml::refill"})
        hero["notes"] = notes
        if hero.get("state") == "healthy" and any(x.get("level") == "warn" for x in notes):
            hero["state"] = "attention"
            hero["state_label"] = "需要关注"
            hero["message"] = (f"{out['stats'].get('datasets') or 0} 个数据集 · "
                               f"有需要关注的事项（见下方说明）")
        out["hero"] = hero
        return out
    except Exception as e:                                     # noqa: BLE001
        # 接口绝不打 500：页面按「接口不可用」显示未知，不显示绿色健康
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-15 R347 数据层「补下载」（用户需求：数据层每个数据集行一个「补下载」）
#   真源 = config/data_coverage.yaml::refill（见该文件 refill 段的长注释）：
#     一条 = {task: 计划任务名} | {cmd: [脚本相对仓根, 参数...]} | {unavailable: 原因}
#   本段只做三件事：读配置（带缓存）/ 把通道下发给页面 / 按通道后台拉起。
#   ★为什么分两个通道：
#     task ⇒ 直接复用 start_task()：「任务」页台账、单飞锁、手动触发语义全部同源，
#            不另造一套执行器；
#     cmd  ⇒ 这些取数脚本**没有计划任务**（20 个数据集里 12 个没有），但都幂等、都支持
#            「只补近期」（--since / --days）。走 data/task_run.py（与 start_task 同一个
#            包装器）拿同样的台账 / 锁 / 日志，台账主键用合成名 `refill:<key>`。
#   ★unavailable ⇒ 明确拒绝并讲原因（例：dividend —— 仓内没有写 stock_dividend.db::dividend
#     那张表的脚本）。宁可按钮置灰 + 说明，也不起一个"看起来跑了"的空进程（R345 语义）。
# ══════════════════════════════════════════════════════════════════
_REFILL_CACHE = {"key": None, "data": None}


def _refill_map() -> dict:
    """整份 refill 段（按文件 size+mtime 缓存）。返回 {'map': dict, 'meta': dict}。

    ★只读配置、绝不抛：读不到就让页面少几个按钮，不能把整个「数据湖概览」打成 500。
    """
    p = BASE / "config" / "data_coverage.yaml"
    meta = {"path": str(p), "exists": p.exists(), "count": 0, "error": None}
    if not p.exists():
        meta["error"] = "配置不存在：%s" % p
        return {"map": {}, "meta": meta}
    try:
        _st = p.stat()
        _key = (str(p), _st.st_size, _st.st_mtime)
    except Exception as e:                                     # noqa: BLE001
        meta["error"] = "%s: %s" % (type(e).__name__, str(e)[:80])
        return {"map": {}, "meta": meta}
    if _REFILL_CACHE.get("key") == _key and _REFILL_CACHE.get("data") is not None:
        meta["count"] = len(_REFILL_CACHE["data"])
        return {"map": _REFILL_CACHE["data"], "meta": meta}
    try:
        import yaml as _yaml
        _rf = (_yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("refill") or {}
        if not isinstance(_rf, dict):
            raise ValueError("refill 段不是映射（键值对）")
        rf = {}
        for _k, _v in _rf.items():
            rf[str(_k)] = _v if isinstance(_v, dict) else {}
    except Exception as e:                                     # noqa: BLE001
        meta["error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
        return {"map": {}, "meta": meta}
    _REFILL_CACHE.update({"key": _key, "data": rf})
    meta["count"] = len(rf)
    return {"map": rf, "meta": meta}


def refill_info(key: str) -> dict:
    """纯函数：某个数据集 key 的补下载通道（**只算不触发**；页面与写端点同一口径）。

    返回 `{key, available, channel, task, cmd, label, eta, reason}`；
    `channel ∈ task | cmd | unavailable | none`，**按钮能不能点只看 available**。
    """
    info = {"key": str(key or ""), "available": False, "channel": "none",
            "task": None, "cmd": [], "label": "", "eta": "", "reason": ""}
    spec = (_refill_map().get("map") or {}).get(info["key"])
    if not isinstance(spec, dict):
        info["reason"] = "config/data_coverage.yaml::refill 里没有这个数据集的补下载通道"
        return info
    info["label"] = str(spec.get("label") or "")
    info["eta"] = str(spec.get("eta") or "")
    if spec.get("unavailable"):
        info["channel"] = "unavailable"
        info["reason"] = str(spec.get("unavailable"))
        return info
    if spec.get("task"):
        info.update({"channel": "task", "task": str(spec["task"]), "available": True})
        return info
    _cmd = [str(a) for a in (spec.get("cmd") or [])]
    if _cmd:
        info.update({"channel": "cmd", "cmd": _cmd, "available": True})
        return info
    info["reason"] = "refill 条目既没有 task 也没有 cmd（配置写错了）"
    return info


def refill_task_name(key: str) -> str:
    """cmd 通道在台账 / 锁文件里用的合成主键：`refill:<key>`（文件名里 ':' 会被换成 '_'）。"""
    return "refill:%s" % str(key or "")


def lake_refill(key: str) -> dict:
    """按数据集 key 补下载（**写端点**）：跑该数据集的权威写入器，不等它跑完。

    校验链（与 start_task 同源、缺一不可）：manual.enabled → 配置里有这个 key →
    通道可用（不是 unavailable）→ 未在跑 → 脚本在仓根内且存在 → 包装器存在。
    返回 `{ok, key, channel, name, pid, log, cmd, ts}`；失败一律 `{ok:false, error}`。
    """
    out: dict = {"ok": False, "key": str(key or ""), "channel": None,
                 "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        import subprocess as _sp
        from data import task_runs as _tr

        cfg = _tr.config()
        man = cfg.get("manual") or {}
        if not bool(man.get("enabled", True)):
            out["error"] = "手动触发已关闭（config/task_console.yaml::manual.enabled=false）"
            return out
        info = refill_info(out["key"])
        out["channel"] = info.get("channel")
        out["label"] = info.get("label") or ""
        if not info.get("available"):
            out["error"] = info.get("reason") or "这个数据集没有可用的补下载通道"
            if info.get("channel") == "unavailable":
                out["next"] = ("已知数据边界：不是页面缺陷。要补请按上面的原因手工处理，"
                               "或在 config/data_coverage.yaml::refill 里登记新通道。")
            return out

        # ① task 通道：直接复用「任务」页那套（台账 / 单飞锁 / 页面可见全部同源）
        if info.get("channel") == "task":
            r = start_task(info.get("task"))
            out.update({"ok": bool(r.get("ok")), "name": r.get("name"), "pid": r.get("pid"),
                        "log": r.get("log"), "task": info.get("task")})
            if not r.get("ok"):
                out["error"] = r.get("error") or "任务启动失败"
            elif _REFILL_BATCH.get("state") != "running":
                # ★R355：单项补下载也重建矩阵（批次内的单项不重建 —— 收尾统一重建一次）
                _matrix_rebuild_async("refill:%s" % out["key"])
            return out

        # ② cmd 通道：同一个包装器 data/task_run.py，台账主键用合成名 refill:<key>
        name = refill_task_name(out["key"])
        out["name"] = name
        if _tr.is_running(name):
            out["error"] = "补下载正在运行，未重复触发（%s）" % _tr.lock_path(name)
            return out
        runner = BASE / "data" / "task_run.py"
        if not runner.exists():
            out["error"] = "执行包装器缺失：%s" % runner
            return out
        seq = list(info.get("cmd") or [])
        rel = str(seq[0] if seq else "").strip()
        if not rel:
            out["error"] = "refill.cmd 第一条必须是脚本路径（配置写错了）"
            return out
        script = Path(rel)
        if not script.is_absolute():
            script = BASE / script
        try:
            script = script.resolve()
        except Exception:                                      # noqa: BLE001
            pass
        # ★脚本必须落在仓根内：配置写错（或写了 ../）时宁可不跑，也不执行仓外任意路径
        try:
            _inside = script.is_relative_to(BASE.resolve())
        except AttributeError:                                 # Python < 3.9 兜底
            _inside = str(script).startswith(str(BASE.resolve()))
        if not _inside:
            out["error"] = "refill.cmd 的脚本必须在仓根内：%s" % script
            return out
        if not script.exists():
            out["error"] = "脚本不存在：%s" % script
            return out
        safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in out["key"]) or "key"
        log_p = BASE / "logs" / ("lake_refill_%s_%s.log"
                                 % (safe, datetime.now().strftime("%Y%m%d_%H%M%S")))
        args = [str(a) for a in seq[1:]]
        cmdline = [sys.executable, str(runner), "--task", name, "--script", str(script),
                   "--source", "manual", "--"] + args
        env = dict(os.environ)
        env["LWQUANT_CACHE_DIR"] = str(BASE / "data")
        # ★与 start_task 同一约定：真正写这份文件的是下面的 Popen(stdout=fh)，包装器只记账
        #   不重复写（R345：每条运行都必须有自己的输出日志，不许 DEVNULL）。
        env["DSQ_TASK_LOG_REDIRECTED"] = "1"
        try:
            env["DSQ_TASK_LOG"] = str(log_p.relative_to(BASE)).replace("\\", "/")
        except ValueError:
            env["DSQ_TASK_LOG"] = str(log_p)
        flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0   # DETACHED|NEW_PROCESS_GROUP
        fh = open(str(log_p), "ab")
        try:
            p = _sp.Popen(cmdline, cwd=str(BASE), env=env, stdin=_sp.DEVNULL, stdout=fh,
                          stderr=_sp.STDOUT, close_fds=True, creationflags=flags)
        finally:
            fh.close()
        pid = int(p.pid)
        for _ in range(30):                                    # venv 会 re-exec：真 pid 在锁里
            time.sleep(0.1)
            _lk = _tr.read_lock(name)
            if _lk and _lk.get("pid"):
                pid = int(_lk["pid"])
                break
        out.update({"ok": True, "pid": pid, "log": str(log_p), "source": "manual",
                    "script": str(script), "cmd": [str(script)] + args})
        if _REFILL_BATCH.get("state") != "running":
            # ★R355：单项补下载也重建矩阵（批次内的单项不重建 —— 收尾统一重建一次）
            _matrix_rebuild_async("refill:%s" % out["key"])
    except Exception as e:                                     # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-17 R355「补下载后自动重建数据湖矩阵」
#   （用户需求：多轮「一键补下载」但状态没有任何变化）
#   现场：补下载 rc=0、数据确实落库了，但页面读的是 data/cache/lake_matrix.json —— 那份文件
#     只有计划任务 LWQuant-LakeMatrix（每天 20:10）会重建 ⇒ 用户点多少轮，页面的水位/状态
#     都还是**昨天的快照**。实测 2026-10-17 19:31 取到 `generated_at=2026-10-16 21:38`（age 21.9h），
#     手动重建后 quality 水位 2026-06-30→2026-09-30、margin_market lag→fresh ——
#     正是"补了但看不见"。2026-10-16 那轮 9 项批次收尾也留下 21.9 小时的快照差。
#   ⇒ 补下载收尾（单项 / 批次都算）后**异步**拉起一次构建（实测 12~47s；绝不能在 HTTP 线程里算，
#     矩阵要逐库 COUNT/MIN/MAX，冷跑曾达 46.9s）。与 20:10 定时任务并发时也无害：构建器是
#     「先写 .tmp 再 replace」的原子写，后跑的那次覆盖前一次，读到的永远是完整文件。
# ══════════════════════════════════════════════════════════════════
_MATRIX = {"state": "idle",          # idle | running | done | failed | unknown
           "trigger": None,          # 谁触发的（refill:<key> / refill_batch:N 项）
           "started": None, "finished": None,
           "rc": None, "pid": None, "log": None, "elapsed_s": None, "error": None}
_MATRIX_LOCK = None
_MATRIX_BUILDER = "data/build_lake_matrix.py"


def _mx_lock():
    """矩阵重建状态锁（懒建 RLock；理由同 `_rb_lock` —— 快照函数自己也要拿锁）。"""
    global _MATRIX_LOCK
    if _MATRIX_LOCK is None:
        import threading as _th
        _MATRIX_LOCK = _th.RLock()
    return _MATRIX_LOCK


def _matrix_path() -> Path:
    return BASE / "data" / "cache" / "lake_matrix.json"


def _matrix_build_state() -> dict:
    """重建任务 + 产物文件的快照（纯读；页面据此显示「正在重建 / 已重建 / 失败」）。"""
    with _mx_lock():
        snap = dict(_MATRIX)
    p = _matrix_path()
    try:
        st = p.stat()
        snap["bytes"] = int(st.st_size)
        snap["mtime"] = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        snap["age_s"] = int(time.time() - st.st_mtime)
    except Exception:                                          # noqa: BLE001
        snap.update({"bytes": None, "mtime": None, "age_s": None})
    # ★2026-11-08（业主报障：页面永久显示"★矩阵重建失败"）：
    #   失败态存在**进程内存**里，一旦某次重建失败，即使之后人工重跑成功、产物已更新，
    #   页面仍会一直挂着红字。判据：**产物文件的 mtime 晚于本次失败的时间** ⇒ 说明之后
    #   已有一次成功构建把它取代了 ⇒ 该失败态**作废**（保留 superseded 便于排错，但不再报警）。
    if snap.get("state") == "failed" and snap.get("finished") and snap.get("mtime"):
        try:
            if datetime.strptime(snap["mtime"], "%Y-%m-%d %H:%M:%S") > \
                    datetime.strptime(str(snap["finished"]), "%Y-%m-%d %H:%M:%S"):
                snap["state"] = "done"
                snap["superseded_failure"] = str(snap.get("finished"))
                snap["error"] = None
                snap["finished"] = snap["mtime"]
        except Exception:                                      # noqa: BLE001
            pass
    return snap


def _matrix_watch(proc) -> None:
    """盯住构建子进程：退出后回填 rc / 耗时 / 完成时间（页面靠它判断"矩阵已更新"）。"""
    t0 = time.time()
    try:
        rc = proc.wait(timeout=1800)
    except Exception:                                          # noqa: BLE001
        rc = None
    dur = round(time.time() - t0, 1)
    with _mx_lock():
        if int(_MATRIX.get("pid") or 0) != int(proc.pid):
            return                                             # 已被更晚的一次重建取代
        err = None
        if rc != 0:
            err = ("构建器退出码 %s（看日志 %s）" % (rc, _MATRIX.get("log")))
        _MATRIX.update({"state": "done" if rc == 0 else "failed", "rc": rc,
                        "finished": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "elapsed_s": dur, "error": err})


def _matrix_rebuild_async(trigger: str = "") -> dict:
    """异步跑一次 `data/build_lake_matrix.py`（已在跑就不重复起）。返回 {ok, pid, log, error}。"""
    out = {"ok": False, "pid": None, "log": None, "error": None}
    try:
        import subprocess as _sp
        from data import task_runs as _tr
        b = BASE / _MATRIX_BUILDER
        if not b.is_file():
            out["error"] = "构建器缺失：%s" % b
            return out
        with _mx_lock():
            pid = _MATRIX.get("pid")
            if _MATRIX.get("state") == "running" and pid and _tr._pid_alive(int(pid)):
                out.update({"ok": True, "pid": int(pid), "log": _MATRIX.get("log"),
                            "skipped": "已有一次矩阵重建在跑（不重复起）"})
                return out
            log_p = BASE / "logs" / ("lake_matrix_rebuild_%s.log"
                                     % datetime.now().strftime("%Y%m%d_%H%M%S"))
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0   # DETACHED|NEW_GROUP
            fh = open(str(log_p), "ab")
            try:
                proc = _sp.Popen([sys.executable, "-B", "-X", "utf8", str(b)],
                                 cwd=str(BASE), env=env, stdin=_sp.DEVNULL, stdout=fh,
                                 stderr=_sp.STDOUT, close_fds=True, creationflags=flags)
            finally:
                fh.close()
            _MATRIX.update({"state": "running", "trigger": str(trigger or ""),
                            "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "finished": None, "rc": None, "pid": int(proc.pid),
                            "log": str(log_p), "elapsed_s": None, "error": None})
            out.update({"ok": True, "pid": int(proc.pid), "log": str(log_p)})
        import threading as _th
        _th.Thread(target=_matrix_watch, args=(proc,), daemon=True,
                   name="lake_matrix_watch").start()
    except Exception as e:                                     # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
        with _mx_lock():
            _MATRIX.update({"state": "failed", "rc": None, "error": out["error"],
                            "finished": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-16 R348「滞后项一键补下载」（用户需求：数据层全部展开 + 滞后项一键补下载）
#   ★为什么不是「前端循环调 N 次 lake_refill」：R347 的现场证据（daily_bar 单行 751s、
#     19 行被饿死）说明这台 NAS 上并发拉数会互相拖死；一次点起 N 个下载进程 = 自己制造
#     那种争用。⇒ 本段是**顺序队列**：一个跑完（台账锁消失）再起下一个，进度由 GET 接口
#     /api/live/lake_overview 的 refill_batch 字段下发给页面。
#   ★真源仍是 config/data_coverage.yaml::refill —— 本段不新增任何脚本名（铁律 1/2）；
#     也**不碰 tasks.yaml**（那份是计划任务的单一真源，见 R347 的取舍说明）。
#   ★状态只在内存：Deck 重启会丢「进度显示」，但已拉起的下载进程（detached）与台账锁
#     不受影响（重新点一次会被单飞锁挡住重复启动）。
# ══════════════════════════════════════════════════════════════════
_REFILL_BATCH = {
    "state": "idle",           # idle | running | done
    "scope": None,             # lag | gap | keys
    "keys": [],                # 本轮队列（按矩阵顺序）
    "current": None, "current_index": 0,
    # ★R351：四个**互不混淆**的终态（原实现把「还在跑」和「真失败」都塞进 failed）
    #   done          rc=0                —— 跑完了
    #   partial       rc ∈ (6,)           —— 跨脚本约定「到达自身时限、部分完成、下轮续传」（不是坏）
    #   still_running 等待窗口内锁未释放 / 台账无结束记录 —— **不能断定失败**（进程仍在后台跑）
    #   failed        rc ∉ (0,6) 或压根没起起来 —— 这才是真失败，值得报警
    "done": [], "partial": [], "still_running": [], "failed": [], "skipped": [],
    "started": None, "finished": None, "error": None,
    "max_wait_s": 1800.0,      # 单项最长等待：超了就记 still_running 并继续下一项（进程仍在后台跑）
}
_REFILL_BATCH_LOCK = None
_REFILL_BATCH_SCOPES = ("lag", "gap")
# ★R351：跨脚本「设计内部分完成」退出码约定（与 data/daily_pipeline.py 的 partial_exit 同一把尺）：
#   6 = 到达脚本自身的单轮预算（如 p11_moneyflow.py --max-seconds、fetch_quality.py 有失败票），
#   已处理的部分已落盘，下轮续传 ⇒ 既不是成功也不是失败。
_REFILL_PARTIAL_RC = (6,)


def _rb_lock():
    """批次状态锁（懒建：本模块顶部不 import threading，避免为一个功能动全局导入）。

    ★必须是 **RLock**：`lake_refill_batch()` 在持锁检查「上一轮是否还在跑」时会调用
    `refill_batch_state()`，而后者自己也要拿同一把锁 —— 用普通 Lock 就是自死锁
    （2026-10-16 实测：第二次 POST 把整个 Deck 的接口线程挂住，页面随之不可用）。
    """
    global _REFILL_BATCH_LOCK
    if _REFILL_BATCH_LOCK is None:
        import threading as _th
        _REFILL_BATCH_LOCK = _th.RLock()
    return _REFILL_BATCH_LOCK


def refill_batch_state() -> dict:
    """一键补下载的进度快照（纯读；页面靠它显示 k/N，接口绝不因此抛）。"""
    st = _REFILL_BATCH
    with _rb_lock():
        snap = {"state": st.get("state"), "scope": st.get("scope"),
                "keys": list(st.get("keys") or []), "current": st.get("current"),
                "current_index": st.get("current_index") or 0,
                "done": [dict(x) for x in (st.get("done") or [])],
                "partial": [dict(x) for x in (st.get("partial") or [])],
                "still_running": [dict(x) for x in (st.get("still_running") or [])],
                "failed": [dict(x) for x in (st.get("failed") or [])],
                "skipped": [dict(x) for x in (st.get("skipped") or [])],
                "started": st.get("started"), "finished": st.get("finished"),
                "error": st.get("error")}
    snap["running"] = snap["state"] == "running"
    snap["n_total"] = len(snap["keys"])
    # ★R351：n_done 仍是"已处理项"（进度分母），但四个终态各自可数 —— 页面据此分档显示
    snap["n_done"] = (len(snap["done"]) + len(snap["partial"])
                      + len(snap["still_running"]) + len(snap["failed"]))
    snap["n_ok"] = len(snap["done"])
    snap["n_partial"] = len(snap["partial"])
    snap["n_still_running"] = len(snap["still_running"])
    snap["n_failed"] = len(snap["failed"])
    # ★R355：矩阵重建状态（补下载收尾会自动重建；页面据此显示"正在重建/已重建"并继续轮询）
    snap["matrix"] = _matrix_build_state()
    return snap


def refill_batch_candidates(scope: str = "lag") -> dict:
    """按 scope 从**当前矩阵**取候选 key（不触发任何东西）。

    - `lag` = 滞后（status ∈ lag/stale）= 页面 hero 那个「滞后」指标的口径；
    - `gap` = 真缺口（status ∈ stale/missing/empty）—— 比 lag 更窄、更该补的那一批。
    返回 `{'keys': [...], 'error': None}`。
    """
    m = _lake_matrix()
    data = m.get("data") or {}
    rows = data.get("rows") or []
    if not rows:
        return {"keys": [], "error": m.get("meta", {}).get("error") or "矩阵里没有 rows"}
    want = ("lag", "stale") if scope == "lag" else ("stale", "missing", "empty")
    return {"keys": [str(r.get("key")) for r in rows if r.get("status") in want], "error": None}


def _refill_batch_worker(keys) -> None:
    """顺序执行队列：启动一个 → 等它跑完（台账锁消失）→ 再启动下一个。"""
    st = _REFILL_BATCH
    try:
        from data import task_runs as _tr
        for i, k in enumerate(keys):
            st["current"] = k
            st["current_index"] = i + 1
            r = lake_refill(k)
            name = (r.get("name")
                    or (r.get("task") if r.get("channel") == "task" else None)
                    or refill_task_name(k))
            if not r.get("ok"):
                st["failed"].append({"key": k, "channel": r.get("channel"),
                                     "error": r.get("error") or "启动失败"})
                continue
            t0 = time.time()
            cap = float(st.get("max_wait_s") or 1800.0)
            timed_out = False
            while time.time() - t0 < cap:
                time.sleep(2.0)
                try:
                    if not _tr.is_running(name):
                        break
                except Exception:                              # noqa: BLE001
                    break
            else:
                timed_out = True
            rc = None
            dur = None
            try:
                e = (_tr.last_ends() or {}).get(name) or {}
                rc = e.get("rc")
                dur = e.get("dur_s")
            except Exception:                                  # noqa: BLE001
                pass
            rec = {"key": k, "name": name, "rc": rc, "dur_s": dur,
                   "wait_s": round(time.time() - t0, 1)}
            if timed_out:
                # ★R351：**等待窗口内没跑完 ≠ 失败** —— 进程仍在后台跑（实测 finance_report 21:02 起
                #   被 1801.9s 记成 failed，而它的后台进程 pid 仍活着）。单列 still_running 档。
                rec["error"] = ("等待 %.0fs 仍未结束（队列继续下一项；它仍在后台跑，不算失败）" % cap)
                st["still_running"].append(rec)
            elif rc is None:
                # 锁已释放但台账**没有结束记录** —— 无法断定成败，同样不塞进 failed（宁可少报也不误报）
                rec["error"] = "锁已释放但台账没有结束记录（无法断定成败；看 logs/lake_refill_*.log）"
                st["still_running"].append(rec)
            elif rc in _REFILL_PARTIAL_RC:
                # ★R351：跨脚本约定 rc=6 = 到达自身单轮预算、部分完成、下轮续传 ⇒ 单列 partial 档
                rec["error"] = None
                st["partial"].append(rec)
            elif rc != 0:
                rec["error"] = "退出码 %s（真失败；看 logs/lake_refill_*.log 尾部）" % rc
                st["failed"].append(rec)
            else:
                st["done"].append(rec)
    except Exception as e:                                     # noqa: BLE001
        st["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    finally:
        st["state"] = "done"
        st["current"] = None
        st["finished"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # ★R355：队列收尾后自动重建矩阵 —— 否则页面读的仍是旧快照
        #   （现场：2026-10-16 那轮 9 项批次跑完，页面还是 21.9 小时前的数字）。
        try:
            _matrix_rebuild_async("refill_batch:%d 项" % len(keys))
        except Exception:                                      # noqa: BLE001
            pass


def lake_refill_batch(payload=None) -> dict:
    """滞后项一键补下载（**写端点**）：把滞后数据集排进顺序队列，立即返回。

    `payload` 支持两种：
      - `{"scope": "lag"}`（默认）= 矩阵里 status ∈ lag/stale 的全部数据集；
      - `{"keys": [...]}`          = 显式指定（页面「只补缺口」传 gap 对应的 key 列表）。
    逐项复用 `lake_refill()`（同一套校验链 / 台账 / 单飞锁 / 输出日志）；不可补与已在跑的
    一律进 `skipped` 并讲原因，**不为凑数起空进程**（R345 语义）。
    """
    p = payload if isinstance(payload, dict) else {}
    keys_in = p.get("keys")
    scope = str(p.get("scope") or ("keys" if keys_in else "lag")).strip() or "lag"
    out = {"ok": False, "scope": scope, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "queued": 0, "keys": [], "skipped": []}
    try:
        from data import task_runs as _tr
        cfg = _tr.config()
        if not bool((cfg.get("manual") or {}).get("enabled", True)):
            out["error"] = "手动触发已关闭（config/task_console.yaml::manual.enabled=false）"
            return out
        with _rb_lock():
            if _REFILL_BATCH.get("state") == "running":
                _b = refill_batch_state()
                out["error"] = ("上一轮一键补下载还在跑（当前 %s，已结束 %d/%d）—— 等它跑完再点"
                                % (_b.get("current"), _b.get("n_done"), _b.get("n_total")))
                return out
        if keys_in:
            cand = [str(k) for k in keys_in]
        elif scope in _REFILL_BATCH_SCOPES:
            c = refill_batch_candidates(scope)
            if c.get("error"):
                out["error"] = ("取不到当前矩阵的滞后清单：%s（先跑 python data/build_lake_matrix.py）"
                                % c["error"])
                return out
            cand = c["keys"]
        else:
            out["error"] = "scope 只支持 lag / gap，或直接给 keys"
            return out
        seen, queue, skipped = set(), [], []
        for k in cand[:20]:
            if not k or k in seen:
                continue
            seen.add(k)
            info = refill_info(k)
            if not info.get("available"):
                skipped.append({"key": k,
                                "reason": info.get("reason") or "没有可用的补下载通道"})
                continue
            name = info.get("task") if info.get("channel") == "task" else refill_task_name(k)
            if _tr.is_running(name):
                skipped.append({"key": k, "reason": "已在运行（%s）" % name})
                continue
            queue.append(k)
        out["skipped"] = skipped
        if not queue:
            out["error"] = ("没有可补的数据集（%d 个候选里 %d 个不可补或已在运行）"
                            % (len(seen), len(skipped)))
            return out
        with _rb_lock():
            _REFILL_BATCH.update({"state": "running", "scope": scope, "keys": list(queue),
                                  "current": None, "current_index": 0, "done": [], "partial": [],
                                  "still_running": [], "failed": [], "skipped": skipped,
                                  "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                  "finished": None, "error": None})
        import threading as _th
        _th.Thread(target=_refill_batch_worker, args=(list(queue),),
                   name="lake_refill_batch", daemon=True).start()
        out.update({"ok": True, "queued": len(queue), "keys": queue})
        out["note"] = ("已排入顺序队列：一个跑完再起下一个（★不并发 —— 这台 NAS 上并发拉数会互相"
                       "拖死，R347 实证）。进度见本页「一键补下载」那一条；台账 logs/task_runs.jsonl "
                       "记 refill:<key>，日志 logs/lake_refill_<key>_*.log。★结束状态分四档"
                       "（R351）：跑了 / 部分完成（rc=6，下轮续传）/ 仍在跑（等待窗口内没结束，"
                       "进程还在后台）/ 真失败（rc≠0,6）—— 后两档不再混为一谈。"
                       "跑完后本页会自动重建数据湖矩阵（R355：约 30~45 秒，期间显示「⟳ 正在重建」），"
                       "完成后水位与热力自动更新 —— 不必再手工重跑 data/build_lake_matrix.py。")
    except Exception as e:                                     # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-16 R349：把「每日更新数据」按分类整合进「任务」页（业主需求）
#   业主原话：「将每日更新数据分类整合到『任务』中，支持手动触发。」
#   为什么落在「任务」页：数据更新本来就是**任务**。此前它散在两处 ——
#     (a) config/tasks.yaml 的 30 条计划任务（取数/因子/巡检混在一起，看不出"每天要更新哪些数据"）；
#     (b)「数据湖概览」逐行的「补下载」按钮（按数据集，但那一页的主语是"覆盖热力"）。
#   这里补上一段**按分类的每日数据更新清单**，每一项都能手动触发。
#   ★三份真源，同样零硬编码（铁律 1/2）：
#     · 分类（哪一层有哪几个数据集）= 矩阵 `layers` + 每行 `layer`（归根到底 = data_coverage.yaml::layers/display）
#     · 手动触发通道 = data_coverage.yaml::refill（与逐行「补下载」**同一份配置**，本段不新增任何脚本名）
#     · 新鲜度（滞后/缺口）= 矩阵里每个数据集自己的 status / watermark / lag_days（快照）
#   ⇒ 加数据集 / 改分类 / 换通道 / 加 unavailable 说明，**都只改配置**，本函数与页面都不用动。
#   ★只读、绝不抛：读不到矩阵就返回 error 文案（页面少一段），绝不让「任务」页 500。
# ══════════════════════════════════════════════════════════════════
def _daily_update_console() -> dict:
    """「任务」页「每日更新数据」分段（按分类分组 + 每项能否手动触发）。只读、绝不抛。

    rows 的 `refill` 与「数据湖概览」逐行按钮**同一口径**（同一个 `refill_info()`），
    所以"能不能补 / 走哪条通道 / 为什么不能补"不会出现两套说法。
    """
    out: dict = {"ok": False, "title": "每日更新数据（按分类）", "subtitle": "",
                 "groups": [], "summary": {}, "meta": {}, "note": "", "error": None}
    try:
        _got = _lake_matrix()
        data, lmeta = _got["data"], _got["meta"]
        _rfm = _refill_map()
        out["meta"] = {
            "matrix": {"path": str(lmeta.get("path") or ""), "mtime": lmeta.get("mtime"),
                       "age_hours": lmeta.get("age_hours"), "stale": bool(lmeta.get("stale")),
                       "error": lmeta.get("error")},
            "refill": {"path": str((_rfm.get("meta") or {}).get("path") or ""),
                       "count": int((_rfm.get("meta") or {}).get("count") or 0),
                       "error": (_rfm.get("meta") or {}).get("error")},
            "channels_source": "config/data_coverage.yaml::refill",
            "layers_source": "config/data_coverage.yaml::layers",
        }
        if not data:
            out["error"] = str(lmeta.get("error")
                               or "数据湖矩阵不可用（先跑 python data/build_lake_matrix.py）")
            return out

        def _mk(r: dict) -> dict:
            k = str(r.get("key") or "")
            return {"key": k, "cn": str(r.get("cn") or k), "status": str(r.get("status") or ""),
                    "semantics": str(r.get("semantics") or ""),
                    "granularity": str(r.get("granularity") or ""),
                    "watermark": r.get("watermark"), "lag_days": r.get("lag_days"),
                    "rows_count": r.get("rows"), "db_bytes": r.get("db_bytes"),
                    "refill": refill_info(k)}

        def _new_group(lid: str, label: str, note: str) -> dict:
            return {"id": lid, "label": label, "note": note, "rows": [], "keys": [],
                    "n": 0, "n_lag": 0, "n_gap": 0, "n_available": 0}

        def _fill(g: dict, rs: list) -> dict:
            for r in rs:
                row = _mk(r)
                g["rows"].append(row)
                if row["refill"].get("available"):
                    g["keys"].append(row["key"])
                    g["n_available"] += 1
                if row["status"] in ("lag", "stale"):
                    g["n_lag"] += 1
                if row["status"] in ("stale", "missing", "empty"):
                    g["n_gap"] += 1
            g["n"] = len(g["rows"])            # 每调用一次都按累计行数重算（孤儿组会多次调用）
            return g

        by_layer: dict = {}
        for r in (data.get("rows") or []):
            if isinstance(r, dict):
                by_layer.setdefault(str(r.get("layer") or ""), []).append(r)
        groups, seen = [], set()
        for L in (data.get("layers") or []):
            if not isinstance(L, dict):
                continue
            lid = str(L.get("id") or "")
            if not lid:
                continue
            seen.add(lid)
            groups.append(_fill(_new_group(lid, str(L.get("label") or lid),
                                           str(L.get("note") or "")), by_layer.get(lid, [])))
        # 矩阵里出现了 layers 没覆盖的层（= 配置漂移）⇒ 单列一组，别让数据集从清单里凭空消失
        _orphan = sorted([k for k in by_layer if k and k not in seen])
        if _orphan:
            og = _new_group("_other", "未分类（layers 未覆盖）",
                            "config/data_coverage.yaml::layers 里没有这一层 —— 请登记该层")
            for lid in _orphan:
                _fill(og, by_layer[lid])
            groups.append(og)

        out["groups"] = groups
        _n = sum(g["n"] for g in groups)
        _na = sum(g["n_available"] for g in groups)
        _nl = sum(g["n_lag"] for g in groups)
        _ng = sum(g["n_gap"] for g in groups)
        out["summary"] = {"n": _n, "n_available": _na, "n_lag": _nl, "n_gap": _ng,
                          "n_groups": len(groups)}
        out["subtitle"] = ("%d 个数据集 · %d 个可手动触发 · %d 个滞后 · %d 个缺口"
                           " —— 新鲜度取数据湖矩阵快照 %s"
                           % (_n, _na, _nl, _ng, str(lmeta.get("mtime") or "—")))
        out["note"] = ("通道来自 config/data_coverage.yaml::refill，与「数据湖概览」逐行的「补下载」"
                       "是同一份配置、同一套台账（refill:<key>）与单飞锁；分类来自该文件的 layers。"
                       "★触发是后台异步：跑完请回本页刷新（想看到水位/热力变化还需重跑 "
                       "python data/build_lake_matrix.py）。")
        out["ok"] = True
    except Exception as e:                                     # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-08-14 盘中实时行情（用户需求：数据实时更新）
#   主源：腾讯批量实时行情（本地股票池 → 约 28 请求 / 6 并发，实测 ~1.5s）
#   备源：新浪全市场分页快照（100 只/页，无需本地股票池；并行过高会被限流，故 4 并发）
#   ★2026-09-12 去 akshare 硬依赖：打包 spec 显式 excludes akshare，旧实现
#     `import akshare` 必然抛 "No module named 'akshare'" → 面板恒不可用。
#     改为标准库 HTTP 直连（零第三方依赖）；akshare 不再是运行前提。
#   60s 缓存（盘中频繁请求不重复拉；非交易时段自动降级返回最近快照）
# ══════════════════════════════════════════════════════════════════
_rt_cache = {"ts": 0.0, "data": None, "err": None}

_HTTP_HEADERS = [("User-Agent", "Mozilla/5.0"),
                 ("Referer", "https://finance.sina.com.cn/")]

# 腾讯批量行情（主源）：q= 后拼 sh600519,sz000001,bj920000，约 200 只/请求
_TX_QUOTE_URL = "https://qt.gtimg.cn/q="
_TX_CHUNK = 200
_TX_WORKERS = 6

# 新浪分页快照（备源）：100 只/页（num 传 >=100 实测仍只回 100 条）
_SINA_SPOT_URL = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                  "Market_Center.getHQNodeData?page={page}&num=100&sort=symbol&asc=1"
                  "&node=hs_a&symbol=&_s_r_a=page")
_SINA_COUNT_URL = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                   "Market_Center.getHQNodeStockCount?node=hs_a")
_SINA_PAGE_SIZE = 100
_SINA_MAX_PAGES = 200      # 计数异常时的上限保护
_SINA_WORKERS = 3          # 新浪对并发极敏感：实测 8 并发必触发 HTTP 456 限流，3 并发接近 akshare 顺序版速率
_SINA_STAGGER = 0.12       # 每个分页请求前的拖延（防突发）


def _http_opener():
    """无代理 Opener：企业代理会劫持行情接口。
    用 ProxyHandler({}) 而非改 os.environ → 线程安全，不污染进程内其它请求。"""
    import urllib.request as _ur
    _op = _ur.build_opener(_ur.ProxyHandler({}))
    _op.addheaders = list(_HTTP_HEADERS)
    return _op


def _cache_dirs() -> list:
    """缓存目录（与 data/cache.py 同优先级）：
    LWQUANT_CACHE_DIR 环境变量 > params.yaml data.cache_dir > 仓库内 data/cache。"""
    _dirs = []
    _env = os.environ.get("LWQUANT_CACHE_DIR")
    if _env:
        _dirs.append(Path(_env))
    try:
        import yaml as _yaml
        _cfg = _yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        _cd = (_cfg.get("data") or {}).get("cache_dir")
        if _cd:
            _p = Path(str(_cd))
            _dirs.append(_p if _p.is_absolute() else BASE / _p)
    except Exception:
        pass                                   # 无 params.yaml / 无 pyyaml 均回退默认目录
    _dirs.append(BASE / "data" / "cache")
    return _dirs


def _universe_codes() -> list:
    """本地股票池（腾讯源需要代码清单）。
    优先 stock_basic.db（每日管道落地的全市场基础表），回退 bars.db/bar_meta；
    只拿到演示池（<1000 只）时返回空 → 改走新浪全市场分页。"""
    _queries = (("stock_basic.db", "select code from stock_basic where coalesce(status, '1') = '1'"),
                ("bars.db", "select distinct code from bar_meta"))
    for _dir in _cache_dirs():
        for _name, _sql in _queries:
            _db = _dir / _name
            if not _db.exists():
                continue
            _codes = []
            try:
                # ★2026-10-04 G-a：生产库（stock_basic.db / bars.db=WAL）→ _connect_ro
                _con = _connect_ro(_db, timeout=5)
                try:
                    _codes = [str(_r[0]) for _r in _con.execute(_sql)]
                finally:
                    _con.close()
            except Exception:
                _codes = []
            if len(_codes) >= 1000:
                return _codes
    return []


def _to_tx_symbol(code: str) -> str:
    """600519.SH  sh600519；920000  bj920000；裸 6 位按号段路由。"""
    _c = str(code or "").strip().upper()
    _num, _, _ex = _c.partition(".")
    if len(_num) == 6 and _ex in ("SH", "SZ", "BJ"):
        return _ex.lower() + _num
    _digits = "".join(_ch for _ch in _num if _ch.isdigit())[:6]
    if len(_digits) != 6:
        return ""
    if _digits.startswith(("4", "8", "92")):
        return "bj" + _digits
    return ("sh" if _digits[:1] in ("5", "6", "9") else "sz") + _digits


def _tencent_rows(codes: list, timeout: int = 10, workers: int = _TX_WORKERS,
                  min_rows: int = None) -> list:
    """腾讯批量实时行情  统一行结构。分块并发；覆盖率不足抛错让上层切备源。

    ★2026-09-16 `min_rows`：原门槛 `max(100, 90%*n)` 是为**全市场**快照设计的，
      小清单（如"仅持仓 5 只"）永远达不到 → 必然抛错。需要按清单取价时传 min_rows=1。
    """
    from concurrent.futures import ThreadPoolExecutor as _TPE
    _op = _http_opener()
    _syms = [_to_tx_symbol(_c) for _c in codes]
    _syms = [_s for _s in _syms if _s]
    _chunks = [_syms[_i:_i + _TX_CHUNK] for _i in range(0, len(_syms), _TX_CHUNK)]

    def _fetch(_chunk):
        try:
            with _op.open(_TX_QUOTE_URL + ",".join(_chunk), timeout=timeout) as _r:
                return _r.read().decode("gbk", "ignore")
        except Exception:
            return ""                              # 单块失败不拖垮整批；覆盖率检查兜底

    _rows = []
    with _TPE(max_workers=workers) as _ex:
        for _txt in _ex.map(_fetch, _chunks):
            for _line in _txt.strip().split(";"):
                if "=" not in _line or '"' not in _line:
                    continue
                _key = _line.split("=", 1)[0].split("_")[-1].strip()   # sh600519
                _vals = _line.split('"')[1].split("~")
                if len(_vals) < 38 or not _vals[1]:
                    continue
                try:
                    _price = float(_vals[3] or 0)
                    _pct = float(_vals[32] or 0)
                    _amt = float(_vals[37] or 0) * 1e4     # 腾讯成交额单位=万元 → 元
                except ValueError:
                    continue
                _rows.append({"code": _vals[2], "symbol": _key, "name": _vals[1],
                              "trade": _price, "changepercent": _pct,
                              "amount": _amt,
                              # 腾讯逐股时间戳（16:15 之类）不是市场快照时点，留空由前端只显示服务器时间
                              "ticktime": ""})
    if len(_rows) < (min_rows if min_rows is not None else max(100, int(len(_syms) * 0.9))):
        raise RuntimeError(f"腾讯快照覆盖不足（{len(_rows)}/{len(_syms)}）")
    return _rows


def _sina_spot_rows(timeout: int = 12, workers: int = _SINA_WORKERS) -> list:
    """新浪全市场实时快照原始行（约 5561 只）。
    分页并发（3 并发 + 每请求 stagger，贴近 akshare 顺序版速率，避免 HTTP 456 限流）；
    少量失败页降并发重试一轮；错误信息带出首个失败原因（区分限流 / 无数据）。"""
    import json as _j
    import time as _t
    from concurrent.futures import ThreadPoolExecutor as _TPE
    _op = _http_opener()
    _errs = []

    def _one(p: int):
        _t.sleep(_SINA_STAGGER)
        with _op.open(_SINA_SPOT_URL.format(page=p), timeout=timeout) as _r:
            return _j.loads(_r.read().decode("gbk", "ignore") or "[]")

    def _safe(p: int):
        try:
            _arr = _one(p)
            return _arr if isinstance(_arr, list) else []
        except Exception as _e:
            if len(_errs) < 5:
                _errs.append(f"p{p} {str(_e)[:40]}")
            return None                            # 失败页标记，稍后重试

    try:
        with _op.open(_SINA_COUNT_URL, timeout=timeout) as _r:
            _total = int(str(_j.loads(_r.read().decode("gbk", "ignore"))).strip('"'))
    except Exception:
        _total = 6000                              # 计数失败按上限拉，尾页空数组无害
    _pages = max(1, min(_SINA_MAX_PAGES, (_total + _SINA_PAGE_SIZE - 1) // _SINA_PAGE_SIZE))

    def _sweep(_plist, _mw):
        _out = {}
        with _TPE(max_workers=_mw) as _ex:
            for _p, _r in zip(_plist, _ex.map(_safe, _plist)):
                _out[_p] = _r
        return _out

    _res = _sweep(list(range(1, _pages + 1)), workers)
    _bad = [_p for _p, _v in _res.items() if _v is None]
    if _bad and len(_bad) <= max(1, int(_pages * 0.3)):   # 少量抖动：降为串行重试一轮
        _t.sleep(1.0)
        _res.update(_sweep(_bad, 1))

    _rows, _seen = [], set()
    for _p in sorted(_res):
        for _r in (_res[_p] or []):
            if not isinstance(_r, dict):
                continue
            _k = str(_r.get("symbol") or _r.get("code") or "")
            if _k and _k not in _seen:
                _seen.add(_k)
                _rows.append(_r)
    if len(_rows) < 1000:
        _why = ("；首个失败：" + _errs[0]) if _errs else ""
        raise RuntimeError(f"新浪快照样本过少（{len(_rows)} 只 / 期望约 {_total} 只{_why}）")
    return _rows


# ══════════════════════════════════════════════════════════════════
# ★2026-09-16 指定代码的盘中快照（持仓现价专用）
# 为什么不复用 live_realtime：它拉**全市场**快照（需本地股票池 / 新浪全市场分页），
#   仅为 5 只持仓定价代价过大且依赖池文件；这里按 code 清单直接批量取（腾讯一次 60 只，~0.3s）。
# 源：腾讯批量（主）→ 新浪 hq.sinajs.cn（备，需 Referer）；60s 缓存 + 上次成功快照兜底。
# 用途：持仓页「现价」不再用日线收盘（盘后/日链未跑时可能滞后一天），改用盘中快照。
# ══════════════════════════════════════════════════════════════════
_spot_cache = {"ts": 0.0, "data": {}, "src": "", "err": None, "want": set()}


def _sina_quote_codes(codes: list, timeout: int = 8) -> dict:
    """新浪按代码取快照（备用源）：hq.sinajs.cn → {code6: {...}}（需 Referer，否则 403）"""
    import urllib.request as _ur
    _syms = [_to_tx_symbol(_c) for _c in codes]
    _syms = [_s for _s in _syms if _s]
    if not _syms:
        return {}
    _out = {}
    for _i in range(0, len(_syms), 60):
        _chunk = _syms[_i:_i + 60]
        _req = _ur.Request("https://hq.sinajs.cn/list=" + ",".join(_chunk),
                           headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"})
        try:
            with _ur.urlopen(_req, timeout=timeout) as _r:
                _txt = _r.read().decode("gbk", "ignore")
        except Exception:
            continue
        for _line in _txt.split(";"):
            if "=" not in _line or '"' not in _line:
                continue
            _sym = _line.split("=", 1)[0].strip().split("_")[-1]        # sh600519
            _v = _line.split('"')[1].split(",")
            if len(_v) < 32 or not _v[0]:
                continue
            try:
                _px = float(_v[3] or 0)
                _pc = float(_v[2] or 0)
            except ValueError:
                continue
            if _px <= 0:
                continue
            _code6 = _sym[2:]
            # ★2026-10-08 R42：这两处原走**裸 `round()`**（银行家舍入），而展示端是浏览器 `Math.round`
            #   ⇒ 新浪源被服务时，**服务端与页面又会差 1**（正是 R1 在 2026-10-06 修掉的那条病，
            #   但**只修了腾讯/新浪共用的另一条路径**，漏了本函数）⇒ 统一改走 `_js_round`。
            #   ★发现方式：R42 新增的 `validation/test_js_round_consistency.py` C2 断言（跑一次就报红）。
            _out[_code6] = {"price": _js_round(_px, 3),
                            "pct": _js_round((_px / _pc - 1) * 100, 2) if _pc else None,
                            "time": f"{_v[30]} {_v[31]}".strip(), "src": "sina"}
    return _out


def _spot_quotes(codes: list) -> dict:
    """按代码清单取盘中快照（60s 缓存）→ {6位代码: {price, pct, time, src}}。

    腾讯主源 → 新浪备源；单个代码缺失不影响其余；两次都失败时返回上次成功快照（调用方按 daily 兜底）。
    """
    import time as _t
    _want = []
    for _c in codes or []:
        _k = str(_c or "").strip().split(".")[0]
        if _k and _k not in _want:
            _want.append(_k)
    if not _want:
        return {}
    global _spot_cache
    _now = _t.time()
    _cached = _spot_cache.get("data") or {}
    _want_prev = _spot_cache.get("want") or set()
    if _cached and _now - float(_spot_cache.get("ts") or 0) < 60:
        # ★2026-11-29：命中判据改为「本次要的代码 ⊆ 上次**请求过**的代码」。
        #   原判据是「本次要的代码全部**拿到了报价**」⇒ 只要有一只停牌/退市/源端缺行，
        #   每次都判未命中、重新打腾讯+新浪（实测 live_holdings 一次响应里
        #   `_spot_quotes` 被调 2 次、2 次都真拉网络 = 0.42s）。缺报价的代码本来就走
        #   日线收盘兜底（调用方逻辑不变），不该让它把整个 60s 缓存废掉。
        _want_prev = _spot_cache.get("want") or set()
        if set(_want) <= _want_prev or all(_k in _cached for _k in _want):
            return {_k: _cached[_k] for _k in _want if _k in _cached}
    out, _srcs, _errs = {}, set(), []
    try:
        for _r in _tencent_rows(_want, timeout=6, workers=4, min_rows=1):
            _k = str(_r.get("code") or "")
            _p = float(_r.get("trade") or 0)
            if _k and _p > 0:
                # ★2026-10-08 R42：`price` 原走**裸 `round()`**（银行家舍入）⇒ 与页面 `Math.round` **会差 1**；
                #   同 R42 已修的新浪解析器（`_sina_spot_rows`）。改走 `_js_round`。
                #   ★`pct` 这里直接用上游 `changepercent` 原值（不经我方舍入）⇒ 无此问题，保持不动。
                out[_k] = {"price": _js_round(_p, 3), "pct": _r.get("changepercent"),
                           "time": "", "src": "tencent"}
                _srcs.add("tencent")
    except Exception as _e:
        _errs.append("腾讯 " + str(_e)[:60])
    _miss = [_k for _k in _want if _k not in out]
    if _miss:
        try:
            _s = _sina_quote_codes(_miss)
            if _s:
                out.update(_s)
                _srcs.add("sina")
        except Exception as _e:
            _errs.append("新浪 " + str(_e)[:60])
    if out:
        _merged = dict(_cached)
        _merged.update(out)                       # 合并进缓存（保留此前成功的代码）
        _spot_cache.update({"ts": _now, "data": _merged, "src": "+".join(sorted(_srcs)),
                            "want": set(_want) | set(_want_prev),
                            "err": "；".join(_errs) or None})
        return {_k: _merged[_k] for _k in _want if _k in _merged}
    # 全失败：给上次成功快照（可能为空）
    return {_k: _cached[_k] for _k in _want if _k in _cached}


def _realtime_rows() -> tuple:
    """取实时快照行 + 来源标识。腾讯（有本地股票池时）优先，失败切新浪。"""
    _errs = []
    _codes = _universe_codes()
    if _codes:
        try:
            return _tencent_rows(_codes), "tencent_realtime"
        except Exception as _e:
            _errs.append("腾讯 " + str(_e)[:60])
    try:
        return _sina_spot_rows(), "sina_realtime"
    except Exception as _e:
        _errs.append("新浪 " + str(_e)[:60])
    raise RuntimeError("；".join(_errs) or "无可用实时行情源")


def _market_open_now() -> bool:
    """A 股交易时段（UTC+8，周一至周五 09:15-11:35 / 12:55-15:05）。
    节假日不另判 → 快照本身来自最近交易日，前端另有数据日提示。"""
    from datetime import timedelta as _td, timezone as _tz
    _n = datetime.now(_tz(_td(hours=8)))
    if _n.weekday() >= 5:
        return False
    _hm = _n.hour * 100 + _n.minute
    return (915 <= _hm <= 1135) or (1255 <= _hm <= 1505)


def _rt_metrics(rows: list) -> dict:
    """统一行结构 → 面板指标（涨跌家数/涨停/成交额/分布/领涨领跌 + 持仓实时价映射）。"""
    import statistics as _st
    from collections import Counter as _Counter
    _up = _down = _flat = _lu = _ld = 0
    _amt = 0.0
    _pcts, _quotes, _ticks, _rank = [], {}, _Counter(), []
    for _r in rows:
        try:
            _code = str(_r.get("code") or "").strip()
            _sym = str(_r.get("symbol") or "").strip().lower()
            _pct = float(_r.get("changepercent"))
            _price = float(_r.get("trade"))
        except (TypeError, ValueError):
            continue
        _name = str(_r.get("name") or _code)
        if _pct > 0:
            _up += 1
        elif _pct < 0:
            _down += 1
        else:
            _flat += 1
        if _pct >= 9.8:                            # 涨停近似：10%/20%/30% 板都 >=9.8（ST 5% 板不计）
            _lu += 1
        if _pct <= -9.8:
            _ld += 1
        _pcts.append(_pct)
        try:
            _amt += float(_r.get("amount") or 0)
        except (TypeError, ValueError):
            pass
        _tt = str(_r.get("ticktime") or "").strip()
        if _tt:
            _ticks[_tt] += 1
        _rank.append((_pct, _code, _name))
        # 实时价映射：sh600519 → 600519.SH（持仓页按 code 取价；停牌/0 价跳过）
        if _code and _sym[:2] in ("sh", "sz", "bj") and _price > 0:
            _quotes[_code + "." + _sym[:2].upper()] = {"price": _js_round(_price, 3),
                                                       "pct": _js_round(_pct, 2)}
    if not _pcts:
        raise RuntimeError("实时快照无有效涨跌幅字段")
    _rank.sort(key=lambda _x: _x[0], reverse=True)
    _fmt = lambda _x: {"code": _x[1], "name": _x[2], "pct": _js_round(_x[0], 2)}
    return {
        "n_stocks": len(_pcts),
        "up": _up, "down": _down, "flat": _flat,
        "limit_up": _lu, "limit_down": _ld,
        "median_chg": _js_round(float(_st.median(_pcts)), 2),
        "total_amount_yi": _js_round(_amt / 1e8, 0) if _amt else 0,
        "gainers": [_fmt(_x) for _x in _rank[:5]],
        "losers": [_fmt(_x) for _x in _rank[-5:][::-1]],
        "snap_time": _ticks.most_common(1)[0][0] if _ticks else "",
        "quotes": _quotes,
    }


def live_realtime() -> dict:
    """盘中实时行情快照：涨跌家数/涨停数/成交额/涨跌幅分布/领涨领跌 + 持仓实时价映射。
    数据源：腾讯批量（主）/ 新浪全市场分页（备），标准库直连，60s 缓存；不再要求 akshare。
    非交易时段（周末/盘前/盘后）返回最近一次快照 + market_open=False。"""
    global _rt_cache
    import time as _t
    _now = _t.time()
    if _rt_cache["data"] is not None and _now - _rt_cache["ts"] < 60:
        return _rt_cache["data"]                    # 60s 缓存命中
    out = {"ok": True, "market_open": _market_open_now(),
           "ts": datetime.now().strftime("%H:%M:%S")}
    try:
        _rows, _src = _realtime_rows()
        out["source"] = _src
        out.update(_rt_metrics(_rows))
        _rt_cache.update({"ts": _now, "data": out, "err": None})
    except Exception as _e:
        _rt_cache["err"] = str(_e)[:120]
        if _rt_cache["data"] is not None:           # 拉取失败：返回最近快照并标注陈旧
            out = dict(_rt_cache["data"])
            out["stale"] = True
            out["stale_ts"] = datetime.now().strftime("%H:%M:%S")
        else:
            out = {"ok": False, "market_open": False,
                   "ts": datetime.now().strftime("%H:%M:%S"),
                   "error": "实时行情源不可用：" + str(_e)[:100]}
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-08-14 API 接口状态探测（用户需求："再做一个API接口状态的信息块"）
# 并发 HTTP 自探测全部 /api 端点：每个端点 200/耗时/错误 → 门户"API 接口状态"块
# 60s 缓存（与 realtime 同级）；失败端点保留上次状态 + 标注
# ══════════════════════════════════════════════════════════════════
_ep_cache = {"ts": 0.0, "data": None, "err": None}

# ★R447：endpoints 磁盘快照 —— 冷启动不再等 20+ s（重启后先用上次的值，后台再刷新）。
_EP_CACHE_FILE = BASE / "data" / "cache" / "live_endpoints.cache.json"
_EP_DISK_MAX_AGE = 86400.0     # 24h：超过就视为无效，避免展示一天前的数据


def _ep_cache_load() -> None:
    """进程启动时恢复上次快照（只恢复、不校验内容）。"""
    try:
        if not _EP_CACHE_FILE.exists():
            return
        import json as _json
        d = _json.loads(_EP_CACHE_FILE.read_text(encoding="utf-8"))
        ts = float(d.get("ts") or 0.0)
        if (time.time() - ts) > _EP_DISK_MAX_AGE or not isinstance(d.get("data"), dict):
            return
        _ep_cache.update({"ts": ts, "data": d["data"], "err": None})
    except Exception:
        pass


def _ep_cache_save() -> None:
    """成功计算后落盘（失败静默，不影响接口）。"""
    try:
        import json as _json
        _EP_CACHE_FILE.write_text(
            _json.dumps({"ts": _ep_cache["ts"], "data": _ep_cache["data"]}, ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass


_ep_cache_load()
# 全部探测端点（只读；排除 export_data 内部子进程导出、stock_check 个股重查询——非稳态端点）
#   数据未产出的端点（pitch_v2/tech_pitch/daily_report）会返回 404+JSON 原因 → 计入 pending_count（待生成），不算离线
# ★2026-09-24：补全 deck_server 里已有、前端直接消费、但本清单漏掉的 9 条「只读」live 路由
#   （原缺 13 条，缺的端点挂掉时门户仍显示"全部正常"= 监控盲区）：backtest_archive（回测档案页）、
#   backtest_strategies（回测策略菜单）、execution / execution_positions / execution_orders /
#   execution_alerts / execution_enums（执行层 5 条数据通道）、turnlow_top（Pitch 页摆件）、
#   wufu_rotation（门户五福摆件）。实测均 11–110ms 级只读返回。
#   仍排除的 4 条（会污染探测结果或拖垮状态块，非遗漏）：
#     backtest_run   —— 会真跑一次回测（重活 + 写产出，探测等于触发业务副作用）
#     chain_refresh  —— 清决策链缓存并强制重算（有副作用，非幂等只读）
#     ranks          —— 重活（实测 15.9s），并发探测会把"慢"误报成"故障"，且拖长 ok_count 刷新
#     endpoints      —— 自递归（本端点探测自身 → 每 120s 自我触发一轮全量探测）
_ENDPOINTS = [
    "/api/live/portal_dash", "/api/live/chain", "/api/live/pools",
    "/api/live/timing_dash", "/api/live/factor_dash", "/api/live/brief",
    "/api/live/factors", "/api/live/opp", "/api/live/tech",
    "/api/live/holdings", "/api/live/alerts", "/api/live/funnel",
    "/api/live/actions", "/api/live/calendar", "/api/live/validation",
    "/api/live/review", "/api/live/strong_hits", "/api/live/watch",
    "/api/live/forward", "/api/live/audit", "/api/live/pool",
    "/api/live/enums", "/api/live/data_assets", "/api/live/factor_ranking",
    "/api/live/db_view", "/api/live/factor_ui_pack",
    "/api/live/rotation_calendar", "/api/live/auction", "/api/live/realtime",
    "/api/live/factor_perf", "/api/live/turnlow_top", "/api/live/wufu_rotation",
    "/api/live/execution", "/api/live/execution_positions", "/api/live/execution_orders",
    "/api/live/execution_alerts", "/api/live/execution_enums",
    "/api/live/backtest_archive", "/api/live/backtest_strategies",
    "/api/live/avg_price",   # ★2026-09-29 平均股价（大盘页）；★2026-09-30 全A 主口径＝同花顺 830000（本地库只读，毫秒级）
    "/api/live/avg_price_changes",  # ★2026-10-06 A股+各行业板块「区间涨跌幅」矩阵（大盘页月度增幅下方；只读聚合，~0.6s）
    "/api/pitch_v2", "/api/tech_pitch",
    "/api/portfolio", "/api/daily_report", "/api/system_live",
    "/api/decisions",
]


def _probe_one(path: str, port: int = None) -> dict:
    """单端点自探测。
    ★2026-09-12：404 也读响应体里的中文原因——
    路由在、数据未生成（如 pitch_v2/tech_pitch/daily_report）时返回 404，
    不该显示成 “HTTP Error 404: Not Found”，也不该和真正的接口故障混为一谈（标 pending）。
    ★2026-09-24：port 默认改为按本进程 `--port` 解析（deck_server.py 支持 --port，见其 main）。
    原写死 8787 → 非默认端口启动时自探测要么全红，要么报的是 :8787 上另一个实例的状态。"""
    if port is None:
        try:
            port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8787
        except Exception:
            port = 8787
    import json as _j
    import urllib.error as _ue
    import urllib.request as _ur
    import time as _t
    _st = _t.time()
    try:
        with _ur.urlopen(f"http://127.0.0.1:{port}{path}", timeout=25) as _r:
            _ms = int((_t.time() - _st) * 1000)
            return {"path": path, "status": _r.status, "ms": _ms, "ok": _r.status == 200}
    except _ue.HTTPError as _e:
        _ms = int((_t.time() - _st) * 1000)
        _detail = ""
        try:
            _body = _j.loads(_e.read().decode("utf-8", "ignore") or "{}")
            _detail = str(_body.get("error") or _body.get("hint") or "")[:80]
        except Exception:
            pass
        # 404 + 具体原因（不是未知路由）= 路由在、数据未产出 → 待生成；否则算真故障
        _pending = bool(_detail) and not _detail.startswith("未知路由")
        return {"path": path, "status": _e.code, "ms": _ms, "ok": False,
                "pending": _pending,
                "error": _detail or f"HTTP {_e.code} {_e.reason}"}
    except Exception as _e:
        _ms = int((_t.time() - _st) * 1000)
        return {"path": path, "status": 0, "ms": _ms, "ok": False,
                "error": str(_e)[:80]}


def _live_endpoints_compute() -> dict:
    """全部 API 端点状态：先 warm 重端点缓存（避免冷缓存并发挤压误报超时）→
    并发探测 + 120s 缓存。ok_count / total / 每端点 status+ms。
    失败端点保留上次成功状态（stale 标记），避免偶发网络抖动全屏红。"""
    global _ep_cache
    import time as _t
    now = _t.time()
    if _ep_cache["data"] is not None and now - _ep_cache["ts"] < 300:  # ★R402：120→300（冷探测 38 s，太频繁不可接受）
        return _ep_cache["data"]
    # ★2026-08-14 先 warm 重端点（portal_dash/chain/calendar/realtime/alerts 冷缓存重算 3-15s，
    #   若直接并发探测会把"冷启动慢"误报为"接口故障"）
    for _w in (live_portal_dash, live_chain, live_alerts, live_calendar):
        try:
            _w()
        except Exception:
            pass
    try:
        live_realtime()   # 实时快照拉取（腾讯/新浪；60s 缓存命中后 <1ms）
    except Exception:
        pass
    out = {"ok": True, "ts": datetime.now().strftime("%H:%M:%S"),
           "total": len(_ENDPOINTS), "endpoints": []}
    try:
        from concurrent.futures import ThreadPoolExecutor as _TPE
        with _TPE(max_workers=8) as _ex:
            _results = list(_ex.map(_probe_one, _ENDPOINTS))
        _ok = [r for r in _results if r.get("ok")]
        # 失败端点 → 保留上次状态（若曾有）
        _prev = {e["path"]: e for e in (_ep_cache["data"] or {}).get("endpoints", [])}
        for _r in _results:
            if not _r.get("ok") and _r["path"] in _prev:
                _r["stale"] = True
                _r["last_ok"] = _prev[_r["path"]].get("ms")
        _pend = [_r for _r in _results if _r.get("pending")]
        out["ok_count"] = len(_ok)
        out["pending_count"] = len(_pend)
        out["pending"] = _pend
        out["fail"] = [_r for _r in _results if not _r.get("ok") and not _r.get("pending")]
        out["endpoints"] = _results
        _ep_cache.update({"ts": now, "data": out, "err": None})
        _ep_cache_save()
    except Exception as _e:
        _ep_cache["err"] = str(_e)[:120]
        if _ep_cache["data"] is not None:
            out = dict(_ep_cache["data"])
            out["stale"] = True
            out["stale_ts"] = datetime.now().strftime("%H:%M:%S")
        else:
            out = {"ok": False, "ts": datetime.now().strftime("%H:%M:%S"),
                   "total": len(_ENDPOINTS), "ok_count": 0, "pending_count": 0, "endpoints": [],
                   "error": str(_e)[:120]}
    return out



_EP_SWR = {"on": False}


def _ep_refresh_async() -> None:
    try:
        _live_endpoints_compute()
    except Exception:
        pass
    finally:
        _EP_SWR["on"] = False


def live_endpoints() -> dict:
    """★R403：stale-while-revalidate。

    有旧值就**先回旧值**（附 stale/age_s）并后台刷新；只有**从未算过**才同步算。
    目的：冷探测约 38 s，不能让打开门户的人干等 —— 旧值最多旧 300 s，页面上有 ts 可查。
    """
    import time as _t
    now = _t.time()
    d = _ep_cache["data"]
    if d is not None:
        if now - _ep_cache["ts"] < 300:
            return d
        if not _EP_SWR["on"]:
            _EP_SWR["on"] = True
            try:
                import threading as _th
                _th.Thread(target=_ep_refresh_async, daemon=True).start()
            except Exception:
                _EP_SWR["on"] = False
        out = dict(d)
        out["stale"] = True
        out["age_s"] = round(now - _ep_cache["ts"], 1)
        return out
    return _live_endpoints_compute()

def live_wufu_rotation() -> dict:
    """★2026-08-16 五福轮动门户摆件：9 只全球 ETF 代理池常态动量面板（常显，不依赖弱市）
    + 弱市防守建议（读 global_rotation.json 合并）。
    ★2026-09-14：外部因子池未接入时不再抛裸 Errno，返回可执行的说明。"""
    ext = ext_pool_status()
    out = {"ok": True, "date": "", "assets": [], "a_share_weak": None, "weak_vote": None,
           "defensive": None, "ext_pool": ext}
    try:
        from factors.policy.global_rotation import widget
        w = widget()
        # ★2026-09-15：新增新鲜度字段透传——前端需据此显示「滞后 N 个交易日」。
        #   原实现是白名单式 update：缓存变旧时面板只显示旧日期、不报警（用户报障点）。
        out.update({"date": w["date"], "assets": w["assets"],
                    "source": w.get("source"), "coverage": w.get("coverage"),
                    "pool_spec": w.get("pool_spec"),
                    "latest_trade_day": w.get("latest_trade_day"),
                    "lag_days": w.get("lag_days"),
                    "stale": w.get("stale")})
    except Exception as _e:
        out["ok"] = False
        # ★2026-09-14：缓存缺失时优先给「可执行」的原因（供应商路径 + 自建脚本），
        #   而不是笼统的「外部因子池未接入」。
        _msg = str(_e)[:200]
        out["reason"] = _msg if _msg else (ext["hint"] if not ext["present"] else "五福轮动缓存不可用")
    if not out.get("assets") and not out.get("reason"):
        out["reason"] = (ext["hint"] if not ext["present"]
                         else "外部因子池已接入，但缺少 wufu_etf.parquet（产出后自动出图）")
    # 弱市防守建议（global_rotation.json）
    try:
        _gr = BASE / "output" / "global_rotation.json"
        if _gr.exists():
            import json as _j
            g = _j.loads(_gr.read_text(encoding="utf-8"))
            out["a_share_weak"] = bool(g.get("a_share_weak"))
            out["weak_vote"] = g.get("weak_vote")
            out["defensive"] = g.get("global_rotation")
            out["date"] = g.get("date") or out["date"]
    except Exception:
        pass
    return out


def _level_labels(meta: dict) -> dict:
    """行业层级标签（l1/l2 的中文名）从 meta 的 JSON 里取，缺省给通用名。

    ★页面不得硬编码「申万一级/二级」——行业真源可切（同花顺行业 / 申万行业），
      标签随数据走（见 data/build_avg_price.py::load_sector_map）。
    """
    out = {"l1": "一级行业", "l2": "二级行业"}
    try:
        d = json.loads((meta or {}).get("sector_level_labels") or "{}")
        if isinstance(d, dict):
            for k in ("l1", "l2"):
                if d.get(k):
                    out[k] = str(d[k])
    except Exception:
        pass
    if not (meta or {}).get("sector_level_labels"):
        key = str((meta or {}).get("sector_source_key") or "").lower()
        if key == "ths":
            out = {"l1": "同花顺行业", "l2": "同花顺细分行业"}
        elif key == "sw":
            out = {"l1": "申万一级行业", "l2": "申万二级行业"}
    return out


def live_avg_price(sector: str = None) -> dict:
    """★2026-09-29 平均股价指数日频序列；★2026-09-30 行业板块筛选；★2026-11-28 全A 改通达信 880003。

    展示口径（★2026-11-28 业主指令：替换掉「本地自算·等权算术平均」）：
        全A（ALL）主序列 = **通达信 880003「平均股价」**（通达信金融终端内置板块指数，
        由 data/ingest_tdx_avg_price.py 从终端 `vipdoc/sh/lday/sh880003.day` 解析入库）。
        880003 ≈ 全部有价 A 股（含北交所）不复权收盘价的等权算术平均；终端只提供到 2011-10-19。
        未接入时**不再退回本地自算**（业主明确「不需要本地自己计算」）⇒ 接口返回 ok=false
        + 接入命令；同花顺 830000 通道保留为兼容。

    本地对照口径（★2026-09-29 由总股本改为流通股本，唯一实现见 data/build_avg_price.py）：
        平均价(d) = Σ_i[ close_i(d) × 流通股本_i(d) ] / Σ_i[ 流通股本_i(d) ]
                  = 全A流通市值(d) / 全A流通股本(d)      单位：元/股
      价格取 bars.db 的**不复权**收盘价（复权价会破坏市值量纲），股本取
      finance_ext.db::capital.circulating_capital（按 m_timetag as-of 前向填充）；
      同时落库总股本加权版本（series[].vt / overview.last_total）作对照。
      ★2026-11-28 起本口径只作 series[].v_local 对照 + 行业板块序列，不再参与全A展示。

    sector：板块代码。★2026-10-01 起缺省真源＝**同花顺行业**：
            `ALL`（全A）/ 同花顺行业 `881xxx.TI`（90 个）/ 同花顺细分行业 `884xxx.TI`（230 个）；
            切回申万（config::avg_price.sector_source=sw）时为 `L1-<一级行业名>` / `801xxx.SI`。
            不传或传 ALL → 全A（通达信 880003 口径）。板块序列是**本地口径**（成分取当前行业成分，
            同花顺只发布行业指数、不发布"行业平均股价"），与本地全A（v_local）同趟计算、同裁剪起点；
            ★2026-11-28 起板块序列带加权 OHLC（avg_open/high/low），页面画板块日K线
            （2016-03-31 起有 OHLC，更早扩展段画折线）。

    返回：series（全量日线，页面本地缩放/年度切换，免二次往返）+ years（年度汇总，
    供年度按钮，动态下发不硬编码）+ overview + coverage + sectors（板块清单，前端不硬编码）
    + tdx（880003 接入状态与对照统计）+ ths（830000 兼容通道）+ meta（口径/数据源/裁剪说明）。
    库不存在/880003 未接入时返回 ok=false + 可执行的 hint。
    """
    import time as _t
    _c = getattr(live_avg_price, "_cache", None)
    _sec = (sector or "ALL").strip() or "ALL"
    # 按 avg_price.db 的 mtime 失效（构建后自动刷新），10 分钟 TTL 兜底；★缓存键含板块
    try:
        _db = _cache_db("avg_price.db")
        _ver = (_db.stat().st_mtime, _sec)
    except Exception:
        _db, _ver = None, (_sec,)
    if _c and _c[0] == _ver and (_t.time() - _c[1]) < 600:
        return _c[2]

    hint = ("先运行 python data/build_avg_price.py 生成 data/cache/avg_price.db"
            "（含行业板块维度）；全A 主序列另需 python data/ingest_tdx_avg_price.py"
            "（通达信终端 880003 日线）")
    try:
        from data.build_avg_price import load_sector_pack, load_sectors
    except Exception as _e:
        out = {"ok": False, "schema_version": "1.0",
               "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "error": f"平均股价模块不可用：{str(_e)[:120]}", "hint": hint}
        live_avg_price._cache = (_ver, _t.time(), out)
        return out

    sectors = []
    try:
        sectors = load_sectors()
    except Exception:
        sectors = []

    try:
        pack = load_sector_pack(_sec)
    except Exception as _e:
        out = {"ok": False, "schema_version": "1.0",
               "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "error": f"平均股价库读取失败：{str(_e)[:120]}", "hint": hint}
        live_avg_price._cache = (_ver, _t.time(), out)
        return out

    if not pack.get("ok"):
        out = dict(pack)
        out.setdefault("schema_version", "1.0")
        out.setdefault("ts", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        out.setdefault("hint", hint)
        out["sectors"] = sectors
        live_avg_price._cache = (_ver, _t.time(), out)
        return out

    # 元信息扁平化到顶层（前端直接消费，避免多层取值）
    meta = pack.get("meta") or {}
    sec = pack.get("sector") or {}
    ths = pack.get("ths") or {}
    tdx = pack.get("tdx") or {}
    rules = pack.get("rules") or {}
    ths_on = bool(ths.get("active"))
    tdx_on = bool(tdx.get("active"))
    _is_all = (sec.get("level") or "all") == "all"
    _sec_name = (sec.get("name") or (
        f"{tdx.get('name') or 'A股平均股价'}（通达信 {tdx.get('code') or '880003'}）" if tdx_on
        else (f"A股平均股价（同花顺 830000）" if ths_on
              else f"A股平均股价（本地自算·{rules.get('label') or '流通市值加权'}）")))
    _rule = rules.get("display_rule") or meta.get("display_rule") or "float"
    if tdx_on and _is_all:
        _subtitle = f"{_sec_name} · 通达信 880003 原始收盘 · 元/股"
    elif ths_on and _is_all:
        _subtitle = f"{_sec_name} · 同花顺 830000 原始收盘 · 元/股"
    elif _is_all:
        _subtitle = f"{_sec_name} · 本地自算（{rules.get('label') or '流通市值加权'}）· 元/股"
    else:
        _subtitle = f"{_sec_name} · Σ流通市值 ÷ Σ流通股本 · 日K线"
    _formula_map = {"float": meta.get("formula"), "total": meta.get("formula_total_side"),
                    "simple": meta.get("formula_simple"), "median": meta.get("formula_median")}
    out = {
        "ok": True,
        "schema_version": "1.2",
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "unit": "元/股",
        "metric": meta.get("metric") or "流通市值加权平均价",
        "metric_local": meta.get("metric_local") or "流通市值加权平均价",
        "metric_unavailable": meta.get("metric_unavailable") or "",
        # ★880003 ≈ 等权算术平均 ⇒ 全A 视图 weight=equal（本地对照列仍是 float）
        "weight": ("equal" if tdx_on else (meta.get("weight") or "float")),
        "title": meta.get("metric") or "流通市值加权平均价",
        # ★数据来源标记：tdx=通达信 880003（全A 主口径）/ ths=同花顺 830000（兼容）/
        #   local=本库按候选规则**自算**（仅行业板块维度与对照列）
        "data_source": "tdx" if tdx_on else ("ths" if ths_on else "local"),
        # ★2026-11-28 通达信 880003 接入状态 + 与本地对照列的逐日差异
        #   {available, active, code, name, market, rows, range_start, range_end,
        #    source_file, source_mtime, parser, built_at, diff:{n,diff_abs_mean,...}}
        "tdx": tdx,
        # ★2026-09-30 同花顺 830000 兼容通道（880003 未接入时才可能 active）
        "ths": ths,
        # ★2026-09-30 本地自算的候选规则：4 条并列落库，display_rule 决定展示值
        #   {display_rule, label, labels:{float/total/simple/median 短名}, latest:{规则:末日值}, latest_date}
        "rules": rules,
        "local_rule": _rule,
        # ★板块信息：页面标题 / 下拉回显 / 口径说明都用它，前端不硬编码任何行业名
        "sector": sec.get("sector") or "ALL",
        "sector_name": _sec_name,
        "sector_level": sec.get("level") or "all",
        "sector_parent": sec.get("parent") or "",
        "sector_n_members": sec.get("n_members"),
        "sector_asof": sec.get("asof") or "",
        "sectors": sectors,                # [{sector,level,name,parent,n_members,n_dates}]
        "subtitle": _subtitle,
        "series": pack["series"],          # [{d,v,n,vt,v_local,src}]（全A：v=通达信 880003）
        "years": pack["years"],            # [{year,n,first,last,high,low,chg_pct,...}]
        # ★月度增幅矩阵（年 × 月，链式环比），供页面底部表格；结构见 build_avg_price._monthly_matrix
        "monthly": pack.get("monthly") or {},
        "overview": pack["overview"],
        "coverage": pack.get("coverage") or {},
        "meta": meta,
        # 直接给前端用的可读字段（页面顶部信息区）
        "formula": (f"通达信 {tdx.get('code') or '880003'}「{tdx.get('name') or 'A股平均股价'}」"
                    "原始收盘（元/股；≈全部有价A股不复权收盘价等权算术平均）"
                    if tdx_on else
                    (f"同花顺 830000「{ths.get('name') or 'A股平均股价'}」原始收盘（元/股）"
                     if ths_on else (_formula_map.get(_rule) or meta.get("formula")))),
        "formula_local": _formula_map.get(_rule) or meta.get("formula"),
        "tdx_note": meta.get("tdx_note") or "",
        "ths_note": meta.get("ths_note") or "",
        "rule_note": meta.get("rule_note") or "",
        "price_source": meta.get("price_source"),
        "share_source": meta.get("share_source"),
        # ★2026-10-01 行业真源（同花顺行业 / 申万行业）随数据下发：页面标题与说明零硬编码
        "sector_source": meta.get("sector_source") or "",
        "sector_source_key": meta.get("sector_source_key") or "",
        "sector_level_labels": _level_labels(meta),
        "sector_note": meta.get("sector_note") or "",
        "built_at": meta.get("built_at"),
        "ths_built_at": ths.get("built_at") or "",
        "coverage_note": meta.get("coverage_note"),
        "trim_rule": meta.get("trim_rule"),
        "trim_dropped_dates": meta.get("trim_dropped_dates"),
        "range_start": (pack["series"][0]["d"] if pack.get("series") else meta.get("range_start")),
        "range_end": (pack["series"][-1]["d"] if pack.get("series") else meta.get("range_end")),
        "n_dates": len(pack.get("series") or []),
        # ★2026-10-01 free-stockdb 扩展段：本地口径（bars.db，自 2016-03-31）**之前**的历史补齐段。
        #   两段同表同规则、按 avg_price_daily.src 区分（'local' / 'fsd'）；页面据此如实标注来源。
        #   {active, source, range_start, range_end, n_dates, built_at, prefixes, sector_rows,
        #    sector_source, note, cross_check:{规则:{n,diff_abs_mean,pct_abs_mean,...}},
        #    local_range_start, local_range_end, local_n_dates}
        "ext": pack.get("ext") or {},
        "series_range_start": (meta.get("series_range_start")
                              or (pack["series"][0]["d"] if pack.get("series") else None)),
        "series_range_end": (meta.get("series_range_end")
                            or (pack["series"][-1]["d"] if pack.get("series") else None)),
    }
    live_avg_price._cache = (_ver, _t.time(), out)
    return out


def live_avg_price_changes(custom: str = None) -> dict:
    """★2026-10-06 A股 + 各行业板块平均股价的**区间涨跌幅**横截面（页面 /market「月度增幅」下方新卡片）。

    与 `/api/live/avg_price` 的分工（两个端点，不要合并）：
      · avg_price          → 单个板块的**日频序列**（主图 + 月度增幅表；按板块切换整体联动）
      · avg_price_changes  → **全部板块 × 多个区间**的涨跌幅矩阵（新卡片；一次取全，前端排序/过滤）

    口径与 avg_price 严格同源（唯一实现见 data/build_avg_price.py::load_sector_changes）：
      涨跌幅 = (期末值 ÷ 期初值 − 1) × 100%
      期初/期末值 = 板块在**区间边界日、或边界日之前最近一个有效交易日**的平均股价
      （不复权。★「或之前」不是近似：avg_price_sector 实测 2026-10-06 有 126/321 个板块
        存在停牌式空日，按边界日硬取会对这些板块整列空值）
      板块行 = 本库流通市值加权口径；全A 行 = **页面主序列**（同花顺 830000 优先，
        未接入时本地自算）—— 保证与上方主图/月度增幅表同源同值，不出现两个「A股」数字。

    预设区间清单 = config/params.yaml::avg_price.ranges（动态下发，前端零硬编码；
    缺省见 data/build_avg_price.py::DEFAULT_CHANGE_RANGES）。
    custom='起~止'（如 '2024-01-01~2026-06-30' 或 '20240101~20260630'，任一侧可留空）
    时**追加一列**自定义区间；前端每次只带一个，重复调用即替换该列。

    返回：ok / asof / unit / cols（区间清单，含实际起止日与交易日数）/ rows（321 板块 × N 区间
    的 chg/v0/v1/sd/ed）/ stats（逐列涨跌家数与均值）/ ranges（=cols 别名）/ rule_note /
    sector_level_labels（层级中文名，前端不硬编码）/ built_at。库不存在时 ok=false + 可执行 hint。
    """
    import time as _t
    _c = getattr(live_avg_price_changes, "_cache", None)
    _cus = (custom or "").strip() or None
    try:
        _db = _cache_db("avg_price.db")
        _ver = (_db.stat().st_mtime, _cus)
    except Exception:
        _db, _ver = None, (_cus,)
    if _c and _c[0] == _ver and (_t.time() - _c[1]) < 600:
        return _c[2]

    _t0 = _t.time()
    hint = ("先运行 python data/build_avg_price.py --rebuild --sectors 生成 "
            "data/cache/avg_price.db（含行业板块维度；全量约 2 分钟）")
    try:
        from data.build_avg_price import load_sector_changes
    except Exception as _e:
        out = {"ok": False, "schema_version": "1.0",
               "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "error": f"平均股价模块不可用：{str(_e)[:120]}", "hint": hint}
        live_avg_price_changes._cache = (_ver, _t.time(), out)
        return out

    try:
        out = load_sector_changes(custom=_cus)
    except Exception as _e:
        out = {"ok": False, "schema_version": "1.0",
               "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "error": f"区间涨跌幅计算失败：{str(_e)[:160]}", "hint": hint}
        live_avg_price_changes._cache = (_ver, _t.time(), out)
        return out

    if out.get("ok"):
        out["schema_version"] = "1.0"
        out["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 层级中文名（同花顺行业 / 申万 由库内 meta 决定）—— 前端只用接口给的标签
        out["sector_level_labels"] = _level_labels(out.get("meta") or {})
        out["elapsed_ms"] = int((_t.time() - _t0) * 1000)
    live_avg_price_changes._cache = (_ver, _t.time(), out)
    return out


# ════════════════════════ 资金流向看板（★2026-09-30 新增；★2026-10-01 行业切同花顺） ════════════════════════
# 借鉴市场主流股票软件的资金流向面板 + GitHub Dr-Liu23/CapitalPulse 的「行业板块 + 个股」形态：
#   · 大盘资金流        ：全A 每日主力/特大单净额、主力净占比、成交额、涨跌家数
#   · 行业资金流        ：**同花顺行业**（881xxx，90 个）/ **同花顺细分行业**（884xxx，230 个）
#                         排行（今日/3/5/10/20 日累计 + 连续净流入天数）与单行业走势
#   · 个股资金流        ：排行（含所属同花顺行业）+ 净占比
#   · 东财板块资金流快照：行业/概念/地域 × 今日/5日/10日，**含超大/大/中/小四档 + 领涨股**
# 数据全部来自 data/build_moneyflow.py 产出的 moneyflow_board.db（页面零硬编码）。
def live_moneyflow(view: str = None, level: str = "l1", period: int = 1, sector: str = None,
                   order: str = "in", limit: int = 0, board_type: str = "industry",
                   bperiod: str = "today", days: int = 250) -> dict:
    import time as _t
    try:
        from data.build_moneyflow import (BOARD_DB, load_board, load_market, load_meta,
                                          load_sector_detail, load_sector_rank, load_sectors_list,
                                          load_stock_rank, stock_window)
    except Exception as e:                                          # pragma: no cover
        return {"ok": False, "error": f"资金流看板模块不可用：{e}"}

    view = (view or "market").strip().lower()
    try:
        period = max(1, min(int(period or 1), 60))
    except (TypeError, ValueError):
        period = 1

    if not BOARD_DB.exists():
        return {"ok": False, "error": "资金流看板库不存在",
                "hint": "先运行 python data/build_moneyflow.py"}

    meta = load_meta()
    _sw = stock_window() or {}
    base = {
        "ok": True, "view": view, "board_updated_at": meta.get("built_at"),
        "market_start": meta.get("market_start"), "market_end": meta.get("market_end"),
        "n_days": meta.get("n_days"), "n_sectors": meta.get("n_sectors"),
        # ★2026-10-01 个股明细层窗口（recent=0 → 与大盘/行业层同起点）：页面如实标注覆盖区间
        #   meta 缺键时 stock_window() 会现查兜底（老库也能显示）
        "stock_recent_days": meta.get("stock_recent_days") or _sw.get("recent"),
        "stock_start": meta.get("stock_start") or _sw.get("start"),
        "stock_end": meta.get("stock_end") or _sw.get("end"),
        "stock_days": _sw.get("days"),
        "formula": meta.get("formula"), "price_source": meta.get("price_source"),
        "amount_source": meta.get("amount_source"), "sector_source": meta.get("sector_source"),
        # ★2026-10-01 行业层级标签随数据下发（同花顺行业 / 同花顺细分行业 或 申万一级/二级）
        "sector_source_key": meta.get("sector_source_key") or "",
        "sector_level_labels": _level_labels(meta),
        "tier_note": meta.get("tier_note"),
        # ★口径边界必须随数据一起下发，页面不得自行编造
        "tier_available": {"main": True, "xlarge": True, "large": False, "mid": False, "small": False,
                           "board_four_tier": True},
    }

    try:
        if view == "sector":
            r = load_sector_rank(level=level, date=None, period=period, limit=limit)
            if not r.get("ok"):
                return {**base, **r}
            base.update(r)
            base["sectors"] = load_sectors_list(level if level in ("l1", "l2") else None)
            # 供页面做"周期切换"的区间说明
            base["level"] = level
            return base

        if view == "detail":
            if not sector:
                return {"ok": False, "error": "缺 sector 参数"}
            r = load_sector_detail(sector, days=days)
            if not r.get("ok"):
                return {**base, **r}
            base.update(r)
            base["sectors"] = load_sectors_list(None)
            return base

        if view == "stock":
            r = load_stock_rank(date=None, period=period, limit=limit or 50, order=order)
            if not r.get("ok"):
                return {**base, **r}
            base.update(r)
            return base

        if view == "board":
            r = load_board(board_type=board_type, period=bperiod, limit=0)
            if not r.get("ok"):
                return {**base, **r}
            base.update(r)
            base["periods"] = [{"id": "today", "name": "今日"},
                               {"id": "5d", "name": "5日"}, {"id": "10d", "name": "10日"}]
            base["board_types"] = [{"id": "industry", "name": "行业板块"},
                                   {"id": "concept", "name": "概念板块"},
                                   {"id": "region", "name": "地域板块"}]
            return base

        # ── 默认：大盘资金流 ──
        series = load_market()
        if not series:
            return {"ok": False, "error": "大盘资金流库为空", "hint": "先运行 python data/build_moneyflow.py"}
        base["series"] = series
        last = series[-1]
        prev = series[-2] if len(series) > 1 else last
        tot = sum((x["main"] or 0) for x in series)
        base["overview"] = {
            "start": series[0]["d"], "end": last["d"], "n_dates": len(series),
            "last_main": last["main"], "last_xl": last["xl"], "last_amt": last["amt"],
            "last_ratio": last["ratio"], "last_pct": last["pct"], "last_n": last["n"],
            "last_up": last["up"], "last_down": last["down"], "last_date": last["d"],
            "chg_main": (last["main"] or 0) - (prev["main"] or 0),
            "cum_main": tot, "cum_xl": sum((x["xl"] or 0) for x in series),
            "pos_days": sum(1 for x in series if (x["main"] or 0) > 0),
            "n_days": len(series),
            # 近 5/10/20 日累计（主流软件的常用周期）
            "sum5": sum((x["main"] or 0) for x in series[-5:]),
            "sum10": sum((x["main"] or 0) for x in series[-10:]),
            "sum20": sum((x["main"] or 0) for x in series[-20:]),
        }
        base["sectors"] = load_sectors_list(None)
        return base
    except Exception as e:                                          # pragma: no cover
        return {"ok": False, "error": f"资金流数据读取失败：{type(e).__name__} {e}"}


# ════════════════════════ ETF量化看板（★2026-10-04 新增） ════════════════════════
# 参照 GitHub `kitaki-Ciallo/etf-national-tracker`（ETF 国家队量化看板）的功能形态：
#   · 总览    ：国家队 ETF 合计份额曲线（季频·沪深全覆盖 ＋ 日频·沪市）＋ 基准指数叠加
#   · 持仓明细：份额变化（日/周/月＝沪市日频；季/年＝季度报告期）、国家队占比/份额、新进标记
#   · 详情    ：价格 + 份额双轴；十大持有人「最新期 vs 上一期」逐人对比
# 数据全部来自 `data/build_etf_nt.py` 产出的 `etf_nt.db`（页面**零硬编码**：
#   国家队关键词、基准指数清单、来源说明、口径边界都由本接口下发）。
#
# ★口径边界（页面据此如实标注，接口侧不插值、不 fillna(0)）：
#   1. 份额单位：对外统一 **亿份**（库内为份；上交所/深交所给万份、东财给亿份）。
#   2. **深市没有日频历史**（深交所只给当日快照）⇒ `daily` 序列只含**沪市国家队 ETF**；
#      深市只能用东财季频口径，故 `quarter` 序列才是**沪深全覆盖**的那条。
#   3. 「国家队」= 公募基金定期报告披露的十大持有人中点名命中关键词的机构，
#      **不是实时持仓**，报告期最长延迟约 6 个月（上游新浪对半年报另有延迟，以库内实际报告期为准）。
def _etfnt_open():
    """打开 etf_nt.db（只读；库不存在 → None）。"""
    from data.build_etf_nt import ETF_DB
    if not Path(ETF_DB).exists():
        return None
    return _connect_ro(ETF_DB, timeout=20)


def _pct_chg(cur, base):
    """份额变化% =（cur − base）/ base × 100；任一侧缺 → None（**不填 0**）。"""
    try:
        if cur is None or base is None:
            return None
        b = float(base)
        if b == 0:
            return None
        return (float(cur) - b) / b * 100.0
    except (TypeError, ValueError):
        return None


def _back(seq, k):
    """从序列尾部往回数第 k 个元素（k=1 → 上一期）；越界 → None。"""
    return seq[-1 - k] if len(seq) > k else None


def live_etf_nt(view: str = "overview", code: str = None, rng: int = 250) -> dict:
    """ETF量化看板数据包（只读；页面仅消费本接口）。

    view: `overview`（总览：KPI + 合计份额序列 + 指数叠加）
          `list`（持仓明细表：每只国家队 ETF 的份额/变化/占比/新进）
          `detail`（单只 ETF：价格+份额双轴 + 十大持有人对比）
    code: detail 视图必填（6 位 ETF 代码）
    rng : 日频序列回溯的自然日窗口上限（仅用于限制返回长度；缺省全量下发）
    """
    import time as _t
    try:
        from data.build_etf_nt import load_meta
    except Exception as e:                                       # pragma: no cover
        return {"ok": False, "error": f"ETF量化看板模块不可用：{e}"}

    con = None
    try:
        con = _etfnt_open()
    except Exception as e:                                       # noqa: BLE001
        return {"ok": False, "error": f"ETF 份额库打开失败：{type(e).__name__} {e}"}
    if con is None:
        return {"ok": False, "error": "ETF 份额库不存在",
                "hint": "先运行 python data/build_etf_nt.py --discover"}

    view = (view or "overview").strip().lower()
    try:
        con.execute("SELECT 1").fetchone()
    except Exception:                                            # pragma: no cover
        pass

    try:
        meta = load_meta()
        out = {
            "ok": True, "schema_version": "1.0", "view": view,
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "built_at": meta.get("built_at"),
            # ★来源与边界随数据下发（页面零硬编码）
            "share_sources": meta.get("share_sources") or {},
            "share_fail": meta.get("share_fail") or [],
            "szse_snapshot": meta.get("szse_snapshot") or {},
            "universe": meta.get("universe") or {},
            "nt_keywords": meta.get("nt_keywords") or [],
            "lookback_days": meta.get("lookback_days"),
            "holder_periods": meta.get("holder_periods"),
        }

        # ── 基准指数叠加（清单与名称来自库，页面不硬编码） ──
        idx = []
        for c, nm in con.execute("SELECT DISTINCT code, name FROM index_price ORDER BY code"):
            ser = [{"d": d, "c": v} for d, v in con.execute(
                "SELECT date, close FROM index_price WHERE code=? ORDER BY date", (c,))]
            if ser:
                idx.append({"code": c, "name": nm or c, "n": len(ser),
                            "start": ser[0]["d"], "end": ser[-1]["d"], "series": ser})
        out["index_overlay"] = idx

        # ── 国家队 ETF 清单 ──
        nt_rows = list(con.execute(
            "SELECT code,exchange,name,etf_type,manager,nt_holders,nt_ratio,nt_shares,"
            "latest_report FROM etf_info WHERE is_nt=1 ORDER BY code"))
        if not nt_rows:
            out["kpi"] = {"n_nt": 0}
            out["rows"] = []
            out["hint"] = ("尚无国家队 ETF 记录 —— 先跑一次全量持有人扫描："
                           "python data/build_etf_nt.py --discover")
            return out
        codes = [r[0] for r in nt_rows]
        ph = ",".join("?" * len(codes))

        # ── 合计份额：季频（沪深全覆盖）＋ 日频（沪市，深市无日频历史） ──
        # ★季频聚合**只取标准季末**（03-31/06-30/09-30/12-31）：东财 F10 对**新上市**基金
        #   会把"成立日"当作一期报告日（如 2026-07-06），该期只有 1 只 ETF 有数 ⇒ 若混进合计曲线，
        #   会出现"上期 8000 亿 → 本期 224 亿 → 下期 8000 亿"的假暴跌。非标期仍保留在**个股详情**里
        #   （那是该 ETF 自己的真实首期），只是不参与跨 ETF 合计。
        _std_q = "substr(report_date,6,5) IN ('03-31','06-30','09-30','12-31')"
        qseries = [{"d": d, "v": v, "n": n} for d, v, n in con.execute(
            f"SELECT report_date, SUM(total_share), COUNT(*) FROM etf_quarter_share "
            f"WHERE code IN ({ph}) AND total_share IS NOT NULL AND {_std_q} "
            f"GROUP BY report_date ORDER BY report_date", codes)]
        _q_nonstd = con.execute(
            f"SELECT COUNT(DISTINCT report_date) FROM etf_quarter_share "
            f"WHERE code IN ({ph}) AND total_share IS NOT NULL AND NOT ({_std_q})",
            codes).fetchone()[0]
        dseries = [{"d": d, "v": (s or 0) / 1e8, "n": n} for d, s, n in con.execute(
            f"SELECT date, SUM(shares), COUNT(*) FROM etf_daily_share "
            f"WHERE code IN ({ph}) AND exchange='SH' "
            f"GROUP BY date ORDER BY date", codes)]
        if rng and rng > 0 and len(dseries) > int(rng):
            dseries = dseries[-int(rng):]
        out["quarter_series"] = qseries      # 单位：亿份（东财 F10 期末总份额，仅标准季末）
        out["daily_series"] = dseries        # 单位：亿份（上交所日频，仅沪市）
        out["quarter_nonstd_periods"] = _q_nonstd   # 被排除的非标报告期数（首期/成立日）

        # ── KPI ──
        # ★「新进」与报告期统计抽成下面的共用函数：KPI 与明细表**必须同一口径**
        #   （原实现 KPI 数"新进持有人条数"、表里数"新进 ETF 只数"，两个数字对不上）。
        def nt_rep_stats(c, rep):
            """→ (is_new: bool|None, n_nt_holders: int, prev_report: str|None)

            is_new：本期国家队持有人中，上一报告期未出现过的 → True；
                    上一期不存在（如上市首期）→ **None（不下结论，不是 False）**。
            """
            if not rep:
                return None, 0, None
            prev = con.execute("SELECT MAX(report_date) FROM etf_holder WHERE code=? "
                               "AND report_date<?", (c, rep)).fetchone()[0]
            n_nt = con.execute("SELECT COUNT(*) FROM etf_holder WHERE code=? AND report_date=? "
                               "AND is_nt=1", (c, rep)).fetchone()[0]
            if not prev:
                return None, n_nt, None
            k = con.execute(
                "SELECT COUNT(*) FROM etf_holder h WHERE h.code=? AND h.report_date=? "
                "AND h.is_nt=1 AND NOT EXISTS (SELECT 1 FROM etf_holder q WHERE q.code=h.code "
                "AND q.holder_name=h.holder_name AND q.report_date=?)",
                (c, rep, prev)).fetchone()[0]
            return bool(k), n_nt, prev

        n_sh = sum(1 for r in nt_rows if r[1] == "SH")
        n_sz = sum(1 for r in nt_rows if r[1] == "SZ")
        nt_shares = sum((r[7] or 0) for r in nt_rows)
        ratios = [r[6] for r in nt_rows if r[6] is not None]
        # 报告期分布：标准披露期只有 06-30 / 12-31；**上市首期**等非标期由上游按上市日给出
        rep_dist = {}
        for r in nt_rows:
            if r[8]:
                rep_dist[r[8]] = rep_dist.get(r[8], 0) + 1
        std_reps = [p for p in rep_dist if p[5:] in ("06-30", "12-31")]
        n_new = sum(1 for r in nt_rows if nt_rep_stats(r[0], r[8])[0])
        out["kpi"] = {
            "n_nt": len(nt_rows), "n_sh": n_sh, "n_sz": n_sz,
            "nt_shares_yi": nt_shares / 1e8,            # 国家队合计持有份额（亿份）
            "nt_ratio_avg": (sum(ratios) / len(ratios)) if ratios else None,   # 简单平均
            "report_latest_std": max(std_reps) if std_reps else None,  # 最新**标准**披露期
            "report_mode": (max(rep_dist.items(), key=lambda kv: kv[1])[0] if rep_dist else None),
            "n_nonstd_report": sum(c for p, c in rep_dist.items()
                                   if p[5:] not in ("06-30", "12-31")),
            "report_dist": [{"period": p, "n": c} for p, c in
                            sorted(rep_dist.items(), key=lambda kv: (-kv[1], kv[0]))[:8]],
            "n_new": n_new,                             # ★新进 = **只数**（与明细表同口径）
            "quarter_start": qseries[0]["d"] if qseries else None,
            "quarter_end": qseries[-1]["d"] if qseries else None,
            "quarter_n_periods": len(qseries),
            "daily_start": dseries[0]["d"] if dseries else None,
            "daily_end": dseries[-1]["d"] if dseries else None,
            "daily_n": len(dseries),
        }
        # ★必须随数据下发的两条口径警示（页面据此如实标注，不许省略）：
        out["caveats"] = [
            "「国家队 ETF 名单」由**最新报告期**的十大持有人识别 ⇒ 用它回溯历史曲线是"
            "「**这批 ETF 的份额史**」，**不等于**「历史上国家队当时的真实持仓」"
            "（名单本身带后见之明，切勿当成历史国家队仓位证据）。",
            "深市**没有日频份额历史**（深交所只提供当日快照）⇒ 合计曲线的日频段只含沪市；"
            "跨沪深的口径只有季频（东财 F10 期末总份额）。",
            "持有人数据＝公募基金**定期报告**披露口径（半年一期），且上游对新报告期有披露延迟 ⇒ "
            "以库内实际报告期为准，不预告下一期。",
        ]

        # ── 每只 ETF 的份额与变化（list / detail 共用） ──
        def stats(c, ex):
            s = {"code": c, "exchange": ex}
            # 日频份额：沪市＝上交所日频序列（可算 日/周/月 变化）；
            #           深市＝**只有抓取当日的快照**（通常 1 行）⇒ 变化一律留空，不硬凑。
            ds = list(con.execute("SELECT date,shares FROM etf_daily_share WHERE code=? "
                                  "ORDER BY date", (c,)))
            if ds:
                s["daily_last_date"] = ds[-1][0]
                s["daily_last_yi"] = (ds[-1][1] or 0) / 1e8
                if ex == "SH":
                    for lbl, k in (("chg_d", 1), ("chg_w", 5), ("chg_m", 20)):
                        b = _back(ds, k)
                        if b and b[1]:
                            s[lbl] = _pct_chg(ds[-1][1], b[1])
            # 季频：东财 F10 规模变动（沪深全覆盖，可回溯多年）
            qs = list(con.execute("SELECT report_date,total_share FROM etf_quarter_share "
                                  "WHERE code=? ORDER BY report_date", (c,)))
            if qs:
                s["quarter_last_date"], s["quarter_last_yi"] = qs[-1][0], qs[-1][1]
                b = _back(qs, 1)
                if b and b[1] is not None:
                    s["chg_q"] = _pct_chg(qs[-1][1], b[1])
                b = _back(qs, 4)
                if b and b[1] is not None:
                    s["chg_y"] = _pct_chg(qs[-1][1], b[1])
            s["quarter_n"] = len(qs)
            # 最新份额：日频（更新）优先，缺失时回退季频期末总份额
            if s.get("daily_last_yi") is not None:
                s["shares_yi"] = s["daily_last_yi"]
                s["shares_src"] = "sse_daily" if ex == "SH" else "szse_snapshot"
            elif s.get("quarter_last_yi") is not None:
                s["shares_yi"], s["shares_src"] = s["quarter_last_yi"], "em_quarter"
            return s

        # ── list：持仓明细表 ──
        if view in ("list", "overview"):
            rows = []
            for (c, ex, nm, etype, mgr, nth, ntr, nts, rep) in nt_rows:
                s = stats(c, ex)
                hnames = []
                try:
                    hnames = json.loads(nth or "[]")
                except Exception:
                    hnames = []
                prev_rep = None
                is_new, n_nt_holders, prev_rep = nt_rep_stats(c, rep)
                rows.append({
                    "code": c, "exchange": ex, "name": nm, "etf_type": etype, "manager": mgr,
                    "shares_yi": s.get("shares_yi"), "shares_src": s.get("shares_src"),
                    "daily_last_date": s.get("daily_last_date"),
                    "chg_d": s.get("chg_d"), "chg_w": s.get("chg_w"), "chg_m": s.get("chg_m"),
                    "chg_q": s.get("chg_q"), "chg_y": s.get("chg_y"),
                    "nt_ratio": ntr, "nt_shares_yi": (nts or 0) / 1e8 if nts else None,
                    "n_nt_holders": n_nt_holders, "nt_holders": hnames,
                    "report_date": rep, "prev_report": prev_rep, "is_new": is_new,
                })
            out["rows"] = rows
            out["list_stats"] = {
                "n": len(rows),
                "n_with_daily": sum(1 for r in rows if r["chg_d"] is not None),
                "n_with_quarter": sum(1 for r in rows if r["chg_q"] is not None),
                "n_new": sum(1 for r in rows if r["is_new"]),
                "n_unknown_new": sum(1 for r in rows if r["is_new"] is None),
            }

        # ── detail：单只 ETF ──
        if view == "detail":
            if not code:
                return {"ok": False, "error": "缺 code 参数"}
            code = str(code).strip()
            info = con.execute(
                "SELECT code,exchange,name,etf_type,manager,nt_holders,nt_ratio,nt_shares,"
                "latest_report,listing_date FROM etf_info WHERE code=?", (code,)).fetchone()
            if not info:
                return {"ok": False, "error": f"库内无该 ETF：{code}",
                        "hint": "该代码未进入 ETF 清单（沪深 ETF 全量入库）"}
            (c, ex, nm, etype, mgr, nth, ntr, nts, rep, ldate) = info
            s = stats(c, ex)
            try:
                hnames = json.loads(nth or "[]")
            except Exception:
                hnames = []
            # 份额序列（季度：沪深；日频：沪市）
            qs = [{"d": d, "v": v} for d, v in con.execute(
                "SELECT report_date,total_share FROM etf_quarter_share WHERE code=? "
                "AND total_share IS NOT NULL ORDER BY report_date", (c,))]
            ds = [{"d": d, "v": (v or 0) / 1e8} for d, v in con.execute(
                "SELECT date,shares FROM etf_daily_share WHERE code=? ORDER BY date", (c,))]
            px = [{"d": d, "o": o, "h": h, "l": l, "c": cl, "v": vol} for d, o, h, l, cl, vol
                  in con.execute("SELECT date,open,high,low,close,volume FROM etf_price "
                                 "WHERE code=? ORDER BY date", (c,))]
            # 十大持有人：最新期 vs 上一期（逐人对比 + 新进/退出标记）
            periods = [r[0] for r in con.execute(
                "SELECT DISTINCT report_date FROM etf_holder WHERE code=? "
                "ORDER BY report_date DESC", (c,))]
            def _pack(p):
                return [{"rank": r, "holder_name": n2, "hold_amount": a, "hold_ratio": rt,
                         "is_nt": bool(t)} for r, n2, a, rt, t in con.execute(
                    "SELECT rank,holder_name,hold_amount,hold_ratio,is_nt FROM etf_holder "
                    "WHERE code=? AND report_date=? ORDER BY COALESCE(rank,99), holder_name",
                    (c, p))]
            latest_p = periods[0] if periods else None
            prev_p = periods[1] if len(periods) > 1 else None
            cur_h = _pack(latest_p) if latest_p else []
            prv_h = {h["holder_name"]: h for h in (_pack(prev_p) if prev_p else [])}
            for h in cur_h:
                pv = prv_h.get(h["holder_name"])
                h["prev_amount"] = pv["hold_amount"] if pv else None
                h["prev_ratio"] = pv["hold_ratio"] if pv else None
                h["amount_chg"] = _pct_chg(h["hold_amount"], pv["hold_amount"]) if pv else None
                h["is_new"] = (pv is None) if prev_p else None
            exited = [{"holder_name": n2, "hold_amount": a, "hold_ratio": rt,
                       "is_nt": bool(t)} for n2, a, rt, t in con.execute(
                "SELECT holder_name,hold_amount,hold_ratio,is_nt FROM etf_holder "
                "WHERE code=? AND report_date=? ORDER BY COALESCE(rank,99)", (c, prev_p))
                if n2 not in {h["holder_name"] for h in cur_h}] if prev_p else []
            out.update({
                "info": {"code": c, "exchange": ex, "name": nm, "etf_type": etype,
                         "manager": mgr, "listing_date": ldate, "latest_report": rep,
                         "nt_ratio": ntr, "nt_shares_yi": (nts or 0) / 1e8 if nts else None,
                         "nt_holders": hnames},
                "stats": s,
                "quarter_shares": qs, "daily_shares": ds, "price": px,
                "holder_periods": periods,
                "holder_latest": {"period": latest_p, "rows": cur_h},
                "holder_prev": {"period": prev_p, "rows": _pack(prev_p) if prev_p else []},
                "holder_exited": exited,
                "note": ("份额＝基金总份额（亿份）：季频来自东财 F10《规模变动》期末总份额，"
                         "日频来自上交所（仅沪市）；深交所只有当日快照 ⇒ 深市没有日频历史。"
                         "持有人＝定期报告披露口径，半年一期，不是实时持仓。"),
            })
        return out
    except Exception as e:                                       # pragma: no cover
        return {"ok": False, "error": f"ETF量化看板读取失败：{type(e).__name__} {e}"}
    finally:
        try:
            con.close()
        except Exception:
            pass


# ══════════════════════════════════════════════════════════════════
# ★2026-10-04 因子工厂（AlphaGPT 蒸馏）看板数据包
#   数据源：output/factor_factory/factory_run_*.json（factors/factory/pipeline.py 产出）
#   口径：**只读展示，不触发挖矿**（挖矿是 CLI 动作：factors/factory/cli.py run）
#   为什么不在页面里跑挖矿：一轮全量 8~12 分钟，卡在 HTTP 请求里必然超时；
#   且挖矿要写回测归档/池登记（写操作），不应由 GET 接口间接触发（与 /api/live 只读纪律一致）。
# ══════════════════════════════════════════════════════════════════
_ff_cache = {"ts": 0.0, "data": None}
_FF_TTL = 30.0
# ★2026-10-06：池登记下发的**行数上限**。为什么要有：`registry` 曾占 `/api/live/factory` 响应的
#   **90%（505,737 字符 / 总 563,149）**，根因每行带 `last_eval_detail`（完整九步明细）且
#   扩域四批后工厂候选涨到几百条 ⇒ 首屏 588 KB。页面只渲染 6 个字段（name/status/direction/
#   score/last_eval_at/note），故：① **只挑这 6 个字段**下发（丢掉 last_eval_detail）；
#   ② note 截断 200 字；③ 只发**最近 N 条**，总数另给 `registry_total`（披露被截断，别让人以为池里就这些）。
_FF_REG_LIMIT = 80

# ══════════════════════════════════════════════════════════════════
# ★2026-10-06 新增：页面「怎么跑一轮 / 怎么复算」命令矩阵（配置化）
#   问题：工厂页的 var CMD（5 行 CLI）与因子链页的「怎么复算」块（1+5 行 CLI）
#   **写死在 HTML 里** —— 违反架构铁律「前端不渲染写死的业务数据」，且命令一改
#   就要动页面；用户也无法从接口判断「官方推荐命令」是什么。
#   修法：文本下沉 config/ui_run_cmds.yaml，由只读接口随包下发行列表：
#     /api/live/factory.run_cmd / /api/live/factor_chain.run_cmds（+ run_cmd 兼容旧前端）。
#   缺配置文件时回落本内置缺省（内容与文件一致），页面**永不**再退回硬编码。
# ══════════════════════════════════════════════════════════════════
_RUN_CMDS_DEFAULT = {
    "factory": [
        "python -X utf8 factors/factory/cli.py selftest        # 离线自检（9 项，秒级）",
        "python -X utf8 factors/factory/cli.py run --stocks 300 --population 120 --generations 4 --topk 8 --theme 量价结构",
        "python -X utf8 factors/factory/cli.py run --engine random --stocks 150 --population 30 --generations 4   # 随机基线对照",
        "python -X utf8 factors/factory/cli.py prompt --out _factory_tmp/llm_prompt.txt   # 生成 LLM 提示词（LLM 引擎）",
        "python -X utf8 factors/factory/cli.py run --engine mixed --candidates _factory_tmp/cands.json",
    ],
    "chain": [
        "python -X utf8 validation/factor_chain/cli.py all --stocks 300",
        "python -X utf8 validation/factor_chain/cli.py audit      # 阶段一 数据体检",
        "python -X utf8 validation/factor_chain/cli.py store      # 阶段二 因子计算与存储",
        "python -X utf8 validation/factor_chain/cli.py ic         # 阶段三 IC/分层回测",
        "python -X utf8 validation/factor_chain/cli.py backtest   # 阶段四 全量回测",
        "python -X utf8 validation/factor_chain/cli.py oos        # 阶段五 样本外/过拟合",
    ],
    "tdx": [],
    "em": [],   # ★R731：通达信桥接命令组（config/ui_run_cmds.yaml 的 tdx: 段）
}


def live_em_cmds() -> dict:
    """★R732：东方财富桥接命令组（只读下发；接口不触发任何写操作）。"""
    return {"run_cmds": _run_cmds().get("em", []),
            "source": "config/ui_run_cmds.yaml",
            "note": "只读命令组；东方财富证券交易无公开 API，走 maintrade.exe 人工/掘金账户"}


def live_em_health() -> dict:
    """★R732：东方财富桥接「最近一次体检」（终端/HTTP/掘金三通道）。

    读 logs/task_runs.jsonl 末条 LWQuant-EmBridgeHealth + 日志里的 status JSON。
    """
    import json as _json

    name = "LWQuant-EmBridgeHealth"
    rec = None
    try:
        lines = (BASE / "logs" / "task_runs.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines[-500:]):
            try:
                d = _json.loads(line)
            except Exception:
                continue
            if d.get("name") == name and d.get("phase") == "end":
                rec = d
                break
    except Exception:
        rec = None

    out = {"ok": True, "task": name, "schedule": "每日 08:50", "last": None, "channels": None, "healthy": False}
    if not rec:
        out["note"] = "尚无运行记录（等 08:50 首次运行，或手动 schtasks /Run）"
        return out

    out["last"] = {k: rec.get(k) for k in ("ts", "rc", "source", "dur_s", "log")}
    payload = None
    try:
        log = BASE / str(rec.get("log") or "")
        if log.exists():
            for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()):
                s = line.strip()
                if s.startswith('{"ok": true, "terminal"'):
                    payload = _json.loads(s)
                    break
    except Exception:
        payload = None

    if isinstance(payload, dict):
        term = payload.get("terminal") or {}
        http = payload.get("http") or {}
        gm = payload.get("gm") or {}
        trade = payload.get("trade") or {}
        out["channels"] = {
            "terminalRunning": bool(term.get("running")),
            "terminalPids": term.get("pids") or [],
            "datacenterOk": bool((http.get("datacenter") or {}).get("ok")),
            "tradeDate": (http.get("datacenter") or {}).get("tradeDate"),
            "push2Ok": bool((http.get("push2") or {}).get("ok")),
            "gmAvailable": bool(gm.get("available")),
            "autoTradeApi": bool(trade.get("autoApi")),
        }
        out["healthy"] = bool(rec.get("rc") == 0 and term.get("running")
                              and (http.get("datacenter") or {}).get("ok"))
    return out


def live_tdx_health() -> dict:
    """★R731f：通达信桥接「最近一次体检」——读 task_runs 台账末条 + 日志里的 status JSON。

    只读；不触发任务。任务由 Windows 计划任务 LWQuant-TdxBridgeHealth 每日 08:55 跑
    `data/tdx_bridge.py --json status`，台账记 rc/耗时/日志路径，日志末行是体检 JSON。
    """
    import json as _json

    name = "LWQuant-TdxBridgeHealth"
    rec = None
    try:
        lines = (BASE / "logs" / "task_runs.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines[-500:]):
            try:
                d = _json.loads(line)
            except Exception:
                continue
            if d.get("name") == name and d.get("phase") == "end":
                rec = d
                break
    except Exception:
        rec = None

    out = {"ok": True, "task": name, "schedule": "每日 08:55", "last": None, "health": None, "healthy": False}
    if not rec:
        out["note"] = "尚无运行记录（等 08:55 首次运行，或手动 schtasks /Run）"
        return out

    out["last"] = {k: rec.get(k) for k in ("ts", "rc", "source", "dur_s", "log")}
    payload = None
    try:
        log = BASE / str(rec.get("log") or "")
        if log.exists():
            for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()):
                s = line.strip()
                if s.startswith('{"tdxHome"'):
                    payload = _json.loads(s)
                    break
    except Exception:
        payload = None

    if isinstance(payload, dict):
        tq = payload.get("tq") or {}
        ver = (tq.get("version") or {}) if isinstance(tq.get("version"), dict) else {}
        out["health"] = {
            "ok": payload.get("ok"),
            "clientPid": payload.get("clientPid"),
            "tqOk": bool(tq.get("ok")),
            "tqVersion": ver.get("version"),
            "indicator": (payload.get("formulas") or {}).get("indicator"),
            "picker": (payload.get("formulas") or {}).get("picker"),
            "sectors": payload.get("sectors"),
            "blocknewFiles": (payload.get("blocknew") or {}).get("files"),
            "signalsBytes": (payload.get("signals") or {}).get("bytes"),
            "tdxHome": payload.get("tdxHome"),
        }
        out["healthy"] = bool(rec.get("rc") == 0 and payload.get("ok") and out["health"]["tqOk"])
    return out


def live_tdx_cmds() -> dict:
    """★R731：通达信桥接命令组（只读下发；接口不触发任何写操作/下单）。

    数据源 config/ui_run_cmds.yaml 的 `tdx:` 段（与 factory / chain 同机制）。
    交易命令**不**在此列：真实下单必须走 data/tdx_bridge.py trade-prepare/commit（逐笔确认）。
    """
    return {"run_cmds": _run_cmds().get("tdx", []),
            "source": "config/ui_run_cmds.yaml",
            "note": "只读命令组；交易需逐笔确认，见 data/tdx_bridge.py trade-*"}


def _run_cmds() -> dict:
    """页面展示用命令矩阵（config/ui_run_cmds.yaml，缺文件/坏 YAML 一律回落内置缺省）。

    只读、无副作用；返回 {"factory": [...], "chain": [...]}（行列表，逐行可直接复制执行）。
    """
    out = {k: list(v) for k, v in _RUN_CMDS_DEFAULT.items()}
    try:
        import yaml as _yaml
        _p = BASE / "config" / "ui_run_cmds.yaml"
        if _p.exists():
            _d = _yaml.safe_load(_p.read_text(encoding="utf-8")) or {}
            for _k in ("factory", "chain", "tdx", "em"):
                _v = _d.get(_k)
                if isinstance(_v, list):
                    _lines = [str(x) for x in _v if str(x).strip()]
                else:
                    _lines = [x for x in str(_v or "").splitlines() if x.strip()]
                if _lines:
                    out[_k] = _lines
    except Exception:                                        # noqa: BLE001
        pass                                                 # 坏配置不阻断看板，用内置缺省
    return out


def live_factory(force: bool = False) -> dict:
    """因子工厂看板：最新一轮挖掘全量指标 + 近 N 轮历史 + 池内候选状态 + 词表。"""
    _now = time.time()
    if not force and _ff_cache["data"] is not None and _now - _ff_cache["ts"] < _FF_TTL:
        return _ff_cache["data"]
    out = {"ok": True, "schema_version": "1.0",
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "dir": "output/factor_factory",
           # ★2026-10-06：页面「怎么跑一轮」命令由接口下发（配置 config/ui_run_cmds.yaml）
           "run_cmd": _run_cmds()["factory"]}
    d = BASE / "output" / "factor_factory"
    files = sorted(_fast_glob(str(d / "factory_run_*.json")), key=os.path.getmtime)
    if not files:
        out.update({"runs": [], "hint": "尚无挖掘记录 —— 跑一轮："
                                        "python -X utf8 factors/factory/cli.py run "
                                        "--stocks 150 --population 60 --generations 2"})
        _ff_cache.update(ts=_now, data=out)
        return out
    runs = []
    latest = None
    for p in files[-12:]:
        try:
            j = json.loads(Path(p).read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            continue
        v = j.get("verdict") or {}
        runs.append({"file": os.path.basename(p), "ts": j.get("generated_at"),
                     "theme": j.get("theme"), "engine": (j.get("engine") or {}).get("name"),
                     "n_eval": (j.get("stage_a") or {}).get("evaluated"),
                     "n_valid": (j.get("stage_a") or {}).get("valid"),
                     "n_pass_a": (j.get("stage_a") or {}).get("pass_all"),
                     "excess_per_period_pp": (((j.get("control") or {}).get("excess_per_period_pp"))),
                     "verdict": v, "window": (j.get("window") or {}).get("eval_start",
                                                     "") + " ~ "
                               + (j.get("window") or {}).get("eval_end", "")})
        latest = j
    out["runs"] = runs
    if latest is not None:
        sb = []
        for key, r in (latest.get("stage_b") or {}).items():
            sb.append({"name": r.get("name"), "readable": r.get("readable"),
                       "tokens": r.get("tokens"), "verdict": r.get("verdict"),
                       "icir": (r.get("step2") or {}).get("icir"),
                       "direction": (r.get("step2") or {}).get("direction"),
                       "excess_pp": (r.get("step4") or {}).get("excess_per_period_pp"),
                       # ★2026-10-06：候选级**中位口径**并列下发（披露用，不参与判据；见数据边界第 33 条）
                       "excess_median_pp": (r.get("step4") or {}).get("excess_median_pp"),
                       "excess_median_gap_pp": (r.get("step4") or {}).get("excess_median_gap_pp"),
                       "annual": (r.get("step4") or {}).get("annual_return"),
                       "sharpe": (r.get("step4") or {}).get("sharpe"),
                       "max_dd": (r.get("step4") or {}).get("max_drawdown"),
                       "dedup_max": (r.get("step3") or {}).get("max_abs_corr"),
                       "corr_turn_low": (r.get("step7") or {}).get("corr_turn_low"),
                       "holdout_pp": (r.get("step5") or {}).get("holdout_pp"),
                       "keep_rate": (r.get("step5") or {}).get("keep_rate"),
                       "tie_ratio": (r.get("step4") or {}).get("tie_ratio_direction"),
                       "degenerate": (r.get("step4") or {}).get("direction_degenerate"),
                       "unbuyable_ratio": (r.get("step8") or {}).get("unbuyable_ratio"),
                       "gates": r.get("gates"),
                       "coverage": (r.get("step1") or {}).get("coverage_by_year"),
                       "w_excess_pp": (r.get("step6") or {}).get("w_excess_pp")})
        out["latest"] = {"ts": latest.get("generated_at"), "theme": latest.get("theme"),
                         "engine": latest.get("engine"), "vocabulary": latest.get("vocabulary"),
                         "panel": latest.get("panel"), "window": latest.get("window"),
                         "control": latest.get("control"), "stage_a": latest.get("stage_a"),
                         # ★2026-10-04：门槛集必须随页面下发 —— 报告纪律要求任何一轮都写明
                         #   "用了哪套门槛"（例如"放宽 ICIR 到 0.25 才过闸"），否则页面上看不出来。
                         "gate_set": latest.get("gate_set"),
                         "stage_b": sb,
                         "top_candidates": (latest.get("top_candidates") or [])[:20],
                         "verdict": latest.get("verdict"),
                         "artifacts": latest.get("artifacts")}
    try:
        from factors.pool.registry import FactorRegistry
        reg = FactorRegistry()
        rows = [f for f in reg.list_factors() if str(f.get("family")) in ("因子工厂",)]
        # ★2026-10-06 瘦身（见 `_FF_REG_LIMIT` 注释）：只发页面要用的 6 个字段 + note 截断
        #   + 按最近评估时间倒序取前 N 条；总数与上限都下发，页面据此披露"已截断"。
        rows.sort(key=lambda f: str(f.get("last_eval_at") or f.get("added_at") or ""), reverse=True)
        out["registry_total"] = len(rows)
        out["registry_limit"] = _FF_REG_LIMIT
        out["registry"] = [{"name": f.get("name"), "status": f.get("status"),
                            "direction": f.get("direction"), "score": f.get("score"),
                            "last_eval_at": f.get("last_eval_at"),
                            "note": str(f.get("note") or "")[:200]} for f in rows[:_FF_REG_LIMIT]]
        out["registry_stats"] = reg.stats()
    except Exception as e:                                       # noqa: BLE001
        out["registry"] = []
        out["registry_error"] = f"{type(e).__name__}: {e}"
    try:
        from factors.factory.vocab import load_vocab
        v = load_vocab()
        out["vocab"] = {"n_features": len(v.features), "n_ops": len(v.ops),
                        "features": sorted(v.features), "operators": sorted(v.ops),
                        "gates": v.gates, "search": v.search, "domain": v.domain,
                        "anchors": list(v.anchors), "warnings": v.warnings,
                        "config": os.path.basename(v.source)}
    except Exception as e:                                       # noqa: BLE001
        out["vocab_error"] = f"{type(e).__name__}: {e}"
    # ★2026-10-05 整合关联：把「因子」侧的因子链成绩单挂到工厂页（互链出口）——
    #   工厂候选在哪条链、过了哪几道门槛、DSR 裁决如何，都在这里；链接回 /factors。
    try:
        out["chain"] = live_chain_digest()
    except Exception as e:                                       # noqa: BLE001
        out["chain"] = {"available": False, "error": f"{type(e).__name__}: {e}"[:120]}
    _ff_cache.update(ts=_now, data=out)
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-10-05 因子链回测 × 因子工厂 整合关联
#   问题：此前的「因子」页（/factors）与「工厂」页（/factory）**零互链** ——
#     工厂挖出的候选只出现在工厂页，因子池的体检/排名只出现在因子页，
#     同一个候选在两个页面之间没有共同口径的"成绩单"。
#   做法：`validation/factor_chain/` 把两者放到**同一块面板 + 同一套口径**上跑完
#     五阶段（体检→存储→IC/分层→全量回测→样本外/过拟合），产物落
#     `output/factor_chain/reports/factor_chain_latest.json`；
#     本模块只做**读取 + 分发**（架构铁律 2：不写死数据），两个页面各取所需。
#   接口：GET /api/live/factor_chain（全量）；live_factors/live_factor_dash/live_factory
#     各挂一个精简块（chain / factory），供两页互链。
# ══════════════════════════════════════════════════════════════════
_CHAIN_LATEST = BASE / "output" / "factor_chain" / "reports" / "factor_chain_latest.json"
# ★★2026-10-05 修复【缓存变量重名 · 高危】：本行原为 `_chain_cache = {...}`，与**第 98 行**
#   决策链的 `_chain_cache` **同名** ⇒ Python 里后一次赋值**直接改绑同一个模块级名字**，
#   两个特性从此共用一个 dict。后果是**两个接口互相污染**（实测复现）：
#     ① 先 GET /api/live/chain       → 2,428 B（正确，13 环节）
#     ② 再 GET /api/live/factor_chain → 正常
#     ③ 再 GET /api/live/chain       → **961,833 B / 顶层键 stages/n_stages/output_dir/detail**
#        （＝因子链原始报告），决策链接口**返回了另一个接口的数据**。
#   机制：`live_chain()` 用 `_chain_cache["ver"]` 做命中判据、`_chain_raw()` 用 `mtime`，
#   而 `dict.update()` **不会删除旧键** ⇒ 两边各自写入后，对方的判据也被满足：
#   `_chain_raw` 覆写 data 后，`live_chain` 见 ver 仍在（120s TTL 内）⇒ 直接把因子链报告
#   当成决策链返回。`live_chain_refresh()` 同理会把因子链缓存一起清掉/或反之。
#   实测危害：`data/check_consistency.py` 第 5 项（`/api/live/chain` → 期望 ≥10 环节）
#   报 **「决策链 0 环节」**（因子链报告里没有 `chain` 键），门户「系统健康」因此长期挂一条
#   红色的"健康扫描失败"；`deck/chain_status.js`（决策链看板）同样会白屏。
#   ⇒ 因子链缓存**必须独立命名**。本仓既有同一教训的注释（第 476 行：
#   「`live_timing_dash` 已占用 `_td_cache`，不要重名」）——本行即该纪律的违反。
_fchain_cache = {"ts": 0.0, "mtime": None, "data": None}
_CHAIN_TTL = 20.0


def _chain_raw(force: bool = False) -> dict | None:
    """读因子链总报告（mtime + TTL 双键缓存；未跑过返回 None，不编造）。"""
    _now = time.time()
    try:
        mt = _CHAIN_LATEST.stat().st_mtime if _CHAIN_LATEST.exists() else None
    except OSError:
        mt = None
    if (not force and _fchain_cache["data"] is not None and _fchain_cache["mtime"] == mt
            and _now - _fchain_cache["ts"] < _CHAIN_TTL):
        return _fchain_cache["data"]
    data = None
    if mt is not None:
        try:
            data = json.loads(_CHAIN_LATEST.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            data = None
    _fchain_cache.update(ts=_now, mtime=mt, data=data)
    return data


def _flat_ic_row(r: dict) -> dict:
    """把 stage3 的两种行形态统一成扁平行（★2026-10-06 修：因子链成绩单整表恒「—」）。

    stage3 里同一种「因子」有两种落盘形态：
      · results[]：**嵌套**形态 —— IC/分层/换手分别放在 horizons{1,5,10}、layered、turnover 里，
        主口径由 primary_horizon 指定（本次报告 = 20）；
      · factory[] / anchors[] / selected_detail[]：**扁平**形态（ic_mean/icir/ls_mean/... 直接平铺）。
    原 _chain_rows 只按扁平键读 results[]，于是「工厂产出在因子链中的成绩单」「入选因子」
    两张表的所有数字都是 None ⇒ 前端整表渲染成「—」（页面看起来像"链跑空了"）。
    本函数只做**取数路径统一**（行内已有值优先、从主口径子块提平），不改任何数值来源与口径。
    """
    if not isinstance(r, dict) or not r.get("horizons"):
        return r                                                  # 已扁平，原样返回
    hz = r.get("horizons") or {}
    order = []
    if r.get("primary_horizon") is not None:
        order.append(str(r["primary_horizon"]))
    for _k in ("20", "10", "5", "1"):
        if _k not in order:
            order.append(_k)
    sub, used = None, None
    for _k in order:
        _v = hz.get(_k)
        if isinstance(_v, dict) and _v.get("ok"):
            sub, used = _v, _k
            break
    if sub is None:                                               # 全未 ok → 退首个字典，至少不丢字段
        for _k in order:
            if isinstance(hz.get(_k), dict):
                sub, used = hz[_k], _k
                break
    if sub is None:
        return r
    m = dict(r)
    for _k in ("ic_mean", "icir", "t_nw", "t_naive", "ic_exec_mean", "exec_shrink_pct",
               "ic_win_rate", "year_flip", "by_year", "n", "direction"):
        if m.get(_k) is None and sub.get(_k) is not None:
            m[_k] = sub[_k]
    _lay = r.get("layered") or {}
    _to = r.get("turnover") or {}
    if m.get("ls_mean") is None and _lay.get("ls_mean") is not None:
        m["ls_mean"] = _lay["ls_mean"]
    if m.get("monotonic_spearman") is None and _lay.get("monotonic_spearman") is not None:
        m["monotonic_spearman"] = _lay["monotonic_spearman"]
    if m.get("turnover_mean") is None and _to.get("turnover_mean") is not None:
        m["turnover_mean"] = _to["turnover_mean"]
    m["horizon_used"] = used
    return m


def _chain_rows(raw: dict) -> dict:
    """把总报告压成两页共用的行集：工厂候选 / 因子入选 / 判决与链接。"""
    det = (raw or {}).get("detail") or {}
    ic = det.get("stage3") or {}
    bt = det.get("stage4") or {}
    oo = det.get("stage5") or {}
    a1 = det.get("stage1") or {}
    bts = {r.get("factor"): r for r in (bt.get("results") or []) if r.get("ok")}
    btr = {r.get("factor"): r for r in (bt.get("ranked") or [])}
    guard = {g.get("factor"): g for g in (oo.get("overfit_guard") or [])}
    wf = oo.get("walk_forward") or {}

    def _row(r: dict) -> dict:
        f = r.get("factor")
        return {"factor": f, "source": r.get("source"), "readable": r.get("readable") or f,
                "ic_mean": r.get("ic_mean"), "icir": r.get("icir"), "t_nw": r.get("t_nw"),
                "t_naive": r.get("t_naive"), "ic_exec_mean": r.get("ic_exec_mean"),
                "exec_shrink_pct": r.get("exec_shrink_pct"),
                "monotonic_spearman": r.get("monotonic_spearman"),
                "ls_mean": r.get("ls_mean"), "turnover_mean": r.get("turnover_mean"),
                "year_flip": r.get("year_flip"), "selected": r.get("selected"),
                "gates": r.get("gates"),
                "annual_return": (btr.get(f) or {}).get("annual_return"),
                "sharpe": (btr.get(f) or {}).get("sharpe"),
                "max_drawdown": (btr.get(f) or {}).get("max_drawdown"),
                "excess_per_period_pp": (btr.get(f) or {}).get("excess_per_period_pp"),
                "unbuyable_ratio": (btr.get(f) or {}).get("unbuyable_ratio"),
                "verdict_bt": (btr.get(f) or {}).get("verdict"),
                "dsr": ((guard.get(f) or {}).get("dsr") or {}).get("dsr"),
                "sharpe_sealed_oos": (guard.get(f) or {}).get("sharpe_sealed_oos"),
                "verdict_oos": (guard.get(f) or {}).get("verdict"),
                "by_year": (btr.get(f) or {}).get("by_year"),
                "bpast": bool(f in bts)}

    # ★2026-10-06：results[] 是嵌套形态，先按 primary_horizon 提平再派生三张表
    #   （原实现直读扁平键 ⇒ ic_mean/icir/t_nw/ls_mean/turnover_mean 全 None ⇒ 页面整表「—」）
    ic_rows = [_flat_ic_row(r) for r in (ic.get("results") or [])]
    if not ic_rows:                                               # 兼容只有扁平数组的报告版本
        ic_rows = (list(ic.get("factory") or []) + list(ic.get("anchors") or [])
                   + list(ic.get("selected_detail") or []))
    factory_rows = [_row(r) for r in ic_rows if r.get("source") == "factory"]
    anchor_rows = [_row(r) for r in ic_rows if r.get("source") == "anchor"]
    sel = set(ic.get("selected") or [])
    factor_rows = [_row(r) for r in ic_rows if r.get("source") == "alpha191" and r.get("factor") in sel]
    factor_rows.sort(key=lambda x: -abs(x.get("icir") or 0))
    return {"factory": factory_rows, "anchors": anchor_rows, "factors": factor_rows,
            "audit": {"health": a1.get("health"), "n_fail": a1.get("n_fail"),
                      "n_warn": a1.get("n_warn"), "blocked": a1.get("blocked")},
            "walk_forward": {"n_folds": wf.get("n_folds"),
                             "train_icir_mean": wf.get("train_icir_mean"),
                             "test_icir_mean": wf.get("test_icir_mean"),
                             "oos_ratio": wf.get("oos_ratio"),
                             "sign_consistency": wf.get("sign_consistency")},
            "rc": {"p_value": (oo.get("whites_reality_check") or {}).get("p_value"),
                   "significant_5pct": (oo.get("whites_reality_check") or {}).get("significant_5pct")},
            "independent": {"n_tested": (oo.get("independent_directions") or {}).get("n_tested"),
                            "n_independent": (oo.get("independent_directions") or {}).get("n_independent"),
                            "bonferroni_N": (oo.get("independent_directions") or {}).get("bonferroni_005_over_N"),
                            "bonferroni_M": (oo.get("independent_directions") or {}).get("bonferroni_005_over_M")}}


#: 三页共用的互链目标（前端不硬编码 URL，改菜单只改这里）
CHAIN_LINKS = {"factors": "/factors", "factory": "/factory", "backtest": "/backtest",
               "report": "/report", "data": "/data"}

# ★2026-10-05 因子链「准入裁决」→ 池登记 的只读视图
#   来源：output/factor_chain/reports/promotion_latest.json（validation/factor_chain/promote.py）
#         + factor_pool.db::factors（真实池状态）
#   为什么单开一个块：把"研究结论"与"池登记状态"**并排**下发——页面上能一眼看到
#   「这条候选过没过六门」与「它现在在池里是什么状态」，这正是"接上消费链"的可视证据。
_PROMO_LATEST = BASE / "output" / "factor_chain" / "reports" / "promotion_latest.json"
_promo_cache = {"ts": 0.0, "mtime": None, "data": None}
_PROMO_TTL = 20.0


def _promotion_raw(force: bool = False):
    _now = time.time()
    try:
        mt = _PROMO_LATEST.stat().st_mtime if _PROMO_LATEST.exists() else None
    except OSError:
        mt = None
    if (not force and _promo_cache["data"] is not None and _promo_cache["mtime"] == mt
            and _now - _promo_cache["ts"] < _PROMO_TTL):
        return _promo_cache["data"]
    data = None
    if mt is not None:
        try:
            data = json.loads(_PROMO_LATEST.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            data = None
    _promo_cache.update(ts=_now, mtime=mt, data=data)
    return data


_STATUS_CN = {"active": "有效", "candidate": "候选", "evaluating": "评估中",
              "monitoring": "监控（低权重参考）", "needs_extra": "待补数据", "retired": "淘汰"}


def _pool_status_map() -> dict:
    """factor_pool.db 真实池状态 {name: {status, status_cn, score, locked}}（只读）"""
    out = {}
    if not _FACTOR_POOL_DB.exists():
        return out
    try:
        con = _connect_ro(_FACTOR_POOL_DB, timeout=5)
        for r in con.execute("SELECT name,status,score,locked FROM factors").fetchall():
            st = str(r[1] or "")
            out[r[0]] = {"status": st, "status_cn": _STATUS_CN.get(st, st),
                         "score": r[2], "locked": bool(r[3])}
        con.close()
    except Exception:                                            # noqa: BLE001
        pass
    return out


def _contract_rel(contract) -> str | None:
    """准入裁决契约文件的**仓库相对路径**（按契约真实文件名解析，不编造）。

    ★2026-10-06 修：原实现用 datetime.now() 拼 `chain_admission_<今天>.json`，而契约文件名写的是
    **promote 那一天**（如 chain_admission_20261005.json）⇒ 只要不是当天跑的裁决，页面给出的
    消费契约路径就指向一个不存在的文件（用户按图索骥必然落空）。
    """
    if not contract:
        return None
    _b = os.path.basename(str(contract).replace("\\", "/"))
    return "data/factorpool/output/" + _b if _b else None


def live_chain_admission(force: bool = False) -> dict:
    """因子链准入裁决 + 池登记状态（只读；未跑 promote 时 available=False，不编造）。"""
    p = _promotion_raw(force=force)
    if not p:
        return {"available": False,
                "hint": "尚无准入裁决 —— 跑：python -X utf8 validation/factor_chain/cli.py "
                        "promote --apply"}
    pool = _pool_status_map()
    rows = []
    for r in (p.get("rows") or []):
        f = r.get("factor")
        ps = pool.get(f) or {}
        rows.append({"factor": f, "source": r.get("source"), "readable": r.get("readable"),
                     "admission": r.get("admission"), "chain_score": r.get("chain_score"),
                     "fail_gates": r.get("fail_gates") or [],
                     "gates": r.get("gates") or {},
                     "icir_h20": r.get("icir_h20"), "t_nw": r.get("t_nw"),
                     "bt_annual": r.get("bt_annual"), "bt_sharpe": r.get("bt_sharpe"),
                     "excess_per_period_pp": r.get("excess_per_period_pp"),
                     "dsr": r.get("dsr"), "sharpe_sealed_oos": r.get("sharpe_sealed_oos"),
                     "ortho_turn_low": r.get("ortho_turn_low"),
                     "pool_status": ps.get("status"), "pool_status_cn": ps.get("status_cn"),
                     "pool_locked": ps.get("locked"), "pool_score": ps.get("score")})
    top = sorted(rows, key=lambda x: -(x.get("chain_score") or 0))[:40]
    return {"available": True, "generated_at": p.get("generated_at"),
            "applied": p.get("applied"),
            "gate_set": p.get("gate_set") or {},
            "n_tested": p.get("n_tested"), "n_admitted": p.get("n_admitted"),
            "n_observe": p.get("n_observe"), "n_rejected": p.get("n_rejected"),
            "admitted": p.get("admitted") or [],
            "registry": p.get("registry") or {},
            "contract": p.get("contract"),
            "contract_rel": _contract_rel(p.get("contract")),
            "consumer": "factors/opportunities/scan.py::_chain_admitted → _dynamic_ext_factors",
            "rows": top}


def live_factor_chain(force: bool = False) -> dict:
    """因子链回测（五阶段）总数据包 —— 「因子」页与「工厂」页互链的**唯一出口**。

    只读展示：跑链是 CLI 动作（`validation/factor_chain/cli.py all`），
    GET 接口不触发任何写操作（与 /api/live 只读纪律一致）。
    """
    raw = _chain_raw(force=force)
    _rc = _run_cmds()["chain"]        # ★2026-10-06：命令矩阵改由配置下发（不再写死在页面）
    out = {"ok": True, "schema_version": "1.0",
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "links": dict(CHAIN_LINKS),
           "source": "output/factor_chain/reports/factor_chain_latest.json",
           "run_cmds": _rc,
           "run_base": "python -X utf8 validation/factor_chain/cli.py",
           "run_cmd": (_rc[0] if _rc else "")}
    # ★准入裁决随包下发（因子页「因子链」页签用它渲染 T1/T2/T3 与池状态）
    try:
        out["admission"] = live_chain_admission(force=force)
    except Exception as e:                                       # noqa: BLE001
        out["admission"] = {"available": False, "error": f"{type(e).__name__}: {e}"[:120]}
    if not raw:
        out.update({"available": False,
                    "hint": "尚无因子链回测记录 —— 跑一条链："
                            "python -X utf8 validation/factor_chain/cli.py all --stocks 300"})
        return out
    out.update({"available": True, "generated_at": raw.get("generated_at"),
                "n_stages": raw.get("n_stages"), "stages": raw.get("stages"),
                "summary": raw.get("summary") or {},
                "chain": _chain_rows(raw),
                "output_dir": raw.get("output_dir")})
    return out


def live_chain_digest() -> dict:
    """三页共用的**精简**互链块（避免每页都下发整包）。"""
    raw = _chain_raw()
    if not raw:
        return {"available": False, "links": dict(CHAIN_LINKS)}
    c = _chain_rows(raw)
    adm = {}
    try:
        a = live_chain_admission()
        adm = {k: a.get(k) for k in ("available", "n_admitted", "n_observe", "n_rejected",
                                     "admitted", "contract", "consumer")}
    except Exception:                                            # noqa: BLE001
        adm = {"available": False}
    _rc = _run_cmds()["chain"]                                   # 2026-10-06 fix: 命令下沉配置
    return {"available": True, "generated_at": raw.get("generated_at"),
            "run_cmd": (_rc[0] if _rc else ""), "run_cmds": _rc,
            "n_stages": raw.get("n_stages"), "links": dict(CHAIN_LINKS),
            "summary": raw.get("summary") or {},
            "admission": adm,
            "audit": c["audit"], "walk_forward": c["walk_forward"], "rc": c["rc"],
            "independent": c["independent"],
            "factory_n": len(c["factory"]),
            "factory": c["factory"],
            "factory_selected": [r["factor"] for r in c["factory"] if r.get("selected")],
            "factory_top": sorted(c["factory"], key=lambda r: -abs(r.get("icir") or 0))[:6],
            "factor_selected_n": len(c["factors"]),
            "factor_top": c["factors"][:6]}


# ══════════════════════════════════════════════════════════════════
# ★2026-10-09 「任务」页（「数据」页 Tab，位于「数据湖概览」之后）
#   用户需求：把系统中**所有定时任务**的名称 / 定时启动时间 / 本日完成进度(%) / 手动触发
#   以列表展示（错过启动时间也能手动补跑）。
#   ★架构（AGENTS.md 铁律 6「先建数据通道再建 UI」）：
#     · 任务清单  = config/tasks.yaml → data/sched_tasks.py（唯一真源，**不在这里写死任务名**）
#     · 排期时刻  = data/task_schedule.py（逐字复刻 pipeline_watcher._due_key 的 kind 语义）
#     · 运行台账  = logs/task_runs.jsonl（data/task_runs.py 读写；data/task_run.py 在退出点落账）
#     · 计划任务侧 = data/sched_tasks.probe_all() 一次取全（status/next/last/result）
#     · 展示元数据 = config/task_console.yaml::display（列/表头/文案由配置下发 ⇒ 页面零硬编码）
#   ★为什么必须自建台账：本机 `Microsoft-Windows-TaskScheduler/Operational` 是**关闭**的
#     （enabled:false，2026-10-09 实测），而 watcher 对已注册任务只写一行 skip
#     ⇒ 没有台账就无法回答"本日完成进度"。
#   本接口**只读**（不触发任何任务）；触发走 POST /api/task_trigger → start_task()。
# ══════════════════════════════════════════════════════════════════
_TK_PROBE = {"ts": 0.0, "data": None}
_TK_PROBE_TTL = 60.0           # ★R402：15→60（一次 /V 全量约 6 s，15 s 太短 ⇒ 多数请求都是冷）
_TK_STATE = {"ts": 0.0, "data": None}
_TK_STATE_TTL = 300.0   # ★R446：60→300（SWR 兜底，慢路径频率降 5 倍）

# ★R448：task_console 状态磁盘快照（与 R447 的 endpoints 快照同构）。
#   难点：_TK_STATE["fn"] 存的是 id(probe_state)，跨进程必变 ⇒ 恢复时重绑当前 id；
#   守卫打桩后再改 id ⇒ 自动绕过缓存（D15 语义不受影响）。
_TK_STATE_FILE = BASE / "data" / "cache" / "task_console_state.cache.json"
_TK_STATE_DISK_MAX_AGE = 86400.0


def _tk_state_load(_fn_id=None) -> None:
    """启动时恢复上次快照；把 fn 重绑到当前 id（跨进程 id 不同是必然的）。"""
    try:
        if not _TK_STATE_FILE.exists():
            return
        import json as _json
        d = _json.loads(_TK_STATE_FILE.read_text(encoding="utf-8"))
        ts = float(d.get("ts") or 0.0)
        if (time.time() - ts) > _TK_STATE_DISK_MAX_AGE or not isinstance(d.get("data"), dict):
            return
        _TK_STATE.update({"ts": ts, "data": d["data"], "fn": _fn_id, "refreshing": False})
    except Exception:
        pass


def _tk_state_save() -> None:
    try:
        import json as _json
        _TK_STATE_FILE.write_text(
            _json.dumps({"ts": _TK_STATE["ts"], "data": _TK_STATE["data"]}, ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass


try:
    from data import sched_tasks as _st_boot
    _tk_state_load(id(_st_boot.probe_state))
except Exception:
    _tk_state_load(None)

def _tk_probe_now(_fn_id=None):
    """同步执行一次 probe_state（约 6 s）并写缓存；失败不缓存。"""
    data = None
    try:
        from data import sched_tasks as _st
        data = _st.probe_state()
    except Exception as e:                                        # noqa: BLE001
        data = {"available": False, "reason": "%s: %s" % (type(e).__name__, str(e)[:12]),
                "total": 0, "disabled": [], "missing": [],
                "ready": [], "detail": []}
    if isinstance(data, dict) and data.get("available"):
        _TK_STATE["ts"] = time.time()
        _TK_STATE["fn"] = _fn_id
        _TK_STATE["data"] = data
    _tk_state_save()
    return data


def _tk_refresh_async():
    """★R446：后台刷新（单飞）。stale-while-revalidate —— 页面立即拿旧值，刷新在后台完成。"""
    if _TK_STATE.get("refreshing"):
        return
    _TK_STATE["refreshing"] = True

    def _run():
        try:
            _fn_id = None
            try:
                from data import sched_tasks as _stid
                _fn_id = id(_stid.probe_state)
            except Exception:
                pass
            _tk_probe_now(_fn_id)
        finally:
            _TK_STATE["refreshing"] = False

    try:
        import threading
        threading.Thread(target=_run, name="tk-state-refresh", daemon=True).start()
    except Exception:
        _TK_STATE["refreshing"] = False


def _tk_state() -> dict:
    """probe_state 的 stale-while-revalidate 缓存（★R402 引入 → ★R446 改 SWR）。

    ★R402：原每次一次 `schtasks /query /fo LIST /v`（约 6 s）⇒ 加 60 s 缓存。
    ★R446：TTL 一到，**下一个请求仍要等 6 s**（实测 `/api/live/task_console` 6384 ms）
           ⇒ 改为：过期后立即返回旧值 + 后台刷新（单飞）。
    ★守卫 D15 依赖：`probe_state` 被打桩时（id 变化）必须**绕过缓存**同步探测。
    """
    now = time.time()
    _fn_id = None
    try:
        from data import sched_tasks as _stid
        _fn_id = id(_stid.probe_state)
    except Exception:
        _fn_id = None
    if _TK_STATE["data"] is not None and _TK_STATE.get("fn") == _fn_id:
        if (now - _TK_STATE["ts"]) < _TK_STATE_TTL:
            return _TK_STATE["data"]
        _tk_refresh_async()
        return _TK_STATE["data"]
    return _tk_probe_now(_fn_id)


def _tk_probe() -> dict:
    """带 TTL 的 schtasks 全量探测（只读）。失败也要有结构，不抛。"""
    now = time.time()
    if _TK_PROBE["data"] is not None and (now - _TK_PROBE["ts"]) < _TK_PROBE_TTL:
        return _TK_PROBE["data"]
    data = {"available": False, "reason": "", "total": 0, "tasks": {}}
    try:
        from data import sched_tasks as _st
        data = _st.probe_all()
    except Exception as e:                                        # noqa: BLE001
        data["reason"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    _TK_PROBE.update({"ts": now, "data": data})
    return data


def _tk_state_text(state: str) -> str:
    return {"done": "已完成", "partial": "进行中", "missed": "已错过",
            "pending": "未到点", "running": "运行中", "disabled": "已禁用"}.get(state, state)


def _tk_run_record(lines: list, rcfg: dict, today: str = "") -> str:
    """把 `运行记录: status=failed  reason=N 个步骤失败  failed_steps=A, B, …` 翻成人话。

    ★2026-10-10 业主报障：`LWQuant-DailyPipeline` 的「最近一次」原来显示
    `原样输出：[2026-10-09 23:26:07] 运行记录: status=failed reason=4 个步骤失败 f` ——
    既是裸日志、又被切在半截。这条行的生产者唯一（`data/daily_pipeline.py::write_run_record`，
    格式固定），所以这里**结构化解析**：报出「几个步骤失败 + 分别是哪个」（名字最多
    `max_names` 个，多了折成 `more_text`），并按行首时间戳给出日志文件名。
    命中返回文案；不命中/配置缺失返回 `""`（**绝不编造原因**，交给上层词典或回落）。
    """
    marker = str(rcfg.get("marker") or "")
    steps_key = str(rcfg.get("steps_key") or "")
    if not marker or not steps_key:
        return ""
    want = str(rcfg.get("status_failed") or "failed")
    for ln in reversed(lines or []):                 # run_record 总在末尾，从后往前找
        if marker not in ln:
            continue
        seg = ln.split(marker, 1)[1].strip()
        status = seg.split()[0] if seg.split() else ""
        if status != want:
            continue
        raw = ln.split(steps_key, 1)[1].strip() if steps_key in ln else ""
        # ★R736（2026-12-02 业主截图「跑批有 3 个步骤失败」但实际只有 1 步失败）：
        #   台账 tail 是 **300 字截断的整行** —— `failed_steps=` 后面还紧跟着
        #   `skipped_steps=` / `dedup_steps=` / `partial_steps=` 等**别的段**，
        #   旧实现只按逗号切 ⇒ 把「跳过/去重」的步骤也算成失败（实测 12-02 把 1 步说成 3 步）。
        #   两道闸：① 在下一个 `*_steps=` 段头处截断；② 用 `reason=N 个步骤失败` 的 N 兜底截断。
        raw = re.split(r"\s+(?:skipped_steps|dedup_steps|partial_steps|soft_failed_steps)=",
                       raw)[0].strip()
        names = [x.strip() for x in raw.split(",") if x.strip()]
        m_reason = re.search(r"reason=(\d+)\s*个步骤失败", ln)
        if m_reason and names:
            try:
                k = max(1, int(m_reason.group(1)))
            except (TypeError, ValueError):
                k = len(names)
            if k < len(names):
                names = names[:k]
        if not names:                                # 认得出形态但读不出步骤名 ⇒ 不猜
            return ""
        try:
            maxn = max(1, int(rcfg.get("max_names", 4) or 4))
        except (TypeError, ValueError):
            maxn = 4
        head = names[:maxn]
        if len(names) > maxn:
            names_text = str(rcfg.get("more_text") or "{head} 等 {n} 个").format(
                head="、".join(head), n=len(names))
        else:
            names_text = "、".join(head)
        m = re.match(r"^\[(\d{4})-(\d{2})-(\d{2})", ln)
        date = (m.group(1) + m.group(2) + m.group(3)) if m else str(today or "")
        txt = str(rcfg.get("failed_text") or "").format(n=len(names), names=names_text)
        hint = str(rcfg.get("log_hint") or "")
        if hint:
            txt += hint.format(date=date)
        return txt
    return ""


def _tk_dec_bytes(raw: bytes) -> str:
    """字节 → 文本：整块 utf-8，失败则**逐行** utf-8/GBK 自适应（与 data/task_run.py::_dec 同规则）。

    子进程输出常是混合编码（Python 按 PYTHONIOENCODING 打 utf-8，但它转发的 schtasks/外部工具输出
    是 GBK）⇒ 整块回落 GBK 会把本该对的中文全变乱码。
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    out = []
    for line in raw.split(b"\n"):
        try:
            out.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            out.append(line.decode("gbk", errors="replace"))
    return "\n".join(out)


def _tk_log_error_line(log_rel: str, scan: dict = None) -> str:
    """在这次运行的**输出日志文件**尾部找最后一条像错误/失败的行（★2026-10-14 R345）。

    为什么需要它：业主看到那行的回落文案是「日志末行：Deck 守护: [18:00:03] Deck 守护: 健康」——
    计划任务拉起的运行此前**没有** stdout 落盘文件，台账 tail 的 300 字里只剩无关输出。
    现在 `data/task_run.py` 给每条运行落一份 `logs/task_<source>_<name>_<ts>.log`，台账 end 事件带
    `log` 字段 ⇒ 这里按配置 `last_result.log_scan` 只读文件尾部（max_bytes）、倒着最多看 lines 行，
    返回**第一条命中 markers 的行原文**（不改写、不编造）。取不到 / 没命中 / 路径越界 ⇒ 返回 ""。
    安全：`log` 字段来自台账文本，因此只接受解析后仍位于仓库内的相对路径。
    """
    sc = scan if isinstance(scan, dict) else {}
    if not sc.get("enabled", True) or not log_rel:
        return ""
    try:
        p = (BASE / str(log_rel)).resolve()
        p.relative_to(BASE.resolve())                    # 越界（绝对路径/../）⇒ 拒绝
    except Exception:
        return ""
    if not p.is_file():
        return ""
    try:
        max_bytes = max(1024, int(sc.get("max_bytes", 65536)))
    except (TypeError, ValueError):
        max_bytes = 65536
    try:
        max_lines = max(1, int(sc.get("lines", 400)))
    except (TypeError, ValueError):
        max_lines = 400
    markers = [str(m) for m in (sc.get("markers") or []) if str(m)]
    if not markers:
        return ""
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
    except Exception:
        return ""
    lines = [ln.strip() for ln in _tk_dec_bytes(raw).splitlines() if ln.strip()][-max_lines:]
    for line in reversed(lines):
        if any(m in line for m in markers):
            return line
    return ""


def _tk_fail_reason(tail: str, reasons: list, lcfg: dict = None, today: str = "",
                    log_rel: str = "") -> str:
    """从台账 tail 里抽出**人话失败原因**（纯函数，便于守卫直接对拍）。

    ★业主报障（2026-10-09）「显示 rc=1 · manual」：页面原来只透出裸码，业主看不出失败在哪。
    ★业主报障（2026-10-10）「原样输出：[…] 运行记录: status=failed reason=4 个步骤失败 f」：
    裸日志不可读。现在的判定顺序（**最具体优先**，越靠前越不编造）：
      ① 结构化日志 `运行记录:`（见 _tk_run_record，含步骤名 + 日志文件提示）；
      ② 词典 `config/task_console.yaml::last_result.fail_reasons`（从上往下，命中第一条即返回）；
      ③ 回落（★R345 起分两步）：先按 `last_result.log_scan` 去这次运行的**输出日志文件**里找一条
         真正的错误行（比 tail 末行具体得多）；找不到就把日志路径附在 tail 末行后面。
    参数 `log_rel` 是台账 end 事件的 `log`（本次运行日志的相对路径）；不传 = 老行为（守卫兼容）。
    """
    t = str(tail or "").replace("\r", "\n")
    # 台账 tail 用 `" | "` 连接管道里的多行 ⇒ 先还原成真正的行，否则「取最后一行」会整段取出
    # （还带着开头那个 `| `），词典也扫不到被分隔符切开的关字。
    t = t.replace(" | ", "\n")
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    if not lines:
        return ""
    lc = lcfg or {}
    # ① 结构化日志（最具体）
    try:
        rr = _tk_run_record(lines, lc.get("run_record") or {}, today=today)
    except Exception:                                # 配置写坏也不能让接口出错 ⇒ 静默走词典
        rr = ""
    if rr:
        return rr
    # ② 词典（大小写敏感，按 tail 原文匹配）
    joined = "\n".join(lines)
    for item in (reasons or []):
        try:
            pat, txt = str(item[0]), str(item[1])
        except (TypeError, IndexError, ValueError):
            continue
        if pat and pat in joined:
            return txt
    # ③ 回落：末行原文（剥时间戳、截断），绝不编造原因
    lbl = str(lc.get("fallback_label") or "日志末行：")
    try:
        fmax = max(1, int(lc.get("fallback_max", 60) or 60))
    except (TypeError, ValueError):
        fmax = 60
    last = re.sub(r"^\[\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\]\s*", "", lines[-1])
    base = lbl + (last[:fmax] if last else "")
    # ★2026-10-14 R345：先看运行日志文件里有没有更像错误的一行；找不到也把日志路径给出
    if log_rel:
        scan = lc.get("log_scan") or {}
        hint = str(scan.get("hint") or "（明细见 {log}）").replace("{log}", str(log_rel))
        found = _tk_log_error_line(log_rel, scan)
        return (hint + found[:fmax]) if found else (base + hint)
    return base


# ── 电源 / 外部中断取证（★2026-10-13 R344）──────────────────────────────────
# 业主报障原样（LWQuant-DevDriver 行）：
#   `2026-10-13 18:22:15 任务被终止（rc=1073807364） · 计划 · ⚠ 已超过刷新窗口
#    日志末行：Deck 守护: [18:00:03] Deck 守护: 健康 · 本日跑过但没成功（1 个时点）`
# 实测根因（系统事件日志）：18:22:20 某用户模式程序调 SetSuspendState 请求睡眠（Kernel-Power 187），
#   18:22:21 进入睡眠（Id=42，原因: Application API）→ 19:05:33 才恢复（RTC 冻结 ⇒ 19:05:31 校时
#   +43 分钟），期间三个任务被系统以 0x40010004 收回。⇒ 「日志末行」这类回落对这种 rc **零信息量**。
_TK_POWER = {"ts": 0.0, "ok": False, "events": [], "note": ""}


def _tk_power_events(pcfg: dict = None) -> dict:
    """读系统电源事件（只读，带内存缓存；**永不抛**）。

    返回 {"ok": bool, "events": [{"t": "YYYY-MM-DD HH:mm:ss", "id": int}], "note": str}。
    取不到（无权限 / 超时 / 本机无事件）⇒ ok=False + events=[] —— 调用方只留基础文案，**绝不编造因果**。
    成本控制：只在"最近一次属外部中断"时才被调用；成功结果缓存 refresh_sec，失败缓存 fail_refresh_sec。
    """
    pc = pcfg if isinstance(pcfg, dict) else {}
    if not bool(pc.get("enabled", True)):
        return {"ok": False, "events": [], "note": "disabled"}
    try:
        refresh = max(30, int(pc.get("refresh_sec", 600)))
    except (TypeError, ValueError):
        refresh = 600
    try:
        fail_refresh = max(10, int(pc.get("fail_refresh_sec", 60)))
    except (TypeError, ValueError):
        fail_refresh = 60
    now = time.time()
    ttl = refresh if _TK_POWER.get("ok") else fail_refresh
    if (now - float(_TK_POWER.get("ts") or 0.0)) < ttl:
        return {"ok": bool(_TK_POWER.get("ok")),
                "events": list(_TK_POWER.get("events") or []),
                "note": str(_TK_POWER.get("note") or "cache")}
    ok, evs, note = False, [], ""
    try:
        ids = [str(int(x)) for x in (pc.get("query_ids") or [])]
        if not ids:
            raise ValueError("query_ids 为空")
        try:
            mins = max(1, int(pc.get("lookback_min", 180)))
        except (TypeError, ValueError):
            mins = 180
        try:
            tmo = max(3, min(60, int(pc.get("timeout_sec", 20))))
        except (TypeError, ValueError):
            tmo = 20
        # 只取「时间 + ID + 提供程序」（全 ASCII）⇒ 不受控制台 GBK/UTF-8 影响；排序后交纯函数做时间线。
        # 第二问只按 ProviderName 取「电源疑难解答」：它的事件时刻 = **真正的唤醒时刻**
        #   （本机实测：107 的 18:22:24 是钟冻住时的假象，真正恢复在 19:05:35 ⇒ 停摆 43 分钟）。
        ps = ("$ErrorActionPreference='SilentlyContinue';"
              "$a=@(Get-WinEvent -FilterHashtable @{LogName='System';Id=%s;"
              "StartTime=(Get-Date).AddMinutes(-%d)} -MaxEvents 400);"
              "$b=@(Get-WinEvent -FilterHashtable @{LogName='System';"
              "ProviderName='Microsoft-Windows-Power-Troubleshooter';"
              "StartTime=(Get-Date).AddMinutes(-%d)} -MaxEvents 200);"
              "@($a+$b) | Sort-Object TimeCreated "
              "| ForEach-Object { [pscustomobject]@{t=$_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss');"
              "id=[int]$_.Id;p=$_.ProviderName} } | ConvertTo-Json -Compress") % (",".join(ids), mins, mins)
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=tmo)
        raw = (r.stdout or b"").decode("utf-8", "replace").strip()
        if not raw:
            note = "无同期事件"
        else:
            data = json.loads(raw if raw[0] in "[{" else ("[" + raw + "]"))
            if isinstance(data, dict):
                data = [data]
            for e in (data or []):
                if not isinstance(e, dict):
                    continue
                t = str(e.get("t") or "")[:19]
                try:
                    _id = int(e.get("id"))
                except (TypeError, ValueError):
                    continue
                if t and " " in t:
                    evs.append({"t": t, "id": _id, "p": str(e.get("p") or "")})
            ok, note = True, "%d 条" % len(evs)
    except Exception as e:                                          # noqa: BLE001
        ok, evs, note = False, [], "%s: %s" % (type(e).__name__, str(e)[:80])
    _TK_POWER.update({"ts": now, "ok": ok, "events": evs, "note": note})
    return {"ok": ok, "events": evs, "note": note}


def _tk_power_phrase(last_ts, evs, icfg: dict = None, pcfg: dict = None) -> str:
    """把电源事件与"这次运行结束的时刻"对上，说清"为什么是系统收回的"（纯函数，供守卫对拍）。

    返回 "" = 没有同期证据 ⇒ 调用方保留基础文案（**绝不硬凑因果**）。
    句式（sleep_pair / sleep_only / request 前缀）全部来自配置 `last_result.interrupt.*`。
    """
    ic = icfg if isinstance(icfg, dict) else {}
    pc = pcfg if isinstance(pcfg, dict) else {}
    try:
        anchor = datetime.strptime(str(last_ts)[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:                                              # noqa: BLE001
        return ""
    try:
        win = max(1, int(pc.get("window_min", 60))) * 60
    except (TypeError, ValueError):
        win = 3600
    kinds = {str(k): str(v) for k, v in (pc.get("kinds") or {}).items()}
    wake_prov = set(str(x) for x in (pc.get("wake_providers") or []))
    ev = []
    for e in (evs or []):
        if not isinstance(e, dict):
            continue
        try:
            t = datetime.strptime(str(e.get("t"))[:19], "%Y-%m-%d %H:%M:%S")
        except Exception:                                          # noqa: BLE001
            continue
        k = kinds.get(str(e.get("id")), "")
        if not k and str(e.get("p") or "") in wake_prov:
            # 「电源疑难解答」的事件时刻 = 真正的唤醒时刻（Id=107 可能带着冻住的钟）
            k = "wake"
        if k:
            ev.append((t, k))
    if not ev:
        return ""
    ev.sort(key=lambda x: x[0])
    near = [x for x in ev if x[1] == "sleep" and abs((x[0] - anchor).total_seconds()) <= win]
    if not near:
        return ""
    sleep = min(near, key=lambda x: abs((x[0] - anchor).total_seconds()))
    # 取窗口内**最后**一次唤醒：机器可能睡醒再睡（RTC 冻住时 107 会给出偏早的假时刻）
    wakes = [x[0] for x in ev if x[1] == "wake" and x[0] > sleep[0]
             and (x[0] - sleep[0]).total_seconds() <= win]
    wake = max(wakes) if wakes else None

    def _hm(d):
        return d.strftime("%H:%M:%S")

    if wake is not None:
        mins = int(max(0, (wake - sleep[0]).total_seconds()) // 60)
        seg = str(ic.get("power_pair") or "{sleep} 进入睡眠 → {wake} 恢复（停摆 {mins} 分钟）").format(
            sleep=_hm(sleep[0]), wake=_hm(wake), mins=mins)
    else:
        seg = str(ic.get("power_sleep_only") or "{sleep} 进入睡眠").format(sleep=_hm(sleep[0]))
    req = [x for x in ev if x[1] == "request" and 0 <= (sleep[0] - x[0]).total_seconds() <= 300]
    if req:
        seg = str(ic.get("power_request") or "{ts} 有程序请求睡眠，").format(ts=_hm(req[-1][0])) + seg
    return str(ic.get("power_hint") or "{events}").format(events=seg)


# ── ★2026-10-17 R353：「本夜已补跑 N 次」角标 ─────────────────────────────────
def _retry_badge(cfg: dict):
    """读 `scripts/daily_retry.py` 的状态文件，拼出"本夜补跑"角标（页面零硬编码）。

    业主原文：「页面目前靠「· 补跑」标签体现"被补跑修好"，尚未加「本夜已补跑 N 次」角标」。
    唯一数据源 = 补跑器**每次运行**都写的那份 `logs/daily_retry_state.json`（R353 起"无需补跑"也落盘，
    否则最常见的结局反而看不见）；这里只做「读状态 + 套模板」，不推测、不编造。
    `outcome` → 模板：done / wait / repaired / pending / capped（缺文件/坏 JSON ⇒ no_state）。
    """
    rb = (cfg or {}).get("retry_badge") or {}
    if not rb or not bool(rb.get("enabled", True)):
        return None
    levels = rb.get("levels") or {}

    def _tpl(key: str) -> str:
        return str(rb.get(key) or "")

    def _fill(tpl: str, **kw) -> str:
        try:
            return tpl.format(**kw)
        except Exception:                                          # noqa: BLE001
            return tpl

    out = {"n": 0, "max_attempts": 0, "outcome": "no_state", "why": "", "text": "",
           "level": str(levels.get("no_state") or "dim"), "night": "", "last_ts": "",
           "state_path": "", "task": str(rb.get("task") or ""),
           "attach": [str(x) for x in (rb.get("attach_tasks") or [])], "row_text": ""}
    obj = None
    try:
        p = Path(str(rb.get("state_path") or "logs/daily_retry_state.json"))
        if not p.is_absolute():
            p = BASE / p
        out["state_path"] = str(p)
        with open(p, encoding="utf-8-sig") as fp:
            obj = json.load(fp)
    except Exception:                                              # noqa: BLE001
        obj = None

    if not isinstance(obj, dict) or not obj:
        out["text"] = _tpl("no_state_text")
        return out
    for src, dst in (("attempts", "n"), ("max_attempts", "max_attempts")):
        try:
            out[dst] = max(0, int(obj.get(src) or 0))
        except (TypeError, ValueError):
            out[dst] = 0
    oc = str(obj.get("outcome") or "").strip()
    if oc not in ("done", "wait", "repaired", "pending", "capped"):
        oc = "pending" if out["n"] > 0 else "done"
    out["outcome"] = oc
    out["why"] = str(obj.get("last_why") or "")
    out["night"] = str(obj.get("night") or "")
    out["last_ts"] = str(obj.get("last_ts") or "")
    out["text"] = _fill(_tpl(oc + "_text"), n=out["n"], max=out["max_attempts"], why=out["why"])
    out["level"] = str(levels.get(oc) or "dim")
    if out["n"] > 0:
        out["row_text"] = _fill(_tpl("row_text"), n=out["n"], max=out["max_attempts"])
    return out


def _tk_live(name: str, cfg: dict, running: bool) -> dict:
    """「此刻到哪一步了」——读 data/task_run.py 落的运行中进度（★2026-10-23 R360）。

    为什么单独一份：台账只有 start/end 两条事件，跑着的那几十分钟里页面只能显示"运行中"，
    答不出"第几步 / 最近在下载什么 / 已跑多久"。窗口被 `console.mode` 隐藏之后（高频巡检），
    这份进度就是业主看进展的**主通道**，所以必须有，且必须与窗口里的标题同源。

    只读、绝不 500：文件缺失 / 损坏 / 写者已退出 ⇒ `{}`（页面回落到原来的"运行中"）。
    新鲜度：写者每 `console.live_sec` 秒刷新一次；超过 `max(60s, 10×live_sec)` 没动 ⇒ 视作
    陈旧（进程被睡眠收回/卡死），不给"假的进行中"。
    """
    if not running:
        return {}
    try:
        from data.task_run import live_snapshot
        snap = live_snapshot(name, cfg) or {}
    except Exception:                                              # noqa: BLE001
        return {}
    if not snap or str(snap.get("phase") or "") != "start":
        return {}
    ccfg = (cfg.get("console") or {}) if isinstance(cfg, dict) else {}
    try:
        live_sec = float(ccfg.get("live_sec") or 3)
    except (TypeError, ValueError):
        live_sec = 3.0
    max_age = max(60.0, live_sec * 10)
    try:
        age = (datetime.now()
               - datetime.strptime(str(snap.get("updated") or "")[:19], "%Y-%m-%d %H:%M:%S")
               ).total_seconds()
    except Exception:                                              # noqa: BLE001
        return {}
    if age > max_age or age < -60:
        return {}
    snap["age_s"] = round(age, 1)
    # ★R361：步骤时间线（详情弹窗逐行显示）也随行下发；只保留尾部、只留页面需要的键。
    if isinstance(snap.get("steps"), list):
        snap["steps"] = [s for s in snap["steps"][-80:] if isinstance(s, dict)]
    return snap


def _step_fail_reason(log_rel: str, step: str) -> str:
    """从日链日志尾部找「✗ <step> 失败 (exit=N, Xs) | 原因…」里的原因（只读 400KB 尾部）。"""
    try:
        if not log_rel:
            return ""
        p = Path(log_rel)
        if not p.is_absolute():
            p = BASE / log_rel
        if not p.is_file():
            return ""
        with open(p, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 400_000))
            txt = fh.read().decode("utf-8", "replace")
        best = ""
        for ln in txt.splitlines():
            if "✗" in ln and step in ln:
                if " | " in ln:
                    best = ln.split(" | ", 1)[1].strip()
                else:
                    best = ln.strip()
        return _clean_issue_tail(best)[:180]
    except Exception:                                                # noqa: BLE001
        return ""


def _clean_issue_tail(tail: str) -> str:
    """把台账 tail 洗成人话：去掉时间戳/分隔符/摘要噪声，优先抽最后一条真正的错误。

    ★2026-11-27 业主报障：清单里 `refill:dividend` 的原因显示成
    `026-11-23', 32), ('2026-11-21', 2)] …`（从日期清单中间截断的天书）。
    两条清洗规则：① 先整段去掉 `近期日：[…]`（那是明细，不是原因）；
    ② 有脚本自报的 `== 完成 … ==` 摘要时优先用它（rc=6 的 tail 里只有这段是人话）。
    """
    import re as _re
    s = str(tail or "").replace("\n", " ")
    # ① 日期清单噪声：`近期日：[('2026-11-26', 20), ...]` ⇒ 整段删除（先删再截断，避免半截元组）
    s = _re.sub(r"近期日\s*[：:]\s*\[[^\]]*\]?", " ", s)
    # ② 优先取最后一组 `== 完成 … ==` 摘要（脚本收尾行；没有则保留原文继续洗）
    _sums = _re.findall(r"==+\s*([^=]{4,}?)\s*==+", s)
    if _sums:
        s = _sums[-1]
    s = _re.sub(r"\[?\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\]?", " ", s)
    s = s.replace("|", " ").replace("｜", " ")
    s = _re.sub(r"\s+", " ", s).strip(" :;,-")
    # ③ 行首的「[失败]」「失败]」标签残片：外层文案已写「失败 rc=N：」，这里只留原因本体
    s = _re.sub(r"^[\[\(【]\s*(?:失败|错误|异常)\s*[\]\)】]\s*[：:]?\s*", "", s)
    s = s.strip(" :;,-[]()'\"")
    m = _re.findall(r"[A-Za-z_.]+(?:Error|Exception): [^|]{0,160}", s)
    if m:
        return m[-1].strip()[:180]
    for kw in ("失败", "错误", "超时", "KeyError", "locked", "Cannot", "No such"):
        i = s.rfind(kw)
        if i >= 0:
            return s[i:i + 180].strip()
    # 无明确错误关键词：太短（如只剩时间戳/单个字母）就当没有；否则保留尾部 120 字
    s = s.strip()
    return s[-120:] if len(s) >= 12 else ""


def _task_issues(rows: list, lookback_h: int = 48) -> dict:
    """★2026-11-19：任务页「运行问题清单」——把日志里失败/部分完成/跳过/错过**单独罗列**。

    业主诉求：「运行任务过程中，对应的日志显示有失败的、运行不顺畅、自动跳过的相关任务中的
    部分内容，在数据—任务中找一处单独罗列对应的日志显示失败的部分。支持手动触发。」

    数据源（只读，全部真实记录，不编造）：
      · `logs/pipeline_run_latest.json`：failed_steps / partial_steps / soft_failed_steps / skipped_steps
      · `logs/task_runs.jsonl`：近 lookback_h 小时内 rc≠0 的运行（rc=6 部分完成 / rc=124 超时 / 其它失败）
      · 任务行自身：missed（错过）、degraded（rc=0 但输出有 [FAIL]）、last_interrupt（休眠打断）、stale（久未运行）
    每条给 `trigger`（可手动触发的任务名；管线步骤→LWQuant-DailyPipeline），供页面「手动触发」。
    """
    from datetime import timedelta
    items = []
    seen = set()

    def add(level, task, step, ts, reason, log=""):
        key = (level, task, step, (ts or "")[:16], (reason or "")[:60])
        if key in seen:
            return
        seen.add(key)
        items.append({"level": level, "task": task, "step": step, "ts": ts or "",
                      "reason": reason or "", "log": log or ""})

    names = {str(r.get("name") or "") for r in rows}
    manual_ok = {str(r.get("name") or ""): bool(r.get("manual_allowed")) for r in rows}
    # 各任务最近一次成功的时刻（用于把"修好后仍在窗口内的历史失败"标成已恢复）
    last_ok_map = {str(r.get("name") or ""): str(r.get("last_ts") or "")
                   for r in rows if r.get("last_ok")}

    # ① 最近一轮日链的步骤级结果
    try:
        pj = BASE / "logs" / "pipeline_run_latest.json"
        if pj.is_file():
            d = json.loads(pj.read_text(encoding="utf-8"))
            ts = str(d.get("finished") or d.get("started") or "")
            log = str(d.get("log_file") or "")
            for st in (d.get("failed_steps") or []):
                # ★2026-11-19：从日链日志里把该步骤的**真实失败行**抽出来（"见日志尾部"对业主没信息量）
                _why = _step_fail_reason(log, str(st)) or "步骤失败（见日志）"
                add("bad", "LWQuant-DailyPipeline", str(st), ts, _why, log)
            for st in (d.get("partial_steps") or []):
                add("partial", "LWQuant-DailyPipeline", str(st), ts, "部分完成（rc=6，下轮继续）", log)
            for st in (d.get("soft_failed_steps") or []):
                add("warn", "LWQuant-DailyPipeline", str(st), ts, "soft 步骤失败（不判整链失败）", log)
            for st in (d.get("skipped_steps") or []):
                add("skip", "LWQuant-DailyPipeline", str(st), ts, "本轮跳过（设计内/环境不适用）", log)
    except Exception:                                                # noqa: BLE001
        pass

    # ② 近 48h 台账里 rc≠0 的运行
    # ★2026-11-27：同时记下**每个 name 最近一次成功（rc=0）**——`refill:<key>` 是台账里的伪任务，
    #   不在 config/tasks.yaml 的 rows 里，此前既拿不到「已恢复」判据、也拿不到重跑通道 ⇒
    #   「21:30 已补跑成功的 gbbq，19:32 的失败仍挂在未恢复里」（业主截图）。台账是唯一共同真源。
    ledger_ok: dict = {}
    try:
        import glob as _glob
        p = BASE / "logs" / "task_runs.jsonl"
        if p.is_file():
            cut = datetime.now() - timedelta(hours=lookback_h)
            for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()[-4000:]:
                try:
                    r = json.loads(ln)
                except Exception:                                    # noqa: BLE001
                    continue
                if str(r.get("phase")) != "end":
                    continue
                rc = r.get("rc")
                try:
                    rc = int(rc)
                except Exception:                                    # noqa: BLE001
                    continue
                if rc in (0, 6):
                    # ★2026-12-03 R732：rc=6（设计内部分完成，下轮继续）也是"这一次跑成了"的
                    #   证据 —— 它证明任务本身能跑、只有少数上游域没数据。若只认 rc==0，
                    #   `LWQuant-DatasourceUpdate` 这种常态 rc=6 的任务，其历史红字会**永远**
                    #   不判"已恢复"（实测 12-02 的 7 条在 13:02 整轮 72/72 完成后仍挂着）。
                    #   注意 rc=6 不 `continue`：它自己仍以 partial 条目出现（本轮的部分完成
                    #   必须可见），只是可用来把**更早**的问题标成已恢复。
                    _nm_ok = str(r.get("name") or "")
                    _ts_ok = str(r.get("ts") or "")
                    if _nm_ok and _ts_ok > ledger_ok.get(_nm_ok, ""):
                        ledger_ok[_nm_ok] = _ts_ok
                    if rc == 0:
                        continue
                ts = str(r.get("ts") or "")
                try:
                    if datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S") < cut:
                        continue
                except Exception:                                    # noqa: BLE001
                    pass
                lvl = "partial" if rc == 6 else ("warn" if rc == 124 else "bad")
                if rc == 124:
                    why = "被系统打断（休眠/关机，rc=124）；不是任务失败，醒来后补跑即可"
                elif rc == 6:
                    why = "部分完成（rc=6，下轮继续）"
                else:
                    why = "失败 rc=%d" % rc
                # ★2026-11-19：台账 tail 常是日链的"运行记录: …dedup_steps=…"长串（截 120 字后断在半句），
                #   业主看到的就是 `失败 rc=1：stock-data 源）（已由…` 这种天书。这里把整段汇总噪声切掉，
                #   只保留真正有信息量的前缀；切完为空就退回"步骤失败（见日志）"。
                tail = str(r.get("tail") or "").replace("\n", " ")
                for _mk in (" 运行记录:", " dedup_steps=", " skipped_steps=", " partial_steps=",
                            " soft_failed_steps=", " reason="):
                    if _mk in tail:
                        tail = tail.split(_mk)[0]
                tail = _clean_issue_tail(tail)
                # ★2026-11-19：打断（rc=124）不附 tail（那多半是上一个正常步骤的输出，误导）；
                #   设计内跳过（"本轮不适用"）也不算失败原因。
                if rc == 124 or "本轮不适用" in tail or tail.startswith("⊘"):
                    tail = ""
                if tail.startswith("失败 rc=") or not tail:
                    tail = ""
                add(lvl, str(r.get("name") or ""), "", ts, why + (("：" + tail) if tail else ""),
                    str(r.get("log") or ""))
    except Exception:                                                # noqa: BLE001
        pass

    # ③ 任务行自身的异常标记
    for r in rows:
        nm = str(r.get("name") or "")
        if nm not in names:
            continue
        if int(r.get("missed") or 0) > 0:
            _mn = int(r.get("missed") or 0)
            _txt = str(r.get("missed_text") or ("本日错过 %s 个时点" % _mn))
            if _mn >= 8:
                _txt = "本日 %d 个时点未运行（多为机器休眠/停机期间，非任务失败；可一键补跑）" % _mn
            add("missed", nm, "", str(r.get("last_ts") or ""), _txt)
        if r.get("degraded"):
            add("warn", nm, "", str(r.get("last_ts") or ""),
                str(r.get("last_reason") or "rc=0 但输出里有失败项"))
        if r.get("last_interrupt"):
            add("warn", nm, "", str(r.get("last_ts") or ""), "本日运行被系统打断（休眠/关机）")
        if r.get("stale"):
            add("info", nm, "", str(r.get("last_ts") or ""), "超过刷新窗口未运行")

    order = {"bad": 0, "partial": 1, "warn": 2, "missed": 3, "skip": 4, "info": 5}
    items.sort(key=lambda x: (order.get(x["level"], 9), x["ts"]), reverse=False)
    # ★2026-11-19：同一 task+ts 若已有**步骤级**条目，就不再列运行级条目（步骤级更可读、指向具体步骤）
    _step_keys = {(it["task"], it["ts"][:16]) for it in items if it["step"]}
    items = [it for it in items
             if it["step"] or (it["task"], it["ts"][:16]) not in _step_keys]
    # 补下载伪任务（refill:<key>）：24h 前的旧记录不再进清单（避免"refill:dividend 部分完成"这类历史噪音）
    _cut24 = (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    items = [it for it in items
             if not str(it["task"]).startswith("refill:") or str(it["ts"]) >= _cut24]
    # ★2026-11-27：refill:<key> 的重跑通道与运行态（refill_info 与补下载写端点同一口径）
    def _refill_running(_name: str) -> bool:
        try:
            from data import task_runs as _tr_r
            return bool(_tr_r.is_running(_name))
        except Exception:                                            # noqa: BLE001
            return False

    for it in items:
        t = it["task"]
        # trigger = 该任务在清单里（可派发）；can_trigger = 当前允许（未在跑/未禁用）⇒ 页面据此置灰
        it["trigger"] = t if t in names else ""
        it["can_trigger"] = bool(it["trigger"] and manual_ok.get(t))
        # ★2026-11-27：refill 伪任务不在任务清单里 ⇒ 不能走 /api/task_trigger；
        #   但补下载端点 /api/live/lake_refill 认识这个 key，页面据此渲染「重跑」。
        it["refill"] = ""
        it["can_refill"] = False
        if t.startswith("refill:"):
            _key = t.split(":", 1)[1]
            _ri = refill_info(_key)
            it["refill"] = _key
            it["can_refill"] = bool(_ri.get("available")) and not _refill_running(t)
            if not _ri.get("available"):
                it["refill_reason"] = _ri.get("reason") or ""
        # ★2026-11-19：把"修好之后仍留在 48h 窗口内的历史失败"标成已恢复（页面默认隐藏、可展开）。
        #   判据：该任务最近一次**成功**的时间晚于这条问题的时间（同一台账口径，不猜）。
        #   台账成功时刻同时覆盖 refill:<key>（任务行里没有它们，last_ok_map 永远取不到）。
        _ok_ts = max([x for x in (last_ok_map.get(t), ledger_ok.get(t)) if x] or [""])
        # ★2026-12-03 R731：DailyRetry 的 rc=0 只表示"本轮决定结束"，**不能**拿它判"上游修好"；
        #   但它失败的原因永远是"日链没成功" ⇒ **日链后来又成功了**就说明这次补跑要解决的问题
        #   已经过去（业主截图里 5 条 DailyRetry 红字在日链修好后仍挂 48 小时，纯噪音）。
        if t == "LWQuant-DailyRetry":
            _ok_ts = max([x for x in (_ok_ts,
                                      ledger_ok.get("LWQuant-DailyPipeline"),
                                      last_ok_map.get("LWQuant-DailyPipeline")) if x] or [""])
        it["resolved"] = bool(_ok_ts and it["ts"] and _ok_ts > str(it["ts"])
                              and it["level"] in ("bad", "partial", "warn", "missed"))
        # DailyRetry 的失败多为"上游日链未成功"的派生项，单独标注，避免被当成另一个独立故障
        it["derived"] = bool(t == "LWQuant-DailyRetry")
    cnt, ocnt = {}, {}
    for it in items:
        cnt[it["level"]] = cnt.get(it["level"], 0) + 1
        if not it.get("resolved"):
            ocnt[it["level"]] = ocnt.get(it["level"], 0) + 1
    n_open = sum(1 for it in items if not it.get("resolved"))
    n_res = sum(1 for it in items if it.get("resolved"))
    # ★一键触发用的**去重任务清单**：只含"仍有未恢复问题"且当前可触发的任务（保持出现顺序）
    trig, seen_t = [], set()
    for it in items:
        if it.get("can_trigger") and not it.get("resolved") and it["task"] not in seen_t:
            seen_t.add(it["task"])
            trig.append(it["task"])
    return {"n": len(items), "counts": cnt, "open_counts": ocnt, "items": items[:40],
            "trigger_tasks": trig, "open": n_open, "resolved": n_res,
            "note": "来源：pipeline_run_latest.json + task_runs.jsonl（近 %dh）+ 任务行状态；"
                    "「已恢复」= 该任务最近一次成功晚于该问题时间（默认隐藏）；"
                    "「手动触发」仅在任务允许手动触发时可用；refill:<key> 的「重跑」走补下载端点"
                    % lookback_h}


def live_task_console() -> dict:
    """「任务」页数据（只读）。返回 rows = 每个定时任务一行（列/文案由配置下发）。

    ★**绝不 500**：整函数 try/except，异常一律写 `out["error"]`。
    """
    out: dict = {"ok": False, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        from data import sched_tasks as _st
        from data import task_runs as _tr
        from data import task_schedule as _ts

        cfg = _tr.config()
        disp = cfg.get("display") or {}
        cols = [str(c) for c in (disp.get("columns") or [])]
        labels = {str(k): str(v) for k, v in (disp.get("labels") or {}).items()}
        prog = cfg.get("progress") or {}
        man = cfg.get("manual") or {}
        try:
            grace = int(prog.get("grace_sec", 900))
        except (TypeError, ValueError):
            grace = 900
        try:
            fresh = int(prog.get("fresh_run_sec", 7200))
        except (TypeError, ValueError):
            fresh = 7200
        try:
            refresh = max(5, int(disp.get("refresh_sec", 30)))
        except (TypeError, ValueError):
            refresh = 30
        allow = [str(x) for x in (man.get("allowlist") or [])]
        man_on = bool(man.get("enabled", True))
        rlabels = {str(k): str(v) for k, v in (cfg.get("result_labels") or {}).items()}
        # ★「最近一次」列的人话文案（★2026-10-09 业主报障「显示 rc=1 · manual」）——来源/结果/失败原因
        #   一律走配置，页面零硬编码（见 config/task_console.yaml::last_result）。
        lres = cfg.get("last_result") or {}
        src_labels = {str(k): str(v) for k, v in (lres.get("source_labels") or {}).items()}
        ok_text = str(lres.get("ok_text") or "成功")
        fail_text = str(lres.get("fail_text") or "失败")
        never_text = str(lres.get("never_text") or "尚未运行")
        # ★R797：设计内跳过（非交易日/非交易时段）≠ 失败也 ≠「成功」——rc=0 但给单独文案
        skip_text = str(lres.get("skip_text") or "跳过（非交易日/非交易时段）")
        fail_reasons = list(lres.get("fail_reasons") or [])
        # ★2026-10-13 R344：外部中断（机器睡眠/关机 ⇒ 系统收回进程）的文案 + 电源取证配置
        icfg = lres.get("interrupt") or {}
        pcfg = cfg.get("power_events") or {}
        i_reason_t = str(icfg.get("reason_text") or "")

        now = datetime.now()
        today = now.date()
        runs = _tr.summary(now)
        # ★2026-10-10：`summary()` 只聚**今日** ⇒ 跨零点后「最近一次」会丢（当日台账为空）。
        #   这里另取一份**跨日**台账末条（last_ends），仅用于「最近一次」列的回落，不影响进度口径。
        try:
            led_last = _tr.last_ends()
        except Exception:                                          # noqa: BLE001
            led_last = {}
        probe = _tk_probe()
        ptasks = probe.get("tasks") or {}
        try:
            pstate = _tk_state()
        except Exception:                                          # noqa: BLE001
            pstate = {"available": False, "detail": []}
        smap = {str(d.get("name")): str(d.get("state")) for d in (pstate.get("detail") or [])}
        # ★2026-10-17 R353：「本夜已补跑 N 次」角标（数据源 = scripts/daily_retry.py 每次运行都写的状态文件）
        rbadge = _retry_badge(cfg)
        # ★2026-10-10 业主报障「LWQuant-DevDriver 已禁用」：display.disabled_hint 是**通用**说明，
        #   答不出"这个任务为什么被禁用"、也点不到具体命令。熔断的唯一生产者是 dev_auto.py
        #   （写 logs/breaker_state.json；新版带 task 字段，旧版没写 ⇒ 用 display.breaker_task 兜底归属）
        #   ⇒ 这里只读地把它取出来，逐行给出 disabled_reason（为什么）+ disabled_fix（怎么恢复）。
        brk: dict = {}
        try:
            _bp = str(disp.get("breaker_state") or "")
            if _bp:
                _bpth = Path(_bp)
                if not _bpth.is_absolute():
                    _bpth = BASE / _bpth
                if _bpth.is_file():
                    brk = json.loads(_bpth.read_text(encoding="utf-8")) or {}
        except Exception:                                          # noqa: BLE001
            brk = {}
        brk_on = brk.get("breaker") is True
        brk_task = str(brk.get("task") or disp.get("breaker_task") or "")
        brk_at = str(brk.get("at") or "?")
        brk_reason = str(brk.get("reason") or "?")
        _dr_t = str(disp.get("disabled_reason_text") or "")
        _df_t = str(disp.get("disabled_fix_text") or "")

        rows, summ = [], {"total": 0, "done": 0, "partial": 0, "missed": 0,
                          "pending": 0, "running": 0, "disabled": 0}
        for t in _st.tasks():
            name = str(t.get("name") or "")
            if not name:
                continue
            sc = t.get("schedule") or {}
            due = _ts.due_so_far(sc, now)
            s = runs.get(name) or {}
            done = int(s.get("done") or 0)
            failed = int(s.get("failed") or 0)
            running = bool(s.get("running"))
            p = ptasks.get(name) or {}
            os_last = str(p.get("last") or "")
            os_dt = _st.parse_sched_dt(os_last)
            os_code = _st.result_code(p.get("result"))
            os_ran_today = bool(os_dt and os_dt.date() == today)
            # ★R340（2026-10-10 全页审计）：「跑过」≠「成功」。计划任务回读只能证明**启动过**，
            #   其 Last Result 非 0（实测 LWQuant-AdataHotRank：台账 done=0/failed=1、回读 rc=1）
            #   时若仍给 +1，就会把一次失败渲染成「已完成 100%」——与页面自述口径直接冲突
            #   （页脚：进度 100% = 今天该跑的时点都跑过了；跑过但失败属「已错过」）。
            #   267009 = SCHED_S_TASK_RUNNING（正在运行）：既不算成功、也不该在这里 -1。
            os_failed = bool(os_ran_today and os_code is not None and os_code not in (0, 267009))
            # 完成数 = 台账条数 ∪ 操作系统"今日跑过且未报错"（后者只给 1 次的下限）
            done_total = max(done, 1 if (os_ran_today and not os_failed) else 0)
            pct = None
            if due > 0:
                pct = int(max(0, min(100, _js_round(100.0 * min(done_total, due) / due))))
            disabled = (smap.get(name) == "disabled")
            if disabled:
                state = "disabled"
            elif running:
                state = "running"
            elif due <= 0:
                state = "pending"
            elif done_total >= due:
                state = "done"
            elif done_total > 0:
                state = "partial"
            elif _ts.missed_slots(sc, now, grace) > 0:
                state = "missed"
            else:
                state = "pending"

            # ★「已禁用」= 不再按计划执行 ⇒ 进度对它没有意义：不下发百分比（页面显示「—」+说明），
            #   否则页面会出现"已禁用却显示 20% 已完成"这种误导（2026-10-09 业主反馈「任务里有一处已禁用」）。
            if disabled:
                pct = None
            # ★2026-10-10：逐行「为什么被禁用 + 怎么恢复」（文案全走配置，页面零硬编码；
            #   配置缺键 ⇒ 下发空串，页面回落到 display.disabled_hint 的通用文案）。
            d_reason, d_fix = "", ""
            if disabled:
                if brk_on and (not brk_task or brk_task == name) and _dr_t:
                    d_reason = _dr_t.replace("{at}", brk_at).replace("{reason}", brk_reason)
                if _df_t:
                    d_fix = _df_t.replace("{name}", name)

            # ★2026-10-10：口径链 = 今日台账（summary.last）→ **跨日台账（last_ends）** →
            #   操作系统口径（schtasks）。中间这层是必需的：本机大量任务由 watcher/手动启动器跑，
            #   计划任务侧恒为 `1999/11/30 0:00:00` + `267011`（从未运行）⇒ 少了它，页面对
            #   "昨晚 23:29 刚跑成功"的任务会写「尚未运行」（跨零点后必现）。
            last = s.get("last") or led_last.get(name) or None
            if last:
                last_ts = str(last.get("ts") or "")
                try:
                    last_rc = int(last.get("rc"))
                except (TypeError, ValueError):
                    last_rc = None
                last_src = str(last.get("source") or "ledger")
                last_label = rlabels.get(str(last_rc), ("rc=%s" % last_rc) if last_rc is not None else "—")
            elif os_dt:
                last_ts = os_dt.strftime("%Y-%m-%d %H:%M:%S")
                last_rc = os_code
                last_src = "scheduled"
                last_label = rlabels.get(str(os_code), ("rc=%s" % os_code) if os_code is not None else "—")
            else:
                last_ts, last_rc, last_src, last_label = "", None, "", "尚未运行"
            # ★2026-10-14 R345：本次运行的输出日志（台账 end 事件的 `log` 字段；计划任务/watcher
            #   由 data/task_run.py 落盘后回填）。用于"原因只能回落"时去日志里找真正的错误行。
            last_log = str((last or {}).get("log") or "")

            # ★2026-10-09 业主报障「LWQuant-AstockSync/Moneyflow 显示 rc=1 · manual」：
            #   裸码+英文 source 对业主没有信息量。这里额外下发三样：结果是否成功、来源中文名、
            #   以及**从 tail 抽出的失败原因**（如「数据库被占用（另一个任务正在写同一张表）」）。
            last_ok = (last_rc == 0)
            # ★R797：台账 `skipped:true` = 设计内跳过（非交易日等），显示「跳过」而不是「成功」
            last_skipped = bool((last or {}).get("skipped")) and last_ok
            last_source_label = src_labels.get(last_src, last_src or "")
            # ★2026-10-13 R344 业主报障的核心：rc 属**外部中断**类（0x40010004 = 系统收回进程）时，
            #   原来的回落链（run_record → 词典 → 「日志末行：」）只会吐出「Deck 守护: 健康」这种
            #   零信息量的行（计划任务拉起的运行没有包装器 stdout 落盘文件）。现在改说"被谁收回"，
            #   并拼上**同期的电源事件证据**（机器何时睡、何时醒、停摆多久）——证据取不到就只留基础
            #   文案（绝不硬凑因果）。
            last_interrupt = bool((not last_ok) and _tr.is_interrupt(last_rc))
            last_reason = ""
            if not last_ok:
                if last_interrupt and i_reason_t:
                    last_reason = i_reason_t.replace("{rc}", "—" if last_rc is None else str(last_rc))
                    try:
                        _evs = _tk_power_events(pcfg).get("events") or []
                        _ph = _tk_power_phrase(last_ts, _evs, icfg, pcfg)
                    except Exception:                               # noqa: BLE001
                        _ph = ""
                    if _ph:
                        last_reason += " ｜ " + _ph
                if not last_reason:
                    last_reason = _tk_fail_reason(str((last or {}).get("tail") or ""),
                                                  fail_reasons, lres,
                                                  today.strftime("%Y%m%d"), last_log)
            if not last_ts:
                last_text = never_text
            else:
                _res = (skip_text if last_skipped
                        else (ok_text if last_ok else (rlabels.get(str(last_rc)) or fail_text)))
                last_text = "%s（rc=%s）" % (_res, "—" if last_rc is None else last_rc)
                if last_source_label:
                    last_text += " · " + last_source_label
                # ★2026-10-10 去重（业主报障「同一段原因显示两遍」）：这里原来还拼了
                #   `"：" + last_reason`，而页面在该单元格里又单独渲染了一次 last_reason
                #   ⇒ 同一段文字出现两条。原因只由 last_reason 承载（红色小字），本行只留
                #   「结果（rc=） · 来源」这类**摘要**。

            # ★2026-10-14 R345：rc=0 的**第二档**语义 —— 退出码为 0，但输出里明说"有东西没做成"。
            #   病史：LWQuant-TickCollect 10 只全部 `[FAIL] ModuleNotFoundError` 却 rc=0，页面那一行
            #   只写「成功（rc=0）」（原因是 R338 定下"成功不渲染原因"），失败信息虽在台账 tail 里
            #   却根本不上屏 ⇒ 取数链坏了整整一夜没人发现。判据从严：只在 last_ok 时数 tail 里的
            #   fail_marker 行数，够 min_fail 才降档；绝不触碰非零码（那些有自己的失败文案链）。
            degraded, degraded_n = False, 0
            if last_ok and last_ts:
                _dcfg = lres.get("degraded") or {}
                if _dcfg.get("enabled", True):
                    _mk = str(_dcfg.get("fail_marker") or "[FAIL]")
                    try:
                        _mn = max(1, int(_dcfg.get("min_fail") or 1))
                    except (TypeError, ValueError):
                        _mn = 1
                    _tail_s = str((last or {}).get("tail") or "")
                    _n = _tail_s.count(_mk) if _mk else 0
                    if _mk and _n >= _mn:
                        degraded, degraded_n = True, _n
                        _sample = ""
                        for _seg in _tail_s.split(" | "):
                            if _mk in _seg:
                                _sample = _seg.strip()
                        try:
                            _smax = max(1, int(_dcfg.get("sample_max") or 100))
                        except (TypeError, ValueError):
                            _smax = 100
                        _tmpl = str(_dcfg.get("reason") or "")
                        if _tmpl and not last_reason:
                            last_reason = _tmpl.replace("{n}", str(_n)).replace(
                                "{sample}", _sample[:_smax])
                        _lbl = str(_dcfg.get("label") or "")
                        if _lbl:
                            last_label = _lbl
                            last_text = "%s（rc=%s）" % (_lbl, "—" if last_rc is None else last_rc)
                            if last_source_label:
                                last_text += " · " + last_source_label

            nxt = _st.parse_sched_dt(p.get("next"))
            next_label = nxt.strftime("%Y-%m-%d %H:%M") if nxt else ""
            if not next_label:
                ns = _ts.next_slot(sc, now)
                next_label = ("%s %s" % (ns["date"], ns["time"])) if ns else ""

            # ★R340：missed 先算（stale 要拿它当门控），而且必须**与 state 同口径** ——
            #   state 判 missed 用的是 `missed_slots(sc, now, grace)`（含宽限期），
            #   而 missed 原实现只算 `due - done_total` ⇒ 宽限期内同一行会同时写「未到点」
            #   与「本日到点没跑（1 个时点）」（实测 LWQuant-FactorPoolPublish 19:50 /
            #   LWQuant-FactorCorr 19:55，20:01 抓取时两者都还在 900s 宽限内）。
            #   一个时点都没过宽限期 ⇒ 本日无"错过"可言，计数归零（门户胶囊同源受益）。
            missed = 0 if disabled else max(0, due - done_total)
            if missed and _ts.missed_slots(sc, now, grace) <= 0:
                missed = 0
            # ★R340：计划任务回读里"跑过但失败"也算跑过了 ⇒ missed_text 必须按这个口径选
            #   （否则只有回读记录的失败行会被说成"到点没跑"，而它其实跑过）。
            failed_for_text = failed + (1 if os_failed else 0)
            # ★2026-10-13 R344：第三种说法 —— 今日失败**全部**是"被系统外部收回"（机器睡眠/关机）
            #   时，说"跑过但没成功"会诱人去查任务 bug；这类中断不是任务失败，得说清是谁打断的。
            ext_for_text = int(s.get("failed_ext") or 0) + (1 if (os_failed and _tr.is_interrupt(os_code)) else 0)
            missed_text = ""
            _mt_is_interrupt = False
            if missed:
                if failed_for_text > 0 and ext_for_text >= failed_for_text:
                    _mt_is_interrupt = True
                    _mtpl = str(prog.get("missed_interrupted_text") or "") \
                        or str(prog.get("missed_failed_text") or "")
                elif failed_for_text > 0:
                    _mtpl = str(prog.get("missed_failed_text") or "")
                else:
                    _mtpl = str(prog.get("missed_no_run_text") or "")
                if _mtpl:
                    missed_text = _mtpl.replace("{n}", str(missed))

            # ★2026-10-13 R344：本日被系统收回过几次（即便随后手动补跑成功、missed 已归零）⇒
            #   不能因为"进度 100%"就把"今天被系统打断过"从页面上抹掉；最近一次本身就是中断时
            #   由 last_reason 说全（含电源证据），这里只在"另有别次中断"时补一句，同一件事不说两遍。
            interrupt_note = ""
            _i_today = str(icfg.get("today_text") or "")
            _ext_n = int(s.get("failed_ext") or 0)
            if _i_today and _ext_n > 0 and not last_interrupt and not _mt_is_interrupt:
                interrupt_note = _i_today.replace("{n}", str(_ext_n))

            stale = False
            # ★2026-10-10：跨日回落之后，"超过刷新窗口"必须**有到点时点**才成立 —— 否则
            #   每个任务在凌晨都会挂一个 ⚠（昨晚刚跑过、今天的时点还没到）。已禁用行同理不警示。
            # ★R340：还要**真有过错过的时点**（missed>0）。固定 2h 窗口对日更任务根本立不住：
            #   17:30 跑成功后整晚都 >2h ⇒ 实测 18/30 行挂 ⚠（大量 state=done），
            #   警示被噪声淹没就等于没有警示。口径与「已错过」同一把尺：有欠账才谈时效。
            # ★2026-10-13 R344：**正在运行的行不该挂"已超过刷新窗口"** —— 业主报障时这行的
            #   last_ts 还停在 18:22（被杀那一轮），而 21:00:46 的手动补跑正在进行（state=running）
            #   ⇒ 同一行同时写「运行中」与「⚠ 已超过刷新窗口」，自相矛盾（页面在跑，警告说数据旧）。
            #   正在跑 ⇒ 时效由 running 表达，警示无意义。
            if last_ts and due > 0 and not disabled and not running and missed > 0:
                try:
                    stale = (now - datetime.strptime(last_ts[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() > fresh
                except Exception:                                  # noqa: BLE001
                    stale = False

            # ★2026-10-23 R360：运行中进度（任务名/第几步/最近一行/已用时）——
            #   窗口被隐藏的巡检也要能看见"到什么进度了"；非运行态 ⇒ 空 dict（页面不渲染）。
            live = _tk_live(name, cfg, running)
            row = {
                "name": name,
                "desc": str(t.get("desc") or ""),
                "script": str(t.get("script") or ""),
                "schedule": _ts.schedule_text(sc),
                "schedule_kind": str(sc.get("kind") or ""),
                "slots_today": len(_ts.slot_labels(sc)),
                "due": due,
                "done": done_total,
                "done_ledger": done,
                "failed": failed,
                "missed": missed,
                "missed_text": missed_text,
                "interrupt_note": interrupt_note,
                "progress_pct": pct,
                "progress_text": ("—" if pct is None else "%d%%" % pct),
                "state": state,
                "state_text": _tk_state_text(state),
                "disabled": disabled,
                "disabled_reason": d_reason,
                "disabled_fix": d_fix,
                "running": running,
                # ★R360：运行中实时进度（文本由 data/task_run.py 按配置模板生成，页面零硬编码）
                "live": live,
                "live_text": str(live.get("text") or ""),
                "last_ts": last_ts,
                "last_rc": last_rc,
                "last_source": last_src,
                "last_label": last_label,
                "last_ok": last_ok,
                "last_source_label": last_source_label,
                "last_reason": last_reason,
                # ★2026-10-13 R344：外部中断标记（页面据此把原因渲染成琥珀色，与红色"任务失败"区分）
                "last_interrupt": last_interrupt,
                # ★2026-10-14 R345：rc=0 但输出里有失败（页面琥珀色 + 渲染原因）/ 本次运行日志路径
                "degraded": degraded,
                "degraded_n": degraded_n,
                "last_log": last_log,
                "last_text": last_text,
                "last_tail": str((last or {}).get("tail") or "")[:200],
                "stale": stale,
                "next_ts": next_label,
                "os_last": os_last,
                "os_result": p.get("result") or "",
                "manual_allowed": bool(man_on and (not allow or name in allow)
                                       and not disabled and not running),
                # ★2026-10-17 R353：「本夜已补跑 N 次」逐行小字（只给配置点名的行；n=0 时不显示）
                "retry_note": ((rbadge or {}).get("row_text") or "")
                               if name in ((rbadge or {}).get("attach") or []) else "",
            }
            if "name" not in cols:
                row = dict(row)
            rows.append(row)
            summ["total"] += 1
            summ[state] = summ.get(state, 0) + 1

        # ★「已错过」里**真正能一键补跑**的条数（页面按钮/门户胶囊据此显示与禁用）。
        #   口径与 start_missed_tasks() 完全一致：同一个 missed_targets()，不另写一份判断。
        summ["missed_runnable"] = len(missed_targets(rows))

        out.update({
            "ok": True,
            "title": str(disp.get("title") or "任务"),
            "subtitle": str(disp.get("subtitle") or ""),
            "columns": cols,
            "labels": labels,
            "notes": [str(x) for x in (disp.get("notes") or [])],
            "empty_text": str(disp.get("empty_text") or "暂无任务"),
            # 「已禁用」行/胶囊的说明文案（配置下发，页面零硬编码）
            "disabled_hint": str(disp.get("disabled_hint") or ""),
            # ★2026-10-10：熔断状态快照（只读；页面/守卫据此解释"为什么被禁用"）
            "breaker": {"on": brk_on, "task": brk_task, "at": brk_at if brk_on else "",
                        "reason": brk_reason if brk_on else ""},
            "refresh_sec": refresh,
            # ★R361：任务详情（步骤时间线 + 日志尾）端点由配置下发，页面零硬编码
            "detail_api": str(((cfg.get("api") or {}).get("detail_path"))
                              or "/api/live/task_detail"),
            "rows": rows,
            "n_tasks": len(rows),
            "summary": summ,
            "progress_metric": str(prog.get("metric") or "passed_slots"),
            "progress_grace_sec": grace,
            "manual": {"enabled": man_on, "allowlist": allow},
            "ledger": _tr.ledger_info(),
            "probe": {"available": bool(probe.get("available")),
                      "reason": str(probe.get("reason") or ""),
                      "schtasks_total": int(probe.get("total") or 0)},
            "sched_state": {"available": bool(pstate.get("available")),
                            "reason": str(pstate.get("reason") or "")},
            # ★2026-10-17 R353：「本夜已补跑 N 次」角标（整页一份；rows 里另给逐行小字 retry_note）
            "retry_badge": rbadge,
        })
        # ★R349：「每日更新数据」分段（按分类 + 手动触发）与任务清单**同一次请求**返回
        #   ⇒ 页面不需要第二个接口、也不会出现"任务清单到了但数据清单还在转"的半截状态。
        #   本段只读且自己吞异常（真出错只返回 error 文案，不影响上面的任务清单）。
        out["daily_update"] = _daily_update_console()
        # ★2026-11-19：运行问题清单（失败/部分完成/跳过/错过，单独罗列 + 可手动触发）
        out["issues"] = _task_issues(rows)
    except Exception as e:                                        # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


def _read_text_tail(path, max_lines: int, max_bytes: int = 65536) -> str:
    """读文本文件尾部（有界字节 + 有界行），坏文件/不存在 ⇒ ""（绝不抛）。"""
    try:
        p = Path(path)
        if not p.is_file():
            return ""
        size = p.stat().st_size
        with open(p, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if max_lines > 0 and len(lines) > max_lines:
            lines = lines[-max_lines:]
        return "\n".join(lines)
    except Exception:                                              # noqa: BLE001
        return ""


def live_task_detail(name, lines=None) -> dict:
    """单任务详情（只读）：**每一步**执行情况 + 本次日志尾（★2026-11-18 R361）。

    业主诉求：「……并在对话框中显示每一步的执行情况」。
    数据源三份，全部只读：
      · `logs/task_live/<名>.json`（`data/task_run.py` 每 `console.live_sec` 秒刷新）
        ⇒ 运行中/最近一次的步骤时间线（`steps`）、第几步、已用时、最近一行；
      · `logs/task_<source>_<名>_<ts>.log`（同一次运行的逐行输出）⇒ 日志尾；
      · 台账 `logs/task_runs.jsonl`（`last_ends`）⇒ 最近一次的 rc/来源/耗时/日志路径。
    绝不 500、绝不触发任务：未知任务/文件缺失/坏 JSON ⇒ `{ok:false, error}` 或空字段。
    """
    out: dict = {"ok": False, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "name": str(name or "")}
    try:
        from data import sched_tasks as _st
        from data import task_runs as _tr
        from data import task_schedule as _ts

        cfg = _tr.config()
        dcfg = cfg.get("detail") or {}
        try:
            max_lines = max(10, min(500, int(lines or dcfg.get("log_lines") or 80)))
        except (TypeError, ValueError):
            max_lines = 80
        t = next((x for x in _st.tasks() if str(x.get("name")) == out["name"]), None)
        if t is None:
            out["error"] = "未知任务：%s" % (out["name"] or "(空)")
            return out

        running = bool(_tr.is_running(out["name"]))
        try:
            from data.task_run import live_snapshot
            snap = live_snapshot(out["name"], cfg) or {}
        except Exception:                                          # noqa: BLE001
            snap = {}
        steps = snap.get("steps") if isinstance(snap.get("steps"), list) else []
        steps = [s for s in steps[-80:] if isinstance(s, dict)]
        last = (_tr.last_ends() or {}).get(out["name"]) or {}

        log_rel = str(snap.get("log") or last.get("log") or "")
        tail = ""
        if log_rel:
            lp = Path(log_rel)
            tail = _read_text_tail(lp if lp.is_absolute() else (BASE / lp), max_lines)

        age = None
        try:
            age = (datetime.now()
                   - datetime.strptime(str(snap.get("updated") or "")[:19],
                                       "%Y-%m-%d %H:%M:%S")).total_seconds()
        except Exception:                                          # noqa: BLE001
            age = None
        try:
            refresh = max(2, int(dcfg.get("refresh_sec") or 3))
        except (TypeError, ValueError):
            refresh = 3
        labels = {str(k): str(v) for k, v in (dcfg.get("labels") or {}).items()}

        out.update({
            "ok": True,
            "desc": str(t.get("desc") or ""),
            "script": str(t.get("script") or ""),
            "args": [str(a) for a in (t.get("args") or [])],
            "schedule": _ts.schedule_text(t.get("schedule") or {}),
            "running": running,
            "phase": str(snap.get("phase") or ""),
            "text": str(snap.get("text") or ""),
            "updated": str(snap.get("updated") or ""),
            "elapsed_s": snap.get("elapsed_s"),
            "step_no": int(snap.get("step_no") or 0),
            "steps_done": int(snap.get("steps_done") or 0),
            "steps_failed": int(snap.get("steps_failed") or 0),
            "last_line": str(snap.get("last_line") or ""),
            "steps": steps,
            "snap_age_s": (round(age, 1) if age is not None else None),
            "log_path": log_rel,
            "log_tail": tail,
            "last": {k: last.get(k) for k in ("ts", "rc", "source", "dur_s", "log", "tail")
                     if last.get(k) is not None},
            "detail": {"title": str(dcfg.get("title") or "任务详情"),
                       "subtitle": str(dcfg.get("subtitle") or ""),
                       "refresh_sec": refresh, "labels": labels},
        })
    except Exception as e:                                         # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


def start_task(name: str) -> dict:
    """手动触发一个定时任务（**写端点**）。只做校验 + 后台拉起 `data/task_run.py`，不等它跑完。

    ★校验链（缺一不可）：manual.enabled → 任务在清单内 → 在 allowlist 内 → 不在跑 → 脚本存在。
    ★子进程与 Deck 解耦（Windows: DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP），
      输出重定向到 `logs/task_manual_<名字>_<时间戳>.log`；台账由 task_run.py 落。
    """
    out: dict = {"ok": False, "name": str(name or ""),
                 "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        import subprocess as _sp
        from data import sched_tasks as _st
        from data import task_runs as _tr

        cfg = _tr.config()
        man = cfg.get("manual") or {}
        if not bool(man.get("enabled", True)):
            out["error"] = "手动触发已关闭（config/task_console.yaml::manual.enabled=false）"
            return out
        allow = [str(x) for x in (man.get("allowlist") or [])]
        t = next((x for x in _st.tasks() if str(x.get("name")) == out["name"]), None)
        if t is None:
            out["error"] = "未知任务：%s" % out["name"]
            return out
        if allow and out["name"] not in allow:
            out["error"] = "该任务不在 manual.allowlist 内"
            return out
        if _tr.is_running(out["name"]):
            out["error"] = "任务正在运行，未重复触发（%s）" % _tr.lock_path(out["name"])
            return out
        script = _st.script_path(t)
        if not script.exists():
            out["error"] = "脚本不存在：%s" % script
            return out
        runner = BASE / "data" / "task_run.py"
        if not runner.exists():
            out["error"] = "执行包装器缺失：%s" % runner
            return out
        safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in out["name"]) or "task"
        log_p = BASE / "logs" / ("task_manual_%s_%s.log" % (safe, datetime.now().strftime("%Y%m%d_%H%M%S")))
        cmd = [sys.executable, str(runner), "--task", out["name"], "--script", str(script),
               "--source", "manual", "--"] + [str(a) for a in (t.get("args") or [])]
        env = dict(os.environ)
        env["LWQUANT_CACHE_DIR"] = str(BASE / "data")
        # ★2026-10-14 R345：把这次运行的日志路径告诉包装器 ⇒ 它写进台账 end 事件的 `log` 字段，
        #   页面「最近一次」的回落才能去这份日志里找真正的错误行（原来计划任务侧根本没有 stdout
        #   文件，手动侧的落盘文件也没人知道路径）。
        #   ★`DSQ_TASK_LOG_REDIRECTED=1` 是关键：下面 `Popen(stdout=fh)` 才是真正在写这份文件的人，
        #   包装器据此**只记账不重复写**（只声明路径而不重定向的调用方，包装器会代写 —— 见
        #   `data/task_run.py` 铁律 6）。
        env["DSQ_TASK_LOG_REDIRECTED"] = "1"
        try:
            env["DSQ_TASK_LOG"] = str(log_p.relative_to(BASE)).replace("\\", "/")
        except ValueError:
            env["DSQ_TASK_LOG"] = str(log_p)
        flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0   # DETACHED|NEW_PROCESS_GROUP
        fh = open(str(log_p), "ab")
        try:
            p = _sp.Popen(cmd, cwd=str(BASE), env=env, stdin=_sp.DEVNULL, stdout=fh,
                          stderr=_sp.STDOUT, close_fds=True, creationflags=flags)
        finally:
            fh.close()
        # ★venv 的 python.exe 会 re-exec（实测：Popen.pid 21380 → 子进程真 pid 17144），
        #   所以 Popen.pid 是转瞬即逝的启动器 pid；真正干活的 pid 在包装器写的锁里。
        #   最多等 3s 取锁里的 pid（任务秒级跑完时拿不到 ⇒ 退回启动器 pid，不影响台账）。
        pid = int(p.pid)
        for _ in range(30):
            time.sleep(0.1)
            _lk = _tr.read_lock(out["name"])
            if _lk and _lk.get("pid"):
                pid = int(_lk["pid"])
                break
        out.update({"ok": True, "pid": pid, "log": str(log_p), "source": "manual"})
    except Exception as e:                                        # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


def missed_targets(rows) -> list:
    """纯函数：从 `live_task_console()["rows"]` 里挑出「可一键补跑」的已错过任务名。

    条件（缺一不可，与页面禁用逻辑同源）：`state == "missed"`、`manual_allowed`、
    未在跑、未禁用。★只吃 rows、不读时钟/台账/进程 ⇒ 合成数据即可做反证（守卫 D 组）。

    为什么单独抽成函数：① 页面按钮的"能不能点"与后端"能不能起"必须同一口径，
    否则会出现"按钮可点但一个都起不来"；② 一键补跑逐个复用它挑出的名单。
    """
    names: list = []
    for r in (rows or []):
        try:
            if str(r.get("state") or "") != "missed":
                continue
            if not bool(r.get("manual_allowed")):
                continue
            if bool(r.get("running")) or bool(r.get("disabled")):
                continue
            nm = str(r.get("name") or "")
            if nm and nm not in names:
                names.append(nm)
        except Exception:                                             # noqa: BLE001
            continue
    return names


def start_missed_tasks() -> dict:
    """一键补跑「本日已错过」的全部任务（**写端点**；「任务」页与门户状态条共用）。

    逐个走 `start_task()`：同一套校验链（manual.enabled / 清单内 / allowlist / 不在跑 /
    脚本存在）与同一种后台拉起方式，**单个失败不影响其余**，失败原因逐条回给页面。

    返回 `{ok, scope, ts, n, started:[{name,pid,log}], skipped:[{name,reason}], note}`：
    `ok=True` 表示"这次扫描+派发已处理"（不含"确实起了几个"），页面据 n/started/skipped 说人话。
    """
    out: dict = {"ok": False, "scope": "missed",
                 "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "n": 0, "started": [], "skipped": [], "note": ""}
    try:
        # ★现读一次控制台（台账每次现读，不吃 _tk_probe 的 15s 缓存）⇒ 名单与页面同刻一致。
        console = live_task_console()
        if not console.get("ok"):
            out["error"] = "任务清单不可用：%s" % (console.get("error") or "unknown")
            return out
        names = missed_targets(console.get("rows"))
        out["n"] = len(names)
        for nm in names:
            r = start_task(nm)
            if r.get("ok"):
                out["started"].append({"name": nm, "pid": r.get("pid"), "log": r.get("log")})
            else:
                out["skipped"].append({"name": nm, "reason": str(r.get("error") or "未知原因")})
        out["ok"] = True
        if not names:
            out["note"] = "没有可补跑的已错过任务"
        elif out["started"]:
            out["note"] = "已补跑 %d 个" % len(out["started"])
            if out["skipped"]:
                out["note"] += "，%d 个跳过" % len(out["skipped"])
        else:
            out["note"] = "全部启动失败"
    except Exception as e:                                            # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


def start_issue_tasks(max_tasks: int = 12) -> dict:
    """★2026-11-19：任务页「运行问题清单」的**一键触发**（写端点）。

    业主需求：「问题清单显示失败、部分完成、警告、错过、跳过，请增加一键触发，可以手工修复优化」。

    行为：现读一次 `live_task_console()` → 取 `issues.trigger_tasks`（已按 can_trigger 过滤、去重）→
    逐个 `start_task()`（同一套校验链：manual.enabled / 清单内 / 不在跑 / 脚本存在；单个失败不影响其余）。
    上限 `max_tasks`（默认 12）避免一次拉起过多任务抢 IO；返回结构与 `start_missed_tasks()` 一致。
    """
    out: dict = {"ok": False, "scope": "issues",
                 "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "n": 0, "started": [], "skipped": [], "note": ""}
    try:
        console = live_task_console()
        if not console.get("ok"):
            out["error"] = "任务清单不可用：%s" % (console.get("error") or "unknown")
            return out
        names = list((console.get("issues") or {}).get("trigger_tasks") or [])[:max_tasks]
        out["n"] = len(names)
        for nm in names:
            r = start_task(nm)
            if r.get("ok"):
                out["started"].append({"name": nm, "pid": r.get("pid"), "log": r.get("log")})
            else:
                out["skipped"].append({"name": nm, "reason": str(r.get("error") or "未知原因")})
        out["ok"] = True
        if not names:
            out["note"] = "问题清单里没有可手动触发的任务（全部在运行/已禁用/不在清单）"
        elif out["started"]:
            out["note"] = "已触发 %d 个" % len(out["started"])
            if out["skipped"]:
                out["note"] += "，%d 个跳过" % len(out["skipped"])
        else:
            out["note"] = "全部启动失败"
    except Exception as e:                                            # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out


if __name__ == "__main__":
    print(json.dumps(live_pools(), ensure_ascii=False, indent=1)[:400])


# ══════════════════════════════════════════════════════════════════════════════
# ★R707 缺口清单（数据 → 数据湖概览 → 「缺口清单」区块）
#   清单来源：tools/audit_gaps.py → output/report/gap_audit_*.json（离线体检，页面只读产物）
#   补下载通道：config/gap_audit.yaml::refill（argv 数组；{start}/{end} 由本接口按缺失区间替换）
#   一键刷新：gap_audit_refresh() 用 data/task_run.py 包装器跑体检器（复用台账/单飞锁/日志）
# ══════════════════════════════════════════════════════════════════════════════
_GAP_AUDIT = {"state": "idle", "pid": None, "started": None, "finished": None,
              "rc": None, "log": None, "name": "gapaudit"}
_GAP_CFG = {"key": None, "data": None}
_GAP_LOCK = None


def _gap_lock():
    global _GAP_LOCK
    if _GAP_LOCK is None:
        import threading as _th
        _GAP_LOCK = _th.Lock()
    return _GAP_LOCK


def _gap_cfg() -> dict:
    """读 config/gap_audit.yaml（按 mtime 缓存）；缺文件返回空配置（页面显示"无通道"而不是报错）"""
    p = BASE / "config" / "gap_audit.yaml"
    try:
        st = p.stat()
        key = (str(p), int(st.st_mtime), int(st.st_size))
        if _GAP_CFG.get("key") == key and _GAP_CFG.get("data") is not None:
            return _GAP_CFG["data"]
        import yaml
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        _GAP_CFG.update({"key": key, "data": data})
        return data
    except Exception:                                        # noqa: BLE001
        return {}


def _gap_latest() -> dict:
    """最新一份缺口清单 JSON（按 mtime）；没有产物返回 {}"""
    try:
        files = sorted((BASE / "output" / "report").glob("gap_audit_*.json"),
                       key=lambda q: q.stat().st_mtime)
    except Exception:                                        # noqa: BLE001
        return {}
    if not files:
        return {}
    try:
        d = json.loads(files[-1].read_text(encoding="utf-8"))
        d["_file"] = files[-1].name
        d["_mtime"] = datetime.fromtimestamp(files[-1].stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        return d
    except Exception:                                        # noqa: BLE001
        return {}


def _gap_state(name: str) -> dict:
    """读包装器台账，判断某补下载是否还在跑（与 lake_refill 同源）"""
    try:
        from data import task_runs as _tr
        if _tr.is_running(name):
            return {"state": "running"}
        rec = None
        try:
            rec = _tr.last_result(name)
        except Exception:                                    # noqa: BLE001
            rec = None
        if isinstance(rec, dict) and rec:
            return {"state": "done", "rc": rec.get("rc"), "finished": rec.get("finished_at")}
    except Exception:                                        # noqa: BLE001
        pass
    return {"state": "idle"}


def live_gap_audit() -> dict:
    """缺口清单（读产物 + 合补下载通道 + 刷新状态）。只读，不触发任何任务。"""
    cfg = _gap_cfg()
    data = _gap_latest()
    refill = (cfg.get("refill") or {})
    if not data:
        return {"ok": True, "rows": [], "meta": {"file": None, "generated": None},
                "tip": "还没有缺口清单产物：点「刷新缺口状态」跑一次 tools/audit_gaps.py",
                "refreshing": dict(_GAP_AUDIT)}
    rows = []
    for it in (data.get("items") or []):
        miss = it.get("missing_days")
        if not miss:
            continue
        key = "%s::%s" % (it.get("db"), it.get("table"))
        rf = refill.get(key) or {}
        cmd = [str(x) for x in (rf.get("cmd") or [])]
        st = _gap_state(_gap_task_name(key)) if cmd else {"state": "idle"}
        rows.append({
            "key": key, "db": it.get("db"), "table": it.get("table"),
            "domain": it.get("domain") or "", "writer": it.get("writer") or "",
            "rows": it.get("rows"), "rows_exact": it.get("rows_exact"),
            "min": it.get("min"), "max": it.get("max"),
            "missing_days": miss, "missing_ranges": it.get("missing_ranges") or "",
            "recoverable": it.get("recoverable") or "",
            "can_refill": bool(cmd), "cmd": cmd,
            "eta": rf.get("eta") or "", "note": rf.get("note") or "",
            "state": st.get("state"), "rc": st.get("rc"),
        })
    rows.sort(key=lambda r: -int(r.get("missing_days") or 0))
    return {"ok": True, "rows": rows,
            "meta": {"file": data.get("_file"), "generated": data.get("_mtime"),
                     "tables": data.get("tables"), "dbs": data.get("dbs"),
                     "errors": (data.get("errors") or [])[:3]},
            "refreshing": dict(_GAP_AUDIT),
            "n_fixable": sum(1 for r in rows if r["can_refill"]),
            "n_unfixable": sum(1 for r in rows if not r["can_refill"])}


def _gap_task_name(key: str) -> str:
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(key)) or "key"
    return "gapfill:%s" % safe


def _gap_spawn(name: str, script: Path, args: list, tag: str = "gapfill") -> dict:
    """用 data/task_run.py 包装器起子进程（台账 / 单飞锁 / 日志与「任务」页同源）。"""
    import subprocess as _sp
    runner = BASE / "data" / "task_run.py"
    if not runner.exists():
        return {"ok": False, "error": "执行包装器缺失：%s" % runner}
    try:
        script = script.resolve()
        _inside = script.is_relative_to(BASE.resolve())
    except AttributeError:                                   # Python < 3.9
        _inside = str(script).startswith(str(BASE.resolve()))
    except Exception:                                        # noqa: BLE001
        _inside = False
    if not _inside:
        return {"ok": False, "error": "脚本必须在仓根内：%s" % script}
    if not script.exists():
        return {"ok": False, "error": "脚本不存在：%s" % script}
    from data import task_runs as _tr
    if _tr.is_running(name):
        return {"ok": False, "error": "该补下载正在运行，未重复触发"}
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in name) or tag
    log_p = BASE / "logs" / ("%s_%s_%s.log" % (tag, safe, datetime.now().strftime("%Y%m%d_%H%M%S")))
    cmdline = [sys.executable, str(runner), "--task", name, "--script", str(script),
               "--source", "manual", "--"] + [str(a) for a in args]
    env = dict(os.environ)
    env["LWQUANT_CACHE_DIR"] = str(BASE / "data")
    env["DSQ_TASK_LOG_REDIRECTED"] = "1"
    try:
        env["DSQ_TASK_LOG"] = str(log_p.relative_to(BASE)).replace("\\", "/")
    except ValueError:
        env["DSQ_TASK_LOG"] = str(log_p)
    flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0
    fh = open(str(log_p), "ab")
    try:
        proc = _sp.Popen(cmdline, cwd=str(BASE), env=env, stdin=_sp.DEVNULL, stdout=fh,
                         stderr=_sp.STDOUT, close_fds=True, creationflags=flags)
    finally:
        fh.close()
    pid = int(proc.pid)
    for _ in range(30):
        time.sleep(0.1)
        _lk = _tr.read_lock(name)
        if _lk and _lk.get("pid"):
            pid = int(_lk["pid"])
            break
    return {"ok": True, "pid": pid, "log": str(log_p), "name": name,
            "script": str(script), "cmd": [str(script)] + [str(a) for a in args]}


def gap_audit_refresh() -> dict:
    """一键刷新缺口状态：跑 tools/audit_gaps.py（单飞；跑完页面重新 GET /api/live/gap_audit）"""
    out = {"ok": False, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    try:
        from data import task_runs as _tr
        cfg = _tr.config()
        if not bool((cfg.get("manual") or {}).get("enabled", True)):
            out["error"] = "手动触发已关闭（config/task_console.yaml::manual.enabled=false）"
            return out
        with _gap_lock():
            if _tr.is_running(_GAP_AUDIT["name"]):
                out.update({"ok": True, "state": "running", "error": "体检已在运行，稍后刷新页面"})
                return out
            r = _gap_spawn(_GAP_AUDIT["name"], BASE / "tools" / "audit_gaps.py",
                           ["--markdown", "output/report/gap_audit_latest.md"], tag="gapaudit")
            if not r.get("ok"):
                out["error"] = r.get("error") or "体检启动失败"
                return out
            _GAP_AUDIT.update({"state": "running", "pid": r.get("pid"),
                               "started": out["ts"], "rc": None, "log": r.get("log")})
        out.update({"ok": True, "state": "running", "pid": r.get("pid"), "log": r.get("log")})
        return out
    except Exception as e:                                   # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
        return out


def gap_refill(table: str, start: str = "", end: str = "") -> dict:
    """按表补下载（写端点）：校验 config/gap_audit.yaml 的通道，替换 {start}/{end} 后起子进程。"""
    out = {"ok": False, "table": str(table or ""),
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    cfg = _gap_cfg()
    rf = (cfg.get("refill") or {}).get(out["table"])
    if rf is None:
        out["error"] = ("这张表没有登记补下载通道（config/gap_audit.yaml::refill）；"
                        "宁可不给，也不猜命令")
        return out
    cmd = [str(x) for x in (rf.get("cmd") or [])]
    if not cmd:
        out["error"] = rf.get("note") or "该表不可回补（快照域/上游无历史）"
        out["unfixable"] = True
        return out
    if not start or not end:
        out["error"] = "缺少缺失区间（start/end），无法补下载"
        return out
    for v in (start, end):
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(v)):
            out["error"] = "日期格式必须是 YYYY-MM-DD：%r" % (v,)
            return out
    script = BASE / cmd[0]
    args = [a.replace("{start}", start).replace("{end}", end) for a in cmd[1:]]
    with _gap_lock():
        r = _gap_spawn(_gap_task_name(out["table"]), script, args, tag="gapfill")
    if not r.get("ok"):
        out["error"] = r.get("error") or "补下载启动失败"
        return out
    out.update({"ok": True, "pid": r.get("pid"), "log": r.get("log"),
                "cmd": r.get("cmd"), "start": start, "end": end,
                "eta": rf.get("eta") or ""})
    return out
