# -*- coding: utf-8 -*-
r"""data/net_ipv4.py — 进程级「只走 IPv4」DNS 解析（★2026-12-01 R732）

为什么需要
----------
`push2/push2his.eastmoney.com` 等东财域名有 AAAA 记录，Windows/Python 的 `requests`/`urllib`
默认优先 IPv6，而本机到东财 IPv6 边缘是**黑洞**（服务端直接断连）：表现为
`RemoteDisconnected` / `curl: (56) server closed abruptly`，长期被误判成「东财 IP 级风控」。
实测：强制 IPv4 后 kline 0.15~0.3s/只、ulist 500 只 0.08s、datacenter 0.2~0.3s/页全部正常。

所以本模块把「DNS 只解析 A 记录」做成**进程级、可开关**的一件事：
  · 默认**开启**（`DSQ_FORCE_IPV4` 未设 = 开；设 `0/false/off` 关闭）；
  · `data/__init__.py` 在包导入时自动安装 ⇒ 所有 `from data…` 的抓取脚本/任务/Deck 进程自动生效；
  · 对**显式请求 AF_INET6** 的调用方不拦（原样交给系统，避免破坏纯 IPv6 场景）；
  · 幂等、可 `restore()` 还原，便于测试与排障。

边界
----
1. 这是**进程级** patch（改 `socket.getaddrinfo`），会影响同进程**所有**网络请求，不只东财。
   代价：纯 IPv6-only 主机不可达（本机/国内数据源均非此类）；需要时用 `DSQ_FORCE_IPV4=0` 关掉。
2. `curl_cffi`/libcurl 自带解析器，不受本 patch 影响（本仓东财链路不用它）。
3. 只改解析，不改 TLS/HTTP；东财的 JSONP、限速等仍由 `data/eastmoney_source.py` 负责。

用法
----
    from data.net_ipv4 import install, restore, ensure_ipv4, is_installed
    ensure_ipv4()          # 按环境变量决定是否安装
    install(); restore()   # 强制装/卸（测试用）
"""
from __future__ import annotations

import os
import socket
from typing import Any

ENV = "DSQ_FORCE_IPV4"
_RAW = socket.getaddrinfo
_STATE = {"installed": False}

_OFF = {"0", "false", "off", "no", "n"}


def env_enabled(default: bool = True) -> bool:
    """`DSQ_FORCE_IPV4` 未设 → default；显式 0/false/off/no → False。"""
    v = os.environ.get(ENV)
    if v is None or str(v).strip() == "":
        return bool(default)
    return str(v).strip().lower() not in _OFF


def raw_getaddrinfo(host: Any, port: Any, family: int = 0, type: int = 0,
                    proto: int = 0, flags: int = 0):
    """系统原始解析（不受本 patch 影响；给需要显式 IPv4 的连接类用）。"""
    return _RAW(host, port, family, type, proto, flags)


def _patched(host, port, family=0, type=0, proto=0, flags=0):
    # 调用方明确要 IPv6 → 不拦（纯 IPv6 场景保持可用）
    if family == socket.AF_INET6:
        return _RAW(host, port, family, type, proto, flags)
    return _RAW(host, port, socket.AF_INET, type, proto, flags)


_patched._dsq_ipv4 = True          # type: ignore[attr-defined]


def is_installed() -> bool:
    return bool(_STATE["installed"]) or bool(getattr(socket.getaddrinfo, "_dsq_ipv4", False))


def install() -> bool:
    """安装只走 IPv4 的解析（幂等）。返回是否已生效。"""
    if is_installed():
        _STATE["installed"] = True
        return True
    socket.getaddrinfo = _patched          # type: ignore[assignment]
    _STATE["installed"] = True
    return True


def restore() -> None:
    """还原系统解析（测试/排障用）。"""
    socket.getaddrinfo = _RAW              # type: ignore[assignment]
    _STATE["installed"] = False


def ensure_ipv4() -> bool:
    """按 `DSQ_FORCE_IPV4` 决定是否安装；返回当前是否生效。"""
    if env_enabled():
        return install()
    return is_installed()


def install_from_env() -> bool:
    return ensure_ipv4()


def explain() -> dict:
    """一行式状态（日志/守卫用）。"""
    return {"installed": is_installed(), "env": os.environ.get(ENV),
            "enabled": env_enabled(), "patched": bool(getattr(socket.getaddrinfo, "_dsq_ipv4", False))}


if __name__ == "__main__":
    print(explain())
