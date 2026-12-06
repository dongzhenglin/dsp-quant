# -*- coding: utf-8 -*-
"""data/fetch_macro_cache.py — 宏观择时数据缓存（社融/国债收益率）

供择时条件池使用：信贷脉冲（社融 12 月滚动）、股债利差（预留）。
数据源：AkShare 免费接口 → data/cache/macro.db（月度表）

★2026-09-14 补全 2000-01-01 起数据：
  · 国债收益率起点由 2018-01-01 提前到 **2002-01-01**（中债收益率曲线 2002 起，
    akshare bond_zh_us_rate 一次返回全历史；原实现写死 20180101 → 缺 16 年）
  · 列名改为**按名称匹配**（"中国国债收益率10年/2年"），避免上游列顺序变动导致取错列
  · 社融：东财 macro_china_shrzgm 仅覆盖 2015+（官方口径 2002 起，但无免费全历史源）
    → 保持现状并在数据覆盖审计里标注为「上游源边界」

★2026-10-01 社融近端补齐（东财滞后 → 加人行官方通道）：
  · 实测东财 macro_china_shrzgm 停在 2026-04，而人行「社会融资规模增量统计表」的 2021+ 版式
    可解析、能拿到最近月份（2026-01~08）→ 增加第 1b 步用 a-stock-data skill 的
    `pboc_social_financing()` 按年补齐近两年（同一官方口径、单位同为亿元，INSERT OR REPLACE 幂等）。
  · 2022 年及更早的官方版式无人行附件/该年无专题链接，**免费源确实拿不到**；
    已实测三条通道（人行专栏页、akshare shrzgm、akshare 新增信贷）确认边界，见 docs/数据说明.md。

用法：python data/fetch_macro_cache.py
      set DSHQUANT_MACRO_SINCE=20020101   # 国债收益率起点（默认 20020101）
"""
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
DB = CACHE_DIR / "macro.db"
BOND_SINCE = os.environ.get("DSHQUANT_MACRO_SINCE", "20020101")


def main():
    import akshare as ak
    con = sqlite3.connect(str(DB))
    con.execute("""CREATE TABLE IF NOT EXISTS social_finance (
        month TEXT PRIMARY KEY, sf_increment REAL)""")
    con.execute("""CREATE TABLE IF NOT EXISTS bond_yield (
        date TEXT PRIMARY KEY, y10 REAL, y2 REAL)""")
    con.commit()

    # ★2026-10-03 三态区分（否则 runner 只能判"可疑 no-op"→ 降级 → 数据页黄字）：
    #   ① 全通道异常      → 打印原因 + return 1（**真实的失败**，绝不用"已是最新"掩盖）
    #   ② 通道正常但 0 行 → 打印 `无新增`（runner 的 _NO_WORK_SIGNAL 命中 → explained no-op）
    #   ③ 有行落库        → return 0（正常）
    #   背景：本脚本三段各自 try/except 吞异常 + 末尾恒 return 0，导致"一行都没写进去"与
    #   "取数成功但没有新数据"在外部完全无法区分（实测 2026-10-01 21:46 那次：macro.db
    #   mtime 停在 2h09m 前、三段全抛文件写入异常，runner 仍只能记"可疑 no-op"）。
    fails = []
    ok_channels = 0
    wrote = 0

    # 1) 社融增量（月度）
    try:
        df = ak.macro_china_shrzgm()
        n = 0
        for r in df.itertuples():
            m = str(r[1]).strip()
            v = float(r[2]) if r[2] is not None and str(r[2]) != '-' else None
            if v:
                con.execute("INSERT OR REPLACE INTO social_finance VALUES (?,?)", (m, v))
                n += 1
        con.commit()
        ok_channels += 1
        wrote += n
        print(f"社融缓存: {n} 个月")
    except Exception as e:
        fails.append(f"社融(macro_china_shrzgm): {str(e)[:80]}")
        print(f"社融失败: {str(e)[:80]}")

    # 1b) 社融近端：东财接口会滞后数月，用人行官方通道（a-stock-data skill）补最近两年。
    #     口径相同（人民银行「社会融资规模增量统计表」，单位亿元），幂等写入。
    try:
        from data import astock_skill as sk
        added = 0
        for year in (datetime.now().year - 1, datetime.now().year):
            try:
                df = sk.pboc_social_financing(year)
            except Exception:
                continue                              # 该年无人行附件/未发布 → 跳过，不影响其它年
            if df is None or df.empty or "month" not in df.columns:
                continue
            total_col = next((c for c in df.columns
                              if str(c) in ("afre_total", "社会融资规模增量")), None)
            if total_col is None:
                continue
            for r in df.itertuples(index=False):
                m = str(getattr(r, "month", "")).strip().replace("-", "")
                if len(m) != 6 or not m.isdigit():
                    continue
                try:
                    v = float(getattr(r, total_col))
                except (TypeError, ValueError):
                    continue
                con.execute("INSERT OR REPLACE INTO social_finance VALUES (?,?)", (m, v))
                added += 1
        con.commit()
        ok_channels += 1
        wrote += added
        print(f"社融近端（人行通道）: 写入 {added} 个月")
    except Exception as e:
        fails.append(f"社融近端(pboc): {str(e)[:80]}")
        # ★旧文案是「东财源仍已写入」——那是**无条件假设**，东财段失败时它是假话（2026-10-03 修）
        print(f"社融近端通道不可用（其它通道结果见各自行）: {str(e)[:80]}")

    # 2) 国债收益率（日频，2002 起全历史；存全量月末后续可取）
    try:
        df = ak.bond_zh_us_rate(start_date=BOND_SINCE)
        cols = list(df.columns)
        _c10 = next((c for c in cols if "中国国债收益率10年" in str(c)), None)
        _c2 = next((c for c in cols if "中国国债收益率2年" in str(c)), None)
        n = 0
        for r in df.itertuples():
            d = str(r[1]).strip()
            if not d or d == 'nan':
                continue
            def _val(name, pos):
                try:
                    v = getattr(r, name) if name else r[pos]
                except Exception:
                    return None
                s = str(v)
                if s in ('nan', '-', 'None', 'NaT', ''):
                    return None
                try:
                    return float(s)
                except Exception:
                    return None
            y10 = _val(_c10, 4)
            y2 = _val(_c2, 3)
            if y10 is not None:
                con.execute("INSERT OR REPLACE INTO bond_yield VALUES (?,?,?)", (d, y10, y2))
                n += 1
        con.commit()
        ok_channels += 1
        wrote += n
        print(f"国债收益率缓存: {n} 个交易日（自 {BOND_SINCE}）")
    except Exception as e:
        fails.append(f"国债收益率(bond_zh_us_rate): {str(e)[:80]}")
        print(f"国债收益率失败: {str(e)[:80]}")

    con.close()
    if ok_channels == 0:
        print("宏观缓存: 三个通道全部失败 -> " + " ; ".join(fails))
        return 1
    if wrote == 0:
        # 唯一会命中 runner `_NO_WORK_SIGNAL` 的字面串（`无新增` / `已是最新`）
        print("宏观缓存: 无新增（已是最新）")
    else:
        # ★机器可读行数标记（2026-10-03）：供 runner 的 _ROW_COUNT 精确取数
        #   （不要依赖上面「写入 N 个月」这类带时间单位的句子——那会被单位否定环视排除）
        print("宏观缓存: rows=%d" % wrote)
    return 0


if __name__ == "__main__":
    sys.exit(main())
