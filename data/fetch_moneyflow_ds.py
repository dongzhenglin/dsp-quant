# -*- coding: utf-8 -*-
"""data/fetch_moneyflow_ds.py — 用「数据源软件」补资金流细分档位（★2026-11-24 R540）

为什么需要它
------------
`data/migration/p11_moneyflow.py`（日链第 9 步）走 **新浪** MoneyFlow：
  实测 2026-11-24 写入 3,703 行，但 **small_net / mid_net / large_net 全是 NULL**
  —— 新浪只给 main_net（主力）+ xlarge_net（超大单）。
而「数据源软件」的 `eastmoney:moneyflow` 适配器返回 **5 档 + 主力占比**：
  main_net / small_net / mid_net / big_net / super_net / main_net_pct
  ⇒ 正好补上 p11 缺的那三档。

所以本工具**不是替代 p11**（软件 schema 只有 9 列、东财单次上限 20 只、push2his 会限速），
而是**补洞**：把已入库但为 NULL 的档位，用东财口径填上。

安全约束（重要）
----------------
1. **只填空，不覆盖**：目标列已有非 NULL 值时保留原值 —— 避免东财/新浪两套口径在同一行打架。
2. **默认 dry-run**：不加 --apply 只打印"将要补多少格"，不写库。
3. 写库用 WAL + timeout，不与 p11 的写入互锁死。

用法
----
    .venv/Scripts/python.exe -B -X utf8 data/fetch_moneyflow_ds.py --codes 000001,600519
    .venv/Scripts/python.exe -B -X utf8 data/fetch_moneyflow_ds.py --codes 000001,600519 --apply
    .venv/Scripts/python.exe -B -X utf8 data/fetch_moneyflow_ds.py --missing-only --limit 200 --apply

依赖：数据源软件在 D:/DEEPSEEK/数据源软件（可用 --ds-root 覆盖）。
"""
from __future__ import annotations

import argparse
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "moneyflow.db"
DS_ROOT = Path("D:/DEEPSEEK/数据源软件")
DS_STORE = Path("store") / "moneyflow" / "eastmoney_moneyflow_daily.parquet"

# 软件列 -> 仓库列（只映射语义相同的；close/pct/ind_net/sina_turnover 软件不提供）
COLMAP = {
    "main_net": "main_net",
    "small_net": "small_net",
    "mid_net": "mid_net",
    "big_net": "large_net",      # 东财 big = 仓库 large
    "super_net": "xlarge_net",   # 东财 super = 仓库 xlarge
    "main_net_pct": "main_ratio",
}


def norm_code(c: str) -> str:
    """000001 -> 000001.SZ / 600519 -> 600519.SH / 430139 -> 430139.BJ"""
    c = str(c).strip().upper()
    if "." in c:
        return c
    if len(c) != 6 or not c.isdigit():
        return c
    if c[0] in "69":
        return c + ".SH"
    if c[0] in "03":
        return c + ".SZ"
    if c[0] in "48":
        return c + ".BJ"
    return c


def pick_python(ds_root: Path) -> str:
    for cand in (ds_root / ".venv" / "Scripts" / "python.exe",
                 BASE / ".venv" / "Scripts" / "python.exe"):
        if cand.exists():
            return str(cand)
    return sys.executable


def run_fetch(ds_root: Path, codes, timeout=300) -> int:
    # ★R582：单批超时 **120 → 300 s**。实测（2026-11-25 00:2x）：
    #   · 5 只批 ≈ 98 s    · 20 只批 > 120 s（被 120s 打死，rc=124）
    #   ⇒ 每个 fetch 会话有 **~90 s 固定开销** + 约 1.6 s/只
    #   ⇒ 批越大越划算（适配器上限正好 20），300 s 能从容容纳 20 只（≈122 s）。
    #   预算超支最坏 = 300 s，1200+300=1500 < 该步 1800 s 超时，仍安全。
    py = pick_python(ds_root)
    # ★★R596：**必须显式指定主源 eastmoney_moneyflow**。
    #   根因（2026-11-25 实测）：不指定时软件按回退链选源，本次落在 **akshare** 备源上
    #   ⇒ 它只写 moneyflow_akshare.parquet，而那个文件是**另一套表结构**
    #     （序号/股票代码/最新价/涨跌幅/换手率/流入资金/流出资金/净额/成交额，无 date、无五档）
    #   ⇒ 本脚本读的 eastmoney_moneyflow_daily.parquet 一直没更新（mtime 卡在 11:38）
    #   ⇒ **plan_updates 永远 0 行**（＝这个补档步骤此前一直空转）。
    #   指定主源后实测：store 写入正常，small_net/mid_net/big_net/super_net 均有值。
    cmd = [py, "-B", "-X", "utf8", "-m", "datasource", "fetch", "moneyflow",
           "--codes", ",".join(codes), "--source", "eastmoney_moneyflow"]
    t0 = time.time()
    # ★R561：改用 Popen + 超时后 taskkill /T /F —— 杀整棵进程树。
    #   R560 实测教训：父进程被外部杀掉（管道步骤超时）时，subprocess.run 起的
    #   -m datasource 子进程会变成孤儿并继续占着软件的单会话锁，导致后续 fetch
    #   全被"拒绝启动"，直到人工清理。/T 连子进程一起收，才不会留孤儿。
    p = subprocess.Popen(cmd, cwd=str(ds_root), stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace")
    try:
        out, _ = p.communicate(timeout=timeout)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                           capture_output=True, timeout=30)
        except Exception:
            pass
        out, rc = "", 124
    dt = time.time() - t0
    tail = [l for l in (out or "").splitlines() if l.strip()]
    # ★R736：原来只打 tail[-1]（数据源软件最后一行是 JSON 的 `}`）⇒ 日志里 76 行 `| }`，
    #   看不出「东财 push2his 触发 IP 级限流」这种真因。现在优先挑**带错误标记的那一行**。
    pick = ""
    for l in reversed(tail):
        if any(k in l for k in ("✗", "限流", "失败", "ERROR", "Error", "Traceback")):
            pick = l
            break
    if not pick and tail:
        pick = tail[-1]
    print("   [ds] rc=%d %.1fs | %s" % (rc, dt, pick.strip()[:200]))
    return rc


