# -*- coding: utf-8 -*-
"""scripts/build_astock_ca.py — 为 a-stock-data skill 生成补充 CA 包（申万站点）

问题：www.swsresearch.com 只下发叶子证书、不下发中间证书（2026-09-12 实测链长 1），
      于是 OpenSSL 报 `unable to get local issuer certificate`，skill §6.7
      申万行业变迁史（消除前视偏差用）直接失败。

做法：从叶子证书的 AIA 扩展里读到签发者下载地址，下载后与 certifi 拼接成
      data/cache/astock_ca/ca-bundle.pem。**不关闭证书校验**——只是补一张 CA。
      data/astock_skill.py 在 REQUESTS_CA_BUNDLE 未设置时自动指向该文件。

用法：python scripts/build_astock_ca.py
"""
import os
import re
import socket
import ssl
import sys
from pathlib import Path

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

HOST = "www.swsresearch.com"
PROBE_URL = f"https://{HOST}/swindex/pdf/SwClass2021/StockClassifyUse_stock.xls"
BUNDLE = BASE / "data" / "cache" / "astock_ca" / "ca-bundle.pem"


def leaf_der() -> bytes:
    ctx = ssl._create_unverified_context()
    with socket.create_connection((HOST, 443), timeout=15) as raw:
        with ctx.wrap_socket(raw, server_hostname=HOST) as ss:
            return ss.getpeercert(binary_form=True)


def aia_issuer_urls(der: bytes) -> list:
    """Issuer URLs from the AIA extension, cut at the file extension (DER bytes follow)."""
    found = re.findall(rb"https?://[\x21-\x7e]+?\.(?:crt|cer|p7c)", der)
    return [u.decode() for u in sorted(set(found))]


def to_pem(blob: bytes) -> str:
    if blob.lstrip().startswith(b"-----BEGIN"):
        return blob.decode("ascii", "replace")
    import base64

    return "-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(blob).decode("ascii") + "-----END CERTIFICATE-----\n"


def main() -> int:
    import certifi
    import requests

    urls = aia_issuer_urls(leaf_der())
    print(f"AIA 签发者地址：{urls or '（叶子证书里没找到）'}")
    if not urls:
        return 1

    parts = [Path(certifi.where()).read_text(encoding="utf-8")]
    for url in urls:
        blob = requests.get(url, timeout=30).content
        if not blob or blob[:1] not in (b"\x30", b"-"):
            print(f"  跳过（不是证书）：{url} HTTP {len(blob)}B")
            continue
        parts.append(to_pem(blob))
        print(f"  已下载签发者：{url}（{len(blob)}B）")

    BUNDLE.parent.mkdir(parents=True, exist_ok=True)
    BUNDLE.write_text("\n".join(parts), encoding="utf-8")
    print(f"CA 包已写入：{BUNDLE}（{BUNDLE.stat().st_size}B）")

    response = requests.get(PROBE_URL, timeout=30, verify=str(BUNDLE))
    print(f"校验测试：HTTP {response.status_code}，{len(response.content)}B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
