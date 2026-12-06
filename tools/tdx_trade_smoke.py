# -*- coding: utf-8 -*-
r"""tools/tdx_trade_smoke.py — 通达信交易链路冒烟（零成交试单）

为什么要有这个脚本
------------------
`data/tdx_bridge.py trade-*` 已内置逐笔确认（prepare 出 ticket → 人工确认 → commit），
但在真实账户上第一次验证时，人往往记不住"先查账户、再挂不成交的单、查委托、撤单"的顺序。
本脚本把这条链路固化成 5 个子命令，并强制"低价挂单 + 立即撤"的零成交模式：

  1) check                    查账户资金 / 持仓 / 当前委托（只读，确认券商已登录）
  2) prepare                  挂一张远离市价的限价单（默认买 100 股、参考价 = 现价 × 0.8），拿 ticket，**不下单**
  3) commit --ticket <T>      人工确认后提交（真正调用 order_stock）
  4) orders                   查委托，拿到 order id
  5) cancel --order-id <ID>   撤单（若已成交会失败，脚本会把委托状态打出来）

用法
  .venv\Scripts\python.exe -X utf8 tools\tdx_trade_smoke.py check
  .venv\Scripts\python.exe -X utf8 tools\tdx_trade_smoke.py prepare --code 600300 --volume 100
  .venv\Scripts\python.exe -X utf8 tools\tdx_trade_smoke.py commit --ticket ABC123
  .venv\Scripts\python.exe -X utf8 tools\tdx_trade_smoke.py orders
  .venv\Scripts\python.exe -X utf8 tools\tdx_trade_smoke.py cancel --order-id 123456

安全
  · 默认 `--price` 省略时用「现价 × --discount（默认 0.8）」挂单，远离成交价；
  · prepare 只写票据不报单；commit 需要显式 --ticket，且票据 180 秒一次性；
  · 交易开关默认关（config/params.yaml → data.tdx_bridge.trade.enabled），脚本会如实报错。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import tdx_bridge as B  # noqa: E402


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


def cmd_check(_args) -> int:
    out = {"asset": B.tq_account("asset"), "positions": B.tq_account("positions"),
            "orders": B.tq_account("orders")}
    _print(out)
    ok = bool(out["asset"].get("ok"))
    print("\n结论：" + ("券商已登录，可以进入 prepare" if ok else "未登录券商 —— 先在通达信金融终端里登录交易"))
    return 0 if ok else 2


def cmd_prepare(args) -> int:
    price = float(args.price or 0)
    ref = 0.0
    if price <= 0:
        ref = B._last_price(B.norm_code(args.code))  # noqa: SLF001
        if ref <= 0:
            print("取不到现价，请显式 --price")
            return 2
        price = round(ref * float(args.discount), 2)
        print(f"零成交模式：现价 {ref} × {args.discount} = 限价 {price}")
    try:
        out = B.trade_prepare(args.code, args.side, int(args.volume), price, "limit", ref or price)
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] {e}")
        return 2
    _print(out)
    print(f"\n下一步（人工确认后）：\n  .venv\\Scripts\\python.exe -X utf8 tools\\tdx_trade_smoke.py commit --ticket {out['ticket']}")
    return 0


def cmd_commit(args) -> int:
    if not args.ticket:
        print("需要 --ticket（来自 prepare）")
        return 2
    try:
        out = B.trade_commit(args.ticket)
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] {e}")
        return 2
    _print(out)
    return 0 if out.get("ok") else 2


def cmd_orders(_args) -> int:
    out = B.tq_account("orders")
    _print(out)
    return 0 if out.get("ok") else 2


def cmd_cancel(args) -> int:
    try:
        out = B.trade_cancel(args.order_id)
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] {e}")
        return 2
    _print(out)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="通达信交易链路冒烟（零成交试单）")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    pr = sub.add_parser("prepare")
    pr.add_argument("--code", required=True)
    pr.add_argument("--side", default="buy", choices=["buy", "sell"])
    pr.add_argument("--volume", type=int, default=100)
    pr.add_argument("--price", type=float, default=0.0, help="省略则用现价×discount")
    pr.add_argument("--discount", type=float, default=0.8, help="零成交模式的折价系数")
    pr.set_defaults(fn=cmd_prepare)
    cm = sub.add_parser("commit")
    cm.add_argument("--ticket", required=True)
    cm.set_defaults(fn=cmd_commit)
    sub.add_parser("orders").set_defaults(fn=cmd_orders)
    cc = sub.add_parser("cancel")
    cc.add_argument("--order-id", required=True)
    cc.set_defaults(fn=cmd_cancel)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
