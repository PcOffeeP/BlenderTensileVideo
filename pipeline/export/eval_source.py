"""Read-only, single-source adapter. Encoded-media checks require actual decode evidence."""

import itertools
import json
import subprocess
from fractions import Fraction
from pathlib import Path

from pipeline.engines.mechanics import Motion
from pipeline.engines.schedule import observation_frames
from pipeline.gates.anti_leakage import check_source
from pipeline.gates.telemetry_audit import check_variant
from pipeline.schema.parameters import require
from pipeline.schema.samplers import eval_pairs

from .packager import curve_rows, decode_table, records
from .streaming import sample_indices, target


def decoded_pts(s, probe):
    """Use ffprobe presentation timestamps in decode output order. Never sort or interpolate."""
    streams = probe["streams"]
    require(len(streams) == 1, "one video stream required")
    stream = streams[0]
    require(
        (stream["width"], stream["height"]) == s.imaging.resolution
        and stream["codec_name"] == "h264"
        and Fraction(stream["avg_frame_rate"]) == s.imaging.fps,
        "encoded media mismatch",
    )
    require(abs(float(stream["duration"]) - s.timeline.duration_s) <= 1e-5, "encoded duration mismatch")
    return decode_table(s, [row["best_effort_timestamp_time"] for row in probe["frames"]])


def probe_video(s, path):
    path = Path(path).resolve(strict=True)
    require(path.name == s.source_id + ".mp4", "source filename")
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v",
            "-show_frames",
            "-show_entries",
            "stream=codec_name,width,height,avg_frame_rate,duration:frame=best_effort_timestamp_time",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    require(not proc.stderr.strip(), "video decode errors")
    return decoded_pts(s, json.loads(proc.stdout))


def assemble(s, pts, *, roi, neck_ratios, evidence):
    """Produce in-memory rows for technical review. Never authorizes publication."""
    check_source(s, "eval")
    pts = decode_table(s, pts)
    m = Motion(s)
    matched = sorted({p.end_frame for p in eval_pairs() if s.source_id in (p.positive, p.negative)})
    cuts = observation_frames(m, matched)
    meta, row, entry = records(s, pts, cuts=cuts, roi=roi, neck_ratios=neck_ratios)
    require(
        "first_disconnected_frame" in evidence and evidence["first_disconnected_frame"] == m.post,
        "connectivity time",
    )
    if s.archetype == "A07":
        require(
            evidence.get("min_layer_gap", 0) > 0
            and evidence.get("opening_px", 0) >= 3
            and evidence.get("penetration") is False,
            "layer opening or penetration",
        )
    if s.archetype in ("A07", "A09", "A10", "A11"):
        for cut in matched or [cuts[-1]]:
            check_variant(s, evidence, sample_indices(cut, m.fps))
    curves = list(curve_rows(pts, [frame.sample for frame in m.frames()]))
    if m.post is not None:
        require(
            curves[m.post]["nominal_load_norm"] == 0 and curves[m.post - 1]["nominal_load_norm"] > 0,
            "load/rupture time",
        )
    if m.peak is not None:
        require(entry["t_necking_start"] == pts[m.peak], "measured neck/force peak mismatch")
    meta["assumptions"] = [
        "Normalized geometry and qualitative load; no calibrated force units.",
        "Elastic recovery and fragment impulses are authored settings.",
    ]
    meta["unknowns"] = ["First visually discernible separation pending encoded-video review."]
    meta["observations"] = {
        "min_neck_ratio": min(neck_ratios[: m.post]),
        "first_disconnected_frame": evidence.get("first_disconnected_frame"),
    }
    return meta, row, entry, curves


def verify_downstream(entry, pts, sampler, derive):
    """Inject the real DEC-009 functions without importing or modifying the downstream repo."""
    require(
        len(pts) == entry["total_frames"] and all(a < b for a, b in itertools.pairwise(pts)),
        "timestamp table",
    )
    lookup = {t: i for i, t in enumerate(pts)}
    checks = 0
    for end in entry["eval_sample_t_ends"]:
        require(end in lookup, "unknown cutoff")
        idx = lookup[end]
        chosen = sampler(idx, entry["fps"], total_k=16, recent_k=4, recent_window_sec=2.0)
        require(chosen == sample_indices(idx, entry["fps"]), "downstream sampling mismatch")
        times = [pts[j] for j in chosen]
        require(derive(entry, end, times) == target(entry, end, times), "downstream target mismatch")
        checks += 1
    require(checks > 0, "empty cut set")
    return checks
