# -*- coding: utf-8 -*-
r"""tools/find_dt_targets.py — 查找 DSH 里钉钉 bot 的可用投递目标并逐一测试

■ 背景
  DSH-IM 投递需要 botId + targetId。钉钉 bot（dt_xxx）在**用户第一次在钉钉里给 bot 发消息
  或把 bot 拉进群 @ 一次**之后，DSH 才会登记 targetId；在此之前投递返回 unknown-target。

■ 用法
  python -X utf8 tools/find_dt_targets.py
  python -X utf8 tools/find_dt_targets.py --bot dt_30e3ca0a5ddd94b89e07d464
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import List

BASE = Path(__file__).resolve().parent.parent
DSH = Path.home() / ".dsh"
HOST = "http://127.0.0.1:62929"


def candidate_targets(bot: str) -> List[str]:
    """从 DSH 状态文件里找可能的 targetId。"""
    found: List[str] = []
    pats = [re.compile(r"tgt_[0-9a-f]{8,}"), re.compile(r"targetId\"\s*:\s*\"([^\"]+)\"")]
    for p in (DSH / "integrations" / "dsh-dingtalk").rglob("*.json"):
        try:
            t = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for m in pats[0].finditer(t):
            found.append(m.group(0))
        for m in pats[1].finditer(t):
            found.append(m.group(1))
    # bot 自身的会话/群 id（钉钉 stream 模式 commonConversationId 之类）
    for p in (DSH / "integrations" / "dsh-dingtalk" / "bots" / bot).rglob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for k in ("sessions", "pendingSenders"):
            v = d.get(k) or {}
            if isinstance(v, dict):
                found.extend(str(x) for x in v.keys())
    return list(dict.fromkeys(found))


def test(bot: str, target: str) -> str:
    body = json.dumps({"botId": bot, "targetId": target,
                       "text": "【DSH 测试】钉钉通道连通性", "format": "markdown"}).encode()
    req = urllib.request.Request(HOST + "/api/dsh-im/delivery/messages", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return f"OK {r.status} {r.read().decode('utf-8', 'replace')[:200]}"
    except Exception as e:  # noqa: BLE001
        extra = ""
        try:
            extra = " | " + e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        return f"{type(e).__name__} {getattr(e, 'code', '')}{extra}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="查找并测试钉钉投递目标")
    ap.add_argument("--bot", default="dt_30e3ca0a5ddd94b89e07d464")
    a = ap.parse_args(argv)
    tgt = candidate_targets(a.bot)
    print("候选 target:", tgt or "（空）")
    state = DSH / "integrations" / "dsh-dingtalk" / "bots" / a.bot / "state.json"
    if state.exists():
        print("state.json:", state.read_text(encoding="utf-8", errors="replace")[:400])
    if not tgt:
        print("\n→ 还没有目标：请先在钉钉里给这个 bot 发一条消息（或把它拉群 @ 一次），再跑本脚本。")
        return 2
    for t in tgt:
        print(t, "->", test(a.bot, t))
    return 0


if __name__ == "__main__":
    sys.exit(main())
