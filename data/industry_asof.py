# -*- coding: utf-8 -*-
"""data/industry_asof.py —— 按日期取行业归属（消除 ind_* 因子的行业前视）★2026-10-03 新增

要解决的实测问题（审计 2026-10-03）
----------------------------------
`docs/因子数据需求清单.md:148` 自述：**「（申万行业变迁史）表有了，取用逻辑待改」**。
而 `data/sync_astock_data.py:12` 更直接：「`ind_*` 行业层：现用**当前**行业成分回溯历史
= **前视偏差**」。

现状：`factors/alt_data_factors.py:53`、`factors/ext_market_data_factors.py:43`、
`factors/ext_event_factors.py:51` 都读 `data/cache/sector_pool.json` ——
那是**当前**行业快照（一份 JSON，没有日期维度），拿它给 2016 年的横截面分组，
就是把「今天才知道的行业调整」套到过去。

已有数据（实测）
----------------
`data/cache/sw_industry.db::sw_industry_history`：**12,925 行 / 5,930 只 / 1990-01-01 起**，
主键语义是 `(code, start_date)` —— **生效日**，不是已知日：
    ('000007', '2013-07-01', '240106', '240000', '240100', '2015-10-27')
    ('000007', '2014-02-21', '240504', '240000', '240500', '2024-09-27')
`start_date` 是变更**生效**日，所以 `start_date <= asof` 的最新一条就是
「asof 当天正确的行业」。`update_date` 另存（表示这条记录何时被下发/修订），
在需要严格 PIT 时可以改用 `update_date <= asof` —— 本模块默认用**生效日**，
并提供 `by='update'` 开关。

用法
----
    from data.industry_asof import industry_asof, apply_industry_asof, universe_counts

    ind = industry_asof("2024-06-30")          # {code6: {'l1':..., 'l2':..., 'ind':...}}
    df  = apply_industry_asof(df, "2024-06-30", code_col="code")
    counts = universe_counts("2024-06-30")     # 该日各行业成分数（用于横截面分组）

★2026-10-09 R333 新增两个**展示层**入口（把「持仓 → 行业」从各处的私有反查收口到这里）：
    from data.industry_asof import resolve_industry, industry_names

    resolve_industry(["600276.SH"], "2026-10-09")   # {'600276.SH': '医药生物'}（查不到不返回该键）
    industry_names()                                # {'370000': '医药生物', ...}（只用于展示）
"""
from __future__ import annotations

import datetime
import sqlite3
import sys
import time
from functools import lru_cache
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "sw_industry.db"
TABLE = "sw_industry_history"
# ★2026-10-09 R333：行业**中文名**真源（与 risk/portfolio_attribution.py 共用同一份）
CFG_ATTRIBUTION = BASE / "config" / "attribution.yaml"


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)


def normalize_code(code) -> str:
    """统一成 6 位裸码。★`sw_industry_history.code` 是 6 位裸码，
    而工作区里其它表的同一实体常常带 `.SH/.SZ` 后缀（实测两种格式并存于多张表），
    所以对外一律走这个归一，避免 join 悄悄配不上。"""
    s = str(code).strip().upper()
    for suf in (".SH", ".SZ", ".BJ"):
        if s.endswith(suf):
            s = s[: -len(suf)]
    if s.startswith(("SH.", "SZ.", "BJ.")):
        s = s[3:]
    return s


@lru_cache(maxsize=32)
def _snapshot(asof: str, by: str = "start") -> tuple:
    """取 asof 当日生效的行业表，返回已冻结的元组（供 lru_cache 缓存）。

    用 SQL 的「每组取最大 start_date <= asof」而不是把全表拉进内存：
    全表 12,925 行很小，但用相关子查询能直接命中 (code,start_date) 索引，
    且语义写在 SQL 里、不依赖 Python 端的排序正确性。
    """
    col = "update_date" if by == "update" else "start_date"
    q = f"""
        SELECT h.code, h.l1_code, h.l2_code, h.industry_code, h.start_date
          FROM "{TABLE}" h
          JOIN (SELECT code, MAX({col}) AS mx
                  FROM "{TABLE}" WHERE {col} <= ? GROUP BY code) g
            ON g.code = h.code AND g.mx = h.{col}
    """
    t0 = time.time()
    with _connect() as con:
        rows = con.execute(q, (asof,)).fetchall()
    out = tuple((normalize_code(r[0]), r[1], r[2], r[3], r[4]) for r in rows)
    return out


def industry_asof(asof: str, by: str = "start") -> dict:
    """{code6: {'l1':..,'l2':..,'industry':..,'start':..}}（asof 当日生效的行业）"""
    return {
        c: {"l1": l1, "l2": l2, "industry": ind, "start": sd}
        for c, l1, l2, ind, sd in _snapshot(str(asof), by)
    }


