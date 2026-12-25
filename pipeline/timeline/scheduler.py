"""
Layer 3A: Director Timeline Scheduler (PhysicalTrajectory -> RenderTrajectory).

Maps a pure displacement-domain PhysicalTrajectory onto arbitrary video duration_s, fps,
load_start_s, first_event_s, and final_separation_s anchors without re-running physics solvers.
Writes all per-frame render kinematics into `<id>_field.npz` so Layer 4 `render/` remains
100% data-driven with zero imports from Layer 2 `solvers/`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.solvers.base import PhysicalTrajectory, ensure_experiment_matches, ensure_solver_compatible
from pipeline.spec.definitions import SampleSpec
from pipeline.spec.geometry import effective_free_length_mm, measure_elastic_elongations, smoothstep
from pipeline.spec.validator import ValidationError, validate_sample

# Visual pacing for the sudden slip pilot, not a calibrated actuator speed.
SUDDEN_JAW_SPEED_LIMIT_MM_S = 12.0

CSV_COLUMNS: tuple[str, ...] = (
    "frame_idx",
    "time_sec",
    "crosshead_disp_mm",
    "gauge_elong_mm",
    "extensometer_strain",
    "min_area_ratio",
    "local_neck_ratio",
    "load_kN",
    "eng_stress_MPa",
    "true_strain",
    "true_stress_MPa",
    "nominal_load_norm",
    "curve_regime",
)


@dataclass(frozen=True)
class RenderTrajectory:
    sample_id: str
    provenance: str
    driver_mode: str
    populated_spec: SampleSpec
    csv_path: Path
    npz_path: Path
    meta_path: Path
    checkup_png_path: Path | None
    summary: dict[str, Any]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_trajectory_digest(pkg: RenderTrajectory) -> str:
    h = hashlib.sha256()
    h.update(b"csv:")
    h.update(sha256_file(pkg.csv_path).encode("ascii"))
    h.update(b"|npz:")
    h.update(sha256_file(pkg.npz_path).encode("ascii"))
    return h.hexdigest()


def compute_spec_digest(spec: SampleSpec) -> str:
    canonical = json.dumps(spec.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_curve_csv(csv_path: Path, rows: list[dict[str, Any]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(CSV_COLUMNS))
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] for k in CSV_COLUMNS})


def load_curve_csv_rows(csv_path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as fp:
        for r in csv.DictReader(fp):
            item: dict[str, Any] = {"frame_idx": int(r["frame_idx"]), "curve_regime": r.get("curve_regime", "")}
            for col in CSV_COLUMNS:
                if col not in ("frame_idx", "curve_regime"):
                    item[col] = float(r[col])
            rows.append(item)
    return rows


def load_render_trajectory(out_dir: Path, sample_id: str) -> RenderTrajectory:
    meta_path = out_dir / "curves" / f"{sample_id}_meta.json"
    csv_path = out_dir / "curves" / f"{sample_id}.csv"
    npz_path = out_dir / "trajectories" / f"{sample_id}_field.npz"
    png_path = out_dir / "checkups" / f"{sample_id}_curve_4in1.png"
    if not (meta_path.is_file() and csv_path.is_file() and npz_path.is_file()):
        raise FileNotFoundError(f"Incomplete RenderTrajectory for {sample_id!r} under {out_dir}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    spec = SampleSpec.from_dict(meta["populated_spec"])
    return RenderTrajectory(
        sample_id=sample_id,
        provenance=meta["provenance"],
        driver_mode=meta["driver_mode"],
        populated_spec=spec,
        csv_path=csv_path,
        npz_path=npz_path,
        meta_path=meta_path,
        checkup_png_path=png_path if png_path.is_file() else None,
        summary=meta["summary"],
    )


def _post_fracture_coast_mm(
    fr: Any,
    tl: Any,
    post_s: float,
    pre_rate_mm_s: float,
) -> float:
    """Honor FailureRuleSpec.machine_stop_rule consistently across field_3d and multi_tow_rigid drivers."""
    if fr.machine_stop_rule == "断后即停":
        return 0.0
    if fr.machine_stop_rule == "全程不停":
        return max(0.2, pre_rate_mm_s) * max(0.0, post_s)
    # Default: 短续行自动停机
    return float(fr.coasting_disp_mm) * smoothstep(0.0, max(0.01, float(tl.coasting_duration_s)), max(0.0, post_s))


def _schedule_field_3d(
    spec: SampleSpec,
    phys: PhysicalTrajectory,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    ms = spec.experiment.material_specimen
    fr = spec.experiment.failure_rule
    tl = spec.production.timeline
    fps = tl.fps
    total_frames = spec.total_frames
    f_start = round(tl.load_start_s * fps)
    is_fractured = fr.outcome == "完全断裂" and tl.final_separation_s is not None
    f_frac = round(tl.final_separation_s * fps) if (is_fractured and tl.final_separation_s is not None) else total_frames

    step_disps = phys.disps_mm
    end_disp = float(phys.field_arrays.get("end_disp_mm", step_disps[-1]))
    knee_disp = float(phys.field_arrays.get("knee_disp_mm", step_disps[min(14, len(step_disps) - 1)]))
    f_load_span = max(1, (f_frac - 1) - f_start)

    # Anchor first_event_s (e.g. necking onset) strictly onto solved phys.first_event_idx; never silently drop
    f_event: int | None = None
    event_disp: float | None = None
    if tl.first_event_s is not None and phys.first_event_idx is not None:
        cand_f = round(tl.first_event_s * fps)
        cand_d = float(step_disps[min(len(step_disps) - 1, max(0, phys.first_event_idx))])
        if 1e-6 < cand_d < end_disp - 1e-6:
            if not (f_start < cand_f < f_frac - 1):
                raise ValidationError(
                    f"Cannot anchor first_event_s={tl.first_event_s} (F{cand_f}) between load_start (F{f_start}) "
                    f"and final loaded frame (F{f_frac - 1}) before separation (F{f_frac}) at fps={fps}."
                )
            f_event = cand_f
            event_disp = cand_d

    use_knee = tl.displacement_profile == "弹塑双段匀速"
    knee_upper_f = f_event if f_event is not None else (f_frac - 1)
    knee_upper_d = event_disp if event_disp is not None else end_disp
    f_knee = f_start + max(4, round(0.18 * (knee_upper_f - f_start)))
    eff_knee_disp = knee_disp if (1e-6 < knee_disp < 0.70 * knee_upper_d) else (0.12 * knee_upper_d)
    if not use_knee or f_knee >= knee_upper_f or eff_knee_disp >= knee_upper_d - 1e-6:
        use_knee = False
    knee_disp = eff_knee_disp

    a0 = ms.area0_mm2
    a0_mid = float(phys.field_arrays.get("a0_mid_mm2", a0))
    post_gauge_el = float(phys.field_arrays.get("post_gauge_elong_mm", phys.gauge_elongs_mm[-1]))
    post_a_min = float(phys.field_arrays.get("post_a_min_mm2", phys.min_area_ratios[-1] * a0))
    post_a_ref = float(phys.field_arrays.get("post_a_ref_mm2", a0))
    post_e_eng = post_gauge_el / ms.gauge_length_mm
    post_e_true = math.log(a0_mid / max(1e-9, post_a_min))

    n_steps = len(step_disps)
    step_idx_arr = np.arange(n_steps, dtype=np.float64)
    frame_fea_s = np.zeros(total_frames, dtype=np.float64)
    frame_coast_mm = np.zeros(total_frames, dtype=np.float64)
    rows: list[dict[str, Any]] = []

    for i in range(total_frames):
        t_sec = round(i / fps, 6)
        if i < f_start:
            frame_fea_s[i] = 0.0
            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=0.0,
                    gauge_elong_mm=0.0,
                    extensometer_strain=0.0,
                    min_area_ratio=round(float(phys.min_area_ratios[0]), 6),
                    local_neck_ratio=round(float(phys.local_neck_ratios[0]), 6),
                    load_kN=0.0,
                    eng_stress_MPa=0.0,
                    true_strain=0.0,
                    true_stress_MPa=0.0,
                    curve_regime="idle",
                )
            )
        elif i < f_frac:
            if f_event is not None and event_disp is not None:
                if i <= f_event:
                    if use_knee and i <= f_knee:
                        p = (i - f_start) / max(1, f_knee - f_start)
                        target_d = knee_disp * p
                    elif use_knee:
                        p = (i - f_knee) / max(1, f_event - f_knee)
                        target_d = knee_disp + (event_disp - knee_disp) * p
                    else:
                        p = (i - f_start) / max(1, f_event - f_start)
                        target_d = event_disp * p
                else:
                    p = (i - f_event) / max(1, (f_frac - 1) - f_event)
                    target_d = event_disp + (end_disp - event_disp) * p
            else:
                if use_knee and i <= f_knee:
                    p = (i - f_start) / max(1, f_knee - f_start)
                    target_d = knee_disp * p
                elif use_knee:
                    p = (i - f_knee) / max(1, (f_frac - 1) - f_knee)
                    target_d = knee_disp + (end_disp - knee_disp) * p
                else:
                    p = (i - f_start) / f_load_span
                    target_d = end_disp * p
            s_val = float(np.interp(target_d, step_disps, step_idx_arr))
            frame_fea_s[i] = s_val
            near = min(n_steps - 1, max(0, round(s_val)))
            ch_mm = float(np.interp(s_val, step_idx_arr, phys.disps_mm))
            load_kN = float(np.interp(s_val, step_idx_arr, phys.loads_kN))
            gauge_el = float(np.interp(s_val, step_idx_arr, phys.gauge_elongs_mm))
            e_eng = gauge_el / ms.gauge_length_mm
            a_ratio = float(np.interp(s_val, step_idx_arr, phys.min_area_ratios))
            neck_ratio = float(np.interp(s_val, step_idx_arr, phys.local_neck_ratios))
            s_eng = (load_kN * 1000.0) / a0
            a_min_cur = max(1e-9, a_ratio * a0)
            s_true = (load_kN * 1000.0) / a_min_cur
            e_true = float(np.interp(s_val, step_idx_arr, phys.true_strains))
            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=round(ch_mm, 6),
                    gauge_elong_mm=round(gauge_el, 6),
                    extensometer_strain=round(e_eng, 6),
                    min_area_ratio=round(min(1.0, a_ratio), 6),
                    local_neck_ratio=round(min(1.0, neck_ratio), 6),
                    load_kN=round(load_kN, 6),
                    eng_stress_MPa=round(s_eng, 4),
                    true_strain=round(e_true, 6),
                    true_stress_MPa=round(s_true, 4),
                    curve_regime=phys.regimes[near],
                )
            )
        else:
            post_s = (i - f_frac) / fps
            pre_rate_mm_s = end_disp / max(1e-3, f_load_span / fps)
            coast = _post_fracture_coast_mm(fr, tl, post_s, pre_rate_mm_s)
            frame_fea_s[i] = -1.0
            frame_coast_mm[i] = coast
            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=round(end_disp + coast, 6),
                    gauge_elong_mm=round(post_gauge_el, 6),
                    extensometer_strain=round(post_e_eng, 6),
                    min_area_ratio=round(min(1.0, post_a_min / a0), 6),
                    local_neck_ratio=round(min(1.0, post_a_min / max(1e-9, post_a_ref)), 6),
                    load_kN=0.0,
                    eng_stress_MPa=0.0,
                    true_strain=round(post_e_true, 6),
                    true_stress_MPa=0.0,
                    curve_regime="fracture" if i == f_frac else "unloaded",
                )
            )

    npz_payload: dict[str, Any] = {
        "driver_mode": np.array("field_3d"),
        "solver_backend": np.array(phys.backend),
        "frame_fea_s": frame_fea_s,
        "frame_coast_mm": frame_coast_mm,
        **phys.field_arrays,
    }
    extra_summary = {
        "total_frames": total_frames,
        "duration_s": tl.duration_s,
        "fps": fps,
        "full_sep_frame": f_frac if is_fractured else None,
    }
    return rows, npz_payload, extra_summary


def _release_steps(
    phys: PhysicalTrajectory, total: int, onset: int, coast: int, coast_mm: float, fps: int
) -> tuple[np.ndarray, int, int]:
    """Retiming after onset only. Every channel uses the same solved step."""
    first = phys.first_event_idx
    crest = phys.summary["release_crest_step_idx"]
    loss = phys.summary["unload_step_idx"]
    clear = phys.summary["pullout_step_idx"]
    sudden = phys.summary["slip_mode"] == "sudden_release"
    # Resolve the tip recoil separately from travel of the now unloaded jaw.
    tip = phys.field_arrays["step_tip_mm"]
    settled = tip[clear]
    if first is None or not first < crest < loss < clear or tip[loss] <= settled:
        raise ValidationError("Expected solved slip, loaded crest, unloading and tip recoil before exit")
    half = loss + int(np.flatnonzero(tip[loss:clear+1] <= (tip[loss] + settled) / 2)[0])
    if sudden:
        # Only the load drops abruptly. Advance along the solved displacement
        # axis to first clearance, then brake to rest over the requested coast.
        x = phys.disps_mm
        if not loss < half < clear or x[clear] + coast_mm > x[-1]:
            raise ValidationError("Insufficient solved travel for sudden release and braking")
        # Reserve enough samples for pre-peak micro-slip, retaining the
        # one-frame load drop even when the peak is farther from onset.
        jaw = phys.field_arrays["step_jaw_disp_mm"]
        step_limit = SUDDEN_JAW_SPEED_LIMIT_MM_S / fps
        rise = max(1, math.ceil((jaw[crest] - jaw[first]) / step_limit))
        if rise > 3 or 2 * coast_mm / coast > step_limit:
            raise ValidationError("Excessive sudden-release jaw speed for this timing")
        unload = onset + rise + 1
        # Constant deceleration: entry speed = twice the mean braking speed.
        run = max(1, round((x[clear] - x[half]) * coast / (2 * coast_mm)))
        exit_frame = unload + 1 + run
        end = exit_frame + coast
        if end >= total - 1:
            raise ValidationError("Insufficient frames for sudden release, withdrawal and braking")
        steps = np.empty(total)
        steps[:onset] = 0  # Pre-slip samples are scheduled independently.
        steps[onset:unload] = np.linspace(first, crest, rise + 1)
        steps[unload] = loss
        t = np.arange(1, coast + 1) / coast
        positions = np.concatenate((
            np.linspace(x[half], x[clear], run + 1),
            x[clear] + coast_mm * t * (2 - t),
        ))
        steps[unload + 1:end + 1] = np.interp(positions, x[loss:], np.arange(loss, phys.num_steps))
        steps[end + 1:] = steps[end]
        return steps, unload, end

    unload = onset + round(0.74 * (total - onset))
    # Select the first visible exit by the configured remaining travel.
    # Interpolate the solved displacement axis instead of assuming constant speed.
    target = phys.disps_mm[-1] - coast_mm
    if not phys.disps_mm[clear] < target < phys.disps_mm[-1]:
        raise ValidationError("Release coasting must start after geometric exit")
    exit_step = float(np.interp(target, phys.disps_mm, np.arange(phys.num_steps)))
    frames = [onset, unload - 1, unload, unload + 1, unload + 2, unload + 3, unload + 3 + coast]
    steps = [first, crest, loss, half, (half + clear) // 2, exit_step, phys.num_steps - 1]
    if frames[-1] >= total - 1 or min(np.diff(frames)) < 1 or min(np.diff(steps)) <= 0:
        raise ValidationError("Insufficient frames or physical steps for slip release")
    return np.interp(np.arange(total), frames, steps), unload, frames[-1]


def _recoil_steps(phys: PhysicalTrajectory, total: int, onset: int, coast: int):
    """Sample in solver order, including recovery at constant jaw displacement."""
    first = phys.first_event_idx
    trigger = phys.summary["release_trigger_step_idx"]
    loss = phys.summary["unload_step_idx"]
    clear = phys.summary["pullout_step_idx"]
    jaw = phys.field_arrays["step_jaw_disp_mm"]
    stop = int(np.flatnonzero(jaw >= jaw[-1] - 1e-5)[0])
    tip = phys.field_arrays["step_tip_mm"]
    trough = clear + int(np.argmin(tip[clear:]))
    # Reserve the last third for the snap and the unloaded hold.
    release = round(total * 2 / 3)
    end = release + coast + 3
    if (first is None or not first < trigger < loss < clear < stop < trough < phys.num_steps - 1
            or not onset < release or end >= total - 1 or coast != 3):
        raise ValidationError("Invalid recoil timing or insufficient recovery samples")
    steps = np.interp(np.arange(total),
                      [onset, release, release + 1, release + 2, release + coast, end - 2, end],
                      [first, trigger, loss, max(clear, (loss + stop) / 2), stop, trough, phys.num_steps - 1])
    return steps, release + 1, end


def _schedule_rigid_slide(
    spec: SampleSpec,
    phys: PhysicalTrajectory,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    ms = spec.experiment.material_specimen
    tl = spec.production.timeline
    fps = tl.fps
    total_frames = spec.total_frames
    f_start = round(tl.load_start_s * fps)
    f_slip = round((tl.first_event_s or max(tl.load_start_s + 0.5, 2.6)) * fps)
    n_steps = phys.num_steps
    s_first = phys.first_event_idx if phys.first_event_idx is not None else min(48, n_steps - 1)
    src_idx = np.arange(n_steps, dtype=np.float64)

    step_slip = phys.field_arrays["step_slip_mm"]
    step_rem = phys.field_arrays["step_rem_contact_mm"]
    step_eps = phys.field_arrays["step_eps_uni"]
    step_out = phys.field_arrays["step_is_pulled_out"]

    a0 = ms.area0_mm2
    k_m = spec.experiment.apparatus_clamp.machine_stiffness_kN_per_mm
    frame_ch = np.zeros(total_frames, dtype=np.float64)
    frame_jaw = np.zeros(total_frames, dtype=np.float64)
    frame_bar_lip = np.zeros(total_frames, dtype=np.float64)
    frame_eps = np.zeros(total_frames, dtype=np.float64)
    frame_slip = np.zeros(total_frames, dtype=np.float64)
    frame_rem = np.full(total_frames, spec.experiment.apparatus_clamp.embed_length_mm, dtype=np.float64)
    frame_out = np.zeros(total_frames, dtype=np.int64)
    rows: list[dict[str, Any]] = []
    pullout_frame: int | None = None
    release = spec.experiment.apparatus_clamp.slip_mode != "natural"
    recoil = spec.experiment.apparatus_clamp.slip_mode == "specimen_recoil"
    release_summary = {}
    release_payload = {}
    if release:
        coast = round(tl.coasting_duration_s * fps)
        if recoil:
            step_map, unload_frame, travel_end = _recoil_steps(phys, total_frames, f_slip, coast)
        else:
            step_map, unload_frame, travel_end = _release_steps(
                phys, total_frames, f_slip, coast, spec.experiment.failure_rule.coasting_disp_mm, fps
            )
        frame_tip = np.zeros(total_frames)
        release_payload = {"frame_tip_mm": frame_tip}
        release_summary = {"unload_frame": unload_frame, "travel_end_frame": travel_end}
        if recoil:
            release_summary.update(release_frame=unload_frame - 1, jaw_stop_frame=unload_frame - 1 + coast)
            axis = phys.field_arrays["step_axis_mm"]
            frame_axis = np.zeros((total_frames, axis.shape[1]))
            release_payload.update(frame_axis_mm=frame_axis)

    for i in range(total_frames):
        t_sec = round(i / fps, 6)
        if i < f_start:
            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=0.0,
                    gauge_elong_mm=0.0,
                    extensometer_strain=0.0,
                    min_area_ratio=1.0,
                    local_neck_ratio=1.0,
                    load_kN=0.0,
                    eng_stress_MPa=0.0,
                    true_strain=0.0,
                    true_stress_MPa=0.0,
                    curve_regime="idle",
                )
            )
            continue

        if i < f_slip:
            pre_end_s = max(0, s_first - 1)
            s_val = pre_end_s * ((i - f_start) / max(1, (f_slip - 1) - f_start)) if (f_slip - 1) > f_start else 0.0
        elif release:
            s_val = step_map[i]
        else:
            p_after = (i - f_slip) / max(1, (total_frames - 1) - f_slip)
            s_val = s_first + (n_steps - 1 - s_first) * p_after
        near = min(n_steps - 1, max(0, round(s_val)))
        is_out = bool(step_out[near] > 0)
        if is_out and pullout_frame is None:
            pullout_frame = i

        ch_mm = float(np.interp(s_val, src_idx, phys.disps_mm))
        load_kN = 0.0 if is_out else float(np.interp(s_val, src_idx, phys.loads_kN))
        if recoil:
            lo, hi = math.floor(s_val), math.ceil(s_val)
            frame_axis[i] = axis[lo] + (s_val - lo) * (axis[hi] - axis[lo])
        relaxed = is_out and not recoil
        gauge_el = 0.0 if relaxed else float(np.interp(s_val, src_idx, phys.gauge_elongs_mm))
        e_eng = gauge_el / ms.gauge_length_mm
        a_ratio = 1.0 if relaxed else float(np.interp(s_val, src_idx, phys.min_area_ratios))
        s_eng = (load_kN * 1000.0) / a0
        s_true = (load_kN * 1000.0) / max(1e-9, a_ratio * a0)
        e_true = math.log(1.0 + (e_eng if recoil else max(0.0, e_eng)))

        eps_i = 0.0 if relaxed else float(np.interp(s_val, src_idx, step_eps))
        slip_i = ch_mm if is_out else float(np.interp(s_val, src_idx, step_slip))
        jaw_mm = ch_mm if is_out else max(0.0, ch_mm - load_kN / k_m)
        bar_lip_mm = 0.0 if is_out else max(0.0, jaw_mm - slip_i)

        frame_ch[i] = ch_mm
        frame_jaw[i] = jaw_mm
        frame_bar_lip[i] = bar_lip_mm
        frame_eps[i] = eps_i
        if release:
            frame_tip[i] = np.interp(s_val, src_idx, phys.field_arrays["step_tip_mm"])
            frame_bar_lip[i] = np.interp(s_val, src_idx, phys.field_arrays["step_bar_lip_mm"])
            slip_i = jaw_mm - frame_bar_lip[i]
        frame_slip[i] = slip_i
        frame_rem[i] = 0.0 if is_out else float(np.interp(s_val, src_idx, step_rem))
        frame_out[i] = 1 if is_out else 0

        rows.append(
            dict(
                frame_idx=i,
                time_sec=t_sec,
                crosshead_disp_mm=round(ch_mm, 6),
                gauge_elong_mm=round(gauge_el, 6),
                extensometer_strain=round(e_eng, 6),
                min_area_ratio=round(min(1.0, a_ratio), 6),
                local_neck_ratio=1.0,
                load_kN=round(load_kN, 6),
                eng_stress_MPa=round(s_eng, 4),
                true_strain=round(e_true, 6),
                true_stress_MPa=round(s_true, 4),
                curve_regime="pulled_out" if is_out else phys.regimes[near],
            )
        )

    if spec.experiment.apparatus_clamp.slip_mode == "sudden_release":
        if np.max(np.abs(np.diff(frame_jaw))) * fps > SUDDEN_JAW_SPEED_LIMIT_MM_S:
            raise ValidationError("Excessive sudden-release jaw speed")
        # max_crosshead_disp_mm in phys.summary covers the entire solver run.
        release_summary["rendered_max_crosshead_disp_mm"] = max(row["crosshead_disp_mm"] for row in rows)
    npz_payload: dict[str, Any] = {
        **release_payload,
        "driver_mode": np.array("rigid_slide"),
        "solver_backend": np.array(phys.backend),
        "frame_crosshead_mm": frame_ch,
        "frame_jaw_disp_mm": frame_jaw,
        "frame_bar_lip_mm": frame_bar_lip,
        "frame_eps_uni": frame_eps,
        "frame_slip_mm": frame_slip,
        "frame_rem_contact_mm": frame_rem,
        "frame_is_pulled_out": frame_out,
        "pullout_frame": np.array(pullout_frame if pullout_frame is not None else -1, dtype=np.int64),
    }
    extra_summary = {
        "total_frames": total_frames,
        "duration_s": tl.duration_s,
        "fps": fps,
        **release_summary,
        "slip_onset_frame": f_slip,
        "pullout_frame": pullout_frame,
    }
    return rows, npz_payload, extra_summary


def _schedule_multi_tow_rigid(
    spec: SampleSpec,
    phys: PhysicalTrajectory,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    ms = spec.experiment.material_specimen
    fr = spec.experiment.failure_rule
    tl = spec.production.timeline
    fps = tl.fps
    total_frames = spec.total_frames
    f_start = round(tl.load_start_s * fps)
    is_fractured = fr.outcome == "完全断裂" and tl.final_separation_s is not None
    prog = max(1, fr.progression_steps or 1) if is_fractured else 1
    f_sep = round(tl.final_separation_s * fps) if (is_fractured and tl.final_separation_s is not None) else None
    f_tear_start = (f_sep - (prog - 1)) if f_sep is not None else total_frames

    n_pre = int(phys.field_arrays["n_pre_steps"])
    step_eps = phys.field_arrays["step_eps_uni"]
    step_delam = phys.field_arrays["step_active_delam_stage"]
    step_wedge = phys.field_arrays["step_wedge_open_frac"]
    step_rupt = phys.field_arrays["step_rupture_step"]
    step_sep = phys.field_arrays["step_fully_separated"]

    # Map solved delamination indices onto video frames while honoring tl.first_event_s anchor
    pre_load_frames = max(1, (f_tear_start - 1) - f_start)
    raw_delam_steps = [int(x) for x in phys.field_arrays.get("delam_step_indices", np.array([], dtype=np.int64)).tolist()]
    delam_steps = [max(1, min(n_pre - 1, s)) for s in raw_delam_steps if 0 < s < n_pre]
    delam_drop_frames: list[int] = []
    f_anchor: int | None = None
    s_anchor: int | None = None

    if delam_steps and tl.first_event_s is not None:
        cand_f = round(tl.first_event_s * fps)
        max_delam_f = f_tear_start - 2
        n_stages = len(delam_steps)
        if not (f_start + 1 < cand_f <= max_delam_f) or (cand_f + 3 * (n_stages - 1) > max_delam_f):
            raise ValidationError(
                f"Cannot schedule {n_stages} CFRP delamination stage(s) starting at first_event_s={tl.first_event_s} "
                f"(F{cand_f}) with >=3-frame spacing strictly before tear onset F{f_tear_start} (max F{max_delam_f}) at fps={fps}."
            )
        f_anchor = cand_f
        s_anchor = delam_steps[0]
        mapped = [f_anchor]
        curve_end_f = f_tear_start - 1
        for idx_s, s_k in enumerate(delam_steps[1:], start=1):
            if n_pre > s_anchor:
                frac = (s_k - s_anchor) / max(1, n_pre - s_anchor)
                f_k = f_anchor + round(frac * (curve_end_f - f_anchor))
            else:
                f_k = mapped[-1] + 3
            stage_upper = max_delam_f - 3 * (n_stages - 1 - idx_s)
            mapped.append(max(mapped[-1] + 3, min(stage_upper, f_k)))
        delam_drop_frames = mapped
    elif delam_steps:
        n_stages = len(delam_steps)
        min_f = f_start + 2
        max_delam_f = f_tear_start - 2
        if min_f + 3 * (n_stages - 1) > max_delam_f:
            raise ValidationError(
                f"Timeline pre-tear span too short for {n_stages} CFRP delamination stage(s) before F{f_tear_start}."
            )
        mapped = []
        for idx_s, s_k in enumerate(delam_steps):
            f_k = f_start + round((s_k / max(1, n_pre)) * pre_load_frames)
            lo = min_f if idx_s == 0 else (mapped[-1] + 3)
            hi = max_delam_f - 3 * (n_stages - 1 - idx_s)
            mapped.append(max(lo, min(hi, f_k)))
        delam_drop_frames = mapped

    # Build one shared strictly-monotonic piecewise-linear frame->step knot map so EVERY delamination
    # stage activation, early splinter release, and CSV load drop fall on the exact same video frame,
    # while preserving each drop's immediately preceding solved local peak on frame (df_k - 1).
    if delam_drop_frames:
        kf_list: list[float] = [float(f_start)]
        ks_list: list[float] = [0.0]
        prev_s = 0
        for df_k, sk in zip(delam_drop_frames, delam_steps):
            if sk > prev_s + 1:
                s_pk = prev_s + int(np.argmax(phys.loads_kN[prev_s:sk]))
                if prev_s < s_pk < sk and (df_k - 1) > int(kf_list[-1]):
                    kf_list.append(float(df_k - 1))
                    ks_list.append(float(s_pk))
            kf_list.append(float(df_k))
            ks_list.append(float(sk))
            prev_s = sk
        kf_list.append(float(f_tear_start - 1))
        ks_list.append(float(n_pre))
        knot_frames = np.array(kf_list, dtype=np.float64)
        knot_steps = np.array(ks_list, dtype=np.float64)
    else:
        knot_frames = np.array([float(f_start), float(f_tear_start - 1)], dtype=np.float64)
        knot_steps = np.array([0.0, float(n_pre)], dtype=np.float64)

    pre_idx = np.arange(n_pre + 1, dtype=np.float64)
    a0 = ms.area0_mm2
    k_m = spec.experiment.apparatus_clamp.machine_stiffness_kN_per_mm
    l_free_eff = effective_free_length_mm(ms.free_length_mm)
    sep_base_disp = float(phys.disps_mm[phys.separation_idx]) if phys.separation_idx is not None else float(phys.disps_mm[-1])
    pre_rate_mm_s = sep_base_disp / max(1e-3, pre_load_frames / fps)

    frame_ch = np.zeros(total_frames, dtype=np.float64)
    frame_jaw = np.zeros(total_frames, dtype=np.float64)
    frame_eps = np.zeros(total_frames, dtype=np.float64)
    frame_delam = np.zeros(total_frames, dtype=np.int64)
    frame_wedge = np.zeros(total_frames, dtype=np.float64)
    frame_rupt = np.full(total_frames, -1, dtype=np.int64)
    frame_sep_flag = np.zeros(total_frames, dtype=np.int64)
    rows: list[dict[str, Any]] = []

    for i in range(total_frames):
        t_sec = round(i / fps, 6)
        if i < f_start:
            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=0.0,
                    gauge_elong_mm=0.0,
                    extensometer_strain=0.0,
                    min_area_ratio=1.0,
                    local_neck_ratio=1.0,
                    load_kN=0.0,
                    eng_stress_MPa=0.0,
                    true_strain=0.0,
                    true_stress_MPa=0.0,
                    curve_regime="idle",
                )
            )
            continue

        if i < f_tear_start:
            s_val = float(np.interp(float(i), knot_frames, knot_steps))
            near = min(n_pre, max(0, round(s_val)))
            ch_mm = float(np.interp(s_val, pre_idx, phys.disps_mm[: n_pre + 1]))
            load_kN = float(np.interp(s_val, pre_idx, phys.loads_kN[: n_pre + 1]))
            gauge_el = float(np.interp(s_val, pre_idx, phys.gauge_elongs_mm[: n_pre + 1]))
            e_eng = gauge_el / ms.gauge_length_mm
            a_ratio = float(np.interp(s_val, pre_idx, phys.min_area_ratios[: n_pre + 1]))
            s_eng = (load_kN * 1000.0) / a0
            s_true = (load_kN * 1000.0) / max(1e-9, a_ratio * a0)
            e_true = math.log(1.0 + max(0.0, e_eng))

            # Derive active delamination stage and discrete curve_regime strictly from the same
            # frame triggers (zero round(s_val) 1-frame lead/lag skew).
            act_stage = 0
            open_frac = 0.0
            for st_idx, df_trig in enumerate(delam_drop_frames, start=1):
                if i >= df_trig:
                    act_stage = st_idx
                    open_frac = smoothstep(0.0, 5.0, float(i - df_trig))

            if delam_drop_frames:
                if act_stage == 0:
                    regime_i = "toe_in" if (i - f_start) < max(2, (delam_drop_frames[0] - f_start) // 10) else "elastic"
                else:
                    df_cur = delam_drop_frames[act_stage - 1]
                    next_df = delam_drop_frames[act_stage] if act_stage < len(delam_drop_frames) else None
                    # Truncate prior stage's delam_drop strictly before next stage's pre-drop peak (next_df - 1)
                    max_drop_f = min(df_cur + 4, next_df - 2) if next_df is not None else (df_cur + 4)
                    regime_i = "delam_drop" if i <= max_drop_f else "delam_reload"
            else:
                regime_i = phys.regimes[near]

            jaw_mm = max(0.0, ch_mm - load_kN / k_m)
            frame_ch[i] = ch_mm
            frame_jaw[i] = jaw_mm
            frame_eps[i] = jaw_mm / max(1e-9, l_free_eff)
            frame_delam[i] = act_stage if delam_drop_frames else int(step_delam[near])
            frame_wedge[i] = open_frac if delam_drop_frames else float(step_wedge[near])
            frame_rupt[i] = -1
            frame_sep_flag[i] = 0

            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=round(ch_mm, 6),
                    gauge_elong_mm=round(gauge_el, 6),
                    extensometer_strain=round(e_eng, 6),
                    min_area_ratio=round(min(1.0, a_ratio), 6),
                    local_neck_ratio=1.0,
                    load_kN=round(load_kN, 6),
                    eng_stress_MPa=round(s_eng, 4),
                    true_strain=round(e_true, 6),
                    true_stress_MPa=round(s_true, 4),
                    curve_regime=regime_i,
                )
            )
        elif f_sep is not None and i < f_sep:
            df = i - f_tear_start
            phys_idx = min(phys.num_steps - 1, (n_pre + 1) + df)
            ch_mm = float(phys.disps_mm[phys_idx])
            load_kN = float(phys.loads_kN[phys_idx])
            gauge_el = float(phys.gauge_elongs_mm[phys_idx])
            e_eng = gauge_el / ms.gauge_length_mm
            a_ratio = float(phys.min_area_ratios[phys_idx])
            neck_r = float(phys.local_neck_ratios[phys_idx])
            s_eng = (load_kN * 1000.0) / a0
            s_true = (load_kN * 1000.0) / max(1e-9, a_ratio * a0)
            e_true = math.log(1.0 + max(0.0, e_eng))

            jaw_mm = max(0.0, ch_mm - load_kN / k_m)
            frame_ch[i] = ch_mm
            frame_jaw[i] = jaw_mm
            frame_eps[i] = jaw_mm / max(1e-9, l_free_eff)
            frame_delam[i] = len(delam_drop_frames)
            frame_wedge[i] = 1.0 if delam_drop_frames else 0.0
            frame_rupt[i] = int(step_rupt[phys_idx])
            frame_sep_flag[i] = int(step_sep[phys_idx])

            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=round(ch_mm, 6),
                    gauge_elong_mm=round(gauge_el, 6),
                    extensometer_strain=round(e_eng, 6),
                    min_area_ratio=round(a_ratio, 6),
                    local_neck_ratio=round(neck_r, 6),
                    load_kN=round(load_kN, 6),
                    eng_stress_MPa=round(s_eng, 4),
                    true_strain=round(e_true, 6),
                    true_stress_MPa=round(s_true, 4),
                    curve_regime="fracture",
                )
            )
        else:
            assert f_sep is not None
            post_s = max(0, i - f_sep) / fps
            coast = _post_fracture_coast_mm(fr, tl, post_s, pre_rate_mm_s)
            ch_mm = sep_base_disp + coast

            frame_ch[i] = ch_mm
            frame_jaw[i] = ch_mm
            frame_eps[i] = 0.0
            frame_delam[i] = len(delam_drop_frames)
            frame_wedge[i] = 1.0 if delam_drop_frames else 0.0
            frame_rupt[i] = prog - 1
            frame_sep_flag[i] = 1

            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=round(ch_mm, 6),
                    gauge_elong_mm=0.0,
                    extensometer_strain=0.0,
                    min_area_ratio=0.0,
                    local_neck_ratio=0.0,
                    load_kN=0.0,
                    eng_stress_MPa=0.0,
                    true_strain=0.0,
                    true_stress_MPa=0.0,
                    curve_regime="fracture" if i == f_sep else "unloaded",
                )
            )

    npz_payload: dict[str, Any] = {
        "driver_mode": np.array("multi_tow_rigid"),
        "solver_backend": np.array(phys.backend),
        "frame_crosshead_mm": frame_ch,
        "frame_jaw_disp_mm": frame_jaw,
        "frame_eps_uni": frame_eps,
        "frame_active_delam_stage": frame_delam,
        "frame_wedge_open_frac": frame_wedge,
        "frame_rupture_step": frame_rupt,
        "frame_fully_separated": frame_sep_flag,
        "delam_drop_frames": np.array(delam_drop_frames, dtype=np.int64),
        "tear_start_frame": np.array(f_tear_start if f_sep is not None else -1, dtype=np.int64),
        "full_sep_frame": np.array(f_sep if f_sep is not None else -1, dtype=np.int64),
    }
    extra_summary = {
        "total_frames": total_frames,
        "duration_s": tl.duration_s,
        "fps": fps,
        "delam_drop_frames": delam_drop_frames,
        "tear_start_frame": f_tear_start if f_sep is not None else None,
        "full_sep_frame": f_sep,
    }
    return rows, npz_payload, extra_summary


def schedule_render_trajectory(
    spec: SampleSpec,
    phys: PhysicalTrajectory,
    out_dir: Path,
    *,
    plot_checkup: bool = True,
) -> RenderTrajectory:
    """
    Map a displacement-domain PhysicalTrajectory onto spec.production.timeline and write
    standardized RenderTrajectory artifacts (.csv, _field.npz, _meta.json, optional 4-in-1 .png).
    """
    ensure_experiment_matches(spec, phys)
    ensure_solver_compatible(spec, phys)
    populated_spec = spec.with_measured_deformation(phys.measured_deformation)
    validate_sample(populated_spec, allow_populated_d2_d6=True)

    if phys.driver_mode == "field_3d":
        rows, npz_payload, sched_summary = _schedule_field_3d(populated_spec, phys)
    elif phys.driver_mode == "rigid_slide":
        rows, npz_payload, sched_summary = _schedule_rigid_slide(populated_spec, phys)
    elif phys.driver_mode == "multi_tow_rigid":
        rows, npz_payload, sched_summary = _schedule_multi_tow_rigid(populated_spec, phys)
    else:
        raise ValueError(f"Unsupported PhysicalTrajectory driver_mode: {phys.driver_mode!r}")

    f_max = max(r["load_kN"] for r in rows) or 1.0
    for r in rows:
        r["nominal_load_norm"] = round(min(1.0, max(0.0, r["load_kN"] / f_max)), 6)

    csv_path = out_dir / "curves" / f"{spec.sample_id}.csv"
    write_curve_csv(csv_path, rows)

    npz_path = out_dir / "trajectories" / f"{spec.sample_id}_field.npz"
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(npz_path, **npz_payload)

    summary = {
        **phys.summary,
        **sched_summary,
        "experiment_sha256": phys.experiment_sha256,
        "measured_D2_D6": populated_spec.to_dict()["measured_deformation"],
    }
    meta_path = out_dir / "curves" / f"{spec.sample_id}_meta.json"
    meta_payload = {
        "sample_id": spec.sample_id,
        "provenance": phys.provenance,
        "driver_mode": phys.driver_mode,
        "populated_spec": populated_spec.to_dict(),
        "summary": summary,
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    pkg = RenderTrajectory(
        sample_id=spec.sample_id,
        provenance=phys.provenance,
        driver_mode=phys.driver_mode,
        populated_spec=populated_spec,
        csv_path=csv_path,
        npz_path=npz_path,
        meta_path=meta_path,
        checkup_png_path=None,
        summary=summary,
    )
    if plot_checkup:
        png_path = plot_trajectory_checkup(pkg, out_dir / "checkups" / f"{spec.sample_id}_curve_4in1.png")
        pkg = replace(pkg, checkup_png_path=png_path)
    return pkg


def plot_trajectory_checkup(pkg: RenderTrajectory, out_png: Path) -> Path:
    """Render 4-in-1 upstream physical verification chart (lazy-imports matplotlib)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["PingFang SC", "Hiragino Sans GB", "Heiti TC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    rows = load_curve_csv_rows(pkg.csv_path)
    t = np.array([r["time_sec"] for r in rows])
    disp = np.array([r["crosshead_disp_mm"] for r in rows])
    g_el = np.array([r["gauge_elong_mm"] for r in rows])
    e_eng = np.array([r["extensometer_strain"] for r in rows]) * 100.0
    e_true = np.array([r["true_strain"] for r in rows]) * 100.0
    s_eng = np.array([r["eng_stress_MPa"] for r in rows])
    s_true = np.array([r["true_stress_MPa"] for r in rows])
    load = np.array([r["load_kN"] for r in rows])
    a_rat = np.array([r["min_area_ratio"] for r in rows])

    fig, axes = plt.subplots(2, 2, figsize=(12.5, 8.2), dpi=130)
    fig.suptitle(f"{pkg.populated_spec.title_zh}  [{pkg.provenance}]", fontsize=13, fontweight="bold")

    ax = axes[0, 0]
    ax.plot(disp, load, color="#1D4ED8", lw=2.0)
    ax.set_title("① 载荷 - 横梁总位移 (F - ΔL)")
    ax.set_xlabel("横梁位移 ΔL (mm)")
    ax.set_ylabel("载荷 F (kN)")
    ax.grid(True, alpha=0.3, linestyle="--")

    ax = axes[0, 1]
    pre = load > 1e-4
    ax.plot(e_eng[pre], s_eng[pre], color="#0F766E", lw=2.0, label="工程应力-应变")
    ax.plot(e_true[pre], s_true[pre], color="#B91C1C", lw=1.8, linestyle="--", label="真应力-真应变")
    ax.set_title("② 工程 / 真应力 - 应变对比")
    ax.set_xlabel("应变 (%)")
    ax.set_ylabel("应力 (MPa)")
    ax.legend(loc="best", fontsize=9)
    ax.grid(True, alpha=0.3, linestyle="--")

    ax = axes[1, 0]
    ax.plot(t, disp, color="#334155", lw=1.9, label="横梁总位移 (mm)")
    ax.plot(t, g_el, color="#D97706", lw=2.0, label="标距材料伸长 (mm)")
    ax.set_title("③ 时间轴：横梁位移 vs 标距材料伸长")
    ax.set_xlabel("时间 t (s)")
    ax.set_ylabel("位移 / 伸长 (mm)")
    ax.legend(loc="best", fontsize=9)
    ax.grid(True, alpha=0.3, linestyle="--")

    ax = axes[1, 1]
    ax.plot(t, a_rat, color="#7C3AED", lw=2.0, label="最小有效承载截面比 A_min/A_0")
    ax.set_title("④ 有效承载截面比演化")
    ax.set_xlabel("时间 t (s)")
    ax.set_ylabel("A_min / A_0")
    ax.set_ylim(-0.04, 1.06)
    ax.legend(loc="best", fontsize=9)
    ax.grid(True, alpha=0.3, linestyle="--")

    fig.tight_layout(rect=(0, 0, 1, 0.95))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png)
    plt.close(fig)
    return out_png
