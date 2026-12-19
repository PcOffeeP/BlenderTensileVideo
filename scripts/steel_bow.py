"""Local spring strip previews. Camber is stress-free geometry, never a playback deformation."""

from dataclasses import replace
from pathlib import Path
import argparse
import csv
import json
import sys
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from steel_single_end import oc, Case, composition, execute_deck, verify, FRAMES
from pipeline.timeline.scheduler import write_curve_csv, sha256_file

# Regrip, free camber, gauge thickness, closure, rate, damping, dt, initial engagement,
# release travel, dwell, final travel. Units mm, ms and kg.
SOLVE_TIMEOUT = 1200
RUNS = {
    "a3": (1, 6.8, 0.7, 0.033, 0.05, 0.58, 0.000078, 6, 0.95, 10.0, 1.05),
    "b3": (0, 7.6, 0.7, 0.041, 0.049, 0.55, 0.000074, 3, 1.37, 12.0, 0.45),
}


def build(k, a, h, th, p, rate, alpha, dt, depth, trigger, hold, stop):
    c = Case(depth, thickness=th)
    job = "bow" + k
    st, en, _ = oc._build_slip_deck(composition(c), job, upper_depth_mm=depth)
    lines = st.splitlines()
    for i in range(25 * 15):
        n, x, y, z = map(float, lines[9 + i].split())
        phi = (z + 55) * 2 * np.pi / 110
        dy = h * 0.5 * (1 - np.cos(phi))
        ang = np.arctan(h * np.pi / 110 * np.sin(phi))
        lines[9 + i] = f"{int(n):10d}{x:20.8f}{(dy + y * np.cos(ang)):20.8f}{(z - y * np.sin(ang)):20.8f}"
    if k == "b3":
        # Three elements over the final 0.96 mm. Die length remains fixed.
        for i in range(25 * 15, (25 + depth) * 15):
            n, x, y, z = map(float, lines[9 + i].split())
            lines[9 + i] = f"{int(n):10d}{x:20.8f}{y:20.8f}{(55 + (z - 55) * 0.32):20.8f}"
    st = "\n".join(lines) + "\n"
    start = 5.0
    t0 = start + 1 + trigger / rate
    t1 = t0 + hold
    end = t1 + (stop / rate) + 5.0
    pin = [(0, 0), (2, 0.018), (4, p), (t0, p), (t0 + 0.3, -0.25)]
    if a:
        pin.extend([(t1, -0.25), (t1 + 0.45, p)])
    pin.append((end + 1, p if a else -0.25))
    u = [
        (0, 0),
        (start, 0),
        (start + 1, 0.25 * rate),
        (start + 2, rate),
        (t0, trigger),
        (t1, trigger + 0.015),
        (end - 5, trigger + 0.015 + stop),
        (end + 1, trigger + 0.015 + stop),
    ]

    def curve(i, name, pairs):
        return f"/FUNCT/{i}\n{name}\n" + "".join(f"{x:20.8f}{y:20.8f}\n" for x, y in pairs)

    st = (
        st[: st.index("/FUNCT/1")]
        + curve(1, "Pinch", pin)
        + curve(2, "Drive", u)
        + st[st.index("/GRNOD/NODE/1") :]
    )
    st = st.replace(f"{400.0:20.6f}{0.0002:20.6f}", f"{alpha:20.6f}{0.0002:20.6f}")
    st = (
        st[: st.index("/TH/NODE/2")]
        .replace(f"{0.5:20.6f}{0.2:20.6f}", f"{1.05:20.6f}{0.2:20.6f}")
        .replace(f"{0.18:20.6f}{8.0:20.6f}", f"{0.45:20.6f}{8.0:20.6f}")
    )
    ids = (
        [15 * k + i for k in range(1, 24 + depth) for i in [3, 8, 13]]
        + list(range(1, 16))
        + list(range((24 + depth) * 15 + 1, (25 + depth) * 15 + 1))
    )
    for d, ax in enumerate("XYZ"):
        st += f"/TH/NODE/{d + 2}\nAxis{ax}\nD{ax}\n" + "".join(
            f"{i:10d}{0:10d}{ax}n{i:04d}\n" for i in ids + [15 * (25 + depth) + 8]
        )
    st += "/END\n"
    lines = en.splitlines()
    lines[1] = f"{end:20.7f}"
    lines[6] = f"{0.05:20.6f}"
    lines[8] = f"{0.90:20.6f}{dt:20.8f}"
    lines[10] = f"{0.90:20.6f}{0.7 * dt:20.8f}"
    return st, "\n".join(lines) + "\n"


