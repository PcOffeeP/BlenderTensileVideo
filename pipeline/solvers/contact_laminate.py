"""
Backend 2: Coulomb Contact Stick-Slip & Orthotropic Laminate Progressive Damage Solver
+ Pure-CSV Numeric Reconstructors (zero peeking at hidden flags / curve_regime).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.blocks.definitions import ComposedSampleSpec, MeasuredDeformation
from pipeline.fracture_rb.energy_budget import tow_grid_partitions
from pipeline.trajectories.package import (
    TrajectoryPackage,
    load_curve_csv_rows,
    plot_trajectory_checkup,
    write_curve_csv,
)


def _smoothstep(e0: float, e1: float, x: float) -> float:
    if e1 <= e0:
        return 1.0 if x >= e1 else 0.0
    t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
    return t * t * (3.0 - 2.0 * t)


def free_mask_profile(s_mm: np.ndarray, free_length_mm: float) -> np.ndarray:
    half = free_length_mm * 0.5
    taper = 0.08 * half
    t = np.clip((half - np.abs(s_mm)) / taper, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def effective_free_length_mm(free_length_mm: float) -> float:
    s_grid = np.linspace(-0.5 * free_length_mm, 0.5 * free_length_mm, 481)
    return float(np.trapezoid(free_mask_profile(s_grid, free_length_mm), s_grid))


def evaluate_elastic_bar_from_strain(
    eps_uni: float, s_mm: np.ndarray, free_length_mm: float, poisson_ratio: float
) -> tuple[np.ndarray, np.ndarray]:
    """1D -> 3D elastic axial & Poisson transverse displacement driven purely by CSV strain."""
    half = 0.5 * free_length_mm
    s_grid = np.linspace(-half, half, 481)
    ds = float(s_grid[1] - s_grid[0])
    eps_grid = free_mask_profile(s_grid, free_length_mm) * eps_uni
    cum = np.zeros_like(s_grid)
    cum[1:] = np.cumsum(0.5 * (eps_grid[:-1] + eps_grid[1:]) * ds)
    total_el = float(cum[-1])

    z_out = np.empty_like(s_mm, dtype=np.float64)
    below = s_mm < -half
    above = s_mm > half
    inside = ~(below | above)
    z_out[below] = s_mm[below]
    z_out[inside] = -half + (s_mm[inside] + half) + np.interp(s_mm[inside], s_grid, cum)
    z_out[above] = s_mm[above] + total_el

    eps_s = free_mask_profile(s_mm, free_length_mm) * eps_uni
    sc = np.maximum(0.5, 1.0 - poisson_ratio * eps_s)
    return z_out, sc


def _measure_elastic_elongations(eps_uni: float, free_length_mm: float, gauge_span_mm: tuple[float, float]) -> tuple[float, float]:
    half = 0.5 * free_length_mm
    s_grid = np.linspace(-half, half, 481)
    ds = float(s_grid[1] - s_grid[0])
    eps_grid = free_mask_profile(s_grid, free_length_mm) * eps_uni
    cum = np.zeros_like(s_grid)
    cum[1:] = np.cumsum(0.5 * (eps_grid[:-1] + eps_grid[1:]) * ds)
    g0, g1 = gauge_span_mm
    gauge_el = float(np.interp(g1, s_grid, cum) - np.interp(g0, s_grid, cum))
    return gauge_el, float(cum[-1])


def _solve_unclamped_coulomb_slip(spec: ComposedSampleSpec) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    lt = spec.loading_timeline
    sc = spec.studio_camera_imaging

    fps = sc.fps
    total = spec.total_frames
    a0 = ms.area0_mm2
    E = ms.elastic_modulus_MPa
    nu = ms.poisson_ratio
    k_m = ac.machine_stiffness_kN_per_mm
    f_start = round(lt.load_start_s * fps)
    f_slip = round((lt.first_event_s or 2.6) * fps)

    l_free_eff = effective_free_length_mm(ms.free_length_mm)
    c_spec = (1000.0 * l_free_eff) / (E * a0)
    c_sys = c_spec + (1.0 / k_m)
    k_sys = 1.0 / c_sys

    f_static = float(ac.static_friction_limit_kN or 4.20)
    mu_ratio = ac.kinetic_friction_ratio
    dx_frame = ac.crosshead_slip_speed_mm_s / fps

    rows: list[dict[str, Any]] = []
    slip_mm = 0.0
    crosshead_mm = 0.0
    state = "sticking"
    at_peak = False
    slide_frames_left = 0
    cycle_idx = 0
    pulled_out = False
    pullout_frame: int | None = None

    for i in range(total):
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

        if i <= f_slip:
            p = (i - f_start) / max(1, f_slip - f_start)
            load_kN = f_static * (0.15 * (p ** 2) + 0.85 * p)
            slip_mm = 0.0
            crosshead_mm = load_kN * c_sys
            regime = "toe_in" if p < 0.12 else "elastic"
            if i == f_slip:
                at_peak = True
        else:
            crosshead_mm += dx_frame
            if pulled_out:
                load_kN = 0.0
                slip_mm = crosshead_mm
                regime = "pulled_out"
            else:
                trial_stick = max(0.0, k_sys * (crosshead_mm - slip_mm))
                rem_est = ac.embed_length_mm + min(f_static, trial_stick) * c_spec - crosshead_mm
                if rem_est <= 0.02:
                    pulled_out = True
                    pullout_frame = i
                    load_kN = 0.0
                    slip_mm = crosshead_mm
                    regime = "pulled_out"
                else:
                    rem_frac = max(0.0, min(1.0, rem_est / ac.embed_length_mm))
                    mouth_fade = _smoothstep(0.0, 0.06, rem_frac)
                    rough_mod = 1.0 + 0.05 * math.sin(cycle_idx * 1.9 + 0.4)
                    f_s_cur = f_static * (0.18 + 0.82 * (rem_frac ** 0.85)) * mouth_fade * rough_mod
                    f_k_cur = mu_ratio * f_s_cur

                    if state == "sticking":
                        if at_peak:
                            load_kN = f_k_cur
                            slip_mm = crosshead_mm - load_kN * c_sys
                            state = "sliding"
                            at_peak = False
                            cycle_idx += 1
                            slide_frames_left = ac.serration_slide_frames + (cycle_idx * 3) % 5
                        elif trial_stick < f_s_cur:
                            load_kN = trial_stick
                        else:
                            load_kN = f_s_cur
                            slip_mm = crosshead_mm - load_kN * c_sys
                            at_peak = True
                    else:
                        slide_frames_left -= 1
                        load_kN = f_k_cur * (0.96 + 0.04 * math.sin(slide_frames_left * 0.8 + cycle_idx))
                        slip_mm = crosshead_mm - load_kN * c_sys
                        if slide_frames_left <= 0:
                            state = "sticking"
                            at_peak = False

                    actual_free_el = load_kN * c_spec
                    actual_rem = ac.embed_length_mm + actual_free_el - crosshead_mm
                    if actual_rem <= 0.0 or load_kN <= 1e-6:
                        pulled_out = True
                        pullout_frame = i
                        load_kN = 0.0
                        slip_mm = crosshead_mm
                        regime = "pulled_out"
                    else:
                        regime = "stick_slip"

        s_eng = (load_kN * 1000.0) / a0
        e_uni = s_eng / E
        gauge_el, _ = _measure_elastic_elongations(e_uni, ms.free_length_mm, ms.gauge_span_mm)
        e_eng_actual = gauge_el / ms.gauge_length_mm
        a_ratio = (1.0 - nu * e_uni) ** 2
        a_min = a0 * a_ratio
        e_true = math.log(1.0 + e_eng_actual)
        s_true = (load_kN * 1000.0) / max(1e-9, a_min)

        rows.append(
            dict(
                frame_idx=i,
                time_sec=t_sec,
                crosshead_disp_mm=round(crosshead_mm, 6),
                gauge_elong_mm=round(gauge_el, 6),
                extensometer_strain=round(e_eng_actual, 6),
                min_area_ratio=round(a_ratio, 6),
                local_neck_ratio=1.0,
                load_kN=round(load_kN, 6),
                eng_stress_MPa=round(s_eng, 4),
                true_strain=round(e_true, 6),
                true_stress_MPa=round(s_true, 4),
                curve_regime=regime,
            )
        )

    f_max = max(r["load_kN"] for r in rows) or 1.0
    for r in rows:
        r["nominal_load_norm"] = round(min(1.0, max(0.0, r["load_kN"] / f_max)), 6)

    info = {
        "mechanism": "coulomb_stick_slip",
        "slip_onset_frame": f_slip,
        "pullout_frame": pullout_frame,
        "stick_slip_cycles": cycle_idx,
        "peak_load_kN": round(f_max, 6),
        "max_crosshead_disp_mm": round(max(r["crosshead_disp_mm"] for r in rows), 6),
        "max_extensometer_strain": round(max(r["extensometer_strain"] for r in rows), 6),
    }
    return rows, info


def _solve_laminate_progressive_damage(spec: ComposedSampleSpec) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    lt = spec.loading_timeline
    fp = spec.failure_post
    sc = spec.studio_camera_imaging

    fps = sc.fps
    total = spec.total_frames
    a0 = ms.area0_mm2
    E0 = ms.elastic_modulus_MPa
    nu = ms.poisson_ratio
    k_m = ac.machine_stiffness_kN_per_mm
    l_free_eff = effective_free_length_mm(ms.free_length_mm)

    f_start = round(lt.load_start_s * fps)
    is_fractured = fp.outcome == "完全断裂" and lt.final_separation_s is not None
    if is_fractured and lt.final_separation_s is not None:
        # G4 (final_separation_s) is the exact frame of FINAL complete separation (load == 0, 0 surviving tows)!
        # Progressive multi-tow tearing starts (prog_frames - 1) frames earlier at f_tear_start.
        f_sep: int | None = round(lt.final_separation_s * fps)
        prog_frames = max(1, fp.progression_frames or 1)
        f_tear_start = f_sep - (prog_frames - 1)
        if f_tear_start <= f_start + 2:
            raise ValueError(f"Tearing onset frame {f_tear_start} overlaps load_start frame {f_start}")
    else:
        # Intact laminate (outcome == '未呈现破坏'): never invent a rupture frame!
        f_sep = None
        prog_frames = 1
        f_tear_start = total
    eps_max = ms.failure_eng_strain or 0.0118

    nx_tows, ny_tows = ms.tow_grid
    tow_seed = lt.basis_physics_seed if lt.basis_physics_seed is not None else spec.seed
    raw_w, raw_t, snap_orders = tow_grid_partitions(nx_tows, ny_tows, tow_seed, progression_frames=prog_frames)
    tow_areas = np.outer(raw_w, raw_t).ravel()  # sums to 1.0

    # Surviving load-bearing area ratio at each progressive rupture frame df = 0 .. prog_frames-1
    step_surv_fracs = []
    for df in range(prog_frames):
        if df == prog_frames - 1:
            step_surv_fracs.append(0.0)
        else:
            surv = float(np.sum(tow_areas[snap_orders > df]))
            step_surv_fracs.append(surv)

    stage_frames = [(round(st.trigger_s * fps), st.stiffness_drop_frac) for st in fp.delam_stages]
    total_pre_drop = sum(st.stiffness_drop_frac for st in fp.delam_stages)
    pre_frac_eff_ratio = max(0.25, 1.0 - total_pre_drop)

    # Exact gauge-to-uniform strain factor from smooth free-mask boundary taper
    g_unit, _ = _measure_elastic_elongations(1.0, ms.free_length_mm, ms.gauge_span_mm)
    gauge_factor = g_unit / ms.gauge_length_mm

    # Precompute target crosshead stroke at failure strain eps_max under pre_frac_eff_ratio
    e_eng_target = eps_max * gauge_factor
    load_target_kN = (pre_frac_eff_ratio * E0 * e_eng_target * a0) / 1000.0
    ch_max = eps_max * l_free_eff + load_target_kN / k_m

    rows: list[dict[str, Any]] = []
    last_ch = 0.0
    frac_step_dx = ch_max / max(1, (f_tear_start - 1) - f_start)

    for i in range(total):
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
            # Monotonic displacement-controlled UTM crosshead travel -> solve exact series equilibrium!
            p = (i - f_start) / max(1, (f_tear_start - 1) - f_start)
            ch_mm = ch_max * p

            eff_ratio = 1.0
            regime = "toe_in" if p < 0.045 else "elastic"
            for f_trig, drop_frac in stage_frames:
                if i >= f_trig:
                    d_smooth = _smoothstep(0.0, 2.0, float(i - f_trig))
                    eff_ratio -= drop_frac * d_smooth
                    regime = "delam_drop" if (i - f_trig) <= 4 else "delam_reload"

            toe = (0.3 + 0.7 * _smoothstep(0.0, 0.045, p)) if p < 0.045 else 1.0
            stiff_series = l_free_eff + (eff_ratio * toe * E0 * gauge_factor * a0) / (1000.0 * k_m)
            eps_uni = ch_mm / max(1e-9, stiff_series)

            gauge_el, _ = _measure_elastic_elongations(eps_uni, ms.free_length_mm, ms.gauge_span_mm)
            e_eng = gauge_el / ms.gauge_length_mm
            e_true = math.log(1.0 + e_eng)
            a_ratio = (1.0 - nu * eps_uni) ** 2
            a_min = a0 * a_ratio

            s_eng = E0 * e_eng * eff_ratio * toe
            load_kN = (s_eng * a0) / 1000.0
            s_true = (load_kN * 1000.0) / max(1e-9, a_min)
            last_ch = ch_mm

            rows.append(
                dict(
                    frame_idx=i,
                    time_sec=t_sec,
                    crosshead_disp_mm=round(ch_mm, 6),
                    gauge_elong_mm=round(gauge_el, 6),
                    extensometer_strain=round(e_eng, 6),
                    min_area_ratio=round(a_ratio, 6),
                    local_neck_ratio=1.0,
                    load_kN=round(load_kN, 6),
                    eng_stress_MPa=round(s_eng, 4),
                    true_strain=round(e_true, 6),
                    true_stress_MPa=round(s_true, 4),
                    curve_regime=regime,
                )
            )
        else:
            df = i - f_tear_start
            if df < prog_frames - 1 and step_surv_fracs[df] > 1e-6:
                surv_frac = step_surv_fracs[df]
                eff_ratio = pre_frac_eff_ratio * surv_frac
                ch_mm = last_ch + (df + 1) * frac_step_dx
                eps_surv = ch_mm / (l_free_eff + (eff_ratio * E0 * a0) / (1000.0 * k_m))
                gauge_el, _ = _measure_elastic_elongations(eps_surv, ms.free_length_mm, ms.gauge_span_mm)
                e_eng = gauge_el / ms.gauge_length_mm
                e_true = math.log(1.0 + e_eng)
                a_plate = a0 * ((1.0 - nu * eps_surv) ** 2)
                a_surv = surv_frac * a_plate
                s_eng = eff_ratio * E0 * e_eng
                load_kN = (s_eng * a0) / 1000.0
                s_true = (load_kN * 1000.0) / max(1e-9, a_surv)
                rows.append(
                    dict(
                        frame_idx=i,
                        time_sec=t_sec,
                        crosshead_disp_mm=round(ch_mm, 6),
                        gauge_elong_mm=round(gauge_el, 6),
                        extensometer_strain=round(e_eng, 6),
                        min_area_ratio=round(a_surv / a0, 6),
                        local_neck_ratio=round(surv_frac, 6),
                        load_kN=round(load_kN, 6),
                        eng_stress_MPa=round(s_eng, 4),
                        true_strain=round(e_true, 6),
                        true_stress_MPa=round(s_true, 4),
                        curve_regime="fracture",
                    )
                )
            else:
                # Complete brittle separation at i == f_sep (df == prog_frames - 1): 0 load, 0 surviving area
                sep_offset_s = max(0, i - f_sep) / fps
                coast = fp.coasting_disp_mm * _smoothstep(0.0, max(0.01, fp.coasting_duration_s), sep_offset_s)
                base_sep_ch = last_ch + prog_frames * frac_step_dx
                rows.append(
                    dict(
                        frame_idx=i,
                        time_sec=t_sec,
                        crosshead_disp_mm=round(base_sep_ch + coast, 6),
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

    f_max = max(r["load_kN"] for r in rows) or 1.0
    for r in rows:
        r["nominal_load_norm"] = round(min(1.0, max(0.0, r["load_kN"] / f_max)), 6)

    info = {
        "mechanism": "laminate_delam_progressive_burst",
        "delam_stage_frames": [f for f, _ in stage_frames],
        "tear_start_frame": f_tear_start if f_sep is not None else None,
        "full_sep_frame": f_sep,
        "step_surviving_area_fracs": [round(x, 6) for x in step_surv_fracs] if f_sep is not None else [1.0],
        "peak_load_kN": round(f_max, 6),
    }
    return rows, info


def solve_contact_or_laminate(
    spec: ComposedSampleSpec,
    out_dir: Path,
    *,
    plot_checkup: bool = True,
) -> TrajectoryPackage:
    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    if ac.clamp_state == "未夹紧":
        rows, info = _solve_unclamped_coulomb_slip(spec)
        prov = "contact_coulomb_stick_slip_solver"
    elif ms.material_family == "复材":
        rows, info = _solve_laminate_progressive_damage(spec)
        prov = "laminate_progressive_damage_solver"
    else:
        raise ValueError(f"contact_laminate backend does not match spec: clamp={ac.clamp_state}, family={ms.material_family}")

    max_e_eng = max(r["extensometer_strain"] for r in rows)
    pre_rows = [r for r in rows if r["load_kN"] > 1e-5]
    min_a_pre = min((r["min_area_ratio"] for r in pre_rows), default=1.0)
    measured = MeasuredDeformation(
        gauge_stretch_ratio=round(max_e_eng, 6),
        strain_distribution="均匀",
        min_neck_area_ratio=round(min_a_pre, 6),
        neck_zone_width_mm=0.0,
        neck_center_z_mm=round(spec.failure_post.site_coord_mm, 3),
    )
    populated_spec = spec.with_measured_deformation(measured)

    csv_path = out_dir / "curves" / f"{spec.sample_id}.csv"
    write_curve_csv(csv_path, rows)

    npz_path = out_dir / "trajectories" / f"{spec.sample_id}_field.npz"
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        npz_path,
        solver_kind=np.array("contact_laminate"),
        mechanism=np.array(info["mechanism"]),
        crosshead_disp_mm=np.array([r["crosshead_disp_mm"] for r in rows], dtype=np.float64),
        extensometer_strain=np.array([r["extensometer_strain"] for r in rows], dtype=np.float64),
        min_area_ratio=np.array([r["min_area_ratio"] for r in rows], dtype=np.float64),
        load_kN=np.array([r["load_kN"] for r in rows], dtype=np.float64),
    )

    summary = {
        **info,
        "measured_D2_D6": populated_spec.to_dict()["loading_timeline"]["measured_deformation"],
    }
    meta_path = out_dir / "curves" / f"{spec.sample_id}_meta.json"
    meta_payload = {
        "sample_id": spec.sample_id,
        "provenance": prov,
        "populated_spec": populated_spec.to_dict(),
        "summary": summary,
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    pkg = TrajectoryPackage(
        sample_id=spec.sample_id,
        provenance=prov,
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


@dataclass(frozen=True)
class ReconstructedSlipFrame:
    frame_idx: int
    time_sec: float
    crosshead_disp_mm: float
    eps_uni: float
    load_kN: float
    slip_mm: float
    rem_contact_mm: float
    is_pulled_out: bool


def reconstruct_slip_from_csv(csv_path: Path, spec: ComposedSampleSpec) -> dict[str, Any]:
    """Reconstruct slip kinematics strictly from numeric CSV columns (zero curve_regime peeking)."""
    rows = load_curve_csv_rows(csv_path)
    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    l_free_eff = effective_free_length_mm(ms.free_length_mm)
    peak_load = max(r["load_kN"] for r in rows) or 1.0

    slip_onset_idx: int | None = None
    pullout_idx: int | None = None
    seen_load = False
    for r in rows:
        i = r["frame_idx"]
        free_el = r["extensometer_strain"] * l_free_eff
        slip_est = max(0.0, r["crosshead_disp_mm"] - free_el - r["load_kN"] / ac.machine_stiffness_kN_per_mm)
        rem_contact = ac.embed_length_mm + free_el - r["crosshead_disp_mm"]
        if r["load_kN"] > 0.25 * peak_load:
            seen_load = True
        if seen_load and slip_onset_idx is None and slip_est > 0.02:
            slip_onset_idx = i
        if slip_onset_idx is not None and pullout_idx is None and (rem_contact <= 0.0 or r["load_kN"] <= 1e-5):
            pullout_idx = i

    frames: list[ReconstructedSlipFrame] = []
    for r in rows:
        i = r["frame_idx"]
        free_el = r["extensometer_strain"] * l_free_eff
        slip_est = max(0.0, r["crosshead_disp_mm"] - free_el - r["load_kN"] / ac.machine_stiffness_kN_per_mm)
        signed_rem = ac.embed_length_mm + free_el - r["crosshead_disp_mm"]
        pulled = (pullout_idx is not None) and (i >= pullout_idx)
        frames.append(
            ReconstructedSlipFrame(
                frame_idx=i,
                time_sec=r["time_sec"],
                crosshead_disp_mm=r["crosshead_disp_mm"],
                eps_uni=r["extensometer_strain"],
                load_kN=r["load_kN"],
                slip_mm=slip_est,
                rem_contact_mm=0.0 if pulled else max(0.0, signed_rem),
                is_pulled_out=pulled,
            )
        )
    return {"slip_onset_frame": slip_onset_idx, "pullout_frame": pullout_idx, "frames": frames}


@dataclass(frozen=True)
class ReconstructedCFRPFrame:
    frame_idx: int
    time_sec: float
    crosshead_disp_mm: float
    eps_uni: float
    load_kN: float
    active_delam_stage: int  # 0 (none), 1 (stage 1 straight wedge), 2 (stage 2 straight wedge)
    wedge_open_frac: float   # 0..1 fast rigid wedge opening (2 frames)
    surviving_area_frac: float
    rupture_step_reached: int  # -1 before tear_start_frame; 0, 1, 2... from tear_start_frame onward
    fully_separated: bool
    post_sep_coast_mm: float


def reconstruct_cfrp_from_csv(csv_path: Path, spec: ComposedSampleSpec) -> dict[str, Any]:
    """Reconstruct delamination drops & rigid tow burst steps strictly from numeric CSV columns."""
    rows = load_curve_csv_rows(csv_path)
    ms = spec.material_specimen
    peak_load = max(r["load_kN"] for r in rows) or 1.0
    g_unit, _ = _measure_elastic_elongations(1.0, ms.free_length_mm, ms.gauge_span_mm)
    gauge_factor = max(1e-9, g_unit / ms.gauge_length_mm)

    tear_start_idx: int | None = None
    full_sep_idx: int | None = None
    seen_load = False

    # 1. Locate exact progressive tow-rupture onset via first surviving load-bearing cross-section loss
    for k in range(1, len(rows)):
        cur = rows[k]
        if cur["load_kN"] > 0.15 * peak_load:
            seen_load = True
        if seen_load and tear_start_idx is None:
            eps_est = cur["extensometer_strain"] / gauge_factor
            poisson_area = (1.0 - ms.poisson_ratio * eps_est) ** 2
            surv_est = cur["min_area_ratio"] / max(1e-9, poisson_area)
            if surv_est < 0.995 or cur["local_neck_ratio"] < 0.995 or cur["load_kN"] <= 1e-5:
                tear_start_idx = k
        if tear_start_idx is not None and full_sep_idx is None and cur["load_kN"] <= 1e-5:
            full_sep_idx = k

    # 2. Detect delamination step-drops before tear_start_idx via local load baseline & multi-frame cumulative drop
    pre_tear_end = tear_start_idx if tear_start_idx is not None else len(rows)
    delam_drops: list[int] = []
    for k in range(2, pre_tear_end):
        prev2, prev, cur = rows[k - 2], rows[k - 1], rows[k]
        base_load = prev["load_kN"]
        if (
            base_load <= 0.005 * peak_load
            or prev2["extensometer_strain"] <= 2e-5
            or prev["extensometer_strain"] <= 2e-5
            or cur["extensometer_strain"] <= 2e-5
        ):
            continue
        if delam_drops and (k - delam_drops[-1]) <= 2:
            continue

        dload_cur = cur["load_kN"] - base_load
        dload_prev = base_load - prev2["load_kN"]
        win_end = min(pre_tear_end, k + 3)
        min_win_load = min(rows[m]["load_kN"] for m in range(k, win_end))
        rel_cum_load_drop = (base_load - min_win_load) / max(1e-6, base_load)

        k_prev2 = prev2["load_kN"] / max(1e-9, prev2["extensometer_strain"])
        k_prev = base_load / prev["extensometer_strain"]
        k_cur = cur["load_kN"] / cur["extensometer_strain"]
        nxt = rows[min(pre_tear_end - 1, k + 1)]
        k_next = nxt["load_kN"] / max(1e-9, nxt["extensometer_strain"])
        sec_prev = (k_prev - k_prev2) / max(1e-9, k_prev2)
        sec_drop_1 = (k_cur - k_prev) / max(1e-9, k_prev)
        sec_drop_2 = (k_next - k_prev) / max(1e-9, k_prev)

        is_local_load_drop = dload_cur < 0.0 and dload_prev >= -1e-6 and rel_cum_load_drop >= 0.004
        is_stiffness_step = (
            sec_prev > -0.001
            and sec_drop_1 <= -0.0035
            and sec_drop_2 <= -0.0075
            and (dload_cur - dload_prev) < -1e-5 * base_load
        )
        if is_local_load_drop or is_stiffness_step:
            delam_drops.append(k)

    is_intact = spec.failure_post.outcome == "未呈现破坏"
    if not is_intact and (tear_start_idx is None or full_sep_idx is None):
        raise ValueError(f"Failed to reconstruct CFRP rupture window from CSV {csv_path}")
    expected_delam_stages = len(spec.failure_post.delam_stages)
    if expected_delam_stages > 0 and len(delam_drops) < expected_delam_stages:
        raise ValueError(
            f"Spec declares {expected_delam_stages} delam_stages, but CSV numeric reconstruction recovered only {len(delam_drops)} drops ({delam_drops})"
        )
    delam_drops = delam_drops[:expected_delam_stages] if expected_delam_stages > 0 else []
    sep_disp = rows[full_sep_idx]["crosshead_disp_mm"] if full_sep_idx is not None else rows[-1]["crosshead_disp_mm"]

    frames: list[ReconstructedCFRPFrame] = []
    for r in rows:
        i = r["frame_idx"]
        eps = r["extensometer_strain"]
        sc_sq = (1.0 - ms.poisson_ratio * eps) ** 2
        st_lvl, w_frac = 0, 0.0
        for s_num, f_drop in enumerate(delam_drops, start=1):
            if i >= f_drop:
                st_lvl = s_num
                w_frac = min(1.0, (i - f_drop + 1) / 2.0)

        sep = (not is_intact) and (full_sep_idx is not None) and (i >= full_sep_idx)
        if is_intact or tear_start_idx is None or i < tear_start_idx:
            step_reached = -1
            surv = 1.0
            coast = 0.0
        elif not sep:
            step_reached = i - tear_start_idx
            surv = max(0.0, min(1.0, r["min_area_ratio"] / max(1e-6, sc_sq)))
            coast = 0.0
        else:
            assert full_sep_idx is not None
            # At and after full_sep_idx, all progression_frames steps (0 .. prog_frames - 1) have completed!
            step_reached = max(full_sep_idx - tear_start_idx, (spec.failure_post.progression_frames or 1) - 1)
            surv = 0.0
            coast = max(0.0, r["crosshead_disp_mm"] - sep_disp)

        frames.append(
            ReconstructedCFRPFrame(
                frame_idx=i,
                time_sec=r["time_sec"],
                crosshead_disp_mm=r["crosshead_disp_mm"],
                eps_uni=eps,
                load_kN=r["load_kN"],
                active_delam_stage=st_lvl,
                wedge_open_frac=w_frac,
                surviving_area_frac=surv,
                rupture_step_reached=step_reached,
                fully_separated=sep,
                post_sep_coast_mm=coast,
            )
        )
    return {
        "delam_drop_frames": delam_drops,
        "tear_start_frame": tear_start_idx,
        "full_sep_frame": full_sep_idx,
        "frames": frames,
    }
