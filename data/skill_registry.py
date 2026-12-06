# -*- coding: utf-8 -*-
r"""data/skill_registry.py — 技能 / Agent 生态注册表（★R711，参照 github.com/quantskills/quantskills）

## 为什么要这个模块（对标 quantskills 的哪一部分）

quantskills 那套目录不是"手写一份清单"，而是**单向生成链**（其设计稿 §3/§9/§11）：

    分类学 schema + 每个仓库根声明（SKILL.md frontmatter）
                    │ validate + normalize
                    ▼
        带 snapshot_id 的完整 registry 快照
            ├─ registry.json（机器读）
            ├─ README / Pages（人读，同一 snapshot_id）
            └─ GitHub description（另行授权才写）

三条关键工程约束（本模块照搬）：
1. **一源一物**：事实写在**每个技能自己的根声明**里，注册表是**生成物**，禁止人工修补；
2. **闭集校验**：声明字段是封闭集合，未知键直接报错（拼写错误不得被静默忽略）；
3. **故障安全**：构建先写临时目录 → 校验计数/id → 原子替换；任一步失败**保留上一份完整快照**，
   绝不用"成功子集"覆盖（否则页面会显示一个看起来新鲜、实际缺项的目录）。

## 本仓落地差异（如实声明）

| quantskills | 本模块 |
|---|---|
| 前端/README/Pages 三份展示物 | 只生成 `registry.json` + `registry.md` + `agent_manifest.json`（页面走 `/api/live/skills*`） |
| 158 个仓 × 5 运行时（cursor/claude/codex/hermes/openclaw） | 17 技能 + 1 Agent 预设 × 1 运行时（DeepSeek Harness） |
| `quantSkills` 命名空间（v2.0.0） | `dshQuant` 命名空间（v1.0.0）—— 字段更少，只保留能**被机器验证**的那些 |
| Envelope v1 + 8 个数据 Profile | **不做**：本仓数据契约由 `docs/数据边界全量明细.md` 与各 loader 承担，重复造会分叉 |
| 兼容性矩阵 compatible/adapter-required/… | **不做**：本仓技能是同仓脚本，不跨仓组合；只校验 `entrypoints` **真实存在** |

★ 声明块放在 `metadata.dshQuant`（技能）与 `dshQuant`（Agent 预设）里，**不改 DSH 技能 schema**
  （`name`/`description`/`whenToUse`/`metadata` 四个既有键一概不动）⇒ DSH 侧加载行为不变。

## 用法

    from data.skill_registry import load_taxonomy, collect_assets, build_snapshot
    tax = load_taxonomy(); assets = collect_assets()
    snap = build_snapshot(tax, assets)          # 含 errors/coverage/gaps
    # 命令行入口见 scripts/build_skill_registry.py（--check / --write / --json）
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

__all__ = ["BASE", "SKILLS_DIR", "PRESETS_DIR", "OUT_DIR", "CONFIG", "CONFIG_FALLBACK",
           "DEFAULTS", "DEFAULTS_GOVERNANCE", "DECL_KEYS", "load_taxonomy", "parse_frontmatter",
           "collect_assets", "validate_asset", "build_snapshot", "write_snapshot",
           "load_snapshot", "brief", "render_md", "canonical_id"]

SKILLS_DIR = BASE / "assets" / "skills"
PRESETS_DIR = BASE / "harness" / "home" / ".agent-presets"
OUT_DIR = BASE / "output" / "skill_registry"
CONFIG = BASE / "config" / "skill_taxonomy.yaml"
CONFIG_FALLBACK = BASE / "config" / "skill_taxonomy.yaml.example"

SCHEMA_VERSION = "1.0.0"

#: 声明块的**闭集**字段（出现未知键 ⇒ 校验失败；这是"拼写错误不被静默忽略"的实现）
DECL_KEYS = ("schema_version", "project_type", "category", "subcategory", "workflow",
             "interface", "summary_zh", "status", "license", "risk_note", "maintainer")
WORKFLOW_KEYS = ("primary_stage", "workflow_stages")
INTERFACE_KEYS = ("mode", "reason", "entrypoints")
ENTRY_KEYS = ("kind", "path", "args")
PROJECT_TYPES = ("skill", "agent")
STATUSES = ("active", "draft", "deprecated")

DEFAULTS_GOVERNANCE = {"forbidden_claims": ["保证收益", "稳赚", "必赚", "躺赚", "无风险套利", "包赚"],
                       "risk_categories": ["04", "05"], "require_license": True,
                       "summary_max_chars": 200, "require_entrypoints_exist": True}

#: 配置缺失时的兜底分类学（★与 config/skill_taxonomy.yaml 同构；缺配置不崩、但会写 warning）
DEFAULTS = {
    "version": 1, "schema_version": SCHEMA_VERSION, "organization": "dshquant",
    "domains": {
        "01": {"name": "数据与数据资产", "subcategories": {"01.data-connectors": "数据源与连接器",
                                                         "01.pit-quality": "PIT 与数据质量"}},
        "02": {"name": "因子研究", "subcategories": {"02.factor-generation": "因子生成",
                                                    "02.factor-evaluation": "因子评价",
                                                    "02.factor-workflow": "因子挖掘工作流"}},
        "03": {"name": "回测验证", "subcategories": {"03.backtest-engine": "回测引擎",
                                                    "03.backtest-acceptance": "回测验收",
                                                    "03.bias-audit": "偏差与前视审计"}},
        "04": {"name": "风险监控", "subcategories": {"04.market-regime": "市场状态",
                                                    "04.alerts": "自动预警"}},
        "05": {"name": "交易自动化", "subcategories": {"05.orders-execution": "仓位与订单",
                                                     "05.paper-live": "模拟与实盘"}},
        "06": {"name": "研究与情报", "subcategories": {"06.investor-distillation": "牛散与投资者蒸馏"}},
        "07": {"name": "生态与工程", "subcategories": {"07.skill-catalog": "技能目录与治理",
                                                     "07.agent-presets": "Agent 预设"}},
    },
    "stages": ["data-ingestion", "data-quality", "factor-generation", "backtesting", "evaluation",
               "risk", "monitoring", "execution", "reporting", "research", "knowledge",
               "orchestration"],
    "views": {"数据基础": ["data-ingestion", "data-quality"],
              "因子研究": ["factor-generation"], "回测验证": ["backtesting", "evaluation"],
              "风险监控": ["risk", "monitoring"], "交易自动化": ["execution", "reporting"],
              "研究与治理": ["research", "knowledge", "orchestration"]},
    "interface_modes": ["structured", "hybrid", "natural-language", "not-applicable"],
    "not_applicable_reasons": ["natural-language-only", "report-only", "orchestration-only"],
    "governance": dict(DEFAULTS_GOVERNANCE),
}


# ---------------------------------------------------------------- 配置
def load_taxonomy(path: str | Path | None = None) -> dict:
    """读分类学（缺失 → 回退 .example → 内置 DEFAULTS）；返回带 `warnings` 的 dict"""
    warn: list[str] = []
    p = Path(path) if path else (CONFIG if CONFIG.exists() else CONFIG_FALLBACK)
    doc: dict = {}
    if Path(p).exists():
        try:
            doc = yaml.safe_load(Path(p).read_text(encoding="utf-8")) or {}
        except Exception as e:                                     # noqa: BLE001
            warn.append(f"分类学解析失败（回退内置默认）：{type(e).__name__}: {e}")
            doc = {}
    else:
        warn.append(f"未找到 {CONFIG}（也未见 .example）⇒ 使用内置最小分类学")
    tax = dict(DEFAULTS)
    for k in ("version", "schema_version", "organization", "domains", "stages",
              "views", "interface_modes", "not_applicable_reasons"):
        if doc.get(k) is not None:
            tax[k] = doc[k]
    gov = dict(DEFAULTS_GOVERNANCE)
    gov.update({k: v for k, v in (doc.get("governance") or {}).items() if v is not None})
    tax["governance"] = gov
    tax["source"] = str(p)
    tax["warnings"] = warn
    if not isinstance(tax.get("stages"), list) or not tax["stages"]:
        warn.append("stages 为空/非法 ⇒ 回退内置")
        tax["stages"] = list(DEFAULTS["stages"])
    return tax


def subcategory_map(tax: dict) -> dict[str, str]:
    """`{subcategory_id: domain_id}`（供校验与覆盖率统计）"""
    out = {}
    for did, dom in (tax.get("domains") or {}).items():
        for sid in ((dom or {}).get("subcategories") or {}):
            out[str(sid)] = str(did)
    return out


# ---------------------------------------------------------------- 解析
def parse_frontmatter(text: str) -> tuple[dict, str, str | None]:
    """拆 YAML frontmatter → `(meta, body, error)`

    ★ 只认**文件开头**的 `---` 块（与 DSH/Jekyll 一致）；BOM 先剥掉。
      解析失败返回 `(…, …, "错误信息")`，**不抛异常**（一个坏技能不该让整份注册表崩）。
    """
    s = text.lstrip("\ufeff")
    if not s.startswith("---"):
        return {}, s, "缺少 YAML frontmatter（文件必须以 --- 开头）"
    end = s.find("\n---", 3)
    if end < 0:
        return {}, s, "frontmatter 未闭合（缺少结束的 ---）"
    head = s[3:end]
    body = s[end + 4:]
    try:
        doc = yaml.safe_load(head) or {}
    except Exception as e:                                          # noqa: BLE001
        return {}, body, f"frontmatter YAML 解析失败：{type(e).__name__}: {e}"
    if not isinstance(doc, dict):
        return {}, body, "frontmatter 不是映射（key: value）"
    return doc, body, None


def canonical_id(obj) -> str:
    """规范化 JSON 的 sha256（用于 snapshot_id 与逐资产 id；同一内容必得同一 id）"""
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _skill_assets() -> list[dict]:
    out = []
    for p in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        raw = p.read_text(encoding="utf-8", errors="replace")
        meta, body, err = parse_frontmatter(raw)
        out.append({"name": p.parent.name, "project_type": "skill", "path": p,
                    "meta": meta, "body": body, "parse_error": err,
                    "description": str(meta.get("description") or ""),
                    "decl": (meta.get("metadata") or {}).get("dshQuant")
                    if isinstance(meta.get("metadata"), dict) else None})
    return out


def _preset_assets() -> list[dict]:
    out = []
    for d in sorted(PRESETS_DIR.glob("*/")):
        p = d / "preset.yml"
        if not p.exists():
            continue
        raw = p.read_text(encoding="utf-8", errors="replace")
        try:
            doc = yaml.safe_load(raw) or {}
            err = None if isinstance(doc, dict) else "preset.yml 不是映射"
            doc = doc if isinstance(doc, dict) else {}
        except Exception as e:                                      # noqa: BLE001
            doc, err = {}, f"preset.yml 解析失败：{type(e).__name__}: {e}"
        out.append({"name": d.name, "project_type": "agent", "path": p, "meta": doc,
                    "body": raw, "parse_error": err,
                    "description": str(doc.get("description") or ""),
                    "decl": doc.get("dshQuant")})
    return out


def collect_assets() -> list[dict]:
    """扫描全部技能 + Agent 预设（只读；不缓存 —— 调用方需要"改文件即生效"）"""
    return _skill_assets() + _preset_assets()


# ---------------------------------------------------------------- 校验
def _nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def validate_asset(a: dict, tax: dict) -> list[str]:
    """单资产声明校验（返回错误列表；空 = 通过）。**闭集字段、枚举、语义一致、治理规则**。"""
    errs: list[str] = []
    name = a.get("name") or "?"
    if a.get("parse_error"):
        errs.append(f"{name}: {a['parse_error']}")
        return errs
    decl = a.get("decl")
    if not isinstance(decl, dict) or not decl:
        errs.append(f"{name}: 缺少声明块 "
                    + ("`metadata.dshQuant`" if a["project_type"] == "skill" else "`dshQuant`"))
        return errs

    unknown = sorted(set(decl) - set(DECL_KEYS))
    if unknown:
        errs.append(f"{name}: 未知字段 {unknown}（闭集：{list(DECL_KEYS)}）")

    if str(decl.get("schema_version")) != SCHEMA_VERSION:
        errs.append(f"{name}: schema_version={decl.get('schema_version')!r} ≠ {SCHEMA_VERSION}")
    if decl.get("project_type") not in PROJECT_TYPES:
        errs.append(f"{name}: project_type 必须是 {PROJECT_TYPES} 之一")
    elif decl.get("project_type") != a["project_type"]:
        errs.append(f"{name}: project_type={decl.get('project_type')!r} 与所在目录类型 "
                    f"{a['project_type']!r} 不一致")

    dom = str(decl.get("category") or "")
    sub = str(decl.get("subcategory") or "")
    domains = tax.get("domains") or {}
    if dom not in domains:
        errs.append(f"{name}: category={dom!r} 不在 01–{len(domains):02d} 内")
    else:
        if sub not in ((domains[dom] or {}).get("subcategories") or {}):
            errs.append(f"{name}: subcategory={sub!r} 不属于 category {dom}")

    wf = decl.get("workflow") or {}
    if not isinstance(wf, dict):
        errs.append(f"{name}: workflow 必须是映射")
        wf = {}
    unknown_wf = sorted(set(wf) - set(WORKFLOW_KEYS))
    if unknown_wf:
        errs.append(f"{name}: workflow 未知字段 {unknown_wf}")
    stages = set(tax.get("stages") or [])
    primary = wf.get("primary_stage")
    wfs = wf.get("workflow_stages") or []
    if primary not in stages:
        errs.append(f"{name}: primary_stage={primary!r} 不在 stages 内")
    if not isinstance(wfs, list) or not wfs:
        errs.append(f"{name}: workflow_stages 必须是非空数组")
        wfs = []
    bad = [s for s in wfs if s not in stages]
    if bad:
        errs.append(f"{name}: workflow_stages 含未知阶段 {bad}")
    if wfs and primary not in wfs:
        errs.append(f"{name}: primary_stage={primary!r} 必须包含在 workflow_stages 内")
    if len(set(wfs)) != len(wfs):
        errs.append(f"{name}: workflow_stages 有重复项")

    itf = decl.get("interface") or {}
    if not isinstance(itf, dict):
        errs.append(f"{name}: interface 必须是映射")
        itf = {}
    unknown_itf = sorted(set(itf) - set(INTERFACE_KEYS))
    if unknown_itf:
        errs.append(f"{name}: interface 未知字段 {unknown_itf}")
    mode = itf.get("mode")
    if mode not in (tax.get("interface_modes") or []):
        errs.append(f"{name}: interface.mode={mode!r} 不在 {tax.get('interface_modes')} 内")
    if mode == "not-applicable":
        if itf.get("reason") not in (tax.get("not_applicable_reasons") or []):
            errs.append(f"{name}: not-applicable 必须给合法 reason ∈ "
                        f"{tax.get('not_applicable_reasons')}")
    elif itf.get("reason") is not None:
        errs.append(f"{name}: 只有 not-applicable 才能写 reason")

    eps = itf.get("entrypoints") or []
    if not isinstance(eps, list):
        errs.append(f"{name}: interface.entrypoints 必须是数组")
        eps = []
    if mode in ("structured", "hybrid") and not eps:
        errs.append(f"{name}: mode={mode} 必须至少声明 1 个 entrypoint")
    for i, ep in enumerate(eps):
        if not isinstance(ep, dict):
            errs.append(f"{name}: entrypoints[{i}] 必须是映射")
            continue
        unknown_ep = sorted(set(ep) - set(ENTRY_KEYS))
        if unknown_ep:
            errs.append(f"{name}: entrypoints[{i}] 未知字段 {unknown_ep}")
        if not _nonempty_str(ep.get("kind")):
            errs.append(f"{name}: entrypoints[{i}].kind 必须非空（script|module|api|doc）")
        path = ep.get("path")
        if not _nonempty_str(path):
            errs.append(f"{name}: entrypoints[{i}].path 必须非空（相对仓根）")
        elif (tax["governance"].get("require_entrypoints_exist", True)
              and not (BASE / str(path)).exists()):
            errs.append(f"{name}: entrypoints[{i}].path={path!r} 不存在（声明了但不可调用）")

    summ = decl.get("summary_zh")
    if not _nonempty_str(summ):
        errs.append(f"{name}: summary_zh 必须非空")
    elif len(str(summ)) > int(tax["governance"].get("summary_max_chars", 200)):
        errs.append(f"{name}: summary_zh 超过 {tax['governance'].get('summary_max_chars')} 字")

    if decl.get("status") not in STATUSES:
        errs.append(f"{name}: status={decl.get('status')!r} 必须是 {STATUSES} 之一")
    if tax["governance"].get("require_license", True) and not _nonempty_str(decl.get("license")):
        errs.append(f"{name}: 缺少 license（治理要求必填）")

    if dom in (tax["governance"].get("risk_categories") or []) and not _nonempty_str(decl.get("risk_note")):
        errs.append(f"{name}: 分类 {dom} 涉及风险/交易 ⇒ 必须写 risk_note（研究用途与失效边界）")

    # 禁用承诺词（摘要 + description 一起查；正文不查，避免把"反例讨论"误判）
    blob = f"{summ or ''} {a.get('description') or ''} {decl.get('risk_note') or ''}"
    hits = [w for w in (tax["governance"].get("forbidden_claims") or []) if w in blob]
    if hits:
        errs.append(f"{name}: 出现禁用承诺词 {hits}（不得承诺收益/无风险）")
    return errs


# ---------------------------------------------------------------- 快照
def _norm_asset(a: dict) -> dict:
    """规范化资产记录（只保留声明事实 + 溯源；不含 generated_at ⇒ 可复现）"""
    decl = dict(a.get("decl") or {})
    itf = dict(decl.get("interface") or {})
    wf = dict(decl.get("workflow") or {})
    return {
        "name": a["name"], "project_type": a["project_type"],
        "category": str(decl.get("category") or ""),
        "subcategory": str(decl.get("subcategory") or ""),
        "summary_zh": decl.get("summary_zh"),
        "status": decl.get("status"),
        "license": decl.get("license"),
        "maintainer": decl.get("maintainer"),
        "risk_note": decl.get("risk_note"),
        "workflow": {"primary_stage": wf.get("primary_stage"),
                     "workflow_stages": list(wf.get("workflow_stages") or [])},
        "interface": {"mode": itf.get("mode"), "reason": itf.get("reason"),
                      "entrypoints": [dict(e) for e in (itf.get("entrypoints") or [])]},
        "source_path": str(Path(a["path"]).relative_to(BASE)).replace("\\", "/"),
        "description": a.get("description") or "",
        "when_to_use": (a.get("meta") or {}).get("whenToUse"),
    }


def build_snapshot(tax: dict, assets: list[dict]) -> dict:
    """校验 + 规范化 + 覆盖率 + 缺口 → 快照（含 `errors`；有错误时调用方**不得**覆盖旧快照）"""
    errors: list[str] = []
    records: list[dict] = []
    for a in assets:
        errs = validate_asset(a, tax)
        if errs:
            errors.extend(errs)
        if isinstance(a.get("decl"), dict) and a["decl"]:
            rec = _norm_asset(a)
            rec["asset_id"] = canonical_id({k: rec[k] for k in
                                           ("name", "project_type", "category", "subcategory",
                                            "workflow", "interface", "summary_zh")})
            records.append(rec)
    records.sort(key=lambda r: (r["category"], r["subcategory"] or "", r["name"]))

    sub2dom = subcategory_map(tax)
    by_domain: dict[str, list] = {d: [] for d in (tax.get("domains") or {})}
    by_stage: dict[str, list] = {s: [] for s in (tax.get("stages") or [])}
    by_mode: dict[str, int] = {}
    for r in records:
        by_domain.setdefault(r["category"], []).append(r["name"])
        for s in r["workflow"]["workflow_stages"]:
            by_stage.setdefault(s, []).append(r["name"])
        by_mode[r["interface"]["mode"]] = by_mode.get(r["interface"]["mode"], 0) + 1
        if sub2dom.get(r["subcategory"]) != r["category"]:
            errors.append(f"{r['name']}: subcategory 与 category 归属不一致")

    by_view: dict[str, dict] = {}
    for view, ss in (tax.get("views") or {}).items():
        names = sorted({n for s in ss for n in by_stage.get(s, [])})
        by_view[view] = {"stages": list(ss), "n": len(names), "assets": names}

    gaps = {
        "domains_without_assets": [d for d, v in by_domain.items() if not v],
        "views_without_assets": [v for v, x in by_view.items() if not x["n"]],
        "stages_without_assets": [s for s, v in by_stage.items() if not v],
        "assets_without_summary": [r["name"] for r in records if not r["summary_zh"]],
        "assets_without_entrypoints": [r["name"] for r in records
                                       if r["interface"]["mode"] in ("structured", "hybrid")
                                       and not r["interface"]["entrypoints"]],
    }
    core = {"schema_version": SCHEMA_VERSION, "organization": tax.get("organization"),
            "taxonomy_source": Path(str(tax.get("source") or "")).name,
            "assets": records}
    snap = {
        "snapshot_id": canonical_id(core)[:16],
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "schema_version": SCHEMA_VERSION,
        "organization": tax.get("organization"),
        "taxonomy": {"source": str(tax.get("source")), "version": tax.get("version"),
                     "domains": {d: v.get("name") for d, v in (tax.get("domains") or {}).items()},
                     "subcategories": subcategory_map(tax),
                     "stages": list(tax.get("stages") or []),
                     "views": {k: list(v) for k, v in (tax.get("views") or {}).items()},
                     "interface_modes": list(tax.get("interface_modes") or []),
                     "warnings": list(tax.get("warnings") or [])},
        "assets": records,
        "counts": {"assets": len(records), "skills": sum(1 for r in records if r["project_type"] == "skill"),
                   "agents": sum(1 for r in records if r["project_type"] == "agent")},
        "coverage": {"by_domain": by_domain, "by_stage": by_stage, "by_mode": by_mode,
                     "by_view": by_view},
        "gaps": gaps,
        "errors": errors,
        "governance": {"schema_closed": True,
                       "forbidden_claims": list(tax["governance"].get("forbidden_claims") or []),
                       "risk_categories": list(tax["governance"].get("risk_categories") or [])},
    }
    return snap


def render_md(snap: dict) -> str:
    """人读版（按一级分类分组）—— 与 registry.json **同一 snapshot_id**"""
    tax = snap["taxonomy"]
    lines = [f"# 技能 / Agent 注册表（snapshot `{snap['snapshot_id']}`）", "",
             f"- 生成时间：{snap['generated_at']}｜资产 {snap['counts']['assets']} 条"
             f"（skill {snap['counts']['skills']} / agent {snap['counts']['agents']}）",
             f"- 分类学：`{Path(tax['source']).name}` v{tax['version']}"
             f"｜schema {snap['schema_version']}｜组织 {snap['organization']}", ""]
    for view, x in (snap["coverage"]["by_view"] or {}).items():
        lines.append(f"- 视图「{view}」：**{x['n']}** 条")
    lines += ["", "## 按分类", ""]
    by_dom: dict[str, list] = {}
    for r in snap["assets"]:
        by_dom.setdefault(r["category"], []).append(r)
    for dom in sorted(by_dom):
        name = tax["domains"].get(dom, dom)
        lines += [f"### {dom} {name}（{len(by_dom[dom])} 条）", "",
                  "| 名称 | 类型 | 二级分类 | 主阶段 | 接口 | 状态 |", "|---|---|---|---|---|---|"]
        for r in by_dom[dom]:
            lines.append(f"| `{r['name']}` | {r['project_type']} | {r['subcategory']} | "
                         f"{r['workflow']['primary_stage']} | {r['interface']['mode']} | {r['status']} |")
        lines.append("")
    if snap["errors"]:
        lines += ["## 校验错误", ""] + [f"- {e}" for e in snap["errors"]]
    gaps = snap["gaps"]
    if gaps["domains_without_assets"] or gaps["views_without_assets"]:
        lines += ["", "## 覆盖缺口", "",
                  f"- 无资产的分类：{gaps['domains_without_assets'] or '无'}",
                  f"- 无资产的视图：{gaps['views_without_assets'] or '无'}"]
    return "\n".join(lines) + "\n"


def write_snapshot(snap: dict, outdir: str | Path | None = None) -> dict:
    """原子写快照（临时目录 → 校验 → `os.replace`）。**有 errors 时拒绝覆盖**。

    返回 `{ok, written, snapshot_id, reason}`。
    """
    d = Path(outdir) if outdir else OUT_DIR
    if snap.get("errors"):
        return {"ok": False, "written": [], "snapshot_id": snap.get("snapshot_id"),
                "reason": f"{len(snap['errors'])} 条校验错误 ⇒ 拒绝覆盖旧快照（故障安全）"}
    d.mkdir(parents=True, exist_ok=True)
    payload = {"registry.json": json.dumps(snap, ensure_ascii=False, indent=1),
               "registry.md": render_md(snap),
               # ★Agent 消费面：只有目录/触发词/入口，不含实现细节与正文
               "agent_manifest.json": json.dumps({
                   "snapshot_id": snap["snapshot_id"], "generated_at": snap["generated_at"],
                   "assets": [{"name": r["name"], "type": r["project_type"],
                               "summary": r["summary_zh"], "when_to_use": r["when_to_use"],
                               "stages": r["workflow"]["workflow_stages"],
                               "mode": r["interface"]["mode"],
                               "entrypoints": r["interface"]["entrypoints"]}
                              for r in snap["assets"]]}, ensure_ascii=False, indent=1)}
    tmp = Path(tempfile.mkdtemp(prefix=".reg_", dir=str(d)))
    try:
        for fn, text in payload.items():
            (tmp / fn).write_text(text, encoding="utf-8", newline="\n")
        # 校验：计数与 id 必须与内存快照一致（防"写了一半"或渲染丢项）
        back = json.loads((tmp / "registry.json").read_text(encoding="utf-8"))
        if back["snapshot_id"] != snap["snapshot_id"] or len(back["assets"]) != len(snap["assets"]):
            raise RuntimeError("临时文件校验失败（snapshot_id/资产数不一致）")
        if back["snapshot_id"] not in (tmp / "registry.md").read_text(encoding="utf-8"):
            raise RuntimeError("registry.md 与快照不同源（缺 snapshot_id）")
        written = []
        for fn in payload:
            os.replace(tmp / fn, d / fn)
            written.append(str(d / fn))
        return {"ok": True, "written": written, "snapshot_id": snap["snapshot_id"], "reason": "ok"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def load_snapshot(outdir: str | Path | None = None) -> dict | None:
    """读最新快照（缺失/坏 JSON → None；带 mtime 缓存，改文件即生效）"""
    d = Path(outdir) if outdir else OUT_DIR
    p = d / "registry.json"
    if not p.exists():
        return None
    try:
        mtime = p.stat().st_mtime
        cached = getattr(load_snapshot, "_cache", None)
        if cached and cached[0] == str(p) and cached[1] == mtime:
            return cached[2]
        snap = json.loads(p.read_text(encoding="utf-8"))
        load_snapshot._cache = (str(p), mtime, snap)     # type: ignore[attr-defined]
        return snap
    except Exception:                                              # noqa: BLE001
        return None


def brief(snap: dict | None) -> dict:
    """极简摘要（给页面/Agent 的首屏用；不含 assets 明细）"""
    if not snap:
        return {"ok": False, "error": "尚无注册表快照（先跑 scripts/build_skill_registry.py --write）"}
    return {"ok": True, "snapshot_id": snap["snapshot_id"], "generated_at": snap["generated_at"],
            "counts": snap["counts"],
            "by_domain": {d: len(v) for d, v in (snap["coverage"]["by_domain"] or {}).items()},
            "by_view": {v: x["n"] for v, x in (snap["coverage"]["by_view"] or {}).items()},
            "by_mode": snap["coverage"]["by_mode"], "errors": len(snap["errors"]),
            "gaps": {k: len(v) for k, v in (snap["gaps"] or {}).items()}}
