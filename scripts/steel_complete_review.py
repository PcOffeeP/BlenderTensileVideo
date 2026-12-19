"""Paired-camera review movies and checks on the final H.264 frames."""

import argparse
import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steel_complete as take

FPS, COUNT, EVENT = take.FPS, take.COUNT, take.EVENT
THEME = {"A": "#61E0C0", "B": "#FFBF71", "C": "#97BBFF"}
BG, PANEL, WHITE, LIGHT, MUTED = "#0D161F", "#172532", "#F4F7FA", "#C3D0DC", "#96AFC1"
FONTS = {
    "regular": ("Hiragino Sans GB.ttc", 0),
    "bold": ("Hiragino Sans GB.ttc", 2),
    "num": ("HelveticaNeue.ttc", 10),
    "heavy": ("HelveticaNeue.ttc", 1),
    "fixed": ("Menlo.ttc", 0),
}


@lru_cache(maxsize=32)
def face(size, style):
    from PIL import ImageFont

    filename, index = FONTS[style]
    return ImageFont.truetype(str(Path("/System/Library/Fonts") / filename), size, index=index)


def text(draw, x, y, value, size, color=WHITE, style="regular", anchor="lm"):
    draw.text((x, y), value, font=face(size, style), fill=color, anchor=anchor)


def phase(key, i, first):
    if i < take.START:
        return "初始夹持"
    if key == "A":
        if i < EVENT:
            return "稳定加载"
        if i < EVENT + 12:
            return "瞬间打滑"
        return "重新受力" if i < take.STOP else "保持张力"
    if key == "C" and EVENT - 1 <= i < EVENT + 13:
        return "侧向回弹"
    if i < EVENT:
        if i < first:
            return "开始加载"
        return "逐渐滑移"
    return "完全脱出" if i < take.STOP else "停机观察"


