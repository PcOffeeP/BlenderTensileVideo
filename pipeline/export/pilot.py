"""Encode and audit isolated pilots. Source names, media and timing are never inferred from glob order."""

import csv
import hashlib
import json
import subprocess
from dataclasses import asdict
from math import ceil, isfinite
from pathlib import Path

from pipeline.engines.mechanics import Motion
from pipeline.schema.parameters import require
from pipeline.engines.schedule import schedule, slow_prefix

from .eval_source import assemble, probe_video, verify_downstream


def frame_plan(s, capture):
    """Return left/right indices and blend fraction; never interpolate an event."""
    indices = capture["render_indices"]
    require(capture["id"] == s.source_id and indices and indices[0] == 0, "source or first frame")
    require(indices == sorted(set(indices)) and indices[-1] < s.total_frames, "frame order")
    m = Motion(s)
    stop = capture["static_start"]
    if "configuration" in capture:
        require(capture["configuration"] == json.loads(json.dumps(asdict(s))), "configuration changed")
    if s.archetype not in ("A11", "A12", "A14"):
        if stop is not None:
            require(m.post is not None and not s.positive("A10"), "unsafe static tail")
            require(stop >= m.post + ceil(m.fps * s.post.motion_damping), "moving tail")
        scheduled = schedule(m, capture["projected_scale"], settled_from=stop).indices
        expected = [i for i in scheduled if i == 0 or i > m.start]
        if slow_prefix(m):
            expected.insert(1, m.start)
        require(indices == expected, "unverified render schedule")
    require(indices[-1] == (s.total_frames - 1 if stop is None else stop), "missing tail")
    require(stop is None or stop > max(m.stop, m.post or 0), "premature hold")
    if stop is not None and stop < s.total_frames - 1:
        if s.archetype == "A12":
            require(stop > m.post + 5, "tail precedes release")
            poses = capture.get("poses", {})
            last = poses.get(str(s.total_frames - 1))
            require(last and -0.92 < last[2][3] < -0.48, "missing landing")
            require(all(poses.get(str(i)) == last for i in range(stop, s.total_frames)), "moving tail")
        if s.archetype == "A14":
            require(stop > m.post + 4 * m.fps, "anomaly still active")
    start = min(t for t in (m.onset, m.peak, m.post, m.stop) if t is not None)
    dynamic = max(0, start - 3 * m.fps)
    for a, b in zip(indices, indices[1:]):
        if b > a + 1 and b > m.start + 1:
            require(slow_prefix(m) and b <= dynamic and b - a <= 10, "unsafe blend")
        for i in range(a, b):
            yield a, b, 0.0 if i <= m.start else (i - a) / (b - a)
    for _ in range(indices[-1], s.total_frames):
        yield indices[-1], indices[-1], 0.0


def encode(s, frames, dest):
    """Pillow is needed only for encoding. Verify the resulting MP4 by decoding the entire file."""
    from PIL import Image

    frames, dest = Path(frames), Path(dest)
    capture = json.loads((frames / "capture.json").read_text())
    plan = list(frame_plan(s, capture))
    width, height = s.imaging.resolution
    path = dest / "videos" / (s.source_id + ".mp4")
    path.parent.mkdir(parents=True, exist_ok=True)
    require(not path.exists(), "video exists")
    cmd = [
        "ffmpeg", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(s.imaging.fps), "-i", "pipe:0",
        "-an", "-c:v", "libx264", "-threads", "4", "-preset", "medium",
        "-crf", str(s.imaging.crf_and_noise[0]), "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(path),
    ]

    def read(index):
        with Image.open(frames / f"{index:05d}.png") as im:
            require(im.size == (width, height) and im.mode == "RGB", "PNG format")
            return im.copy()

    prev = None
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        with proc.stdin:
            for a, b, factor in plan:
                if prev != a:
                    left = right if prev is not None else read(a)
                    right = read(b) if a != b else left
                    raw = left.tobytes()
                    prev = a
                proc.stdin.write(Image.blend(left, right, factor).tobytes() if factor else raw)
        require(proc.wait() == 0, "encoding failed")
    return probe_video(s, path)


