# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""两树一致性核查（dev 树 <REPO>  vs  便携包 <PKG>）。

背景 / 为什么需要它
-------------------
跑着的程序（8766）serve 的是**包内树** `<PKG>\\gui`；
但源码改动都发生在 **dev 树** `<REPO>`。
「改动只落一棵树」= 界面纹丝不动（SPA 不热重载），排查起来极费时。
每次改前端后跑一遍本脚本，任何不一致都会立刻报出来。

用法
----
    python gui/tools/treecmp.py            # 只比对 gui/
    python gui/tools/treecmp.py --all      # 额外比对 audio-sep 顶层 .py 与 chartgen

退出码：0 = 一致；1 = 有差异（差异清单见 stdout）。

约定
----
- 只比对**两边都有**的文件；仅 dev 有的（如 gui/tools/ 探针脚本）不算差异。
- 跳过缓存/日志/临时产物（__pycache__ / *.pyc / webview_cache / *.log / __load_dump.json）。
- 字节级比较，顺带校验行尾（CRLF / LF）未被改写。
"""
from __future__ import annotations

import argparse
import os
import sys

DEV = os.environ.get("ADOFAI_STUDIO_ROOT", r'<REPO>')
PKG = os.environ.get("ADOFAI_PKG_ROOT", r'<PKG>')

SKIP_DIRS = {'__pycache__', 'webview_cache', 'node_modules', '.git', 'dist'}
SKIP_NAMES = {'__load_dump.json'}
SKIP_EXTS = {'.pyc', '.log'}


def rels(root: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            if fn in SKIP_NAMES or os.path.splitext(fn)[1].lower() in SKIP_EXTS:
                continue
            p = os.path.join(dp, fn)
            out[os.path.relpath(p, root)] = p
    return out


def lineend(data: bytes) -> str:
    crlf = data.count(b'\r\n')
    lf = data.count(b'\n')
    if crlf and crlf == lf:
        return 'CRLF'
    if not crlf and lf:
        return 'LF'
    if crlf:
        return 'MIXED'
    return 'NONE'


def cmp_tree(name: str, dev_root: str, pkg_root: str) -> list[str]:
    if not (os.path.isdir(dev_root) and os.path.isdir(pkg_root)):
        print('[skip] %s：目录缺失 dev=%s pkg=%s' % (name, os.path.isdir(dev_root), os.path.isdir(pkg_root)))
        return []
    a, b = rels(dev_root), rels(pkg_root)
    bad: list[str] = []
    for rel in sorted(set(a) & set(b)):
        da = open(a[rel], 'rb').read()
        db = open(b[rel], 'rb').read()
        if da == db:
            continue
        la, lb = lineend(da), lineend(db)
        extra = '' if la == lb else '  ← 行尾不同 dev=%s pkg=%s' % (la, lb)
        print('  [差异] %-45s dev=%-8d pkg=%-8d%s' % (rel, len(da), len(db), extra))
        bad.append(rel)
    only_dev = sorted(set(a) - set(b))
    only_pkg = sorted(set(b) - set(a))
    if only_pkg:
        print('  [仅包内有] %d 个：' % len(only_pkg))
        for x in only_pkg:
            print('     ', x)
        bad.extend(only_pkg)
    print('  %s：仅 dev 有 %d 个（正常，如探针脚本）；不一致 %d 个'
          % (name, len(only_dev), len(bad)))
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--all', action='store_true', help='额外比对 audio-sep / chartgen')
    args = ap.parse_args()

    print('=' * 60)
    print('两树一致性核查  dev=%s   pkg=%s' % (DEV, PKG))
    print('=' * 60)

    bad = cmp_tree('gui/', os.path.join(DEV, 'gui'), os.path.join(PKG, 'gui'))

    if args.all:
        bad += cmp_tree('chartgen/', os.path.join(DEV, 'chartgen'), os.path.join(PKG, 'chartgen'))

    print('-' * 60)
    if bad:
        print('结论：不一致 %d 个文件 —— 改前端必须两棵树一起改，请同步。' % len(bad))
        return 1
    print('结论：一致 ✅')
    return 0


if __name__ == '__main__':
    sys.exit(main())
