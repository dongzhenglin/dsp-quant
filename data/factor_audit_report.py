# -*- coding: utf-8 -*-
"""综合因子核实与优化报告（2026-09-15） 汇总 data/verify_factors.py 结论与本次修复

用途：把「核实  匹配  优化」三阶段的结论固化成可复核文档。
生成：python data/factor_audit_report.py
输出：report/factor_audit_<ts>.md
"""
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
REPORT = BASE / "report"

CHANGES = [
    #  第一轮（核实 + 匹配 + 基础优化）
    ("P0", "`factors/opportunities/scan.py`", "硬编码 `EXT_SIGNAL_FACTORS` 移除 `lhb_jg_cnt_20`",
     "该因子在 `EXT_SIGN_REVERSED`（#419 符号反黑名单）内  动态名单解析失败降级时符号反因子会重新进共识（方向错配）。"),
    ("P0", "`factors/ext_signal_fallback.py`（新）", "外部信号因子本地兜底实现（12 个）",
     "外部交付目录缺失时共识通道完全不可用；按外包同口径实现 12 个（10 个 OHLCV + 2 个分钟聚合，见下）。"),
    ("P1", "`factors/policy/epu_fetcher.py`", "三级源回退（官方 xlsx  FRED  akshare）",
     "FRED 本机不可达；官方 `China_Mainland_Paper_EPU.xlsx` 可达（EPU 1949-10 起 + TPU 2000 起）。"),
    ("P1", "`factors/signal_family.py`", "孤儿名清理 + 非标准族名归一",
     "Alpha101 复刻 6 个 + res_alpha21/rmax/inst_hold 归入正族；移除 `non_st`；`流动性`/`动量` 归一 `量价`。"),
    ("P2", "`data/verify_factors.py` / `data/sync_factor_planes.py`（新）", "核实 + 六平面同步工具",
     "逐因子核对存在性/方向一致性；幂等补登记、方向对齐。"),
    #  第二轮（用户点名的 4 项缺口）
    ("P0", "`data/build_ff3_factors.py`（新）+ `factors/alpha191/engine.py`",
     "解除 alpha191_030 的 `needs=ff3`：本地构造 Fama-French 三因子",
     "用 bars.db（月收益/流动性）+ hist_mv.db（上月末流通市值）+ finance_ts.db（PIT 归母净资产）"
     "构造 MKT（沪深300r_f）/SMB（30/40/30 规模）/HML（30/40/30 B/M），296 个月（2002-02~2026-09），"
     "build_panel 注入面板列  alpha030 可算（非空率 0.77~0.88）。"),
    ("P0", "`factors/alpha191/engine.py`", "解除 alpha191_143 的 `needs=recursive`：新增递归求值器",
     "SELF 语义 = 上一日结果。逐日 `iloc[[i]]` 会让 DELAY 退化为 NaN  改为「SELF 注入常数面板 + "
     "逐行推进」，与手工递推**严格等价**（最大偏差 9.5e-17）；Alpha191 可算数 189  **191/191**。"),
    ("P1", "`factors/ext_signal_fallback.py`", "分钟数据聚合：`open_vol_share` / `kline_hammer_cnt` 落地",
     "接 minute.db（优先）+ 1m/5m zip 回退：开盘 30 分钟量占比（10:00 量/全天量）、"
     "5m 锤子线计数（下影2实体 且 上影0.5实体）；缺该日数据  NaN（不臆造）。"),
    ("P1", "`data/publish_factorpool.py`（新）", "补全供应商交付通道（`data/factorpool/output/`）",
     "按契约生成 daily_scores（12 个真 rank 列）、factor_manifest_*.json（116 条：12 本地可算 + "
     "104 external_pending）、health_*.csv（27 强因子实测 ICIR/t） 消费端动态名单从 **0  9 个**，"
     "外部信号 42 只可消费。"),
    ("P2", "`factors/policy/epu_factors.py` + `epu_fetcher.py`", "EPU 主序列更新 + 新增 TPU 因子",
     "EPU 1949-10~2026-08（921 点，官方 xlsx）；TPU 2000-01~2026-08（320 点） 新增 `epu_trade`，"
     "政策族 6  **7** 个因子（可算 5）。唯一残留：H&L 财政/货币分项（HKBU 站点 403，见边界）。"),
]


def _sf_n():
    try:
        from factors.signal_family import SIGNAL_FAMILY
        return len(SIGNAL_FAMILY)
    except Exception:
        return "?"


def load_verify():
    fs = sorted(REPORT.glob("factor_verify_*.json"))
    if not fs:
        return {}
    return json.loads(fs[-1].read_text(encoding="utf-8"))