def load_store(ds_root: Path) -> pd.DataFrame:
    """读软件 store 里的 moneyflow parquet，并★过入库闸门（R556）。"""
    p = ds_root / DS_STORE
    if not p.exists():
        raise SystemExit("软件 store 里没有 moneyflow parquet：%s" % p)
    df = pd.read_parquet(p)
    # ★R556（业主需求）：下载后先校验，合格才允许进入后续（进一步写库）。
    if str(BASE) not in sys.path:          # 直接跑本脚本时，仓库根不在 sys.path
        sys.path.insert(0, str(BASE))
    from data.ingest_gate import Gate, validate_df
    _g = Gate(name="moneyflow_store", required=("date", "code", "main_net", "small_net"),
              key_cols=("main_net",), date_col="date", max_lag_days=10)
    _ok, _reasons = validate_df(df, _g)
    if not _ok:
        raise SystemExit("★入库闸门拒绝（%s）：%s" % (DS_STORE.name, "；".join(_reasons)))
    print("   [gate] 通过：%d 行、%d 列" % (len(df), len(df.columns)))
    return df


def plan_updates(df: pd.DataFrame, codes, date: str):
    """返回 [(date, code, {col: val})]；只包含"库里有行、目标列为 NULL"的补洞。"""
    want = {norm_code(c) for c in codes}
    d = df.copy()
    d["code"] = d["code"].map(norm_code)
    d = d[d["code"].isin(want)]
    if date:
        d = d[d["date"].astype(str).str[:10] == date]
    if d.empty:
        return []
    tgt = list(dict.fromkeys(COLMAP.values()))
    con = sqlite3.connect("file:" + DB.as_posix() + "?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT date, code, %s FROM moneyflow_daily WHERE date=?" % ", ".join(tgt),
            (date,)).fetchall()
    finally:
        con.close()
    have = {(r[0], r[1]): dict(zip(tgt, r[2:])) for r in rows}
    out = []
    for _, r in d.iterrows():
        key = (str(r["date"])[:10], r["code"])
        cur = have.get(key)
        if cur is None:
            continue          # 库里没这行 => 不新增
        patch = {}
        for src_col, dst_col in COLMAP.items():
            if src_col not in d.columns:
                continue
            val = r[src_col]
            if pd.isna(val):
                continue
            if cur.get(dst_col) is not None:
                continue      # 已有值就不动（口径以先写的为准）
            patch[dst_col] = float(val)
        if patch:
            out.append((key[0], key[1], patch))
    return out


