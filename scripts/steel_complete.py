"""Rebuild the three A11 review films from solved states. Times are presentation times."""

import argparse
import csv
import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steel_flat as flat
import steel_single_end as single

from pipeline.spec.definitions import SampleSpec
from pipeline.timeline.scheduler import sha256_file

FPS, COUNT = 30, 360
START, EVENT, STOP = 24, 240, 333
SIZE = (1440, 1080)
NAMES = {"A": "突滑后重新咬合", "B": "浅夹后完全脱出", "C": "偏心薄带侧向回弹"}
SOURCES = {
    "A": "steel-flat/final/a/flat_a.json",
    "B": "steel-flat/final/b/flat_b.json",
    "C": "steel-abc/cs/steel_c.json",
}


def source(path):
    report = json.loads(path.read_text())
    if not report["sha256"]:
        raise ValueError("Empty source record")
    for name, value in report["sha256"].items():
        if sha256_file(path.parent / name) != value:
            raise ValueError(f"Source mismatch: {path} / {name}")
    return report


def axial(key, unit, flex):
    # Re-evaluate the original constitutive branches at new drive positions.
    ref = flat.history(key, flex)
    index = [0, flat.AT, flat.AT + 1, -1]
    drive = np.interp(np.arange(COUNT), [START, EVENT - 1, EVENT, STOP], ref["drive"][index])
    slip, force = flat.equilibrium(key, drive, sum(flex))
    bar, grip, frame = np.outer(flex, force)
    h = {
        "drive": drive,
        "force": force,
        "bar": bar,
        "grip": grip,
        "frame": frame,
        "slip": slip,
        "jaw": drive - frame - grip,
        "gap": slip - flat.DEPTH[key],
    }
    for name, values in h.items():
        np.testing.assert_allclose(values[[0, EVENT - 1, EVENT, -1]], ref[name][index], rtol=0, atol=1.0e-9)
    # The original audit uses F60/F61. Shift to that origin without decimating the release.
    # Verify the full loading history as well, including B's gradual sliding.
    np.testing.assert_allclose(h["jaw"] - bar, slip, atol=1e-8, rtol=0)
    if np.min(np.diff(slip)) < -1e-8 or force.min() < -1e-8 or force.max() * 20 >= 235:
        raise ValueError("Invalid flat loading path")
    report = flat.audit(key, {n: v[EVENT - 1 - flat.AT :] for n, v in h.items()}, flex)
    report.update(
        loaded_frame=EVENT - 1, slipped_frame=EVENT, compliance_mm_per_kN_bar_grip_frame=flex.tolist()
    )
    h = flat.field(key, unit, h)
    h["step"] = np.clip(np.arange(COUNT), START, STOP)
    return h, report


def ramp_steps(first, last, count, fast, reverse=False):
    """Traverse solved step indices with a short speed transition near the release."""
    weights = np.zeros(count)
    weights[-12:] = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, 12))
    if reverse:
        weights = weights[::-1]
    base = (last - first - fast * weights.sum()) / (count - weights.sum())
    if base < 1:
        raise ValueError("Too few solver increments")
    return first + np.rint(np.cumsum(base + (fast - base) * weights)).astype(int)


def spring_steps(old):
    # C's F73..88 in the trial include loss of traction, exit and lateral overshoot.
    left, right = EVENT - 4, EVENT + 11
    step = np.full(COUNT, old[0], dtype=int)
    step[START + 1 : left + 1] = ramp_steps(old[0], old[73], left - START, old[74] - old[73])
    step[left : right + 1] = old[73:89]
    step[right + 1 : STOP + 1] = ramp_steps(old[88], old[-1], STOP - right, old[88] - old[87], True)
    step[STOP + 1 :] = old[-1]
    if np.any(np.diff(step[START : STOP + 1]) <= 0):
        raise ValueError("Repeated or reversed solver state during loading")
    return step


def lateral(folder, old):
    case = single.CASES["cs"]
    raw, energy = single.history(folder, "cs", case)
    step = spring_steps(old["step"])
    h = {n: a[step] for n, a in raw.items() if n not in ("t", "levels")}
    for n, a in h.items():
        np.testing.assert_array_equal(a[EVENT - 4 : EVENT + 12], old[n][73:89])
    h.update(step=step, levels=raw["levels"], time_ms=raw["t"][step])
    h["gauges"] = h["levels"][[6, 18]] + h["edges"][:, :, :, 1][:, [6, 18]].mean(axis=2)
    report = single.events(case, *(h[n] for n in ("jaw", "face", "gap", "force")))
    report.update(preload_energy=energy, free_end_x_min_mm=float(h["face"][:, 7, 0].min()))
    if report["exit_frame"] != EVENT or report["unload_frame"] != EVENT - 1:
        raise ValueError("Changed C release")
    return h, report


