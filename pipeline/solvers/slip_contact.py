"""
Transitional displacement-domain A11 Coulomb contact stick-slip & pull-out solver.

Split cleanly out of the old monolithic contact_laminate.py and conforms strictly to the
displacement-domain PhysicsSolver protocol so it can be swapped for OpenCourant (/INTER/TYPE7)
with zero changes to timeline, studio, render, or verify layers.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.spec.definitions import MeasuredDeformation, SampleSpec, experiment_physics_fingerprint
from pipeline.spec.geometry import effective_free_length_mm, measure_elastic_elongations, smoothstep

from .base import PhysicalTrajectory, save_physical_trajectory


class SlipContactLegacySolver:
    """Pure displacement-domain Coulomb stick-slip contact solver (transitional until OpenCourant hookup)."""

    name = "slip_contact_legacy"

    def solve(
        self,
        spec: SampleSpec,
        out_dir: Path,
        *,
        force_rerun: bool = False,
    ) -> PhysicalTrajectory:
        ms = spec.experiment.material_specimen
        ac = spec.experiment.apparatus_clamp
        if ac.clamp_state != "未夹紧":
            raise ValueError(f"{self.name} requires clamp_state='未夹紧', got {ac.clamp_state!r}")

        a0 = ms.area0_mm2
        E = ms.elastic_modulus_MPa
        nu = ms.poisson_ratio
        k_m = ac.machine_stiffness_kN_per_mm
        l_free_eff = effective_free_length_mm(ms.free_length_mm)
        c_spec = (1000.0 * l_free_eff) / (E * a0)
        c_sys = c_spec + (1.0 / k_m)
        k_sys = 1.0 / c_sys

        f_static = float(ac.static_friction_limit_kN or 4.20)
        mu_ratio = ac.kinetic_friction_ratio
        dx_step = 0.045  # fixed displacement increment (mm) independent of video fps/duration
        slide_steps_base = max(4, round(ac.serration_pitch_mm / dx_step))

        # Phase 1: Pure elastic sticking up to static friction threshold f_static
        n_stick_ramp = 48
        disps: list[float] = []
        loads: list[float] = []
        gauge_els: list[float] = []
        e_engs: list[float] = []
        min_areas: list[float] = []
        eng_stresses: list[float] = []
        true_strains: list[float] = []
        true_stresses: list[float] = []
        regimes: list[str] = []
        slips: list[float] = []
        rem_contacts: list[float] = []
        eps_unis: list[float] = []
        pulled_flags: list[int] = []

        def record_state(ch_mm: float, load_kN: float, slip_val: float, rem_mm: float, is_out: bool, regime: str) -> None:
            s_eng = (load_kN * 1000.0) / a0
            e_uni = s_eng / E
            gauge_el, _ = measure_elastic_elongations(e_uni, ms.free_length_mm, ms.gauge_span_mm)
            e_eng_actual = gauge_el / ms.gauge_length_mm
            a_ratio = (1.0 - nu * e_uni) ** 2
            a_min = a0 * a_ratio
            e_true = math.log(1.0 + e_eng_actual)
            s_true = (load_kN * 1000.0) / max(1e-9, a_min)

            disps.append(ch_mm)
            loads.append(load_kN)
            gauge_els.append(gauge_el)
            e_engs.append(e_eng_actual)
            min_areas.append(a_ratio)
            eng_stresses.append(s_eng)
            true_strains.append(e_true)
            true_stresses.append(s_true)
            regimes.append(regime)
            slips.append(slip_val)
            rem_contacts.append(max(0.0, rem_mm))
            eps_unis.append(e_uni)
            pulled_flags.append(1 if is_out else 0)

        for k in range(n_stick_ramp + 1):
            p = k / n_stick_ramp
            load_kN = f_static * (0.15 * (p ** 2) + 0.85 * p) if k > 0 else 0.0
            ch_mm = load_kN * c_sys
            rem_mm = ac.embed_length_mm + load_kN * c_spec - ch_mm
            reg = "idle" if k == 0 else ("toe_in" if p < 0.12 else "elastic")
            record_state(ch_mm, load_kN, 0.0, rem_mm, False, reg)

        first_event_idx = n_stick_ramp
        slip_mm = 0.0
        crosshead_mm = disps[-1]
        state = "sticking"
        at_peak = True
        slide_steps_left = 0
        cycle_idx = 0
        pulled_out = False
        pullout_idx: int | None = None
        post_pullout_stroke_mm = max(3.5, 0.25 * ac.embed_length_mm)
        post_pullout_steps = max(20, round(post_pullout_stroke_mm / dx_step))
        rem_post_steps = post_pullout_steps

        max_steps = 2000
        for _ in range(max_steps):
            crosshead_mm += dx_step
            if pulled_out:
                record_state(crosshead_mm, 0.0, crosshead_mm, 0.0, True, "pulled_out")
                rem_post_steps -= 1
                if rem_post_steps <= 0:
                    break
                continue

            trial_stick = max(0.0, k_sys * (crosshead_mm - slip_mm))
            rem_est = ac.embed_length_mm + min(f_static, trial_stick) * c_spec - crosshead_mm
            if rem_est <= 0.02:
                pulled_out = True
                pullout_idx = len(disps)
                record_state(crosshead_mm, 0.0, crosshead_mm, 0.0, True, "pulled_out")
                continue

            rem_frac = max(0.0, min(1.0, rem_est / ac.embed_length_mm))
            mouth_fade = smoothstep(0.0, 0.06, rem_frac)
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
                    slide_steps_left = slide_steps_base + (cycle_idx * 3) % 5
                elif trial_stick < f_s_cur:
                    load_kN = trial_stick
                else:
                    load_kN = f_s_cur
                    slip_mm = crosshead_mm - load_kN * c_sys
                    at_peak = True
            else:
                slide_steps_left -= 1
                load_kN = f_k_cur * (0.96 + 0.04 * math.sin(slide_steps_left * 0.8 + cycle_idx))
                slip_mm = crosshead_mm - load_kN * c_sys
                if slide_steps_left <= 0:
                    state = "sticking"
                    at_peak = False

            actual_free_el = load_kN * c_spec
            actual_rem = ac.embed_length_mm + actual_free_el - crosshead_mm
            if actual_rem <= 0.0 or load_kN <= 1e-6:
                pulled_out = True
                pullout_idx = len(disps)
                record_state(crosshead_mm, 0.0, crosshead_mm, 0.0, True, "pulled_out")
            else:
                record_state(crosshead_mm, load_kN, slip_mm, actual_rem, False, "stick_slip")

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
            neck_center_z_mm=round(spec.experiment.failure_rule.site_coord_mm, 3),
        )
        summary: dict[str, Any] = {
            "mechanism": "coulomb_stick_slip",
            "transitional_legacy_solver": True,
            "stick_slip_cycles": cycle_idx,
            "pullout_step_idx": pullout_idx,
            "peak_load_kN": round(float(np.max(loads_arr)), 6),
            "max_crosshead_disp_mm": round(float(disps[-1]), 6),
            "max_extensometer_strain": round(float(np.max(e_engs_arr)), 6),
        }
        traj = PhysicalTrajectory(
            sample_id=spec.sample_id,
            backend=self.name,
            provenance="slip_contact_legacy_displacement_solver",
            driver_mode="rigid_slide",
            experiment_sha256=experiment_physics_fingerprint(spec.experiment),
            disps_mm=np.array(disps, dtype=np.float64),
            loads_kN=loads_arr,
            gauge_elongs_mm=np.array(gauge_els, dtype=np.float64),
            extensometer_strains=e_engs_arr,
            min_area_ratios=min_areas_arr,
            local_neck_ratios=np.ones(len(disps), dtype=np.float64),
            eng_stresses_MPa=np.array(eng_stresses, dtype=np.float64),
            true_strains=np.array(true_strains, dtype=np.float64),
            true_stresses_MPa=np.array(true_stresses, dtype=np.float64),
            regimes=tuple(regimes),
            first_event_idx=first_event_idx,
            separation_idx=None,
            measured_deformation=measured,
            field_arrays={
                "step_slip_mm": np.array(slips, dtype=np.float64),
                "step_rem_contact_mm": np.array(rem_contacts, dtype=np.float64),
                "step_eps_uni": np.array(eps_unis, dtype=np.float64),
                "step_is_pulled_out": np.array(pulled_flags, dtype=np.int64),
                "pullout_step_idx": np.array(pullout_idx if pullout_idx is not None else -1, dtype=np.int64),
            },
            summary=summary,
        )
        return save_physical_trajectory(traj, out_dir)