def overview(key, job):
    from PIL import Image, ImageDraw

    color = THEME[key]
    im = Image.new("RGB", (1920, 1080), BG)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((34, 25, 100, 91), radius=13, fill=color)
    text(d, 67, 57, key, 42, BG, "heavy", "mm")
    text(d, 130, 57, take.NAMES[key], 42, WHITE, "bold")
    section = "Q235B  平直钢板     12.5 × 4 mm" if key != "C" else "Q235B  偏心薄钢带     5 × 1.6 mm"
    text(d, 1175, 57, section, 26, LIGHT, "regular", "rm")
    d.line((1448, 34, 1448, 82), fill="#384D5D", width=2)
    text(d, 1485, 58, "演示时间", 25, MUTED)
    text(d, 1880, 58, "/  12 s", 28, MUTED, "num", "rm")
    d.rounded_rectangle((782, 727, 1887, 1047), radius=17, fill=PANEL)
    d.line((1133, 756, 1133, 1014), fill="#364B5C", width=1)
    text(d, 806, 769, "模拟载荷" if key != "C" else "上夹切向力的轴向分量", 24, LIGHT)
    text(d, 806, 914, "相对位移" if key != "C" else "侧向偏移", 23, MUTED)
    title = "载荷随时间变化" if key != "C" else "切向力轴向分量随时间变化"
    text(d, 1170, 770, title, 24, LIGHT, "bold")
    text(d, 1853, 770, "kN" if key != "C" else "N", 23, MUTED, "num", "rm")
    ceiling = {"A": 12, "B": 6, "C": 40}[key]
    for j in range(3):
        y = 977 - 77 * j
        d.line((1225, y, 1840, y), fill="#3A5264", width=1)
        text(d, 1206, y, str(ceiling * j // 2), 21, MUTED, "num", "rm")
    for t in range(0, 13, 2):
        x = 1225 + round(615 * t / 12)
        d.line((x, 978, x, 983), fill="#607787", width=2)
        text(d, x, 1007, str(t), 21, MUTED, "num", "mm")
    text(d, 1867, 1006, "s", 21, MUTED, "num", "mm")
    with np.load(job / "motion.npz") as file:
        h = dict(file)
    first = json.loads((job / "event.json").read_text())["first_over_002mm_frame"]
    force = np.maximum(h["force"], 0) * (1000 if key == "C" else 1)
    if np.max(force) > ceiling:
        raise ValueError("Clipped chart")
    chart = [(1225 + i * 615 / COUNT, round(977 - 154 * f / ceiling, 4)) for i, f in enumerate(force)]
    return im, h, force, chart, first


def frame(key, base, i, pair):
    import cv2
    from PIL import Image, ImageDraw

    layout, h, force, chart, first = base
    im = layout.copy()
    # Both film windows are fixed crops from their respective rendered cameras.
    full, detail = pair
    for pic, rect, wh in [
        (full[:, 300:1140], (34, 116), (724, 932)),
        (detail[100:868], (782, 116), (1106, 590)),
    ]:
        resized = cv2.resize(pic, wh, interpolation=cv2.INTER_AREA)
        im.paste(Image.fromarray(cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)), rect)
    d = ImageDraw.Draw(im, "RGBA")
    for x, label in [(55, "全景"), (803, "上夹口特写")]:
        w = 24 * len(label) + 36
        d.rounded_rectangle((x, 137, x + w, 183), radius=9, fill=(9, 20, 30, 192))
        text(d, x + w / 2, 160, label, 23, WHITE, "regular", "mm")
    color = THEME[key]
    d.rounded_rectangle((1235, 34, 1413, 82), radius=24, fill=PANEL)
    d.ellipse((1255, 52, 1267, 64), fill=color)
    text(d, 1280, 58, phase(key, i, first), 24, color, "bold")
    text(d, 1768, 57, f"{i / FPS:.2f}", 35, WHITE, "fixed", "rm")
    text(d, 805, 836, f"{force[i]:.2f}", 66, color, "heavy")
    text(d, 1100, 847, "kN" if key != "C" else "N", 32, LIGHT, "num", "rm")
    gap = h["gap"][i]
    lateral = h["face"][i, 7, 0]
    value = lateral if key == "C" else gap - h["gap"][0]
    text(d, 806, 957, f"{0 if abs(value) < 0.0005 else value:.3f} mm", 26, WHITE, "num")
    text(d, 1110, 914, "脱出净距" if gap >= 0 else "夹入余量", 23, MUTED, "regular", "rm")
    text(d, 1110, 957, f"{abs(gap):.3f} mm", 26, WHITE, "num", "rm")
    text(d, 806, 1011, "准静态模拟" if key != "C" else "偏心释放模拟", 20, MUTED)
    if i:
        d.line(chart[: i + 1], fill=color, width=4, joint="curve")
    x, y = chart[i]
    d.line((x, 813, x, 980), fill=color + "72", width=2)
    d.ellipse((x - 11, y - 11, x + 11, y + 11), fill=color + "38")
    d.ellipse((x - 6, y - 6, x + 6, y + 6), fill=color)
    return im


def probe(movie, size, count=COUNT):
    from pipeline.verify import probe_mp4_stream

    info = probe_mp4_stream(movie)
    if (
        (info["width"], info["height"]) != size
        or info["nb_frames"] != count
        or info["codec_name"] != "h264"
    ):
        raise ValueError(f"Bad movie {movie}")
    np.testing.assert_allclose(info.pop("pts_table"), np.arange(count) / FPS, atol=1.0e-6, rtol=0)
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(movie), "-f", "null", "-"], check=True)
    return dict(info, fps=FPS, duration_s=count / FPS, sha256=take.sha256_file(movie))


def locate(frame, templates, close):
    import cv2

    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    if close:
        band = np.flatnonzero(g[712:872, 620:790].mean(1) < 58) + 712
        lip = np.flatnonzero(g[190:680, 1230:1330].mean(1) < 50) + 190
        if not (39 <= len(band) <= 64 and 4 <= len(lip) <= 36):
            raise ValueError(f"Unclear marker or die edge {len(band)} {len(lip)}")
        y = int(band.mean())
        width = np.flatnonzero(g[y - 6 : y + 6].mean(0) < 55)
        if len(width) < 450:
            raise ValueError("Missing surface stripe")
        return [band.mean(), lip.mean(), np.median(width)]
    if not templates:
        templates.extend((g[930:1020, 630:810].copy(), g[62:170, 620:820].copy()))
    ys = []
    for src, mark in zip((g[865:, 570:880], g[:230, 570:880]), templates):
        _, score, _, (_, y) = cv2.minMaxLoc(cv2.matchTemplate(src, mark, cv2.TM_CCOEFF_NORMED))
        if score < 0.92:
            raise ValueError(f"Lost grip texture {score}")
        ys.append(y)
    return ys


