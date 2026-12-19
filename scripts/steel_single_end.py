"""Isolated single-ended steel previews. Solver time is in ms, lengths in mm."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, replace, asdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.presets import load_composition
from pipeline.solvers import opencourant as oc


@dataclass(frozen=True)
class Case:
    depth: int
    pinch: float = 0.16
    offset: float = 0.0
    width: float = 12.5
    thickness: float = 4.0
    damping: float = 400.0
    dt: float = 0.00035
    rate: float = 0.32
    regrip: bool = False
    natural: bool = False

    @property
    def start(self):
        return 12.0 if self.offset else 6.0

    @property
    def release(self):
        return self.start + 1 + (0.55 if self.depth == 16 else self.depth - 0.02) / self.rate


CASES = {
    "bp": Case(2, 0.075, damping=210, dt=0.00018, rate=0.12, natural=True),
    "az": Case(16, 0.038, damping=110, dt=0.00018, rate=0.16, regrip=True),
    "cs": Case(3, 0.029, 1.65, 5.0, 1.6, 1.8, 0.0001, 0.085),
}


def composition(c):
    s = load_composition("t1b_a11_sudden")
    ms = replace(
        s.experiment.material_specimen,
        width_mm=c.width,
        thickness_mm=c.thickness,
        gauge_span_mm=(-27.5, 27.5),
    )
    return replace(s, experiment=replace(s.experiment, material_specimen=ms))


def deck(c, job):
    st, en, _ = oc._build_slip_deck(composition(c), job, upper_depth_mm=c.depth)
    start, trigger = c.start, c.release
    v = c.rate
    brake = trigger + (2.1 if c.regrip else 1.25) / v
    end = brake + (10 if c.offset else 4)
    d = start - 6
    close = [(0.0, 0.0)] + ([(d, 0.0)] if d else [])
    close += [(d + t, f * c.pinch) for t, f in [(1.5, 0.25), (3, 0.75), (4.5, 0.98), (6, 1)]]
    if not c.natural:
        close += [(trigger, c.pinch), (trigger + 0.35, 0.018 if c.regrip else 0.0)]
    if c.regrip:
        close += [(trigger + 1.4 / v, 0.018), (trigger + 1.4 / v + 1.0, c.pinch)]
    close.append((end + 1, close[-1][1]))
    pull = [(0.0, 0.0), (start, 0.0), (start + 1, 0.25 * v), (start + 2, v)]
    u = v * (brake - start - 1)
    pull += [(brake, u), (brake + 1, u + 0.75 * v), (brake + 2, u + v), (end + 1, u + v)]

    def curve(i, name, pairs):
        return f"/FUNCT/{i}\n{name}\n" + "".join(f"{x:20.8f}{y:20.8f}\n" for x, y in pairs)

    funcs = curve(1, "Pinch", close) + curve(2, "Stroke", pull)
    top = 24 + c.depth
    if c.offset:
        funcs += curve(
            3,
            "Seat",
            [(0, 0), (2, 0.22 * c.offset), (4, 0.78 * c.offset), (6, c.offset), (end + 1, c.offset)],
        )
        ids = list(range(15 * top + 1, 15 * top + 16))
        group = "/GRNOD/NODE/9\nSeat_nodes\n" + "\n".join(oc._write_id_list(ids)) + "\n"
        st = st.replace("/DAMP/1", group + "/DAMP/1")
        card = (
            "/IMPDISP/4\nSeat_X\n"
            + f"{3:10d}{'X':>10s}{0:10d}{0:10d}{9:10d}{0:10d}{0:10d}\n"
            + f"{1.0:20.6f}{1.0:20.6f}{0.0:20.6f}{trigger + 0.35:20.6f}\n"
        )
        st = st.replace("/INTER/TYPE7/1", card + "/INTER/TYPE7/1")
    st = st[: st.index("/FUNCT/1")] + funcs + st[st.index("/GRNOD/NODE/1") :]
    st = st.replace(f"{400.0:20.6f}{0.0002:20.6f}", f"{c.damping:20.6f}{0.0002:20.6f}")
    # Two longitudinal edges through the thickness midplane, all end face nodes.
    for axis in ["Z", "X"]:
        if axis == "X":
            st = st.replace("/END", "/TH/NODE/4\nLateral\nDX\n/END")
        nodes = [15 * k + i for k in range(1, top) for i in (6, 10)]
        nodes += list(range(1, 16)) + list(range(15 * top + 1, 15 * top + 16))
        st = st.replace("/END", "".join(f"{i:10d}{0:10d}{axis}n{i:04d}\n" for i in nodes) + "/END")
    lines = en.splitlines()
    lines[1] = f"{end:20.6f}"
    lines[8] = f"{0.90:20.6f}{c.dt:20.6f}"
    lines[10] = f"{0.90:20.6f}{0.7 * c.dt:20.6f}"
    lines[6] = f"{0.025:20.6f}"
    return st, "\n".join(lines) + "\n"


def run(out, key):
    c = CASES[key]
    job = "steel" + key
    st, en = deck(c, job)
    folder = out / key
    execute_deck(folder, c, job, st, en, asdict(c))


def execute_deck(folder, c, job, st, en, settings, *, timeout=420):
    """Run a pinned, isolated four-rank steel preview deck in a fresh directory."""
    sv = composition(c).production.solver
    h = oc.check_opencourant_runtime(sv.opencourant_image, expected_digest=sv.opencourant_digest)
    if not h.ready:
        raise RuntimeError(h.detail)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "case.json").write_text(json.dumps(dict(**settings, image=h.resolved_image_ref), indent=2))
    (folder / f"{job}_0000.rad").write_text(st)
    (folder / f"{job}_0001.rad").write_text(en)
    cmd = (
        f"set -e; starter -i {job}_0000.rad -np 4 > starter.log 2>&1; "
        f"mpirun --allow-run-as-root -np 4 engine_ompi -i {job}_0001.rad > engine.log 2>&1; "
        f"th_to_csv_linuxa64 {job}T01"
    )
    subprocess.run(
        [
            h.docker_bin,
            "run",
            "--rm",
            "-v",
            f"{folder.resolve()}:/work",
            "-w",
            "/work",
            h.resolved_image_ref,
            "bash",
            "-c",
            cmd,
        ],
        env=oc._docker_env(),
        check=True,
        timeout=timeout,
    )


FRAMES = 120
TITLES = {"a": "A · 上端短时失压与重新受力", "b": "B · 浅夹滑出", "c": "C · 偏心薄带侧向回弹"}


def history(folder, key, c):
    import csv

    settings = json.loads((folder / "case.json").read_text())
    if not settings.pop("image").endswith(
        composition(c).production.solver.opencourant_digest
    ) or settings != asdict(c):
        raise ValueError("Unexpected solver configuration")
    for i, expected in enumerate(deck(c, "steel" + key)):
        if expected != (folder / f"steel{key}_000{i}.rad").read_text():
            raise ValueError("Input deck has changed")
    path = folder / f"steel{key}T01.csv"
    with path.open() as fp:
        names = next(csv.reader(fp))
        values = np.loadtxt(fp, delimiter=",").T
    t, ie, ke = values[:3]
    if (
        not np.isfinite(values).all()
        or np.any(np.diff(t) <= 0)
        or "NORMAL TERMINATION" not in (folder / "engine.log").read_text()
    ):
        raise ValueError("Bad solver run")
    nodes = {n.split()[-3]: v for n, v in zip(names, values) if len(n.split()) >= 3}
    impulse = [v for n, v in zip(names, values) if "Grip_Contact_Force" in n]
    if len(impulse) != 6:
        raise ValueError("Missing interface impulse")
    force = -np.gradient(impulse[5], t)
    jaw = nodes["Jaw_Lip"]
    levels = np.r_[np.linspace(-55, 55, 25), 55 + np.arange(1, c.depth + 1)]

    def station(k, ids):
        return np.array([[nodes[f"{ax}n{15 * k + i:04d}"] for ax in "XZ"] for i in ids]).transpose(2, 0, 1)

    edges = np.stack([station(k, [6, 10]) for k in range(len(levels))], axis=1)
    face = station(len(levels) - 1, range(1, 16))
    bottom = station(0, range(1, 16))
    gap = jaw - c.depth - face[:, :, 1].max(axis=1)
    if np.max(abs(bottom)) > 1.0e-7 or np.min(np.diff(jaw)) < -0.0001:
        raise ValueError("Unfixed lower grip or reversed drive")
    onset = np.searchsorted(t, c.start)
    end = np.searchsorted(t, c.release)
    # Natural pullout has no imposed release. Check through the last loaded step
    # at the standard slip floor, in addition to the pre-edge interval below.
    if c.natural:
        loaded = np.flatnonzero(abs(force) > 0.001)
        if not len(loaded) or loaded[-1] == len(t) - 1:
            raise ValueError("Contact persists")
        last = loaded[-1] + 1
        oc.validate_quasi_static_energy(ke[onset:last], ie[onset:last], min_ie_floor_J=0.05)
    if not c.regrip and (np.any(gap[t >= t[-1] - 1.0] <= 0) or np.any(abs(force[t >= t[-1] - 1.0]) > 0.001)):
        raise ValueError("No sustained separation in raw history")
    active = slice(onset, end)
    if np.min(ie[active]) <= 0 or np.max(abs(values[12])) > 0.05 * np.max(ie):
        raise ValueError("Invalid strain or hourglass energy")
    energy = oc.validate_quasi_static_energy(ke[active], ie[active], min_ie_floor_J=0)
    if np.max(force[onset:]) * 1000 / (c.width * c.thickness) >= 315:
        raise ValueError("Nominal yield exceeded")
    return dict(t=t, force=force, jaw=jaw, levels=levels, edges=edges, face=face, gap=gap), energy


def events(c, jaw, face, gap, force):
    peak = force.max()
    if peak <= 0.01 or np.max(np.diff(jaw)) > 0.07 or np.min(np.diff(jaw)) < -0.0001:
        raise ValueError("Missing load or jumping jaw")
    if gap[0] >= 0 or not np.all(np.isfinite(force)):
        raise ValueError("Missing initial grip or nonfinite load")
    if c.regrip:
        free = np.where((abs(force) < 0.001) & (jaw > 0.57) & (jaw < 1.95))[0]
        if (
            len(free) < 5
            or np.max(gap) >= 0
            or np.max(force[: free[0]]) < 0.1
            or np.max(force[free[-1] :]) < 0.1
            or force[-1] < 0.05
        ):
            raise ValueError("Missing loaded / slipping / reloaded sequence")
        if np.any(np.diff(free) != 1) or gap[free[-1]] - gap[free[0]] < 1.0:
            raise ValueError("Not a sustained slip")
        return dict(unload_frame=int(free[0]), reload_frame=int(free[-1] + 1))
    zeros = np.flatnonzero(np.maximum.accumulate(abs(force)[::-1])[::-1] < 0.001)
    clear = np.flatnonzero(gap > 0)
    if not len(clear) or not len(zeros) or np.any(gap[clear[0] :] <= 0) or gap[-1] < 0.5:
        raise ValueError("No sustained exit or residual traction")
    exit_frame = int(max(clear[0], zeros[0]))
    if (
        exit_frame >= len(jaw) - 3
        or peak < 0.025
        or np.max(force[:exit_frame]) < 0.025
        or np.ptp(jaw[-4:]) > 0.001
    ):
        raise ValueError("Missing preload or braking")
    if c.offset and (abs(face[0, 7, 0] - c.offset) > 0.01 or abs(face[-1, 7, 0]) > 0.05):
        raise ValueError("Missing lateral recoil")
    result = dict(unload_frame=int(zeros[0]), clear_frame=int(clear[0]), exit_frame=exit_frame)
    if c.natural:
        i = int(clear[0])
        held_gap = jaw[i - 1] - c.depth - face[i, :, 1].max()
        if held_gap <= 0:
            raise ValueError("Exit due to jaw motion alone")
        result.update(
            held_lip_gap_mm=float(held_gap),
            tip_return_mm=float(face[i - 1, 7, 1] - face[i, 7, 1]),
            exit_jaw_step_mm=float(jaw[i] - jaw[i - 1]),
        )
    return result


def prepare(out, key):
    from pipeline.timeline.scheduler import write_curve_csv

    c = CASES[key]
    folder = out / key
    hist, energy = history(folder, key, c)
    t = hist.pop("t")
    levels = hist.pop("levels")
    # One constant time scale during pull. Preserve deceleration and a still tail.
    stop = c.release + 1.25 / c.rate + 2
    count = 108 if not c.regrip else FRAMES
    end = c.release + 1.87 / c.rate if c.regrip else stop
    clock = np.interp(np.arange(FRAMES), [6, count - 1], [c.start, end])
    step = np.searchsorted(t, clock)
    state = {k: v[step] for k, v in hist.items()}
    jaw, force, face, gap = [state[k] for k in ("jaw", "force", "face", "gap")]
    report = events(c, jaw, face, gap, force)
    report.update(preload_energy=energy, preload_end_ms=c.release)
    gauges = levels[[6, 18]] + state["edges"][:, :, :, 1][:, [6, 18], :].mean(axis=2)
    span = gauges[:, 1] - gauges[:, 0]
    elong = span - span[0]
    load = np.maximum(force, 0.0)
    rows = []
    for i in range(FRAMES):
        eps = elong[i] / 55
        stress = load[i] * 1000 / (c.width * c.thickness)
        regime = "contact" if load[i] > 0.001 else ("pulled_out" if gap[i] > 0 else "unloaded")
        rows.append(
            dict(
                frame_idx=i,
                time_sec=i / 30,
                crosshead_disp_mm=jaw[i],
                gauge_elong_mm=elong[i],
                extensometer_strain=eps,
                min_area_ratio=1.0,
                local_neck_ratio=0.0,
                load_kN=load[i],
                eng_stress_MPa=stress,
                true_strain=np.log1p(eps),
                true_stress_MPa=stress,
                nominal_load_norm=load[i] / load.max(),
                curve_regime=regime,
            )
        )
    write_curve_csv(folder / "curve.csv", rows)
    np.savez(folder / "motion.npz", step=step, levels=levels, gauges=gauges, time_ms=t[step], **state)
    s = composition(c)
    studio = replace(
        s.production.studio, offset_xy=(0, -0.065), azimuth_deg=-8.0, elevation_deg=4.5, eevee_samples=6
    )
    spec = replace(
        s,
        title_zh=TITLES[key[0]],
        sample_id="steel_" + key[0],
        production=replace(
            s.production, studio=studio, timeline=replace(s.production.timeline, duration_s=4.0)
        ),
    )
    spec.to_json(folder / "studio.json")
    (folder / "events.json").write_text(json.dumps(report, indent=2))
    print(key, report)


def verify(clip, width, height):
    from pipeline.verify import probe_mp4_stream

    stream = probe_mp4_stream(clip)
    pts = np.array(stream["pts_table"])
    if (stream["width"], stream["height"], stream["nb_frames"]) != (width, height, FRAMES) or not np.allclose(
        pts, np.arange(FRAMES) / 30, rtol=0, atol=0.000001
    ):
        raise ValueError(f"Bad stream {clip}")
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(clip), "-f", "null", "-"], check=True)
    return pts


def sync(out, key):
    from pipeline.spec.definitions import SampleSpec
    from pipeline.timeline.scheduler import sha256_file
    from pipeline.verify import compose_sync_verification_video

    folder = out / key
    for view in ["full", "detail"]:
        artifact = json.loads((folder / (view + ".json")).read_text())
        if any(sha256_file(folder / name) != digest for name, digest in artifact.items()):
            raise ValueError(f"Stale {view} render")
    if not np.allclose(np.load(folder / "full.npy"), np.load(folder / "detail.npy"), atol=0.0001, rtol=0):
        raise ValueError("Mismatched cameras")
    spec = SampleSpec.from_json(folder / "studio.json")
    video = folder / (spec.sample_id + ".mp4")
    detail = folder / (spec.sample_id + "_detail.mp4")
    curves = folder / (spec.sample_id + "_sync.mp4")
    compose_sync_verification_video(spec, video, folder / "curve.csv", curves)
    pts = verify(video, 960, 720)
    verify(detail, 512, 384)
    verify(curves, 1600, 720)
    state = dict(np.load(folder / "motion.npz"))
    c = CASES[key]
    hist, energy = history(folder, key, c)
    for name in ("jaw", "face", "gap", "edges", "force"):
        if not np.array_equal(state[name], hist[name][state["step"]]):
            raise ValueError("Render not bound to FEM data")
    report = events(c, **{k: state[k] for k in ("jaw", "face", "gap", "force")})
    for k, i in list(report.items()):
        if k.endswith("_frame"):
            report[k.replace("_frame", "_s")] = float(pts[i])
    sources = [
        video,
        detail,
        curves,
        *folder.glob("*.rad"),
        folder / f"steel{key}T01.csv",
        *(
            folder / n
            for n in ("case.json", "motion.npz", "curve.csv", "studio.json", "full.npy", "detail.npy")
        ),
    ]
    report.update(
        sample_id=spec.sample_id,
        scope="独立金属动作预览，未收录",
        user_visual="待确认",
        user_labels="待确认",
        fps=30,
        frames=FRAMES,
        expected_labels=dict(
            material="金属",
            outcome="未呈现破坏",
            mechanism="不适用",
            site="不适用",
            clamp="未夹紧",
            camera="无",
        ),
        assumptions={
            "a": "上夹短时失压再压紧。片尾仍在拉伸，恢复牵引后仍有滑移。",
            "b": "浅夹。法向闭合量不变，滑出和接触消失由求解决定。",
            "c": "薄带顶端偏心定位，上夹松开时撤去侧向约束。",
        }[key[0]],
        limits="线弹性、质量缩放、阻尼和时间重排。标距相对首帧，截面名义值。牵引为接触冲量导数的非负分量。非实测。",
        source=json.loads((folder / "case.json").read_text()),
        mesh=[4, 2, 24, c.depth],
        preload_energy=energy,
        preload_end_ms=c.release,
        peak_video_traction_kN=float(state["force"].max()),
        jaw_travel_mm=float(state["jaw"][-1]),
        final_gap_mm=float(state["gap"][-1]),
        lateral_recovery_mm=float(state["face"][0, 7, 0] - state["face"][-1, 7, 0]),
        min_normal_render_clearance_mm=float(np.min(np.load(folder / "full.npy")[:, -1])),
        sha256={p.name: sha256_file(p) for p in sources},
    )
    (folder / (spec.sample_id + ".json")).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("cases", nargs="+", choices=CASES)
    parser.add_argument("--sync", action="store_true")
    args = parser.parse_args()
    for key in args.cases:
        if args.sync:
            sync(args.out, key)
        else:
            run(args.out, key)
            prepare(args.out, key)
