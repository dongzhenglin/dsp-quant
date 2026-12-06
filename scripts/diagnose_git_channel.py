# -*- coding: utf-8 -*-
"""给 push_release.py 增加 --diagnose：一屏判定"到底卡在哪一层"。

判定链（每层都独立可证）：
  1. 远端 URL 与协议
  2. TCP 可达性：github.com:443（HTTPS）/ ssh.github.com:443（SSH over 443）
  3. HTTPS 握手（HEAD 请求，UA 用 git 的）
  4. SSH 认证：ssh -T git@github.com → "successfully authenticated" 才算通
  5. 本机公钥指纹（用来和 GitHub Settings 里显示的指纹逐字对比）
  6. 本地是否快进、会不会删文件
最后给一句 VERDICT。
"""
import os
import socket
import subprocess
import sys
from pathlib import Path

GIT = r"D:\DEEPSEEK\_tools\mingit\git\cmd\git.exe"
SSH = r"C:\WINDOWS\System32\OpenSSH\ssh.exe"
KEYGEN = r"C:\WINDOWS\System32\OpenSSH\ssh-keygen.exe"
ROOT = r"D:\DEEPSEEK\DSHQuant"
def _pick_key() -> Path:
    """与 push_release.py 一致：优先 config 的 IdentityFile，其次 v2，最后 v1。"""
    home = Path.home() / ".ssh"
    cfg = home / "config"
    if cfg.exists():
        cur = ""
        for ln in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            t = ln.strip()
            if t.lower().startswith("host "):
                cur = t.split(None, 1)[1].strip()
            elif t.lower().startswith("identityfile") and cur == "github.com":
                cand = Path(t.split(None, 1)[1].strip().replace("~", str(Path.home())))
                if cand.exists():
                    return cand
    for name in ("id_ed25519_github_v2", "id_ed25519_github"):
        c = home / name
        if c.exists():
            return c
    return home / "id_ed25519_github"


KEY = _pick_key()
BRANCH = "master"


def sh(args, timeout=25, cwd=ROOT):
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=timeout)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"


def tcp(host, port, t=6):
    import time
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=t):
            return True, f"{time.time()-t0:.2f}s"
    except Exception as e:                                # noqa: BLE001
        return False, f"{type(e).__name__} {time.time()-t0:.2f}s"


print("=" * 68)
print("GitHub 发布通道诊断  ", time.strftime("%Y-%m-%d %H:%M:%S") if (time := __import__("time")) else "")
print("=" * 68)

# 1) remote
rc, url = sh([GIT, "remote", "get-url", "origin"])
print(f"\n[1] remote        : {url or '(未配置)'}")
proto = "ssh" if url.startswith("git@") or url.startswith("ssh://") else "https"

# 2) TCP
ok4, d4 = tcp("github.com", 443)
okss, dss = tcp("ssh.github.com", 443)
print(f"[2] github.com:443     : {'OK  ' if ok4 else 'FAIL'} {d4}")
print(f"    ssh.github.com:443 : {'OK  ' if okss else 'FAIL'} {dss}")

# 3) HTTPS 握手
https_ok = False
if ok4:
    rc2, out2 = sh([GIT, "ls-remote", "--heads",
                    "https://github.com/dongzhenglin/dsp-quant.git"], timeout=40)
    https_ok = rc2 == 0
    print(f"[3] HTTPS 读远端       : {'OK' if https_ok else 'FAIL'} {out2.splitlines()[-1][:90] if out2 else ''}")
else:
    print("[3] HTTPS 读远端       : SKIP（443 不可达）")

# 4) SSH 认证
rc3, out3 = sh([SSH, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-i", str(KEY), "-o", "IdentitiesOnly=yes", "git@github.com"], timeout=30)
ssh_ok = "successfully authenticated" in out3
print(f"[4] SSH 认证           : {'OK' if ssh_ok else 'FAIL'} {out3.splitlines()[-1][:110] if out3 else ''}")

# 5) 指纹
rc4, fp = sh([KEYGEN, "-lf", str(KEY.with_suffix(".pub"))], timeout=15)
print(f"[5] 本机公钥指纹       : {fp or '(无公钥)'}")
print(f"    公钥文件           : {KEY.with_suffix('.pub')} 存在={KEY.with_suffix('.pub').exists()}")

# 6) 本地状态
rc5, anc = sh([GIT, "merge-base", "--is-ancestor", f"origin/{BRANCH}", "HEAD"])
ff = rc5 == 0
rc6, ns = sh([GIT, "diff", "--name-status", f"origin/{BRANCH}", "HEAD"])
from collections import Counter
c = Counter(ln[0] for ln in ns.splitlines() if ln.strip())
print(f"[6] 快进/差异          : fast_forward={ff} diff={dict(c)}")

print("\n" + "=" * 68)
if ssh_ok:
    print("VERDICT: SSH 已授权 → 直接 `python -X utf8 scripts/push_release.py --push`")
elif https_ok:
    print("VERDICT: HTTPS 可读，但写入需要凭据（GCM 登录）→ 用 --push 触发登录")
elif okss and not ssh_ok:
    print("VERDICT: SSH 传输可达，但**公钥未在账号生效**"
          f"（HTTPS 握手={'OK' if https_ok else '被重置'}，与本问题无关）。")
    print("         请到 https://github.com/settings/ssh/new 添加下面这行，")
    print("         并核对 GitHub 页面上显示的指纹与此处 [5] 完全一致：")
    print("         " + (fp or ""))
else:
    print("VERDICT: 本轮网络对 GitHub 全链路不稳（HTTPS 与 SSH 都异常），稍后重试。")
print("=" * 68)
