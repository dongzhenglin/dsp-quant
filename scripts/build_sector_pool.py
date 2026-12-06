# -*- coding: utf-8 -*-
"""scripts/build_sector_pool.py — 生成「板块研究台」板块池（data/cache/sector_pool.json）。

背景
----
`ui_v2/pages/subj_quant.html`（板块研究台）的板块下拉来自 `/api/sector_research/sectors`，
而 `data/sector_research.py::_load_sector_detail()` 只读 `stock_basic.industry`。
本机该列 **5562 行全为空**（上游未提供证监会行业码）→ 板块列表恒为 [] → 下拉无内容、
「确定」永久 disabled（鼠标 not-allowed）。而同列还是 `tech_pitch._tech_industry` 的判据。

本脚本用 akshare 的**申万行业**接口构建真实板块池（真实成分股，不臆造）：

  申万二级：ak.sw_index_second_info()  → 131 个行业（代码/名称/上级行业/成分个数）
             ak.index_component_sw(symbol="801016") → 该行业成分股（证券代码/名称）

产出 `data/cache/sector_pool.json`：
  {asof, source:"sw", level, label, sectors:[{code,name,parent,n,members:[6位码]}],
   stocks:{6位码: 行业代码}, missing:[...]}

`data/sector_research.py` 读取优先级：`stock_basic.industry`（证监会，若有）→ 本文件（申万兜底）。
所以将来上游补回证监会行业码后，本池自动让位，无需改代码。

用法
----
  .venv\\Scripts\\python.exe scripts/build_sector_pool.py            # 申万二级（默认 131 类）
  .venv\\Scripts\\python.exe scripts/build_sector_pool.py --level 1  # 申万一级（31 类，更快）
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / "data" / "cache" / "sector_pool.json"


def _log(msg):
    print("[sector] " + str(msg), flush=True)


def _prev():
    try:
        d = json.loads(OUT.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _list_industries(level):
    import akshare as ak
    if int(level) == 1:
        df = ak.sw_index_first_info()
        label = "申万一级行业"
    else:
        df = ak.sw_index_second_info()
        label = "申万二级行业"
    out = []
    for _, r in df.iterrows():
        code = str(r.get("行业代码") or "").strip()
        name = str(r.get("行业名称") or "").strip()
        parent = str(r.get("上级行业") or "").strip()
        n = r.get("成分个数")
        if not code or not name:
            continue
        out.append({"code": code, "code6": code.split(".")[0], "name": name,
                    "parent": parent, "n": int(n) if n == n and n is not None else None})
    return out, label


def _members(code6, retries=3):
    import akshare as ak
    last = None
    for i in range(retries):
        try:
            df = ak.index_component_sw(symbol=str(code6))
            mem = [str(x).strip().split(".")[0] for x in df["证券代码"].tolist()]
            mem = [m for m in mem if len(m) == 6 and m.isdigit()]
            return sorted(set(mem))
        except Exception as e:
            last = e
            time.sleep(1.0 * (i + 1))
    raise RuntimeError(str(last)[:120])


def build(level=2):
    try:
        import akshare as ak  # noqa: F401
    except Exception as e:
        _log("akshare 不可用：%s" % e)
        return None
    prev = _prev()
    prev_by_code = {}
    for s in (prev.get("sectors") or []):
        if isinstance(s, dict) and s.get("code"):
            prev_by_code[str(s["code"])] = s

    inds, label = _list_industries(level)
    _log("申万行业 %d 个（%s），开始拉取成分股…" % (len(inds), label))

    sectors, missing = [], []
    for i, it in enumerate(inds, 1):
        code, code6, name = it["code"], it["code6"], it["name"]
        mem = []
        try:
            mem = _members(code6)
        except Exception as e:
            # 拉取失败 → 复用上次成分（不清空历史），并记入 missing
            old = prev_by_code.get(code) or {}
            mem = [m for m in (old.get("members") or []) if isinstance(m, str)]
            missing.append({"code": code, "name": name, "error": str(e)[:100],
                            "reused_prev": bool(mem)})
        if not mem:
            continue
        sectors.append({"code": code, "name": name, "parent": it.get("parent") or "",
                        "n": len(mem), "members": mem})
        if i % 20 == 0 or i == len(inds):
            _log("  %d/%d …" % (i, len(inds)))
        time.sleep(0.12)   # 节流

    if not sectors:
        _log("没有拿到任何行业成分（网络/接口受限）")
        return None

    stocks = {}
    for s in sectors:
        for m in s["members"]:
            stocks.setdefault(m, s["code"])

    pool = {
        "asof": datetime.now().strftime("%Y-%m-%d"),
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "sw",
        "level": int(level),
        "label": label,
        "sectors": sectors,
        "stocks": stocks,
        "missing": missing,
        "note": ("证监会行业字段（stock_basic.industry）为空，板块池暂用申万行业；"
                 "上游补回后自动优先使用证监会分类。"),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
    tmp.replace(OUT)
    _log("产出 %d 个行业 / %d 只股票 → %s" % (len(sectors), len(stocks), OUT))
    if missing:
        _log("拉取失败 %d 个（已复用历史成分）：%s"
             % (len(missing), "、".join(m["name"] for m in missing[:8])))
    return pool


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成板块研究台板块池（申万行业）")
    ap.add_argument("--level", type=int, default=2, choices=(1, 2), help="申万级别：1=一级(31) / 2=二级(131)")
    a = ap.parse_args(argv)
    return 0 if build(level=a.level) else 2


if __name__ == "__main__":
    raise SystemExit(main())
