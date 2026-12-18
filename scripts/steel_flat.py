"""Flat A11 trials. Displacement-controlled equilibria, not a transient contact solver."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from steel_single_end import Case, composition, verify, FRAMES
from pipeline.spec.definitions import SolverConfig
from pipeline.timeline.scheduler import sha256_file, write_curve_csv

FRAME_K = 120.0  # kN/mm
GRIP_K = 24.0  # effective upper grip, seating and joints, uncalibrated
DEPTH = {"a": 16, "b": 2}
STATIC = 10.5
KINETIC = 2.8
WEAKEN = 0.06
DRAG = 5.0
LAST = 0.24
AT = 60


def deck(grip_k):
    """1 kN unit solution. Tie only axial DOFs at top, allow Poisson contraction."""
    lines = ["*HEADING", "Flat steel with two axial springs, mm and N", "*NODE"]
    for k in range(25):
        for j in range(3):
            for i in range(5):
                n = 1 + 15 * k + 5 * j + i
                lines.append(f"{n},{(i - 2) * 3.125},{(j - 1) * 2.0},{k * 110 / 24:.9f}")
    lines += ["376,0.,0.,130.", "377,0.,0.,150.", "*ELEMENT,TYPE=C3D8I,ELSET=STEEL"]
    e = 0
    for k in range(24):
        for j in range(2):
            for i in range(4):
                n = 1 + 15 * k + 5 * j + i
                e += 1
                lines.append(",".join(map(str, [e] + [n + x for x in (0, 1, 6, 5, 15, 16, 21, 20)])))
    lines += [
        "*MATERIAL,NAME=FLAT",
        "*ELASTIC",
        "206000.,0.3",
        "*SOLID SECTION,ELSET=STEEL,MATERIAL=FLAT",
        "*ELEMENT,TYPE=SPRINGA,ELSET=GRIP",
        "193,368,376",
        "*ELEMENT,TYPE=SPRINGA,ELSET=FRAME",
        "194,376,377",
        "*SPRING,ELSET=GRIP",
        "",
        f"{1000 * grip_k:.4f}",
        "*SPRING,ELSET=FRAME",
        "",
        f"{1000 * FRAME_K:.4f}",
        "*NSET,NSET=BASE,GENERATE",
        "1,15,1",
        "*NSET,NSET=OUT,GENERATE",
        "1,377,1",
        "*BOUNDARY",
        "BASE,1,3",
        "376,1,2",
        "377,1,2",
    ]
    for n in range(361, 376):
        if n != 368:
            lines += ["*EQUATION", "2", f"{n},3,1.,368,3,-1."]
    return "\n".join(
        lines + ["*STEP", "*STATIC", "*CLOAD", "377,3,1000.", "*NODE PRINT,NSET=OUT", "U", "*END STEP", ""]
    )


def unit_solution(root, grip_k):
    ccx = shutil.which("ccx") or "/opt/miniconda3/envs/calculix/bin/ccx"
    name = f"unit{grip_k:g}"
    (root / f"{name}.inp").write_text(deck(grip_k))
    proc = subprocess.run(
        [ccx, name], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120
    )
    (root / f"{name}.log").write_text(proc.stdout)
    if proc.returncode or "Job finished" not in proc.stdout:
        raise RuntimeError(proc.stdout[-1000:])
    text = (root / f"{name}.dat").read_text().split("for set OUT and time")[-1]
    result = np.loadtxt(text.splitlines()[1:])
    if not np.array_equal(result[:, 0], np.arange(1, 378)) or not np.isfinite(result).all():
        raise ValueError("Incomplete displacement field")
    z = result[:, 3]
    flex = np.diff([0, z[367], z[375], z[376]])
    if (
        np.max(abs(result[:15, 1:])) > 1e-8
        or np.ptp(z[360:375]) > 1e-6
        or not np.allclose(flex, [110 / 10300, 1 / grip_k, 1 / FRAME_K], rtol=0.01)
    ):
        raise ValueError(f"Bad compliance or constraints {flex}")
    return result[:375, 1:].reshape(25, 15, 3), flex


def equilibrium(key, drive, compliance):
    """Follow stable branches of D=s+C*F. At loss of stability take the next
    equilibrium at fixed drive, dissipating released energy. Monotone loading only."""
    if compliance <= 0 or drive[0] != 0 or np.min(np.diff(drive)) < -1e-10:
        raise ValueError("Expected positive compliance and monotone drive")
    slip = np.zeros_like(drive, dtype=float)
    if key == "a":
        peak = STATIC * compliance
        if compliance * (STATIC - KINETIC) <= WEAKEN:
            raise ValueError("No unstable A slip")
        # A slip-weakening tooth. At arrest recover static friction at the new location.
        hit = np.flatnonzero(drive > peak + 1e-10)
        if hit.size:
            slip[hit[0] :] = peak - compliance * KINETIC
            if (drive[-1] - slip[-1]) / compliance > STATIC + 1e-7:
                raise ValueError("Second slip outside this trial")
    elif key == "b":
        # Constant drag until the last bearing length, then linear loss of capacity.
        start = DEPTH[key] - LAST
        limit = start + compliance * DRAG
        slip = np.clip(drive - compliance * DRAG, 0, start)
        after = drive > limit + 1e-10
        if limit < DEPTH[key]:
            # Stable softening when the loading system is stiff enough.
            soft = (drive - limit) / (DEPTH[key] - limit)
            slip[after] = (start + LAST * soft)[after]
        else:
            slip[after] = drive[after]
        free = after & (drive >= DEPTH[key])
        slip[free] = drive[free]
    else:
        raise ValueError(key)
    return slip, (drive - slip) / compliance


def history(key, flex, locked=False):
    c = sum(flex)
    trigger = STATIC * c if key == "a" else DEPTH[key] - LAST + DRAG * c
    # Hold the last loaded equilibrium and the released one at essentially
    # identical actuator positions. The video does not resolve transient speeds.
    end = trigger + (6.4 * c if key == "a" else 0.92)
    drive = np.interp(np.arange(FRAMES), [5, AT, AT + 1, 106], [0, trigger, trigger + 1e-8, end])
    if locked:
        drive = np.minimum(drive, STATIC * c)
        slip, load = np.zeros_like(drive), drive / c
    else:
        slip, load = equilibrium(key, drive, c)
    bar, grip, frame = np.outer(flex, load)
    jaw = drive - frame - grip
    return dict(
        drive=drive, slip=slip, force=load, jaw=jaw, gap=slip - DEPTH[key], bar=bar, frame=frame, grip=grip
    )


def audit(key, h, flex):
    f, s, gap, jaw, bar = [h[n] for n in ("force", "slip", "gap", "jaw", "bar")]
    i, j = AT, AT + 1
    if not np.allclose(jaw - bar, s, atol=1e-7) or not np.allclose(
        h["drive"] - jaw, h["grip"] + h["frame"], atol=1e-7
    ):
        raise ValueError("Incompatible displacement budget")
    if not np.allclose([bar, h["grip"], h["frame"]], np.outer(flex, f), atol=1e-7):
        raise ValueError("Incompatible elastic response")
    if not np.allclose(gap, s - DEPTH[key], atol=1e-7):
        raise ValueError("Inconsistent end clearance")
    if np.min(f) < -1e-8 or f.max() * 20 >= 235 or np.min(np.diff(s)) < -1e-7:
        raise ValueError("Outside nominal elastic or monotone loading range")
    if np.max(abs(np.diff(jaw))) > 0.42 or abs(h["drive"][j] - h["drive"][i]) > 1e-6:
        raise ValueError("Excessive head travel")
    if bar[i] - bar[j] < 0.04 or s[j] - s[i] < 0.2:
        raise ValueError("No coupled release")
    if key == "a":
        if (
            gap.max() >= 0
            or np.ptp(s[j:]) > 1e-6
            or s[i] > 1e-6
            or (f[-1] - f[j] < 4 or f[-1] >= STATIC or bar[-1] - bar[j] < 0.04)
        ):
            raise ValueError("Missing regrip or renewed tension")
    elif (
        s[i] < 1
        or gap[i] >= 0
        or gap[j:].min() <= 0
        or np.max(abs(f[j:])) > 1e-6
        or np.max(abs(bar[j:])) > 1e-6
    ):
        raise ValueError("No sustained complete exit")
    release = 0.5 * (f[i] ** 2 - f[j] ** 2) * np.array(flex)
    friction = (
        KINETIC * (s[j] - s[i]) + 0.5 * (STATIC - KINETIC) * WEAKEN if key == "a" else 0.5 * DRAG * LAST
    )
    if sum(release) < friction:
        raise ValueError("Insufficient stored energy")
    return dict(
        loaded_frame=i,
        slipped_frame=j,
        before_kN=f[i],
        after_kN=f[j],
        final_kN=f[-1],
        slip_step_mm=s[j] - s[i],
        tip_recoil_mm=bar[i] - bar[j],
        lip_step_mm=jaw[j] - jaw[i],
        gap_after_mm=gap[j],
        final_gap_mm=gap[-1],
        frozen_lip_gap_mm=gap[j] - jaw[j] + jaw[i],
        released_J_bar_grip_frame=release.tolist(),
        friction_work_J=friction,
        other_dissipation_J=sum(release) - friction,
    )


def field(key, unit, h):
    # The short extension inside the dies moves rigidly with the end plane.
    depth = DEPTH[key]
    levels = np.r_[np.linspace(-55, 55, 25), 55 + np.arange(1, depth + 1)]
    nodal = np.concatenate([unit, np.repeat(unit[-1:], depth, axis=0)])
    disp = h["force"][:, None, None, None] * nodal[None, :, :, :]
    edges = disp[:, :, [5, 9], :][:, :, :, [0, 2]]
    gauges = levels[[6, 18]] + disp[:, [6, 18], 7, 2]
    face = disp[:, -1, :][:, :, [0, 2]]
    return dict(step=np.arange(FRAMES), levels=levels, edges=edges, face=face, gauges=gauges, **h)


def studio(key):
    s = composition(Case(DEPTH[key]))
    clamp = replace(
        s.experiment.apparatus_clamp,
        machine_stiffness_kN_per_mm=FRAME_K,
        static_friction_limit_kN=STATIC if key == "a" else DRAG,
        kinetic_friction_ratio=KINETIC / STATIC if key == "a" else 1.0,
    )
    tl = replace(
        s.production.timeline,
        preset_id="flat_compliance_4s",
        duration_s=4.0,
        load_start_s=5 / 30,
        first_event_s=AT / 30,
        coasting_duration_s=0 if key == "a" else 45 / 30,
        post_observe_s=14 / 30,
    )
    camera = replace(
        s.production.studio, offset_xy=(0, -0.065), azimuth_deg=-7.0, elevation_deg=2.0, eevee_samples=8
    )
    solver = SolverConfig(preset_id="ccx_flat_unit", fea_mesh_resolution=(4, 2, 24, 0))
    return replace(
        s,
        sample_id="flat_" + key,
        title_zh="A · 突滑再咬合" if key == "a" else "B · 末端脱夹",
        experiment=replace(
            s.experiment,
            apparatus_clamp=clamp,
            failure_rule=replace(s.experiment.failure_rule, coasting_disp_mm=0.0 if key == "a" else 0.92),
        ),
        production=replace(s.production, timeline=tl, studio=camera, solver=solver),
    )


def prepare(root):
    root.mkdir(exist_ok=True, parents=True)
    unit, flex = unit_solution(root, GRIP_K)
    _, stiff = unit_solution(root, 4 * GRIP_K)
    for key in DEPTH:
        folder = root / key
        folder.mkdir(exist_ok=True)
        spec = studio(key)
        spec.to_json(folder / "studio.json")
        h = history(key, flex)
        result = audit(key, h, flex)
        ref = history(key, stiff)
        np.savez(folder / "stiff.npz", **ref)
        np.savez(folder / "motion.npz", **field(key, unit, h))
        np.savez(folder / "locked.npz", **field(key, unit, history(key, flex, locked=True)))
        result.update(
            compliance_mm_per_kN_bar_grip_frame=flex.tolist(),
            stiff_grip_max_slip_per_frame_mm=float(np.diff(ref["slip"]).max()),
            stiff_final_bite_stable=bool(stiff.sum() * DRAG < LAST) if key == "b" else None,
        )
        print(key, result)
        (folder / "event.json").write_text(json.dumps(result, indent=2))
        rows = []
        for i, f in enumerate(h["force"]):
            elong = unit[18, 7, 2] * f - unit[6, 7, 2] * f
            regime = "pulled_out" if h["gap"][i] > 0 else "contact"
            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=i / 30,
                    crosshead_disp_mm=h["drive"][i],
                    gauge_elong_mm=elong,
                    extensometer_strain=elong / 55,
                    min_area_ratio=1.0,
                    local_neck_ratio=0.0,
                    load_kN=f,
                    eng_stress_MPa=f * 20,
                    true_strain=np.log1p(elong / 55),
                    true_stress_MPa=f * 20,
                    nominal_load_norm=f / h["force"].max(),
                    curve_regime=regime,
                )
            )
        write_curve_csv(folder / "curve.csv", rows)


def distances(gray):
    # Fixed microscope ROI. Track the lower edge of the insert beside the
    # specimen, and the witness stripe on the actual material independently.
    band = np.flatnonzero(gray[465:565, 50:530].mean(axis=1) < 55) + 465
    lip = np.flatnonzero(gray[115:430, 700:810].mean(axis=1) < 55) + 115
    if not 30 <= len(band) <= 48 or not 4 <= len(lip) <= 24:
        raise ValueError(f"Unclear stripe / lip: {len(band)}, {len(lip)}")
    return np.array([band.mean(), lip.mean()])


def check_pixels(folder):
    import cv2

    key = folder.name
    rows = []
    cap = cv2.VideoCapture(str(folder / f"flat_{key}_detail.mp4"))
    for i in range(FRAMES):
        ok, image = cap.read()
        if not ok:
            raise ValueError("Missing frame")
        rows.append(distances(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)))
    cap.release()
    track = np.array(rows)
    mark, lip = track.T
    delta = mark - lip
    control = [
        distances(cv2.imread(str(folder / "locked_check" / f"frame_{i:04d}.png"), 0))
        for i in (0, AT, AT + 1, 119)
    ]
    if np.ptp(np.subtract(*np.array(control).T)) > 2:
        raise ValueError("Locked control appears to slip")
    if mark[61] - mark[60] < 3 or delta[61] - delta[60] < 18:
        raise ValueError("Encoded recoil is unclear")
    if key == "a" and (np.ptp(delta[61:]) > 2 or mark[61] - mark[-1] < 4):
        raise ValueError("No visible regrip")
    if key == "b" and (np.ptp(mark[61:]) > 2 or delta[-1] - delta[61] < 50):
        raise ValueError("No visible separation")
    np.savetxt(folder / "pixels.csv", track, delimiter=",", header="stripe_y,lip_y", fmt="%.3f")
    return dict(
        stripe_down_px=mark[61] - mark[60],
        relative_step_px=delta[61] - delta[60],
        post_slip_relative_range_px=float(np.ptp(delta[61:])),
        stripe_recovery_px=mark[61] - mark[-1],
    )


def comparison(folder, state, font):
    """Synchronized review copy only. Neither raw view includes force or annotations."""
    import cv2
    from PIL import Image, ImageDraw, ImageFont

    key = folder.name
    name = f"flat_{key}"
    streams = [cv2.VideoCapture(str(folder / (name + s + ".mp4"))) for s in ("", "_detail")]
    fonts = {n: ImageFont.truetype(str(font), n) for n in (20, 22, 25, 32, 38)}

    def label(x, y, t, n, color="#E2ECF3"):
        draw.text((x, y), t, font=fonts[n], fill=color, anchor="lm")

    color = "#62D8C1" if key == "a" else "#FFBB79"
    load = state["force"]
    chart = [(822 + 5 * i, 948 - round(110 * f / 11)) for i, f in enumerate(load)]
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        "1440x986",
        "-r",
        "30",
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-crf",
        "15",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(folder / (name + "_sync.mp4")),
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as writer:
        for i in range(FRAMES):
            im = Image.new("RGB", (1440, 986), "#101B25")
            draw = ImageDraw.Draw(im)
            for x, stream in zip([0, 480], streams):
                ok, frame = stream.read()
                if not ok:
                    raise ValueError("Missing camera frame")
                if not x:
                    frame = frame[:, 244:716]
                im.paste(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), (x, 76))
            label(23, 39, key.upper(), 38, color)
            label(86, 39, "打滑后重新咬合" if key == "a" else "浅夹后完全脱出", 32)
            label(505, 39, "上夹口放大", 25)
            label(715, 39, "Q235B    /    12.5 × 4 mm", 22, "#AEC2D2")
            label(1300, 39, f"{i / 30:.2f} s", 25)
            label(24, 843, "模拟载荷", 22, "#A6BACA")
            label(260, 843, "相对位移", 22, "#A6BACA")
            label(516, 843, "剩余夹入" if state["gap"][i] < 0 else "脱出净距", 22, "#A6BACA")
            for x, t in [
                (24, f"{load[i]:.2f} kN"),
                (260, f"{state['slip'][i]:.3f} mm"),
                (516, f"{abs(state['gap'][i]):.3f} mm"),
            ]:
                label(x, 893, t, 32, color)
            label(24, 949, "平直钢板   /   准静态模拟   /   演示时间", 20, "#A6BACA")
            for f in (0, 5, 10):
                y = 948 - 10 * f
                draw.line((822, y, 1418, y), fill="#354451")
                label(782, y, str(f), 20, "#A6BACA")
            label(780, 815, "kN", 20, "#A6BACA")
            draw.line(chart, fill="#526574", width=2)
            if i:
                draw.line(chart[: i + 1], fill=color, width=4)
            x, y = chart[i]
            draw.line((x, 830, x, 956), fill=color, width=1)
            draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=color)
            writer.stdin.write(im.tobytes())
        writer.stdin.close()
        if writer.wait():
            raise ValueError("Encoding failure")
    for cap in streams:
        cap.release()


def finish(root, font):
    for key in DEPTH:
        folder = root / key
        name = "flat_" + key
        hashes = {}
        for view in ["full", "detail"]:
            binding = json.loads((folder / (view + ".json")).read_text())
            if any(sha256_file(folder / n) != h for n, h in binding.items()):
                raise ValueError("Stale camera")
            hashes.update(binding)
        if not np.allclose(np.load(folder / "full.npy"), np.load(folder / "detail.npy"), atol=1e-4, rtol=0):
            raise ValueError("Camera geometry mismatch")
        with np.load(folder / "motion.npz") as data:
            state = dict(data)
        report = json.loads((folder / "event.json").read_text())
        flex = report["compliance_mm_per_kN_bar_grip_frame"]
        for k in (GRIP_K, GRIP_K * 4):
            if (root / f"unit{k:g}.inp").read_text() != deck(k):
                raise ValueError("Input deck mismatch")
        if not all(
            np.allclose(state[n], values, atol=1e-8, rtol=0) for n, values in history(key, flex).items()
        ):
            raise ValueError("Motion and interface law disagree")
        if any(report[n] != value for n, value in audit(key, state, flex).items()):
            raise ValueError("Stale audit")
        for suffix in ("", "_detail"):
            verify(folder / (name + suffix + ".mp4"), 960, 720)
        report["image_checks"] = check_pixels(folder)
        comparison(folder, state, font)
        verify(folder / (name + "_sync.mp4"), 1440, 986)
        report.update(
            sample_id=name,
            grade="Q235B",
            initial_shape="平直",
            dimensions_mm=[110, 12.5, 4],
            insertion_mm=DEPTH[key],
            k_frame_kN_mm=FRAME_K,
            k_upper_grip_kN_mm=GRIP_K,
            law=(
                dict(static_kN=STATIC, kinetic_kN=KINETIC, weakening_mm=WEAKEN)
                if key == "a"
                else dict(drag_kN=DRAG, final_bite_mm=LAST)
            ),
            frames=FRAMES,
            fps=30,
            scope="独立视觉试制，未收录，未分配折",
            user_visual="待确认",
            user_labels="待确认",
            expected_labels=dict(
                material="金属",
                outcome="未呈现破坏",
                clamp="未夹紧",
                mechanism="不适用",
                site="不适用",
                camera="无",
            ),
            solver="CalculiX 3D C3D8I + SPRINGA 单位解与等效滑移定律",
            limits="假设等效刚度和界面承载力。失稳前后为准静态平衡态，未解析齿面塑性、惯性和真实滑移时间。",
        )
        for n in [
            name + "_sync.mp4",
            "event.json",
            "locked.npz",
            "stiff.npz",
            "pixels.csv",
            *[f"../unit{k}.{ext}" for k in (24, 96) for ext in ("inp", "dat", "log")],
        ]:
            hashes[n] = sha256_file(folder / n)
        report["sha256"] = hashes
        (folder / (name + ".json")).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(key, report["image_checks"])
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(root / "a/flat_a_sync.mp4"),
            "-i",
            str(root / "b/flat_b_sync.mp4"),
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-crf",
            "15",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(root / "AB.mp4"),
        ],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("action", choices=("prepare", "finish"))
    parser.add_argument("--font", default="/System/Library/Fonts/Hiragino Sans GB.ttc")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.root)
    else:
        finish(args.root, args.font)
