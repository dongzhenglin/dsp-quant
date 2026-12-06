# -*- coding: utf-8 -*-
"""data/eastmoney_reports_source.py — 只读取数层：「数据源软件」东财定期报告族 store。

本模块**只读**，不取数、不写生产库（本仓铁律：取数在「数据源软件」、DSHQuant 只做落库）。
取数命令（先跑，再用本模块读）::

    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch disclosure_schedule
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch earnings_express
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch earnings_forecast
    rem 全市场某一期三表横截面（--date 给季末）
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch finance_bulk --date 2026-06-30
    rem 公告日增量（--date 给非季末日期，或直接不带参数）
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch finance_bulk

对应 store 文件（`<数据源软件>/store/<域>/`）：

| 域 | 文件 | 行数（2026-10-04 实测） |
|---|---|---|
| disclosure_schedule | eastmoney_disclosure_schedule.parquet | 5,564（报告期 2026-09-30） |
| earnings_express | eastmoney_earnings_express.parquet | 63（报告期 2026-06-30） |
| earnings_forecast | eastmoney_earnings_forecast.parquet | 4,826（报告期 2026-06-30） |
| finance_bulk | eastmoney_finance_bulk.parquet | 5,578（报告期 2026-06-30，period 模式） |
| finance_bulk | eastmoney_finance_bulk_incremental.parquet | 24（公告日≥2026-09-27，incremental 模式） |

★缺文件**明确报错**，绝不返回空表冒充「没数据」（沿用 `data/offshore_reader.py` 的纪律）。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

STORE_FILES = {
    "disclosure_schedule": ["eastmoney_disclosure_schedule.parquet"],
    "earnings_express": ["eastmoney_earnings_express.parquet"],
    "earnings_forecast": ["eastmoney_earnings_forecast.parquet"],
    # ★两种模式落**不同文件名**（适配器如此设计）⇒ 都要读，且必须分开喂给写入器：
    #   period 给"整期横截面"，incremental 给"公告日变动记录"（含**追溯重述**的老期次）
    "finance_bulk": ["eastmoney_finance_bulk.parquet",
                     "eastmoney_finance_bulk_incremental.parquet"],
}

FETCH_HINT = {
    "disclosure_schedule": "数据源软件.cmd fetch disclosure_schedule",
    "earnings_express": "数据源软件.cmd fetch earnings_express",
    "earnings_forecast": "数据源软件.cmd fetch earnings_forecast",
    "finance_bulk": "数据源软件.cmd fetch finance_bulk --date <季末|起始日>",
}


class ReportsUnavailable(RuntimeError):
    """数据源软件缺失，或该域还没跑过 → 明确报错（不返回空表冒充「没数据」）。"""


def datasource_root() -> Path:
    """定位「数据源软件」根目录（复用既有桥接层，不另建一套路径推断）。"""
    try:
        from data import datasource_bridge as _br            # noqa: WPS433
        r = _br.root()
        if r is not None:
            return Path(r)
    except Exception:                                        # noqa: BLE001
        pass
    cand = BASE.parent / "数据源软件"
    if (cand / "datasource" / "core" / "base.py").exists():
        return cand
    raise ReportsUnavailable(
        "未找到「数据源软件」：预期 （同级目录）数据源软件/datasource/core/base.py；"
        "可用环境变量 DS_DATASOURCE_ROOT 指定")


def store_paths(domain: str, must_exist: bool = True) -> List[Path]:
    """该域在 store 里的 parquet 路径列表（按 STORE_FILES 顺序）。"""
    if domain not in STORE_FILES:
        raise ValueError(f"未知域 {domain!r}；支持 {list(STORE_FILES)}")
    root = datasource_root() / "store" / domain
    out: List[Path] = []
    missing: List[str] = []
    for fn in STORE_FILES[domain]:
        p = root / fn
        (out if p.exists() else missing).append(p)
    if must_exist and not out:
        raise ReportsUnavailable(
            f"该域还没有落盘文件（期望 {root} 下的 {STORE_FILES[domain]}）。\n"
            f"  → 先跑一次数据源软件：\n     {FETCH_HINT.get(domain, '')}")
    return out


def load(domain: str, must_exist: bool = True) -> List[Dict[str, Any]]:
    """读该域全部 parquet → list[dict]（多文件按顺序拼接，行序＝文件序）。

    ★不合并、不去重、不改口径 —— 归一化与去重是各写入器的责任（口径要写进 docstring）。
    """
    import pandas as pd                                       # noqa: WPS433
    rows: List[Dict[str, Any]] = []
    for p in store_paths(domain, must_exist=must_exist):
        try:
            rows.extend(pd.read_parquet(p).to_dict("records"))
        except Exception as e:                                # noqa: BLE001
            raise ReportsUnavailable(f"读取 {p} 失败：{type(e).__name__}: {e}") from e
    return rows


def manifest_latest(domain: str) -> Dict[str, Any]:
    """store 台账里该域各文件的最近一次写入记录（行数/时间/是否缩水/落盘 meta）。"""
    import json                                               # noqa: WPS433
    out: Dict[str, Any] = {}
    try:
        root = datasource_root()
        man = json.loads((root / "store" / "_manifest.json").read_text(encoding="utf-8"))
    except Exception as e:                                    # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    stems = {Path(f).stem for f in STORE_FILES.get(domain, [])}
    for h in man.get(domain) or []:
        if h.get("name") in stems:
            out[str(h.get("name"))] = {k: h.get(k) for k in
                                       ("written_at", "rows", "prev_rows", "shrunk", "meta")}
    return out


def status(domains: Optional[List[str]] = None) -> Dict[str, Any]:
    """只读体检：文件是否存在 / 行数 / 关键维度 / 落盘 meta。供 `--stats` 与排查用。"""
    doms = domains or list(STORE_FILES)
    out: Dict[str, Any] = {"available": False, "root": "", "domains": {}}
    try:
        out["root"] = str(datasource_root())
        out["available"] = True
    except ReportsUnavailable as e:
        out["reason"] = str(e)
        return out
    import pandas as pd                                       # noqa: WPS433
    for dom in doms:
        info: Dict[str, Any] = {}
        for p in store_paths(dom, must_exist=False):
            e: Dict[str, Any] = {"path": str(p), "exists": p.exists()}
            if p.exists():
                try:
                    df = pd.read_parquet(p)
                    e["rows"] = int(len(df))
                    e["columns"] = list(df.columns)
                    for col in ("report_date", "notice_date", "predict_finance"):
                        if col in df.columns:
                            vals = sorted({str(x) for x in df[col].dropna().tolist()})
                            e[col] = vals[:6] + ([f"...共{len(vals)}种"] if len(vals) > 6 else [])
                    if "code6" in df.columns:
                        e["codes"] = int(df["code6"].nunique())
                    e["mtime"] = p.stat().st_mtime
                except Exception as ex:                       # noqa: BLE001
                    e["error"] = f"{type(ex).__name__}: {str(ex)[:140]}"
            info[p.stem] = e
        info["manifest_latest"] = manifest_latest(dom)
        out["domains"][dom] = info
    return out


if __name__ == "__main__":                                     # pragma: no cover
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=1, default=str))
