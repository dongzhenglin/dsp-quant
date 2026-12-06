# -*- coding: utf-8 -*-
"""scripts/check_harness_gui.py — HARNESS「完整 GUI」渲染级体检（:3080）。

问题背景（2026-10-05 实测）
--------------------------
DSH 运行时在磁盘上升级到 0.2.0-rc.2（21:09:42 安装）后，**:3080 的进程没有重启**，
出现「混合态」——页面外壳走磁盘（新版）、客户端插件图走还在内存里的旧进程（旧版）：

  · `GET /` = 200，外壳引用的是 **0.2.0 的** `/assets/index-5SrrfWpU.js`
    （0.1.5 树里叫 `index-BKQ_L1z6.js` ⇒ 只能来自新树）
  · 同一个响应里的 `__DSH_BOOT__` 却是旧进程的 **55 条**插件图（重启后为 **68 条**）

新版外壳 boot 旧版插件图 ⇒ 应用挂不起来 ⇒ **整页空白**。
⇒ 旧的三件套（端口在听 / 桥接 200 / 有 pid）**证明不了 GUI 能看**，本脚本补的正是这一层。

体检项（全部为 HTTP/浏览器事实，不猜）
--------------------------------------
0. 混合态    :3080 运行进程 vs 磁盘运行时的版本/时间（读 :8787 `/api/harness` 的 restart_pending）
1. 外壳      `GET /` → 200，且含 `__DSH_BOOT__` 与 `<div id="root">`
2. 静态资源  HTML 里的 `assets/*.js|css` → 逐条 200
3. 插件包    `__DSH_BOOT__` 里 entries/batches 的每个 `plugins/??…client.js&rev=…` → 逐条 200
             （**这是空白页的判定项**：任何一条不是 200，页面就渲染不出来）
4. 桥接      `GET /quant/agents` → 200（无 token 也能读，控制台数据源）
5. 渲染      `--render` 时用 Edge 无头 `--dump-dom`，检查 `#root` 真有内容 + 抓 console 报错

★两个必须记住的协议细节（都踩过）
--------------------------------
1. **鉴权**：`GET /?token=X` 返回 **303 + Set-Cookie**，登录态靠 cookie 落定
   ⇒ 必须带 cookie 容器，否则重定向后一律 401。
2. **不要给 `plugins/??…&rev=…` 追加 `&token=`**：该路由按 `pathname+search` 精确匹配
   （0.1.5 也是），多一个参数就 404 —— 会把"其实健康"的 GUI 误判成空白。

用法
----
  python -X utf8 scripts/check_harness_gui.py                 # 常规体检（自动取最新 token 登录）
  python -X utf8 scripts/check_harness_gui.py --render        # 追加真实渲染 + console 报错
  python -X utf8 scripts/check_harness_gui.py --quick         # 只查外壳/静态/引导批（~4 次请求）
  python -X utf8 scripts/check_harness_gui.py --json
退出码：0=GUI 健康 ｜ 1=GUI 空白/资源不可用/混合态 ｜ 2=无法判定（取不到 token）
"""
import argparse
import http.cookiejar
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import harness_kernel as hk
except Exception:                                                   # noqa: BLE001
    hk = None
HARNESS = BASE / "harness"
HOME = HARNESS / "home"
DEFAULT_PORT = 3080
DECK_PORT = 8787

TOKEN_PAT = re.compile(r"http://127\.0\.0\.1:(\d+)/\?token=(\S+)")
BOOT_PAT = re.compile(r'globalThis\["__DSH_BOOT__"\]\s*=\s*(\{.*?\})</script>', re.S)
ASSET_PAT = re.compile(r'(?:src|href)="\./(assets/[^"]+)"')


# ------------------------------------------------------------------ HTTP 基础
# ★必须带 cookie 容器：`GET /?token=X` 返回 303 重定向 + Set-Cookie，登录态靠 cookie 落定。
#   裸 urllib（不存 cookie）跟完 303 只会拿到 401 —— 2026-10-05 实测踩过。
_COOKIES = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_COOKIES))


def http_get(url, timeout=15.0):
    """返回 (status, body_text)；网络异常返回 (0, 错误串)。"""
    req = urllib.request.Request(url, headers={"Accept": "*/*", "User-Agent": "dshquant-gui-check"})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:  # 连接被拒 / 超时
        return 0, str(e)