def apply_updates(plans) -> int:
    if not plans:
        return 0
    con = sqlite3.connect(DB.as_posix(), timeout=30)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        n = 0
        for date, code, patch in plans:
            sets = ", ".join("%s=?" % k for k in patch)
            con.execute(
                "UPDATE moneyflow_daily SET %s, updated_at=? WHERE date=? AND code=?" % sets,
                list(patch.values()) + [datetime.now().strftime("%Y-%m-%d %H:%M:%S"), date, code])
            n += 1
        con.commit()
        return n
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser(description="用数据源软件补资金流细分档位（只填空，不覆盖）")
    ap.add_argument("--codes", default="", help="股票代码（逗号分隔，6 位或带后缀）")
    # ★R581：--date 默认**不再取"今天"**，而是"表里最新有数据的那天"。
    #   起因：23:57 那轮跑的是 11-24（5,560 只 NULL），但过了午夜再跑，
    #   "今天"变成 11-25 ⇒ 查了个空日子 ⇒ 打印"0 只"、直接退出（空转）。
    #   管道在 00:0x 的重试轮就会踩这个坑。⇒ 默认取 MAX(date)，语义更稳。
    ap.add_argument("--date", default="",
                    help="目标日期（默认=表里最新有数据的那天，不是'今天'）")
    ap.add_argument("--missing-only", action="store_true", help="从库里取该日 small_net 为 NULL 的票")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少只（0=不限）")
    ap.add_argument("--chunk", type=int, default=20, help="每批只数（软件上限 20）")
    ap.add_argument("--apply", action="store_true", help="真的写库（默认 dry-run）")
    # ★R570：自限预算 —— 实测并发时单只可达 21 s（空闲 1.27 s），
    #   400 只在最坏情况下要 2.4 小时 ⇒ 会撞管道该步 1800s 超时。
    #   给它一个"跑到点就收工"的上限（不是失败，是部分完成），下一轮继续。
    ap.add_argument("--max-seconds", type=int, default=1200,
                    help="本轮预算秒数（默认 1200；到点正常收工，不算失败）")
    # ★R736：连续失败熔断（主源限速时不再一批批试完；默认 3 批）
    ap.add_argument("--fail-limit", type=int, default=3,
                    help="连续多少批 fetch 非 0 就收工（默认 3；主源限速时省预算）")
    ap.add_argument("--ds-root", default=str(DS_ROOT), help="数据源软件目录")
    a = ap.parse_args()

    ds_root = Path(a.ds_root)
    if not ds_root.exists():
        raise SystemExit("数据源软件目录不存在：%s" % ds_root)

    # ★R581：未指定 --date 时取**表里最新有数据的日期**（不是"今天"）。
    #   起因：23:57 那轮跑的是 11-24（5,560 只 NULL），但过了午夜再跑，
    #   "今天"变成 11-25 ⇒ 查了个空日子 ⇒ 打印"0 只"、直接退出（空转）。
    #   管道在 00:0x 的重试轮就会踩这个坑。
    if not a.date:
        _c0 = sqlite3.connect("file:" + DB.as_posix() + "?mode=ro", uri=True)
        try:
            a.date = _c0.execute("SELECT MAX(date) FROM moneyflow_daily").fetchone()[0] or ""
        finally:
            _c0.close()
        print("   [日期] 未指定 --date ⇒ 取表里最新日期 %s" % a.date)
        if not a.date:
            raise SystemExit("moneyflow_daily 是空表，无法推断日期")

    codes = [x for x in (a.codes or "").split(",") if x.strip()]
    if a.missing_only and not codes:
        con = sqlite3.connect("file:" + DB.as_posix() + "?mode=ro", uri=True)
        try:
            codes = [r[0] for r in con.execute(
                "SELECT code FROM moneyflow_daily WHERE date=? AND small_net IS NULL ORDER BY code",
                (a.date,)).fetchall()]
        finally:
            con.close()
        print("[缺档] 该日 small_net 为 NULL 的票 = %d 只" % len(codes))
    if not codes:
        # ★2026-12-03 R730：这是**"已经补满了"**，不是失败。旧实现 `raise SystemExit(...)` 让退出码=1，
        #   于是日链把它记成「失败」、页面红一条（2026-12-03 08:42 就是这句：
        #   `[缺档] 该日 small_net 为 NULL 的票 = 0 只` → 被当失败）。幂等工具的空转必须 rc=0。
        print("[完成] 该日没有待补的代码（small_net 无 NULL / 未指定 --codes）⇒ 本轮无事可做，rc=0")
        return 0
    if a.limit and len(codes) > a.limit:
        codes = codes[:a.limit]

    # ★R557（业主需求）：下载前先择优 —— 复用 provider_probe 的缓存/现探结果。
    if str(BASE) not in sys.path:
        sys.path.insert(0, str(BASE))
    try:
        from data.provider_probe import pick_best
        _pick = pick_best("moneyflow")
        print("[择优] 最优提供方 = %s（%s，%ss）" % (_pick.get("best"), _pick.get("reason"), _pick.get("seconds")))
        # ★R560：best=None 可能是"无缓存（下载路径禁止现探）"⇒ 此时**不必中断**：
        #   本工具本身就是「数据源软件」路径。只有探测明确指向**别家更快**时才需要人工判断。
        if _pick.get("best") not in (None, "datasource"):
            raise SystemExit("★择优结论不是数据源软件（best=%s）—— 请先排查" % _pick.get("best"))
    except SystemExit:
        raise
    except Exception as e:
        print("[择优] 跳过（%s）—— 继续按「数据源软件」执行" % str(e)[:60])

    print("[计划] 代码 %d 只 | 日期 %s | 批大小 %d | %s"
          % (len(codes), a.date, a.chunk, "★写库" if a.apply else "dry-run（不写）"))

    # ★★R596：**主源预检**。东财 push2his 常被 IP 级限速（实测 2026-11-25 12:35-12:37 连续失败），
    #   一旦限速，整个 1200s 预算会白跑（每批都失败但都耗满时间）。
    #   先用**第一只**探一次：失败就立刻收工，把预算留给下一轮（不判失败）。
    # ★★R701（2026-11-27）：预检从「1 只 1 次」改为「最多 3 只 × 间隔 15 s」。
    #   现场（11-27 20:40:29）：预检只探 1 只、rc=1 就整步放弃 ⇒「可补 0 行（主源限速，本轮未执行）」，
    #   而 4,000+ 只的 small/mid/large 三档缺口就是靠这一步每晚慢慢补的 —— 一次瞬时失败=整晚白等。
    #   限速通常是**单次/短窗**行为：换一只再探 + 15 s 退避即可恢复（每只 ≈19 s，最坏多花 ~50 s，
    #   远小于「整晚 0 行」的代价）。3 次都失败才收工，并如实写明是几次探测失败。
    if codes:
        _probe_pool = codes[:3]
        _probe_ok = False
        for _i, _pc in enumerate(_probe_pool, 1):
            _t_probe = time.time()
            _rc = run_fetch(ds_root, [_pc])
            if _rc == 0:
                print("   [预检] 主源可用（第 %d/%d 次探测，%.0fs）⇒ 继续"
                      % (_i, len(_probe_pool), time.time() - _t_probe))
                _probe_ok = True
                break
            print("   [预检] 第 %d/%d 次探测失败（rc=%d，%.0fs，标的 %s）%s"
                  % (_i, len(_probe_pool), _rc, time.time() - _t_probe, _pc,
                     "→ 15s 后换标的再探" if _i < len(_probe_pool) else "→ 本轮放弃"))
            if _i < len(_probe_pool):
                time.sleep(15)
        if not _probe_ok:
            print("[汇总] 可补 0 行（主源 %d 次探测均不可用：限速/风控；非数据故障，下一轮重试）"
                  % len(_probe_pool))
            return 0
    total = []
    _t_start = time.time()
    # ★R736（2026-12-02 实测）：**连续失败熔断**。当晚现场：前 3 批 rc=0（可补 5/3/2 行），
    #   第 4 批起 76 批全部 rc=1（东财限速），脚本仍一批批试完 80 批 ⇒ 白烧 8 分钟，
    #   日志满屏「⚠ 该批 fetch 非 0，跳过」却不说明原因。
    #   主源预检只探第 1 只，挡不住"跑几批后才被限速"这种形态 ⇒ 这里按**连续失败**收工：
    #   连续 N 批（默认 3）失败就判定「主源限速」，把预算留给下一轮（exit 0，不算数据故障）。
    _fail_limit = max(1, int(getattr(a, "fail_limit", 3) or 3))
    _consec_fail = 0
    _batches_ok = 0
    for i in range(0, len(codes), a.chunk):
        # ★R570：到预算就收工（部分完成，不报错）
        if time.time() - _t_start > a.max_seconds:
            print("   [预算] 已用 %.0fs ≥ %ds ⇒ 本轮收工，剩余 %d 只留给下一轮"
                  % (time.time() - _t_start, a.max_seconds, len(codes) - i))
            break
        batch = codes[i:i + a.chunk]
        print("  批 %d/%d：%d 只" % (i // a.chunk + 1, (len(codes) + a.chunk - 1) // a.chunk, len(batch)))
        if run_fetch(ds_root, batch) != 0:
            _consec_fail += 1
            print("    ⚠ 该批 fetch 非 0（连续第 %d/%d 批）" % (_consec_fail, _fail_limit))
            if _consec_fail >= _fail_limit:
                print("   [熔断] 连续 %d 批失败（主源限速/风控）⇒ 本轮收工：已补 %d 行，剩余 %d 只留给下一轮"
                      % (_consec_fail, len(total), len(codes) - i - len(batch)))
                break
            continue
        _consec_fail = 0
        _batches_ok += 1
        plans = plan_updates(load_store(ds_root), batch, a.date)
        print("    → 可补 %d 行" % len(plans))
        total.extend(plans)

    print("[汇总] 可补 %d 行（涉及 %d 个代码；成功批 %d 批）"
          % (len(total), len({p[1] for p in total}), _batches_ok))
    if not a.apply:
        for date, code, patch in total[:5]:
            print("   %s %s <- %s" % (date, code, patch))
        print("（dry-run；加 --apply 才会写库）")
        return 0
    n = apply_updates(total)
    print("[完成] 已更新 %d 行（source 不变，只补 NULL 档位）" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())