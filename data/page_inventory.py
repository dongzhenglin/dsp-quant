# -*- coding: utf-8 -*-
r"""data/page_inventory.py — 页面清单（活页 / 冻结页）读取器（★2026-10-07 R8 新增）。

唯一真源 = `config/page_inventory.yaml`（架构铁律第 2 条：会变的东西放配置）。
本模块只做读取与分发，不写任何状态；YAML 缺失/损坏时**返回安全缺省**（空清单）而不崩。

背景（为什么需要）：本仓有两代页面 —— v2 活页（`ui_v2/pages/*.html`，API 驱动、自更新）与
旧 `deck/dashboard_*.html`（由 `report/dashboard_*.py` 生成，而**本安装不带这些生成器**）⇒
旧页是**静态快照、永不自更新**，但健康扫描一直只测「200 就通过」⇒ 「页面 N/N」里混着冻结页。

用法：
    from data.page_inventory import frozen_routes, frozen_info, missing_generators
    frozen_routes()        # {"/dashboard_opp.html": {...}, ...}
"""
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
_YAML = BASE / 'config' / 'page_inventory.yaml'
_EX = BASE / 'config' / 'page_inventory.yaml.example'
_CACHE = {'data': None}


def load() -> dict:
    """读清单；缺文件回退 `.example`；两者都不可读返回 {frozen_pages: [], …}。"""
    if _CACHE["data"] is not None:
        return _CACHE["data"]
    out = {"version": None, "frozen_pages": [], "live_pages": [], "redirect_pages": [],
           "legacy_pages": [], "generators_missing_in_this_install": []}
    for p in (_YAML, _EX):
        if not p.exists():
            continue
        try:
            import yaml
            d = yaml.safe_load(p.read_text(encoding='utf-8')) or {}
            if isinstance(d, dict):
                out = {
                    "version": d.get("version"),
                                        # ★把 YAML 出来的值**统一转成 str/int**：YAML 的 `2026-08-13` 会被解析成
                    #   `datetime.date`，直接塞进 JSON 报告会写不出去（实测踩过）。
                    "frozen_pages": [
                        {"route": str(x.get("route") or ""),
                         "file": str(x.get("file") or ""),
                         "title": str(x.get("title") or ""),
                         "replace": str(x.get("replace") or ""),
                         "data_from": str(x.get("data_from") or ""),
                         # 预期状态码（缺省 200）：冻结页里若有**设计上的 301 去重**路由，
                         # 不写这个就会被「非 200」误报（实测 /dashboard_research.html）。
                         "status": (int(x.get("status")) if str(x.get("status") or "").isdigit() else 200),
                         # kind: frozen（默认，外壳+内容都是快照） / mixed（外壳快照但页内脚本仍 fetch 实时 API）
                         "kind": (str(x.get("kind") or "frozen").strip() or "frozen")}
                        for x in (d.get("frozen_pages") or [])
                        if isinstance(x, dict) and x.get("route")],
                    # 活页（v2）：route/aliases/page/kind —— 供 check_ui_fields、health_scan、回归共用
                    "live_pages": [
                        {"page": str(x.get("page") or ""),
                         "route": str(x.get("route") or ""),
                         "aliases": [str(a) for a in (x.get("aliases") or [])],
                         "kind": str(x.get("kind") or "v2"),
                         "file": str(x.get("file") or ""),
                         "note": str(x.get("note") or "")}
                        for x in (d.get("live_pages") or [])
                        if isinstance(x, dict) and x.get("page") and x.get("route")],
                    "redirect_pages": [{"route": str(x.get("route") or ""), "to": str(x.get("to") or ""),
                                       "note": str(x.get("note") or "")}
                                      for x in (d.get("redirect_pages") or [])
                                      if isinstance(x, dict) and x.get("route")],
                    "legacy_pages": [{"route": str(x.get("route") or ""),
                                      "aliases": [str(a) for a in (x.get("aliases") or [])],
                                      "file": str(x.get("file") or ""),
                                      "note": str(x.get("note") or "")}
                                     for x in (d.get("legacy_pages") or [])
                                     if isinstance(x, dict) and x.get("route")],
                    "generators_missing_in_this_install": [str(x) for x in (d.get("generators_missing_in_this_install") or [])],
                }
                break
        except Exception:
            continue
    _CACHE["data"] = out
    return out


