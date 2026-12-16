"""
Transitional displacement-domain A07 CFRP laminate delamination & multi-tow progressive damage solver.

Split cleanly out of the old monolithic contact_laminate.py and operates strictly in dimensionless
physical loading progress (zero video seconds!) so it can be replaced by OpenCourant (/MAT/LAW54 + /MAT/LAW117)
with zero changes to timeline, post_fracture, studio, render, or verify layers.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.spec.definitions import MeasuredDeformation, SampleSpec, experiment_physics_fingerprint
from pipeline.spec.geometry import (
    effective_free_length_mm,
    measure_elastic_elongations,
    smoothstep,
    tow_grid_partitions,
)

from .base import PhysicalTrajectory, save_physical_trajectory


class LaminateTowsLegacySolver:
    """Pure displacement-domain CFRP delamination & multi-tow rupture solver (transitional until OpenCourant)."""

    name = "laminate_tows_legacy"

    def solve(
        self,
        spec: SampleSpec,
        out_dir: Path,
        *,
        force_rerun: bool = False,
    ) -> PhysicalTrajectory:
        ms = spec.experiment.material_specimen
        ac = spec.experiment.apparatus_clamp
        fr = spec.experiment.failure_rule
        if ms.material_family != "复材":
            raise ValueError(f"{self.name} requires material_family='复材', got {ms.material_family!r}")

        a0 = ms.area0_mm2
        E0 = ms.elastic_modulus_MPa
        nu = ms.poisson_ratio
        k_m = ac.machine_stiffness_kN_per_mm
        l_free_eff = effective_free_length_mm(ms.free_length_mm)

        is_fractured = fr.outcome == "完全断裂"
        prog_steps = max(1, fr.progression_steps or 1) if is_fractured else 1
        eps_max = ms.failure_eng_strain or 0.0118

        nx_tows, ny_tows = ms.tow_grid
        raw_w, raw_t, snap_orders = tow_grid_partitions(nx_tows, ny_tows, spec.seed, progression_steps=prog_steps)
        tow_areas = np.outer(raw_w, raw_t).ravel()

        step_surv_fracs = []
        for df in range(prog_steps):
            if df == prog_steps - 1:
                step_surv_fracs.append(0.0)
            else:
                step_surv_fracs.append(float(np.sum(tow_areas[snap_orders > df])))

        total_pre_drop = sum(st.stiffness_drop_frac for st in fr.delam_stages)
        pre_frac_eff_ratio = max(0.25, 1.0 - total_pre_drop)

        g_unit, _ = measure_elastic_elongations(1.0, ms.free_length_mm, ms.gauge_span_mm)
        gauge_factor = g_unit / ms.gauge_length_mm

        e_eng_target = eps_max * gauge_factor
        load_target_kN = (pre_frac_eff_ratio * E0 * e_eng_target * a0) / 1000.0
        ch_max = eps_max * l_free_eff + load_target_kN / k_m

        # High-resolution displacement grid over pre-rupture stroke [0 .. ch_max]
        n_pre = 400
        frac_step_dx = ch_max / max(1, n_pre)

        disps: list[float] = []
        loads: list[float] = []
        gauge_els: list[float] = []
        e_engs: list[float] = []
        min_areas: list[float] = []
        local_necks: list[float] = []
        eng_stresses: list[float] = []
        true_strains: list[float] = []
        true_stresses: list[float] = []
        regimes: list[str] = []
        eps_unis: list[float] = []
        active_delam_stages: list[int] = []
        wedge_open_fracs: list[float] = []
        rupture_steps: list[int] = []
        fully_sep_flags: list[int] = []

        delam_step_indices: list[int] = [round(st.trigger_progress * n_pre) for st in fr.delam_stages]
        delam_stage_tuples = [(round(st.trigger_progress * n_pre), st.stiffness_drop_frac) for st in fr.delam_stages]

        for k in range(n_pre + 1):
            p = k / n_pre
            ch_mm = ch_max * p
            if k == 0:
                disps.append(0.0)
                loads.append(0.0)
                gauge_els.append(0.0)
                e_engs.append(0.0)
                min_areas.append(1.0)
                local_necks.append(1.0)
                eng_stresses.append(0.0)
                true_strains.append(0.0)
                true_stresses.append(0.0)
                regimes.append("idle")
                eps_unis.append(0.0)
                active_delam_stages.append(0)
                wedge_open_fracs.append(0.0)
                rupture_steps.append(-1)
                fully_sep_flags.append(0)
                continue

            eff_ratio = 1.0
            regime = "toe_in" if p < 0.045 else "elastic"
            active_stage = 0
            open_frac = 0.0
            for st_idx, (k_trig, drop_frac) in enumerate(delam_stage_tuples, start=1):
                if k >= k_trig:
                    d_smooth = smoothstep(0.0, 2.0, float(k - k_trig))
                    eff_ratio -= drop_frac * d_smooth
                    active_stage = st_idx
                    open_frac = smoothstep(0.0, 5.0, float(k - k_trig))
                    regime = "delam_drop" if (k - k_trig) <= 4 else "delam_reload"

            toe = (0.3 + 0.7 * smoothstep(0.0, 0.045, p)) if p < 0.045 else 1.0
            stiff_series = l_free_eff + (eff_ratio * toe * E0 * gauge_factor * a0) / (1000.0 * k_m)
            eps_uni = ch_mm / max(1e-9, stiff_series)

            gauge_el, _ = measure_elastic_elongations(eps_uni, ms.free_length_mm, ms.gauge_span_mm)
            e_eng = gauge_el / ms.gauge_length_mm
            e_true = math.log(1.0 + e_eng)
            a_ratio = (1.0 - nu * eps_uni) ** 2
            a_min = a0 * a_ratio
            s_eng = E0 * e_eng * eff_ratio * toe
            load_kN = (s_eng * a0) / 1000.0
            s_true = (load_kN * 1000.0) / max(1e-9, a_min)

            disps.append(ch_mm)
            loads.append(load_kN)
            gauge_els.append(gauge_el)
            e_engs.append(e_eng)
            min_areas.append(a_ratio)
            local_necks.append(1.0)
            eng_stresses.append(s_eng)
            true_strains.append(e_true)
            true_stresses.append(s_true)
            regimes.append(regime)
            eps_unis.append(eps_uni)
            active_delam_stages.append(active_stage)
            wedge_open_fracs.append(open_frac)
            rupture_steps.append(-1)
            fully_sep_flags.append(0)

        tear_start_idx: int | None = None
        sep_idx: int | None = None
        if is_fractured:
            tear_start_idx = len(disps)
            for df in range(prog_steps):
                ch_mm = ch_max + (df + 1) * frac_step_dx
                if df < prog_steps - 1 and step_surv_fracs[df] > 1e-6:
                    surv_frac = step_surv_fracs[df]
                    eff_ratio = pre_frac_eff_ratio * surv_frac
                    eps_surv = ch_mm / (l_free_eff + (eff_ratio * E0 * a0) / (1000.0 * k_m))
                    gauge_el, _ = measure_elastic_elongations(eps_surv, ms.free_length_mm, ms.gauge_span_mm)
                    e_eng = gauge_el / ms.gauge_length_mm
                    e_true = math.log(1.0 + e_eng)
                    a_plate = a0 * ((1.0 - nu * eps_surv) ** 2)
                    a_surv = surv_frac * a_plate
                    s_eng = eff_ratio * E0 * e_eng
                    load_kN = (s_eng * a0) / 1000.0
                    s_true = (load_kN * 1000.0) / max(1e-9, a_surv)

                    disps.append(ch_mm)
                    loads.append(load_kN)
                    gauge_els.append(gauge_el)
                    e_engs.append(e_eng)
                    min_areas.append(a_surv / a0)
                    local_necks.append(surv_frac)
                    eng_stresses.append(s_eng)
                    true_strains.append(e_true)
                    true_stresses.append(s_true)
                    regimes.append("fracture")
                    eps_unis.append(eps_surv)
                    active_delam_stages.append(len(fr.delam_stages))
                    wedge_open_fracs.append(1.0)
                    rupture_steps.append(df)
                    fully_sep_flags.append(0)
                else:
                    sep_idx = len(disps)
                    disps.append(ch_mm)
                    loads.append(0.0)
                    gauge_els.append(0.0)
                    e_engs.append(0.0)
                    min_areas.append(0.0)
                    local_necks.append(0.0)
                    eng_stresses.append(0.0)
                    true_strains.append(0.0)
                    true_stresses.append(0.0)
                    regimes.append("fracture")
                    eps_unis.append(0.0)
                    active_delam_stages.append(len(fr.delam_stages))
                    wedge_open_fracs.append(1.0)
                    rupture_steps.append(prog_steps - 1)
                    fully_sep_flags.append(1)

        loads_arr = np.array(loads, dtype=np.float64)
        e_engs_arr = np.array(e_engs, dtype=np.float64)
        min_areas_arr = np.array(min_areas, dtype=np.float64)
        pre_mask = loads_arr > 1e-5
        min_a_pre = float(np.min(min_areas_arr[pre_mask])) if np.any(pre_mask) else 1.0

        measured = MeasuredDeformation(
            gauge_stretch_ratio=round(float(np.max(e_engs_arr)), 6),
            strain_distribution="均匀",
            min_neck_area_ratio=round(min_a_pre, 6),
            neck_zone_width_mm=0.0,
            neck_center_z_mm=round(fr.site_coord_mm, 3),
        )
        first_event_idx = delam_step_indices[0] if delam_step_indices else (tear_start_idx or n_pre)
        summary: dict[str, Any] = {
            "mechanism": "laminate_delam_progressive_burst",
            "transitional_legacy_solver": True,
            "delam_trigger_progress": [st.trigger_progress for st in fr.delam_stages],
            "tear_start_step_idx": tear_start_idx,
            "full_sep_step_idx": sep_idx,
            "step_surviving_area_fracs": [round(x, 6) for x in step_surv_fracs] if is_fractured else [1.0],
            "peak_load_kN": round(float(np.max(loads_arr)), 6),
        }
        traj = PhysicalTrajectory(
            sample_id=spec.sample_id,
            backend=self.name,
            provenance="laminate_tows_legacy_displacement_solver",
            driver_mode="multi_tow_rigid",
            experiment_sha256=experiment_physics_fingerprint(spec.experiment),
            disps_mm=np.array(disps, dtype=np.float64),
            loads_kN=loads_arr,
            gauge_elongs_mm=np.array(gauge_els, dtype=np.float64),
            extensometer_strains=e_engs_arr,
            min_area_ratios=min_areas_arr,
            local_neck_ratios=np.array(local_necks, dtype=np.float64),
            eng_stresses_MPa=np.array(eng_stresses, dtype=np.float64),
            true_strains=np.array(true_strains, dtype=np.float64),
            true_stresses_MPa=np.array(true_stresses, dtype=np.float64),
            regimes=tuple(regimes),
            first_event_idx=first_event_idx,
            separation_idx=sep_idx,
            measured_deformation=measured,
            field_arrays={
                "step_eps_uni": np.array(eps_unis, dtype=np.float64),
                "step_active_delam_stage": np.array(active_delam_stages, dtype=np.int64),
                "step_wedge_open_frac": np.array(wedge_open_fracs, dtype=np.float64),
                "step_rupture_step": np.array(rupture_steps, dtype=np.int64),
                "step_fully_separated": np.array(fully_sep_flags, dtype=np.int64),
                "delam_step_indices": np.array(delam_step_indices, dtype=np.int64),
                "n_pre_steps": np.array(n_pre, dtype=np.int64),
                "prog_steps": np.array(prog_steps, dtype=np.int64),
            },
            summary=summary,
        )
        return save_physical_trajectory(traj, out_dir)
