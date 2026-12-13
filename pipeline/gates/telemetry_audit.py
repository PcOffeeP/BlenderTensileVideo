"""Phase 1 contracts over measured evidence. Rendering supplies measurements in Phase 2."""

from math import isfinite

from pipeline.schema.parameters import require


def check_pair_pixels(first_ssim, roi_peak_ssim, changed_pixels_ge40):
    require(
        0.99 <= first_ssim <= 1
        and -1 <= roi_peak_ssim <= 0.985
        and type(changed_pixels_ge40) is int
        and changed_pixels_ge40 >= 800,
        "pair SSIM/ROI",
    )


def anomaly_spans(source, pts, measurements):
    """Collapse (occluded fraction, blur radius, in-frame fraction) to half-open spans."""
    require(len(pts) == len(measurements) == source.total_frames, "ROI frame count")
    expected = (
        source.imaging.occlusion.startswith("关键"),
        source.imaging.defocus_radius >= 12,
        max(map(abs, source.camera.offset_xy)) > 0.35,
    )
    observed = [False] * 3
    result = []
    start = None
    for i, (hidden, blur, visible) in enumerate(measurements):
        require(0 <= hidden <= 1 and 0 <= visible <= 1 and isfinite(blur) and blur >= 0, "ROI")
        flags = (hidden >= 0.65, blur >= 12, visible <= 0.35)
        observed = [x or y for x, y in zip(observed, flags)]
        hit = any(flags)
        if not source.positive("A14"):
            require(hidden == 0 and visible == 1 and blur < 12, "key ROI compromised")
            if source.archetype == "A14":
                require(blur == 0, "negative defocus")
        if hit and start is None:
            start = pts[i]
        elif not hit and start is not None:
            result.append((start, pts[i]))
            start = None
    if start is not None:
        result.append((start, source.timeline.duration_s))
    require(
        bool(result) == source.positive("A14") and tuple(observed) == expected,
        "missing or wrong A14 evidence",
    )
    return result


def check_variant(s, evidence, sampled_indices):
    """A09/A10/A11 evidence is measured over the video, hits at the target cut only."""
    pos, k = s.variant == "pos", s.archetype
    m = evidence
    if k == "A09":
        require(m["connected"], "A09 connectivity")
        if pos:
            require(m["opening_px"] >= 3 and 0.18 <= m["bridge_ratio"] <= 0.40, "A09 opening")
        else:
            require(m["opening_px"] == 0 and m["bridge_ratio"] == 1 and m["scratch_visible"], "scratch")
    elif k == "A10":
        require(m["free_shard_count"] == s.post.free_shard_count, "shard count")
        if pos:
            require(
                0 <= m["volume_error"] < 0.01
                and 0.6 <= m["visible_moving_fraction"] <= 1
                and m["suspended_count"] == 0,
                "fragmentation",
            )
        else:
            require(m["snap_or_broom_visible"], "A10 negative")
    elif k == "A11":
        require(m["connected"], "A11 connectivity")
        if pos:
            require(m["slip"] >= 0.35 * s.fixture.embed_length and 0 <= m["pre_strain"] < 0.02, "slip")
        else:
            require(
                0 <= m["max_grip_slip"] < 1e-4
                and m["pre_strain"] >= 0.12
                and m["local_neck_ratio"] >= 0.96,
                "clamping",
            )
    if k == "A07" or (pos and k in ("A09", "A10", "A11")):
        window = sampled_indices[-4:] if k == "A11" else sampled_indices
        require(set(window).intersection(m["visible_frames"]), "12+4 evidence miss")
