# -*- coding: utf-8 -*-
"""data/quality_gate.py —— 数据质量 findings + 影子门禁 ★2026-10-03 新增

要解决的真实问题
----------------
审计实测（2026-10-03）：
  · `data/daily_pipeline.py` 的 45 个步骤里，任一失败后**仍然继续跑完全部**
    （`:102` 只把步骤名追加进 FAILED_STEPS），最后才 `exit(1)`（`:359`）
    ⇒ 坏/旧数据上照样产出「当日」结论。
  · `health_check()` 的布尔返回在 `:266` 被**丢弃** —— 一项纯信息性打印。
  · **10 个质量脚本没有任何调用方**（只能人工跑）：`coverage_audit` / `verify_coverage` /
    `final_coverage_report` / `data_coverage_report` / `audit_history_coverage` /
    `audit_data_assets` / `verify_evening_chain` / `verify_factors` / `factor_health_check` /
    `report_gpcw_gaps`。
  · 陈旧数据无人报警：`index_daily.db` 滞后 25 天（且无消费者，管道仍在每天维护它）、
    `bars.db hfq` 滞后 22 天、`rzrq_stock.margin_stock` 滞后 23 天。
  · 单位口径靠注释：`pe_ttm` 两源中位差 174%、`ps_ttm` 258% 却能共存。

本模块做什么
------------
把「检查」与「处置」分开：
  1. 用统一 findings 契约收集证据（契约自检 / 陈旧度 / 单位一致性 / 既有检查脚本）；
  2. 门禁三档 `off | shadow | block`，**默认 shadow** —— 只把「本会拦下什么」
     记成不可变证据（`logs/quality_gate/<日期>.jsonl`），先积累再开闸；
  3. shadow 档**绝不改变日链的退出码**，所以它不会成为新的故障源。

为什么默认 shadow 而不是直接 block
----------------------------------
CNEquity 的做法（`steps/finalize.py:977-987`）在注释里说得很直白：审计跑在 compact
之后，从来无法阻止发布；所以先开影子模式，对着实测证据打开开关，而不是猜它本来
会拦下多少次运行。DSHQuant 这里同理：先让 `--mode shadow` 跑两周，
看 `logs/quality_gate/*.jsonl` 里 `would_block` 的分布，再决定阈值。

用法
----
  python data/quality_gate.py                     # shadow（默认）：记录，不改退出码
  python data/quality_gate.py --mode block        # 有 error 即退出码 1
  python data/quality_gate.py --json              # 机器读
  python data/quality_gate.py --full              # 额外跑既有 10 个检查脚本（慢）
  python data/quality_gate.py --refresh-contract  # 先重扫契约再检查
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.data_contract import (  # noqa: E402
    CONTRACT_PATH, DB_ROOTS, QUERY_BUDGET, _connect, export_contract, load_contract,
    scan_all, validate_contract,
)

GATE_DIR = BASE / "logs" / "quality_gate"
FINDINGS_DIR = BASE / "logs" / "quality"
VERDICT_FILE = GATE_DIR / "verdict_latest.json"
MODES = ("off", "shadow", "block")

# 既有质量脚本 → (脚本相对路径, 超时秒, 该脚本的"失败"语义)
# 只在 --full 下运行；日常 shadow 模式不跑它们，避免把日链拖长。
LEGACY_CHECKS: tuple[tuple[str, int, str], ...] = (
    ("data/verify_coverage.py", 900, "覆盖完整性（有缺口即 rc=1）"),
    ("data/verify_evening_chain.py", 120, "晚间链 13 环节（调 :8787）"),
    ("data/verify_factors.py", 900, "因子全量核实"),
    ("data/factor_health_check.py", 900, "因子体检"),
    ("data/coverage_audit.py", 1200, "覆盖审计 + --integrity"),
    ("data/audit_history_coverage.py", 900, "各类型历史覆盖"),
    ("data/report_gpcw_gaps.py", 300, "gpcw 缺口 / avail_date PIT 统计"),
    ("data/audit_data_assets.py", 300, "数据资产审计"),
    ("data/data_coverage_report.py", 300, "全数据集覆盖率"),
    ("data/final_coverage_report.py", 600, "覆盖完整度总报告"),
)

SOURCE_SNAPSHOT = {}   # 由 contract 填充

# 全表 MAX 的回退预算。比普通查询宽松（这是可靠性兜底），但仍有上限：
# 「无结果就报 warning」比「跑十分钟」和「报错值」都好。
FULL_SCAN_BUDGET = 45.0
UNIT_CHECK_BUDGET = 60.0


# --------------------------------------------------------------- findings
def finding(kind: str, severity: str, message: str, **ev) -> dict:
    f = {"check": kind, "severity": severity, "message": message}
    f.update(ev)
    return f


def _parse_date(s) -> date | None:
    if not s:
        return None
    s = str(s).strip()
    for fmt, cut in (("%Y-%m-%d", 10), ("%Y%m%d", 8)):
        try:
            return datetime.strptime(s[:cut], fmt).date()
        except Exception:
            continue
    return None


# ------------------------------------------------------------------ 检查
def check_contract(contract: dict, today: date) -> list[dict]:
    """契约自检：结构错误 + 陈旧度（把「新鲜度不等于历史完整」变成可判定项）。"""
    out: list[dict] = []
    for e in validate_contract(contract):
        out.append(finding("contract_validate", "error", e))
    for name, d in (contract.get("datasets") or {}).items():
        if d.get("root") != "cache":
            continue
        msd = d.get("max_staleness_days")
        end = _parse_date(d.get("coverage_end"))
        if msd and end:
            lag = (today - end).days
            if lag > int(msd):
                out.append(finding(
                    "staleness", "error",
                    f"{name} 滞后 {lag} 天（阈值 {msd} 天，最后 {d.get('coverage_end')}）",
                    dataset=name, lag_days=lag, threshold=int(msd),
                    coverage_end=d.get("coverage_end")))
            elif lag > int(msd) - 1:
                out.append(finding("staleness", "warning",
                                   f"{name} 临近阈值：滞后 {lag} 天（阈值 {msd}）",
                                   dataset=name, lag_days=lag))
        # 声明了 source 列却一个取值都没有 → 表是空的。
        # ★必须区分「快照没取到」与「表里真的没有」：DISTINCT source 在无索引大表上
        #   会超预算，source_values 会留空。不区分就会对 bars.db/minute.db/valuation.db
        #   报出假 warning（实测 8 条），而假 warning 会让这份报告没人看。
        if d.get("source_column") and d.get("source_values_complete") \
                and not (d.get("source_values") or []):
            out.append(finding("empty_source_table", "warning",
                               f"{name} 有 source 列但无任何取值（空表？）", dataset=name))
        elif d.get("source_column") and not d.get("source_values_complete"):
            out.append(finding("source_snapshot_incomplete", "info",
                               f"{name} 的 source 取值快照未取全（大表超预算），本次不判定是否为空",
                               dataset=name))
    return out


def _code_variants(code: str) -> tuple[str, ...]:
    """代码写法变体。★必须试多种：审计实测 `rzrq_stock.db::margin_stock` 里
    6 位裸码 6,806,691 行、带后缀 6,660 行**并存**（`AGENTS.md` 也警告过）。
    只按一种写法采样会匹配不到任何行，于是得到**事实错误的**「最新日期」
    （实测曾把 margin_stock 报成 2021-06-30，而真实是 2026-09-07）。"""
    bare = code.split(".")[0]
    out = [code, bare]
    if code.endswith(".SH"):
        out.append("sh." + bare)
    elif code.endswith(".SZ"):
        out.append("sz." + bare)
    return tuple(dict.fromkeys(out))


def _bounded_max(con, table: str, dcol: str, budget: float = QUERY_BUDGET) -> tuple[str | None, str]:
    """有界的 MAX(日期)。返回 (值, 状态)。

    ★背景：bars.db（3,886 万行）上**没有以 date 打头的索引**（现有索引是
    `(code,adjust,date)`），所以裸 `SELECT MAX(date)` 会全表扫描并必定超预算
    （实测 'interrupted'）。但 `SELECT MAX(date) WHERE code=?` 能走索引前缀，
    单票毫秒级。于是取一个高流动性样本，用「其中最新的那天」代表全表最新
    ——样本票每个交易日都有数据。

    ★空结果必须返回 (None, 'no_rows') 而不是空串：否则上层会把
    「这个代码写法不存在」误判成「这只票没有数据」，进而算出错误的新鲜度。
    """
    sample = ["600519.SH", "000001.SZ", "600036.SH", "000002.SZ", "601318.SH",
              "600000.SH", "000858.SZ", "600030.SH", "002594.SZ", "300750.SZ",
              "601398.SH", "600887.SH", "000651.SZ", "600276.SH", "601888.SH"]
    t0 = time.time()
    best, hits = None, 0
    for code in sample:
        if time.time() - t0 > budget:
            return (best, "timeout_partial") if best else (None, "no_rows")
        # ★对**每一种写法都求 MAX 再取最大**，不能匹配到一种就 break。
        #   实测 rzrq_stock.db::margin_stock：`600519.SH` 4 行、最新 2021-06-30；
        #   `600519` 3,976 行、最新 2026-09-07。同表两种写法覆盖**不同时间区间**，
        #   先匹配到后缀就 break 会得出 1921 天这种事实错误的滞后值。
        got_any = False
        for variant in _code_variants(code):
            try:
                row = con.execute(
                    f'SELECT MAX("{dcol}") FROM "{table}" WHERE code=?', (variant,)).fetchone()
            except Exception:
                continue
            v = row[0] if row else None
            if v:
                got_any = True
                if best is None or str(v) > str(best):
                    best = str(v)
        if got_any:
            hits += 1
    if best is None:
        return None, "no_rows"
    return best, f"sample_scan(hits={hits}/{len(sample)})"


def check_freshness_probe(contract: dict, today: date) -> list[dict]:
    """对**核心大表**实测最新日期，与契约记录比对——契约是快照，可能滞后。

    只探少量关键表，避免质量检查本身变成重活。
    """
    out: list[dict] = []
    targets = {
        "cache/bars.db::daily_bar": ("bars.db", "daily_bar", "date"),
        "cache/valuation.db::valuation_daily": ("valuation.db", "valuation_daily", "date"),
        "cache/rzrq_stock.db::margin_stock": ("rzrq_stock.db", "margin_stock", "date"),
        "cache/moneyflow.db::moneyflow_daily": ("moneyflow.db", "moneyflow_daily", "date"),
        "cache/gdhs_full.db::gdhs": ("gdhs_full.db", "gdhs", "ann_date"),
        "cache/lhb_full.db::lhb_detail": ("lhb_full.db", "lhb_detail", "date"),
    }
    for dsname, (dbf, table, dcol) in targets.items():
        d = (contract.get("datasets") or {}).get(dsname)
        if not d:
            continue
        p = None
        for r, dirp in DB_ROOTS:
            if r == "cache" and (dirp / dbf).exists():
                p = dirp / dbf
                break
        if p is None:
            out.append(finding("freshness_probe", "warning", f"{dsname} 文件缺失"))
            continue
        try:
            con = _connect(p)
            # ★顺序：先试**有界全表 MAX**（对大多数表它不到 1 秒，是精确值）；
            #   只有它超预算（如 bars.db 3,886 万行、无 date 前缀索引）才退回
            #   按票采样。采样对「不同 code 覆盖不同时间区间」的表会低估
            #   （实测 gdhs 采样得 2026-08-29，全表真值 2026-09-30），
            #   所以它只能是兜底，不能是首选。
            mx, how = None, ""
            t0 = time.time()
            state = {"abort": False}

            def handler():
                if time.time() - t0 > FULL_SCAN_BUDGET:
                    state["abort"] = True
                    return 1
                return 0

            con.set_progress_handler(handler, 200000)
            try:
                row = con.execute(f'SELECT MAX("{dcol}") FROM "{table}"').fetchone()
            finally:
                con.set_progress_handler(None, 200000)
            el = time.time() - t0
            if state["abort"] or el > FULL_SCAN_BUDGET:
                mx, how = _bounded_max(con, table, dcol)
                if how.startswith("sample_scan"):
                    how += f"｜全表 MAX 超预算({el:.0f}s)，此为**采样下界**"
            else:
                mx = row[0] if row else None
                how = f"full_scan({el:.1f}s)"
            con.close()
            end = _parse_date(mx)
            if end is None:
                out.append(finding("freshness_probe", "warning",
                                   f"{dsname} 无法解析最新日期 {mx!r}"))
                continue
            lag = (today - end).days
            sev = "error" if lag > 10 else ("warning" if lag > 4 else "info")
            out.append(finding("freshness_probe", sev,
                               f"{dsname} 实测最新 {mx}（滞后 {lag} 天，{how}）",
                               dataset=dsname, max_date=str(mx), lag_days=lag, method=how))
        except Exception as e:
            out.append(finding("freshness_probe", "warning",
                               f"{dsname} 探测失败：{str(e)[:100]}"))
    return out


def check_raw_archive(days_warn: int = 3) -> list[dict]:
    """检查原始响应归档是否在正常积累。

    ★为什么这条检查值得存在：归档是**只增不减**的证据链，它的失效是静默的 ——
    没归档和「那天上游没数据」在结果上看起来一样。已经吃过一次同样的亏：
    指数估值缺 8.5 个月，直到审计才发现。所以把「最近一次归档距今多久」
    变成一条 finding，而不是等人想起来去看目录。
    """
    out: list[dict] = []
    try:
        from data.raw_archive import archive_root, _enabled
    except Exception as e:
        return [finding("raw_archive", "warning", f"无法导入 raw_archive：{e}")]
    root = archive_root()
    if not root.exists():
        out.append(finding("raw_archive", "info",
                           f"归档目录尚不存在（{root}）—— 7 号改造已就位但未启用"))
        return out
    n = 0
    latest = None
    for side in root.rglob("*.json"):
        if side.name.startswith("_"):
            continue
        n += 1
        try:
            rec = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            continue
        ca = rec.get("captured_at") or ""
        if ca and (latest is None or ca > latest):
            latest = ca
    enabled = False
    try:
        enabled = bool(_enabled())
    except Exception:
        pass
    if n == 0:
        out.append(finding("raw_archive", "warning",
                           f"归档目录存在但**一条都没有**（启用={enabled}）；"
                           f"若长期如此，说明 capture 通道没接上或处于 dry-run",
                           path=str(root), enabled=enabled))
        return out
    lag = None
    if latest:
        d = _parse_date(latest)
        if d:
            lag = (date.today() - d).days
    if lag is not None and lag > days_warn:
        out.append(finding("raw_archive", "warning",
                           f"最近一条归档距今 {lag} 天（{latest}）—— 归档可能在静默失效",
                           latest=latest, lag_days=lag, n_records=n))
    else:
        out.append(finding("raw_archive", "info",
                           f"归档 {n} 条，最近 {latest}（启用={enabled}）",
                           n_records=n, latest=latest, enabled=enabled))
    return out


def check_units(contract: dict, min_rows: int = 200) -> list[dict]:
    """按源分组的中位数单位校验：amount ≈ close × volume。

    这个恒等式 DSHQuant 已经手工算过（`data/sector_research.py:172-173` 实测
    tencent 1.0006 / akshare 1.0023 / baidu-qfq 1.0078），但结论只写在注释里。
    这里把它变成每天可跑的检查。**必须按 source 分组**：混源取中位数既不在 1
    也不在 100，一个坏 adapter 会被整体市场票数淹没。
    """
    out: list[dict] = []
    targets = [
        # ★用**日期下界**而不是 `ORDER BY date DESC LIMIT N`：后者要扫全表再排序
        #   （bars.db 上实测 >60s 超预算）。`date >= ?` 虽然用不上
        #   (code,adjust,date) 索引的中间列，但只读最近一段分区，实测可控。
        ("bars.db", "daily_bar", {"adjust": "qfq"}, "2026-01-01"),
    ]
    for dbf, table, where, since in targets:
        p = None
        for r, dirp in DB_ROOTS:
            if r == "cache" and (dirp / dbf).exists():
                p = dirp / dbf
                break
        if p is None:
            continue
        whr = " AND ".join(f"{k}=?" for k in where) or "1=1"
        params = list(where.values()) + [since]
        sql = (f'SELECT source, amount, close, volume FROM "{table}" '
               f'WHERE {whr} AND date>=? AND amount>0 AND close>0 AND volume>0')
        try:
            con = _connect(p)
            t0 = time.time()
            state = {"abort": False}

            def handler():
                if time.time() - t0 > UNIT_CHECK_BUDGET:
                    state["abort"] = True
                    return 1
                return 0

            con.set_progress_handler(handler, 500000)
            try:
                rows = con.execute(sql, params).fetchall()
            finally:
                con.set_progress_handler(None, 500000)
            con.close()
        except Exception as e:
            out.append(finding("unit_check", "warning", f"{table} 单位校验失败：{str(e)[:100]}"))
            continue
        if state["abort"]:
            out.append(finding("unit_check", "warning",
                               f"{table} 单位校验超预算（>{UNIT_CHECK_BUDGET:.0f}s）——"
                               f"**本次不下单位结论**（不是通过）"))
            continue
        import statistics
        by_src: dict[str, list[float]] = {}
        for src, amount, close, vol in rows:
            try:
                r = float(amount) / (float(close) * float(vol))
            except Exception:
                continue
            if r <= 0:
                continue
            by_src.setdefault(str(src), []).append(r)
        for src, ratios in sorted(by_src.items()):
            if len(ratios) < min_rows:
                out.append(finding("unit_check", "info",
                                   f"{table}[{src}] 样本 {len(ratios)} < {min_rows}，不判定"))
                continue
            med = statistics.median(ratios)
            if not (0.8 <= med <= 1.25):
                out.append(finding(
                    "unit_check", "error",
                    f"{table}[{src}] 单位恒等式违约：中位 amount/(close×volume)={med:.4f} "
                    f"（期望≈1.0；{med*100:.0f} 附近说明 volume 可能按「手」，"
                    f"1/{med:.0f} 附近说明 amount 单位不是元）",
                    table=table, source=src, median_ratio=round(med, 6), n=len(ratios)))
            else:
                out.append(finding("unit_check", "info",
                                   f"{table}[{src}] 单位一致（中位 {med:.4f}, n={len(ratios)}）"))
    return out


def check_legacy(today: date, timeout_scale: float = 1.0) -> list[dict]:
    """把 10 个「无调用方」的既有质量脚本纳管：跑它、记录 rc 与输出尾部。"""
    out: list[dict] = []
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["LWQUANT_CACHE_DIR"] = str(BASE / "data")
    py = sys.executable
    for rel, timeout, desc in LEGACY_CHECKS:
        p = BASE / rel
        if not p.exists():
            out.append(finding("legacy_check", "info", f"{rel} 不存在，跳过", script=rel))
            continue
        t0 = time.time()
        try:
            r = subprocess.run([py, "-X", "utf8", str(p)], cwd=str(BASE), env=env,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=int(timeout * timeout_scale))
            rc, el = r.returncode, round(time.time() - t0, 1)
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-3:]
            tail = [x.strip()[:160] for x in tail if x.strip()]
            sev = "info" if rc == 0 else "error"
            out.append(finding("legacy_check", sev,
                               f"{rel} rc={rc} ({el}s) — {desc}",
                               script=rel, rc=rc, elapsed_s=el, tail=tail))
        except subprocess.TimeoutExpired:
            out.append(finding("legacy_check", "warning",
                               f"{rel} 超时（>{timeout}s）", script=rel))
        except Exception as e:
            out.append(finding("legacy_check", "warning",
                               f"{rel} 执行异常：{str(e)[:120]}", script=rel))
    return out


# ------------------------------------------------------------------ 门禁
def run_gate(mode: str, today: date, refresh: bool, full: bool) -> dict:
    findings: list[dict] = []
    if mode == "off":
        return {"mode": mode, "skipped": True, "findings": [], "by_severity": {}}

    contract: dict
    if refresh or not CONTRACT_PATH.exists():
        print("[quality_gate] 重扫契约 …")
        specs = scan_all(workers=4)
        contract = export_contract(specs)
    else:
        contract = load_contract()

    findings += check_contract(contract, today)
    findings += check_freshness_probe(contract, today)
    findings += check_units(contract)
    findings += check_raw_archive()
    if full:
        findings += check_legacy(today)

    by_sev: dict[str, int] = {}
    for f in findings:
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
    errors = by_sev.get("error", 0)
    would_block = errors > 0
    verdict = {
        "schema": "dshquant.quality-gate/1",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "full": bool(full),
        "contract_fingerprint": contract.get("fingerprint"),
        "contract_datasets": contract.get("dataset_count"),
        "by_severity": by_sev,
        "error_count": errors,
        "would_block": would_block,
        "blocked": bool(would_block and mode == "block"),
        "findings": findings,
    }
    return verdict


def write_evidence(verdict: dict) -> None:
    """不可变证据：按日追加 JSONL（同一天多次运行都留痕，不覆盖）。"""
    GATE_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y%m%d")
    line = json.dumps({
        "ts": verdict["generated_at"], "mode": verdict["mode"],
        "by_severity": verdict["by_severity"], "error_count": verdict["error_count"],
        "would_block": verdict["would_block"], "blocked": verdict["blocked"],
        "contract_fingerprint": verdict["contract_fingerprint"],
        "findings": [{"check": f["check"], "severity": f["severity"],
                      "message": f["message"][:200],
                      "dataset": f.get("dataset") or f.get("script") or f.get("table")}
                     for f in verdict["findings"] if f["severity"] != "info"],
    }, ensure_ascii=False)
    with open(GATE_DIR / f"{day}.jsonl", "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    # 最新画像（人读）
    tmp = VERDICT_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(
        {k: v for k, v in verdict.items() if k != "findings"}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    os.replace(tmp, VERDICT_FILE)
    # 可读 findings（与既有的 logs/quality* 风格一致）
    FINDINGS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    (FINDINGS_DIR / f"findings_{stamp}.json").write_text(
        json.dumps(verdict, ensure_ascii=False, indent=1), encoding="utf-8")
    (FINDINGS_DIR / "findings_latest.json").write_text(
        json.dumps(verdict, ensure_ascii=False, indent=1), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="数据质量 findings + 影子门禁")
    ap.add_argument("--mode", default=os.environ.get("DSQ_QUALITY_GATE", "shadow"),
                    choices=MODES, help="off / shadow（默认，不改退出码）/ block")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--full", action="store_true", help="额外跑既有 10 个检查脚本（慢）")
    ap.add_argument("--refresh-contract", action="store_true", help="先重扫契约")
    ap.add_argument("--today", default=None, help="覆盖「今天」（测试用，YYYY-MM-DD）")
    args = ap.parse_args(argv)

    today = _parse_date(args.today) or date.today()
    t0 = time.time()
    v = run_gate(args.mode, today, args.refresh_contract, args.full)
    elapsed = round(time.time() - t0, 1)

    if args.mode != "off":
        write_evidence(v)

    if args.json:
        print(json.dumps(v, ensure_ascii=False, indent=1))
    else:
        if v.get("skipped"):
            print("[quality_gate] mode=off：跳过")
            return 0
        print(f"[quality_gate] mode={v['mode']}  {elapsed}s  "
              f"契约={str(v['contract_fingerprint'])[:16]}…  数据集={v['contract_datasets']}")
        print(f"  severities: {v['by_severity']}")
        shown = 0
        for f in v["findings"]:
            if f["severity"] == "info":
                continue
            tag = {"error": "ERR ", "warning": "WARN"}.get(f["severity"], "    ")
            print(f"  {tag} [{f['check']}] {f['message'][:150]}")
            shown += 1
            if shown >= 40:
                print(f"  … 另有 {sum(1 for x in v['findings'] if x['severity']!='info')-shown} 条")
                break
        if v["would_block"]:
            if v["mode"] == "block":
                print(f"  ⇒ block 档：{v['error_count']} 个 error，本步骤失败")
            else:
                print(f"  ⇒ shadow 档：{v['error_count']} 个 error，"
                      f"**本会拦下本次运行**，但影子模式不改变退出码")
                print(f"     证据：logs/quality_gate/{datetime.now():%Y%m%d}.jsonl")
        else:
            print("  ⇒ 无 error")

    # ★ 退出码策略：只有 block 档且真有 error 才非零。
    #   shadow 档**绝不**改变退出码——否则一个用来积累证据的检查会变成新的故障源。
    if v.get("blocked"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
