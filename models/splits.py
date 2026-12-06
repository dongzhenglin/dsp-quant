# -*- coding: utf-8 -*-
r"""models/splits.py — 防泄漏时间切分（Purged K-Fold / CPCV）

═══ 为什么（2026-11-28，Qbot 评审 P0）═══
Qbot 的 LSTM 示例用 `train_test_split`（随机切分）——对时序是**泄漏**：测试期样本会进入训练。
本仓 `validation/walk_forward.py` 已有因子级 walk-forward，但模型训练需要**通用切分器**：
  · `purged_splits(n, n_splits, purge, embargo)`：连续测试块；训练集剔除测试块两侧 `purge`/`embargo`；
  · `cpcv_splits(n, n_groups, n_test_groups, purge)`：组合式（CSCV）切分，供 PBO/稳健性复核。
两者都只按**时间顺序**切，绝不随机打乱。
"""
from __future__ import annotations

import itertools


def purged_splits(n: int, n_splits: int = 5, purge: int = 5, embargo: int = 5):
    """返回 [(train_idx, test_idx)]；测试块连续、训练集剔除两侧 purge/embargo。"""
    n = int(n)
    k = int(n_splits)
    if n < k * 2:
        raise ValueError("样本太短：n=%d < 2*n_splits=%d" % (n, 2 * k))
    size = n // k
    out = []
    for i in range(k):
        te0 = i * size
        te1 = n if i == k - 1 else (i + 1) * size
        test = list(range(te0, te1))
        lo = max(0, te0 - int(purge))
        hi = min(n, te1 + int(embargo))
        train = [j for j in range(0, lo)] + [j for j in range(hi, n)]
        if train:
            out.append((train, test))
    return out


def cpcv_splits(n: int, n_groups: int = 6, n_test_groups: int = 2, purge: int = 5):
    """组合式切分：从 n_groups 个连续块中任选 n_test_groups 块做测试，其余训练（剔除 purge 邻域）。"""
    n, g, t = int(n), int(n_groups), int(n_test_groups)
    if g < 2 or t < 1 or t >= g:
        raise ValueError("需要 2 <= n_groups 且 1 <= n_test_groups < n_groups")
    size = n // g
    blocks = [list(range(i * size, n if i == g - 1 else (i + 1) * size)) for i in range(g)]
    out = []
    for combo in itertools.combinations(range(g), t):
        test = sorted(j for b in combo for j in blocks[b])
        ts = set(test)
        banned = set()
        for j in ts:
            for d in range(1, int(purge) + 1):
                banned.add(j - d)
                banned.add(j + d)
        train = [j for j in range(n) if j not in ts and j not in banned]
        if train:
            out.append((train, test))
    return out
