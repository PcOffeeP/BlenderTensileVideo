"""Build records in memory. Publication and downstream sealing are separate operations."""

import itertools
from dataclasses import asdict
from math import isfinite

from generator.export_video_labels import annotation_row
from pipeline.engines.mechanics import first_event
from pipeline.gates.telemetry_audit import anomaly_spans
from pipeline.schema.parameters import require

from .streaming import reserved_truth, sample_indices, target

OBSERVATIONS = ("time_sec", "jaw_displacement", "gauge_strain", "nominal_load_norm")


def curve_prefix(rows, end):
    require(isfinite(end) and end >= 0, "cutoff")
    return [tuple(float(row[key]) for key in OBSERVATIONS) for row in rows if float(row["time_sec"]) <= end]


def curve_rows(pts, samples):
    """Join integer-indexed (jaw, gauge, load, audit regime) measurements to decoded PTS."""
    require(len(samples) == len(pts) > 0, "curve length")
    for idx, (time, sample) in enumerate(zip(pts, samples)):
        jaw, gauge, load, regime = sample
        require(
            all(map(isfinite, (time, jaw, gauge, load)))
            and 0 <= load <= 1
            and 0 <= time
            and (not idx or pts[idx - 1] < time),
            "curve values",
        )
        yield {
            "frame_idx": idx,
            "time_sec": time,
            "jaw_displacement": jaw,
            "gauge_strain": gauge,
            "nominal_load_norm": load,
            "curve_regime": regime,
        }


def decode_table(source, timestamps):
    pts = tuple(map(float, timestamps))
    require(
        len(pts) == source.total_frames
        and pts[0] == 0
        and all(a < b for a, b in itertools.pairwise(pts))
        and all(abs(t * source.imaging.fps - i) <= 1e-4 for i, t in enumerate(pts)),
        "decoded PTS",
    )
    return pts


def records(s, timestamps, *, cuts, roi, neck_ratios, dual_region_evidence=False):
    """Return upstream metadata, the legacy 28-column row and the streaming timeline."""
    s.validate()
    pts = decode_table(s, timestamps)
    count = s.total_frames
    require(cuts and all(type(i) is int and 0 <= i < count for i in cuts), "cuts")
    spans = anomaly_spans(s, pts, roi)
    return _records_from_spans(s, pts, cuts, spans, neck_ratios, dual_region_evidence)


def _records_from_spans(s, pts, cuts, spans, neck_ratios, dual_region_evidence):
    """Format records for comparison or for export after the caller validates ROI telemetry."""
    fps, count = s.imaging.fps, s.total_frames
    t, e = s.timeline, s.fracture
    post = None if t.final_separation_s is None else round(t.final_separation_s * fps)
    pre = None if post is None else post - 1
    # Quantize once. Independent rounding of two half-frame ties can stretch E8 by one.
    if post is not None:
        onset_frame = post - e.progression_frames
    else:
        onset_frame = None if t.first_crack_s is None else round(t.first_crack_s * fps)
    onset_frame = first_event(s, onset_frame)
    onset = None if onset_frame is None else pts[onset_frame]
    require(onset is None or onset > t.load_start_s, "onset before loading after quantization")
    require(len(neck_ratios) == count, "neck count")
    neck = None
    for i, ratio in enumerate(neck_ratios[:post]):
        require(0 < ratio <= 1, "local neck ratio")
        if ratio <= 0.85 and neck is None and s.loading.strain_distribution == "局部集中":
            neck = pts[i]
    if s.archetype == "A01":
        require(neck is not None and neck < pts[pre], "A01 warning")
    if s.archetype == "A03" or (s.archetype == "A13" and s.material.family == "高分子"):
        require(min(neck_ratios[:post]) >= 0.96, "uniform stretch")
    labels = {
        "材料类别": s.material.family,
        "断裂结果": e.outcome,
        "单一主要破坏类别": e.mechanism,
        "断裂位置": e.site_class,
        "夹持异常": "未夹紧" if s.positive("A11") else "无",
        "拍摄异常": "视频异常" if spans else "无",
    }
    metadata = {
        "configuration": asdict(s),
        "expected_labels": labels,
        "first_event_frame": onset_frame,
        "first_event_sec": onset,
        "secondary_coverage_archetypes": ["A03", "A13"]
        if s.archetype == "A11" and s.variant == "neg"
        else [],
        "dual_region_evidence": dual_region_evidence,
        "visual_review": "pending",
        "label_review": "pending",
        "independent_review": "pending",
    }
    if s.archetype == "A09":
        metadata["diagnostic_group"] = "crack_not_yet_fractured_stress"
    elif s.source_id in ("veval_v1_site_film_root", "veval_v1_cer_snap_rod"):
        metadata["diagnostic_group"] = "single_source_coverage"
    event = None if post is None else {"frame_1_based": post + 1, "time_s": pts[post]}
    width, height = s.imaging.resolution
    row = annotation_row(
        {"id": s.source_id, "video_path": f"videos/{s.source_id}.mp4"},
        metadata,
        labels,
        {"width": width, "height": height, "fps": fps, "frames": count, "duration_s": t.duration_s},
        event,
    )
    mode = e.mechanism
    if mode == "半脆半韧断裂" and not dual_region_evidence:
        mode = "无法判断"
    if mode in ("爆炸性断裂", "界面脱粘"):
        mode = "脆性断裂"  # These templates also model a brittle main break.
    if post is None:
        mode = "无法判断"
    delam = s.archetype == "A07"
    timeline = {
        "source_id": s.source_id,
        "archetype": s.archetype,
        "variant": s.variant,
        "fold_assignment": {f"fold_{k}": "virtual_" + s.pool for k in range(3)},
        "material_type": row["材料类型"],
        "fps": fps,
        "total_frames": count,
        "duration_sec": t.duration_s,
        "source_state": row["断裂状态"],
        "fracture_frame_pre": pre,
        "fracture_frame_post": post,
        "t_frac_pre": None if pre is None else pts[pre],
        "t_frac_post": None if post is None else pts[post],
        "authoritative_mode": mode,
        "authoritative_site": row["断裂位置"] if post is not None else "无法判断",
        "is_composite": s.material.family == "复材",
        "has_delamination": delam,
        "t_necking_start": neck,
        "delamination_start_sec": onset if delam else None,
        "video_anomaly_spans": spans,
        "fracture_window_unjudgeable": post is not None
        and any(a <= pts[post] and b > pts[pre] for a, b in spans),
        "video_anomaly_unknown_spans": [],
        "source_video_anomaly_unknown": False,
        "source_video_anomaly_unlocalized": False,
        "has_unclamped": s.positive("A11"),
        "unclamped_start_sec": onset if s.positive("A11") else None,
        "has_explosive_fracture": s.positive("A10"),
        "explosive_start_sec": pts[post] if s.positive("A10") else None,
        "has_partial_crack": s.positive("A09"),
        "crack_start_sec": onset if s.positive("A09") else None,
        "curve_path": f"curves/{s.source_id}.csv",
        "timestamp_source": "ffprobe_best_effort_timestamp_time",
        "eval_sample_t_ends": [pts[i] for i in cuts],
    }
    return metadata, row, timeline


def truth_at(entry, pts, frame, head):
    end = pts[frame]
    values = target(entry, end, [pts[i] for i in sample_indices(frame, entry["fps"])])
    if head in ("site", "mode", "state"):
        return values["head_" + head]
    flags = dict(zip(("视频异常", "界面分离"), values["head_aux"]))
    flags.update(reserved_truth(entry, end))
    return "是" if flags[head] else "否"
