# -*- coding: utf-8 -*-
"""data 包入口。

★2026-12-01 R732：包导入即按 `DSQ_FORCE_IPV4`（默认开）安装「只走 IPv4」的 DNS 解析。
原因：东财 push2/push2his 的 IPv6 边缘在本机是黑洞（RemoteDisconnected），而 requests/urllib
默认优先 IPv6 —— 长期被误判成「IP 级风控」。详见 `data/net_ipv4.py` 与边界第 89 条。
关掉：环境变量 `DSQ_FORCE_IPV4=0`。
"""
try:  # 极端环境下（无 socket 权限等）不得让 import data 失败
    from .net_ipv4 import install_from_env as _install_ipv4_from_env

    _install_ipv4_from_env()
except Exception:       # noqa: BLE001
    pass
