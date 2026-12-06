# -*- coding: utf-8 -*-
"""data/build_avg_price_ext.py — 用 free-stockdb 把「平均股价」序列**往前扩**（2000 起）

■ 为什么需要它
  `data/build_avg_price.py` 的本地口径受 `bars.db` 限制：**不复权个股原价自 2016-01-04 起才全市场覆盖**
  （2015 及以前只有 2~13 只指数行），所以大盘页的「数据区间」只能从 2016-03-31 起。
  2026-10-01 接入的第二个本地行情底座 **free-stockdb**（vendor/free-stockdb，LevelDB，本机 127.0.0.1:7899）
  带**全市场日线**，且字段齐全：`close / amount / is_st / float_share / total_share / float_mv / total_mv`
  —— 实测 000001 自 **2000-01-04**、601398 自上市日、920002（北交所）自 2024-05-30 均有数据。
  故用它把序列**前向扩展**到数据允许的最早日期（缺省 2000-01-01）。

■ 与本地口径的关系（不覆盖、只补前面）
  · 只写 `date < 本地 avg_price_daily 的 MIN(date)` 的日期 → 本地口径（bars.db）一行都不动；
  · 4 条规则**同样并列计算**（float / total / simple / median）——free-stockdb 每天带
    `float_share / total_share`，所以市值加权口径在扩展段也可算，不再是 NULL；
  · 行业板块维度若开启（`--with-sector`，缺省开）：用与本地同一份行业池
    （`config/params.yaml::avg_price.sector_source`，当前＝同花顺行业）与**当前成分回溯**，
    调用 `build_avg_price._sector_rows()` 产出同格式行；
  · ★**两源交叉校验**（缺省开）：取本地序列的头 60 个交易日 + 末 60 个交易日，
    用 free-stockdb 独立重算 4 条规则并与库内本地行逐日比对，把偏差写进 meta
    （`ext_cross_check`）——这是"扩展段可信"的直接证据，不靠假设。

■ 依赖
  必须先启动 free-stockdb 服务：`vendor/free-stockdb/stockdb.exe`（监听 127.0.0.1:7899）。
  服务不在线时本脚本**跳过并退出 0**（`--allow-missing` 语义），不阻断任何链路。

■ 用法
    python data/build_avg_price_ext.py                 # 增量：只补扩展段（已存在则秒退）
    python data/build_avg_price_ext.py --rebuild       # 重算扩展段（覆盖 2000~本地起点前一日）
    python data/build_avg_price_ext.py --start 20050101 --end 20151231
    python data/build_avg_price_ext.py --no-sector      # 只扩全A，不算行业维度
    python data/build_avg_price_ext.py --no-cross-check
    python data/build_avg_price_ext.py --diag           # 只打印扩展段现状与交叉校验

■ 产物（写进 data/cache/avg_price.db，与本地口径同表）
    avg_price_daily  新增 < 本地起点的行（avg_price/avg_price_total/avg_price_simple/avg_price_median 都有值）
    avg_price_sector 新增同区间行业行（sector='ALL' 与各行业）
    avg_price_meta   ext_source / ext_range_start / ext_range_end / ext_n_dates / ext_built_at /
                     ext_cross_check / ext_note …

■ ★注意：本地口径一旦 `--rebuild`（会清空 avg_price_daily），扩展段需重跑本脚本。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.build_avg_price import (OUT_DB, RULE_LABELS, _connect_read, _sector_rows,  # noqa: E402
                                  load_meta, load_sector_map)
from data.cache import CACHE_DIR  # noqa: E402

FSD = BASE / "vendor" / "free-stockdb"
FSD_SDK = FSD / "pybao"

# 股票前缀：0*/3*/6*（深主板+中小+创业 / 沪市）/ 9*（北交所 920xxx）
#   ★1*（159xxx ETF）、5*（501xxx LOF）是基金，不属"股票"，一律排除。
DEFAULT_PREFIXES = ["0*", "3*", "6*", "9*"]
DEFAULT_START = "20000101"

DEFAULT_CONFIG = {
    "enabled": True,
    "start": DEFAULT_START,
    "end": None,              # None = 本地序列起点前一日
    "prefixes": DEFAULT_PREFIXES,
    "with_sector": True,
    "cross_check": True,
    "cross_check_days": 60,   # 头/尾各取多少个本地交易日做交叉校验
    "chunk_months": 6,        # 单次拉取覆盖月数（控制内存）
}


def load_config() -> dict:
    """读 config/params.yaml::avg_price_ext（顶层，兼容 data.avg_price_ext）；缺失用缺省。"""
    cfg = dict(DEFAULT_CONFIG)
    cfg["prefixes"] = list(DEFAULT_PREFIXES)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            blk = d.get("avg_price_ext")
            if not isinstance(blk, dict):
                blk = ((d.get("data") or {}) if isinstance(d.get("data"), dict) else {}).get(
                    "avg_price_ext") or {}
            for k in ("enabled", "start", "end", "with_sector", "cross_check",
                      "cross_check_days", "chunk_months"):
                if blk.get(k) is not None:
                    cfg[k] = blk[k]
            if isinstance(blk.get("prefixes"), list) and blk["prefixes"]:
                cfg["prefixes"] = [str(x) for x in blk["prefixes"]]
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 读取 avg_price_ext 配置失败（用缺省）: {str(e)[:80]}")
    return cfg


# ══════════════════════════════════════════════════════════════════
# free-stockdb 连接
# ══════════════════════════════════════════════════════════════════
def _sec_key(code: str) -> str:
    """free-stockdb 的裸 6 位代码 → 行业池的带后缀键（000713.SZ）。

    ★行业池（ths_sector_pool.json / sector_pool.json）键一律带交易所后缀；
      不补后缀时 `l1_id.get(code, -1)` 恒为 -1 → 行业维度会**静默变空**（只剩 ALL 行）。
    """
    c = str(code).strip()
    if "." in c:
        return c
    if c.startswith("6"):
        return c + ".SH"
    if c.startswith(("0", "3")):
        return c + ".SZ"
    if c.startswith(("4", "8", "9")):
        return c + ".BJ"
    return c


def fsd_client(host: str = None, port: int = None):
    """返回 (rd, 说明)；服务不在线 → (None, 原因)"""
    from data.fetcher_free_stockdb import load_config as _fsd_cfg, server_up
    c = _fsd_cfg()
    host = host or c.get("host", "127.0.0.1")
    port = int(port or c.get("port", 7899))
    if not server_up({"host": host, "port": port}):
        return None, (f"free-stockdb 服务未启动（{host}:{port}）→ 先运行 "
                      f"{FSD / 'stockdb.exe'}")
    if not FSD_SDK.is_dir():
        return None, f"未找到 free-stockdb SDK：{FSD_SDK}"
    if str(FSD_SDK) not in sys.path:
        sys.path.insert(0, str(FSD_SDK))
    import stock_sdk  # noqa: PLC0415
    stock_sdk.init(host=host, port=port, warm=False)
    return stock_sdk.rd, f"{host}:{port}"


def fetch_chunk(rd, prefixes: list, start: str, end: str) -> list:
    """服务端前缀 + 区间 + 字段投影，一次取回若干前缀的日线（返回行列表，按字段顺序）"""
    rows = []
    for pfx in prefixes:
        part = rd.vals("日k", pfx, f"{start}<{end}").get(
            "date,code,close,float_share,total_share").do()
        if part:
            rows.extend(part)
    return rows


def _months(start: str, end: str, step: int) -> list:
    """把 [start, end]（YYYYMMDD）切成 step 个月一段 → [(s, e), ...]"""
    y0, m0 = int(start[:4]), int(start[4:6])
    y1, m1 = int(end[:4]), int(end[4:6])
    out = []
    y, m = y0, m0
    while (y, m) <= (y1, m1):
        ey, em = y, m + step - 1
        ey += (em - 1) // 12
        em = (em - 1) % 12 + 1
        s = f"{y:04d}{m:02d}01"
        # 段末 = 下个月初的前一天（用 0101 边界即可，数据端按 < 过滤）
        ny, nm = ey, em + 1
        ny += (nm - 1) // 12
        nm = (nm - 1) % 12 + 1
        e = f"{ny:04d}{nm:02d}01"
        out.append((s, e))
        y, m = ny, nm
    return out


# ══════════════════════════════════════════════════════════════════
# 扩展段构建
# ══════════════════════════════════════════════════════════════════
def local_range() -> tuple:
    """本地口径段（src 为空或 'local'）的 (MIN(date), MAX(date))。

    ★不能用整表的 MIN/MAX：扩展段补在本地起点之前后，整表 MIN 会变成扩展段起点，
      会把"本地起点"整体前移、并让二次扩展把扩展段自己当成本地段（真 bug，2026-10-01 修）。
    """
    if not OUT_DB.exists():
        return None, None
    m = load_meta()
    if m.get("range_start") and m.get("range_end"):
        return m["range_start"], m["range_end"]
    con = _connect_read(OUT_DB)
    try:
        r = con.execute("SELECT MIN(date), MAX(date) FROM avg_price_daily "
                        "WHERE src IS NULL OR src <> 'fsd'").fetchone()
        return (r[0], r[1]) if r else (None, None)
    finally:
        con.close()


def series_range() -> tuple:
    """整表（含扩展段）的 (MIN(date), MAX(date)) —— 供诊断打印"""
    if not OUT_DB.exists():
        return None, None
    con = _connect_read(OUT_DB)
    try:
        r = con.execute("SELECT MIN(date), MAX(date) FROM avg_price_daily").fetchone()
        return (r[0], r[1]) if r else (None, None)
    finally:
        con.close()


def ext_range() -> tuple:
    """已存在的扩展段区间（meta）"""
    m = load_meta()
    return m.get("ext_range_start"), m.get("ext_range_end")


def _prev_day(iso: str) -> str:
    import datetime as _dt
    d = _dt.date.fromisoformat(iso) - _dt.timedelta(days=1)
    return d.strftime("%Y%m%d")


def build_ext(start: str = None, end: str = None, rebuild: bool = False,
              with_sector: bool = None, cross_check: bool = None, verbose: bool = True) -> dict:
    t0 = time.time()
    cfg = load_config()
    if not cfg.get("enabled", True):
        return {"ok": False, "skipped": True, "reason": "avg_price_ext.enabled=false"}
    # ★区分"调用方显式指定了起点"与"起点来自配置缺省"：后者才能在扩展段已存在时秒退。
    #   （2026-10-01 修：原先判 `not start`，而 start 早已被配置填成 '20000101' → 幂等分支永不生效，
    #    每次夜间管道都会全量重算 3940 日、白跑 70 秒。）
    explicit_start = start is not None
    start = str(start or cfg.get("start") or DEFAULT_START)
    with_sector = cfg.get("with_sector", True) if with_sector is None else with_sector
    cross_check = cfg.get("cross_check", True) if cross_check is None else cross_check

    lmin, lmax = local_range()
    if not lmin:
        return {"ok": False, "error": "库内没有本地口径序列（先跑 data/build_avg_price.py）"}
    ext_end = str(end or cfg.get("end") or _prev_day(lmin))
    if ext_end >= lmin:
        ext_end = _prev_day(lmin)

    rd, why = fsd_client()
    if rd is None:
        return {"ok": False, "skipped": True, "reason": why}

    sectors = load_sector_map(True) if with_sector else None
    if with_sector and not sectors:
        print("[ext] ⚠ 行业池不可用 → 本次只扩全A（不加行业维度）", flush=True)
        with_sector = False

    con = sqlite3.connect(str(OUT_DB), timeout=120)
    built_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        if rebuild:
            n_del = con.execute("DELETE FROM avg_price_daily WHERE date < ?", (lmin,)).rowcount
            con.execute("DELETE FROM avg_price_sector WHERE date < ?", (lmin,))
            if verbose and n_del:
                print(f"[ext] --rebuild：先清掉扩展段 {n_del} 行", flush=True)
        have_ext = con.execute("SELECT COUNT(*) FROM avg_price_daily WHERE date < ?",
                               (lmin,)).fetchone()[0]
        if have_ext and not rebuild and not explicit_start:
            m = load_meta()
            return {"ok": True, "skipped": True, "rows_existing": int(have_ext),
                    "range": f"{m.get('ext_range_start')}~{m.get('ext_range_end')}",
                    "reason": "扩展段已存在（--rebuild 可重算）", "elapsed": round(time.time() - t0, 1)}

        n_rows_all, n_rows_sec = 0, 0
        srows, smeta = [], []
        date_seen = set()
        pieces = _months(start, ext_end, int(cfg.get("chunk_months") or 6))
        if verbose:
            print(f"[ext] 扩展段 {start} ~ {ext_end}｜{len(pieces)} 个切片｜"
                  f"前缀 {cfg['prefixes']}｜行业维度 {'开' if with_sector else '关'}", flush=True)
        for si, (cs, ce) in enumerate(pieces, 1):
            rows = fetch_chunk(rd, cfg["prefixes"], cs, ce)
            if rows:
                # ★严格分区：该片只保留 [cs, ce) 且 ≤ ext_end 的日期。
                #   服务端的区间端点语义含端点（实测每个切片的边界日常被相邻两片各返回一次），
                #   不按切片右开区间裁剪会出现"同一天被两片各聚合一次"（值相同但白算，
                #   且一旦某片返回不全就会用残缺值覆盖完整值）。
                lo, hi, ce_i = int(start), int(ext_end), int(ce)
                rows = [r for r in rows if lo <= int(r[0]) <= hi and int(r[0]) < ce_i]
            if not rows:
                continue
            arr = np.array([[int(r[0]), float(r[2] or 0.0), float(r[3] or 0.0),
                             float(r[4] or 0.0)] for r in rows], dtype=np.float64)
            codes = [str(r[1]) for r in rows]
            dts = arr[:, 0].astype(np.int64)
            px = arr[:, 1]
            fs = arr[:, 2]
            ts = arr[:, 3]
            uniq_dates = np.unique(dts)
            date_seen.update(int(x) for x in uniq_dates)
            di = np.searchsorted(uniq_dates, dts)
            nd = len(uniq_dates)
            acc_all = np.zeros((nd, 2, 3), dtype=np.float64)

            acc_l1 = acc_l2 = None
            l1_rows = l2_rows = None
            if with_sector:
                skeys = [_sec_key(c) for c in codes]
                l1_rows = np.fromiter((sectors["l1_id"].get(c, -1) for c in skeys),
                                      dtype=np.int64, count=len(skeys))
                l2_rows = np.fromiter((sectors["l2_id"].get(c, -1) for c in skeys),
                                      dtype=np.int64, count=len(skeys))
                if verbose and si == 1:
                    print(f"[ext] 行业映射命中：l1 {int((l1_rows >= 0).sum())}/{len(skeys)}｜"
                          f"l2 {int((l2_rows >= 0).sum())}/{len(skeys)}", flush=True)
                acc_l1 = np.zeros((nd, sectors["n_l1"], 2, 3), dtype=np.float64)
                acc_l2 = np.zeros((nd, sectors["n_l2"], 2, 3), dtype=np.float64)

            for slot, share in ((0, fs), (1, ts)):
                good = np.isfinite(px) & (px > 0) & np.isfinite(share) & (share > 0)
                if not good.any():
                    continue
                gd, gmv, gsh = di[good], px[good] * share[good], share[good]
                acc_all[:, slot, 0] += np.bincount(gd, weights=gmv, minlength=nd)
                acc_all[:, slot, 1] += np.bincount(gd, weights=gsh, minlength=nd)
                acc_all[:, slot, 2] += np.bincount(gd, minlength=nd)
                if with_sector:
                    for arr_, ids, nsec in ((acc_l1, l1_rows, sectors["n_l1"]),
                                            (acc_l2, l2_rows, sectors["n_l2"])):
                        sid = ids[good]
                        mm = sid >= 0
                        if not mm.any():
                            continue
                        key = gd[mm] * nsec + sid[mm]
                        # ★轴序 (date, sector, slot, stat)：stat 0=Σ市值 1=Σ股本 2=只数
                        arr_[:, :, slot, 0] += np.bincount(
                            key, weights=gmv[mm], minlength=nd * nsec).reshape(nd, nsec)
                        arr_[:, :, slot, 1] += np.bincount(
                            key, weights=gsh[mm], minlength=nd * nsec).reshape(nd, nsec)
                        arr_[:, :, slot, 2] += np.bincount(
                            key, minlength=nd * nsec).reshape(nd, nsec)

            # 等权算术平均 / 中位数：主口径成分域（有价且有流通股本）
            good0 = np.isfinite(px) & (px > 0) & np.isfinite(fs) & (fs > 0)
            stat = np.zeros((nd, 3), dtype=np.float64)      # [Σclose, n, 0]
            if good0.any():
                stat[:, 0] = np.bincount(di[good0], weights=px[good0], minlength=nd)
                stat[:, 1] = np.bincount(di[good0], minlength=nd)
            med = np.full(nd, np.nan)
            if good0.any():
                gd2 = di[good0]
                gpx = px[good0]
                order = np.argsort(gd2, kind="stable")
                gd2s, gpxs = gd2[order], gpx[order]
                bnd = np.flatnonzero(np.r_[True, gd2s[1:] != gd2s[:-1]])
                bnd = np.r_[bnd, len(gd2s)]
                for a2, b2 in zip(bnd[:-1], bnd[1:]):
                    med[gd2s[a2]] = float(np.median(gpxs[a2:b2]))

            all_rows = []
            for k in range(nd):
                mv_f, sh_f, n_f = acc_all[k, 0]
                mv_t, sh_t, n_t = acc_all[k, 1]
                if n_f <= 0 or sh_f <= 0:
                    continue
                d = str(int(uniq_dates[k]))
                d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
                v_s = (stat[k, 0] / stat[k, 1]) if stat[k, 1] > 0 else None
                v_m = (None if not np.isfinite(med[k]) else float(med[k]))
                all_rows.append((d, float(mv_f / sh_f), int(n_f), float(mv_f), float(sh_f),
                                 (float(mv_t / sh_t) if (n_t > 0 and sh_t > 0) else None),
                                 float(mv_t), float(sh_t), built_at, v_s, v_m))
            con.executemany(
                "INSERT OR REPLACE INTO avg_price_daily "
                "(date,avg_price,n_stocks,sum_mv,sum_shares,avg_price_total,sum_mv_total,"
                " sum_shares_total,built_at,avg_price_simple,avg_price_median,src) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,'fsd')", all_rows)
            n_rows_all += len(all_rows)

            if with_sector:
                dstr = [f"{str(int(x))[:4]}-{str(int(x))[4:6]}-{str(int(x))[6:]}" for x in uniq_dates]
                srows, smeta = _sector_rows(sectors, dstr, acc_all, acc_l1, acc_l2, built_at, None)
                if srows:
                    con.executemany(
                        "INSERT OR REPLACE INTO avg_price_sector "
                        "(date,sector,avg_price,n_stocks,sum_mv,sum_shares,avg_price_total,built_at) "
                        "VALUES (?,?,?,?,?,?,?,?)", srows)
                    n_rows_sec += len(srows)
            con.commit()
            if verbose:
                print(f"[ext] 切片 {si}/{len(pieces)} {cs[:6]}~{ce[:6]}："
                      f"输入 {len(rows):,} 行 → 写入 {len(all_rows)} 日"
                      f"（累计 {n_rows_all} 日 / 行业 {n_rows_sec:,} 行）", flush=True)

        if date_seen:
            r0 = min(date_seen)
            r1 = max(date_seen)
            to_iso = lambda x: f"{str(x)[:4]}-{str(x)[4:6]}-{str(x)[6:]}"
            meta = {
                "ext_source": "free-stockdb（vendor/free-stockdb，LevelDB，本机 127.0.0.1:7899）",
                "ext_range_start": to_iso(r0), "ext_range_end": to_iso(r1),
                "ext_n_dates": str(len(date_seen)), "ext_built_at": built_at,
                "ext_prefixes": ",".join(cfg["prefixes"]),
                "ext_rules": "float/total/simple/median 四列同本地口径（股本取 free-stockdb 当日 float_share/total_share）",
                "ext_note": ("本地口径（bars.db）自 2016-03-31 起；此前由 free-stockdb 扩展段补齐"
                             "（同一套 4 条规则、同行业池与当前成分回溯）。"
                             "★本地口径 --rebuild 会清空全表 → 扩展段需重跑本脚本。"),
            }
            if with_sector and smeta:
                con.executemany(
                    "INSERT OR REPLACE INTO avg_price_sector_meta "
                    "(sector,level,name,parent,n_members,asof) VALUES (?,?,?,?,?,?)", smeta)
                meta["ext_sector_rows"] = str(n_rows_sec)
                meta["ext_sector_source"] = f"{sectors['label']}（{sectors['pool_file']}）"
            if cross_check:
                meta["ext_cross_check"] = json.dumps(
                    cross_check_sources(rd, lmax, int(cfg.get("cross_check_days") or 60)),
                    ensure_ascii=False)
            con.executemany("INSERT OR REPLACE INTO avg_price_meta VALUES (?,?)", list(meta.items()))
            con.commit()
        else:
            meta = {}
    finally:
        con.close()

    out = {"ok": True, "rows_all": n_rows_all, "rows_sector": n_rows_sec,
           "range": f"{meta.get('ext_range_start')}~{meta.get('ext_range_end')}" if meta else "",
           "elapsed": round(time.time() - t0, 1)}
    if verbose:
        print(f"[ext] 完成：扩展段 {out['range']}｜全A {n_rows_all} 日｜行业 {n_rows_sec:,} 行｜"
              f"{out['elapsed']}s", flush=True)
        if meta.get("ext_cross_check"):
            cc = json.loads(meta["ext_cross_check"])
            for k, v in cc.items():
                if v:
                    print(f"[ext] 交叉校验 {k}：{v.get('n')} 日｜日均绝对偏差 "
                          f"{v.get('diff_abs_mean'):.4f} 元（{v.get('pct_abs_mean'):.4f}%）"
                          f"｜最大 {v.get('diff_abs_max'):.4f} 元", flush=True)
    return out


# ══════════════════════════════════════════════════════════════════
# 两源交叉校验：free-stockdb 独立重算 vs 库内本地口径
# ══════════════════════════════════════════════════════════════════
def _fsd_rules_for_dates(rd, dates_iso: list) -> dict:
    """用 free-stockdb 对指定日期独立重算 4 条规则 → {date: {float,total,simple,median}}"""
    if not dates_iso:
        return {}
    d0 = min(dates_iso).replace("-", "")
    d1 = max(dates_iso).replace("-", "")
    rows = fetch_chunk(rd, DEFAULT_PREFIXES, d0, d1)
    want = set(x.replace("-", "") for x in dates_iso)
    acc = {}
    for r in rows:
        ds = str(r[0])
        if ds not in want:
            continue
        px = float(r[2] or 0.0)
        fs = float(r[3] or 0.0)
        ts = float(r[4] or 0.0)
        if px <= 0:
            continue
        a = acc.setdefault(ds, {"px": [], "mvf": 0.0, "shf": 0.0, "mvt": 0.0, "sht": 0.0})
        if fs > 0:
            a["px"].append(px)
            a["mvf"] += px * fs
            a["shf"] += fs
        if ts > 0:
            a["mvt"] += px * ts
            a["sht"] += ts
    out = {}
    for ds, a in acc.items():
        n = len(a["px"])
        if n == 0:
            continue
        iso = f"{ds[:4]}-{ds[4:6]}-{ds[6:]}"
        out[iso] = {
            "float": (a["mvf"] / a["shf"]) if a["shf"] > 0 else None,
            "total": (a["mvt"] / a["sht"]) if a["sht"] > 0 else None,
            "simple": float(np.mean(a["px"])),
            "median": float(np.median(a["px"])),
        }
    return out


def cross_check_sources(rd, local_max: str, days: int = 60) -> dict:
    """本地口径段（src<>'fsd'）的头 days 日 + 末 days 日：free-stockdb 重算 vs 库内本地行。

    ★必须排除扩展段自身，否则会变成"扩展段自比"，校验毫无意义（2026-10-01 修）。
    """
    if not OUT_DB.exists():
        return {}
    con = _connect_read(OUT_DB)
    try:
        loc = "src IS NULL OR src <> 'fsd'"
        head = [r[0] for r in con.execute(
            f"SELECT date FROM avg_price_daily WHERE {loc} ORDER BY date LIMIT ?", (days,))]
        tail = [r[0] for r in con.execute(
            f"SELECT date FROM avg_price_daily WHERE {loc} ORDER BY date DESC LIMIT ?", (days,))]
        dates = sorted(set(head) | set(tail))
        if not dates:
            return {}
        q = ("SELECT date, avg_price, avg_price_total, avg_price_simple, avg_price_median "
             f"FROM avg_price_daily WHERE ({loc}) AND date>=? AND date<=?")
        local = {r[0]: {"float": r[1], "total": r[2], "simple": r[3], "median": r[4]}
                 for r in con.execute(q, (dates[0], dates[-1]))}
    finally:
        con.close()
    fsd = _fsd_rules_for_dates(rd, dates)
    out = {}
    for rule in ("float", "total", "simple", "median"):
        diffs, pcts = [], []
        for d, lv in local.items():
            f = fsd.get(d) or {}
            a, b = f.get(rule), lv.get(rule)
            if a is None or b is None:
                continue
            diffs.append(a - b)
            if b:
                pcts.append((a / b - 1) * 100)
        if not diffs:
            continue
        da = np.abs(np.array(diffs))
        pa = np.abs(np.array(pcts))
        out[rule] = {"n": len(diffs),
                     "diff_abs_mean": float(da.mean()), "diff_abs_max": float(da.max()),
                     "pct_abs_mean": float(pa.mean()) if len(pa) else None,
                     "pct_abs_max": float(pa.max()) if len(pa) else None,
                     "label": RULE_LABELS.get(rule, rule)}
    return out


# ══════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════
def _diag() -> int:
    m = load_meta()
    lmin, lmax = local_range()
    smin, smax = series_range()
    print(f"本地口径段：{lmin} ~ {lmax}（meta.range_start/range_end）")
    print(f"整表区间  ：{smin} ~ {smax}（含扩展段）")
    ext0, ext1 = m.get("ext_range_start"), m.get("ext_range_end")
    if ext0:
        print(f"扩展段  ：{ext0} ~ {ext1}（{m.get('ext_n_dates')} 日，{m.get('ext_built_at')}）")
        print(f"  来源：{m.get('ext_source')}")
        print(f"  前缀：{m.get('ext_prefixes')}｜行业行：{m.get('ext_sector_rows', '—')}")
        if m.get("ext_cross_check"):
            try:
                cc = json.loads(m["ext_cross_check"])
                for k, v in cc.items():
                    print(f"  交叉校验 {k:<7} n={v['n']:>3} 日均绝对偏差 "
                          f"{v['diff_abs_mean']:.4f} 元（{v['pct_abs_mean']:.4f}%）"
                          f" 最大 {v['diff_abs_max']:.4f} 元（{v['pct_abs_max']:.4f}%）")
            except Exception:  # noqa: BLE001
                pass
    else:
        print("扩展段  ：未构建（python data/build_avg_price_ext.py）")
    return 0


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="用 free-stockdb 把平均股价序列往前扩（2000 起）")
    ap.add_argument("--start", help=f"扩展起点 YYYYMMDD（缺省配置/ {DEFAULT_START}）")
    ap.add_argument("--end", help="扩展终点 YYYYMMDD（缺省＝本地序列起点前一日）")
    ap.add_argument("--rebuild", action="store_true", help="重算扩展段（清掉 < 本地起点的行）")
    ap.add_argument("--no-sector", action="store_true", help="只扩全A，不算行业维度")
    ap.add_argument("--no-cross-check", action="store_true", help="跳过两源交叉校验")
    ap.add_argument("--diag", action="store_true", help="只看扩展段现状与交叉校验")
    a = ap.parse_args()
    if a.diag:
        return _diag()
    r = build_ext(start=a.start, end=a.end, rebuild=a.rebuild,
                  with_sector=(not a.no_sector),
                  cross_check=(False if a.no_cross_check else None))
    if r.get("skipped"):
        print(f"[ext] 跳过：{r.get('reason')}")
        return 0
    if not r.get("ok"):
        print(f"[ext] 失败：{r.get('error')}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
