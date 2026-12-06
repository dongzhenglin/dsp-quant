# -*- coding: utf-8 -*-
r"""scripts/check_data_ready.py — 新机器/换机后自检"这份仓库能不能直接跑起来"。

背景（审计 C4）：`data/` 下的数据库与产物**按设计不入库**（体积与凭据原因），
所以 clone 下来的仓库只有代码。新用户不知道"还缺什么、缺了会怎样"，
往往一跑就报空数据。本脚本把这件事说清楚：

  · 必需项缺失 → 明确告诉他去跑哪条命令/哪个任务；
  · 可选项缺失 → 说明只是某些能力不可用，不影响主链。

用法
  python -X utf8 scripts/check_data_ready.py
  python -X utf8 scripts/check_data_ready.py --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

# (分类, 路径, 说明, 补救)
REQUIRED = [
    ("配置", "config/params.yaml", "运行参数与数据源开关", "从 config/params.yaml.example 复制并填 key"),
    ("配置", "config/tasks.yaml", "任务清单", "仓库自带，缺失说明检出不全"),
]
DATA = [
    ("行情", "data/cache/bars.db", "日线/分钟线主库（体积可达数 GB）", "跑 LWQuant-EmTdxPipeline 或 datasource fetch daily_bar"),
    ("行情", "data/cache/monitor.db", "盘中监控与预警库", "跑盘中任务后自动生成"),
    ("股票池", "data/cache", "各类响应缓存", "首次运行自动创建，可忽略"),
    ("日历", "data/cache/tdxapi_trade_days.json", "未来交易日缓存（tdxapi 兜底用）", "运行一次 python -m data.tdxapi_source --preflight"),
]
OPTIONAL = [
    ("网关", r"D:\DEEPSEEK\_tdxapi\web\server.exe", "tdx-api 五档盘口网关（可选）",
     "git clone https://github.com/oficcejo/tdx-api 到 D:\\DEEPSEEK\\_tdxapi"),
    ("网关", r"D:\DEEPSEEK\_tdxapi\web\data\database\codes.db", "tdx-api 证券代码表（可选）", "随上游仓库提供"),
]


def _row(kind: str, rel: str, desc: str, fix: str) -> dict:
    p = Path(rel)
    if not p.is_absolute():
        p = BASE / rel
    exists = p.exists()
    size = 0
    if exists and p.is_file():
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
    return {"kind": kind, "path": rel, "desc": desc, "fix": fix,
            "exists": exists, "size": size}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="数据与运行环境自检")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    rows = [_row(*x) for x in REQUIRED + DATA + OPTIONAL]
    missing_req = [r for r in rows if r["kind"] == "配置" and not r["exists"]]
    missing_data = [r for r in rows if r["kind"] in ("行情", "股票池", "日历") and not r["exists"]]
    missing_opt = [r for r in rows if r["kind"] == "网关" and not r["exists"]]

    if a.json:
        print(json.dumps({"ok": not missing_req, "rows": rows,
                          "missing_required": len(missing_req),
                          "missing_data": len(missing_data),
                          "missing_optional": len(missing_opt)}, ensure_ascii=False, indent=1))
        return 0 if not missing_req else 1

    print("=" * 74)
    print("数据与运行环境自检")
    print("=" * 74)
    for r in rows:
        mark = "OK  " if r["exists"] else "缺失"
        size = f"{r['size']/1024/1024:.1f}MB" if r["size"] > 1024 * 1024 else (
            f"{r['size']/1024:.0f}KB" if r["size"] else "-")
        print(f"  [{mark}] {r['kind']:4s} {r['path']:46s} {size:>9s}  {r['desc']}")
        if not r["exists"]:
            print(f"          → 补救：{r['fix']}")
    print("-" * 74)
    print(f"必需配置缺失 {len(missing_req)}｜数据缺失 {len(missing_data)}｜可选网关缺失 {len(missing_opt)}")
    if missing_req:
        print("结论：**不能直接跑**，先补上面的必需配置。")
    elif missing_data:
        print("结论：代码可跑，但部分能力会返回空；按上面提示补一次数据即可。")
    else:
        print("结论：环境就绪。")
    print("提示：data/ 下的数据库按设计不入库（体积与凭据），换机器需要重新拉取。")
    return 0 if not missing_req else 1


if __name__ == "__main__":
    sys.exit(main())