def solve(folder):
    k = folder.name
    args = RUNS[k]
    st, en = build(k, *args)
    execute_deck(
        folder, Case(args[7], thickness=args[2]), "bow" + k, st, en, dict(parameters=args),
        timeout=SOLVE_TIMEOUT,
    )
    (folder / "settings.json").write_text(json.dumps(args))


def read(folder):
    k = folder.name
    a, h, th, pin, v, alpha, dt, d, tr, hold, stop = RUNS[k]
    if json.loads((folder / "settings.json").read_text()) != list(RUNS[k]):
        raise ValueError("Mismatched parameters")
    for i, deck in enumerate(build(k, *RUNS[k])):
        if deck != (folder / f"bow{k}_000{i}.rad").read_text():
            raise ValueError("Mismatched OpenCourant deck")
    if "NORMAL TERMINATION" not in (folder / "engine.log").read_text():
        raise ValueError("Incomplete run")
    with open(folder / f"bow{k}T01.csv") as fp:
        cols = next(csv.reader(fp))
        vals = np.loadtxt(fp, delimiter=",").T
    t, ie, ke = vals[:3]
    if np.any(np.diff(t) <= 0) or not np.isfinite(vals).all() or np.max(abs(vals[12])) > 0.05 * ie.max():
        raise ValueError("Bad history or hourglass energy")
    interface = [row for name, row in zip(cols, vals) if "Grip_Contact_Force" in name]
    if len(interface) != 6:
        raise ValueError("Missing grip impulse")
    # TYPE7 DEF holds the normal and tangential impulses in two XYZ triples.
    f = -np.gradient(interface[2] + interface[5], t)
    names = {name.split()[-3]: row for name, row in zip(cols[30:], vals[30:])}

    def node(i):
        return np.array([names[f"{ax}n{i:04d}"] for ax in "XYZ"]).T

    master = node((25 + d) * 15 + 8)
    jaw = master[:, 2]
    rest = np.array(
        [
            list(map(float, row.split()[1:]))
            for row in (folder / f"bow{k}_0000.rad").read_text().splitlines()[9 : 9 + 15 * (25 + d)]
        ]
    )
    points = np.stack(
        [[node(15 * i + j) + rest[15 * i + j - 1] for j in (3, 8, 13)] for i in range(25 + d)]
    ).transpose(2, 0, 1, 3)
    tip = np.stack([node(15 * (24 + d) + i) for i in range(1, 16)], 1)
    gap = jaw - (rest[-1, 2] - 55) - tip[:, :, 2].max(1)
    if max(abs(node(i)).max() for i in range(1, 16)) > 1.0e-6:
        raise ValueError("Bottom moved")
    ell = np.linalg.norm(np.diff(points[:, :25], axis=1), axis=3)
    strain = np.max(abs(ell / ell[0] - 1), axis=(1, 2))
    t0 = 6 + tr / v
    pre = (t >= 5) & (t < t0)
    if not np.any(ie[pre] >= 0.05):
        raise ValueError("Insufficient loaded energy")
    energy = oc.validate_quasi_static_energy(ke[pre], ie[pre], min_ie_floor_J=0.05)
    if strain.max() * 206000 > 1200:
        raise ValueError("Excess rail strain")
    return dict(
        time=t, jaw=jaw, clearance=0.22 - master[:, 1], sections=points, tip=tip, gap=gap, force=f
    ), dict(preload=energy, max_rail_strain=float(strain.max()))


