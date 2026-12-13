"""Offline DEC-009 parity checks for fully localized synthetic sources only."""

import itertools
from math import isfinite

from pipeline.schema.parameters import require


def sample_indices(end, fps):
    require(type(end) is int and end >= 0 and fps in (24, 25, 30), "invalid cutoff")
    if end < 16:
        return list(range(end + 1))

    def uniform(first, last, n):
        return [first + (i * (last - first) + (n - 1) // 2) // (n - 1) for i in range(n)]

    start = end - 2 * fps
    if start < 12:
        return uniform(0, end, 16)
    return uniform(0, start - 1, 12) + uniform(start, end, 4)


def target(entry, end, times):
    require(
        isfinite(end)
        and times
        and all(0 <= t <= end for t in times)
        and all(a < b for a, b in itertools.pairwise(times)),
        "invalid prefix",
    )
    pre, post = entry["t_frac_pre"], entry["t_frac_post"]
    spans = entry["video_anomaly_spans"]
    hits = [any(a <= t < b for a, b in spans) for t in times]
    anomaly = any(hits[-4:]) or sum(hits) * 2 >= len(hits)
    state = "未断裂"
    if post is not None and end > pre:
        hidden = entry["fracture_window_unjudgeable"] and any(
            a <= min(end, post) and b > pre for a, b in spans
        )
        state = "发生断裂" if end >= post and not hidden else "无法判断"
    neck = entry["t_necking_start"]
    warning = state == "未断裂" and neck is not None and end >= neck
    mode = site = "无法判断"
    if warning or state == "发生断裂":
        site = entry["authoritative_site"]
        mode = "韧性断裂" if warning else entry["authoritative_mode"]
    onset = entry["delamination_start_sec"]
    return {
        "head_state": state,
        "head_mode": mode,
        "head_site": site,
        "head_aux": [int(anomaly), int(onset is not None and end >= onset)],
        "aux_mask": [1, int(entry["is_composite"])],
        "is_pre_fracture_warning": warning,
    }


def reserved_truth(entry, end):
    """Ground truth only. The v1 classifier has no such outputs."""
    return {
        head: int(entry[key] is not None and end >= entry[key])
        for head, key in (
            ("未夹紧", "unclamped_start_sec"),
            ("爆炸性断裂", "explosive_start_sec"),
            ("开裂", "crack_start_sec"),
        )
    }
