# -*- coding: utf-8 -*-
r"""data/match_avg_price_rule.py — 判定「同花顺 830000 的 A股平均股价」到底是哪条算法

■ 背景
  同花顺 830000 的**计算公式没有公开**（也不是随便能取到的公开序列）。本库因此对**同一成分域**
  并列计算 4 条候选规则（见 data/build_avg_price.py::RULE_COLS）：
    float  = Σ(不复权收盘价 × 流通股本) ÷ Σ流通股本      （市值加权，原主口径）
    total  = Σ(不复权收盘价 × 总股本)   ÷ Σ总股本
    simple = Σ收盘价 ÷ 只数                              （等权算术平均）
    median = 收盘价中位数
  本脚本用**同花顺侧的观测值**去对：哪个规则对得上，830000 用的就是它。

■ 观测值从哪来（三种，任选）
  1. `--spot 2026-09-30=13.42`：直接在**同花顺客户端**里读 830000 当天的值（一个点就够粗判，
     多个点更稳）。可重复传多次。
  2. `--file <路径>`：同花顺客户端导出的 830000 日线文件（hd1.0 .day/.ext、CSV/TXT/Excel 都行，
     解析器与 data/ingest_ths_avg_price.py 同一套）。
  3. 已经用 data/ingest_ths_avg_price.py 入库过 → 直接 `--from-db` 用库里的 830000 序列。

■ 用法
    python data/match_avg_price_rule.py --spot 2026-09-30=13.42
    python data/match_avg_price_rule.py --spot 2026-09-29=13.35 --spot 2026-09-30=13.42
    python data/match_avg_price_rule.py --from-db                 # 用已入库的 830000 全序列
    python data/match_avg_price_rule.py --file C:\...\830000.day
    python data/match_avg_price_rule.py --from-db --pin           # 判定并把展示口径锁到命中规则
    python data/match_avg_price_rule.py --spot ... --pin --write-config   # 同时写回 config/params.yaml
    python data/match_avg_price_rule.py --spot ... --json

■ 判定口径
  单点：|偏差| 最小者胜（同时给出 4 条规则的取值与偏差，便于人工判断是否"都不像"）。
  多点/全序列：按 |偏差%| 的均值排序（同时给最大偏差、水平相关、日收益相关）。
  `--pin` 会把命中规则写进 avg_price_meta.display_rule（读侧 load_series 立即生效）；
  `--write-config` 额外写回 config/params.yaml::avg_price.display_rule（跨重建/发布保留）。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402
from data.build_avg_price import (DEFAULT_RULE, OUT_DB, RULE_COLS, RULE_LABELS,  # noqa: E402
                                  RULE_SHORT, _connect_read)

# 人工读数（同花顺客户端里读到的 830000 数值）落盘，便于复算与追溯
OBS_FILE = CACHE_DIR / "ths_avg_price_obs.json"
BARS_DB = CACHE_DIR / "bars.db"
CAP_DB = CACHE_DIR / "finance_ext.db"


def load_obs_file() -> pd.DataFrame:
    """读 --save-obs 落盘的人工读数 → DataFrame[date, close]"""
    if not OBS_FILE.exists():
        return pd.DataFrame(columns=["date", "close"])
    try:
        d = json.loads(OBS_FILE.read_text(encoding="utf-8")) or {}
        rows = d.get("observations") or []
        return pd.DataFrame([{"date": r["date"], "close": float(r["value"])} for r in rows])
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=["date", "close"])


def save_obs(obs: pd.DataFrame, kind: str = "close") -> Path:
    """把观测值并入 data/cache/ths_avg_price_obs.json（同日覆盖）"""
    old = load_obs_file()
    merged = pd.concat([old, obs], ignore_index=True) if not old.empty else obs
    merged = merged.drop_duplicates(subset=["date"], keep="last").sort_values("date")
    OBS_FILE.parent.mkdir(parents=True, exist_ok=True)
    OBS_FILE.write_text(json.dumps({
        "note": ("同花顺 PC 客户端「830000 A股平均股价」人工读数：收盘后读到的标 close，"
                 "盘中读到的标 intraday（盘中值与收盘值会有差异）"),
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "observations": [{"date": r["date"], "value": float(r["close"]), "kind": kind,
                          "from": "同花顺 PC 客户端人工读数"}
                         for r in merged.to_dict("records")],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return OBS_FILE


def explore_universe(dates: list) -> list:
    """按日枚举「算术平均」的若干**成分域**变体（直接查 bars.db），看哪个最贴观测值。

    这是为了回答"残差来自成分域还是别的"：ST / 北交所 / 低价股 各排除一遍。
    """
    if not BARS_DB.exists():
        return []
    con = _connect_read(BARS_DB)
    cap = set()
    if CAP_DB.exists():
        c2 = _connect_read(CAP_DB)
        try:
            cap = {str(r[0]).upper() for r in c2.execute(
                "SELECT DISTINCT code FROM capital WHERE circulating_capital > 0")}
        finally:
            c2.close()
    _o = load_obs_file()
    obs = ({str(r["date"]): float(r["close"]) for r in _o.to_dict("records")}
           if not _o.empty else {})
    out = []
    try:
        for d in sorted(set(dates)):
            if d not in obs:
                continue
            px_rows = con.execute(
                "SELECT code, close FROM daily_bar WHERE date=? AND adjust='none' AND close>0",
                (d,)).fetchall()
            st_rows = con.execute(
                "SELECT code, MAX(is_st) FROM daily_bar WHERE date=? GROUP BY code", (d,)).fetchall()
            st_map = {str(c).upper(): int(v or 0) for c, v in st_rows}
            data = {}
            for c, v in px_rows:
                c = str(c).upper()
                if c in cap and re.match(r"^\d{6}\.(SH|SZ|BJ)$", c):
                    data[c] = float(v)
            if not data:
                continue
            codes = sorted(data)
            arr = np.array([data[c] for c in codes])
            is_st = np.array([st_map.get(c, 0) for c in codes]).astype(bool)
            is_bj = np.array([c.endswith(".BJ") for c in codes])
            variants = {
                "全部A股": np.ones(len(codes), bool),
                "剔ST": ~is_st,
                "剔北交所": ~is_bj,
                "剔ST+剔北交所": (~is_st) & (~is_bj),
                "剔价格<1元": arr >= 1.0,
                "剔价格<2元": arr >= 2.0,
                "剔价格<5元": arr >= 5.0,
            }
            row = {"date": d, "obs": obs[d], "n_all": len(codes), "variants": {}}
            for name, m in variants.items():
                if m.sum() == 0:
                    continue
                mu = float(arr[m].mean())
                row["variants"][name] = {"n": int(m.sum()), "mean": round(mu, 4),
                                         "diff": round(mu - obs[d], 4),
                                         "diff_pct": round((mu / obs[d] - 1) * 100, 3)}
            best = min(row["variants"].items(), key=lambda kv: abs(kv[1]["diff_pct"]))
            row["best"] = best[0]
            out.append(row)
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


# ★R46：immutable 候选必须过 data/ro_connect.py 守卫（唯一判据来源）；
#   import 失败（脚本目录不在 sys.path 等）时**不做 immutable 尝试**（保守）。
try:
    from data.ro_connect import ro_suffixes as _ro_suffixes
except Exception:                                            # pragma: no cover
    def _ro_suffixes(_db, **_kw):
        return ("?mode=ro", ""), "ro_connect 不可用 ⇒ 不做 immutable 尝试"


def _connect_read(db: Path) -> sqlite3.Connection:
    uri = Path(db).resolve().as_uri()
    last = None
    for suffix in _ro_suffixes(db)[0]:                     # ★R46：immutable 走守卫
        con = None
        try:
            con = sqlite3.connect(uri + suffix, uri=True, timeout=30) if suffix \
                else sqlite3.connect(str(db), timeout=30)
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return con
        except Exception as e:  # noqa: BLE001
            last = e
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    raise last


def load_rules(dates: list = None) -> pd.DataFrame:
    """本地自算的 4 条规则序列（date, avg_price, avg_price_total, avg_price_simple, avg_price_median, n_stocks）"""
    if not OUT_DB.exists():
        raise RuntimeError(f"库不存在：{OUT_DB}（先 python data/build_avg_price.py）")
    con = _connect_read(OUT_DB)
    try:
        have = {r[1] for r in con.execute("PRAGMA table_info(avg_price_daily)").fetchall()}
        need = [RULE_COLS[r] for r in RULE_COLS if RULE_COLS[r] in have]
        if "avg_price" not in need:
            raise RuntimeError("avg_price_daily 缺 avg_price 列（库异常）")
        q = "SELECT date, n_stocks, " + ", ".join(need) + " FROM avg_price_daily"
        args = []
        if dates:
            q += " WHERE date IN (" + ",".join("?" * len(dates)) + ")"
            args = list(dates)
        q += " ORDER BY date"
        df = pd.read_sql_query(q, con, params=args)
    finally:
        con.close()
    return df


def load_ths_from_db() -> pd.DataFrame:
    """库里已入库的 830000 序列（date, close）"""
    con = _connect_read(OUT_DB)
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "ths_avg_price" not in tabs:
            return pd.DataFrame(columns=["date", "close"])
        return pd.read_sql_query("SELECT date, close FROM ths_avg_price ORDER BY date", con)
    finally:
        con.close()


def parse_spots(items: list) -> pd.DataFrame:
    """'2026-09-30=13.42' / '20260930=13.42' → DataFrame[date, close]"""
    rows = []
    for it in items or []:
        m = re.match(r"^\s*(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})\s*=\s*([0-9.]+)\s*$", str(it))
        if not m:
            raise ValueError(f"--spot 格式应为 <日期>=<数值>，收到 {it!r}")
        rows.append({"date": f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "close": float(m.group(4))})
    return pd.DataFrame(rows)


def parse_file(path: Path) -> pd.DataFrame:
    """复用 ingest 的解析器（hd1.0 / CSV / TXT / Excel）→ DataFrame[date, close]"""
    from data.ingest_ths_avg_price import clean, parse_any
    df, _parser = parse_any(Path(path))
    df = clean(df, Path(path).name)
    return df[["date", "close"]] if not df.empty else pd.DataFrame(columns=["date", "close"])


def _corr(a, b) -> float | None:
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def match(obs: pd.DataFrame, local: pd.DataFrame) -> dict:
    """逐规则对照 → 排序结果"""
    res = {"ok": False, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "rules": []}
    if obs is None or obs.empty:
        res["error"] = "没有观测值（用 --spot / --file / --from-db 提供同花顺 830000 的数值）"
        return res
    if local is None or local.empty:
        res["error"] = "本地库里没有共同交易日的数据"
        return res
    m = obs.merge(local, on="date", how="inner")
    if m.empty:
        res["error"] = ("观测日期与本地序列没有交集（本地序列 "
                        f"{local['date'].min()} ~ {local['date'].max()}）")
        return res
    t = m["close"].to_numpy(float)
    out = []
    for r, col in RULE_COLS.items():
        if col not in m.columns:
            continue
        v = pd.to_numeric(m[col], errors="coerce").to_numpy(float)
        ok = np.isfinite(v)
        if ok.sum() == 0:
            continue
        d = t[ok] - v[ok]
        base = v[ok]
        pct = d / base * 100
        out.append({
            "rule": r, "col": col, "label": RULE_LABELS.get(r, r), "short": RULE_SHORT.get(r, r),
            "n": int(ok.sum()),
            "diff_mean": float(np.mean(d)), "diff_abs_mean": float(np.mean(np.abs(d))),
            "diff_abs_max": float(np.max(np.abs(d))),
            "pct_mean": float(np.mean(pct)), "pct_abs_mean": float(np.mean(np.abs(pct))),
            "pct_abs_max": float(np.max(np.abs(pct))),
            "corr_level": _corr(t[ok], v[ok]) if ok.sum() >= 3 else None,
            "corr_return": (_corr(np.diff(t[ok]) / t[ok][:-1], np.diff(v[ok]) / v[ok][:-1])
                            if ok.sum() >= 4 else None),
            "last_date": str(m["date"].to_numpy()[ok][-1]),
            "last_ths": float(t[ok][-1]), "last_local": float(v[ok][-1]),
        })
    if not out:
        res["error"] = "本地序列缺少候选规则列（先 python data/build_avg_price.py --rebuild）"
        return res
    out.sort(key=lambda x: (x["pct_abs_mean"], x["diff_abs_mean"]))
    # 逐日明细（每个观测日、每条规则的本地值与该日偏差%）——用来定位残差是哪一天/哪条规则贡献的
    per_day = []
    for w in m.to_dict("records"):
        rec = {"date": str(w["date"]), "obs": round(float(w["close"]), 4)}
        for key, col in RULE_COLS.items():
            v = w.get(col)
            if v is not None and pd.notna(v):
                rec[key] = round(float(v), 4)
                rec[key + "_diff_pct"] = round((float(v) / float(w["close"]) - 1) * 100, 3)
            else:
                rec[key + "_diff_pct"] = None
        per_day.append(rec)
    res.update({"ok": True, "obs_n": int(len(m)), "best": out[0]["rule"],
                "best_label": out[0]["label"], "rules": out, "per_day": per_day,
                "obs_span": f"{m['date'].min()}~{m['date'].max()}",
                "local_span": f"{local['date'].min()}~{local['date'].max()}"})
    # 判定强度：① 与次好的差距倍数（规则族是否被明确区分）② 绝对残差（是否还有成分域/时点差异）
    if len(out) >= 2:
        res["margin_pct"] = round(out[1]["pct_abs_mean"] - out[0]["pct_abs_mean"], 4)
        _ratio = (out[1]["pct_abs_mean"] / out[0]["pct_abs_mean"]
                  if out[0]["pct_abs_mean"] else 999.0)
        res["margin_ratio"] = round(_ratio, 2)
        res["confident"] = bool(out[0]["pct_abs_mean"] < 2.0 and _ratio >= 5)
        res["residual_pct"] = round(out[0]["pct_abs_mean"], 4)
    return res


def _write_config_rule(rule: str) -> bool:
    """把 display_rule 写回 config/params.yaml —— **保留注释与其余内容**（逐行改写，不整文件 dump）。

    为什么不用 yaml.safe_dump：params.yaml 是用户私有配置、带大量注释（还有别人并行添加的段），
    整文件重写会把注释和键序全丢掉。这里只在 `avg_price:` 段里替换/插入 `display_rule:` 一行。
    """
    p = BASE / "config" / "params.yaml"
    if not p.exists():
        return False
    lines = p.read_text(encoding="utf-8").splitlines()
    out, in_avg, done = [], False, False
    for ln in lines:
        if re.match(r"^avg_price:\s*$", ln):
            in_avg = True
            out.append(ln)
            continue
        if in_avg and re.match(r"^\S", ln):        # 下一个顶层键 → 段结束
            if not done:                            # 段里没有 display_rule → 在段尾补一行
                out.append(f'  display_rule: "{rule}"   # 由 data/match_avg_price_rule.py 判定后锁定')
                done = True
            in_avg = False
            out.append(ln)
            continue
        if in_avg and re.match(r"^\s+display_rule:\s*", ln):
            out.append(f'  display_rule: "{rule}"   # 由 data/match_avg_price_rule.py 判定后锁定')
            done = True
            continue
        out.append(ln)
    if in_avg and not done:                         # avg_price 是文件最后一段
        out.append(f'  display_rule: "{rule}"')
        done = True
    if not done:                                    # 整个文件没有 avg_price 段 → 末尾追加
        out += ["", "# 平均股价展示口径（4 条候选规则里选一条，见 data/match_avg_price_rule.py）",
                "avg_price:", f'  display_rule: "{rule}"']
        done = True
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return done


def pin(rule: str, write_config: bool = False) -> dict:
    """把展示口径锁到 rule（写 avg_price_meta.display_rule；可选写回 config/params.yaml）"""
    if rule not in RULE_COLS:
        raise ValueError(f"未知规则 {rule!r}")
    con = sqlite3.connect(str(OUT_DB), timeout=30)
    try:
        con.executemany("INSERT OR REPLACE INTO avg_price_meta VALUES (?,?)", [
            ("display_rule", rule),
            ("display_rule_label", RULE_LABELS.get(rule, rule)),
            ("display_rule_pinned_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ])
        con.commit()
    finally:
        con.close()
    info = {"pinned": rule, "db": True, "config": False}
    if write_config:
        try:
            info["config"] = _write_config_rule(rule)
        except Exception as e:  # noqa: BLE001
            info["config_error"] = str(e)[:80]
    return info


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="判定同花顺 830000「A股平均股价」对应哪条本地自算规则")
    ap.add_argument("--spot", action="append", default=[],
                    help="观测值 <日期>=<数值>（可重复），如 --spot 2026-09-30=13.42")
    ap.add_argument("--file", default=None, help="同花顺客户端导出的 830000 日线文件")
    ap.add_argument("--from-db", action="store_true", help="用库里已入库的 830000 序列（ingest 过）")
    ap.add_argument("--from-obs", action="store_true",
                    help="用已落盘的人工读数（data/cache/ths_avg_price_obs.json）")
    ap.add_argument("--save-obs", action="store_true",
                    help="把本次 --spot 的观测值写进 data/cache/ths_avg_price_obs.json（同日覆盖）")
    ap.add_argument("--explore", action="store_true",
                    help="额外枚举成分域变体（剔ST / 剔北交所 / 剔低价）看残差来源（会读 bars.db，约 10s/日）")
    ap.add_argument("--pin", action="store_true", help="把命中规则写进 avg_price_meta.display_rule")
    ap.add_argument("--write-config", action="store_true",
                    help="配合 --pin：同时写回 config/params.yaml::avg_price.display_rule")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    if not OUT_DB.exists():
        print(f"库不存在：{OUT_DB}（先 python data/build_avg_price.py）")
        return 1

    frames = []
    if args.spot:
        sp = parse_spots(args.spot)
        frames.append(sp)
        if args.save_obs and not sp.empty:
            pth = save_obs(sp)
            print(f"[match] 观测值已落盘：{pth}（{len(sp)} 条）")
    if args.file:
        frames.append(parse_file(Path(args.file)))
    if args.from_obs:
        frames.append(load_obs_file())
    if args.from_db:
        frames.append(load_ths_from_db())
    obs = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "close"])
    if not obs.empty:
        obs = obs.drop_duplicates(subset=["date"], keep="last").sort_values("date")

    local = load_rules(sorted(obs["date"]) if not obs.empty else None)
    if local.empty and not obs.empty:
        local = load_rules(None)          # 观测日不在本地序列里 → 全量再 inner join（给出交集提示）
    r = match(obs, local)

    if args.explore and not obs.empty:
        r["explore"] = explore_universe(sorted(obs["date"]))

    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r.get("ok") else 1

    if not r.get("ok"):
        print(f"[match] {r.get('error')}")
        return 1

    print(f"[match] 观测 {r['obs_n']} 个交易日（{r['obs_span']}）⟷ 本地序列（{r['local_span']}）")
    print(f"{'规则':<8}{'说明':<34}{'日均绝对偏差%':>12}{'最大%':>9}{'日均绝对偏差元':>14}{'末日本地':>10}")
    for x in r["rules"]:
        mark = " ★" if x["rule"] == r["best"] else "  "
        print(f"{x['short']:<8}{x['label'][:32]:<34}{x['pct_abs_mean']:>12.4f}"
              f"{x['pct_abs_max']:>9.4f}{x['diff_abs_mean']:>14.4f}{x['last_local']:>10.4f}{mark}")
    b = r["rules"][0]
    print(f"[match] 判定：同花顺 830000 ≈ **{b['label']}**（{b['rule']}）"
          f"｜日均绝对偏差 {b['diff_abs_mean']:.4f} 元 / {b['pct_abs_mean']:.4f}%"
          + (f"｜与次好差 {r.get('margin_pct'):.4f} 个百分点" if r.get("margin_pct") is not None else ""))
    if r.get("per_day"):
        print("[match] 逐日（各规则与观测的偏差%）：")
        head = f"{'日期':<12}{'观测':>9}" + "".join(f"{x:>12}" for x in
                                                  (RULE_SHORT.get(k, k) for k in RULE_COLS))
        print("  " + head)
        for row in r["per_day"]:
            line = f"{row['date']:<12}{row['obs']:>9.3f}"
            for k in RULE_COLS:
                d = row.get(k + "_diff_pct")
                line += f"{('—' if d is None else f'{d:+.3f}'):>12}"
            print("  " + line)
    if not r.get("confident"):
        print("[match] ⚠ 判定置信度不高（残差偏大或与次好接近）：建议多给几个观测点（不同年份/不同波动阶段），"
              "或直接导出 830000 全历史用 --file / --from-db 再判。")
    elif (r.get("residual_pct") or 0) > 0.5:
        print(f"[match] 规则族已锁定：**{b['label']}**（与次好差 {r.get('margin_pct'):.2f} 个百分点"
              f"＝{r.get('margin_ratio')}×）；但仍有 {r.get('residual_pct'):.3f}% 残差 → "
              "用 --explore 查成分域（ST/北交所/低价股），或补几个**收盘后**的读数"
              "（盘中读数与收盘值天然有差）。")

    if r.get("explore"):
        print("[match] 成分域变体（算术平均；看残差是不是来自 ST/北交所/低价股）：")
        for row in r["explore"]:
            print(f"  {row['date']} 观测 {row['obs']:.3f}｜全力 n={row['n_all']}"
                  f"｜最贴：{row['best']}")
            for name, v in row["variants"].items():
                star = " ★" if name == row["best"] else "  "
                print(f"     {name:<14} n={v['n']:>5} mean={v['mean']:>9.4f} "
                      f"差 {v['diff']:>+8.4f}（{v['diff_pct']:>+7.3f}%）{star}")

    if args.pin:
        info = pin(r["best"], write_config=args.write_config)
        print(f"[match] 已锁定展示口径 display_rule={info['pinned']}"
              f"（库 {'✔' if info['db'] else '✘'}｜config {'✔' if info['config'] else '—'}）"
              "；读侧立即生效，页面下次请求即用该规则。")
    else:
        print(f"[match] 想锁定：python data/match_avg_price_rule.py "
              f"{'--from-db' if args.from_db else ('--from-obs' if args.from_obs else '--spot <日期>=<数值>')}"
              " --pin [--write-config]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
