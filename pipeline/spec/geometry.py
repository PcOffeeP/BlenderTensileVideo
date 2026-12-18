"""
Pure-NumPy specimen geometry & deterministic microstructure partitioning helpers (Layer 1).

Shared downward by solvers, timeline, post_fracture, and render layers so dependency flow
remains strictly acyclic (zero render -> solvers imports).
"""

from __future__ import annotations

import numpy as np


def smoothstep(e0: float, e1: float, x: float) -> float:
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
    eps_uni: float,
    s_mm: np.ndarray,
    free_length_mm: float,
    poisson_ratio: float,
) -> tuple[np.ndarray, np.ndarray]:
    """1D -> 3D elastic axial displacement (lower grip anchored at -L/2) & Poisson transverse scale."""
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


def evaluate_slip_bar_coords(
    eps_uni: float,
    bar_lip_disp_mm: float,
    s_mm: np.ndarray,
    free_length_mm: float,
    gauge_span_mm: tuple[float, float],
    poisson_ratio: float,
) -> tuple[np.ndarray, np.ndarray]:
    """
    1D -> 3D axial displacement for an unclamped slip coupon:
    - Gauge region [g0, g1] follows exact elastic strain `eps_uni` (matching exported gauge_elong_mm).
    - Upper shoulder [g1, +L/2] smoothly carries any additional solved grip-zone nodal motion
      `(bar_lip_disp_mm - free_el)` so the rendered coupon lip at s=+L/2 sits identically at
      `+L/2 + bar_lip_disp_mm` (making visible jaw-coupon slip equal solved nodal slip).
    """
    z_out, sc = evaluate_elastic_bar_from_strain(eps_uni, s_mm, free_length_mm, poisson_ratio)
    _, free_el = measure_elastic_elongations(eps_uni, free_length_mm, gauge_span_mm)
    delta_lip = float(bar_lip_disp_mm) - free_el
    if abs(delta_lip) > 1e-12:
        half = 0.5 * float(free_length_mm)
        g1 = float(gauge_span_mm[1])
        span = max(1e-6, half - g1)
        t = np.clip((s_mm - g1) / span, 0.0, 1.0)
        ramp = t * t * (3.0 - 2.0 * t)
        z_out = z_out + delta_lip * ramp
    return z_out, sc


def compute_unclamped_popout_recoil_mm(
    s_mm: np.ndarray,
    free_length_mm: float,
    embed_length_mm: float,
    frames_since_popout: int,
    release_load_kN: float,
    seed: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Crisp 4-5 frame heavily damped elastic snap/recoil immediately after an unclamped specimen
    clears the upper jaw lip (identically 0 before popout and from frame +5 onward — zero noodle sway).
    Cantilever shape is strictly 0 inside the fixed lower grip (s <= -L/2) and peaks at the free upper tip.
    Returns (dx_mm, dz_mm) to apply identically to specimen mesh and attached gauge/scuff markers.
    """
    zeros = np.zeros_like(s_mm, dtype=np.float64)
    if frames_since_popout < 0 or frames_since_popout >= 5 or release_load_kN <= 0.2:
        return zeros, zeros
    envelope_z = (-1.0, 0.36, -0.14, 0.05, -0.015)[frames_since_popout]
    envelope_x = (1.0, -0.45, 0.18, -0.06, 0.018)[frames_since_popout]
    sign_x = 1.0 if (int(seed) % 2 == 0) else -1.0
    scale = min(1.0, max(0.55, float(release_load_kN) / 10.0))
    amp_z_mm = 0.95 * scale
    amp_x_mm = 1.45 * scale * sign_x

    half_l = 0.5 * float(free_length_mm)
    span = max(1e-6, float(free_length_mm) + float(embed_length_mm))
    xi = np.clip((s_mm + half_l) / span, 0.0, 1.0)
    mode_x = xi * xi * (1.5 - 0.5 * xi)
    mode_z = xi
    return amp_x_mm * envelope_x * mode_x, amp_z_mm * envelope_z * mode_z


def measure_elastic_elongations(
    eps_uni: float,
    free_length_mm: float,
    gauge_span_mm: tuple[float, float],
) -> tuple[float, float]:
    half = 0.5 * free_length_mm
    s_grid = np.linspace(-half, half, 481)
    ds = float(s_grid[1] - s_grid[0])
    eps_grid = free_mask_profile(s_grid, free_length_mm) * eps_uni
    cum = np.zeros_like(s_grid)
    cum[1:] = np.cumsum(0.5 * (eps_grid[:-1] + eps_grid[1:]) * ds)
    g0, g1 = gauge_span_mm
    gauge_el = float(np.interp(g1, s_grid, cum) - np.interp(g0, s_grid, cum))
    return gauge_el, float(cum[-1])


def tow_grid_partitions(
    nx_tows: int,
    ny_tows: int,
    seed: int,
    progression_steps: int = 3,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Deterministic unequal fiber-tow width/thickness fractions (summing to 1.0) and snap step orders
    in [0 .. progression_steps - 1]. Outer perimeter tows fail first; innermost core tow survives last.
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
    prog = max(1, int(progression_steps))
    if prog > n_total:
        raise ValueError(f"progression_steps ({prog}) exceeds total tow count ({n_total})")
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
    dists.sort(reverse=True)

    if prog == 3 and n_total >= 10:
        for rank, (_, idx) in enumerate(dists):
            frac = rank / n_total
            snap_step[idx] = 0 if frac < 0.70 else (1 if frac < 0.90 else 2)
    else:
        rem_steps = prog - 1
        tail_tows = max(rem_steps, min(n_total - 1, round(0.45 * n_total)))
        step0_quota = n_total - tail_tows
        for rank, (_, idx) in enumerate(dists):
            if rank < step0_quota:
                snap_step[idx] = 0
            else:
                tail_pos = rank - step0_quota
                s_val = (1 + tail_pos) if tail_tows == rem_steps else (1 + min(rem_steps - 1, (tail_pos * rem_steps) // tail_tows))
                snap_step[idx] = s_val
        if len(set(int(x) for x in snap_step)) < prog:
            for k_step in range(prog):
                snap_step[dists[n_total - prog + k_step][1]] = k_step
    assert set(int(x) for x in snap_step) == set(range(prog))
    return raw_w, raw_t, snap_step


def compute_cfrp_tow_break_z_mm(
    nx_tows: int,
    ny_tows: int,
    seed: int,
    free_length_mm: float,
    site_coord_mm: float,
    bristle_stagger_mm: float,
) -> np.ndarray:
    """
    Deterministic per-tow fracture break Z coordinates (mm) shared identically by
    Layer 1 validator, Layer 3B cfrp_bristle, and Layer 4C audit so whole-zone site_class
    and tick-mark half assignment always match the exact rendered break geometry.
    """
    rng = np.random.default_rng(int(seed) + 7919)
    half_free = 0.5 * float(free_length_mm)
    n_total = int(nx_tows) * int(ny_tows)
    out = np.empty(n_total, dtype=np.float64)
    for idx in range(n_total):
        dz = float(rng.uniform(-float(bristle_stagger_mm), float(bristle_stagger_mm)))
        out[idx] = max(-half_free + 10.0, min(half_free - 10.0, float(site_coord_mm) + dz))
    return out
