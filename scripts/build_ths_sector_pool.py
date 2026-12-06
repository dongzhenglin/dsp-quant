# -*- coding: utf-8 -*-
r"""scripts/build_ths_sector_pool.py — 生成「同花顺行业池」（data/cache/ths_sector_pool.json）。

为什么需要
----------
「大盘」页（/market，行业平均股价）与「资金」页（/moneyflow，行业资金流）的行业维度原先
取自 `data/cache/sector_pool.json`（**申万**一级/二级）。用户要求这两页的行业**全部换成
同花顺行业**，故新增本池，并保留申万池给行业因子（口径不混用，见 docs/同花顺行业.md）。

同花顺行业架构（本机实测，2026-09-30）
------------------------------------
同花顺自家产物对层级的叫法前后不一（新版客户端叫「一级行业 / 二级行业」，PC 版行情与
公式帮助叫「二级行业 / 三级行业指数」，数据模型字段叫「细分行业（三级行业）」），但
**可取数的官方行业指数只有两族**（同花顺官方数据服务 index catalog `tag=industry` 全量
855 个 .TI 指数里 881=90 / 884=230，没有第三族）：

    · 881xxx.TI  「同花顺行业」      90 个   ← 行业一览（q.10jqka.com.cn/thshy 同款）
    · 884xxx.TI  「同花顺细分行业」  230 个  ← 细分/三级行业指数

实测 881 是 884 的**精确父层**：881121「半导体」的成分 = 其 7 个 884xxx 子板块成分的并集
（189/189，零差）。更上一层的「门类」（电子/医药生物…，约 30 个）在同花顺侧**没有独立
指数代码、也没有成分接口**，无法取数 → 本池只落 881 / 884 两级（不臆造门类）。

数据来源（按优先级）
--------------------
1. 同花顺官方数据服务（hithink-finance / fuyao，需 API Key，凭据走 marketdb.credentials）：
     GET /api/a-share-index/catalog/ths-index-list?tag=industry          → 320 个行业指数
     GET /api/a-share-index/constituents/ths-stock-list?thscode=<code>   → 单指数成分股
   原始响应落 data/cache/ths_industry/，二次运行默认复用（--refresh 强制重拉）。
2. 失败时保留上一版池（不清空），把失败项记进 missing。

产出 data/cache/ths_sector_pool.json（与 sector_pool.json 同构 + 一级代码）：
    {asof, ts, source:"ths", label, level_labels, l1:[{code,name,n,members}],
     sectors:[{code,name,parent,parent_code,n,members}], stocks:{6位码: 884代码}, missing, note}

用法
----
    .venv\Scripts\python.exe scripts/build_ths_sector_pool.py            # 增量（复用本地原始响应）
    .venv\Scripts\python.exe scripts/build_ths_sector_pool.py --refresh  # 强制重新拉取 320 个指数
    .venv\Scripts\python.exe scripts/build_ths_sector_pool.py --status   # 只看本地池现状
    .venv\Scripts\python.exe scripts/build_ths_sector_pool.py --dry-run  # 只拉不落盘
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)                     # 国内源直连

VENDOR_PY = BASE / "vendor" / "hithink-finance" / "python"
FUYAO_BASE = "https://fuyao.aicubes.cn"
RAW_DIR = BASE / "data" / "cache" / "ths_industry"
OUT = BASE / "data" / "cache" / "ths_sector_pool.json"

L1_PREFIX = "881"          # 同花顺行业（90）
L2_PREFIX = "884"          # 同花顺细分行业（230）
L1_LABEL = "同花顺行业"
L2_LABEL = "同花顺细分行业"
# 父子判定阈值：某 884 的成分有多大比例落在某 881 里才算它的子层
PARENT_MIN_COVER = 0.90


def _log(msg):
    print("[ths-sector] " + str(msg), flush=True)


# ══════════════════════════════════════════════════════════════════
# 取数
# ══════════════════════════════════════════════════════════════════
def _api_key():
    if str(VENDOR_PY) not in sys.path:
        sys.path.insert(0, str(VENDOR_PY))
    from marketdb.credentials import resolve_api_key
    return resolve_api_key()


def _get(path, key, params=None, timeout=60, retries=3):
    import requests
    last = None
    for i in range(retries):
        try:
            r = requests.get(FUYAO_BASE + path, headers={"X-api-key": key},
                             params=params or {}, timeout=timeout)
            r.raise_for_status()
            body = r.json()
            if body.get("code") != 0:
                raise RuntimeError(f"code={body.get('code')} {body.get('message')}")
            return body.get("data") or {}
        except Exception as e:                    # noqa: BLE001
            last = e
            time.sleep(1.0 * (i + 1))
    raise RuntimeError(f"{path} 拉取失败: {str(last)[:160]}")


def _cached(path, key, params, cache_name, refresh=False):
    """带本地缓存的 GET（原始响应落 RAW_DIR，二次运行零网络）"""
    f = RAW_DIR / cache_name
    if f.exists() and not refresh:
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    data = _get(path, key, params)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)
    return data


def fetch_catalog(key, refresh=False) -> list:
    d = _cached("/api/a-share-index/catalog/ths-index-list", key, {"tag": "industry"},
                "catalog-industry.json", refresh)
    return list(d.get("item") or [])


def fetch_members(code, key, refresh=False) -> list:
    d = _cached("/api/a-share-index/constituents/ths-stock-list", key, {"thscode": code},
                f"cons-{code.replace('.', '_')}.json", refresh)
    out = []
    for x in (d.get("item") or []):
        t = str(x.get("ticker") or "").strip()
        if len(t) == 6 and t.isdigit():
            out.append(t)
    return sorted(set(out))


# ══════════════════════════════════════════════════════════════════
# 组池
# ══════════════════════════════════════════════════════════════════
def _prev() -> dict:
    try:
        d = json.loads(OUT.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _classify(items: list):
    """按代码前缀分族（数据驱动，不写死名单）：881*=行业，884*=细分行业"""
    l1, l2, other = [], [], []
    for x in items:
        code = str(x.get("thscode") or "").strip()
        name = str(x.get("name") or "").strip()
        if not code or not name:
            continue
        rec = {"code": code, "name": name}
        if code.startswith(L1_PREFIX):
            l1.append(rec)
        elif code.startswith(L2_PREFIX):
            l2.append(rec)
        else:
            other.append(rec)
    return l1, l2, other


def _assign_parents(l1: list, l2: list, mem: dict) -> tuple:
    """884 → 881 的父子归属：按成分覆盖率判定（≥ PARENT_MIN_COVER 且唯一）。

    同花顺不提供父子字段（catalog 只有 code+name），故用**成分包含关系**反推——
    数据驱动、可复核；找不到唯一父层的记入 unresolved，不猜。
    """
    for x in l1:
        x["members"] = sorted(set(mem.get(x["code"]) or []))
    l1_sets = [(x, set(x["members"])) for x in l1]
    unresolved, rows = [], []
    for x in l2:
        m = set(mem.get(x["code"]) or [])
        if not m:
            unresolved.append({"code": x["code"], "name": x["name"], "why": "无成分"})
            continue
        cands = []
        for p, ps in l1_sets:
            if not ps:
                continue
            cov = len(m & ps) / len(m)
            if cov >= PARENT_MIN_COVER:
                cands.append((cov, p))
        if not cands:
            unresolved.append({"code": x["code"], "name": x["name"],
                               "why": f"无覆盖率≥{PARENT_MIN_COVER:.0%} 的父层"})
            continue
        # 多父层命中时取覆盖率最高者；并列则取成分更少的（更具体的父层）
        cands.sort(key=lambda t: (-t[0], len(t[1]["members"])))
        p = cands[0][1]
        rows.append({"code": x["code"], "name": x["name"], "parent": p["name"],
                     "parent_code": p["code"], "n": len(m), "members": sorted(m),
                     "cover": round(cands[0][0], 4)})
    return rows, unresolved


def build(refresh=False, dry_run=False) -> dict:
    key = _api_key()
    if not key:
        _log("缺少 hithink-finance API Key（见 docs/hithink-finance接入说明.md）")
        return {"ok": False, "error": "no api key"}

    items = fetch_catalog(key, refresh)
    l1, l2, other = _classify(items)
    _log(f"同花顺行业指数 {len(items)} 个：{L1_PREFIX}* {len(l1)} 个 / {L2_PREFIX}* {len(l2)} 个"
         + (f" / 其他 {len(other)} 个" if other else ""))
    if not l1 or not l2:
        return {"ok": False, "error": "目录不完整（缺 881 或 884 族）"}

    prev_by_code = {str(s.get("code")): s for s in (_prev().get("sectors") or []) if s.get("code")}
    mem, missing = {}, []
    todo = l1 + l2
    t0 = time.time()
    for i, x in enumerate(todo, 1):
        code = x["code"]
        try:
            mem[code] = fetch_members(code, key, refresh)
        except Exception as e:                    # noqa: BLE001
            mem[code] = []
            missing.append({"code": code, "name": x["name"], "error": str(e)[:120]})
        if i % 40 == 0 or i == len(todo):
            _log(f"  成分 {i}/{len(todo)}（{time.time() - t0:.0f}s）")
        time.sleep(0.12)                          # 节流，别把上游打急

    # 失败的复用上一版成分（不清空历史）
    reused = 0
    for x in todo:
        if not mem.get(x["code"]):
            old = prev_by_code.get(x["code"])
            if old and old.get("members"):
                mem[x["code"]] = list(old["members"])
                reused += 1

    sectors, unresolved = _assign_parents(l1, l2, mem)
    if not sectors:
        _log("没有拿到任何 884 子层归属（网络/接口受限）")
        return {"ok": False, "error": "no sectors"}

    stocks = {}
    for s in sectors:
        for c6 in s["members"]:
            stocks.setdefault(c6, s["code"])
    l1_members = {x["code"]: x.get("members") or [] for x in l1}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    pool = {
        "asof": datetime.now().strftime("%Y-%m-%d"),
        "ts": now,
        "source": "ths",
        "label": L1_LABEL,
        "level": 2,
        "level_labels": {"l1": L1_LABEL, "l2": L2_LABEL},
        "levels": {"l1": {"prefix": L1_PREFIX, "label": L1_LABEL, "n": len(l1)},
                   "l2": {"prefix": L2_PREFIX, "label": L2_LABEL, "n": len(sectors)}},
        # 一级：官方 881 行业指数（有代码，build_avg_price 直接用它的 code 作 sector 键）
        "l1": [{"code": x["code"], "name": x["name"], "n": len(l1_members.get(x["code"]) or []),
                "members": l1_members.get(x["code"]) or []} for x in l1],
        # 二级：官方 884 细分行业指数（parent 由成分包含关系反推）
        "sectors": [{"code": s["code"], "name": s["name"], "parent": s["parent"],
                     "parent_code": s["parent_code"], "n": s["n"], "members": s["members"]}
                    for s in sorted(sectors, key=lambda x: x["code"])],
        "stocks": stocks,
        "missing": missing,
        "unresolved": unresolved,
        "reused_prev_members": reused,
        "note": (f"同花顺行业池：{L1_LABEL}（{L1_PREFIX}*，{len(l1)} 个）→ {L2_LABEL}"
                 f"（{L2_PREFIX}*，{len(sectors)} 个）。来源＝同花顺官方数据服务"
                 f"（catalog/ths-index-list?tag=industry + constituents/ths-stock-list），"
                 f"成分＝**当前**成分（同花顺不发布历史成分，回溯历史存在前视偏差，与本库原申万池同性质）。"
                 f"更上一层的门类（电子/医药生物…）同花顺无独立指数代码，未纳入。"),
    }

    if dry_run:
        _log(f"[dry-run] 不落盘。{L1_LABEL} {len(l1)} / {L2_LABEL} {len(sectors)} / "
             f"股票 {len(stocks)}")
        return pool

    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
    tmp.replace(OUT)
    _log(f"产出 {L1_LABEL} {len(l1)} 个 / {L2_LABEL} {len(sectors)} 个 / 覆盖股票 "
         f"{len(stocks)} 只 → {OUT}")
    if missing:
        _log(f"成分拉取失败 {len(missing)} 个（其中复用上版 {reused} 个）："
             + "、".join(m["name"] for m in missing[:8]))
    if unresolved:
        _log(f"父子归属未定 {len(unresolved)} 个："
             + "、".join(f"{u['name']}({u['why']})" for u in unresolved[:8]))
    return pool


def status() -> dict:
    if not OUT.exists():
        print(f"[status] 还没有 {OUT}（跑一次本脚本生成）")
        return {}
    d = json.loads(OUT.read_text(encoding="utf-8"))
    l1 = d.get("l1") or []
    sec = d.get("sectors") or []
    print(f"[status] 池 {OUT}")
    print(f"[status] 生成 {d.get('ts')}｜来源 {d.get('source')}｜{d.get('label')}")
    print(f"[status] {L1_LABEL} {len(l1)} 个｜{L2_LABEL} {len(sec)} 个｜"
          f"覆盖股票 {len(d.get('stocks') or {})} 只")
    print(f"[status] 子层成员数：min {min((s['n'] for s in sec), default=0)} / "
          f"max {max((s['n'] for s in sec), default=0)}")
    if d.get("missing"):
        print(f"[status] 成分缺失 {len(d['missing'])} 个")
    if d.get("unresolved"):
        print(f"[status] 父子未定 {len(d['unresolved'])} 个")
    # 交叉校验：881 是否 ⊇ 其名下 884 的并集
    l1_by_name = {x["name"]: set(x.get("members") or []) for x in l1}
    bad = 0
    for s in sec:
        ps = l1_by_name.get(s.get("parent"))
        if ps is None:
            continue
        cov = len(set(s["members"]) & ps) / len(s["members"]) if s["members"] else 0
        if cov < PARENT_MIN_COVER:
            bad += 1
    print(f"[status] 父子包含校验：{len(sec) - bad}/{len(sec)} 达标（≥{PARENT_MIN_COVER:.0%}）")
    # 一级并集 vs 二级并集
    u2 = set()
    for s in sec:
        u2 |= set(s["members"])
    u1 = set()
    for x in l1:
        u1 |= set(x.get("members") or [])
    print(f"[status] {L1_LABEL}并集 {len(u1)} 只｜{L2_LABEL}并集 {len(u2)} 只｜差 {len(u1 ^ u2)} 只")
    return d


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成同花顺行业池（881 行业 + 884 细分行业）")
    ap.add_argument("--refresh", action="store_true", help="忽略本地原始响应，重新拉取")
    ap.add_argument("--dry-run", action="store_true", help="只拉不落盘")
    ap.add_argument("--status", action="store_true", help="只看本地池现状")
    ap.add_argument("--allow-missing", action="store_true",
                    help="拉不到数据但已有旧池时按成功退出（供日链用；旧池保留，不影响大盘/资金页）")
    a = ap.parse_args(argv)
    if a.status:
        status()
        return 0
    try:
        r = build(refresh=a.refresh, dry_run=a.dry_run)
    except Exception as e:                        # noqa: BLE001
        _log(f"✗ 构建失败：{type(e).__name__}: {str(e)[:160]}")
        r = {}
    if isinstance(r, dict) and r.get("sectors"):
        return 0
    if a.allow_missing and OUT.exists():
        _log("⚠ 本次未更新同花顺行业池（保留上一版；--allow-missing 按成功退出）")
        return 0
    return 2


if __name__ == "__main__":
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