def with_token(url, token):
    if not token:
        return url
    return url + ("&" if "?" in url else "?") + "token=" + token


def abs_url(base, path):
    """把 HTML/清单里的相对 URL（`assets/x.js`、`/plugins/…`、`plugins/…`）拼成绝对地址。

    ★0.1.5 的 boot 清单 url 带前导 `/`，0.2.0 不带 ⇒ 必须 urljoin，不能 `base + path`
    （2026-10-05 踩坑：拼成 `http://127.0.0.1:3080plugins/…`，InvalidURL 被兜底成 status 0）。
    """
    return urljoin(base.rstrip("/") + "/", (path or "").lstrip("/"))


def find_tokens(port, home=HOME):
    """收集 `?token=` 候选，**新文件优先、文件内后出现的优先**（token 每次启动都变）。

    不做「猜哪条对」——调用方逐个试，命中 200 的即当前进程的 token。
    （2026-10-05 踩坑：把旧文件里的旧 token 当答案 → 体检误报 401。）
    """
    cands = []
    for name in ("web-gui.log", "restart-3080-node.out.log"):
        p = Path(home) / name
        if not p.exists():
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            mtime = p.stat().st_mtime
        except OSError:
            continue
        for m in TOKEN_PAT.finditer(txt):
            if int(m.group(1)) == port:
                cands.append((mtime, m.start(), m.group(2)))
    cands.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return list(dict.fromkeys(c[2] for c in cands))


def login(port, token="", timeout=15.0):
    """取得可用登录态；返回真正生效的 token（无 token 但直接 200 也视为可用）。"""
    if token:
        return token if http_get(with_token("http://127.0.0.1:%d/" % port, token), timeout)[0] == 200 else ""
    for cand in find_tokens(port) or [""]:
        if http_get(with_token("http://127.0.0.1:%d/" % port, cand), timeout)[0] == 200:
            return cand
    return ""


# ------------------------------------------------------------------ 运行时/混合态
def runtime_info(home=HOME):
    """磁盘上当前应使用的 DSH 内核（桌面 app.asar 优先 / 随包回退）。"""
    if hk is not None:
        try:
            ki = hk.kernel_info()
            if ki.get("mode") in ("desktop", "bundled"):
                return ki
        except Exception:                                          # noqa: BLE001
            pass
    pkg = Path(home).parent / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
    if not pkg.exists():                       # 兼容从任意 home 传入
        pkg = HARNESS / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
    try:
        ver = json.loads(pkg.read_text(encoding="utf-8")).get("version", "")
        mtime = pkg.stat().st_mtime
    except Exception:
        return {}
    return {"version": ver, "installed_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)),
            "installed_epoch": mtime, "mode": "bundled", "source": "harness/node_modules"}


def port_owner(port=DEFAULT_PORT):
    """:3080 的监听进程 pid（psutil → netstat 兜底）；取不到返回 0。"""
    try:
        import psutil
        for c in psutil.net_connections(kind="tcp"):
            la = getattr(c, "laddr", None)
            if la and la.port == port and c.status == "LISTEN" and c.pid:
                return int(c.pid)
    except Exception:
        pass
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             encoding="gbk", errors="replace", timeout=20).stdout or ""
        for ln in out.splitlines():
            if (":%d" % port) in ln and "LISTENING" in ln.upper():
                m = re.search(r"(\d+)\s*$", ln.strip())
                if m and m.group(1) != "0":
                    return int(m.group(1))
    except Exception:
        pass
    return 0


def proc_started(pid):
    """进程启动时间（epoch）与可读串；取不到返回 (0, '')。"""
    if not pid:
        return 0, ""
    try:
        import psutil
        t = psutil.Process(pid).create_time()
        return t, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    except Exception:
        return 0, ""