def validate(key, h):
    if any(len(x) != COUNT or not np.isfinite(x).all() for n, x in h.items() if n != "levels"):
        raise ValueError("Incomplete trajectory")
    tip = h["face"]
    if np.max(abs(h["edges"][:, 0])) > 1.0e-6:
        raise ValueError("Moving lower end")
    clearance = 55 + h["jaw"] - h["levels"][-1] - tip[:, :, 1].max(axis=1)
    np.testing.assert_allclose(clearance, h["gap"], rtol=0, atol=1.0e-6)
    if np.any(np.diff(h["jaw"]) < -1.0e-5) or np.ptp(h["jaw"][STOP:]) > 1.0e-5:
        raise ValueError("Reversal or missing stop")
    if np.max(np.diff(h["jaw"])) > {"A": 0.40, "B": 0.27, "C": 0.05}[key]:
        raise ValueError("Excessive jaw movement")
    if key in ("A", "B"):
        np.testing.assert_allclose(clearance - clearance[0], h["slip"], rtol=0, atol=1.0e-6)
        if tip[EVENT - 1, 7, 1] - tip[EVENT, 7, 1] < 0.04 or np.diff(h["slip"]).argmax() != EVENT - 1:
            raise ValueError("Missing simultaneous recoil and slip")
    if key == "A":
        if (
            np.max(clearance) >= 0
            or np.ptp(h["slip"][EVENT:]) > 1.0e-6
            or h["force"][-1] - h["force"][EVENT] < 6
        ):
            raise ValueError("Loss of regrip")
    elif (
        np.any(clearance[:EVENT] >= 0)
        or np.any(clearance[EVENT:] <= 0)
        or np.max(abs(h["force"][EVENT:])) >= 0.001
    ):
        raise ValueError("Unstable separation")
    if key == "C":
        if np.ptp(tip[: EVENT - 1, 7, 0]) > 0.01 or tip[:, 7, 0].min() > -0.08 or abs(tip[-1, 7, 0]) > 0.01:
            raise ValueError("Changed eccentric release")
    elif np.max(abs(tip[:, 7, 0])) > 0.0001 or np.max(abs(h["edges"][:, :, :, 0].mean(axis=2))) > 0.0001:
        raise ValueError("Spurious lateral motion")
    if any(
        np.ptp(x[: START + 1], axis=0).max() > 1e-9 or np.ptp(x[STOP:], axis=0).max() > 1e-9
        for n, x in h.items()
        if n != "levels"
    ):
        raise ValueError("Moving during a hold")
    return clearance - clearance[0]


def prepare(data, work):
    work.mkdir(parents=True, exist_ok=True)
    reports = {k: source(data / n) for k, n in SOURCES.items()}
    unit, flex = flat.unit_solution(work, flat.GRIP_K)
    for n in ("unit24.inp", "unit24.dat"):
        if sha256_file(work / n) != reports["A"]["sha256"]["../" + n]:
            raise ValueError("Changed compliance solution")
    for key, path in SOURCES.items():
        dest = work / key
        dest.mkdir(exist_ok=True)
        src = data / path
        old_spec = SampleSpec.from_json(src.parent / "studio.json")
        with np.load(src.parent / "motion.npz") as old:
            if key == "C":
                h, event = lateral(src.parent, old)
            else:
                h, event = axial(key.lower(), unit, flex)
                for n in ("jaw", "face", "force", "edges", "gap", "gauges"):
                    np.testing.assert_allclose(
                        h[n][[0, EVENT - 1, EVENT, -1]], old[n][[0, 60, 61, -1]], atol=1.0e-8, rtol=0
                    )
        relative = validate(key, h)
        # 0.02 mm is a reproducible reporting threshold, not a physical friction criterion.
        first = int(np.flatnonzero(relative > 0.02)[0])
        event.update(
            first_over_002mm_frame=first,
            release_frame=EVENT,
            source=path,
            source_sha256=sha256_file(src),
            expected_labels=reports[key]["expected_labels"],
        )
        timeline = replace(
            old_spec.production.timeline,
            preset_id="complete_a11_12s",
            duration_s=COUNT / FPS,
            load_start_s=START / FPS,
            first_event_s=first / FPS,
            final_separation_s=None,
            post_observe_s=None,
            coasting_duration_s=0.0 if key == "A" else (STOP - EVENT) / FPS,
        )
        camera = replace(
            old_spec.production.studio,
            azimuth_deg=-7.0,
            elevation_deg=2.0,
            offset_xy=(0, -0.065),
            resolution=SIZE,
            eevee_samples=16,
            crf_and_noise=(15, 0.0),
        )
        solver = old_spec.production.solver
        if key == "C":
            solver = replace(solver, fea_mesh_resolution=tuple(reports[key]["mesh"]))
        rule = replace(
            old_spec.experiment.failure_rule,
            coasting_disp_mm=0.0 if key == "A" else float(h["jaw"][-1] - h["jaw"][EVENT]),
        )
        spec = replace(
            old_spec,
            sample_id="complete_" + key,
            title_zh=NAMES[key],
            experiment=replace(old_spec.experiment, failure_rule=rule),
            production=replace(old_spec.production, timeline=timeline, studio=camera, solver=solver),
        )
        spec.to_json(dest / "studio.json")
        np.savez(dest / "motion.npz", **h)
        (dest / "event.json").write_text(json.dumps(event, ensure_ascii=False, indent=2) + "\n")
        with open(dest / "curve.csv", "w", newline="") as out:
            table = csv.writer(out)
            table.writerow(
                [
                    "frame",
                    "screen_s",
                    "traction_kN",
                    "lip_mm",
                    "relative_axial_mm",
                    "signed_gap_mm",
                    "tip_x_mm",
                    "gauge_change_mm",
                    "drive_mm",
                    "solver_ms",
                ]
            )
            span = np.diff(h["gauges"], axis=1).ravel()
            for i in range(COUNT):
                table.writerow(
                    [
                        i,
                        i / FPS,
                        max(0.0, h["force"][i]),
                        h["jaw"][i],
                        relative[i],
                        h["gap"][i],
                        h["face"][i, 7, 0],
                        span[i] - span[0],
                        h["drive"][i] if "drive" in h else "",
                        h["time_ms"][i] if "time_ms" in h else "",
                    ]
                )
        print(key, first, h["gap"][[0, 239, 240, -1]], "peak kN", h["force"].max())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    prepare(args.data, args.work)
