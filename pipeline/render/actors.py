"""
Generic data-driven Blender actors dispatched strictly by RenderTrajectory `driver_mode`.

Strictly unidirectional architecture: NEVER imports `pipeline.solvers`.
Consumes only serialized `SampleSpec`, `RenderTrajectory` (_field.npz + .csv), and Layer 3B `post_fracture`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import numpy as np

from pipeline.post_fracture import (
    CFRPFrameKinematics,
    bake_rigid_shards,
    build_cfrp_burst_plan,
    compute_clamped_cfrp_upper_jaw_disp_mm,
    evaluate_rigid_cfrp_tow_coords,
    pose_baked_shards,
)
from pipeline.spec.definitions import SampleSpec
from pipeline.spec.geometry import (
    evaluate_elastic_bar_from_strain,
    evaluate_slip_bar_coords,
    free_mask_profile,
    measure_elastic_elongations,
)
from pipeline.studio.builder import MM_TO_BU, StudioRig, add_box
from pipeline.timeline.scheduler import (
    RenderTrajectory,
    compute_spec_digest,
    compute_trajectory_digest,
    load_curve_csv_rows,
)

from .mesh_ops import (
    apply_coords_mm,
    build_bar_mesh_obj,
    compute_post_fracture_gauge_z_mm,
    shear_cup_cone_offset_mm,
)

ActorSetupResult = tuple[Callable[[int], None], list[int], dict[str, Any]]


def resolve_studio_marker_flags(markers: str) -> dict[str, bool]:
    """Map StudioCameraSpec.markers to concrete rendered marker visibility flags."""
    if markers == "无":
        return {"gauge_marks": False, "scuff_band": False}
    if markers == "标准双标距细线":
        return {"gauge_marks": True, "scuff_band": False}
    if markers == "双标距线+哑光夹口咬痕带":
        return {"gauge_marks": True, "scuff_band": True}
    raise ValueError(f"Unsupported studio markers option: {markers!r}")


def compute_rigid_slide_upper_jaw_disp_mm(
    frame_slip_mm: np.ndarray,
    frame_eps_uni: np.ndarray,
    free_length_mm: float,
    gauge_span_mm: tuple[float, float],
    frame_jaw_disp_mm: np.ndarray | None = None,
) -> np.ndarray:
    """
    Return physical upper-jaw displacement (excluding load-frame machine compliance) so visible
    jaw-vs-coupon slip matches exported `frame_slip_mm` identically at any machine stiffness.
    """
    if frame_jaw_disp_mm is not None:
        return np.asarray(frame_jaw_disp_mm, dtype=np.float64)
    slip_arr = np.asarray(frame_slip_mm, dtype=np.float64)
    eps_arr = np.asarray(frame_eps_uni, dtype=np.float64)
    out = np.empty_like(slip_arr, dtype=np.float64)
    for idx in range(len(slip_arr)):
        _, free_el = measure_elastic_elongations(float(eps_arr[idx]), free_length_mm, gauge_span_mm)
        out[idx] = float(slip_arr[idx]) + free_el
    return out


def assign_cfrp_tick_side(z_mark_mm: float, z_break_mm: float) -> str:
    """Assign a CFRP gauge tick mark to the intact half ('lower' or 'upper') that physically contains it."""
    return "lower" if float(z_mark_mm) <= float(z_break_mm) else "upper"


def compute_field_3d_checkup_indices(total_frames: int, fps: int, final_separation_s: float | None) -> list[int]:
    """Compute bounded visual checkup frame indices for both fractured and intact field_3d trajectories."""
    max_f = max(0, int(total_frames) - 1)
    if final_separation_s is None:
        raw_indices = [0, round(0.40 * max_f), round(0.75 * max_f), max_f]
    else:
        f_sep = round(final_separation_s * fps)
        raw_indices = [0, round(0.51 * max_f), f_sep - 1, f_sep + 30]
    return [max(0, min(max_f, idx)) for idx in raw_indices]


def setup_field_3d_actor(
    scene,
    spec: SampleSpec,
    pkg: RenderTrajectory,
    rig: StudioRig,
    out_dir: Path,
) -> ActorSetupResult:
    """Generic 3D nodal displacement field player (works identically for CalculiX or OpenCourant continuum fields)."""
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    fr = spec.experiment.failure_rule
    npz = np.load(pkg.npz_path, allow_pickle=False)
    step_u = npz["step_u"]
    u_post = npz["u_post_plastic"]
    frame_fea_s = npz["frame_fea_s"]
    frame_coast = npz["frame_coast_mm"]
    end_disp_mm = float(npz["end_disp_mm"])
    nx, ny, nz = int(npz["nx"]), int(npz["ny"]), int(npz["nz"])
    zs_oct = npz["zs"]
    full_z_mode = bool(int(npz.get("full_z_mode", 1 if zs_oct[0] < -1e-6 else 0)))

    half_l = 0.5 * ms.free_length_mm
    embed = ac.embed_length_mm
    w_mm, t_mm = ms.width_mm, ms.thickness_mm or ms.width_mm
    solved_neck_z = pkg.populated_spec.measured_deformation.neck_center_z_mm
    raw_z_site = float(solved_neck_z) if solved_neck_z is not None else float(fr.site_coord_mm)
    z_site = max(-half_l + 9.0, min(half_l - 9.0, raw_z_site))

    z_full = np.concatenate([
        np.linspace(-half_l - embed, -half_l, 5)[:-1],
        np.linspace(-half_l, half_l, 129),
        np.linspace(half_l, half_l + embed, 5)[1:],
    ])
    z_low = np.concatenate([np.linspace(-half_l - embed, z_site - 8.5, 48)[:-1], np.linspace(z_site - 8.5, z_site, 26)])
    z_high = np.concatenate([np.linspace(z_site, z_site + 8.5, 26)[:-1], np.linspace(z_site + 8.5, half_l + embed, 48)])

    mat_s, mat_c = rig.materials["steel"], rig.materials["steel_core"]
    intact_obj, intact_rest = build_bar_mesh_obj(
        "Field3D_IntactBar", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_full, 12, 6, mat_s, col=rig.collection
    )
    low_obj, low_rest = build_bar_mesh_obj(
        "Field3D_LowerHalf", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_low, 12, 6, mat_s, mat_c, cap_top=True, col=rig.collection
    )
    high_obj, high_rest = build_bar_mesh_obj(
        "Field3D_UpperHalf", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_high, 12, 6, mat_s, mat_c, cap_bottom=True, col=rig.collection
    )

    for r_arr in (low_rest, high_rest):
        dist = np.abs(r_arr[:, 2] - z_site)
        weight = np.exp(-0.5 * (dist / 3.2) ** 2) * (dist < 8.5)
        r_arr[:, 2] = r_arr[:, 2] + weight * shear_cup_cone_offset_mm(r_arr[:, 0], r_arr[:, 1], w_mm, t_mm, fr.crack_angle_deg)
        stride = 13 * 7
        n_layers = len(r_arr) // stride
        reshaped = r_arr[:, 2].reshape(n_layers, stride)
        for k in range(1, n_layers):
            reshaped[k] = np.maximum(reshaped[k], reshaped[k - 1] + 0.04)

    g0, g1 = ms.gauge_span_mm
    marker_flags = resolve_studio_marker_flags(spec.production.studio.markers)
    g_low = (
        add_box("GaugeLine_Low", (w_mm * MM_TO_BU * 1.015, t_mm * MM_TO_BU * 1.025, 0.0045), mat=rig.materials["ink_dark"], bevel=0.0, col=rig.collection)
        if marker_flags["gauge_marks"]
        else None
    )
    g_high = (
        add_box("GaugeLine_High", (w_mm * MM_TO_BU * 1.015, t_mm * MM_TO_BU * 1.025, 0.0045), mat=rig.materials["ink_dark"], bevel=0.0, col=rig.collection)
        if marker_flags["gauge_marks"]
        else None
    )

    xs_oct = np.linspace(0.0, 0.5 * w_mm, nx + 1)
    ys_oct = np.linspace(0.0, 0.5 * t_mm, ny + 1)
    rod_base_z = rig.upper_rod.location.z

    def map_3d_u(pts_mm: np.ndarray, u_oct: np.ndarray) -> np.ndarray:
        u_grid = u_oct.reshape(nz + 1, ny + 1, nx + 1, 3)
        x, y, z = pts_mm[:, 0], pts_mm[:, 1], pts_mm[:, 2]
        ax = np.clip(np.abs(x), 0.0, xs_oct[-1])
        ay = np.clip(np.abs(y), 0.0, ys_oct[-1])
        az = np.clip(z if full_z_mode else np.abs(z), zs_oct[0], zs_oct[-1])

        iz = np.clip(np.searchsorted(zs_oct, az, side="right") - 1, 0, nz - 1)
        wz = (az - zs_oct[iz]) / np.maximum(1e-9, zs_oct[iz + 1] - zs_oct[iz])
        iy = np.clip(np.searchsorted(ys_oct, ay, side="right") - 1, 0, ny - 1)
        wy = (ay - ys_oct[iy]) / np.maximum(1e-9, ys_oct[iy + 1] - ys_oct[iy])
        ix = np.clip(np.searchsorted(xs_oct, ax, side="right") - 1, 0, nx - 1)
        wx = (ax - xs_oct[ix]) / np.maximum(1e-9, xs_oct[ix + 1] - xs_oct[ix])

        u00 = (1 - wx)[:, None] * u_grid[iz, iy, ix] + wx[:, None] * u_grid[iz, iy, ix + 1]
        u01 = (1 - wx)[:, None] * u_grid[iz, iy + 1, ix] + wx[:, None] * u_grid[iz, iy + 1, ix + 1]
        u10 = (1 - wx)[:, None] * u_grid[iz + 1, iy, ix] + wx[:, None] * u_grid[iz + 1, iy, ix + 1]
        u11 = (1 - wx)[:, None] * u_grid[iz + 1, iy + 1, ix] + wx[:, None] * u_grid[iz + 1, iy + 1, ix + 1]
        u_interp = (1 - wz)[:, None] * ((1 - wy)[:, None] * u00 + wy[:, None] * u01) + wz[:, None] * ((1 - wy)[:, None] * u10 + wy[:, None] * u11)

        sx = np.where(x >= 0.0, 1.0, -1.0)
        sy = np.where(y >= 0.0, 1.0, -1.0)
        out = pts_mm.copy()
        inside = np.abs(z) <= half_l
        out[inside, 0] = x[inside] + sx[inside] * u_interp[inside, 0]
        out[inside, 1] = y[inside] + sy[inside] * u_interp[inside, 1]
        if full_z_mode:
            uz_top_full = float(u_grid[nz, 0, 0, 2])
            out[inside, 2] = z[inside] + u_interp[inside, 2]
            out[z > half_l, 2] = z[z > half_l] + uz_top_full
        else:
            uz_top = float(u_grid[nz, 0, 0, 2])
            sz = np.where(z >= 0.0, 1.0, -1.0)
            out[inside, 2] = z[inside] + sz[inside] * u_interp[inside, 2] + uz_top
            out[z > half_l, 2] = z[z > half_l] + 2.0 * uz_top
        return out

    def set_frame(i: int) -> None:
        s_val = float(frame_fea_s[i])
        if s_val >= 0.0:
            intact_obj.hide_render = False
            low_obj.hide_render = True
            high_obj.hide_render = True
            j = min(len(step_u) - 2, max(0, int(s_val)))
            w = s_val - j
            u_cur = (1.0 - w) * step_u[j] + w * step_u[j + 1]
            uz_top_cur = float(u_cur.reshape(nz + 1, ny + 1, nx + 1, 3)[nz, 0, 0, 2])
            jaw_disp_mm = uz_top_cur if full_z_mode else 2.0 * uz_top_cur
            rig.upper_grip.location.z = (half_l + jaw_disp_mm) * MM_TO_BU
            rig.upper_rod.location.z = rod_base_z + jaw_disp_mm * MM_TO_BU
            apply_coords_mm(intact_obj, map_3d_u(intact_rest, u_cur))
            if g_low is not None and g_high is not None:
                g_pts = map_3d_u(np.array([[0.0, 0.0, g0], [0.0, 0.0, g1]]), u_cur)
                g_low.location.z = float(g_pts[0, 2]) * MM_TO_BU
                g_high.location.z = float(g_pts[1, 2]) * MM_TO_BU
        else:
            intact_obj.hide_render = True
            low_obj.hide_render = False
            high_obj.hide_render = False
            coast_mm = float(frame_coast[i])
            low_pts = map_3d_u(low_rest, u_post)
            high_pts = map_3d_u(high_rest, u_post)
            top_el = float(u_post.reshape(nz + 1, ny + 1, nx + 1, 3)[nz, 0, 0, 2])
            top_plastic_el = top_el if full_z_mode else 2.0 * top_el
            recoil_shift = coast_mm + max(0.0, end_disp_mm - top_plastic_el)
            jaw_disp_mm = top_plastic_el + recoil_shift
            rig.upper_grip.location.z = (half_l + jaw_disp_mm) * MM_TO_BU
            rig.upper_rod.location.z = rod_base_z + jaw_disp_mm * MM_TO_BU
            high_pts[:, 2] += recoil_shift
            apply_coords_mm(low_obj, low_pts)
            apply_coords_mm(high_obj, high_pts)
            if g_low is not None and g_high is not None:
                g_pts = map_3d_u(np.array([[0.0, 0.0, g0], [0.0, 0.0, g1]]), u_post)
                gz0_mm, gz1_mm = compute_post_fracture_gauge_z_mm(
                    (float(g_pts[0, 2]), float(g_pts[1, 2])), (g0, g1), z_site, recoil_shift
                )
                g_low.location.z = gz0_mm * MM_TO_BU
                g_high.location.z = gz1_mm * MM_TO_BU

    tl = spec.production.timeline
    checkup_indices = compute_field_3d_checkup_indices(spec.total_frames, tl.fps, tl.final_separation_s)
    return set_frame, checkup_indices, {}


def setup_rigid_slide_actor(
    scene,
    spec: SampleSpec,
    pkg: RenderTrajectory,
    rig: StudioRig,
    out_dir: Path,
) -> ActorSetupResult:
    """Pure NPZ-driven jaw contact slide & pull-out player (zero solver imports)."""
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    npz = np.load(pkg.npz_path, allow_pickle=False)
    frame_eps = npz["frame_eps_uni"]
    frame_slip = npz["frame_slip_mm"]
    frame_jaw = compute_rigid_slide_upper_jaw_disp_mm(
        frame_slip,
        frame_eps,
        ms.free_length_mm,
        ms.gauge_span_mm,
        npz["frame_jaw_disp_mm"] if "frame_jaw_disp_mm" in npz else None,
    )
    frame_bar_lip = (
        npz["frame_bar_lip_mm"]
        if "frame_bar_lip_mm" in npz
        else np.maximum(0.0, frame_jaw - frame_slip)
    )
    frame_tip = npz["frame_tip_mm"] if ac.slip_mode != "natural" else None
    axis = npz["frame_axis_mm"] if ac.slip_mode == "specimen_recoil" else None
    pull_f_raw = int(npz["pullout_frame"])
    pull_f = pull_f_raw if pull_f_raw >= 0 else round(0.8 * spec.total_frames)

    half_l = 0.5 * ms.free_length_mm
    embed = ac.embed_length_mm
    w_mm, t_mm = ms.width_mm, ms.thickness_mm or ms.width_mm
    z_vals = np.linspace(-half_l - embed, half_l + embed, 96)
    material = rig.materials["steel"]
    if axis is not None:
        # Keep material stations (including both gauge marks) on actual mesh rings.
        stations = np.linspace(-half_l, half_l, axis.shape[1])
        z_vals = np.r_[-half_l - embed, stations, half_l + embed]
        material = rig.materials["polymer"]
    bar_obj, bar_rest = build_bar_mesh_obj(
        "Slide_Coupon", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_vals, 8, 4, material, col=rig.collection
    )
    marker_flags = resolve_studio_marker_flags(spec.production.studio.markers)
    scuff_z0 = half_l + 0.5 * embed
    scuff_h = max(4.0, embed - 3.0)
    scuff_obj = (
        add_box(
            "Slide_JawScuffBand",
            (w_mm * MM_TO_BU * 1.006, t_mm * MM_TO_BU * 1.012, scuff_h * MM_TO_BU),
            loc=(0.0, 0.0, scuff_z0 * MM_TO_BU),
            mat=rig.materials["scuff"],
            bevel=0.0,
            col=rig.collection,
        )
        if marker_flags["scuff_band"]
        else None
    )
    g0, g1 = ms.gauge_span_mm
    ink = rig.materials["ink_light" if axis is not None else "ink_dark"]
    mark_size = (w_mm * MM_TO_BU * 1.015, t_mm * MM_TO_BU * 1.025, 0.0084 if axis is not None else 0.0042)
    g_low = (
        add_box("Slide_GaugeLow", mark_size, mat=ink, bevel=0.0, col=rig.collection)
        if marker_flags["gauge_marks"]
        else None
    )
    g_high = (
        add_box("Slide_GaugeHigh", mark_size, mat=ink, bevel=0.0, col=rig.collection)
        if marker_flags["gauge_marks"]
        else None
    )
    rod_base_z = rig.upper_rod.location.z

    def set_frame(i: int) -> None:
        jaw_bu = float(frame_jaw[i]) * MM_TO_BU
        rig.upper_grip.location.z = half_l * MM_TO_BU + jaw_bu
        rig.upper_rod.location.z = rod_base_z + jaw_bu
        eps_i = float(frame_eps[i])
        lip_i = float(frame_bar_lip[i])
        tip_delta = 0.0 if frame_tip is None else float(frame_tip[i]) - lip_i
        if axis is not None:
            # The released span is still strained while the jaw load is zero.
            displacement = axis[i]
            z_def = bar_rest[:, 2] + np.interp(bar_rest[:, 2], stations, displacement)
            sc = 1.0 - ms.poisson_ratio * eps_i * free_mask_profile(bar_rest[:, 2], ms.free_length_mm)
            z_marks = [g0 + displacement[6], g1 + displacement[18], scuff_z0 + lip_i]
            if g_low is not None and g_high is not None:
                for mark in (g_low, g_high):
                    mark.scale.x = mark.scale.y = 1.0 - ms.poisson_ratio * eps_i
        else:
            z_def, sc = evaluate_slip_bar_coords(
                eps_i, lip_i, bar_rest[:, 2], ms.free_length_mm, ms.gauge_span_mm, ms.poisson_ratio
            )
            z_marks, _ = evaluate_slip_bar_coords(
                eps_i, lip_i, np.array([g0, g1, scuff_z0]), ms.free_length_mm, ms.gauge_span_mm, ms.poisson_ratio
            )
        # Interpolate from the original lip material point to the solved free end.
        z_def += tip_delta * np.clip((bar_rest[:, 2] - half_l) / embed, 0.0, 1.0)
        apply_coords_mm(bar_obj, np.column_stack([bar_rest[:, 0] * sc, bar_rest[:, 1] * sc, z_def]))
        if g_low is not None and g_high is not None:
            g_low.location.z = float(z_marks[0]) * MM_TO_BU
            g_high.location.z = float(z_marks[1]) * MM_TO_BU
        if scuff_obj is not None:
            scuff_obj.location.z = (float(z_marks[2]) + 0.5 * tip_delta) * MM_TO_BU
            scuff_obj.scale.z = 1.0 + tip_delta / embed

    max_f = max(0, spec.total_frames - 1)
    raw_indices = [0, round(0.40 * max_f), pull_f - 25, pull_f + 45]
    if frame_tip is not None:
        raw_indices = [0, pkg.summary["unload_frame"] - 1, pull_f, pkg.summary["travel_end_frame"]]
    checkup_indices = [max(0, min(max_f, idx)) for idx in raw_indices]
    return set_frame, checkup_indices, {"pullout_frame": pull_f_raw if pull_f_raw >= 0 else None}


def setup_multi_tow_rigid_actor(
    scene,
    spec: SampleSpec,
    pkg: RenderTrajectory,
    rig: StudioRig,
    out_dir: Path,
) -> ActorSetupResult:
    """Pure NPZ-driven multi-tow rigid wedge/bristle + generic Bullet shard player (zero solver imports)."""
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    fr = spec.experiment.failure_rule
    csv_rows = load_curve_csv_rows(pkg.csv_path)
    npz = np.load(pkg.npz_path, allow_pickle=False)

    frame_ch = npz["frame_crosshead_mm"]
    frame_jaw = npz["frame_jaw_disp_mm"] if "frame_jaw_disp_mm" in npz else None
    frame_eps = npz["frame_eps_uni"]
    frame_delam = npz["frame_active_delam_stage"]
    frame_wedge = npz["frame_wedge_open_frac"]
    frame_rupt = npz["frame_rupture_step"]
    frame_sep = npz["frame_fully_separated"]
    delam_drop_frames = [int(x) for x in npz["delam_drop_frames"]]
    tear_f_raw = int(npz["tear_start_frame"])
    sep_f_raw = int(npz["full_sep_frame"])
    tear_f = tear_f_raw if tear_f_raw >= 0 else None
    sep_f = sep_f_raw if sep_f_raw >= 0 else None

    frames = [
        CFRPFrameKinematics(
            frame_idx=i,
            crosshead_disp_mm=float(frame_ch[i]),
            eps_uni=float(frame_eps[i]),
            active_delam_stage=int(frame_delam[i]),
            wedge_open_frac=float(frame_wedge[i]),
            rupture_step_reached=int(frame_rupt[i]),
            fully_separated=bool(frame_sep[i] > 0),
            jaw_disp_mm=float(frame_jaw[i]) if frame_jaw is not None else None,
        )
        for i in range(spec.total_frames)
    ]

    burst_plan = build_cfrp_burst_plan(
        spec,
        csv_rows,
        delam_drop_frames=delam_drop_frames,
        tear_start_frame=tear_f,
        full_sep_frame=sep_f,
    )

    half_l = 0.5 * ms.free_length_mm
    embed = ac.embed_length_mm
    w_mm, t_mm = ms.width_mm, ms.thickness_mm or ms.width_mm
    g0, g1 = ms.gauge_span_mm
    marker_flags = resolve_studio_marker_flags(spec.production.studio.markers)
    mat_cfrp, mat_core = rig.materials["cfrp"], rig.materials["cfrp_core"]

    tow_actors = []
    for tow in burst_plan.tows:
        xb = (-0.5 * w_mm + tow.x0_frac * w_mm, -0.5 * w_mm + tow.x1_frac * w_mm)
        yb = (-0.5 * t_mm + tow.y0_frac * t_mm, -0.5 * t_mm + tow.y1_frac * t_mm)
        z_intact = np.linspace(-half_l - embed, half_l + embed, 56)
        z_low = np.linspace(-half_l - embed, tow.z_break_mm, 34)
        z_high = np.linspace(tow.z_break_mm, half_l + embed, 34)

        obj_full, rest_full = build_bar_mesh_obj(f"TowFull_{tow.tow_idx:02d}", xb, yb, z_intact, 1, 1, mat_cfrp, col=rig.collection)
        obj_low, rest_low = build_bar_mesh_obj(f"TowLow_{tow.tow_idx:02d}", xb, yb, z_low, 1, 1, mat_cfrp, mat_core, cap_top=True, col=rig.collection)
        obj_high, rest_high = build_bar_mesh_obj(f"TowHigh_{tow.tow_idx:02d}", xb, yb, z_high, 1, 1, mat_cfrp, mat_core, cap_bottom=True, col=rig.collection)

        ticks = []
        if marker_flags["gauge_marks"] and (tow.iy == 0 or tow.iy == ms.tow_grid[1] - 1):
            tw_bu = max(0.002, (xb[1] - xb[0]) * MM_TO_BU * 0.98)
            ty_bu = (yb[1] - yb[0]) * MM_TO_BU * 1.04
            xc, yc = 0.5 * (xb[0] + xb[1]), 0.5 * (yb[0] + yb[1])
            t_low = add_box(f"TickLow_{tow.tow_idx:02d}", (tw_bu, ty_bu, 0.0040), mat=rig.materials["ink_light"], bevel=0.0, col=rig.collection)
            t_high = add_box(f"TickHigh_{tow.tow_idx:02d}", (tw_bu, ty_bu, 0.0040), mat=rig.materials["ink_light"], bevel=0.0, col=rig.collection)
            ticks = [
                (t_low, xc, yc, g0, assign_cfrp_tick_side(g0, tow.z_break_mm)),
                (t_high, xc, yc, g1, assign_cfrp_tick_side(g1, tow.z_break_mm)),
            ]
        tow_actors.append((tow, obj_full, rest_full, obj_low, rest_low, obj_high, rest_high, ticks))

    tray_z_mm = -half_l - embed - 17.0
    shard_objs, baked_matrices, bullet_telemetry = bake_rigid_shards(
        scene,
        burst_plan.shards,
        rig.passive_colliders,
        sample_id=spec.sample_id,
        fps=float(spec.production.timeline.fps),
        total_frames=spec.total_frames,
        substeps_per_frame=spec.production.studio.substeps_per_frame,
        motion_damping=fr.motion_damping,
        support_floor_z_mm=tray_z_mm,
        materials=rig.materials,
        collection=rig.collection,
        pre_fracture_load_kN=burst_plan.pre_fracture_load_kN,
        releasable_strain_energy_J=burst_plan.releasable_strain_energy_J,
        kinetic_budget_ceiling_J=burst_plan.kinetic_budget_ceiling_J,
    )

    f_post1 = min(spec.total_frames - 1, burst_plan.full_sep_frame + 1)
    f_post2 = min(spec.total_frames - 1, burst_plan.full_sep_frame + 25)
    max_curv_mm = 0.0
    max_post_motion_mm = 0.0
    for tow, _, _, _, r_low, _, _, _ in tow_actors:
        c1, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, r_low, "lower", frames[f_post1])
        c2, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, r_low, "lower", frames[f_post2])
        max_post_motion_mm = max(max_post_motion_mm, float(np.max(np.abs(c2 - c1))))
        centers = c1.reshape(-1, 4, 3).mean(axis=1)
        rest_z_slices = r_low[:, 2].reshape(-1, 4)[:, 0]
        z_root = max(-half_l, tow.z_break_mm - max(14.0, fr.debond_length_mm))
        active_pts = centers[rest_z_slices >= z_root - 1e-6]
        if len(active_pts) >= 3:
            p_a, p_b = active_pts[0], active_pts[-1]
            span = p_b - p_a
            norm = float(np.linalg.norm(span))
            if norm > 1e-6:
                for p_m in active_pts[1:-1]:
                    max_curv_mm = max(max_curv_mm, float(np.linalg.norm(np.cross(p_m - p_a, span)) / norm))

    bristle_audit = {
        "max_bristle_straightness_deviation_mm": round(max_curv_mm, 8),
        "max_lower_bristle_post_snap_motion_mm": round(max_post_motion_mm, 8),
        "strictly_straight_bristles": bool(max_curv_mm < 1e-5),
        "strictly_zero_post_oscillation": bool(max_post_motion_mm == 0.0),
    }

    telemetry_dir = out_dir / "telemetry"
    telemetry_dir.mkdir(parents=True, exist_ok=True)
    (telemetry_dir / f"{spec.sample_id}_bullet_telemetry.json").write_text(
        json.dumps(
            {
                **bullet_telemetry,
                "bristle_audit": bristle_audit,
                "trajectory_sha256": compute_trajectory_digest(pkg),
                "render_spec_sha256": compute_spec_digest(spec),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    rod_base_z = rig.upper_rod.location.z

    def set_frame(i: int) -> None:
        fr_i = frames[i]
        jaw_bu = compute_clamped_cfrp_upper_jaw_disp_mm(fr_i, ms.free_length_mm, ms.poisson_ratio) * MM_TO_BU
        rig.upper_grip.location.z = half_l * MM_TO_BU + jaw_bu
        rig.upper_rod.location.z = rod_base_z + jaw_bu

        for tow, obj_full, rest_full, obj_low, rest_low, obj_high, rest_high, ticks in tow_actors:
            has_snapped = fr_i.rupture_step_reached >= tow.snap_step_order
            is_delam = (not has_snapped) and (tow.delam_tier > 0) and (fr_i.active_delam_stage >= tow.delam_tier)
            if not has_snapped and not is_delam:
                obj_full.hide_render = False
                obj_low.hide_render = True
                obj_high.hide_render = True
                pts_full, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_full, "lower", fr_i)
                apply_coords_mm(obj_full, pts_full)
            else:
                obj_full.hide_render = True
                obj_low.hide_render = False
                obj_high.hide_render = False
                pts_low, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_low, "lower", fr_i)
                pts_high, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_high, "upper", fr_i)
                apply_coords_mm(obj_low, pts_low)
                apply_coords_mm(obj_high, pts_high)
            for tick_obj, xc, yc, z_mark, side_half in ticks:
                probe = np.array([[xc, yc, z_mark]], dtype=np.float64)
                use_half = "lower" if (not has_snapped and not is_delam) else side_half
                pt_m, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, probe, use_half, fr_i)
                tick_obj.location = (float(pt_m[0, 0]) * MM_TO_BU, float(pt_m[0, 1]) * MM_TO_BU, float(pt_m[0, 2]) * MM_TO_BU)

        pose_baked_shards(shard_objs, baked_matrices, burst_plan.shards, i)

    max_f = max(0, spec.total_frames - 1)
    d2_f = delam_drop_frames[-1] if delam_drop_frames else round(0.6 * max_f)
    if sep_f is None:
        raw_indices = [0, round(0.35 * max_f), round(0.70 * max_f), max_f]
    else:
        raw_indices = [0, min(sep_f - 4, d2_f + 12), sep_f, sep_f + 28]
    checkup_indices = [max(0, min(max_f, idx)) for idx in raw_indices]
    return set_frame, checkup_indices, {"bullet_telemetry": bullet_telemetry, "bristle_audit": bristle_audit}


ACTOR_DISPATCH: dict[str, Callable[..., ActorSetupResult]] = {
    "field_3d": setup_field_3d_actor,
    "rigid_slide": setup_rigid_slide_actor,
    "multi_tow_rigid": setup_multi_tow_rigid_actor,
}