def image_report(key, values):
    lo, hi, mark, lip, x = values.T
    gap = mark - lip
    before = EVENT - 1
    jump = gap[EVENT] - gap[before]
    if np.ptp(lo) > 1 or np.max(abs(np.diff(hi))) > 4:
        raise ValueError("Sudden jaw motion in full view")
    if key == "A" and (
        jump < 45 or np.ptp(gap[EVENT:]) > 3 or mark[EVENT] - mark[-1] < 5 or np.ptp(gap[:EVENT]) > 3
    ):
        raise ValueError("Missing visible slip or regrip")
    if key == "B" and (
        jump < 27 or np.ptp(mark[EVENT:]) > 2 or gap[-1] - gap[EVENT] < 90 or gap[before] - gap[0] < 180
    ):
        raise ValueError("Missing continuing clearance")
    if key != "C" and mark[EVENT] - mark[before] < 4:
        raise ValueError("No visible recoil in the strip")
    if key == "C" and (x[before] - x[EVENT + 4] < 140 or x[-1] - x.min() < 6 or np.ptp(x[-20:]) > 2):
        raise ValueError("Missing lateral recoil or settling")
    return {
        "bottom_range_px": float(np.ptp(lo)),
        "max_upper_step_px": float(abs(np.diff(hi)).max()),
        "ink_step_down_px": mark[EVENT] - mark[before],
        "relative_step_px": jump,
        "relative_range_after_px": float(np.ptp(gap[EVENT:])),
        "stripe_lateral_range_px": float(np.ptp(x)),
    }


def cameras(root, key):
    job = root / "jobs" / key
    measurements = []
    provenance = {}
    for view in ("clean", "detail"):
        movie = root / "release" / view / (key + ".mp4")
        binding = json.loads((job / (view + ".json")).read_text())
        if binding["video_sha256"] != take.sha256_file(movie) or any(
            take.sha256_file(job / n) != h for n, h in binding["inputs"].items()
        ):
            raise ValueError("Stale camera inputs or movie")
        provenance[view] = binding
        measurements.append(np.load(job / (view + ".npy")))
    geometry = json.loads((job / "geometry.json").read_text())
    if geometry["frames"] != COUNT or any(
        take.sha256_file(job / n) != h for n, h in geometry["inputs"].items()
    ):
        raise ValueError("Stale geometry check")
    verified = np.load(job / "geometry.npy")
    for record in measurements:
        np.testing.assert_allclose(record, verified, atol=0.0001, rtol=0)
    return provenance, geometry


def no_slip(job, camera):
    """Measure optical drift using the same camera and force-matched bar."""
    import cv2

    reference = json.loads((job / "locked.json").read_text())
    inputs = reference["inputs"]
    if reference["camera"] != camera or any(take.sha256_file(job / n) != h for n, h in inputs.items()):
        raise ValueError("Stale no-slip reference")
    frames = [0, EVENT - 1, EVENT, EVENT + 5, COUNT - 1]
    track = []
    lateral = []
    for i in frames:
        name = f"locked_check/frame_{i:04d}.png"
        if name not in inputs:
            raise ValueError("Missing no-slip keyframe")
        mark, lip, x = locate(cv2.imread(str(job / name)), [], True)
        lateral.append(x)
        track.append(mark - lip)
    if np.ptp(track) > 3 or np.ptp(lateral) > 2:
        raise ValueError("Optical drift without slip")
    return {
        "reference_frames": frames,
        "no_slip_range_px": float(np.ptp(track)),
        "no_slip_lateral_range_px": float(np.ptp(lateral)),
        "reference_sha256": take.sha256_file(job / "locked.json"),
    }


def unlabelled(folder, key):
    # Two 1:1 crops from the two fixed cameras. A narrow divider keeps
    # the material edges distinct. No curve, caption or model labels.
    dest = folder / "paired"
    dest.mkdir(exist_ok=True)
    name = key + ".mp4"
    x = 176 if key == "C" else 124
    filters = (
        "[0:v]crop=824:1080:308:0,pad=832:1080:0:0:color=0x0d161f[full];"
        f"[1:v]crop=1088:1080:{x}:0[macro];[full][macro]hstack=inputs=2[v]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(folder / "clean" / name),
            "-i",
            str(folder / "detail" / name),
            "-filter_complex",
            filters,
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-crf",
            "15",
            "-preset",
            "fast",
            "-threads",
            "4",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(dest / (key + ".partial.mp4")),
        ],
        check=True,
    )
    (dest / (key + ".partial.mp4")).replace(dest / name)


