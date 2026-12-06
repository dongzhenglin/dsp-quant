# -*- coding: utf-8 -*-
"""scripts/audit_preflight.py — 发布前体检（把「手工发布清单」变成可执行脚本）。

为什么需要：GitHub 维护手册里的发布前检查一直是人工做的（历史上出过「网盘提取码被推进
公开仓库」= 数据泄露事故）。人工清单会漏、会忘；本脚本把它跑成一条命令，并给出可复算结论。

单一事实来源：① 的密钥规则直接复用 scripts/build_exe.py 的 _NAME_SECRET / _KV_SECRET /
_PLACEHOLDER（构建 EXE 时的守卫），本脚本把它从「只扫 config/」扩到全仓。

检查项：
  ① 真实密钥 / 私有代理地址（复用 build_exe 规则；占位符/代码/URL 查询参数/规则定义行自动放行）
  ② 网盘链接与提取码（历史事故类型）
  ③ 本机用户名路径（C:/Users/<非 Administrator>）
  ④ 配置模板齐套：config/* <-> *.example（例外写进 EXCEPTIONS 并给理由）
  ⑤ .gitignore 必备条目
  ⑥ 体积守卫：仓库内 >50MB 的文件
  ⑦ 索引级：直接解析 .git/index（本机无 git 也能跑）—— 公开仓库实际会发布哪些文件、
     合计多大、是否混入敏感路径或超大文件（这是「会不会泄密」的最终判据）

用法：
    python scripts/audit_preflight.py                  # 只读体检；发现可判失败项 exit 1
    python scripts/audit_preflight.py --json out.json
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import struct
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except Exception:                                               # noqa: BLE001
        pass

BASE = Path(__file__).resolve().parent.parent

SKIP_DIRS = {
    '.git', '.venv', 'node_modules', '__pycache__', '.pnpm-store',
    'backups', 'updates', 'dist', 'build', 'data', 'output', 'logs', 'report',
    '_tmp', '_sh', '_scan', '_verify', 'vendor', '.pytest_cache', 'harness',
}
SCAN_EXT = {'.py', '.md', '.yaml', '.yml', '.json', '.ini', '.cfg', '.conf', '.txt',
            '.cmd', '.bat', '.ps1', '.js', '.mjs', '.html', '.css', '.toml', '.example',
            '.spec', '.gitignore', '.npmrc', '.env'}

# ④ 的例外（必须给理由）
EXCEPTIONS = {
    'data_schema.yaml': '字段名规范（无密钥、与环境无关）；data/schema_registry.py 只读该文件且无 .example 回退 ⇒ 必须原样随包发布（2026-10-06 轮 6 登记）',
}

GITIGNORE_REQUIRED = [
    'config/params.yaml', 'config/notify.yaml', '.credentials.yaml',
    'node_modules', 'data/cache', '*.db', 'logs/', 'output/', 'backups/',
]

# ⑦ 索引级：不许出现在公开发布面里的路径特征
INDEX_FORBIDDEN = [
    'config/params.yaml', 'config/notify.yaml', 'harness/home/.credentials.yaml',
    'node_modules/', 'data/cache/', 'output/', 'logs/', 'backups/',
]

# ① 自动放行：值看起来是「代码 / 占位符 / 文档示例」而非真实凭据
_PLACE_EXTRA = re.compile(r'[<>\u3008\u3009]|your[-_]|\u4f60\u7684|xxx+|\.\.\.|\u2026|\{\{|\$\{|^[*\-]+$', re.I)
_CODEISH = re.compile(r'[(){}$%!]|\bor\b|\.get\(|\bos\.|\bcfg\.|->|re\.compile|\bsys\.|\benv\b')
_TYPENAME = {'str', 'int', 'float', 'bool', 'dict', 'list', 'tuple', 'None', 'true', 'false'}


def _load_build_exe():
    spec = importlib.util.spec_from_file_location('_bx', BASE / 'scripts' / 'build_exe.py')
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:                                               # noqa: BLE001
        return None
    return mod


def _iter_files():
    for p in BASE.rglob('*'):
        if not p.is_file():
            continue
        rel = p.relative_to(BASE)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if p.suffix.lower() in SCAN_EXT or p.name in ('.gitignore', '.npmrc'):
            yield p, rel


def _is_docish(line: str) -> bool:
    return ('re.compile(' in line) or ('duckdns|datahubco' in line)


def scan_text(mod) -> dict:
    netdisk = re.compile(r'提取码|pan\.baidu\.com|pan\.quark\.cn|夸克网盘|aliyundrive|123pan|weiyun\.com')
    userpath = re.compile(r'[CD]:[\\/]Users[\\/](?!(?:Administrator|Public|Default|<|\$)[^\\/]*)', re.I)
    hex32 = re.compile(r'\b[0-9a-fA-F]{32}\b')
    out = {'secret': [], 'netdisk': [], 'userpath': [], 'hex32': [], 'scanned': 0, 'docish': 0}
    for p, rel in _iter_files():
        try:
            text = p.read_text(encoding='utf-8', errors='ignore')
        except Exception:                                           # noqa: BLE001
            continue
        out['scanned'] += 1
        for i, line in enumerate(text.splitlines(), 1):
            if mod is not None:
                m0 = mod._NAME_SECRET.search(line)
                m1 = None if m0 else mod._KV_SECRET.search(line)
                if m0 or m1:
                    if _is_docish(line):
                        out['docish'] += 1
                    elif m1 is not None:
                        val = (m1.group(1) or '').strip().strip(chr(34) + chr(39))
                        before = line[max(0, m1.start() - 1):m1.start()]
                        if before in ('?', '&'):
                            out['docish'] += 1
                        elif (val in _TYPENAME or _PLACE_EXTRA.search(val)
                              or mod._PLACEHOLDER.match(val) or _CODEISH.search(val)):
                            out['docish'] += 1
                        else:
                            out['secret'].append((rel.as_posix(), i, 'KV_SECRET'))
                    elif _PLACE_EXTRA.search(line[max(0, m0.start() - 40):m0.end() + 40]):
                        out['docish'] += 1
                    else:
                        out['secret'].append((rel.as_posix(), i, 'NAME_SECRET'))
            if netdisk.search(line):
                out['netdisk'].append((rel.as_posix(), i))
            if userpath.search(line):
                out['userpath'].append((rel.as_posix(), i))
            if hex32.search(line):
                out['hex32'].append((rel.as_posix(), i))
    return out

def check_templates() -> list:
    cfg = BASE / 'config'
    if not cfg.exists():
        return [('config/', 'config/ 目录不存在')]
    names = {p.name for p in cfg.iterdir() if p.is_file()}
    issues = []
    for n in sorted(names):
        if n.endswith('.example') or n in EXCEPTIONS:
            continue
        if (n + '.example') not in names:
            issues.append(('config/' + n, '缺同名 .example 模板'))
    for n in sorted(names):
        if n.endswith('.example') and (n[:-len('.example')] not in names):
            issues.append(('config/' + n, '孤儿模板：没有对应实体配置'))
    return issues


def check_gitignore() -> list:
    gi = BASE / '.gitignore'
    if not gi.exists():
        return [('.gitignore', '文件不存在')]
    text = gi.read_text(encoding='utf-8', errors='ignore')
    return [(pat, '.gitignore 缺该条目') for pat in GITIGNORE_REQUIRED if pat not in text]


def check_big_files(limit_mb: int = 50) -> list:
    hits = []
    for p in BASE.rglob('*'):
        if not p.is_file():
            continue
        rel = p.relative_to(BASE)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        if sz > limit_mb * 1048576:
            hits.append((rel.as_posix(), '%.1f MB' % (sz / 1048576)))
    return hits


def check_git_index() -> dict:
    idx = BASE / '.git' / 'index'
    if not idx.exists():
        return {'ok': False, 'reason': '.git/index 不存在'}
    data = idx.read_bytes()
    if data[:4] != b'DIRC':
        return {'ok': False, 'reason': '不是 DIRC 索引'}
    ver, n = struct.unpack('>II', data[4:12])
    pos, entries = 12, []
    for _ in range(n):
        start = pos
        fields = struct.unpack('>10I', data[pos:pos + 40])
        size = fields[9]
        pos += 62
        end = data.index(b'\x00', pos)
        name = data[pos:end].decode('utf-8', 'replace')
        pos = end + 1
        pos += (-(pos - start)) % 8
        entries.append((name, size))
    bad = [(nm, sz) for nm, sz in entries
           if any(f in nm for f in INDEX_FORBIDDEN) and not nm.endswith('.example')]
    big = [(nm, sz) for nm, sz in entries if sz > 100 * 1048576]
    return {'ok': True, 'version': ver, 'n': len(entries),
            'bytes': sum(s for _, s in entries), 'forbidden': bad, 'big': big,
            'largest': sorted(entries, key=lambda e: -e[1])[:5]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='发布前体检（只读）')
    ap.add_argument('--json', help='把结果另存为 JSON')
    ap.add_argument('--limit-mb', type=int, default=50, help='体积守卫阈值（默认 50MB）')
    a = ap.parse_args(argv)
    mod = _load_build_exe()
    if mod is None:
        print('警告：无法加载 scripts/build_exe.py 的密钥规则 —— ① 跳过（其余检查继续）')
    scan = scan_text(mod)
    # 自排除：本工具自身就在描述这些特征（提取码/网盘/密钥规则）
    self_name = 'scripts/audit_preflight.py'
    scan['netdisk'] = [r for r in scan['netdisk'] if r[0] != self_name]
    scan['secret'] = [r for r in scan['secret'] if r[0] != self_name]
    tpl = check_templates()
    gi = check_gitignore()
    big = check_big_files(a.limit_mb)
    ix = check_git_index()
    ix_bad = 1 if not ix.get('ok') else (len(ix.get('forbidden') or []) + len(ix.get('big') or []))
    fails = (len(scan['secret']) + len(scan['netdisk']) + len(scan['userpath'])
             + len(tpl) + len(gi) + len(big) + ix_bad)

    print('=' * 78)
    print('发布前体检 · %s' % BASE)
    print('=' * 78)
    print('扫描文本文件 %d 个（已排除数据/依赖/历史快照/会话区）；文档示例/规则定义行 %d 条自动放行'
          % (scan['scanned'], scan['docish']))

    def _dump(title, rows, show=8):
        print('')
        print('%s  命中 %d' % (title, len(rows)))
        for r in rows[:show]:
            print('    - ' + '  '.join(str(x) for x in r))
        if len(rows) > show:
            print('    … 其余 %d 条见 --json' % (len(rows) - show))

    _dump('① 真实密钥 / 私有代理地址', scan['secret'])
    _dump('② 网盘链接 / 提取码', scan['netdisk'])
    _dump('③ 本机用户名路径', scan['userpath'])
    _dump('④ 配置模板齐套', tpl)
    _dump('⑤ .gitignore 必备条目', gi)
    _dump('⑥ 体积守卫（>%dMB）' % a.limit_mb, big)
    print('')
    if ix.get('ok'):
        print('⑦ 索引级（公开仓库实际发布面）：%d 个文件 / %.1f MB；敏感路径 %d、>100MB %d'
              % (ix['n'], ix['bytes'] / 1048576, len(ix['forbidden']), len(ix['big'])))
        for nm, sz in (ix['forbidden'] or [])[:8]:
            print('    - 不该发布: %s' % nm)
        for nm, sz in (ix['largest'] or [])[:3]:
            print('    · 最大文件: %10d B  %s' % (sz, nm))
    else:
        print('⑦ 索引级：跳过（%s）' % ix.get('reason'))
    print('')
    print('INFO 32 位十六进制串（不判失败）：%d 处' % len(scan['hex32']))
    print('结论：%s' % ('✅ 通过（无可判失败项）' if fails == 0 else '❌ %d 项需处置' % fails))
    if a.json:
        Path(a.json).write_text(json.dumps({'scan': scan, 'templates': tpl, 'gitignore': gi,
                                            'big': big, 'index': ix, 'fails': fails},
                                           ensure_ascii=False, indent=1), encoding='utf-8')
        print('JSON -> %s' % a.json)
    return 0 if fails == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())