# -*- coding: utf-8 -*-
"""monitor/notify.py — 统一推送通道（★2026-10-03 新增）

移植来源：go-stock `backend/data/dingding_api.go` / `feishu_api.go` / `app_monitor_plan.go`
的 `sendPlanNotification`（多通道分发）。
差异：go-stock 把 webhook 存在软件设置表里、只有钉钉/飞书两条通道、失败只写日志；
本模块改为**配置文件驱动 + 通道可插拔 + 每次推送留账本**，且**缺失配置不崩溃**（DSHQuant 铁律 3）。

设计要点（每条都对应一个真实的失败模式）：
  1. **配置缺失 = 不发送，而不是抛异常**。没有 `config/notify.yaml` 时只有 console 通道可用，
     调用方（盘中监控/计划预警）不会因为"没配 webhook"而整轮中断。
  2. **密钥不出现在日志**。webhook URL 里带 access_token，日志/账本一律走 `mask_url()`。
  3. **账本不可变**：每次推送（含失败、含 dry-run）追加一行到 `logs/notify/notify_<YYYYMMDD>.jsonl`。
     「有没有真的发出去」是可核查的事实，不能只靠调用方自觉。
  4. **失败要能被上层看见**：`push()` 返回结构化结果（含每个通道的 ok/code/msg），
     调用方据此决定「要不要重试/要不要降级到 console」，而不是无脑吞掉。
  5. **at_all 默认关闭**。go-stock 的 `At{IsAtAll:true}` 会在群里 @所有人；
     盘中预警频率高，默认 @所有人 = 骚扰。要 @ 必须显式配置。

用法：
    from monitor.notify import push
    r = push("止损预警", "## 600519 触发止损\\n当前价 1500.00 ≤ 止损 1520.00")
    # r = {"ok": True, "sent": ["console"], "skipped": [...], "results": [...]}

    # 指定通道 + 试运行（只打印 payload，不发网络请求）
    push("测试", "正文", channels=["dingtalk"], dry_run=True)

自检（不依赖任何外部配置）：
    python -m monitor.notify --list                 # 看通道与开关状态
    python -m monitor.notify --test                 # 控制台通道发一条（一定成功）
    python -m monitor.notify --test --channel dingtalk   # 只发钉钉（未配置则明确报"未启用"）
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

# ★本机控制台默认 GBK：直接 print 中文/emoji 可能 UnicodeEncodeError（惯例同 execution/stop_daemon.py:40-46）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE = Path(__file__).resolve().parent.parent          # monitor/ → DSHQuant
CONFIG_PATH = BASE / "config" / "notify.yaml"
LOG_DIR = BASE / "logs" / "notify"

#: 支持的通道
CHANNELS = ("console", "dingtalk", "feishu", "wecom", "webhook")

#: 内置缺省（与 config/notify.yaml.example 同构；配置缺失时用它兜底）
DEFAULTS = {
    "version": 1,
    "enabled": True,
    "default_channels": ["console"],
    "retry": {"attempts": 2, "timeout": 8},
    "channels": {
        "console": {"enabled": True},
        "dingtalk": {"enabled": False, "webhook": "", "secret": "", "at_all": False, "at_mobiles": []},
        "feishu": {"enabled": False, "webhook": "", "secret": "", "msg_type": "text"},
        "wecom": {"enabled": False, "webhook": ""},
        "webhook": {"enabled": False, "url": "", "method": "POST", "headers": {},
                    "template": '{"title": "{title}", "content": "{content}"}'},
    },
}

_CFG_CACHE = {"path": None, "mtime": None, "cfg": None}


# ──────────────────────────────────────────────────────────────
# 配置
# ──────────────────────────────────────────────────────────────
def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path = None, reload: bool = False) -> dict:
    """读配置；文件不存在/解析失败 → 返回内置缺省（不抛异常）。

    ★缓存按 mtime 失效：盘中改 webhook 不必重启守护进程。
    """
    p = Path(path) if path else CONFIG_PATH
    try:
        mt = p.stat().st_mtime
    except OSError:
        mt = None
    if (not reload and _CFG_CACHE["cfg"] is not None
            and _CFG_CACHE["path"] == str(p) and _CFG_CACHE["mtime"] == mt):
        return _CFG_CACHE["cfg"]
    cfg = json.loads(json.dumps(DEFAULTS))               # deepcopy
    src = "defaults"
    if mt is not None:
        try:
            import yaml
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                cfg = _deep_merge(cfg, raw)
                src = str(p)
        except Exception as e:                            # 坏 YAML 也不能让推送整体不可用
            cfg["_load_error"] = f"{type(e).__name__}: {e}"
    cfg["_source"] = src
    cfg["_path"] = str(p)
    _CFG_CACHE.update({"path": str(p), "mtime": mt, "cfg": cfg})
    return cfg


# ──────────────────────────────────────────────────────────────
# 脱敏与账本
# ──────────────────────────────────────────────────────────────
def mask_url(url: str) -> str:
    """webhook URL 脱敏：保留域名与参数名，值只留前 4 位。日志/账本禁止出现完整 token。"""
    u = str(url or "")
    if not u:
        return ""
    head, _, query = u.partition("?")
    if not query:
        return head
    parts = []
    for kv in query.split("&"):
        k, sep, v = kv.partition("=")
        if sep and v:
            parts.append(f"{k}={v[:4]}…")
        else:
            parts.append(kv)
    return head + "?" + "&".join(parts)


def _ledger(record: dict) -> Path:
    """追加推送账本（按日一个 jsonl；失败不影响推送本身）。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        p = LOG_DIR / f"notify_{datetime.now():%Y%m%d}.jsonl"
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return p
    except Exception:
        return LOG_DIR / "notify_UNWRITTEN.jsonl"