def check_projected_gap(measurements):
    gap = measurements.get("terminal_gap_px")
    require(type(gap) in (float, int) and isfinite(gap) and gap >= 2.0, "missing projected gap")
    return gap


def inspect_pilot(s, frames, dest, sampler, derive, *, visible_frames=()):
    """Run after inspecting decoded images. Supply observed slip frames explicitly."""
    frames, dest = Path(frames), Path(dest)
    capture = json.loads((frames / "capture.json").read_text())
    list(frame_plan(s, capture))
    video = dest / "videos" / (s.source_id + ".mp4")
    pts = probe_video(s, video)
    m = Motion(s)
    rows = capture["rows"]
    require(len(rows) == len(pts), "capture length")
    disconnected = next((i for i, r in enumerate(rows) if not r[4]), None)
    evidence = {"first_disconnected_frame": disconnected}
    stats = capture.get("measurements", {})
    if s.post.machine_stop_rule == "延迟续行停止":
        evidence["terminal_gap_px"] = check_projected_gap(stats)
    if s.archetype in ("A07", "A09", "A10"):
        evidence.update({k: v for k, v in stats.items() if k != "open_frames"})
        evidence["visible_frames"] = list(visible_frames)
        require(all(0 <= i < len(pts) for i in visible_frames), "invalid observation")
        if s.archetype == "A09":
            evidence["connected"] = all(r[4] for r in rows)
            if s.variant == "neg":
                evidence.update(opening_px=0, bridge_ratio=1.0, scratch_visible=bool(visible_frames))
            else:
                require(set(visible_frames) <= set(stats["open_frames"]), "bridge not yet visible")
        elif s.archetype == "A10":
            require(all(i >= m.post for i in visible_frames), "pre-break shard observation")
            if s.variant == "neg":
                evidence.update(free_shard_count=0, snap_or_broom_visible=bool(visible_frames))
        else:
            require(all(i >= m.onset for i in visible_frames), "pre-event observation")
    if s.archetype == "A11":
        f = m.frame(m.stop)
        visible_frames = tuple(visible_frames)
        if s.positive("A11"):
            require(all(m.onset <= i < len(pts) for i in visible_frames), "visibility frame")
        evidence.update(
            connected=all(r[4] for r in rows),
            slip=f.slip,
            pre_strain=f.strain,
            max_grip_slip=f.slip,
            local_neck_ratio=f.neck_ratio,
            visible_frames=list(visible_frames),
        )
    meta, row, timeline, curves = assemble(
        s, pts, roi=[r[:3] for r in rows], neck_ratios=[r[3] for r in rows], evidence=evidence
    )
    count = verify_downstream(timeline, pts, sampler, derive)
    meta["capture"] = {k: v for k, v in capture.items() if k not in ("rows", "poses", "measurements", "configuration")}
    meta["capture"]["interpolation"] = "linear RGB for slow loading; hold idle and settled frames"
    meta["observations"].update(evidence)
    meta["decoded_cut_checks"] = count
    meta["video_sha256"] = hashlib.sha256(video.read_bytes()).hexdigest()
    meta["use"] = "pilot_review_only"
    if s.archetype == "A12":
        meta["observations"]["release_frame"] = m.post + 5
        meta["observations"]["renderable_marks"] = 10
        meta["capture"]["bullet_world_matrices"] = capture["poses"]
    for folder in ("metadata", "curves", "timelines"):
        (dest / folder).mkdir(parents=True, exist_ok=True)
    with (dest / "curves" / (s.source_id + ".csv")).open("x", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(curves[0]))
        writer.writeheader()
        writer.writerows(curves)
    for folder, record in (("metadata", meta), ("timelines", timeline)):
        with (dest / folder / (s.source_id + ".json")).open("x") as fp:
            json.dump(record, fp, allow_nan=False, ensure_ascii=False, indent=2)
    return row, timeline, count