def sample(folder):
    a, h, th, pin, v, alpha, dt, d, tr, hold, stop = RUNS[folder.name]
    data, report = read(folder)
    t = data["time"]
    release = 6 + tr / v
    brake = release + hold + stop / v
    # Keep the short snap distinct from the slow crosshead motion.
    frames = [0, 5, 60, 63, 68, 110, 119] if a else [0, 5, 60, 62, 76, 101, 119]
    clock = np.interp(
        np.arange(FRAMES),
        frames,
        [5, 5, release - 0.1, release + (5.9 if a else 7.8), release + hold, brake, t[-1]],
    )
    step = np.searchsorted(t, clock)
    state = {name: values[step] for name, values in data.items()}
    # A retained grip must never clear, even between frames. For B compare all
    # later solved tip poses to the pre-release lip without replaying head travel.
    if a:
        if np.max(data["gap"]) >= 0:
            raise ValueError("Loss of engagement between frames")
    else:
        after = slice(step[61], None)
        fixed_gap = data["gap"][after] - data["jaw"][after] + state["jaw"][60]
        if np.min(fixed_gap) <= 0 or np.max(abs(data["force"][after])) > 0.001:
            raise ValueError("No sustained clearance or traction remains in solver history")
    audit_motion(state, bool(a))
    return dict(
        step=step,
        levels=np.r_[
            np.linspace(-55, 55, 25), 55 + np.arange(1, d + 1) * (0.32 if folder.name == "b3" else 1.0)
        ],
        **state,
    ), report


def studio_spec(k):
    a, _, th, _, _, _, _, d, *_ = RUNS[k]
    s = composition(Case(d, thickness=th))
    ms = replace(
        s.experiment.material_specimen,
        grade_name="弹簧钢薄带（假定弹性限 1200 MPa）",
        yield_stress_MPa=1200.0,
        preset_id="cambered_preview",
    )
    studio = replace(
        s.production.studio, offset_xy=(0, -0.065), azimuth_deg=-50.0, elevation_deg=2.0, eevee_samples=8
    )
    title = "A · 打滑后再张紧" if a else "B · 薄带回弹脱出"
    return replace(
        s,
        sample_id="bow_" + k[0],
        title_zh=title,
        experiment=replace(s.experiment, material_specimen=ms),
        production=replace(
            s.production,
            studio=studio,
            solver=replace(
                s.production.solver, fea_mesh_resolution=(4, 2, 24, d), timeout_sec=SOLVE_TIMEOUT
            ),
            timeline=replace(
                s.production.timeline,
                preset_id="cambered_preview_4s_30fps",
                duration_s=FRAMES / 30,
                load_start_s=5 / 30,
                first_event_s=60 / 30,
                coasting_duration_s=0.0 if a else (101 - 61) / 30,
                post_observe_s=(FRAMES - (110 if a else 101)) / 30,
            ),
        ),
    )


def prepare(folder):
    state, report = sample(folder)
    spec = studio_spec(folder.name)
    ms = spec.experiment.material_specimen
    spec.to_json(folder / "studio.json")
    np.savez(folder / "motion.npz", **state)
    span = state["sections"][:, 18, 1, 2] - state["sections"][:, 6, 1, 2]
    load = np.maximum(0.0, state["force"])
    rows = []
    for i in range(FRAMES):
        elong = span[i] - span[0]
        stress = load[i] * 1000 / (ms.thickness_mm * ms.width_mm)
        regime = "pulled_out" if state["gap"][i] > 0 else ("contact" if load[i] > 0.001 else "unloaded")
        rows.append(
            dict(
                frame_idx=i,
                time_sec=i / 30,
                crosshead_disp_mm=state["jaw"][i],
                gauge_elong_mm=elong,
                extensometer_strain=elong / span[0],
                min_area_ratio=1.0,
                local_neck_ratio=0.0,
                load_kN=load[i],
                eng_stress_MPa=stress,
                true_strain=np.log(span[i] / span[0]),
                true_stress_MPa=stress,
                nominal_load_norm=load[i] / load.max(),
                curve_regime=regime,
            )
        )
    write_curve_csv(folder / "curve.csv", rows)
    print(report)


