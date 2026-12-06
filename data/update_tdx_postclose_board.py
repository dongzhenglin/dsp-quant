# -*- coding: utf-8 -*-
"""data/update_tdx_postclose_board.py — 只跑「板块行情」这一项的盘后写入器（★2026-12-03 R733）

## 为什么需要它

与 `update_tdx_postclose_northbound.py` 同因同治：`data/update_tdx_postclose.py` 是多域脚本，
「数据源软件」runner 的 `writers` 不能带参数 ⇒ 调它永远走默认 `--only daily`，`sector_board` 域
于是"跑了日线、没跑板块"，被判可疑 no-op → 转备用源 → 记 degraded。

本包装器固定 `--only board`（写 `tdx_market.db::board_daily`，427 个板块 × 最近已收盘交易日）。

用法（runner 用；人工调试同）：
    python data/update_tdx_postclose_board.py [--json]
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
    extra = [a for a in sys.argv[1:] if not a.startswith("--only")]
    sys.argv = [sys.argv[0], "--only", "board"] + extra
    return int(_m.main())


if __name__ == "__main__":
    sys.exit(main())
