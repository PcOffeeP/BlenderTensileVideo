"""
Pluggable CFRP rigid straight-wedge delamination, 1-frame stiff jagged bristles (exact SO(3) hinge),
and carbon-splinter ShardSpec generator.

Strictly decoupled from `pipeline.solvers`: depends only on `pipeline.spec` and `pipeline.post_fracture.energy_budget`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from pipeline.spec.definitions import SampleSpec
from pipeline.spec.geometry import (
    compute_cfrp_tow_break_z_mm,
    evaluate_elastic_bar_from_strain,
    tow_grid_partitions,
)

from .energy_budget import (
    ShardSpec,
    compute_releasable_strain_energy_J,
    enforce_kinetic_energy_budget,
)


@dataclass(frozen=True)
class CFRPFrameKinematics:
    frame_idx: int
    crosshead_disp_mm: float
    eps_uni: float
    active_delam_stage: int
    wedge_open_frac: float
    rupture_step_reached: int
    fully_separated: bool
    jaw_disp_mm: float | None = None


@dataclass(frozen=True)
class BristleStubPlan:
    tow_idx: int
    ix: int
    iy: int
    x0_frac: float
    x1_frac: float
    y0_frac: float
    y1_frac: float
    area_frac: float
    snap_step_order: int
    z_break_mm: float
    delam_tier: int
    delam_root_sign: int
    post_splay_x_deg: float
    post_splay_y_deg: float


@dataclass(frozen=True)
class CFRPBurstPlan:
    sample_id: str
    pre_fracture_load_kN: float
    releasable_strain_energy_J: float
    kinetic_budget_ceiling_J: float
    total_splinter_ke_J: float
    tear_start_frame: int
    full_sep_frame: int
    delam_drop_frames: tuple[int, ...]
    tows: tuple[BristleStubPlan, ...]
    shards: tuple[ShardSpec, ...]


def _so3_rotation_matrix(rx_rad: float, ry_rad: float) -> np.ndarray:
    cx, sx = math.cos(rx_rad), math.sin(rx_rad)
    cy, sy = math.cos(ry_rad), math.sin(ry_rad)
    rx_mat = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=np.float64)
    ry_mat = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=np.float64)
    return ry_mat @ rx_mat


def _apply_rigid_hinge_so3(
    pts_mm: np.ndarray,
    rest_z_mm: np.ndarray,
    pivot_xyz_mm: np.ndarray,
    z_root_rest_mm: float,
    *,
    flap_half: str,
    splay_x_rad: float,
    splay_y_rad: float,
) -> np.ndarray:
    out = pts_mm.copy()
    if flap_half == "upper":
        mask = rest_z_mm <= z_root_rest_mm + 1e-9
        rx_rad = splay_y_rad
        ry_rad = -splay_x_rad
    else:
        mask = rest_z_mm >= z_root_rest_mm - 1e-9
        rx_rad = -splay_y_rad
        ry_rad = splay_x_rad
    if np.any(mask):
        rot = _so3_rotation_matrix(rx_rad, ry_rad)
        out[mask] = pivot_xyz_mm + (out[mask] - pivot_xyz_mm) @ rot.T
    return out


def compute_clamped_cfrp_upper_jaw_disp_mm(
    fr: CFRPFrameKinematics,
    free_length_mm: float,
    poisson_ratio: float,
) -> float:
    if fr.jaw_disp_mm is not None:
        return float(fr.jaw_disp_mm)
    if fr.fully_separated:
        return fr.crosshead_disp_mm
    half_l = 0.5 * free_length_mm
    z_top_def = float(
        evaluate_elastic_bar_from_strain(
            fr.eps_uni, np.array([half_l], dtype=np.float64), free_length_mm, poisson_ratio
        )[0][0]
    )
    return z_top_def - half_l


def evaluate_rigid_cfrp_tow_coords(
    spec: SampleSpec,
    tow: BristleStubPlan,
    rest_xyz_mm: np.ndarray,
    half: str,
    fr: CFRPFrameKinematics,
) -> tuple[np.ndarray, bool]:
    ms = spec.experiment.material_specimen
    rule = spec.experiment.failure_rule
    free_l = ms.free_length_mm
    half_l = 0.5 * free_l
    nu = ms.poisson_ratio
    t_mm = ms.thickness_mm if ms.thickness_mm is not None else ms.width_mm
    xc_tow = (-0.5 + 0.5 * (tow.x0_frac + tow.x1_frac)) * ms.width_mm
    yc_tow = (-0.5 + 0.5 * (tow.y0_frac + tow.y1_frac)) * t_mm

    x0, y0, z0 = rest_xyz_mm[:, 0], rest_xyz_mm[:, 1], rest_xyz_mm[:, 2]
    has_snapped = fr.rupture_step_reached >= tow.snap_step_order
    is_delam_active = (not has_snapped) and (tow.delam_tier > 0) and (fr.active_delam_stage >= tow.delam_tier)

    if not has_snapped and not is_delam_active:
        if half == "upper":
            return rest_xyz_mm.copy(), True
        z_def, sc = evaluate_elastic_bar_from_strain(fr.eps_uni, z0, free_l, nu)
        return np.column_stack([x0 * sc, y0 * sc, z_def]), False

    if is_delam_active:
        z_def, sc = evaluate_elastic_bar_from_strain(fr.eps_uni, z0, free_l, nu)
        base_pts = np.column_stack([x0 * sc, y0 * sc, z_def])
        flap_half = "upper" if tow.delam_root_sign > 0 else "lower"
        stage_idx = min(len(rule.delam_stages) - 1, tow.delam_tier - 1)
        tier_open_frac = 1.0 if fr.active_delam_stage > tow.delam_tier else fr.wedge_open_frac
        wedge_deg = rule.delam_stages[stage_idx].wedge_angle_deg * tier_open_frac
        theta_x = math.radians(math.copysign(wedge_deg, tow.post_splay_x_deg))
        theta_y = math.radians(math.copysign(wedge_deg * 0.45, tow.post_splay_y_deg))

        if half == flap_half:
            z_root = (
                min(half_l - 2.0, tow.z_break_mm + rule.debond_length_mm)
                if half == "upper"
                else max(-half_l + 2.0, tow.z_break_mm - rule.debond_length_mm)
            )
            z_root_arr, sc_root_arr = evaluate_elastic_bar_from_strain(
                fr.eps_uni, np.array([z_root], dtype=np.float64), free_l, nu
            )
            sc_r = float(sc_root_arr[0])
            pivot = np.array([xc_tow * sc_r, yc_tow * sc_r, float(z_root_arr[0])], dtype=np.float64)
            return (
                _apply_rigid_hinge_so3(
                    base_pts,
                    z0,
                    pivot,
                    z_root,
                    flap_half=half,
                    splay_x_rad=theta_x,
                    splay_y_rad=theta_y,
                ),
                False,
            )
        return base_pts, False

    theta_x = math.radians(tow.post_splay_x_deg)
    theta_y = math.radians(tow.post_splay_y_deg)
    hinge_span = max(14.0, rule.debond_length_mm)

    if half == "lower":
        z_root = max(-half_l, tow.z_break_mm - hinge_span)
        pivot = np.array([xc_tow, yc_tow, z_root], dtype=np.float64)
        return (
            _apply_rigid_hinge_so3(
                rest_xyz_mm,
                z0,
                pivot,
                z_root,
                flap_half="lower",
                splay_x_rad=theta_x,
                splay_y_rad=theta_y,
            ),
            False,
        )

    tx_u, ty_u = theta_x * 0.92, theta_y * 0.92
    z_root = min(half_l, tow.z_break_mm + hinge_span)
    jaw_disp_mm = compute_clamped_cfrp_upper_jaw_disp_mm(fr, free_l, nu)
    shifted_rest = np.column_stack([x0, y0, z0 + jaw_disp_mm])
    pivot = np.array([xc_tow, yc_tow, z_root + jaw_disp_mm], dtype=np.float64)
    return (
        _apply_rigid_hinge_so3(
            shifted_rest,
            z0,
            pivot,
            z_root,
            flap_half="upper",
            splay_x_rad=tx_u,
            splay_y_rad=ty_u,
        ),
        False,
    )


def build_cfrp_burst_plan(
    spec: SampleSpec,
    csv_rows: list[dict[str, Any]],
    *,
    delam_drop_frames: list[int],
    tear_start_frame: int | None,
    full_sep_frame: int | None,
) -> CFRPBurstPlan:
    ms = spec.experiment.material_specimen
    rule = spec.experiment.failure_rule
    rng = np.random.default_rng(spec.seed + 7919)

    tear_f_eff = tear_start_frame if tear_start_frame is not None else len(csv_rows)
    sep_f_eff = full_sep_frame if full_sep_frame is not None else (len(csv_rows) - 1)
    pre_idx = min(len(csv_rows) - 1, max(0, tear_f_eff - 1))
    f_pre_kN = float(csv_rows[pre_idx]["load_kN"])
    cum_drop = sum(st.stiffness_drop_frac for st in rule.delam_stages)
    e_eff_MPa = ms.elastic_modulus_MPa * max(0.25, 1.0 - cum_drop)
    u_e_J = compute_releasable_strain_energy_J(f_pre_kN, ms.free_length_mm, ms.area0_mm2, e_eff_MPa)
    ke_ceiling_J = rule.eta_ke_max * u_e_J

    prog = max(1, rule.progression_steps or 1)
    nx_tows, ny_tows = ms.tow_grid
    raw_w, raw_t, snap_orders = tow_grid_partitions(nx_tows, ny_tows, spec.seed, progression_steps=prog)
    x_edges = np.concatenate([[0.0], np.cumsum(raw_w)])
    y_edges = np.concatenate([[0.0], np.cumsum(raw_t)])

    z_site = rule.site_coord_mm
    half_free = 0.5 * ms.free_length_mm
    stage1_quota = rule.delam_stages[0].peeled_outer_tows if len(rule.delam_stages) >= 1 else 0
    stage2_quota = rule.delam_stages[1].peeled_outer_tows if len(rule.delam_stages) >= 2 else stage1_quota

    perimeter_candidates: list[tuple[float, int, int]] = []
    cx, cy = 0.5 * (nx_tows - 1), 0.5 * (ny_tows - 1)
    for ix in range(nx_tows):
        for iy in range(ny_tows):
            if ix in (0, nx_tows - 1) or iy in (0, ny_tows - 1):
                score = (2.0 if ix in (0, nx_tows - 1) else 0.0) + (1.4 if iy in (0, ny_tows - 1) else 0.0)
                perimeter_candidates.append((score + 0.1 * abs(ix - cx) + 0.1 * abs(iy - cy), ix, iy))
    perimeter_candidates.sort(reverse=True)
    tier_map: dict[tuple[int, int], int] = {}
    for rank, (_, ix, iy) in enumerate(perimeter_candidates):
        if rank < stage1_quota:
            tier_map[(ix, iy)] = 1
        elif rank < stage2_quota:
            tier_map[(ix, iy)] = 2

    rng = np.random.default_rng(spec.seed + 7920)
    z_breaks = compute_cfrp_tow_break_z_mm(
        nx_tows,
        ny_tows,
        spec.seed,
        ms.free_length_mm,
        z_site,
        rule.bristle_stagger_mm,
    )
    tows: list[BristleStubPlan] = []
    for ix in range(nx_tows):
        for iy in range(ny_tows):
            idx = ix * ny_tows + iy
            step_ord = 0 if prog == 1 else min(prog - 1, int(snap_orders[idx]))
            z_brk = float(z_breaks[idx])
            out_x = -1.0 if (ix < cx) else (1.0 if ix > cx else float(rng.choice([-0.4, 0.4])))
            out_y = -1.0 if (iy < cy) else (1.0 if iy > cy else float(rng.choice([-0.4, 0.4])))
            splay_mag = float(rng.uniform(0.25, 1.0)) * rule.bristle_splay_deg_max
            tows.append(
                BristleStubPlan(
                    tow_idx=idx,
                    ix=ix,
                    iy=iy,
                    x0_frac=float(x_edges[ix]),
                    x1_frac=float(x_edges[ix + 1]),
                    y0_frac=float(y_edges[iy]),
                    y1_frac=float(y_edges[iy + 1]),
                    area_frac=float(raw_w[ix] * raw_t[iy]),
                    snap_step_order=step_ord,
                    z_break_mm=z_brk,
                    delam_tier=tier_map.get((ix, iy), 0),
                    delam_root_sign=1 if ((ix + iy) % 2 == 0) else -1,
                    post_splay_x_deg=out_x * splay_mag,
                    post_splay_y_deg=out_y * splay_mag * 0.65,
                )
            )

    n_shards = rule.free_shard_count
    max_early = max(0, n_shards - 4)
    early_release_frames: list[int] = []
    for stage_idx, st in enumerate(rule.delam_stages):
        if stage_idx >= len(delam_drop_frames):
            break
        quota = max(0, int(st.eject_early_slivers))
        for _ in range(quota):
            if len(early_release_frames) >= max_early:
                break
            early_release_frames.append(int(delam_drop_frames[stage_idx]))
        if len(early_release_frames) >= max_early:
            break
    early_count = len(early_release_frames)

    base_len, base_w, base_t = rule.splinter_dimensions_mm
    raw_shards: list[ShardSpec] = []
    for s_id in range(n_shards):
        if s_id < early_count:
            rel_f = early_release_frames[s_id]
            dims = (base_len * 0.65, base_w * 0.75, base_t * 0.78)
            speed = float(rng.uniform(0.45, 0.85))
        else:
            burst_offset = (s_id - early_count) % prog
            rel_f = min(sep_f_eff, tear_f_eff + burst_offset)
            dims = (
                base_len * float(rng.uniform(0.68, 1.35)),
                base_w * float(rng.uniform(0.75, 1.32)),
                base_t * float(rng.uniform(0.80, 1.30)),
            )
            speed = float(rng.uniform(0.65, 1.48))

        vol_m3 = (dims[0] * 1e-3) * (dims[1] * 1e-3) * (dims[2] * 1e-3)
        mass_kg = ms.density_kg_m3 * vol_m3
        side_x = -1.0 if (s_id % 2 == 0) else 1.0
        az = float(rng.uniform(-0.45, 0.45))
        vel = (
            side_x * speed * math.cos(az) * float(rng.uniform(0.60, 1.0)),
            -abs(speed) * float(rng.uniform(0.08, 0.30)),
            speed * float(rng.uniform(-0.32, 0.14)),
        )
        origin = (
            side_x * (0.22 + 0.26 * float(rng.random())) * ms.width_mm,
            float(rng.uniform(-0.45, 0.45)) * (ms.thickness_mm or ms.width_mm),
            z_site + float(rng.uniform(-9.0, 9.0)),
        )
        omega = (
            float(rng.uniform(-18.0, 18.0)),
            float(rng.uniform(-22.0, 22.0)),
            float(rng.uniform(-14.0, 14.0)),
        )
        rot0 = (
            float(rng.uniform(-0.08, 0.08)),
            float(rng.uniform(-0.08, 0.08)),
            float(rng.uniform(-0.06, 0.06)),
        )
        raw_shards.append(
            ShardSpec(
                shard_id=s_id,
                release_frame=rel_f,
                origin_mm=origin,
                dims_mm=dims,
                rot_euler_rad=rot0,
                mass_kg=mass_kg,
                vel_m_s=vel,
                omega_rad_s=omega,
                shape="tapered_splinter",
                outer_material_key="cfrp",
                core_material_key="cfrp_core",
            )
        )

    shards, total_ke = enforce_kinetic_energy_budget(raw_shards, ke_ceiling_J)
    return CFRPBurstPlan(
        sample_id=spec.sample_id,
        pre_fracture_load_kN=f_pre_kN,
        releasable_strain_energy_J=u_e_J,
        kinetic_budget_ceiling_J=ke_ceiling_J,
        total_splinter_ke_J=total_ke,
        tear_start_frame=tear_f_eff,
        full_sep_frame=sep_f_eff,
        delam_drop_frames=tuple(delam_drop_frames),
        tows=tuple(tows),
        shards=shards,
    )
