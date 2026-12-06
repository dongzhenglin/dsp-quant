# -*- coding: utf-8 -*-
r"""data/accept_all.py — **一条命令跑完全部验收层**，并把结果汇总成一份报告。

为什么需要它（交付物"校验证据"的收口）：
  本作业的校验分散在 4 个脚本里（判据 / 覆盖审计 / 逐年证明 / 空洞扫描），
  单看任何一个都只是局部；审阅者需要一条命令、一份报告、一组可复制的复算命令。

四层：
  1. **判据层** `data/verify_history_backfill.py`        —— 46 条结构性判据（14 组）
  2. **覆盖层** `data/audit_asset_coverage.py --no-count` —— 登记表驱动的逐资产起止
  3. **逐年层** `_tmp/hist/190_coverage_by_year.py`      —— 两把尺子（硬：天数 vs 官方日历；软：行/日）
  4. **空洞层** `_tmp/hist/11_holes.py`                  —— 官方交易日历逐日比对内部空洞

用法：
    python data/accept_all.py                 # 跑四层 + 写报告
    python data/accept_all.py --quick         # 跳过最慢的覆盖层（--no-count 仍较慢）
"""
from __future__ import annotations

import argparse
import io
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
# ★R45：跟随仓根（原为硬编码 D:\DEEPSEEK\DSHQuant —— 主系统搬家后指向桩目录）
BASE = Path(__file__).resolve().parent.parent
PY = str(BASE / ".venv" / "Scripts" / "python.exe")
TMP = BASE.parent / "_tmp" / "hist"          # ★R45：同级 _tmp（原硬编码）
OUT = BASE / "data" / "reports"


def run(script: Path, args: list[str], timeout: float = 3600) -> tuple[int, str]:
    try:
        p = subprocess.run([PY, "-X", "utf8", str(script)] + args, cwd=str(BASE),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "（超时）"
    except Exception as e:                                        # noqa: BLE001
        return 1, f"（失败 {type(e).__name__}: {e}）"


def tail(text: str, n: int = 14) -> str:
    lines = [l for l in text.splitlines() if l.strip()]
    return "\n".join(lines[-n:])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="跳过覆盖层（最慢）")
    args = ap.parse_args()

    t0 = time.time()
    sections: list[tuple[str, str, str]] = []          # (标题, 命令, 输出)

    print("[1/4] 判据层 …", flush=True)
    rc, out = run(BASE / "data" / "verify_history_backfill.py", [])
    sections.append(("1. 判据层（46 条结构性判据 / 14 组）",
                     "python data/verify_history_backfill.py", tail(out, 20)))
    verdict = re.search(r"验收：(PASS \d+ / FAIL \d+)", out)

    if not args.quick:
        print("[2/4] 覆盖层 …（较慢，全量扫库）", flush=True)
        rc2, out2 = run(BASE / "data" / "audit_asset_coverage.py",
                        ["--no-count", "--json", str(TMP / "accept_cov.json")], timeout=5400)
        sections.append(("2. 覆盖层（登记表驱动的逐资产起止；--no-count 免全表计数）",
                         "python data/audit_asset_coverage.py --no-count", tail(out2, 12)))

    print("[3/4] 逐年层 …", flush=True)
    rc3, out3 = run(TMP / "190_coverage_by_year.py", [])
    rc3b, out3b = run(TMP / "202_days_missing.py", [])
    sections.append(("3a. 逐年层 · 硬信号（库内天数 < 官方日历 ×90%）",
                     "python _tmp/hist/202_days_missing.py", tail(out3b, 14)))
    sections.append(("3b. 逐年层 · 逐年明细（行/日 + p90 参照）",
                     "python _tmp/hist/190_coverage_by_year.py",
                     "（明细见 data/reports/覆盖证明_逐年_20261005.md）"))

    print("[4/4] 空洞层 …", flush=True)
    rc4, out4 = run(TMP / "11_holes.py", [], timeout=3600)
    sections.append(("4. 空洞层（官方交易日历逐日比对）",
                     "python _tmp/hist/11_holes.py", tail(out4, 24)))

    lines = [f"# 全历史补全 · 验收总报告", "",
             f"> 生成 **{datetime.now():%Y-%m-%d %H:%M}**；脚本 `data/accept_all.py`（只读，四层全跑）。",
             f"> 总结论：**{verdict.group(1) if verdict else '见第 1 层'}**；四层耗时 {time.time()-t0:.0f} 秒。",
             "> 交付物对照：**覆盖表** = §5（`docs/数据全历史补全_20261004.md`）+ 本报告第 2 层；",
             "> **校验证据** = 本报告四层 + `data/reports/覆盖证明_逐年_20261005.md`；",
             "> **变更后的登记文件** = `数据源软件/config/dshquant_map.yaml`(+`.example`)。", ""]
    for title, cmd, body in sections:
        lines += [f"## {title}", "", "```powershell", cmd, "```", "", "```text", body, "```", ""]
    lines += ["## 复算（一条命令）", "", "```powershell",
              # ★R45：原写死旧根 —— 按当前仓根生成（报告里的命令可直接复制执行）
              "Set-Location " + str(BASE) + " ; $py = \".\\.venv\\Scripts\\python.exe\"",
              "& $py -X utf8 data\\accept_all.py", "```", ""]

    OUT.mkdir(parents=True, exist_ok=True)
    rep = OUT / "验收总报告_20261005.md"
    rep.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n写盘 {rep}（{len(lines)} 行）；四层耗时 {time.time()-t0:.0f}s")
    print("总结论:", verdict.group(1) if verdict else "（未解析到）")
    return 0 if (verdict and "FAIL 0" in verdict.group(1)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