def frozen_routes() -> dict:
    """{route: entry}，便于扫描器 O(1) 查表。"""
    return {str(x["route"]): x for x in load().get("frozen_pages") or []}


def frozen_info(route: str) -> dict:
    """单条冻结页信息；非冻结返回 {}（调用方用真假判断即可）。"""
    return frozen_routes().get(route) or {}


def live_routes() -> dict:
    """{route: entry} 与 {alias: entry}（活页，便于 O(1) 查表）。"""
    out = {}
    for x in load().get("live_pages") or []:
        out[x["route"]] = x
        for a in x.get("aliases") or []:
            out[a] = x
    return out


def all_known_routes() -> set:
    """**配置登记的全部页面型路由**（活页 + 别名 + 冻结 + 301 + 旧页）。供漂移守卫对账。"""
    d = load()
    out = set()
    for x in d.get("live_pages") or []:
        out.add(x["route"])
        out.update(x.get("aliases") or [])
    out.update(d.get("frozen_pages") and {x["route"] for x in d["frozen_pages"]} or set())
    out.update({x["route"] for x in (d.get("redirect_pages") or [])})
    for x in d.get("legacy_pages") or []:
        out.add(x["route"])
        out.update(x.get("aliases") or [])
    return out


def served_file(route: str) -> str:
    """该路由**实际服务的文件**路径（相对仓库根）；查不到返回 ""。

    ·★2026-10-07 R15 新增：冻结页的「生成时点」最诚实的来源是**被服务那个文件的 mtime** ——
      页内日期可能是「数据截至」/区间起点/模板版本（R10 已证），而文件写入时间就是快照落盘时间。
      注意 `file` 字段可能带说明文字或指向 `archive_old/`，这里做一次解析。
    """
    import re as _re
    d = load()
    for x in d.get('frozen_pages') or []:
        if x.get('route') == route:
            m = _re.search(r'[\w./-]+\.html', str(x.get('file') or ''))
            return m.group(0) if m else ''
    for x in d.get('legacy_pages') or []:
        if x.get('route') == route:
            return str(x.get('file') or '')
    for x in d.get('live_pages') or []:
        if x.get('route') == route and x.get('file'):
            return str(x.get('file'))
    return ''


def served_mtime_date(route: str, base=None) -> str:
    """被服务文件的 mtime → `YYYY-MM-DD`（取不到返回 ""）。**冻结快照的生成时点**。
    """
    import os as _os
    from datetime import datetime as _dt
    rel = served_file(route)
    if not rel:
        return ''
    root = base or _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    # ★`file:` 是**相对 `deck/`** 的（如 `dashboard_backtest.html`、`archive_old/xxx.html`）；
    #   首版按仓库根解析 ⇒ 全部取不到 mtime（本轮自伤，已修）。
    p = _os.path.join(root, 'deck', rel.replace('/', _os.sep))
    try:
        return _dt.fromtimestamp(_os.path.getmtime(p)).strftime('%Y-%m-%d')
    except Exception:
        return ''


def missing_generators() -> list:
    """本安装缺失的页面生成器（dev_auto 的跳过清单）。"""
    return list(load().get("generators_missing_in_this_install") or [])


def summary() -> dict:
    """清单概览（供健康报告/回归断言）。"""
    d = load()
    return {"version": d.get("version"),
            "n_frozen": len(d.get("frozen_pages") or []),
            "n_live": len(d.get("live_pages") or []),
            "n_missing_generators": len(d.get("generators_missing_in_this_install") or [])}

