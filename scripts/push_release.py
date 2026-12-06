# -*- coding: utf-8 -*-
r"""scripts/push_release.py — 发布推送（带前置校验，默认拒绝危险操作）。

■ 为什么需要它
  本机没有 git 凭据、也没装 gh，所以"推不上去"的唯一原因就是**鉴权**；
  但直接盲推有风险：如果本地不是远端祖先，push 会变成非线性覆盖。
  本脚本先**证明**三件事，再决定要不要推：

    1. `origin/master` 是不是本地 `master` 的祖先  → 是才允许普通 push（快进）；
    2. 本次推送相对远端**删除了多少文件** → 有删除必须显式 `--allow-delete`
       （防止"按白名单枚举"把已发布文件误删）；
    3. 有无可用凭据 → 没有就直接给操作指引，不反复重试。

■ 用法
  python -X utf8 scripts/push_release.py --check          # 只体检
  python -X utf8 scripts/push_release.py --push           # 快进推送（默认）
  python -X utf8 scripts/push_release.py --push --allow-delete
  python -X utf8 scripts/push_release.py --push --dry-run

■ 退出码
  0 成功 / 1 一般错误 / 2 缺凭据 / 3 不是快进（拒绝）/ 4 有删除但未授权
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE = Path(__file__).resolve().parent.parent
# 本机没装 git，优先用便携版
GIT_CANDIDATES = [r"D:\DEEPSEEK\_tools\mingit\git\cmd\git.exe",
                  shutil.which("git") or ""]
BRANCH = "master"


def git_exe() -> str:
    for c in GIT_CANDIDATES:
        if c and Path(c).exists():
            return c
    raise SystemExit("找不到 git：请安装 Git，或把便携版放到 D:\\DEEPSEEK\\_tools\\mingit")


GIT = git_exe()
# ★2026-12-06 修：默认**不禁用**交互。
#   本机装了 GCM 3.1.0（MinGit 自带，系统 gitconfig 里 credential.helper=manager），
#   它可以用浏览器/设备码完成 GitHub 登录。原先无条件设 GIT_TERMINAL_PROMPT=0
#   与 GCM_INTERACTIVE=never，等于把唯一可用的登录路径堵死，push 必然失败。
#   CI 场景再显式传 --no-prompt。
ENV = dict(os.environ)
NO_PROMPT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


def run(args: List[str], timeout: int = 120, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    r = subprocess.run([GIT] + args, cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env or ENV, timeout=timeout)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()





def _owner_pubkey() -> str:
    f = Path.home() / ".ssh" / "id_ed25519_github_owner.pub"
    return f.read_text(encoding="utf-8").strip() if f.exists() else "（未生成 v3）"


def _owner_fingerprint() -> str:
    import subprocess as _sp
    f = Path.home() / ".ssh" / "id_ed25519_github_owner.pub"
    if not f.exists():
        return "（未生成 v3）"
    sk = r"C:\\WINDOWS\\System32\\OpenSSH\\ssh-keygen.exe"
    try:
        return _sp.run([sk, "-lf", str(f)], capture_output=True, text=True,
                       timeout=15).stdout.strip()
    except Exception:
        return ""


def _pub_fingerprint() -> str:
    """返回本机 GitHub 公钥的 SHA256 指纹（供与 GitHub 页面逐字核对）。"""
    import subprocess as _sp
    sk = r"C:\\WINDOWS\\System32\\OpenSSH\\ssh-keygen.exe"
    home = Path.home() / ".ssh"
    for name in ("id_ed25519_github_v2.pub", "id_ed25519_github.pub"):
        f = home / name
        if f.exists():
            try:
                return _sp.run([sk, "-lf", str(f)], capture_output=True, text=True,
                               timeout=15).stdout.strip()
            except Exception:
                continue
    return ""


def local_pubkey() -> str:
    """返回与 GitHub 使用**同一把**公钥的内容（顺序与 _pub_fingerprint 一致）。"""
    home = Path.home() / ".ssh"
    cfg = home / "config"
    target = ""
    if cfg.exists():
        cur = ""
        for ln in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            t = ln.strip()
            if t.lower().startswith("host "):
                cur = t.split(None, 1)[1].strip()
            elif t.lower().startswith("identityfile") and cur == "github.com":
                target = t.split(None, 1)[1].strip().replace("~", str(Path.home()))
    cands = []
    if target:
        cands.append(target + ".pub")
    cands += [str(home / "id_ed25519_github_v2.pub"),
              str(home / "id_ed25519_github.pub")]
    for c in cands:
        if c and Path(c).exists():
            return Path(c).read_text(encoding="utf-8").strip()
    return ""


def is_ssh(remote: str) -> bool:
    return remote.startswith("git@") or remote.startswith("ssh://")



def ssh_login() -> str:
    """用当前 SSH 配置连一次 GitHub，返回 `Hi <login>!` 里的 login（失败返回空）。"""
    ssh = r"C:\\WINDOWS\\System32\\OpenSSH\\ssh.exe"
    try:
        r = subprocess.run([ssh, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                            "git@github.com"], capture_output=True, text=True, timeout=25)
        txt = (r.stdout or "") + (r.stderr or "")
        m = re.search(r"Hi ([A-Za-z0-9_.-]+)!", txt)
        return m.group(1) if m else ""
    except Exception:
        return ""


def repo_owner(remote: str) -> str:
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?$", remote or "")
    return m.group(1) if m else ""


def repo_visibility(remote: str) -> Dict[str, str]:
    """匿名查询仓库可见性：200=公开；404=私有或不存在（推送成功即存在 ⇒ 私有）。"""
    import json as _json
    import urllib.request as _ur
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?$", remote or "")
    if not m:
        return {"state": "unknown", "detail": "无法解析 owner/repo"}
    owner, repo = m.group(1), m.group(2)
    url = f"https://api.github.com/repos/{owner}/{repo}"
    try:
        req = _ur.Request(url, headers={"User-Agent": "dsh-push-check",
                                        "Accept": "application/vnd.github+json"})
        with _ur.urlopen(req, timeout=8) as r:
            d = _json.loads(r.read().decode("utf-8", "replace"))
        return {"state": "public" if not d.get("private") else "private",
                "detail": f"匿名可达 private={d.get('private')} size={d.get('size')}KB"}
    except Exception as exc:
        if getattr(exc, "code", None) == 404:
            return {"state": "private", "detail": "匿名 404（仓库存在但不可见 ⇒ 私有）"}
        return {"state": "unknown", "detail": f"{type(exc).__name__}: {str(exc)[:80]}"}


def worktree_pending() -> int:
    rc, out = run(["status", "--porcelain"])
    return len([ln for ln in out.splitlines() if ln.strip()])


def preflight(remote_name: str = "origin") -> Dict[str, Any]:
    info: Dict[str, Any] = {"ok": False, "blockers": [], "warnings": [],
                            "remote_name": remote_name}

    rc, remote = run(["remote", "get-url", remote_name])
    info["remote"] = remote if rc == 0 else ""
    if rc != 0 or not remote:
        info["blockers"].append(f"未配置远端 `{remote_name}`（git remote add {remote_name} <url>）")
        return info
    info["protocol"] = "ssh" if is_ssh(remote) else "https"
    info["repo_owner"] = repo_owner(remote)
    info["ssh_login"] = ssh_login() if info["protocol"] == "ssh" else ""
    if info["ssh_login"] and info["repo_owner"] and \
            info["ssh_login"].lower() != info["repo_owner"].lower():
        info["warnings"].append(
            f"SSH 登录账号是 {info['ssh_login']}，而仓库属主是 {info['repo_owner']}"
            " —— 若该账号不是协作者，push 会被拒（Permission denied to <login>）")

    ref = f"refs/remotes/{remote_name}/{BRANCH}"
    # ★只读操作走**匿名**；只有 push 才需要鉴权。混在一起会误报 fetch 失败。
    rc, _ = run(["fetch", "--no-tags", remote_name, BRANCH], timeout=180, env=NO_PROMPT_ENV)
    have_ref = run(["rev-parse", "--verify", "--quiet", ref])[0] == 0
    if rc != 0:
        if have_ref:
            info["warnings"].append(
                f"本次未能刷新 {remote_name}（凭据/网络或仓库不存在）→ 用缓存的 "
                f"{remote_name}/{BRANCH} 判定")
        else:
            # 仓库可能还不存在：不判死，让 push 阶段给出建仓指引
            info["warnings"].append(
                f"本地无 {remote_name}/{BRANCH} 缓存（仓库可能尚未创建）→ 跳过快进判定")
            info["fast_forward"] = None
            info["ahead"] = 0
            info["deletions"] = 0
            info["diff"] = {}
            info["ok"] = not info["blockers"]
            return info

    info["head"] = run(["rev-parse", "HEAD"])[1][:9]
    info["remote_head"] = run(["rev-parse", f"{remote_name}/{BRANCH}"])[1][:9]
    info["ahead"] = int(run(["rev-list", "--count", f"{remote_name}/{BRANCH}..HEAD"])[1] or 0)
    info["fast_forward"] = run(["merge-base", "--is-ancestor",
                                f"{remote_name}/{BRANCH}", "HEAD"])[0] == 0
    if not info["fast_forward"]:
        info["blockers"].append(
            f"不是快进：{remote_name}/{BRANCH} 不是 HEAD 的祖先 ⇒ push 会覆盖远端历史。"
            f"请先 rebase 或改用发布分支。")

    rc, ns = run(["diff", "--name-status", f"{remote_name}/{BRANCH}", "HEAD"])
    from collections import Counter
    c = Counter(ln[0] for ln in ns.splitlines() if ln.strip())
    info["diff"] = dict(c)
    info["deletions"] = c.get("D", 0)
    if info["deletions"]:
        info["warnings"].append(
            f"本次推送会删除远端 {info['deletions']} 个文件（需 --allow-delete 才继续）")

    cred_files = [Path.home() / ".git-credentials",
                  Path(os.environ.get("APPDATA", "")) / "GitHub CLI" / "hosts.yml"]
    info["credential_hints"] = [str(x) for x in cred_files if x.exists()]
    # ★可见性：私有仓库推送成功≠别人能打开
    vis = repo_visibility(remote)
    info["visibility"] = vis.get("state")
    info["visibility_detail"] = vis.get("detail")
    if vis.get("state") == "private":
        info["warnings"].append(
            "仓库是**私有**（匿名 404）：推送成功但外部打不开。对外发布需在 "
            "Settings → Danger Zone → Change visibility 改为 Public")

    # ★工作树未提交改动：推送只发已提交内容
    info["worktree_pending"] = worktree_pending()
    if info["worktree_pending"]:
        info["warnings"].append(
            f"工作树有 {info['worktree_pending']} 处未提交改动 —— **不会**随本次推送发布")

    rc, helper = run(["config", "--get", "credential.helper"])
    info["credential_helper"] = helper if rc == 0 else ""

    info["ok"] = not info["blockers"]
    return info


def push(dry_run: bool = False, allow_delete: bool = False,
         no_prompt: bool = False, remote_name: str = "origin") -> int:
    info = preflight(remote_name)
    print("=== 发布前体检 ===")
    for k in ("remote", "head", "remote_head", "ahead", "fast_forward", "diff",
              "visibility", "worktree_pending"):
        if k in info:
            print(f"  {k:16s} {info[k]}")
    for w in info.get("warnings") or []:
        print(f"  ! {w}")
    for b in info.get("blockers") or []:
        print(f"  ✗ {b}")

    if info["blockers"]:
        print("\n拒绝推送。")
        return 3
    if info.get("deletions") and not allow_delete:
        print(f"\n拒绝推送：会删除 {info.get('deletions')} 个远端文件。确认无误后加 --allow-delete。")
        return 4
    if info.get("fast_forward") is True and (info.get("ahead") or 0) == 0:
        print("\n本地已与远端一致，无需推送。")
        return 0

    args = ["push", "-u", remote_name, f"{BRANCH}:{BRANCH}"]
    if dry_run:
        args.insert(1, "--dry-run")
    print(f"\n执行: git {' '.join(args)}")
    if not no_prompt:
        print("… 若弹出 GitHub 登录窗口/设备码，请在其中完成授权（GCM 3.1.0）")
    rc, out = run(args, timeout=600, env=NO_PROMPT_ENV if no_prompt else ENV)
    print(out[-1500:] if out else "(无输出)")
    if rc == 0:
        print("\n✅ 推送完成")
        return 0
    if re.search(r"Repository not found", out, re.I):
        import urllib.parse as _up
        m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?$", info.get("remote") or "")
        owner, name = (m.group(1), m.group(2)) if m else ("<owner>", "<repo>")
        print()
        print(f"✗ 目标仓库不存在：{owner}/{name}（或该账号无权访问）")
        print()
        print("  去这里建一个**空**仓库（名称已帮你预填，只需点最下面的 Create repository）：")
        print("    https://github.com/new?name=" + _up.quote(name) +
              "&visibility=public&description=" +
              _up.quote("DeepSeek HARNESS Quant 开源发布"))
        print("  ⚠ 不要勾 Add a README / .gitignore / license —— 否则远端非空，")
        print("    首次推送会变成非快进，需要额外合并。")
        print()
        print("  建好后回来执行：")
        print(f"    python -X utf8 scripts/push_release.py --push --remote {remote_name}")
        return 2
    m_den = re.search(r"Permission to ([^/\s]+)/([^\s]+?)\.git denied to ([A-Za-z0-9_.-]+)",
                      out, re.I)
    if m_den:
        owner, repo, login = m_den.group(1), m_den.group(2), m_den.group(3)
        login = login.rstrip(".")   # 报文末尾带句点，别把它算进用户名
        print()
        print(f"✗ SSH 已认证（账号 {login}），但该账号对 {owner}/{repo} **没有写权限**。")
        print()
        print("  这是账号不匹配，不是密钥问题。两条路任选其一（都约 30 秒）：")
        print()
        print(f"  A) 换成属主账号 {owner} 的密钥（已为你预置 v3 与 github-yw 别名）：")
        print("     1. 浏览器登录 GitHub 的 " + owner + " 账号")
        print("     2. 打开 https://github.com/settings/ssh/new 添加下面这行：")
        print("        " + _owner_pubkey())
        print("        指纹：" + _owner_fingerprint())
        print("     3. 回来执行：python -X utf8 scripts/push_release.py --push --remote owner")
        print()
        print(f"  B) 让 {owner} 把 {login} 加成协作者：")
        print(f"     仓库 Settings → Collaborators → Add people → {login} → Write")
        print(f"     然后：python -X utf8 scripts/push_release.py --push   （用现有 origin）")
        return 2
    if re.search(r"Permission denied \(publickey\)", out, re.I):
        pub = local_pubkey()
        fp = _pub_fingerprint()
        print()
        print("✗ SSH 通道已通，但这把公钥还没在该账号生效（唯一剩余步骤）：")
        print()
        print("  1) 复制下面这一整行：")
        print()
        print("     " + (pub or "（未找到公钥，检查 ~/.ssh/config 的 IdentityFile）"))
        print()
        print("  2) 打开 https://github.com/settings/ssh/new ，Title 随便填，")
        print("     Key 粘贴上面那一行，点 Add SSH key。")
        print("     添加后核对 GitHub 上该条目显示的指纹，应与下面**完全一致**：")
        print("       " + (fp or "（取指纹失败）"))
        print()
        print("  3) 自检（必须看到 Hi <用户名>! You've successfully authenticated）：")
        print("       ssh -T git@github.com")
        print()
        print("  4) 回来执行：")
        print("       python -X utf8 scripts/push_release.py --push")
        print()
        print("  ★常见原因：① 没点最后的 Add SSH key；② 加到了 GPG keys 而非 SSH keys；")
        print("    ③ 加到了另一个账号（本仓属主见体检输出 repo_owner，需该账号或有写权限的成员）；")
        print("    ④ 公钥被截断、或误粘了私钥。")
        print("  ★若 GitHub 提示 Key is already in use：该公钥被别的账号占用，换一把新的：")
        print('       ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_github_v3 -N "" -q')
        print("     然后把 ~/.ssh/id_ed25519_github_v3.pub 的内容加进去。")
        return 2
        return 2
    if re.search(r"could not read Username|Authentication failed|terminal prompts disabled|"
                 r"Permission denied|403", out, re.I):
        print("""
