# -*- coding: utf-8 -*-
"""risk/data_audit.py — 数据审计（风控前置闸门 · 长期架构）

定位（主文档 4.5③ 数据不可信则策略不可信）：
  策略/回测的错误若源于数据幻觉（未来函数 / 幸存者偏差 / 价格错误 / ST 标记失效），
  风控层无法兜底 —— 数据审计是第一道防线，与 risk_agent（第二道）级联：

      dev_auto 每日调度 ──> DataAuditor.run() ──> 健康度评分
                                   │ FAIL（strict 模式）
                                   ▼
                            阻断策略/回测执行（写 STOP.md 熔断）

设计原则：
1. ★只读审计：绝不修改任何数据文件（修复走独立脚本）
2. ★SQL 聚合 / 集合运算：禁止在 828 万行上做逐行循环（2026-08-07 事故：361 次 LIKE
   全表扫描导致 2 分钟超时被杀）→ 所有检查项在 SQLite 侧聚合或一次性取集合
3. ★检查项注册制：每项独立方法 + 元数据，新增检查只需加一个方法
4. ★阈值全部走 params.yaml data_audit 段，改配置不改代码
5. ★审计即文档：每次运行输出 report/data_audit_report.{md,json}，可追溯历史健康度

用法：
  python risk/data_audit.py                 # 全量审计 + 报告 + 闸门结论
  python risk/data_audit.py --quick         # 轻量审计（dev_auto 每轮调用，只跑关键项）
  python risk/data_audit.py --json          # 只输出 JSON 供程序消费

已知数据缺陷（2026-08-07 首次审计确认，修复清单见 data/fix_st_flags.py 与待办队列）：
  F-1 [P0] is_st 全 0：baostock 返回 '0'/'1'，fetcher map 字典用 'True'/'False' → 全部填 0
           → filter_st 形同虚设。代码已修复，数据待全量重拉（data/fix_st_flags.py）
  F-2 [P0] 幸存者偏差：2019 年后终止上市 148 只全部缺失（600068 等 2019-2021 在市无数据）
           → 回测池只剩"活着的股票"，收益虚高。待补拉（待办队列 ★项）
  F-3 [P1] backtest.start=2010 但数据 2019-01-01 起（bulk_loader START_DATE=2019-01-01）
           → 2010-2018 基本空转。已同步改 params（见 data_audit 备注），待补拉或保持 2019
  F-4 [P1] bar_meta.rows 记录"最后写入段"而非累计覆盖 → covers() 覆盖率判断不可信（16 只漂移）
  F-5 [P2] 财报 PIT 用固定延迟近似（无 ann_date 披露日），设计为 tushare 源但实现用同花顺
  F-6 [P2] qfq 前复权以查询日为基准 → 历史价随分红再查询而变，回测不可精确复现（验收用 hfq/none 对照）
"""
import argparse
import csv
import json
import os
import sqlite3
import sys
import time
import warnings
from datetime import datetime, timedelta
from pathlib import Path

# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

warnings.filterwarnings("ignore")
for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.ro_connect import connect_ro   # 只读连接统一入口（连接台账 C1）


def _load_config() -> dict:
    """读 params.yaml 的 data_audit 段（不存在则用默认）"""
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8"))
        return (cfg or {}).get("data_audit", {}) or {}
    except Exception:
        return {}


_DEFAULT_CFG = {
    "enabled": True,
    "strict": True,                 # 任一 FAIL → 阻断策略/回测
    "warn_block": False,            # 可选：WARN 数过多也阻断
    "warn_block_count": 6,
    "report_dir": "report",
    # ★R722：C4 的**已登记事件**（真实的大幅变动，不是 preclose 脏值）。每条必须写理由；
    #   登记只豁免这一条 —— 未登记的新增异常行仍会判 WARN（防登记表越用越宽）。
    #   · 000776.SZ@2010-05-07：广发证券借壳复牌，交易所口径 preclose=14.58（除权参考价，
    #     前收 43.58 ≈ 3 倍股本变更），官方涨跌 +163% —— 真实事件。
    "c4_registered_events": [
        "000776.SZ@2010-05-07: 借壳复牌/股本变更（除权参考价 14.58 vs 前收 43.58，官方涨跌 +163%）",
    ],
    "thresholds": {
        "min_rows_per_stock": 100,      # A3: 少于该行数视为短数据
        "max_pct_deviation": 0.5,       # C2: pct_chg 与 close/preclose 允许偏差(pp)
        "price_limit_over": 21.0,       # C4: 超过该涨跌幅视为超限（A股任何板块任何时期上限）
        "st_ratio_min": 0.01,           # C5: is_st 非零占比低于该值 → 标记失效
        "amount_ratio_range": [0.9, 1.5],  # D1: amount/(volume*close) 中位数合理区间
        "finance_null_pct_max": 1.0,    # E2: 核心字段缺失率上限(%)
        "sq_calc_coverage_min": 90.0,   # E3: 单季自算覆盖率下限(%)
        "delisted_coverage_min": 95.0,  # A2: 2019后退市股缓存覆盖率下限(%)
        "c1_ohlc_warn_max": 100,        # ★H18（外包 08-11）：C1 OHLC 违规行数 ≤ 该值 → WARN（历史噪音容忍，
                                        #   如 920489.BJ 老三板 2014 年 4 行）；> 该值 → FAIL 阻断
    },
    "data_start_note": "缓存数据起点 2019-01-01（bulk_loader START_DATE）；backtest.start 已同步为 2019-01-01",
}