def audit_motion(state, regrip):
    """Distinguish relative slip, release of bending energy and actual loss of contact."""
    mid = state["sections"][:, 12, 1, 1]
    gap = state["gap"]
    load = state["force"]
    jaw = state["jaw"]
    tip = state["tip"][:, 7, 2]
    if np.max(np.abs(np.diff(jaw))) > 0.06 or np.min(np.diff(jaw)) < -0.0001:
        raise ValueError("Head jump or reversal")
    if mid[0] - mid[60] < 2 or np.max(load[35:61]) < 0.025:
        raise ValueError("No initial tension")
    if mid[64] - mid[60] < 2 or tip[60] - tip[64] < 0.25 or gap[64] - gap[60] < 0.25:
        raise ValueError("No fast specimen-driven slip")
    if np.max(abs(load[63:67])) > 0.005:
        raise ValueError("No sustained unloading")
    report = dict(
        snap_start_frame=60,
        release_mid_shift_mm=float(mid[64] - mid[60]),
        tip_return_mm=float(tip[60] - tip[64]),
        head_step_mm=float(jaw[64] - jaw[60]),
        max_jaw_step_mm=float(np.abs(np.diff(jaw)).max()),
        residual_overlap_mm=float(max(0.0, -gap[-1])),
        final_clearance_mm=float(max(0.0, gap[-1])),
        peak_preload_kN=float(load[:61].max()),
    )
    if regrip:
        if np.max(gap) >= 0 or np.median(load[-12:]) < 0.02 or mid[68] - mid[-1] < 2:
            raise ValueError("No sustained reloading with tip still inside")
        if tip[-1] - tip[68] < 0.4:
            raise ValueError("No renewed axial draw")
        report.update(
            reload_median_kN=float(np.median(load[-12:])), reload_straightening_mm=float(mid[68] - mid[-1])
        )
    else:
        clear = np.flatnonzero(gap > 0)
        if not len(clear) or not 60 < clear[0] <= 65 or np.any(gap[clear[0] :] <= 0):
            raise ValueError("No prompt sustained exit")
        held = gap[clear[0] :] - (jaw[clear[0] :] - jaw[60])
        if np.min(held) <= 0 or np.max(abs(load[65:])) > 0.001:
            raise ValueError("Detached only by head movement or still under traction")
        report.update(exit_frame=int(clear[0]), held_lip_min_gap_mm=float(np.min(held)))
    return report


def sync(folder):
    from pipeline.verify import compose_sync_verification_video
    from pipeline.spec.definitions import SampleSpec

    key = folder.name
    binding = json.loads((folder / "binding.json").read_text())
    if any(sha256_file(folder / name) != value for name, value in binding.items()):
        raise ValueError("Stale movie")
    state, report = sample(folder)
    with np.load(folder / "motion.npz") as motion:
        for name, value in state.items():
            if not np.array_equal(motion[name], value):
                raise ValueError("Stale motion")
    report.update(audit_motion(state, RUNS[key][0]))
    spec = SampleSpec.from_json(folder / "studio.json")
    if spec != studio_spec(key):
        raise ValueError("Stale studio configuration")
    video = folder / (spec.sample_id + ".mp4")
    curves = folder / (spec.sample_id + "_sync.mp4")
    compose_sync_verification_video(spec, video, folder / "curve.csv", curves)
    pts = verify(video, 960, 720)
    verify(curves, 1600, 720)
    report.update(
        sample_id=spec.sample_id,
        user_labels="待确认",
        user_visual="待确认",
        scope="独立动作试制，未收录，未分配验证折",
        frames=FRAMES,
        fps=30,
        seed=spec.seed,
        expected_labels=dict(
            material="金属",
            outcome="未呈现破坏",
            clamp="未夹紧",
            mechanism="不适用",
            site="不适用",
            camera="无",
        ),
        onset_s=float(pts[60]),
        grade=spec.experiment.material_specimen.grade_name,
        initial_camber_mm=RUNS[key][1],
        insertion_mm=float(state["levels"][-1] - 55),
        solver_digest=spec.production.solver.opencourant_digest,
        mesh=list(spec.production.solver.fea_mesh_resolution),
        regrip=bool(RUNS[key][0]),
        limits=(
            "无应力初弯薄钢带。"
            + ("预设上夹失压后再夹紧。" if RUNS[key][0] else "预设上夹失压后保持开放。")
            + "线弹性、质量缩放、阻尼、展示时间重排。载荷为上夹接触轴向合力的非负分量，标距为轴向投影，名义截面不变。仅供视觉判断。"
        ),
    )
    for path in [curves, *folder.glob("*.rad"), folder / f"bow{key}T01.csv", folder / "settings.json"]:
        binding[path.name] = sha256_file(path)
    report["sha256"] = binding
    (folder / (spec.sample_id + ".json")).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=["solve", "prepare", "sync"])
    args = parser.parse_args()
    {"solve": solve, "prepare": prepare, "sync": sync}[args.action](args.folder)