# ──────────────────────────────────────────────────────────────
# 各通道发送
# ──────────────────────────────────────────────────────────────
def _post(url: str, body: dict, timeout: int, headers: dict = None) -> tuple:
    """统一 POST。返回 (ok, code, text)。不抛异常——发送失败也是一种结果。"""
    import urllib.request
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    hd = {"Content-Type": "application/json; charset=utf-8"}
    hd.update(headers or {})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 企业代理会劫持
    req = urllib.request.Request(url, data=data, headers=hd, method="POST")
    try:
        with op.open(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8", "replace")
            return (200 <= r.status < 300), r.status, txt[:400]
    except Exception as e:
        return False, 0, f"{type(e).__name__}: {str(e)[:200]}"


def _dingtalk_sign(secret: str) -> dict:
    """钉钉加签：timestamp + HMAC-SHA256(secret, f"{ts}\\n{secret}") → base64 放 url 参数。"""
    import base64
    import hashlib
    import hmac
    import urllib.parse
    ts = str(round(time.time() * 1000))
    sig = base64.b64encode(hmac.new(secret.encode(), f"{ts}\n{secret}".encode(),
                                    hashlib.sha256).digest()).decode()
    return {"timestamp": ts, "sign": urllib.parse.quote_plus(sig)}


def _feishu_sign(secret: str) -> dict:
    """飞书加签：timestamp(秒) + 空字符串为 key 的 HMAC-SHA256(sha256(timestamp+secret)) → base64。"""
    import base64
    import hashlib
    import hmac
    ts = str(int(time.time()))
    key = f"{ts}\n{secret}".encode()
    sig = base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode()
    return {"timestamp": ts, "sign": sig}


def _send_console(cfg: dict, title: str, content: str, timeout: int) -> tuple:
    print(f"[notify] {title}\n{content}")
    return True, 0, "printed"


def _send_dingtalk(cfg: dict, title: str, content: str, timeout: int) -> tuple:
    url = str(cfg.get("webhook") or "").strip()
    if not url:
        return False, 0, "未配置 webhook"
    secret = str(cfg.get("secret") or "").strip()
    if secret:
        q = _dingtalk_sign(secret)
        url = url + ("&" if "?" in url else "?") + f"timestamp={q['timestamp']}&sign={q['sign']}"
    body = {"msgtype": "markdown",
            "markdown": {"title": title, "text": f"### {title}\n\n{content}"},
            "at": {"isAtAll": bool(cfg.get("at_all")),
                   "atMobiles": list(cfg.get("at_mobiles") or [])}}
    ok, code, txt = _post(url, body, timeout)
    if ok and '"errcode":0' not in txt.replace(" ", ""):
        return False, code, txt          # HTTP 200 但业务失败（钉钉风格）
    return ok, code, txt


def _send_feishu(cfg: dict, title: str, content: str, timeout: int) -> tuple:
    url = str(cfg.get("webhook") or "").strip()
    if not url:
        return False, 0, "未配置 webhook"
    body = {"msg_type": "text", "content": {"text": f"{title}\n{content}"}}
    secret = str(cfg.get("secret") or "").strip()
    if secret:
        body.update(_feishu_sign(secret))
    ok, code, txt = _post(url, body, timeout)
    if ok and '"code"' in txt and '"code":0' not in txt.replace(" ", ""):
        return False, code, txt
    return ok, code, txt


def _send_wecom(cfg: dict, title: str, content: str, timeout: int) -> tuple:
    url = str(cfg.get("webhook") or "").strip()
    if not url:
        return False, 0, "未配置 webhook"
    body = {"msgtype": "markdown", "markdown": {"content": f"**{title}**\n{content}"}}
    ok, code, txt = _post(url, body, timeout)
    if ok and '"errcode":0' not in txt.replace(" ", ""):
        return False, code, txt
    return ok, code, txt


def _send_webhook(cfg: dict, title: str, content: str, timeout: int) -> tuple:
    url = str(cfg.get("url") or "").strip()
    if not url:
        return False, 0, "未配置 url"
    tpl = str(cfg.get("template") or DEFAULTS["channels"]["webhook"]["template"])
    try:
        payload = tpl.replace("{title}", title).replace("{content}", content)
        if isinstance(cfg.get("body"), dict):            # 也支持直接给结构化 body
            payload = json.dumps(cfg["body"], ensure_ascii=False)
        body = json.loads(payload)
    except Exception as e:
        return False, 0, f"template 解析失败: {type(e).__name__}: {e}"
    return _post(url, body, timeout, headers=dict(cfg.get("headers") or {}))


_SENDERS = {"console": _send_console, "dingtalk": _send_dingtalk,
            "feishu": _send_feishu, "wecom": _send_wecom, "webhook": _send_webhook}


# ──────────────────────────────────────────────────────────────
# 对外主入口
# ──────────────────────────────────────────────────────────────
def channel_status(cfg: dict = None) -> list:
    """通道状态（给 /api/monitor/notify 与自检用）：是否启用、是否已配置。"""
    cfg = cfg or load_config()
    out = []
    for name in CHANNELS:
        c = (cfg.get("channels") or {}).get(name) or {}
        enabled = bool(c.get("enabled"))
        if name == "console":
            configured = True
        elif name == "webhook":
            configured = bool(str(c.get("url") or "").strip())
        else:
            configured = bool(str(c.get("webhook") or "").strip())
        out.append({"channel": name, "enabled": enabled, "configured": configured,
                    "effective": enabled and configured,
                    "target": mask_url(c.get("webhook") or c.get("url") or "")})
    return out


def push(title: str, content: str, channels: list = None, dry_run: bool = False,
         config: dict = None, tag: str = "") -> dict:
    """推送到一个或多个通道。

    参数：
      title/content : 标题与正文（正文用 markdown，钉钉/企微原生支持）
      channels      : 目标通道；None → 配置的 default_channels
      dry_run       : True → 只打印 payload 结构，不发网络请求（也不记账为已发送）
    返回：
      {"ok": bool, "sent": [...], "failed": [...], "skipped": [...], "results": [...], "ledger": path}
      ok = **至少一个通道成功**（console 也算成功）。全部未配置/全部失败 → False，
      调用方据此决定是否降级（例如降级到 console + 写 findings）。
    """
    cfg = config or load_config()
    retry = cfg.get("retry") or {}
    attempts = max(1, int(retry.get("attempts") or 2))
    timeout = max(1, int(retry.get("timeout") or 8))
    if not cfg.get("enabled", True):
        return {"ok": False, "sent": [], "failed": [], "skipped": ["all:notify_disabled"],
                "results": [], "error": "notify 已禁用（config/notify.yaml enabled:false）"}

    want = list(channels) if channels else list(cfg.get("default_channels") or ["console"])
    results, sent, failed, skipped = [], [], [], []
    for name in want:
        if name not in CHANNELS:
            skipped.append(f"{name}:unknown_channel")
            continue
        c = (cfg.get("channels") or {}).get(name) or {}
        if not c.get("enabled"):
            skipped.append(f"{name}:disabled")
            continue
        if name != "console" and not (c.get("webhook") or c.get("url")):
            skipped.append(f"{name}:unconfigured")
            continue
        if dry_run:
            results.append({"channel": name, "ok": True, "code": 0, "msg": "dry-run",
                            "target": mask_url(c.get("webhook") or c.get("url") or "")})
            sent.append(name)
            continue
        ok = False
        code, msg = 0, ""
        for i in range(attempts):
            try:
                ok, code, msg = _SENDERS[name](c, title, content, timeout)
            except Exception as e:                       # sender 内部异常也不能炸掉整轮
                ok, code, msg = False, 0, f"{type(e).__name__}: {str(e)[:200]}"
            if ok:
                break
            if i + 1 < attempts:
                time.sleep(0.8 * (i + 1))
        results.append({"channel": name, "ok": bool(ok), "code": code, "msg": str(msg)[:300],
                        "target": mask_url(c.get("webhook") or c.get("url") or "")})
        (sent if ok else failed).append(name)

    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "tag": tag,
           "title": title, "content": content[:2000], "dry_run": bool(dry_run),
           "sent": sent, "failed": failed, "skipped": skipped,
           "results": results}
    ledger = _ledger(rec)
    return {"ok": bool(sent), "sent": sent, "failed": failed, "skipped": skipped,
            "results": results, "ledger": str(ledger), "dry_run": bool(dry_run)}


