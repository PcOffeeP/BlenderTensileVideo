"""
Pure-Python elastic strain-energy budget & deterministic rigid splinter / bristle planner.

Decoupled from bpy so CI and unit tests can verify strict energy conservation (sum(KE) <= eta_ke_max * U_e),
1-frame rigid bristle straightness (zero curvature), and zero post-fracture oscillation offline!
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from pipeline.blocks.definitions import ComposedSampleSpec


@dataclass(frozen=True)
class BristleStubPlan:
    """Deterministic rigid fracture plane & fixed post-snap straight hinge splay for a single fiber tow."""

    tow_idx: int
    ix: int
    iy: int
    x0_frac: float
    x1_frac: float
    y0_frac: float
    y1_frac: float
    area_frac: float
    snap_step_order: int  # 0 .. progression_frames-1
    z_break_mm: float
    delam_tier: int  # 0 = core (no pre-fracture peel), 1 = stage-1 outer wedge, 2 = stage-2 outer wedge
    delam_root_sign: int  # +1 (rooted toward upper side) or -1 (rooted toward lower side)
    post_splay_x_deg: float
    post_splay_y_deg: float


@dataclass(frozen=True)
class SplinterPlan:
    """Single detached rigid carbon splinter / Voronoi shard driven by Blender Bullet Rigid Body."""

    splinter_id: int
    release_frame: int  # 0-based video frame index at which kinematic switches False
    origin_mm: tuple[float, float, float]
    dims_mm: tuple[float, float, float]  # (length_z, width_x, thickness_y) in mm
    rot_euler_rad: tuple[float, float, float]
    mass_kg: float
    vel_m_s: tuple[float, float, float]
    omega_rad_s: tuple[float, float, float]
    ke_trans_J: float
    ke_rot_J: float

    @property
    def ke_total_J(self) -> float:
        return self.ke_trans_J + self.ke_rot_J


@dataclass(frozen=True)
class RigidBurstPlan:
    sample_id: str
    pre_fracture_load_kN: float
    releasable_strain_energy_J: float
    kinetic_budget_ceiling_J: float
    total_splinter_ke_J: float
    tear_start_frame: int
    full_sep_frame: int
    delam_drop_frames: tuple[int, ...]
    tows: tuple[BristleStubPlan, ...]
    splinters: tuple[SplinterPlan, ...]


def tow_grid_partitions(
    nx_tows: int,
    ny_tows: int,
    seed: int,
    progression_frames: int = 3,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Deterministic unequal fiber-tow width/thickness fractions (summing to 1.0) and snap step orders
    in [0 .. progression_frames - 1].
    Guarantees outer perimeter tows fail first and at least one central core tow survives until the
    final step `progression_frames - 1` (provided n_total >= progression_frames).
    """
    rng = np.random.default_rng(seed + 505)
    if (nx_tows, ny_tows) == (5, 4):
        raw_w = np.array([0.16, 0.23, 0.21, 0.25, 0.15], dtype=np.float64)
        raw_t = np.array([0.22, 0.28, 0.27, 0.23], dtype=np.float64)
    else:
        w_j = rng.uniform(0.75, 1.25, size=nx_tows)
        t_j = rng.uniform(0.80, 1.20, size=ny_tows)
        raw_w = w_j / np.sum(w_j)
        raw_t = t_j / np.sum(t_j)

    n_total = nx_tows * ny_tows
    prog = max(1, int(progression_frames))
    if prog > n_total:
        raise ValueError(f"progression_frames ({prog}) exceeds total tow count ({n_total})")
    snap_step = np.zeros(n_total, dtype=np.int64)
    if prog == 1:
        return raw_w, raw_t, snap_step

    cx = 0.5 * (nx_tows - 1)
    cy = 0.5 * (ny_tows - 1)
    dists = []
    for ix in range(nx_tows):
        for iy in range(ny_tows):
            d = abs(ix - cx) / max(1.0, cx) + 0.85 * abs(iy - cy) / max(1.0, cy) + float(rng.uniform(-0.08, 0.08))
            dists.append((d, ix * ny_tows + iy))
    dists.sort(reverse=True)  # outermost first

    if prog == 3 and n_total >= 10:
        for rank, (_, idx) in enumerate(dists):
            frac = rank / n_total
            snap_step[idx] = 0 if frac < 0.70 else (1 if frac < 0.90 else 2)
    else:
        # Reserve 1 tow per step 1 .. prog-1 from the innermost (prog - 1) tows, then allocate extra inner tows
        rem_steps = prog - 1
        tail_tows = max(rem_steps, min(n_total - 1, round(0.45 * n_total)))
        step0_quota = n_total - tail_tows
        for rank, (_, idx) in enumerate(dists):
            if rank < step0_quota:
                snap_step[idx] = 0
            else:
                tail_pos = rank - step0_quota
                # Guarantee surjective monotonic mapping onto [1 .. rem_steps]
                if tail_tows == rem_steps:
                    s_val = 1 + tail_pos
                else:
                    s_val = 1 + min(rem_steps - 1, (tail_pos * rem_steps) // tail_tows)
                snap_step[idx] = s_val
        # Enforce that the innermost (rem_steps) tows at least hit every step 1 .. rem_steps if rounding bunched
        present = set(int(x) for x in snap_step)
        if len(present) < prog:
            for k_step in range(prog):
                snap_step[dists[n_total - prog + k_step][1]] = k_step
    assert set(int(x) for x in snap_step) == set(range(prog))
    return raw_w, raw_t, snap_step


def compute_releasable_strain_energy_J(
    pre_fracture_load_kN: float,
    free_length_mm: float,
    area0_mm2: float,
    effective_modulus_MPa: float,
) -> float:
    """
    Stored elastic strain energy U_e = F^2 * L / (2 * E_eff * A_0) in Joules (N*m).
    Units: F in N (kN * 1000), L in m (mm * 1e-3), E_eff * A_0 in N (MPa * mm^2).
    """
    f_N = max(0.0, pre_fracture_load_kN) * 1000.0
    l_m = free_length_mm * 1e-3
    ea_N = max(1.0, effective_modulus_MPa * area0_mm2)
    return float((f_N * f_N * l_m) / (2.0 * ea_N))


def build_rigid_burst_plan(
    spec: ComposedSampleSpec,
    csv_rows: list[dict[str, Any]],
    *,
    delam_drop_frames: list[int],
    tear_start_frame: int,
    full_sep_frame: int,
) -> RigidBurstPlan:
    """
    Construct deterministic rigid bristle geometry + Bullet Rigid Body splinter impulses
    strictly bounded by pre-fracture releasable elastic strain energy U_e.
    """
    ms = spec.material_specimen
    fp = spec.failure_post
    tow_seed = spec.loading_timeline.basis_physics_seed if spec.loading_timeline.basis_physics_seed is not None else spec.seed
    rng = np.random.default_rng(tow_seed + 7919)

    tear_f_eff = tear_start_frame if tear_start_frame is not None else len(csv_rows)
    sep_f_eff = full_sep_frame if full_sep_frame is not None else (len(csv_rows) - 1)
    pre_idx = min(len(csv_rows) - 1, max(0, tear_f_eff - 1))
    f_pre_kN = float(csv_rows[pre_idx]["load_kN"])
    cum_drop = sum(st.stiffness_drop_frac for st in fp.delam_stages)
    e_eff_MPa = ms.elastic_modulus_MPa * max(0.25, 1.0 - cum_drop)
    u_e_J = compute_releasable_strain_energy_J(f_pre_kN, ms.free_length_mm, ms.area0_mm2, e_eff_MPa)
    ke_ceiling_J = fp.eta_ke_max * u_e_J

    prog = max(1, fp.progression_frames or 1)
    nx_tows, ny_tows = ms.tow_grid
    raw_w, raw_t, snap_orders = tow_grid_partitions(nx_tows, ny_tows, tow_seed, progression_frames=prog)
    x_edges = np.concatenate([[0.0], np.cumsum(raw_w)])
    y_edges = np.concatenate([[0.0], np.cumsum(raw_t)])

    z_site = fp.site_coord_mm
    half_free = 0.5 * ms.free_length_mm
    tows: list[BristleStubPlan] = []

    # Assign outer perimeter tows to delamination wedge tiers
    stage1_quota = fp.delam_stages[0].peeled_outer_tows if len(fp.delam_stages) >= 1 else 0
    stage2_quota = fp.delam_stages[1].peeled_outer_tows if len(fp.delam_stages) >= 2 else stage1_quota

    perimeter_candidates: list[tuple[float, int, int]] = []
    cx, cy = 0.5 * (nx_tows - 1), 0.5 * (ny_tows - 1)
    for ix in range(nx_tows):
        for iy in range(ny_tows):
            is_outer = ix in (0, nx_tows - 1) or iy in (0, ny_tows - 1)
            score = (2.0 if ix in (0, nx_tows - 1) else 0.0) + (1.4 if iy in (0, ny_tows - 1) else 0.0)
            if is_outer:
                perimeter_candidates.append((score + 0.1 * abs(ix - cx) + 0.1 * abs(iy - cy), ix, iy))
    perimeter_candidates.sort(reverse=True)
    tier_map: dict[tuple[int, int], int] = {}
    for rank, (_, ix, iy) in enumerate(perimeter_candidates):
        if rank < stage1_quota:
            tier_map[(ix, iy)] = 1
        elif rank < stage2_quota:
            tier_map[(ix, iy)] = 2

    for ix in range(nx_tows):
        for iy in range(ny_tows):
            idx = ix * ny_tows + iy
            step_ord = 0 if prog == 1 else min(prog - 1, int(snap_orders[idx]))
            dz = float(rng.uniform(-fp.bristle_stagger_mm, fp.bristle_stagger_mm))
            z_brk = max(-half_free + 10.0, min(half_free - 10.0, z_site + dz))
            out_x = -1.0 if (ix < cx) else (1.0 if ix > cx else float(rng.choice([-0.4, 0.4])))
            out_y = -1.0 if (iy < cy) else (1.0 if iy > cy else float(rng.choice([-0.4, 0.4])))
            splay_mag = float(rng.uniform(0.25, 1.0)) * fp.bristle_splay_deg_max
            tier = tier_map.get((ix, iy), 0)
            root_sign = 1 if ((ix + iy) % 2 == 0) else -1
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
                    delam_tier=tier,
                    delam_root_sign=root_sign,
                    post_splay_x_deg=out_x * splay_mag,
                    post_splay_y_deg=out_y * splay_mag * 0.65,
                )
            )

    # Plan detached rigid splinters for Blender Bullet Rigid Body
    n_shards = fp.free_shard_count
    early_count = sum(st.eject_early_slivers for st in fp.delam_stages) if len(delam_drop_frames) >= 2 else 0
    early_count = min(early_count, max(0, n_shards - 4))
    early_frame = delam_drop_frames[1] if len(delam_drop_frames) >= 2 else tear_start_frame

    base_len, base_w, base_t = fp.splinter_dimensions_mm
    raw_splinters: list[dict[str, Any]] = []
    for s_id in range(n_shards):
        is_early = s_id < early_count
        if is_early:
            rel_f = early_frame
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
        vx = side_x * speed * math.cos(az) * float(rng.uniform(0.60, 1.0))
        # Slight forward/side bias (-Y faces camera so splinters stay clearly in front of backdrop)
        vy = -abs(speed) * float(rng.uniform(0.08, 0.30))
        vz = speed * float(rng.uniform(-0.32, 0.14))

        ox = side_x * (0.22 + 0.26 * float(rng.random())) * ms.width_mm
        oy = float(rng.uniform(-0.45, 0.45)) * (ms.thickness_mm or ms.width_mm)
        oz = z_site + float(rng.uniform(-9.0, 9.0))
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
        ke_t = 0.5 * mass_kg * (vx * vx + vy * vy + vz * vz)
        # Box moment of inertia approx I = m * L^2 / 12
        i_approx = mass_kg * ((dims[0] * 1e-3) ** 2) / 12.0
        ke_r = 0.5 * i_approx * (omega[0] ** 2 + omega[1] ** 2 + omega[2] ** 2)
        raw_splinters.append(
            dict(
                splinter_id=s_id,
                release_frame=rel_f,
                origin_mm=(ox, oy, oz),
                dims_mm=dims,
                rot_euler_rad=rot0,
                mass_kg=mass_kg,
                vel=(vx, vy, vz),
                omega=omega,
                ke_t=ke_t,
                ke_r=ke_r,
            )
        )

    total_raw_ke = sum(item["ke_t"] + item["ke_r"] for item in raw_splinters)
    vel_scale = 1.0
    if total_raw_ke > ke_ceiling_J and total_raw_ke > 1e-12:
        vel_scale = math.sqrt(0.95 * ke_ceiling_J / total_raw_ke)

    splinters: list[SplinterPlan] = []
    for item in raw_splinters:
        vx, vy, vz = (v * vel_scale for v in item["vel"])
        wx, wy, wz = (w * vel_scale for w in item["omega"])
        splinters.append(
            SplinterPlan(
                splinter_id=item["splinter_id"],
                release_frame=item["release_frame"],
                origin_mm=item["origin_mm"],
                dims_mm=item["dims_mm"],
                rot_euler_rad=item["rot_euler_rad"],
                mass_kg=item["mass_kg"],
                vel_m_s=(vx, vy, vz),
                omega_rad_s=(wx, wy, wz),
                ke_trans_J=item["ke_t"] * (vel_scale ** 2),
                ke_rot_J=item["ke_r"] * (vel_scale ** 2),
            )
        )

    total_ke = sum(sp.ke_total_J for sp in splinters)
    assert total_ke <= ke_ceiling_J + 1e-12, f"Bullet KE {total_ke} exceeds budget {ke_ceiling_J}"

    return RigidBurstPlan(
        sample_id=spec.sample_id,
        pre_fracture_load_kN=f_pre_kN,
        releasable_strain_energy_J=u_e_J,
        kinetic_budget_ceiling_J=ke_ceiling_J,
        total_splinter_ke_J=total_ke,
        tear_start_frame=tear_f_eff,
        full_sep_frame=sep_f_eff,
        delam_drop_frames=tuple(delam_drop_frames),
        tows=tuple(tows),
        splinters=tuple(splinters),
    )