def encode(movie, inputs, layout):
    import cv2

    stage = movie.with_suffix(".partial.mp4")
    streams = [cv2.VideoCapture(str(p)) for p in inputs]
    cmd = [
        "ffmpeg",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        "1920x1080",
        "-framerate",
        str(FPS),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-crf",
        "15",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(stage),
    ]
    try:
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as writer:
            for i in range(COUNT):
                frames = []
                for cap in streams:
                    ok, bgr = cap.read()
                    if not ok:
                        raise ValueError(f"Missing frame {i}")
                    frames.append(bgr)
                writer.stdin.write(layout(i, frames).tobytes())
            writer.stdin.close()
            if writer.wait():
                raise ValueError("FFmpeg failed")
    finally:
        for cap in streams:
            cap.release()
    stage.replace(movie)


def parallel_frame(roots, i, frames):
    import cv2
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (1920, 1080), BG)
    d = ImageDraw.Draw(im)
    for j, key in enumerate(take.NAMES):
        h, first = roots[key]
        x = 36 + 624 * j
        color = THEME[key]
        d.rounded_rectangle((x, 30, x + 61, 91), radius=12, fill=color)
        text(d, x + 30, 60, key, 39, BG, "heavy", "mm")
        text(d, x + 83, 60, take.NAMES[key], 32, WHITE, "bold")
        text(d, x + 600, 61, phase(key, i, first), 23, color, "bold", "rm")
        left = 335 if key == "C" else 370
        roi = frames[j][40:1050, left : left + 750]
        rgb = cv2.cvtColor(cv2.resize(roi, (600, 808), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
        im.paste(Image.fromarray(rgb), (x, 114))
        gap = h["gap"][i]
        label, value = {
            "A": ("模拟载荷", f"{h['force'][i]:.2f} kN"),
            "B": ("夹入余量" if gap < 0 else "脱出净距", f"{abs(gap):.3f} mm"),
            "C": ("侧向偏移", f"{round(float(h['face'][i, 7, 0]), 3) + 0.0:.3f} mm"),
        }[key]
        text(d, x, 963, label, 25, LIGHT)
        text(d, x + 600, 963, value, 32, color, "num", "rm")
    text(d, 36, 1030, "演示时间", 23, MUTED)
    text(d, 1884, 1031, f"{i / FPS:5.2f} / 12 s", 25, LIGHT, "fixed", "rm")
    pos = lambda n: 168 + round(n * 1488 / COUNT)
    d.line((168, 1031, 1656, 1031), fill="#3A5264", width=4)
    d.line((168, 1031, pos(i), 1031), fill=LIGHT, width=4)
    d.line((pos(EVENT), 1019, pos(EVENT), 1043), fill=WHITE, width=3)
    d.ellipse((pos(i) - 7, 1024, pos(i) + 7, 1038), fill=WHITE)
    return im


def parallel(root):
    folder = root / "release"
    inputs = []
    refs = {}
    states = {}
    for key in take.NAMES:
        shot = folder / "detail" / (key + ".mp4")
        info = json.loads(shot.with_suffix(".json").read_text())
        cameras(root, key)
        job = root / "jobs" / key
        if info["sha256"] != take.sha256_file(shot):
            raise ValueError("Stale macro film")
        with np.load(job / "motion.npz") as data:
            states[key] = (dict(data), info["event"]["first_over_002mm_frame"])
        refs[str(shot.relative_to(folder))] = info["sha256"]
        inputs.append(shot)
    movie = folder / "compare.mp4"
    encode(movie, inputs, lambda i, frames: parallel_frame(states, i, frames))
    meta = probe(movie, (1920, 1080))
    meta.update(
        view="三工况同步特写",
        release_s=EVENT / FPS,
        inputs=refs,
        scope="A、B、C 三个独立工况的上夹口同步特写，演示时间。C 的倍率和截面不同。",
    )
    movie.with_suffix(".json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")


def compose(root, key):
    job = root / "jobs" / key
    release = root / "release"
    movie = release / (key + ".mp4")
    cameras_meta, geometry = cameras(root, key)
    base = overview(key, job)
    h = base[1]
    take.validate(key, h)
    templates, track = [], []

    def panel(i, pair):
        track.append(locate(pair[0], templates, False) + locate(pair[1], templates, True))
        return frame(key, base, i, pair)

    encode(movie, [release / v / (key + ".mp4") for v in ("clean", "detail")], panel)
    track = np.array(track)
    np.savetxt(
        job / "tracking.csv", track, delimiter=",", fmt="%.3f", header="lower_y,upper_y,mark_y,lip_y,mark_x"
    )
    checks = image_report(key, track)
    checks.update(no_slip(job, cameras_meta["detail"]["camera"]))
    event = json.loads((job / "event.json").read_text())
    params = take.SampleSpec.from_json(job / "studio.json")
    ms = params.experiment.material_specimen
    trial = key == "C"
    shared = {
        "sample_id": params.sample_id,
        "title": take.NAMES[key],
        "event": event,
        "geometry": geometry,
        "signal": "上夹切向冲量 Z 分量的负时间导数，非负部分，画面单位 N"
        if trial
        else "等效模型牵引，画面单位 kN",
        "model_limits": "线弹性、质量缩放和阻尼。施加上端横向偏置并按设定时刻撤去侧向约束。"
        if trial
        else "准静态分支切换。未求解真实齿面接触、局部塑性和惯性。",
        "interpretation": "0.02 mm 为相对轴向位移的记录阈值。8 秒为主要动作时刻。三条均无断裂帧。",
        "tracking_sha256": take.sha256_file(job / "tracking.csv"),
        "source_notes": "初始上端偏置 1.65 mm，释放侧向约束。沿用 OpenCourant 历史，显示上夹切向力轴向分量。"
        if trial
        else "平直板。CalculiX 线弹性单位解与等效滑移定律，机架和上夹具分别取 120、24 kN/mm。",
        "limits": "演示时间不代表真实速度。夹紧条件未标定，未断裂。仅供视觉复核。",
        "shape_mm": [ms.free_length_mm, ms.width_mm, ms.thickness_mm],
        "embed_mm": {"A": 16, "B": 2, "C": 3}[key],
        "frame_origin": 0,
        "motion_start_s": take.START / FPS,
        "release_s": EVENT / FPS,
        "stop_s": take.STOP / FPS,
        "camera_checks": checks,
        "human_visual": "待确认",
        "human_labels": "待确认",
        "scope": "独立重制，未收录",
    }
    unlabelled(release, key)
    for view in ("clean", "detail", "paired", "review"):
        target = movie if view == "review" else release / view / (key + ".mp4")
        info = probe(target, (1920, 1080) if view in ("paired", "review") else take.SIZE)
        binding = cameras_meta if view in ("paired", "review") else cameras_meta[view]
        meta = dict(shared, view=view, provenance=binding, **info)
        target.with_suffix(".json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    print(key, checks, flush=True)


def combine(root, version=""):
    folder = root / "release" / version
    for key in take.NAMES:
        info = json.loads((folder / (key + ".json")).read_text())
        if info["sha256"] != take.sha256_file(folder / (key + ".mp4")):
            raise ValueError("Stale review movie")
    parts = root / (version + "playlist.txt")
    parts.write_text(
        "".join("file '" + str((folder / (k + ".mp4")).relative_to(root)) + "'\n" for k in take.NAMES)
    )
    out = folder / "ABC.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "1",
            "-i",
            str(parts),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(out),
        ],
        check=True,
    )
    info = probe(out, (1920, 1080), 3 * COUNT)
    info.update(
        view="无标注双机位" if version else "连播对照",
        segments=[
            {
                "movie": k + ".mp4",
                "start_s": i * COUNT / FPS,
                "event_s": (i * COUNT + EVENT) / FPS,
                "sha256": take.sha256_file(folder / (k + ".mp4")),
            }
            for i, k in enumerate(take.NAMES)
        ],
    )
    out.with_suffix(".json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("keys", nargs="?", default="ABC")
    args = parser.parse_args()
    for key in args.keys:
        compose(args.root, key)
    if args.keys == "ABC":
        parallel(args.root)
        combine(args.root)
        combine(args.root, "paired")
