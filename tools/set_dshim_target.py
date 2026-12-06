# -*- coding: utf-8 -*-
r"""tools/set_dshim_target.py — 切换 DSH-IM 主动投递的 botId/targetId 并发测试

■ 用途
  微信 bot（wx_…）token 会过期；钉钉 bot（dt_…）是常驻连接，更稳。
  在 DSH「设置 → IM机器人 → 齿轮 → 新建目标 → 复制调用参数」拿到 {botId, targetId} 后：
    python -X utf8 tools/set_dshim_target.py --bot dt_xxx --target tgt_xxx
  本脚本会：
    1) 写 config/params.yaml → data.em_tdx_push.dshim.{botId,targetId}
    2) 发一条测试消息（走 DSH-IM 投递 API）
    3) 成功后把 channels 设为 ["dshim","console"]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


def _patch_params(bot: str, target: str) -> Path:
    p = BASE / "config" / "params.yaml"
    lines = p.read_text(encoding="utf-8").splitlines()
    out = []
    for l in lines:
        s = l.strip()
        if s.startswith("botId:"):
            ind = l[: len(l) - len(l.lstrip())]
            out.append(f'{ind}botId: "{bot}"')
            continue
        if s.startswith("targetId:"):
            ind = l[: len(l) - len(l.lstrip())]
            out.append(f'{ind}targetId: "{target}"')
            continue
        out.append(l)
    txt = "\n".join(out) + "\n"
    p.write_text(txt, encoding="utf-8")
    return p


def _deliver(bot: str, target: str) -> str:
    body = json.dumps({"botId": bot, "targetId": target,
                       "text": "【DSH 主动投递测试】如果你收到这条，说明 15:20 推送通道已切到钉钉。",
                       "format": "markdown"}).encode()
    req = urllib.request.Request("http://127.0.0.1:62929/api/dsh-im/delivery/messages",
                                 data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return f"OK {r.status} {r.read().decode('utf-8', 'replace')[:200]}"
    except Exception as e:  # noqa: BLE001
        extra = ""
        try:
            extra = " | " + e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        return f"{type(e).__name__} {getattr(e, 'code', '')}{extra}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="切换 DSH-IM 投递目标")
    ap.add_argument("--bot", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--no-test", action="store_true")
    a = ap.parse_args(argv)
    p = _patch_params(a.bot, a.target)
    print("✓ 已写入", p)
    if a.no_test:
        return 0
    r = _deliver(a.bot, a.target)
    print("测试投递:", r)
    return 0 if r.startswith("OK") else 1


if __name__ == "__main__":
    sys.exit(main())