@lru_cache(maxsize=4)
def _industry_names_cached(path: str) -> tuple:
    """config/attribution.yaml::industry_names → 冻结元组（缺失回退 .example，再缺即空）。"""
    import yaml
    for p in (Path(path), Path(str(path) + ".example")):
        if not p.is_file():
            continue
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        nm = doc.get("industry_names") if isinstance(doc, dict) else None
        if isinstance(nm, dict) and nm:
            return tuple(sorted((str(k), str(v)) for k, v in nm.items()))
    return ()


def industry_names(path=None) -> dict:
    """{行业代码: 中文名} —— **只用于展示，不参与任何计算**。

    ★2026-10-09 R333：与 `risk/portfolio_attribution.py` 共用同一份真源
      `config/attribution.yaml::industry_names`（同一「config → config.example → 空」三分法，
      与 `deck/deck_server.py::_cfg_path` 一致）。申万官方**只发行业代码、不发中文名**
      （见 `sw_industry.db::_lineage`）⇒ 表里查不到就由调用方**显示代码本身**，绝不臆造名称。
    """
    return dict(_industry_names_cached(str(path or CFG_ATTRIBUTION)))


def resolve_industry(codes, asof: str | None = None, level: str = "l1",
                     by: str = "start", names: dict | None = None,
                     max_len: int = 12) -> dict:
    """{**入参原样**的 code: 行业标签}；查不到的 code **不会出现在返回值里**。

    ★2026-10-09 R333 新增 —— 修「持仓行业恒为『未知』」类缺陷的**公共入口**。
      背景（实测 2026-10-09）：`risk/position_monitor.py::_industry_map` 原实现只从
      `logs/opp_pool_*.json` / `logs/tech_pitch_*.json` 反查行业，而 5 只真实持仓
      **一只都不在池里** ⇒ 全部落「未知」桶 ⇒ 组合风控把「行业查不到」误判成
      「单行业 100% 超限」，门户状态条因此常显「组合风险 单行业超限 未知」；
      持仓页 `industry_exposure` 也恒为 `{"未知":5}`（CHANGELOG O-2）。
      行业归属的真源在这里：`sw_industry.db::sw_industry_history`（PIT 生效日，
      5,930 只 / 1990-01-01 起）。asof 为空时按**今天**取（当前持仓的正确口径）。
    """
    out: dict[str, str] = {}
    code_list = [str(c) for c in (codes or []) if str(c).strip()]
    if not code_list:
        return out
    key = "l1" if level == "l1" else ("l2" if level == "l2" else "industry")
    nm = industry_names() if names is None else names
    a = str(asof or "").strip() or datetime.date.today().isoformat()
    snap = industry_asof(a, by)
    for c in code_list:
        rec = snap.get(normalize_code(c)) or {}
        ic = rec.get(key)
        if not ic:
            continue
        out[c] = str(nm.get(str(ic)) or ic).split("（")[0][:max_len]
    return out


def universe_counts(asof: str, level: str = "l1", by: str = "start") -> dict:
    """asof 当日各行业成分数 —— 横截面因子分组应当用它，而不是今天的成分数。"""
    key = "l1" if level == "l1" else ("l2" if level == "l2" else "industry")
    out: dict[str, int] = {}
    for v in industry_asof(asof, by).values():
        k = v.get(key)
        if k:
            out[k] = out.get(k, 0) + 1
    return out


def apply_industry_asof(df, asof: str, code_col: str = "code", by: str = "start",
                        out_col: str = "industry"):
    """给 DataFrame 打上 asof 当日的行业列（原地返回新对象）。

    不引入 pandas 依赖：调用方传进来的本来就是 DataFrame；这里只用它自身的 API，
    所以本模块在没有 pandas 的环境里也能 import。
    """
    m = industry_asof(asof, by)
    if not hasattr(df, "columns"):
        raise TypeError("apply_industry_asof 需要 pandas DataFrame")
    key = "l1" if out_col in ("industry", "l1") else "l2"
    codes = df[code_col].map(normalize_code)
    vals = codes.map(lambda c: (m.get(c) or {}).get(key))
    out = df.copy()
    out[out_col] = vals
    out[f"{out_col}_asof"] = str(asof)
    miss = int(vals.isna().sum()) if hasattr(vals, "isna") else 0
    return out, {"asof": str(asof), "by": by, "n_codes": int(len(df)),
                 "n_mapped": int(len(df) - miss), "n_missing": miss}