✗ 缺少 GitHub 凭据（这是本机唯一阻塞项）。三种任选其一：

  ① 用 Personal Access Token（最快，仅本机）：
       git config --global credential.helper manager
       git push -u origin master        # 首次会弹窗，用户名填 GitHub 用户名，密码填 PAT

  ② 用 GitHub CLI 登录：
       安装 gh 后执行：gh auth login

  ③ 用 SSH key：
       ssh-keygen -t ed25519 -C "dsh@local"
       # 把 ~/.ssh/id_ed25519.pub 加到 GitHub → Settings → SSH keys
       git remote set-url origin git@github.com:dongzhenglin/dsp-quant.git
       git push -u origin master

  ⚠ 不要把 token 写进 remote URL 后提交配置；也不要把 PAT 写进任何入库文件。
""")
        return 2
    return 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="发布推送（带前置校验）")
    ap.add_argument("--check", action="store_true", help="只体检")
    ap.add_argument("--push", action="store_true", help="执行推送")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-delete", action="store_true")
    ap.add_argument("--no-prompt", action="store_true", help="禁用交互（CI）")
    ap.add_argument("--remote", default="origin", help="远端名（默认 origin，可指 owner）")
    a = ap.parse_args(argv)
    if a.push:
        return push(a.dry_run, a.allow_delete, a.no_prompt, a.remote)
    info = preflight(a.remote)
    for k, v in info.items():
        print(f"{k:18s} {v}")
    return 0 if info["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