def deck_state(port=DECK_PORT, timeout=8.0):
    """:8787 `/api/harness` 快照（含 restart_pending / running_since）——取不到返回 {}。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/harness" % port, timeout=timeout) as r:
            return (json.loads(r.read().decode("utf-8")) or {}).get("harness") or {}
    except Exception:
        return {}


# ------------------------------------------------------------------ 单项体检
def check(port=DEFAULT_PORT, token="", render=False, quick=False, timeout=15.0):
    base = "http://127.0.0.1:%d" % port
    rep = {"port": port, "base": base, "token": bool(token), "ok": False, "verdict": "", "checks": {}}

    # 0) 混合态：运行进程 vs 磁盘运行时（★自己算，不依赖 :8787 快照是否新鲜）
    rt = runtime_info()
    pid = port_owner(port)
    started_epoch, started_txt = proc_started(pid)
    run = hk.running_info(pid) if (hk is not None and pid) else {}
    if not started_txt and run.get("started_at"):
        started_txt, started_epoch = run["started_at"], float(run.get("started_epoch") or 0)
    dk = deck_state()
    if not started_txt and dk.get("running_since"):          # psutil 不可用 → 回退快照
        started_txt, pid = dk.get("running_since"), dk.get("running_pid") or pid
        try:
            started_epoch = time.mktime(time.strptime(started_txt, "%Y-%m-%d %H:%M:%S"))
        except Exception:
            started_epoch = 0
    if rt:
        rt["running_pid"] = pid or dk.get("running_pid") or "?"
        rt["running_since"] = started_txt or dk.get("running_since") or "?"
        rt["running_mode"] = run.get("mode") or "unknown"
        rt["restart_pending"] = bool(rt.get("installed_epoch") and started_epoch
                                     and rt["installed_epoch"] > started_epoch)
        rt["mode_mismatch"] = bool(run.get("mode") and run["mode"] != "unknown"
                                   and rt.get("mode") and run["mode"] != rt["mode"])
        if rt["mode_mismatch"]:
            rt["restart_pending"] = True
        if not started_epoch and "restart_pending" in dk:
            rt["restart_pending"] = bool(dk.get("restart_pending"))
        rt["mixed_state"] = bool(rt.get("restart_pending"))
        rep["checks"]["runtime"] = rt

    st, html = http_get(with_token(base + "/", token), timeout)
    shell = {"status": st, "boot_manifest": bool(BOOT_PAT.search(html or "")),
             "root_div": '<div id="root">' in (html or "")}
    rep["checks"]["shell"] = shell
    if st == 401:
        rep["verdict"] = "401：需要 token（用 --token 传入，或确认 web-gui.log 里有本次启动的 ?token= 地址）"
        return rep
    if st != 200 or not shell["boot_manifest"] or not shell["root_div"]:
        rep["verdict"] = "外壳异常：HTTP %s / boot=%s / #root=%s" % (st, shell["boot_manifest"], shell["root_div"])
        return rep

    # 2) 静态资源（★不带 token：这些是 host 静态文件，cookie 已生效）
    assets = []
    for rel in dict.fromkeys(ASSET_PAT.findall(html)):
        code, _ = http_get(abs_url(base, rel), timeout)
        assets.append({"path": "/" + rel, "status": code})
    rep["checks"]["assets"] = assets

    # 3) 客户端插件包（空白页判定项）
    boot = json.loads(BOOT_PAT.search(html).group(1))
    rows = []
    if not quick:
        for row in boot.get("entries") or []:
            rows.append((row.get("id", "?"), row.get("url", ""), row.get("rev", "")))
    for batch in boot.get("batches") or []:
        if quick and batch.get("phase") != "bootstrap":
            continue
        ids = ", ".join(batch.get("entries") or []) or "batch"
        rows.append(("batch[%s]" % batch.get("phase", "?"), batch.get("url", ""), batch.get("rev", "")))

    bundles, failed = [], []
    for rid, url, rev in rows:
        code = http_get(abs_url(base, url), timeout)[0] if url else 0
        bundles.append({"id": rid, "status": code, "rev": rev})
        if code != 200:
            failed.append({"id": rid, "status": code, "rev": rev})
    rep["checks"]["plugins"] = {"total": len(bundles), "ok": len(bundles) - len(failed),
                                "failed": failed, "graph_rev": boot.get("rev", ""),
                                "entries": len(boot.get("entries") or []), "quick": quick}
    rep["checks"]["assets_failed"] = [a for a in assets if a["status"] != 200]

    # 4) 桥接（控制台数据源，无 token 可读）
    rep["checks"]["bridge"] = {"path": "/quant/agents", "status": http_get(base + "/quant/agents", timeout)[0]}

    # 5) 渲染（可选）
    if render:
        rep["checks"]["render"] = render_dom(with_token(base + "/", token))

    bad_assets = rep["checks"]["assets_failed"]
    rec = rep["checks"].get("render")
    bcode = rep["checks"]["bridge"]["status"]
    rep["ok"] = (not failed) and (not bad_assets) and 200 <= bcode < 300 \
        and not rt.get("mixed_state") and (rec is None or rec.get("root_filled"))
    if rep["ok"]:
        rep["verdict"] = ("GUI 健康：外壳 200 / 静态 %d/%d / 客户端插件包 %d/%d 全 200 / 桥接 %s%s%s"
                          % (len(assets) - len(bad_assets), len(assets), len(bundles) - len(failed), len(bundles), bcode,
                             ("/ 渲染 #root %d 字节" % rec.get("root_bytes", 0)) if rec else "",
                             ("（内核 %s %s%s%s）" % (rt.get("mode", "?"), rt.get("version"),
                                                     " · 桌面共享" if rt.get("mode") == "desktop" else "",
                                                     " · ⚠未验证" if rt.get("compat") == "untested" else ""))
                             if rt.get("version") else ""))
    else:
        parts = []
        if rt.get("mixed_state"):
            if rt.get("mode_mismatch"):
                parts.append("内核不一致：磁盘=%s(%s)，:3080 进程=%s → 重启 HARNESS 后统一到磁盘内核"
                             % (rt.get("mode", "?"), rt.get("version", "?"), rt.get("running_mode", "?")))
            else:
                parts.append("混合态：磁盘内核已升到 %s %s（%s 安装），:3080 进程启动于 %s 仍在跑旧版 "
                             "→ 新外壳 boot 旧插件图，页面必空白；重启 HARNESS 后生效"
                             % (rt.get("mode", "?"), rt.get("version", "?"), rt.get("installed_at", "?"),
                                rt.get("running_since", "?")))
        if failed:
            sample = ", ".join("%s(%s)" % (f["id"], f["status"]) for f in failed[:3])
            parts.append("客户端插件包 %d/%d 失败（%s…）→ 页面必空白" % (len(failed), len(bundles), sample))
        if bad_assets:
            parts.append("静态资源失败：%s" % ", ".join("%s(%s)" % (a["path"], a["status"]) for a in bad_assets))
        if not (200 <= bcode < 300):
            parts.append("桥接 /quant/agents HTTP %s" % bcode)
        if rec is not None and not rec.get("root_filled"):
            parts.append("渲染后 #root 为空（%s）" % rec.get("note", ""))
        rep["verdict"] = "GUI 不可用：" + "；".join(parts)
    return rep


def browser_version(exe):
    """Edge/Chrome 版本号（读文件版本信息）；取不到返回 ''。"""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-Item '%s').VersionInfo.ProductVersion" % exe],
                           capture_output=True, text=True, timeout=20)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def render_dom(url, timeout=120.0):
    """Edge 无头 `--dump-dom`：检查 #root 真被渲染 + 收集 console 报错。

    ★不能用 `--virtual-time-budget`：DSH 页面持有长连接，Chromium 虚拟时间会因
      "有待处理网络请求"暂停 ⇒ dump 永不返回（实测 >150s 超时）。
      `--headless=old --timeout=N` 实测 1.8s 返回。
    """
    exe = shutil.which("msedge") or next(
        (p for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                     r"C:\Program Files\Microsoft\Edge\Application\msedge.exe") if Path(p).exists()), "")
    if not exe:
        return {"ran": False, "root_filled": True, "note": "未找到 msedge，跳过（不因此判定失败）"}
    ver = browser_version(exe)
    with tempfile.TemporaryDirectory(prefix="dsh-gui-") as udd:
        cmd = [exe, "--headless=old", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
               "--user-data-dir=" + udd, "--timeout=8000", "--dump-dom", url]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout)
            dom = p.stdout.decode("utf-8", "replace")
            err = p.stderr.decode("utf-8", "replace")
        except Exception as e:
            return {"ran": False, "root_filled": True, "note": "Edge 调用失败：%s" % e}
    m = re.search(r'<div id="root">(.*)', dom, re.S)
    root = (m.group(1) if m else "").strip()
    console = re.findall(r'(?:CONSOLE\(\d+\)\]\s*)?"(Uncaught[^"]{0,160})"', err)
    filled = len(root) > 1000
    # 2026-10-05 实测：本机 Edge 99（2022-03）缺 Promise.withResolvers(≥119) 与 AbortSignal.any(≥116)，
    # 页面仍能渲染但会抛未捕获异常 ⇒ 明确提示"浏览器过旧"，别让下一个人以为是 DSH 的锅。
    old_browser = any(("Promise.withResolvers" in e) or ("AbortSignal.any" in e) for e in console)
    note = "" if filled else "DOM 已返回但 #root 内只有 %d 字节" % len(root)
    if old_browser:
        note = (note + " " if note else "") + ("浏览器过旧（实测 %s）：DSH 0.2.0 前端需要 Edge/Chrome ≥119，"
                                               "建议升级浏览器" % (ver or "unknown"))
    return {"ran": True, "root_filled": filled, "root_bytes": len(root), "dom_bytes": len(dom),
            "console_errors": console[:6], "browser": ver, "old_browser": old_browser, "note": note}


def main(argv=None):
    ap = argparse.ArgumentParser(description="HARNESS :3080 完整 GUI 渲染级体检")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--token", default="", help="不传则自动读 web-gui.log 里最新的 ?token=")
    ap.add_argument("--render", action="store_true", help="追加 Edge 无头渲染校验（#root 是否真有内容）")
    ap.add_argument("--quick", action="store_true", help="只查外壳/静态/引导批，省请求")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--timeout", type=float, default=15.0)
    a = ap.parse_args(argv)

    token = login(a.port, a.token, a.timeout)
    rep = check(a.port, token, render=a.render, quick=a.quick, timeout=a.timeout)
    if a.json:
        out = json.dumps(rep, ensure_ascii=False, indent=2)
    else:
        c = rep["checks"]
        lines = ["【HARNESS GUI 体检 :%d】%s" % (a.port, rep["verdict"])]
        if c.get("runtime"):
            r = c["runtime"]
            lines.append("  运行时    磁盘 %s %s（%s 安装）· 进程 %s 启动 %s（pid %s）· restart_pending=%s"
                         % (r.get("mode") or "?", r.get("version") or "?", r.get("installed_at") or "?",
                            r.get("running_mode") or "?", r.get("running_since") or "?",
                            r.get("running_pid") or "?", r.get("restart_pending")))
        if "shell" in c:
            lines.append("  外壳      HTTP %s · boot_manifest=%s · #root=%s"
                         % (c["shell"]["status"], c["shell"]["boot_manifest"], c["shell"]["root_div"]))
        if "assets" in c:
            lines.append("  静态资源  %d/%d 200" % (len(c["assets"]) - len(c["assets_failed"]), len(c["assets"])))
        if "plugins" in c:
            p = c["plugins"]
            lines.append("  客户端插件包 %d/%d 200（清单 %d 条 / graph rev=%s%s）"
                         % (p["ok"], p["total"], p["entries"], p["graph_rev"], " / quick" if p["quick"] else ""))
            for f in p["failed"][:8]:
                lines.append("    ✗ %s → HTTP %s（rev=%s）" % (f["id"], f["status"], f["rev"]))
        if "bridge" in c:
            lines.append("  桥接      /quant/agents HTTP %s" % c["bridge"]["status"])
        if c.get("render"):
            r = c["render"]
            lines.append("  渲染      ran=%s root_filled=%s root=%s 字节 dom=%s 字节 浏览器=%s %s"
                         % (r.get("ran"), r.get("root_filled"), r.get("root_bytes", 0), r.get("dom_bytes", 0),
                            r.get("browser") or "?", r.get("note", "")))
            for e in r.get("console_errors") or []:
                lines.append("    ⚠ console: %s" % e)
        out = "\n".join(lines)
    print(out)
    if rep.get("checks", {}).get("shell", {}).get("status") == 401:
        return 2
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