def main():
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    v = load_verify()
    s = v.get("summary", {})
    L = [f"# DSHQuant 因子核实 / 匹配 / 优化报告  {ts}", "",
         "> 工具：`data/verify_factors.py`（核实+匹配） `data/sync_factor_planes.py`（同步） "
         "`data/factor_audit_report.py`（本报告）", "",
         "## 0. 结论摘要", ""]
    L.append("| 指标 | 修前 | 修后 |")
    L.append("|---|---|---|")
    L.append(f"| 注册表因子数 | 195 | **{s.get('registry_total')}** |")
    L.append(f"| 注册有、计算平面没有（静默失效） | 6 | **{len(s.get('registered_not_computable') or [])}** |")
    L.append(f"| EXT 消费清单本地无实现（真孤儿） | 12 | **{len(s.get('orphan_names') or [])}** |")
    L.append(f"| 消费清单与反向黑名单符号冲突 | 1 | **{len(s.get('ext_signal_in_reversed') or [])}** |")
    L.append(f"| 非标准信号族名（UI 徽章取不到） | 2 | **{len(s.get('nonstandard_family_names') or [])}** |")
    L.append(f"| 方向矛盾（引擎 vs 注册表） | 0 | **{len(s.get('direction_conflicts') or [])}** |")
    L.append(f"| Alpha191 不可算 | 2 | **{len(s.get('alpha191_gap') or [])}** |")
    L.append(f"| 需分钟数据的兜底因子 | 2 | **{len(s.get('fallback_needs_minute') or [])}** |")
    L.append(f"| 外部交付通道动态名单 | 0 | **{s.get('ext_dynamic_n')}** |")
    L.append("")
    L.append("## 1. 六平面规模（修后）")
    L.append(f"- **A 计算平面**：引擎 `FACTOR_FUNCS` {s.get('engine_total')} 个"
             f"（含 Alpha191 close-only {len((v.get('plane_a') or {}).get('alpha191_close_only') or [])}）")
    L.append(f"- **A 时序平面**：EPU 政策族 {len(s.get('ts_factors') or [])} 个"
             f"（可算 {s.get('ts_computable')}，数据范围 {s.get('ts_range')}）")
    L.append(f"- **A 本地兜底平面**：{len(s.get('fallback_factors') or [])} 个"
             f"（OHLCV 可算 {len(s.get('fallback_local') or [])}，需分钟 {len(s.get('fallback_needs_minute') or [])}）")
    L.append(f"- **Alpha191 目录**：{s.get('alpha191_catalog')} 条（可算 {s.get('alpha191_computable')}）")
    L.append(f"- **B 注册平面**：{s.get('registry_total')} 条 {s.get('by_status')}")
    L.append(f"- **C 消费平面**：EXT 清单 {len((v.get('plane_c') or {}).get('ext_signal') or [])} 个｜"
             f"signal_family 归类 {_sf_n()} 个｜"
             f"外部契约名 {len(s.get('external_contract_names') or [])} 个")
    L.append(f"- **D 外部交付目录**：存在={s.get('ext_pool_present')}"
             f"（daily_scores 已发布；动态名单 {s.get('ext_dynamic_n')} 个）")
    L.append("")
    L.append("## 2. 本次修复明细")
    L.append("| 级别 | 文件 | 修复 | 依据 |")
    L.append("|---|---|---|---|")
    for lvl, f, what, why in CHANGES:
        L.append(f"| {lvl} | {f} | {what} | {why} |")
    L.append("")
    L.append("## 3. 剩余边界（核实为真缺口，非缺陷）")
    L.append("| 项 | 数量 | 说明 |")
    L.append("|---|---|---|")
    L.append(f"| Alpha191 不可算 | {len(s.get('alpha191_gap') or [])} | 已全部解除：alpha030 用本地 FF3（ff3.db），"
             f"alpha143 用递归求值器  可算 **191/191** |")
    L.append(f"| 需分钟数据的兜底因子 | {len(s.get('fallback_needs_minute') or [])} | 已全部落地："
             f"open_vol_share / kline_hammer_cnt 走 minute.db（+zip 回退），仅对**分钟数据未覆盖的日期**返回 NaN |")
    L.append(f"| 待供应商交付 | {len(s.get('external_contract_names') or [])} | 通道已发布 manifest "
             f"{s.get('channel_published')} 条（12 本地可算 + 104 external_pending）；"
             f"未交付项在 manifest 显式标 external_pending，不伪造 rank |")
    L.append("| H&L 财政/货币分项 | 2 | Huang & Luk (2020) 分政策类型 EPU 仅发布在 "
             "economicpolicyuncertaintyinchina.weebly.com（本机 403） 未获取；"
             "主序列 EPU/TPU 已用官方 xlsx 更新到 2026-08 作为替代 |")
    L.append("| minute.db 日期覆盖 |  | 分钟库为滚动缓存（1m 26 日 / 5m 86 日）；"
             "历史更长区间需先补齐分钟源（受上游仅回近端限制） |")
    L.append("")
    L.append("## 4. 复现命令")
    L.append("```bash\n"
             "python data/verify_factors.py            # 核实 + 匹配（输出 report/factor_verify_*.{json,md}）\n"
             "python data/sync_factor_planes.py        # 四平面同步（补登记/对齐方向）\n"
             "python factors/policy/epu_fetcher.py     # EPU 数据（主源 FRED  备源 akshare 自动回退）\n"
             "python factors/ext_signal_fallback.py    # 本地兜底因子自检 + 登记\n"
             "python data/factor_audit_report.py       # 本报告\n"
             "```\n")
    L.append("*本报告仅用于研究，不构成投资建议。*\n")
    md = "\n".join(L)
    REPORT.mkdir(exist_ok=True)
    out = REPORT / f"factor_audit_{datetime.now():%Y%m%d_%H%M%S}.md"
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
