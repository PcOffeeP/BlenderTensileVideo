"""Decode review evidence without loading an entire sequence into memory."""

import subprocess
from contextlib import contextmanager
from pathlib import Path

from pipeline.engines.mechanics import Motion
from pipeline.schema.parameters import require

from .streaming import sample_indices


def review_frames(source, pair_cuts=()):
    """Show the actual 12+4 stream at a matched cut or the final frame for singletons."""
    end = max(pair_cuts, default=source.total_frames - 1)
    require(0 <= end < source.total_frames, "review cut")
    return sample_indices(end, source.imaging.fps)


def contact_sheet(source, movie, path, indices):
    """Render a 4x4 sheet from the MP4. Preserve source aspect and decoded order."""
    from PIL import Image, ImageDraw

    require(len(indices) == 16 and indices == sorted(set(indices)), "contact frames")
    require(0 <= indices[0] and indices[-1] < source.total_frames, "contact range")
    width, height = source.imaging.resolution
    w, h = (288, 216) if width > height else (144, 288)
    require(w * height == h * width, "review aspect")
    select = "+".join(f"eq(n\\,{i})" for i in indices)
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(movie), "-vf", f"select={select},scale={w}:{h}",
        "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ])
    chunk = 3 * w * h
    require(len(raw) == 16 * chunk, "contact sheet decoding")
    sheet = Image.new("RGB", (4 * w, 4 * (h + 22)), "#132332")
    draw = ImageDraw.Draw(sheet)
    for k, i in enumerate(indices):
        x, y = (k % 4) * w, (k // 4) * (h + 22)
        sheet.paste(Image.frombytes("RGB", (w, h), raw[k * chunk:(k + 1) * chunk]), (x, y))
        label = f"F{i:04d}   {i/source.imaging.fps:.3f} s"
        draw.text((x + 8, y + h + 4), label, fill="#ecf1f3")
    sheet.save(path, quality=94)


def block_ssim(x, y):
    """Mean luminance SSIM over complete, non-overlapping 8x8 windows."""
    import numpy as np

    h, w = x.shape
    require(x.shape == y.shape and min(h, w) >= 8, "pair size")

    def blocks(a):
        return a[:h // 8 * 8, :w // 8 * 8].astype(np.float64).reshape(h // 8, 8, w // 8, 8)

    def avg(a):
        return a.mean((1, 3))

    a, b = blocks(x), blocks(y)
    u, v = avg(a), avg(b)
    numerator = (2 * u * v + 6.5025) * (2 * (avg(a * b) - u * v) + 58.5225)
    denominator = (u*u + v*v + 6.5025) * (avg(a*a) + avg(b*b) - u*u - v*v + 58.5225)
    return float(np.mean(numerator / denominator))


@contextmanager
def _decoder(video, start):
    select = f"select=eq(n\\,0)+gte(n\\,{start})"
    with subprocess.Popen([
        "ffmpeg", "-v", "error", "-i", str(video), "-vf", select,
        "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ], stdout=subprocess.PIPE) as proc:
        try:
            yield proc.stdout
            require(not proc.stdout.read(1) and proc.wait() == 0, "pair decode")
        finally:
            proc.stdout.close()


def pair_pixels(pair, sources, directory):
    """Measure fixed scene regions. Peak selection never depends on passing a threshold."""
    import numpy as np

    a, b = sources[pair.positive], sources[pair.negative]
    w, h = a.imaging.resolution
    require(a.imaging.resolution == b.imaging.resolution and a.total_frames == b.total_frames, "pair")
    m = Motion(a)
    start = m.post if m.post is not None else m.onset
    require(start is not None and 0 < start < a.total_frames, "pair event")
    # Keep both jaw faces in the grip/anomaly tests. For failure location, peeling and
    # fragmentation, use the coupon and free space up to one specimen width on either side.
    half = 112
    if pair.head in ("site", "界面分离", "爆炸性断裂"):
        half = 48 if a.camera.framing == "完整机架" and w > 400 else 72
    x0, x1 = w // 2 - half, w // 2 + half
    y0, y1 = 0, h
    if a.camera.framing == "完整机架" and w > 400:
        y0, y1 = h // 2 - 112, h // 2 + 192
    roi = (slice(y0, y1), slice(x0, x1))

    def path(source):
        return Path(directory) / (source.source_id + ".mp4")

    def read(fp):
        raw = fp.read(w * h)
        require(len(raw) == w * h, "truncated pair")
        return np.frombuffer(raw, np.uint8).reshape(h, w)

    best = -1
    with _decoder(path(a), start) as first, _decoder(path(b), start) as second:
        initial = block_ssim(read(first), read(second))
        for index in range(start, a.total_frames):
            left, right = read(first)[roi], read(second)[roi]
            changed = int((np.abs(left.astype(np.int16) - right) >= 40).sum())
            if changed > best:
                best, peak, quality = changed, index, block_ssim(left, right)
    return dict(first_ssim=initial, roi_peak_ssim=quality, changed_pixels_ge40=best), dict(
        roi=[x0, y0, x1, y1], peak_frame=peak, search_start=start
    )


def check_semantics(motion, pts, meta, timeline):
    """Rebuild the expected record from the plan, independently of saved labels and cuts."""
    from math import ceil

    from pipeline.engines.schedule import observation_frames
    from pipeline.gates.telemetry_audit import check_variant
    from pipeline.schema.samplers import eval_pairs

    from .packager import _records_from_spans

    s = motion.s
    matched = [p.end_frame for p in eval_pairs() if s.source_id in (p.positive, p.negative)]
    cuts = observation_frames(motion, matched)
    spans = []
    if s.positive("A14"):
        start, stop = motion.post - ceil(0.6 * motion.fps), motion.post + 4 * motion.fps + 1
        spans.append([pts[start], pts[stop]])
    ratios = [f.neck_ratio for f in motion.frames()]
    expected, row, planned = _records_from_spans(s, pts, cuts, spans, ratios, False)
    for key in ("expected_labels", "first_event_frame", "first_event_sec", "dual_region_evidence",
                "secondary_coverage_archetypes", "diagnostic_group"):
        require(meta.get(key) == expected.get(key), "candidate metadata drift: " + key)
    require(timeline == planned, "candidate timeline drift")
    obs = meta["observations"]
    require(obs["first_disconnected_frame"] == motion.post, "connectivity drift")
    if s.archetype in ("A07", "A09", "A10", "A11"):
        for cut in matched or [cuts[-1]]:
            check_variant(s, obs, sample_indices(cut, motion.fps))
    return row


def verify_source(source, folder, sampler, derive):
    """Check media, clock, curve and the candidate label contract against the renderer plan."""
    import csv
    import hashlib
    import json
    from dataclasses import asdict

    from .eval_source import probe_video, verify_downstream
    from .packager import curve_rows
    from .pilot import check_projected_gap

    root = Path(folder)
    name = source.source_id
    movie = root / "videos" / (name + ".mp4")
    meta = json.loads((root / "metadata" / (name + ".json")).read_bytes())
    timeline = json.loads((root / "timelines" / (name + ".json")).read_bytes())
    require(meta["configuration"] == json.loads(json.dumps(asdict(source))), "plan mismatch")
    require(timeline["source_id"] == name, "wrong timeline")
    require(timeline["curve_path"] == f"curves/{name}.csv", "curve path")
    require(hashlib.sha256(movie.read_bytes()).hexdigest() == meta["video_sha256"], "movie digest")
    require(timeline["fold_assignment"] == {f"fold_{k}": "virtual_eval" for k in range(3)}, "fold")
    pts = probe_video(source, movie)
    motion = Motion(source)
    with (root / timeline["curve_path"]).open(newline="") as file:
        expected = curve_rows(pts, [f.sample for f in motion.frames()])
        for row, original in zip(csv.DictReader(file), expected, strict=True):
            require(row == {k: str(v) for k, v in original.items()}, "curve drift")
    if source.post.machine_stop_rule == "延迟续行停止":
        check_projected_gap(meta["observations"])
    require(verify_downstream(timeline, pts, sampler, derive) == meta["decoded_cut_checks"], "cut count")
    labels = check_semantics(motion, pts, meta, timeline)
    return pts, meta, timeline, labels


def candidate_package(root, sampler, derive):
    """Assemble a review-only index after inspecting the sources. No release or downstream copy."""
    import csv
    import hashlib
    import json

    from generator.export_video_labels import TAG_COLUMNS
    from pipeline.gates.anti_leakage import check_source, pair_record
    from pipeline.schema.samplers import build_eval_plan, eval_pairs

    root = Path(root)
    plan = build_eval_plan()
    pairs = eval_pairs()
    sources = {s.source_id: s for s in plan}
    require(len(sources) == 36 and len(pairs) == 17, "unexpected roster")
    for folder, ext in (("videos", "mp4"), ("curves", "csv"), ("metadata", "json"),
                        ("timelines", "json"), ("contacts", "jpg")):
        actual = {p.stem for p in (root / folder).glob("*." + ext)}
        require(actual == set(sources), "unexpected membership in " + folder)
    outputs = ["manifest.json", "eval_pairs.json", "streaming_timelines.jsonl",
               "labels.csv", "pair_measurements.json"]
    require(not any((root / name).exists() for name in outputs), "index exists")
    pts, timelines, labels, members = {}, {}, [], []
    for s in plan:
        check_source(s, "eval")
        n = s.source_id
        pts[n], meta, timelines[n], row = verify_source(s, root, sampler, derive)
        require(meta["visual_review"] == meta["label_review"] == "pending", "unexpected acceptance")
        require(bool(meta["observations"].get("decoded_review")), "missing encoded review")
        cuts = [p.end_frame for p in pairs if n in (p.positive, p.negative)]
        member = dict(
            id=n, video_path=row["video_path"], metadata_path=f"metadata/{n}.json",
            curve_path=timelines[n]["curve_path"], contact_sheet=f"contacts/{n}.jpg",
            contact_frames=review_frames(s, cuts), video_sha256=meta["video_sha256"],
            metadata_sha256=hashlib.sha256((root / "metadata" / (n+".json")).read_bytes()).hexdigest(),
            reference_source_id=None, real_source_ids=[], user_accepted=False, training_released=False,
            visual_review="pending", label_review="pending",
        )
        members.append(member)
        row["标注状态"] = "候选待审"
        row["标注备注"] = "按模拟时钟记录。画面观察见同名元数据。"
        for key, value in {
            "异常_爆炸性断裂": s.positive("A10"),
            "现象_颈缩": timelines[n]["t_necking_start"] is not None,
            "现象_界面分离": s.archetype == "A07",
            "现象_断后脱夹": s.archetype == "A12",
        }.items():
            row[key] = "是" if value else "否"
        if s.archetype == "A09":
            row["现象_开裂"] = "是" if s.positive("A09") else "否"
        labels.append(row)

    reports, records = {}, []
    for pair in pairs:
        metrics, details = pair_pixels(pair, sources, root / "videos")
        records.append(pair_record(pair, sources, timelines, pts, metrics))
        reports[pair.pair_id] = dict(**details, **metrics)
    manifest = dict(
        dataset="eval-virtual-v1", status="candidate_review_only", released=False,
        source_count=len(members), total_frames=sum(map(len, pts.values())), members=members,
    )
    for name, obj in (("manifest.json", manifest), ("eval_pairs.json", records),
                      ("pair_measurements.json", reports)):
        with (root / name).open("x", encoding="utf-8") as file:
            json.dump(obj, file, ensure_ascii=False, indent=2, allow_nan=False)
    with (root / "streaming_timelines.jsonl").open("x", encoding="utf-8") as file:
        for n in sorted(timelines):
            file.write(json.dumps(timelines[n], ensure_ascii=False, allow_nan=False) + "\n")
    with (root / "labels.csv").open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=TAG_COLUMNS)
        writer.writeheader()
        writer.writerows(labels)
    return manifest