# ──────────────────────────────────────────────────────────────
# CLI 自检
# ──────────────────────────────────────────────────────────────
def _hide_console() -> None:
    """计划任务/守护里跑时隐藏黑框（惯例同 factors/opportunities/breakout_monitor.py:15-21）。"""
    try:
        import ctypes
        h = ctypes.windll.kernel32.GetConsoleWindow()
        if h:
            ctypes.windll.user32.ShowWindow(h, 0)
    except Exception:
        pass


def main(argv: list = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="推送通道自检 / 发送")
    ap.add_argument("--list", action="store_true", help="列出通道与启用/配置状态")
    ap.add_argument("--test", action="store_true", help="发送一条测试消息")
    ap.add_argument("--channel", action="append", help="只发指定通道（可重复）")
    ap.add_argument("--title", default="DSHQuant 推送自检")
    ap.add_argument("--content", default="这是一条来自 DSHQuant monitor/notify.py 的自检消息。")
    ap.add_argument("--config", help="配置文件路径（默认 config/notify.yaml）")
    ap.add_argument("--hide-console", action="store_true", help="隐藏控制台窗口（计划任务用）")
    a = ap.parse_args(argv)
    if a.hide_console:
        _hide_console()

    cfg = load_config(a.config, reload=True)
    print(f"配置来源: {cfg.get('_source')}  ({cfg.get('_path')})")
    if cfg.get("_load_error"):
        print(f"  ⚠ 配置解析失败，已回退内置缺省: {cfg['_load_error']}")
    if a.list or not a.test:
        print(f"{'通道':<10}{'启用':<6}{'已配置':<8}{'生效':<6}目标")
        for s in channel_status(cfg):
            print(f"{s['channel']:<10}{'是' if s['enabled'] else '否':<6}"
                  f"{'是' if s['configured'] else '否':<8}{'是' if s['effective'] else '否':<6}{s['target']}")
        if not a.test:
            print("\n提示：--test 发测试；--test --channel dingtalk 只发钉钉。")
            return 0

    # --test：dry-run 一次（看结构），再真发一次
    dr = push(a.title, a.content, channels=a.channel, dry_run=True, config=cfg, tag="selftest-dryrun")
    print(f"\n[dry-run] 将发送到: {dr['sent']}  跳过: {dr['skipped']}")
    r = push(a.title, a.content, channels=a.channel, config=cfg, tag="selftest")
    print(f"[实发] ok={r['ok']} 成功={r['sent']} 失败={r['failed']} 跳过={r['skipped']}")
    for x in r["results"]:
        print(f"   - {x['channel']:<10} ok={x['ok']} code={x['code']} {x['msg'][:120]}")
    print(f"账本: {r['ledger']}")
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
