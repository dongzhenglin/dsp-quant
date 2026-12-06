# -*- coding: utf-8 -*-
"""data/capitalfarmer_source.py — 只读取数层：`capitalfarmer` 能力清单在「数据源软件」store 的落盘。

背景（为什么有这个模块）
------------------------
上游 `github.com/lemonche/capitalfarmer`（老东财 API 封装库）**35 个端点实测 32 个已死**
（证据：``D:\\DEEPSEEK\\_ext_repos\\capitalfarmer_probe\\PROBE_REPORT.md``、
``D:\\DEEPSEEK\\_ext_repos\\capitalfarmer_probe2\\MODERN_REPORT.md`` —— 302 跳东财首页 HTML /
6 字节 ``120897`` / ConnectTimeout）。但它**仍然成立的能力口径**（龙虎榜机构统计、营业部席位明细、
营业部胜率排行、机构持仓按类型、沪深港通资金流、北向个股持股）已在「数据源软件」的现代端点上
重新实现，落进 ``<数据源软件>/store/<域>/`` 的 6 个 parquet。

本模块**只读**，不取数、不写生产库（本仓铁律：取数在「数据源软件」、DSHQuant 只做落库）。
取数命令（先跑，再用本模块读）::

    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch lhb_seat --date 2026-09-30
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch insti_hold --date 2026-06-30
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch hsgt_flow --date 2026-09-30
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch northbound_stock

对应 store 文件（``STORE_FILES``：**4 个域 / 6 个文件**；行数为 2026-10-04 实测，以文件为准）:

| 逻辑名 | 域 | 文件 |
|---|---|---|
| ``lhb_org`` | lhb_seat | capitalfarmer_lhb_org.parquet |
| ``lhb_dept`` | lhb_seat | capitalfarmer_lhb_dept.parquet |
| ``lhb_dept_rank`` | lhb_seat | capitalfarmer_lhb_dept_rank.parquet |
| ``insti_hold`` | insti_hold | capitalfarmer_insti_hold.parquet |
| ``hsgt_flow`` | hsgt_flow | capitalfarmer_hsgt_flow.parquet |
| ``northbound_hold`` | northbound_stock | capitalfarmer_northbound_hold.parquet |

★★ 缺文件**明确报错**（``CapitalfarmerUnavailable``），绝不返回空表冒充「没数据」
（沿用 ``data/eastmoney_reports_source.py`` / ``data/offshore_reader.py`` 的纪律）。

★★ 本模块**不做任何口径修正**（不 fillna、不改名、不去重、不换算单位）——
归一化与主键选择是各写入器的责任，口径写在各自 docstring 与
``docs/数据源补全_capitalfarmer_20261004.md`` 里。

单位（上游无字段说明，按实测与兄弟文档口径，**不逐条复核**）：
金额＝元；比例/涨幅＝百分数；股数＝股；``freecap`` 疑为**亿元**（未复核）。

用法
----
    python -X utf8 data/capitalfarmer_source.py --probe   # 体检：存在性/行数/列数/MAX(日期)
    python -X utf8 data/capitalfarmer_source.py           # 同 --probe（缺省动作）
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# 逻辑名 → (域, store 文件名, 日期列)
# ★域 ``lhb_seat`` 一个域三个文件（机构统计 / 席位明细 / 席位排行），故逻辑名与域**不是一一对应**。
STORE_FILES: Dict[str, Dict[str, str]] = {
    "lhb_seat": {
        "lhb_org": "capitalfarmer_lhb_org.parquet",
        "lhb_dept": "capitalfarmer_lhb_dept.parquet",
        "lhb_dept_rank": "capitalfarmer_lhb_dept_rank.parquet",
    },
    "insti_hold": {"insti_hold": "capitalfarmer_insti_hold.parquet"},
    "hsgt_flow": {"hsgt_flow": "capitalfarmer_hsgt_flow.parquet"},
    "northbound_stock": {"northbound_hold": "capitalfarmer_northbound_hold.parquet"},
}

# 逻辑名 → 该表用于「看断点」的日期列（★必须是上游真实列，不派生）
DATE_COL: Dict[str, str] = {
    "lhb_org": "trade_date",
    "lhb_dept": "trade_date",
    "lhb_dept_rank": "",            # ★无日期列：过滤键是 statistics_cycle（窗口统计，不是某天快照）
    "insti_hold": "report_date",
    "hsgt_flow": "trade_date",
    "northbound_hold": "trade_date",
}

LOGICAL_NAMES: List[str] = [n for d in STORE_FILES.values() for n in d]

FETCH_HINT = {
    "lhb_seat": "数据源软件.cmd fetch lhb_seat --date <交易日>",
    "insti_hold": "数据源软件.cmd fetch insti_hold --date <季末>",
    "hsgt_flow": "数据源软件.cmd fetch hsgt_flow --date <交易日>",
    "northbound_stock": "数据源软件.cmd fetch northbound_stock",
}

# 落库目标（可被 config/params.yaml → data.capitalfarmer 段覆盖；缺省即仓库既有/新建库）
_CFG_DEFAULTS: Dict[str, Any] = {
    "lhb_db": "data/cache/lhb_full.db",
    "insti_hold_db": "data/cache/insti_hold.db",
    "hsgt_flow_db": "data/cache/north_flow.db",   # ★与既有 north_flow_daily 同库（便于对账）
}


def _cfg() -> Dict[str, Any]:
    """读 config/params.yaml → data.capitalfarmer；缺失/坏文件一律回退缺省（绝不抛异常）。"""
    cfg = dict(_CFG_DEFAULTS)
    try:
        import yaml                                              # noqa: WPS433
        p = BASE / "config" / "params.yaml"
        if p.exists():
            y = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            sub = (y.get("data") or {}).get("capitalfarmer") or {}
            if isinstance(sub, dict):
                cfg.update({k: v for k, v in sub.items() if v not in (None, "")})
    except Exception:                                            # noqa: BLE001
        pass
    return cfg


def db_path(key: str) -> Path:
    """取落库路径（相对路径按仓库根解析）。"""
    p = Path(str(_cfg().get(key) or _CFG_DEFAULTS[key]))
    return p if p.is_absolute() else BASE / p


class CapitalfarmerUnavailable(RuntimeError):
    """数据源软件缺失，或该文件还没跑过 → 明确报错（不返回空表冒充「没数据」）。"""


def _domain_of(name: str) -> str:
    for dom, files in STORE_FILES.items():
        if name in files:
            return dom
    raise ValueError(f"未知逻辑名 {name!r}；支持 {LOGICAL_NAMES}")


def datasource_root() -> Path:
    """定位「数据源软件」根目录（复用既有桥接层，不另建一套路径推断）。"""
    try:
        from data import datasource_bridge as _br                  # noqa: WPS433
        r = _br.root()
        if r is not None:
            return Path(r)
    except Exception:                                              # noqa: BLE001
        pass
    cand = BASE.parent / "数据源软件"
    if (cand / "datasource" / "core" / "base.py").exists():
        return cand
    raise CapitalfarmerUnavailable(
        "未找到「数据源软件」：预期 （同级目录）数据源软件/datasource/core/base.py；"
        "可用环境变量 DS_DATASOURCE_ROOT 指定")


def store_path(name: str, must_exist: bool = True) -> Optional[Path]:
    """该逻辑名对应的 store parquet 路径；缺文件时 must_exist=True 抛错、False 返回 None。"""
    dom = _domain_of(name)
    p = datasource_root() / "store" / dom / STORE_FILES[dom][name]
    if p.exists():
        return p
    if must_exist:
        raise CapitalfarmerUnavailable(
            f"该文件还没落盘（期望 {p}）。\n"
            f"  → 先跑一次数据源软件：\n     {FETCH_HINT.get(dom, '')}")
    return None


def load_df(name: str, must_exist: bool = True):
    """读单个逻辑名 → DataFrame（**原样**：不改名、不去重、不 fillna、不换算）。

    ★缺文件抛 ``CapitalfarmerUnavailable``；**空文件不抛**（0 行是合法的上游事实，
      但**不**允许把"缺文件"读成 0 行 —— 两者必须在调用方区分）。
    """
    import pandas as pd                                           # noqa: WPS433
    p = store_path(name, must_exist=must_exist)
    if p is None:
        return None
    try:
        return pd.read_parquet(p)
    except Exception as e:                                         # noqa: BLE001
        raise CapitalfarmerUnavailable(f"读取 {p} 失败：{type(e).__name__}: {e}") from e


# ---------------------------------------------------------------- 6 个 loader
def lhb_org(must_exist: bool = True):
    """机构买卖每日统计（PK 必须含 ``explanation``：实测 (trade_date,code) 有 8 行重复）。"""
    return load_df("lhb_org", must_exist)


def lhb_dept(must_exist: bool = True):
    """营业部席位买卖明细（★无自然键：同一 trade_id/同席位可有多行，金额不同）。"""
    return load_df("lhb_dept", must_exist)


def lhb_dept_rank(must_exist: bool = True):
    """营业部胜率排行（★窗口统计，无日期列：过滤键 ``statistics_cycle``）。"""
    return load_df("lhb_dept_rank", must_exist)


def insti_hold(must_exist: bool = True):
    """机构持仓横截面（按 ``org_type`` × ``report_date``；可随每期刷新）。"""
    return load_df("insti_hold", must_exist)


def hsgt_flow(must_exist: bool = True):
    """沪深港通资金流（6 类 mutual_type；★北向金额自 2024-08-19 起为 NULL，禁止 fillna(0)）。"""
    return load_df("hsgt_flow", must_exist)


def northbound_hold(must_exist: bool = True):
    """北向个股持股（★★上游停在 2024-08-16，**不是**最新持股）。"""
    return load_df("northbound_hold", must_exist)


LOADERS = {
    "lhb_org": lhb_org,
    "lhb_dept": lhb_dept,
    "lhb_dept_rank": lhb_dept_rank,
    "insti_hold": insti_hold,
    "hsgt_flow": hsgt_flow,
    "northbound_hold": northbound_hold,
}


def manifest_latest(domain: str) -> Dict[str, Any]:
    """store 台账里该域各文件的最近一次写入记录（行数/时间/是否缩水/落盘 meta）。"""
    import json                                                    # noqa: WPS433
    out: Dict[str, Any] = {}
    try:
        root = datasource_root()
        man = json.loads((root / "store" / "_manifest.json").read_text(encoding="utf-8"))
    except Exception as e:                                         # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    stems = set(STORE_FILES.get(domain, {}).values())
    hits = [h for h in (man.get(domain) or []) if (h.get("name") + ".parquet") in stems]
    for h in hits[-1:]:                                            # 每个域取最后一次
        out[str(h.get("name"))] = {k: h.get(k) for k in
                                   ("written_at", "rows", "prev_rows", "shrunk", "meta")}
    return out


def state(names: Optional[List[str]] = None) -> Dict[str, Any]:
    """只读体检：每个文件的 存在性 / 行数 / 列数 / ``MAX(日期列)`` / ``MIN(日期列)`` / mtime。

    ★``MAX(trade_date)`` 是**必须打印**的：北向个股持股停在 2024-08-16、hsgt_flow 是滚动窗口
      —— 不打印断点，下一个人会把它当"最新数据"用。
    """
    import pandas as pd                                            # noqa: WPS433
    want = names or LOGICAL_NAMES
    out: Dict[str, Any] = {"available": False, "root": "", "files": {}}
    try:
        out["root"] = str(datasource_root())
        out["available"] = True
    except CapitalfarmerUnavailable as e:
        out["reason"] = str(e)
        return out
    for name in want:
        dom = _domain_of(name)
        p = Path(out["root"]) / "store" / dom / STORE_FILES[dom][name]
        e: Dict[str, Any] = {"domain": dom, "file": STORE_FILES[dom][name],
                             "path": str(p), "exists": p.exists()}
        if p.exists():
            try:
                df = pd.read_parquet(p)
                e["rows"] = int(len(df))
                e["ncols"] = int(len(df.columns))
                e["columns"] = list(df.columns)
                dc = DATE_COL.get(name) or ""
                if dc and dc in df.columns:
                    ser = df[dc].dropna().astype(str)
                    if len(ser):
                        e["date_col"] = dc
                        e["date_min"] = min(ser)
                        e["date_max"] = max(ser)
                        e["date_nunique"] = int(ser.nunique())
                elif not dc:
                    e["date_col"] = ""
                    e["date_note"] = "★无日期列（窗口统计；过滤键 statistics_cycle）"
                e["mtime"] = p.stat().st_mtime
            except Exception as ex:                                # noqa: BLE001
                e["error"] = f"{type(ex).__name__}: {str(ex)[:140]}"
        out["files"][name] = e
    out["manifest"] = {d: manifest_latest(d) for d in STORE_FILES}
    return out


def probe(names: Optional[List[str]] = None) -> int:
    """打印体检表（供 ``--probe`` 与排障）。返回非 0 表示有文件缺失。"""
    st = state(names)
    if not st.get("available"):
        print(f"[不可用] {st.get('reason')}")
        return 2
    print(f"[store] 数据源软件 = {st['root']}")
    print("逻辑名 | 域 | 存在 | 行数 | 列数 | MIN(日期) | MAX(日期) | 唯一日期数")
    missing = 0
    for name in (names or LOGICAL_NAMES):
        e = st["files"][name]
        if not e["exists"]:
            missing += 1
            print(f"{name} | {e['domain']} | ✗ 缺文件 | - | - | - | - | -")
            print(f"    → 期望 {e['path']}")
            continue
        if e.get("error"):
            print(f"{name} | {e['domain']} | ✓ | 读取失败: {e['error']}")
            continue
        print("%s | %s | ✓ | %d | %d | %s | %s | %s"
              % (name, e["domain"], e["rows"], e["ncols"],
                 e.get("date_min", "-"), e.get("date_max", "-"),
                 e.get("date_nunique", e.get("date_note", "-"))))
    if missing:
        print(f"[结论] 缺 {missing} / {len(names or LOGICAL_NAMES)} 个文件 → 先跑数据源软件对应 fetch")
    else:
        print("[结论] 6 / 6 个文件齐备")
    return 1 if missing else 0


if __name__ == "__main__":                                         # pragma: no cover
    import argparse
    ap = argparse.ArgumentParser(description="capitalfarmer store 只读体检")
    ap.add_argument("--probe", action="store_true", help="打印每个文件的存在性/行数/列数/日期断点")
    args = ap.parse_args()
    sys.exit(probe())
