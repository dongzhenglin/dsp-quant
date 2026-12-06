# -*- coding: utf-8 -*-
"""data/update_tdx_postclose_northbound.py — 只跑「北向个股持仓」这一项的盘后写入器（★2026-12-03 R733）

## 为什么需要这个包装器

`data/update_tdx_postclose.py` 一个脚本服务**多个数据域**（daily / index / board / gpcw / northbound），
而「数据源软件」runner 的 `writers` 只能登记**脚本路径**、不能带参数（`Registry` 里 `writers: List[str]`，
`build_plan` 构造 `Step` 时不传 args）。于是 runner 调它时永远走默认 `--only daily`：
  · `northbound_stock` 域实际跑的是「全市场日线」，2 秒就因"无缺口"退出；
  · runner 既没看到映射资产 mtime 变化、也没看到可解析的行数 ⇒ 判「可疑 no-op」→ 转备用源 → 记 degraded。
  （2026-12-03 12:41 的现场：`northbound_stock` 与 `sector_board` 两块黄灯。）

本包装器把 `--only northbound` 固定下来，`dshquant_map.yaml` 的 writers 指到它即可；
对应的资产另在 `assets` 里登记精确路径 `data/cache/tdx_market.db`（`db::table（说明）` 那种写法
被 runner 当文档忽略，不能作为 mtime 判据）。同理见 `update_tdx_postclose_board.py`。

用法（runner 用；人工调试同）：
    python data/update_tdx_postclose_northbound.py [--json]
退出码：透传主脚本（0=ok / 1=有失败项）。
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def main() -> int:
    from data import update_tdx_postclose as _m          # noqa: PLC0415
    # 固定本域的 item；透传调用方额外参数（如 --json/--limit），但不允许再改 --only。
    extra = [a for a in sys.argv[1:] if not a.startswith("--only")]
    sys.argv = [sys.argv[0], "--only", "northbound"] + extra
    return int(_m.main())


if __name__ == "__main__":
    sys.exit(main())