def compare_static_vs_asof(asof: str, sector_json: Path | None = None) -> dict:
    """对比「当前行业快照」与「asof 当日行业」——**只能给出面，不能给出结论**。

    ★2026-10-03 实测的重要限制：两个来源用的是**不同的代码体系**。
      · `sector_pool.json::stocks` 的值形如 `801783.SI`（申万**一级指数代码**）
      · `sw_industry_history.industry_code` 形如 `480101`（申万**行业代码**）
    直接把两者字符串比较，`changed_pct` 会得到 100%（实测），
    那衡量的是「代码体系不同」而不是「行业变了」——**没有信息量**。
    所以本函数把 `code_system_mismatch` 明确报出来，并且在拿不到可对齐的层级时
    **不宣称任何前视幅度**。要真正量化，需要一个 801xxx ↔ 行业代码 的对照表，
    那不在本模块范围内（见 `data_contract.py` 的 `sector_member` 口径）。
    """
    import json
    p = Path(sector_json) if sector_json else (BASE / "data" / "cache" / "sector_pool.json")
    if not p.exists():
        return {"error": f"{p} 不存在"}
    d = json.loads(p.read_text(encoding="utf-8"))
    stocks = d.get("stocks") or {}
    cur = {normalize_code(k): v for k, v in stocks.items()}
    asof_map = industry_asof(asof)
    common = set(cur) & set(asof_map)
    diff = [c for c in common if str(cur[c]).strip() != str(asof_map[c]["industry"]).strip()]
    # 代码体系判定：静态池是否几乎都是 801xxx.SI / 8xxxxx.SI 形态
    import re
    si_like = sum(1 for v in cur.values() if re.match(r"^\d{6}\.SI$", str(v).strip()))
    mismatch = si_like > 0.5 * max(len(cur), 1)
    out = {
        "asof": str(asof),
        "static_pool": str(p.name),
        "static_n": len(cur), "asof_n": len(asof_map), "common_n": len(common),
        "static_value_example": next(iter(cur.values()), None),
        "asof_value_example": (asof_map[next(iter(asof_map))]["industry"]
                               if asof_map else None),
        "code_system_mismatch": bool(mismatch),
        "changed_n": len(diff),
        "changed_pct": round(100.0 * len(diff) / max(len(common), 1), 2),
        "usable_for_quantifying_lookahead": not mismatch,
        "examples": [(c, cur[c], asof_map[c]["industry"]) for c in sorted(diff)[:10]],
    }
    if mismatch:
        out["note"] = ("两个来源代码体系不同（801xxx.SI vs 行业代码），"
                       "changed_pct 在此**无信息量**，不可用于量化前视幅度。"
                       "code_system_mismatch=True 时请只把本输出当作"
                       "「两者不可直接比较」的证据。")
    return out


def _main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="按日期取行业归属（as-of）")
    ap.add_argument("--asof", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--by", default="start", choices=("start", "update"),
                    help="start=生效日（默认） / update=下发日（更严格的 PIT）")
    ap.add_argument("--counts", action="store_true", help="输出各行业成分数")
    ap.add_argument("--compare", action="store_true", help="与当前 sector_pool.json 对比，量化前视面")
    ap.add_argument("--code", default=None, help="查单只票的历史行业轨迹")
    args = ap.parse_args(argv)

    if args.code:
        with _connect() as con:
            rows = con.execute(
                f'SELECT code,start_date,industry_code,l1_code,l2_code,update_date '
                f'FROM "{TABLE}" WHERE code=? ORDER BY start_date',
                (normalize_code(args.code),)).fetchall()
        print(f"=== {normalize_code(args.code)} 的行业变迁（{len(rows)} 条）")
        for r in rows:
            print(f"   生效 {r[1]}  industry={r[2]} l1={r[3]} l2={r[4]}  （下发 {r[5]}）")
        if rows:
            for probe in (rows[0][1], rows[-1][1], args.asof):
                m = industry_asof(probe, args.by).get(normalize_code(args.code))
                print(f"   asof {probe:12s} → {m['industry'] if m else None}")
        return 0

    if args.compare:
        r = compare_static_vs_asof(args.asof)
        print(f"=== 当前 sector_pool.json vs asof {args.asof} 生效行业")
        for k, v in r.items():
            if k in ("examples", "note"):
                continue
            print(f"   {k:32s} {v}")
        if r.get("note"):
            print(f"\n   ⚠ {r['note']}")
        if r.get("examples"):
            print("\n   差异样例（code, 当前池值, asof 生效值）:")
            for e in r["examples"]:
                print(f"     {e[0]:10s} {e[1]:>12s} → {e[2]}")
        return 0

    if args.counts:
        c = universe_counts(args.asof, by=args.by)
        print(f"=== asof {args.asof}（by={args.by}） 一级行业成分数：{len(c)} 个行业")
        for k, v in sorted(c.items(), key=lambda x: -x[1])[:25]:
            print(f"   {k:10s} {v}")
        return 0

    m = industry_asof(args.asof, by=args.by)
    print(f"=== asof {args.asof}（by={args.by}）：{len(m)} 只有行业归属")
    for c in sorted(m)[:8]:
        print(f"   {c:10s} {m[c]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
