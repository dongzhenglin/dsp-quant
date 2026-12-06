# -*- coding: utf-8 -*-
"""打包 QuantDeck.exe（PyInstaller 单文件）。

用法（仓库根）：
    python -m pip install pyinstaller
    python scripts/build_exe.py
产物：dist/QuantDeck.exe （约 80-150MB，含 Python 运行时与 Web UI；不含 akshare 数据拉取）
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEP = os.pathsep

# ★发布守卫（与 QuantDeck.spec 同一段逻辑，两处必须同步维护）：
#   下面把整个 config/ 打进 EXE，而 EXE 是公开分发的 Release 附件；.gitignore 专门排除
#   config/params.yaml 的原因正是「含真实密钥」。构建前扫描将要入包的 config 文本文件，
#   命中真实密钥/私有代理地址即拒绝构建（<...> / your-* / *** 等占位符不算）。
_NAME_SECRET = re.compile(r"\btk_live_[A-Za-z0-9_]+|\bsk-[A-Za-z0-9]{16,}|duckdns|datahubco")
# ★密钥字段名匹配（2026-09-25 修复）：
#   原写法 `\b(?:…|token|password|…)\b` 漏掉了最常见的两种命名——`tushare_token`
#   与 `jqdata_password`。原因：`_` 是词字符，`\btoken` 要求 `token` 左侧是词边界，
#   而 `tushare_token` 里 `token` 左侧是 `_` → 不成立，整个匹配失败。于是「用户把
#   params.yaml 的 tushare_token 填成真 token 后构建 EXE」这条最可能泄密的路径**不被拦截**。
#   改为：左侧允许任意非字母数字（含 `_`/`.`/`-`），关键词后允许 `_id` 后缀，
#   并要求紧跟 `:`/`=`（因此 `tokenizer:`/`secretary:` 这类不会误报）。
_KV_SECRET = re.compile(r"(?i)(?:^|[^A-Za-z0-9])"
                        r"(?:api_?key|access_?key|token|secret|password|passwd|credential)"
                        r"(?:_?id)?\s*[:=]\s*([^\s#]+)")
_PLACEHOLDER = re.compile(r"^(?:<.*>|\{\{.*\}\}|your[-_].*|changeme|placeholder|null|none|nil|~|"
                          r"true|false|\*+|-+|x+)$", re.I)
_SCAN_EXT = (".yaml", ".yml", ".json", ".ini", ".env", ".cfg", ".conf", ".txt", ".cmd", ".bat", ".ps1")


def check_config_secrets() -> list:
    """扫描 config/ 下将被打包的文件 → [(相对路径, 行号, 原因)]；非空即拒绝构建"""
    hits = []
    for p in sorted((ROOT / "config").rglob("*")):
        if not p.is_file() or p.suffix.lower() not in _SCAN_EXT:
            continue
        try:
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            continue
        tpl = ".example" in p.name          # 模板文件已公开，只拦"命名式"密钥特征
        for i, line in enumerate(lines, 1):
            if _NAME_SECRET.search(line):
                hits.append((p.relative_to(ROOT).as_posix(), i, "命中真实密钥/私有代理特征"))
                continue
            m = _KV_SECRET.search(line)
            if m and not tpl:
                _val = m.group(1).strip().strip("\"'")
                # ★空值不是密钥：`live_confirm_token: ""`（空确认令牌）不能因此拒绝构建
                if _val and not _PLACEHOLDER.match(_val):
                    hits.append((p.relative_to(ROOT).as_posix(), i, "密钥类字段存在非占位符取值"))
    return hits


def main():
    hits = check_config_secrets()
    if hits:
        print("[build] ✗ 拒绝构建：config/ 含疑似真实密钥，而 EXE 会整目录打包并公开分发：")
        for rel, ln, why in hits:
            print(f"        {rel}:{ln}  {why}")
        print("        处置：把取值改为占位符（参考同名 .example），或把密钥移出仓库。")
        return 2
    print(f"[build] config 密钥扫描通过（{len(hits)} 命中）")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile",
        "--name", "QuantDeck",
        "--add-data", f"ui_v2{SEP}ui_v2",
        "--add-data", f"deck{SEP}deck",
        "--add-data", f"config{SEP}config",
        # 数据获取模块排除（运行时按需用 Python 环境获取；deck 核心不依赖）
        "--exclude-module", "akshare",
        "--exclude-module", "tushare",
        "--exclude-module", "baostock",
        "--exclude-module", "matplotlib",
        "--exclude-module", "backtrader",
        "--exclude-module", "vectorbt",
        "--exclude-module", "quantstats",
        "--exclude-module", "IPython",
        "--exclude-module", "jupyter",
        "--exclude-module", "pytest",
        # 显式收集内部包（namespace/动态 import 兜底）
        "--collect-submodules", "factors",
        "--collect-submodules", "strategy",
        "--collect-submodules", "risk",
        "--collect-submodules", "backtest",
        "--collect-submodules", "etf",
        "--collect-submodules", "validation",
        str(ROOT / "launcher.py"),
    ]
    print("[build] " + " ".join(cmd))
    subprocess.check_call(cmd, cwd=str(ROOT))
    out = ROOT / "dist" / "QuantDeck.exe"
    print(f"[build] 完成 -> {out}  ({out.stat().st_size / 1e6:.1f} MB)" if out.exists() else "[build] 失败：未找到产物")


if __name__ == "__main__":
    main()