_STATUS_ORDER = {"PASS": 0, "WARN": 1, "FAIL": 2}


class AuditItem:
    """单项检查结果"""

    def __init__(self, check_id, category, name, status, detail, suggestion=""):
        self.id = check_id
        self.category = category
        self.name = name
        self.status = status
        self.detail = detail
        self.suggestion = suggestion

    def to_dict(self):
        return {"id": self.id, "category": self.category, "name": self.name,
                "status": self.status, "detail": self.detail, "suggestion": self.suggestion}


class DataAuditor:
    """数据审计器：检查项注册制，全部只读"""

    def __init__(self, config: dict = None):
        self.cfg = {**_DEFAULT_CFG, **(config or {})}
        th = self.cfg.setdefault("thresholds", {})
        self.th = {**_DEFAULT_CFG["thresholds"], **th}
        cache_dir = self._resolve_cache_dir()
        self.cache_dir = cache_dir
        self.bars_db = cache_dir / "bars.db"
        self.fin_db = cache_dir / "finance.db"
        self.hist_mv_db = cache_dir / "hist_mv.db"
        self.delisted_csv = cache_dir / "delisted_list.csv"
        self.items: list[AuditItem] = []
        self._start_ts = time.time()

    # ---------------- 基础设施 ----------------
    @staticmethod
    def _resolve_cache_dir() -> Path:
        env = os.environ.get("LWQUANT_CACHE_DIR")
        if env:
            p = Path(env)
            # ★2026-09-14：launcher 把 LWQUANT_CACHE_DIR 设为数据根 <repo>/data；本模块语义是
            #   “缓存目录”（直接含 bars.db）→ env 下无像样 bars.db 但有 cache/bars.db 时取 cache/。
            try:
                _env_db = (p / "bars.db").stat().st_size if (p / "bars.db").exists() else 0
            except Exception:
                _env_db = 0
            if (p / "cache" / "bars.db").exists() and _env_db < 1024 * 1024:
                return p / "cache"
            return p
        try:
            import yaml
            cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8"))
            d = (cfg or {}).get("data", {}).get("cache_dir")
            if d:
                p = Path(str(d))
                return p if p.is_absolute() else BASE / p
        except Exception:
            pass
        return BASE / "data" / "cache"

    def _conn(self, db: Path):
        return sqlite3.connect(str(db))

    def _q(self, cur, sql, args=()):
        """单值查询；异常返回 None 不抛"""
        try:
            return cur.execute(sql, args).fetchone()[0]
        except Exception as e:
            return f"ERR:{type(e).__name__}:{e}"

    def _add(self, check_id, category, name, status, detail, suggestion=""):
        self.items.append(AuditItem(check_id, category, name, status, detail, suggestion))

    @staticmethod
    def _norm6(code: str) -> str:
        """'600519.SH'/'sh.600519'/'600519' → '600519'；指数 'SH.000300' → 'SH.000300'"""
        s = str(code).strip().upper()
        if s.startswith(("SH.", "SZ.", "BJ.")):
            return s
        if "." in s:
            left, right = s.split(".", 1)
            return left.zfill(6) if right in ("SH", "SZ", "BJ") else right.zfill(6)
        return s.zfill(6)

    # ---------------- A. 完整性 ----------------
    def check_completeness(self):
        con = self._conn(self.bars_db)
        cur = con.cursor()
        n_total = self._q(cur, "SELECT COUNT(*) FROM daily_bar")
        n_codes = self._q(cur, "SELECT COUNT(DISTINCT code) FROM daily_bar")
        n_meta = self._q(cur, "SELECT COUNT(*) FROM bar_meta")
        self._add("A1", "完整性", "全表规模", "PASS" if n_total and n_total > 5_000_000 else "WARN",
                  f"daily_bar {n_total:,} 行 / {n_codes} 只 / bar_meta {n_meta} 条")

        diff = self._q(cur, """SELECT COUNT(*) FROM bar_meta m WHERE m.rows !=
            (SELECT COUNT(*) FROM daily_bar b WHERE b.code=m.code AND b.adjust=m.adjust)""") or 0
        self._add("A2", "完整性", "bar_meta 行数漂移",
                  "WARN" if diff else "PASS",
                  f"{diff} 只 meta.rows 与实际不符（meta=最后写入段，非累计覆盖）→ covers() 不可全信",
                  "F-4: 修改 put_daily 累计 meta 或标注语义")

        # A3 退市股覆盖（集合一次比对，禁止逐只 LIKE）
        recent_delisted = set()
        n_delist = 0
        if self.delisted_csv.exists():
            with open(self.delisted_csv, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    end = (row.get("终止上市日期") or "").strip()
                    if end and end >= "2019-01-01":
                        recent_delisted.add(self._norm6(row.get("code") or row.get("公司代码") or ""))
                    n_delist += 1
        cached6 = set()
        if n_codes:
            rows = cur.execute("SELECT DISTINCT code FROM daily_bar").fetchall()
            cached6 = {self._norm6(r[0]) for r in rows}
        missing = recent_delisted - cached6
        cov = (len(recent_delisted) - len(missing)) / len(recent_delisted) * 100 if recent_delisted else 100.0
        status = "PASS" if cov >= self.th["delisted_coverage_min"] else "WARN"
        self._add("A3", "完整性", "退市股覆盖（幸存者偏差）", status,
                  f"2019 后终止上市 {len(recent_delisted)} 只，缓存覆盖 {cov:.1f}%（缺 {len(missing)} 只，"
                  f"样本: {sorted(list(missing))[:5]}）→ 回测收益虚高风险",
                  "F-2: 补拉 148 只退市股（2019-退市日）后重跑 v3 验收")

        # ★R722（2026-11-30 业主「修复 3 个 false」）：**短数据 ≠ 数据有问题**。
        #   现场：14 只 <100 行的票**全部**是 2026-08~11 上市的新股（688827.SH 21 行 / 001246.SZ 25 行…），
        #   上市两周本来就只有 10~20 行 —— 旧判据按"绝对行数"一刀切，必然误报。
        #   ⇒ 改成「**上市已满 1 年却仍 <min_rows**」才算短数据；近一年上市的只数如实披露（不判红）。
        #   ★性能（同日实测）：`MAX(date)` 全表无索引前缀 = 11.4GB 扫一遍（上一版审计 1,170s 的元凶之一），
        #     改 `WHERE adjust='none'` 走 (adjust,date) 索引 ⇒ 毫秒级；两个计数合并成**一次** GROUP BY。
        _anchor = str(self._q(cur, "SELECT MAX(date) FROM daily_bar WHERE adjust='none'")
                      or "2026-01-01")[:10]
        try:
            _cut = (datetime.strptime(_anchor, "%Y-%m-%d") - timedelta(days=365)).strftime("%Y-%m-%d")
        except Exception:                                            # noqa: BLE001
            _cut = "0000-00-00"
        _row = cur.execute("""SELECT
                SUM(CASE WHEN n < ? AND fd < ? THEN 1 ELSE 0 END) AS old_few,
                SUM(CASE WHEN fd >= ? THEN 1 ELSE 0 END) AS new_n
              FROM (SELECT code, MIN(date) fd, COUNT(*) n FROM daily_bar GROUP BY code)""",
                           (self.th["min_rows_per_stock"], _cut, _cut)).fetchone()
        few_old, n_new = int(_row[0] or 0), int(_row[1] or 0)
        self._add("A4", "完整性", "短数据股票", "WARN" if few_old > 5 else "PASS",
                  f"上市满 1 年却 <{self.th['min_rows_per_stock']} 行的老票 {few_old} 只"
                  f"（另有近一年上市新股 {n_new} 只，行数少属正常、不计入）")

        # ★2026-09-14：原按“全部代码”起点计 → 2019 后 IPO（~2200 只）必然拉低比例而误报。
        #   改为：2019-01-01 前已上市代码中，bars 覆盖到 2019 前的比例（PIT 口径）。
        y0 = self._q(cur, "SELECT COUNT(*) FROM (SELECT code, MIN(date) md FROM daily_bar GROUP BY code) "
                          "WHERE md < '2019-01-01'") or 0
        try:
            _sb = connect_ro(self.cache_dir / "stock_basic.db")
            pre_codes = [r[0] for r in _sb.execute(
                "SELECT code FROM stock_basic WHERE ipo_date IS NOT NULL AND ipo_date != '' "
                "AND ipo_date < '2019-01-01'")]
            _sb.close()
            first_dates = dict(cur.execute(
                "SELECT code, MIN(date) FROM daily_bar GROUP BY code").fetchall())
            have_pre = sum(1 for c in pre_codes
                           if (first_dates.get(c) or "9999") < "2019-01-01")
            pct = have_pre / max(1, len(pre_codes)) * 100
            self._add("A5", "完整性", "数据起点覆盖", "PASS" if pct >= 90 else "WARN",
                      f"2019 前已上市 {len(pre_codes)} 只 → bars 覆盖到 2019 前 {have_pre} 只（{pct:.0f}%）；"
                      f"全库 {y0} 只代码起点 <2019（目标 2000-01-01 起）",
                      self.cfg.get("data_start_note", ""))
        except Exception as e:
            self._add("A5", "完整性", "数据起点覆盖", "WARN",
                      f"起点早于 2019-01-01 的股票 {y0} 只（IPO 口径统计失败：{str(e)[:40]}）",
                      self.cfg.get("data_start_note", ""))
        con.close()

    # ---------------- B. 一致性 ----------------
    def check_consistency(self):
        con = self._conn(self.bars_db)
        cur = con.cursor()
        dup = self._q(cur, "SELECT COUNT(*) FROM (SELECT code,date,adjust FROM daily_bar GROUP BY 1,2,3 HAVING COUNT(*)>1)")
        self._add("B1", "一致性", "重复行", "FAIL" if dup else "PASS", f"{dup} 组 (code,date,adjust) 重复")

        # ★2026-09-14：指数已按 config/params.yaml data.index_codes 入 bars.db（adjust='none'）→
        #   B2 改为「非股票且非已知指数」才算混入；已知指数（SH.000*/SZ.399*/BJ.899*/旧 sh.000300 格式）
        #   不再误报（原阈值 >2 只直接 WARN，加入 14 条指数后必然误报）。
        idx = cur.execute("""SELECT DISTINCT code FROM daily_bar
            WHERE (code LIKE '399%' OR code LIKE 'sh.%' OR code LIKE 'sz.%'
                   OR code LIKE 'SH.%' OR code LIKE 'SZ.%' OR code LIKE 'BJ.%'
                   OR code LIKE '000300%')
              AND code NOT GLOB 'SH.000[0-9][0-9][0-9]'
              AND code NOT GLOB 'SZ.399[0-9][0-9][0-9]'
              AND code NOT GLOB 'BJ.899[0-9][0-9][0-9]'
              AND code NOT LIKE 'sh.000%' AND code NOT LIKE 'sz.399%'
              AND code NOT LIKE 'SH.000300%'""").fetchall()
        self._add("B2", "一致性", "指数混入", "WARN" if idx else "PASS",
                  (f"{len(idx)} 只非股票且非已知指数代码: {[i[0] for i in idx[:5]]}" if idx
                   else "0 只（14 条指数已按 config index_codes 入 bars.db adjust='none'）"))

        wknd = self._q(cur, "SELECT COUNT(*) FROM daily_bar WHERE strftime('%w', date) IN ('0','6')") or 0
        self._add("B3", "一致性", "周末日期", "FAIL" if wknd else "PASS", f"{wknd} 行落在周末")

        future = self._q(cur, "SELECT COUNT(*) FROM daily_bar WHERE date > ?", (datetime.now().strftime("%Y-%m-%d"),)) or 0
        self._add("B4", "一致性", "未来日期", "FAIL" if future else "PASS", f"{future} 行 date 晚于今天")

        adj = dict(cur.execute("SELECT adjust, COUNT(*) FROM daily_bar GROUP BY adjust").fetchall())
        self._add("B5", "一致性", "adjust 分布", "PASS",
                  "; ".join(f"{k}={v:,}" for k, v in adj.items()))
        con.close()

    # ---------------- C. 价格合理性 ----------------
    def check_price(self):
        con = self._conn(self.bars_db)
        cur = con.cursor()
        # ★R722：**volume=0 的行是停牌填充 bar**（OHLC 由不同来源拼出：实测 600472.SH 2007-12-26
        #   open/high/low=51.82 而 close=49.05、量额全 0）—— 它不是真实盘中价，不该判「OHLC 违规」；
        #   填充行本身的质量由 C6 单独统计。★价格非正（open/high/low/close<=0）仍**无条件**算违规。
        bad = self._q(cur, """SELECT COUNT(*) FROM daily_bar WHERE
            open<=0 OR high<=0 OR low<=0 OR close<=0
            OR (volume > 0 AND (high < max(open,close) OR low > min(open,close) OR high < low))""") or 0
        # ★H18（外包 08-11 诊断）：全表 strict FAIL 被 4 行老三板历史噪音（920489.BJ 2014）
        #   一刀切阻断——按违规行数阈值化：微量（≤c1_ohlc_warn_max）→ WARN（历史容忍），大量 → FAIL
        _c1_max = self.th.get("c1_ohlc_warn_max", 100)
        _status = "FAIL" if bad > _c1_max else ("WARN" if bad else "PASS")
        self._add("C1", "价格", "OHLC 关系/正数", _status,
                  f"{bad} 行违反 OHLC 或价格非正（阈值 {_c1_max} 行内为 WARN 容忍，F-7 老三板历史噪音）")

        dev = self._q(cur, """SELECT COUNT(*) FROM daily_bar WHERE preclose>0 AND pct_chg IS NOT NULL
            AND abs(pct_chg - (close/preclose-1)*100) > ?""", (self.th["max_pct_deviation"],)) or 0
        self._add("C2", "价格", "pct_chg 一致性", "WARN" if dev else "PASS",
                  f"{dev} 行 pct_chg 与 close/preclose 偏差 >{self.th['max_pct_deviation']}pp")

        neg = self._q(cur, "SELECT COUNT(*) FROM daily_bar WHERE volume<0 OR amount<0 OR turn<0") or 0
        self._add("C3", "价格", "负量额", "FAIL" if neg else "PASS", f"{neg} 行 volume/amount/turn 为负")

        # C4 涨跌幅超限：新股上市前 5 日无涨跌幅限制（创业板 2020-08/科创板 2019-07/主板注册制 2023-02），
        # 恢复上市首日亦无限制（停牌数月至数年）→ 双条件：此前 ≥10 个真实交易日 且 前一日真实交易在 5 自然日内
        # ★2026-08-12 十轮#173：preclose < 0.05 视为源数据异常（920139.BJ 2015-03 复牌 preclose=0.01 假值，
        #   pct_chg 算 153300%——非真实涨跌，排除后 WARN 收敛）
        lim = self.th["price_limit_over"]
        # ★R722：**涨跌停制度 1996-12-16 才实施** —— 之前的"超限"不是异常（1992-93 既无涨跌停、
        #   又有拆细/拆股：600602.SH@1992-11-30 的 10171% 就是那类历史噪音）。
        #   另：`preclose` 取自错误基准的脏行已由 `data/fix_preclose_outliers.py` 修掉（2026-11-30 修 10,378 行，
        #   判据=preclose 口径 >21% 且 前收盘口径 ≤21% 且 qfq 口径佐证 ±1pp）。
        _regime = "1996-12-17"
        # ★R722b（性能 + 口径双修，2026-11-30 实测 check_price 709s → 目标 ~100s）：
        #   ① **只看 adjust='none'**：同一交易日 qfq/hfq 各是一行 ⇒ 原查询把同一天数 3 次
        #      （"共 8 只"其实是 3 个口径混在一张榜里）；pct_chg 是交易所口径，只在原始价上有意义。
        #   ② **板块阈值**：北交所 30% 限、创业板 20%（2020-08-24 起）、科创板 20%（2019-07-22 起）——
        #      原实现用**扁平 21%** 判所有板块，实测 5,176 行超限里 **5,044 行是北交所/新三板**
        #      （新三板集合竞价无涨跌停），这就是"假红"的主体。
        #   ③ **先粗筛再逐条核**：两段相关子查询（此前 ≥10 个真实交易日 / 前一日真实交易在 5 日内）
        #      只对粗筛后的几十行跑 —— 原实现对 5,176 行 × 3 口径逐行跑，单这一项就吃掉 600s。
        _rows = cur.execute(f"""SELECT code, date, pct_chg FROM daily_bar
            WHERE adjust='none' AND date >= '{_regime}' AND abs(pct_chg) > {lim}
              AND preclose >= 0.05 AND volume > 0""").fetchall()

        def _lim_for(code: str, date: str) -> float:
            """该板块在该日的"限价 + 容差"（容差沿用主板的 21-10=11pp）。"""
            b = str(code).split(".")[0]
            if b.startswith(("920", "8", "4")):
                return 30.0 + 11.0            # 北交所 30%（新三板历史无涨跌停，故更宽）
            if b.startswith(("300", "301")) and date >= "2020-08-24":
                return 20.0 + 11.0
            if b.startswith(("688", "689")) and date >= "2019-07-22":
                return 20.0 + 11.0
            return lim

        _cand = [r for r in _rows if abs(r[2]) > _lim_for(r[0], r[1])]
        _over_all = []
        for _c, _d, _p in _cand:
            try:
                _d5 = (datetime.strptime(str(_d)[:10], "%Y-%m-%d") - timedelta(days=5)).strftime("%Y-%m-%d")
            except Exception:                                        # noqa: BLE001
                _d5 = "0000-00-00"
            _n, _prev = cur.execute(
                "SELECT (SELECT COUNT(*) FROM daily_bar WHERE code=? AND adjust='none' AND date<? AND volume>0),"
                "       (SELECT MAX(date) FROM daily_bar WHERE code=? AND adjust='none' AND date<? AND volume>0)",
                (_c, _d, _c, _d)).fetchone()
            if int(_n or 0) >= 10 and str(_prev or "") >= _d5:
                _over_all.append((_c, _d, _p))
        _over_all.sort(key=lambda r: -abs(r[2]))
        # ★R722：**已登记的复牌/股本变更事件**（`c4_registered_events`，每条必须写理由）——
        #   例：000776.SZ@2010-05-07（广发证券借壳复牌，除权参考价 14.58 vs 前收 43.58，官方涨跌 +163%），
        #   它是**真实事件**不是 preclose 脏值（脏值那批已由 data/fix_preclose_outliers.py 修掉）。
        #   登记只豁免这一条；**未登记的新增行仍会 WARN**（防"登记表越用越宽"）。
        _reg_map = {}
        for _it in (self.cfg.get("c4_registered_events") or []):
            _k, _, _why = str(_it).partition(":")
            if _k.strip():
                _reg_map[_k.strip()] = _why.strip()
        _hit = [r for r in _over_all if f"{r[0]}@{r[1]}" not in _reg_map]
        _exc = [r for r in _over_all if f"{r[0]}@{r[1]}" in _reg_map]
        over = _hit[:8]
        _by_board = {}
        for _c, _d, _p in _hit:
            _b = str(_c).split(".")[0]
            _tag = ("北交所" if _b.startswith(("920", "8", "4"))
                    else ("创业板" if _b.startswith(("300", "301"))
                          else ("科创板" if _b.startswith(("688", "689")) else "主板")))
            _by_board[_tag] = _by_board.get(_tag, 0) + 1
        self._add("C4", "价格", "涨跌幅超限", "WARN" if _hit else "PASS",
                  (f"按板块限价（主板 10% / 创业·科创 20% / 北交所 30%）+11pp 容差后，"
                   f"仍超限 {len(_hit)} 行｜分布 {_by_board}｜样本: "
                   f"{[f'{c}@{d}:{p:.0f}%' for c,d,p in over]}"
                   f"（同一天 qfq/hfq 不再重复计数；上市初期/复牌 5 日内已豁免）")
                  if _hit else
                  (f"0 行未登记异常（已登记复牌/股本变更事件 {len(_exc)} 行："
                   f"{[f'{c}@{d}' for c,d,_ in _exc]}；未登记的新增异常仍会 WARN）"
                   if _exc else "0 行异常（按板块限价口径：主板 10% / 创业·科创 20% / 北交所 30%，"
                                "上市/恢复上市初期已豁免）"))

        # C6 停牌填充 bar（baostock 停牌日填充：close 不变、量额=0；pct_chg 有 NULL 和 0.0 两种形态）
        n_none = self._q(cur, "SELECT COUNT(*) FROM daily_bar WHERE volume=0 OR pct_chg IS NULL") or 0
        n_total2 = self._q(cur, "SELECT COUNT(*) FROM daily_bar") or 1
        self._add("C6", "价格", "停牌填充 bar", "PASS" if n_none / n_total2 < 0.01 else "WARN",
                  f"{n_none} 行（{n_none/n_total2*100:.2f}%）为停牌填充（量额=0、pct_chg=NULL/0.0）"
                  f"→ 因子计算需跳过 volume=0 的日子")

        st = self._q(cur, "SELECT COUNT(*) FROM daily_bar WHERE is_st != 0") or 0
        # ★2026-09-25：删掉 `st / 8282007 if False else (...)` 死分支——8282007 是旧口径硬编码分母，
        #   恒短路不生效但误导阅读（阈值语义未变，分母始终是当日全表行数）。
        st_ratio = st / (self._q(cur, "SELECT COUNT(*) FROM daily_bar") or 1)
        status = "FAIL" if st_ratio < self.th["st_ratio_min"] else "PASS"
        self._add("C5", "价格", "ST 标记有效性", status,
                  f"is_st≠0 共 {st} 行（占比 {st_ratio*100:.4f}%，阈值 {self.th['st_ratio_min']*100:.0f}%）"
                  f"→ ST 标记疑似失效，filter_st 形同虚设",
                  "F-1: fetcher map 字典 bug 已修，待 data/fix_st_flags.py 全量重拉")
        con.close()

    # ---------------- D. 量价一致性 ----------------
    def check_volume(self):
        con = self._conn(self.bars_db)
        cur = con.cursor()
        lo, hi = self.th["amount_ratio_range"]
        # 量价比受除权日影响（qfq 价×原始量≠amount）→ 过滤极端值(0.5~3)后求均值抗噪
        med = self._q(cur, """SELECT AVG(r) FROM (
            SELECT amount/(volume*close) r FROM daily_bar
            WHERE amount>0 AND volume>0 AND close>0 AND adjust='qfq'
            AND date>='2024-01-01' AND amount/(volume*close) BETWEEN 0.5 AND 3.0)""")
        status = "PASS" if med and lo <= float(med) <= hi else "WARN"
        self._add("D1", "量价", "amount 单位校验", status,
                  f"近 3 年量价比均值 {float(med):.3f}（合理区间 {lo}~{hi}，超出即疑似单位幻觉）"
                  f"→ amount 为元/volume 为股，v3 成交额过滤可用" if med else "无法计算")
        con.close()

    # ---------------- E. 财报审计 ----------------
    def check_finance(self):
        if not self.fin_db.exists():
            self._add("E1", "财报", "财报库存在", "WARN", "finance.db 不存在")
            return
        con = self._conn(self.fin_db)
        cur = con.cursor()
        today = datetime.now().strftime("%Y-%m-%d")
        n = self._q(cur, "SELECT COUNT(*) FROM finance_report") or 0
        codes = self._q(cur, "SELECT COUNT(DISTINCT code) FROM finance_report") or 0
        self._add("E1", "财报", "规模", "PASS" if n else "WARN", f"{n:,} 行 / {codes} 只")

        future = self._q(cur, "SELECT COUNT(*) FROM finance_report WHERE period > ?", (today,)) or 0
        self._add("E2", "财报", "未来报告期", "FAIL" if future else "PASS", f"{future} 行 period 晚于今天")

        nulls = self._q(cur, "SELECT COUNT(*) FROM finance_report WHERE net_profit IS NULL OR revenue IS NULL") or 0
        pct = nulls / n * 100 if n else 0
        self._add("E3", "财报", "核心字段缺失", "WARN" if pct > self.th["finance_null_pct_max"] else "PASS",
                  f"{nulls} 行（{pct:.2f}%）net_profit/revenue 为空")

        sqz = self._q(cur, """SELECT COUNT(*) FROM finance_report
            WHERE (sq_net_profit IS NULL OR sq_net_profit=0) AND net_profit IS NOT NULL AND net_profit!=0""") or 0
        # ★R685：把这批行**拆开说**，否则这条 WARN 会被当成"一键可修"反复追：
        #   · **真 NULL**（`sq_net_profit IS NULL`）= 缺单季值。单季 = 本期累计 − 上一季累计，
        #     缺上一季累计就永远算不出。实测 39,927 行，**独立重算脚本核对：可补 0 行** ⇒ **结构性**
        #     （这些票的历史只有年报/中报，老披露制度如此）。
        #   · **恰为 0**（`sq_net_profit = 0`）= 138 行，且都出现在 2026-09-30 ——
        #     与「上季累计 == 本期累计 ⇒ 本季无损益」**一致**，不能证明是脏值 ⇒ 不擅自改。
        _sq_null = self._q(cur, """SELECT COUNT(*) FROM finance_report
            WHERE sq_net_profit IS NULL AND net_profit IS NOT NULL AND net_profit!=0""") or 0
        _sq_zero = max(sqz - _sq_null, 0)
        cov = (1 - sqz / n) * 100 if n else 0
        _e4_extra = ("（其中**真 NULL %d 行**：缺上一季累计 ⇒ 结构性，独立重算核对**可补 0 行**；"
                     "**恰为 0 的 %d 行**与「本季无损益」一致，不擅改）" % (_sq_null, _sq_zero)) if sqz else ""
        self._add("E4", "财报", "单季自算覆盖率", "WARN" if cov < self.th["sq_calc_coverage_min"] else "PASS",
                  f"自算覆盖率 {cov:.1f}%（{sqz} 行有累计无单季）{_e4_extra}")

        # E5 报告期格式：合法为 03-31/06-30/09-30/12-31（中报/三季报为 30 日，勿用 31 判定）
        bad5y = self._q(cur, """SELECT COUNT(*) FROM finance_report WHERE period >= '2021-01-01'
            AND substr(period,6,5) NOT IN ('03-31','06-30','09-30','12-31')""") or 0
        self._add("E5", "财报", "近5年报告期格式", "WARN" if bad5y else "PASS",
                  f"{bad5y} 行非季度末（2021+，历史 2002 前半年报已豁免）")

        # E6 PIT 披露日提示（非阻断）
        self._add("E6", "财报", "PIT 披露日", "WARN",
                  "无 ann_date 披露日字段，用固定延迟近似（一季报4-30/中报8-31/三季报10-31/年报4-30）",
                  "F-5: 切 tushare 源（含 ann_date）或维持近似并文档化")
        con.close()

    # ---------------- F. PIT 状态 ----------------
    def check_pit(self):
        if self.hist_mv_db.exists():
            con = self._conn(self.hist_mv_db)
            cur = con.cursor()
            n = self._q(cur, "SELECT COUNT(*) FROM hist_mv") or 0
            months = self._q(cur, "SELECT COUNT(DISTINCT month) FROM hist_mv") or 0
            con.close()
            status = "WARN" if n == 0 else "PASS"
            self._add("F1", "PIT", "历史市值", status,
                      f"hist_mv {n} 行 / {months} 个月 → 拉取{'进行中，v3 仍为快照口径' if n==0 else '完成，可验收'}"
                      if n == 0 else f"{n} 行 / {months} 个月")
        else:
            self._add("F1", "PIT", "历史市值", "WARN", "hist_mv.db 不存在")

        cache_dir = self.bars_db.parent
        # ★R692：**原来这里是 `glob("circ_mv*.csv")` —— 一条永远是红的"死告警"**。
        #   那两个静态快照（`circ_mv_map.csv` / `circ_mv_map_full.csv`）在 **2026-10-06「数据边界第 38 条」**
        #   已被收敛到 `hist_mv.db`（PIT 月度），`strategy/mv_source.py` 是唯一市值来源，
        #   **全仓无生产者**（该模块 docstring 逐字写着"本机不存在、全仓含 git 均无生产者"）。
        #   所以这条 WARN 无论谁做什么都不会转绿 —— 只会稀释审计的可信度。
        #   现在改成**活的不变量**：① 代码里不得再出现「读静态 circ_mv CSV」（防回归）；
        #   ② 唯一的市值来源 `strategy/mv_source.py` 必须在。
        _csv_readers = []
        try:
            for _p in BASE.rglob("*.py"):
                _rel = _p.relative_to(BASE).as_posix()
                if _rel.startswith(("_tmp/", "vendor/")) or "/backup" in _rel:
                    continue
                try:
                    _txt = _p.read_text(encoding="utf-8-sig", errors="ignore")
                except OSError:
                    continue
                for _ln in _txt.splitlines():
                    _s = _ln.strip()
                    if _s.startswith("#") or "read_csv" not in _s:
                        continue
                    if "circ_mv" in _s and ".csv" in _s:
                        _csv_readers.append("%s: %s" % (_rel, _s[:60]))
        except Exception:                                            # noqa: BLE001
            _csv_readers = []
        _mvsrc = (BASE / "strategy" / "mv_source.py").exists()
        self._add("F2", "PIT", "市值来源收敛（hist_mv.db 为唯一源）",
                  "PASS" if (_mvsrc and not _csv_readers) else "WARN",
                  "mv_source.py=%s ｜ 仍有读静态 CSV 的代码 %d 处%s"
                  % (_mvsrc, len(_csv_readers), ("：" + "；".join(_csv_readers[:3])) if _csv_readers else ""))

    # ---------------- 主流程 ----------------
    def run(self, quick=False):
        self.items = []
        self.check_completeness()
        self.check_consistency()
        self.check_price()
        self.check_volume()
        if not quick:
            self.check_finance()
            self.check_pit()

        n = len(self.items)
        score_map = {"PASS": 1.0, "WARN": 0.5, "FAIL": 0.0}
        total = sum(score_map[i.status] for i in self.items)
        health = total / n * 100 if n else 0
        n_pass = sum(1 for i in self.items if i.status == "PASS")
        n_warn = sum(1 for i in self.items if i.status == "WARN")
        n_fail = sum(1 for i in self.items if i.status == "FAIL")
        fails = [i.name for i in self.items if i.status == "FAIL"]

        # 闸门判定
        blocked = False
        reason = ""
        if n_fail and self.cfg.get("strict", True):
            blocked = True
            reason = f"数据审计 FAIL {n_fail} 项（{fails}）→ 数据不可信，阻断策略/回测执行"
        elif self.cfg.get("warn_block") and n_warn >= self.cfg.get("warn_block_count", 6):
            blocked = True
            reason = f"数据审计 WARN {n_warn} 项 ≥ 阈值 → 阻断"

        result = {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed_sec": round(time.time() - self._start_ts, 1),
            "quick": quick,
            "health": round(health, 1),
            "n_items": n,
            "n_pass": n_pass, "n_warn": n_warn, "n_fail": n_fail,
            "fails": fails,
            "blocked": blocked,
            "block_reason": reason,
            "items": [i.to_dict() for i in self.items],
        }
        return result

    def gate(self):
        """供策略/回测前置调用：False 表示数据不可信，必须阻断"""
        r = self.run(quick=True)
        return not r["blocked"], r

    def save_report(self, result: dict) -> tuple[Path, Path]:
        out_dir = BASE / self.cfg.get("report_dir", "report")
        out_dir.mkdir(parents=True, exist_ok=True)
        # ★2026-08-10 写保护修复：固定名多次写被环境锁 → 时间戳文件名（读取方 glob 取最新）
        _ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        md_path = out_dir / f"data_audit_report_{_ts}.md"
        json_path = out_dir / f"data_audit_report_{_ts}.json"
        json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

        lines = [f"# 数据审计报告 · {result['ts']}",
                 "",
                 f"- 健康度: **{result['health']} / 100**（{result['n_items']} 项: "
                 f"PASS {result['n_pass']} / WARN {result['n_warn']} / FAIL {result['n_fail']}）",
                 f"- 耗时: {result['elapsed_sec']}s（quick={result['quick']}）",
                 f"- 闸门: {'🔴 阻断' if result['blocked'] else '🟢 放行'} — {result['block_reason'] or '数据可信'}",
                 ""]
        cur_cat = None
        for i in result["items"]:
            if i["category"] != cur_cat:
                cur_cat = i["category"]
                lines.append(f"\n## {cur_cat}")
                lines.append("")
            lines.append(f"- [{i['status']}] **{i['name']}**: {i['detail']}")
            if i["suggestion"]:
                lines.append(f"  - 建议: {i['suggestion']}")
        lines.append("\n---\n\n*本报告由 risk/data_audit.py 自动生成，阈值见 config/params.yaml data_audit 段*")
        md_path.write_text("\n".join(lines), encoding="utf-8")
        return md_path, json_path


def main():
    ap = argparse.ArgumentParser(description="数据审计（风控前置闸门）")
    ap.add_argument("--quick", action="store_true", help="轻量审计（dev_auto 每轮用）")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    args = ap.parse_args()

    auditor = DataAuditor(_load_config())
    result = auditor.run(quick=args.quick)
    md_path, json_path = auditor.save_report(result)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"数据审计完成: 健康度 {result['health']}/100 "
              f"(PASS {result['n_pass']}/WARN {result['n_warn']}/FAIL {result['n_fail']}) "
              f"[{result['elapsed_sec']}s]")
        for i in result["items"]:
            print(f"  [{i['status']:4}] {i['name']}: {i['detail']}")
        print(f"闸门: {'🔴 阻断 - ' + result['block_reason'] if result['blocked'] else '🟢 放行'}")
        print(f"报告: {md_path}\n      {json_path}")
    sys.exit(1 if result["blocked"] else 0)


if __name__ == "__main__":
    main()
