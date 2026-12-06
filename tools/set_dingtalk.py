# -*- coding: utf-8 -*-
r"""tools/set_dingtalk.py — 一键接入钉钉群机器人（永久通道）

■ 用法
  python -X utf8 tools/set_dingtalk.py --webhook "https://oapi.dingtalk.com/robot/send?access_token=xxx"
  python -X utf8 tools/set_dingtalk.py --webhook "..." --secret "SECxxxx"     # 安全设置=加签 时必填
  python -X utf8 tools/set_dingtalk.py --webhook "..." --no-test

■ 获取
  钉钉群 → 右上角「⋯」/群设置 → 智能群助手 → 添加机器人 → 自定义
  → 安全设置选「加签」（推荐）或「自定义关键词」（填 DSH）
  → 复制 Webhook 地址（加签则同时复制 SEC 开头的密钥）

■ 做的事
  1) 写 config/notify.yaml → channels.dingtalk.{webhook,secret,enabled:true}
  2) 发一条测试消息（除非 --no-test）
  3) 把 data.em_tdx_push.channels 切到 ["dingtalk", "console"]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


def _patch_notify_yaml(url: str, secret: str) -> Path:
    p = BASE / "config" / "notify.yaml"
    lines = p.read_text(encoding="utf-8").splitlines()
    out, in_dt = [], False
    got_enabled = got_webhook = got_secret = False
    for l in lines:
        s = l.strip()
        if s.startswith("dingtalk:"):
            in_dt = True
            out.append(l)
            continue
        if in_dt and s and not l.startswith(" ") and not s.startswith("#"):
            in_dt = False
        if in_dt:
            ind = l[: len(l) - len(l.lstrip())]
            if s.startswith("enabled:"):
                out.append(f"{ind}enabled: true")
                got_enabled = True
                continue
            if s.startswith("webhook:"):
                out.append(f'{ind}webhook: "{url}"   # tools/set_dingtalk.py 写入')
                got_webhook = True
                continue
            if s.startswith("secret:"):
                out.append(f'{ind}secret: "{secret}"')
                got_secret = True
                continue
        out.append(l)
    if not (got_enabled and got_webhook and got_secret):
        raise SystemExit("notify.yaml 的 channels.dingtalk 结构不完整（需要 enabled/webhook/secret 三行）")
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return p


def _patch_push_channels() -> bool:
    p = BASE / "config" / "params.yaml"
    txt = p.read_text(encoding="utf-8")
    for old in ('channels: ["dshim", "console"]', 'channels: ["wecom", "console"]'):
        if old in txt:
            p.write_text(txt.replace(old, 'channels: ["dingtalk", "console"]', 1), encoding="utf-8")
            return True
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="钉钉群机器人一键接入")
    ap.add_argument("--webhook", required=True)
    ap.add_argument("--secret", default="")
    ap.add_argument("--no-test", action="store_true")
    a = ap.parse_args(argv)
    url = a.webhook.strip()
    if "dingtalk" not in url.lower():
        print("⚠ URL 看起来不像钉钉 webhook，仍继续写入")
    p = _patch_notify_yaml(url, a.secret.strip())
    print("✓ 已写入", p)
    print("✓ em_tdx_push.channels → dingtalk,console" if _patch_push_channels() else "· channels 保持不变")
    if a.no_test:
        return 0
    r = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "monitor" / "notify.py"),
                        "--test", "--channel", "dingtalk", "--title", "DSH 钉钉接入测试",
                        "--content", "如果你看到这条消息，说明钉钉通道已打通。DSH 每日 15:20 将推送选股与归因。"],
                       cwd=str(BASE), capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout.strip()[-800:])
    if r.returncode != 0:
        print(r.stderr.strip()[-400:])
    return 0 if r.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
