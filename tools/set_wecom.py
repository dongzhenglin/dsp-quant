# -*- coding: utf-8 -*-
r"""tools/set_wecom.py — 一键接入企业微信群机器人（永久通道，不依赖微信 context_token）

■ 用法
  python -X utf8 tools/set_wecom.py --webhook "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxxx"
  python -X utf8 tools/set_wecom.py --webhook "..." --no-test      # 只写配置不发测试

■ 做的事
  1) 写 config/notify.yaml → channels.wecom.webhook，并把 enabled 置 true（其余配置不动）
  2) 调 monitor/notify.py 发一条测试消息（除非 --no-test）
  3) 把 wecom 加进 data.em_tdx_push.channels（若尚未在）

■ 获取 webhook
  企业微信群 → 右上角「⋯」→ 群机器人 → 添加机器人 → 复制 Webhook 地址
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


def _patch_notify_yaml(url: str) -> Path:
    p = BASE / "config" / "notify.yaml"
    txt = p.read_text(encoding="utf-8")
    lines = txt.splitlines()
    out = []
    in_wecom = False
    wrote_webhook = wrote_enabled = False
    for l in lines:
        stripped = l.strip()
        if stripped.startswith("wecom:"):
            in_wecom = True
            out.append(l)
            continue
        if in_wecom and stripped and not l.startswith(" ") and not stripped.startswith("#"):
            in_wecom = False
        if in_wecom:
            if stripped.startswith("enabled:"):
                indent = l[: len(l) - len(l.lstrip())]
                out.append(f"{indent}enabled: true")
                wrote_enabled = True
                continue
            if stripped.startswith("webhook:"):
                indent = l[: len(l) - len(l.lstrip())]
                out.append(f'{indent}webhook: "{url}"   # tools/set_wecom.py 写入')
                wrote_webhook = True
                continue
        out.append(l)
    if not (wrote_enabled and wrote_webhook):
        raise SystemExit("notify.yaml 里没找到 channels.wecom.enabled/webhook，请检查文件结构")
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return p


def _patch_push_channels() -> bool:
    p = BASE / "config" / "params.yaml"
    txt = p.read_text(encoding="utf-8")
    if 'channels: ["dshim", "console"]' in txt:
        p.write_text(txt.replace('channels: ["dshim", "console"]',
                                 'channels: ["wecom", "console"]', 1), encoding="utf-8")
        return True
    if '"wecom"' in txt:
        return False
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="企业微信 webhook 一键接入")
    ap.add_argument("--webhook", required=True)
    ap.add_argument("--no-test", action="store_true")
    a = ap.parse_args(argv)
    url = a.webhook.strip()
    if "qyapi.weixin.qq.com" not in url and "webhook" not in url.lower():
        print("⚠ URL 看起来不像企业微信 webhook，仍继续写入")
    p = _patch_notify_yaml(url)
    print("✓ 已写入", p)
    changed = _patch_push_channels()
    print("✓ em_tdx_push.channels →", "wecom,console" if changed else "保持不变（已含 wecom 或结构不同）")
    if a.no_test:
        return 0
    r = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "monitor" / "notify.py"),
                        "--test", "--channel", "wecom", "--title", "DSHQuant 企业微信接入测试",
                        "--content", "如果你看到这条消息，说明企业微信通道已打通。"],
                       cwd=str(BASE), capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout.strip()[-800:])
    if r.returncode != 0:
        print(r.stderr.strip()[-400:])
    return 0 if r.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
