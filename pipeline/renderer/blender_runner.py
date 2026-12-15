"""
Pure data-driven Headless Blender 5.2.1 Runner.

Invoked automatically by `pipeline.cli` (`python3 -m pipeline render ...`) or `pipeline.render_sample(...)`,
reading ONLY a serialized ComposedSampleSpec + standardized TrajectoryPackage:
  - Mode 1 ('calculix_3d'): Direct 3D nodal field interpolation + permanent plastic cup-cone / shear halves.
  - Mode 2 ('coulomb_stick_slip'): Pure-CSV numeric reconstruction of jaw stick-slip & pull-out.
  - Mode 3 ('laminate_delam_progressive_burst'): Pure-CSV numeric reconstruction + straight rigid wedge delam
    + 1-frame stiff straight stationary bristles + baked Blender Bullet Rigid Body carbon splinters!
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.blocks.definitions import ComposedSampleSpec
from pipeline.fracture_rb.bullet_fracture import (
    build_and_bake_bullet_splinters,
    compute_clamped_cfrp_upper_jaw_disp_mm,
    evaluate_rigid_cfrp_tow_coords,
    pose_baked_splinters,
)
from pipeline.fracture_rb.energy_budget import build_rigid_burst_plan
from pipeline.solvers.contact_laminate import (
    evaluate_elastic_bar_from_strain,
    reconstruct_cfrp_from_csv,
    reconstruct_slip_from_csv,
)
from pipeline.studios.builder import MM_TO_BU, StudioRig, add_box, build_isolated_studio, clear_blender_scene
from pipeline.trajectories.package import (
    compute_spec_digest,
    compute_trajectory_digest,
    load_curve_csv_rows,
    load_trajectory_package,
    sha256_file,
)


def _build_bar_mesh_obj(
    name: str,
    x_bounds_mm: tuple[float, float],
    y_bounds_mm: tuple[float, float],
    z_values_mm: np.ndarray,
    nx: int,
    ny: int,
    mat_outer,
    mat_cap=None,
    cap_bottom=False,
    cap_top=False,
    col=None,
):
    import bmesh
    import bpy
    from mathutils import Vector

    xs = np.linspace(x_bounds_mm[0], x_bounds_mm[1], nx + 1)
    ys = np.linspace(y_bounds_mm[0], y_bounds_mm[1], ny + 1)
    nz = len(z_values_mm) - 1

    bm = bmesh.new()
    grid = []
    rest_mm = []
    for iz, zv in enumerate(z_values_mm):
        layer = []
        for iy, yv in enumerate(ys):
            row = []
            for ix, xv in enumerate(xs):
                v = bm.verts.new(Vector((xv * MM_TO_BU, yv * MM_TO_BU, float(zv) * MM_TO_BU)))
                row.append(v)
                rest_mm.append((float(xv), float(yv), float(zv)))
            layer.append(row)
        grid.append(layer)

    for iz in range(nz):
        for ix in range(nx):
            bm.faces.new((grid[iz][0][ix], grid[iz][0][ix + 1], grid[iz + 1][0][ix + 1], grid[iz + 1][0][ix]))
            bm.faces.new((grid[iz][ny][ix + 1], grid[iz][ny][ix], grid[iz + 1][ny][ix], grid[iz + 1][ny][ix + 1]))
        for iy in range(ny):
            bm.faces.new((grid[iz][iy + 1][0], grid[iz][iy][0], grid[iz + 1][iy][0], grid[iz + 1][iy + 1][0]))
            bm.faces.new((grid[iz][iy][nx], grid[iz][iy + 1][nx], grid[iz + 1][iy + 1][nx], grid[iz + 1][iy][nx]))

    for iy in range(ny):
        for ix in range(nx):
            f_bot = bm.faces.new((grid[0][iy + 1][ix], grid[0][iy + 1][ix + 1], grid[0][iy][ix + 1], grid[0][iy][ix]))
            if cap_bottom and mat_cap is not None:
                f_bot.material_index = 1
            f_top = bm.faces.new((grid[nz][iy][ix], grid[nz][iy][ix + 1], grid[nz][iy + 1][ix + 1], grid[nz][iy + 1][ix]))
            if cap_top and mat_cap is not None:
                f_top.material_index = 1

    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    mesh = bpy.data.meshes.new(name + "_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    obj.data.materials.append(mat_outer)
    if mat_cap is not None:
        obj.data.materials.append(mat_cap)
    col.objects.link(obj)
    return obj, np.array(rest_mm, dtype=np.float64)


def compute_post_fracture_gauge_z_mm(
    g_pts_z_mm: tuple[float, float],
    gauge_span_mm: tuple[float, float],
    z_site_mm: float,
    recoil_shift_mm: float,
) -> tuple[float, float]:
    """Attach each gauge mark rigidly to the post-fracture remnant (lower < z_site_mm, upper >= z_site_mm)."""
    g0, g1 = gauge_span_mm
    z0_def, z1_def = g_pts_z_mm
    shift0 = recoil_shift_mm if g0 >= z_site_mm else 0.0
    shift1 = recoil_shift_mm if g1 >= z_site_mm else 0.0
    return (z0_def + shift0, z1_def + shift1)


def resolve_preserved_mp4_binding(
    vis_dir: Path,
    out_dir: Path,
    sample_id: str,
    traj_digest: str,
    spec_digest: str,
) -> tuple[str | None, str | None]:
    """Preserve existing verified MP4 path & SHA-256 during keyframe-preview render iff trajectory, spec, and disk MP4 match."""
    prev_report_path = vis_dir / "render_report.json"
    existing_mp4 = out_dir / "videos" / f"{sample_id}.mp4"
    if not (prev_report_path.is_file() and existing_mp4.is_file()):
        return None, None
    try:
        prev_rep = json.loads(prev_report_path.read_text(encoding="utf-8"))
    except Exception:
        return None, None
    prev_mp4_sha = prev_rep.get("mp4_sha256")
    if (
        prev_rep.get("trajectory_sha256") == traj_digest
        and prev_rep.get("render_spec_sha256") == spec_digest
        and prev_mp4_sha
        and sha256_file(existing_mp4) == prev_mp4_sha
    ):
        return str(existing_mp4), prev_mp4_sha
    return None, None


def _apply_coords_mm(obj, coords_mm: np.ndarray) -> None:
    flat_bu = (coords_mm * MM_TO_BU).astype(np.float32).ravel()
    obj.data.vertices.foreach_set("co", flat_bu)
    obj.data.update()


def _shear_cup_cone_offset_mm(x_mm: np.ndarray, y_mm: np.ndarray, width_mm: float, thick_mm: float, angle_deg: float) -> np.ndarray:
    slope = math.tan(math.radians(min(55.0, max(15.0, angle_deg)))) * 0.34
    xn = x_mm / max(1e-6, 0.5 * width_mm)
    yn = y_mm / max(1e-6, 0.5 * thick_mm)
    r2 = np.minimum(1.0, 0.7 * (xn ** 2) + 0.3 * (yn ** 2))
    cup = -0.85 * (1.0 - r2)
    rough = 0.24 * np.sin(x_mm * 1.45 + 0.5) * np.cos(y_mm * 2.1)
    return slope * x_mm + cup + rough


def _setup_calculix_ductile_actor(spec: ComposedSampleSpec, pkg, rig: StudioRig):
    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    fp = spec.failure_post
    npz = np.load(pkg.npz_path, allow_pickle=False)
    rest_oct = npz["rest_xyz"]
    step_u = npz["step_u"]
    u_post = npz["u_post_plastic"]
    frame_fea_s = npz["frame_fea_s"]
    frame_coast = npz["frame_coast_mm"]
    end_disp_mm = float(npz["end_disp_mm"])
    nx, ny, nz = int(npz["nx"]), int(npz["ny"]), int(npz["nz"])
    zs_oct = npz["zs"]

    half_l = 0.5 * ms.free_length_mm
    embed = ac.embed_length_mm
    w_mm, t_mm = ms.width_mm, ms.thickness_mm or ms.width_mm
    z_site = fp.site_coord_mm

    z_full = np.concatenate([
        np.linspace(-half_l - embed, -half_l, 5)[:-1],
        np.linspace(-half_l, half_l, 129),
        np.linspace(half_l, half_l + embed, 5)[1:],
    ])
    z_low = np.concatenate([np.linspace(-half_l - embed, z_site - 8.5, 48)[:-1], np.linspace(z_site - 8.5, z_site, 26)])
    z_high = np.concatenate([np.linspace(z_site, z_site + 8.5, 26)[:-1], np.linspace(z_site + 8.5, half_l + embed, 48)])

    mat_s, mat_c = rig.materials["steel"], rig.materials["steel_core"]
    intact_obj, intact_rest = _build_bar_mesh_obj(
        "FEA_IntactBar", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_full, 12, 6, mat_s, col=rig.collection
    )
    low_obj, low_rest = _build_bar_mesh_obj(
        "FEA_LowerHalf", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_low, 12, 6, mat_s, mat_c, cap_top=True, col=rig.collection
    )
    high_obj, high_rest = _build_bar_mesh_obj(
        "FEA_UpperHalf", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_high, 12, 6, mat_s, mat_c, cap_bottom=True, col=rig.collection
    )

    # Apply Gaussian-decayed irregular shear/cup-cone fracture cap offsets near z_site
    for r_arr, sign in ((low_rest, -1.0), (high_rest, 1.0)):
        dist = np.abs(r_arr[:, 2] - z_site)
        weight = np.exp(-0.5 * (dist / 3.2) ** 2) * (dist < 8.5)
        dz_cap = _shear_cup_cone_offset_mm(r_arr[:, 0], r_arr[:, 1], w_mm, t_mm, fp.crack_angle_deg)
        r_arr[:, 2] = r_arr[:, 2] + weight * dz_cap
        # Guarantee monotonic Z ordering per grid column so rings never cross
        stride = 13 * 7
        n_layers = len(r_arr) // stride
        reshaped = r_arr[:, 2].reshape(n_layers, stride)
        for k in range(1, n_layers):
            reshaped[k] = np.maximum(reshaped[k], reshaped[k - 1] + 0.04)

    # Dual gauge lines at g0, g1
    g0, g1 = ms.gauge_span_mm
    g_low = add_box("GaugeLine_Low", (w_mm * MM_TO_BU * 1.015, t_mm * MM_TO_BU * 1.025, 0.0045), mat=rig.materials["ink_dark"], bevel=0.0, col=rig.collection)
    g_high = add_box("GaugeLine_High", (w_mm * MM_TO_BU * 1.015, t_mm * MM_TO_BU * 1.025, 0.0045), mat=rig.materials["ink_dark"], bevel=0.0, col=rig.collection)

    xs_oct = np.linspace(0.0, 0.5 * w_mm, nx + 1)
    ys_oct = np.linspace(0.0, 0.5 * t_mm, ny + 1)
    full_z_mode = bool(zs_oct[0] < -1e-6)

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
        u0 = (1 - wy)[:, None] * u00 + wy[:, None] * u01
        u1 = (1 - wy)[:, None] * u10 + wy[:, None] * u11
        u_interp = (1 - wz)[:, None] * u0 + wz[:, None] * u1

        sx = np.where(x >= 0.0, 1.0, -1.0)
        sy = np.where(y >= 0.0, 1.0, -1.0)
        out = pts_mm.copy()
        inside = np.abs(z) <= half_l
        out[inside, 0] = x[inside] + sx[inside] * u_interp[inside, 0]
        out[inside, 1] = y[inside] + sy[inside] * u_interp[inside, 1]
        if full_z_mode:
            uz_top_full = float(u_grid[nz, 0, 0, 2])
            out[inside, 2] = z[inside] + u_interp[inside, 2]
            above = z > half_l
            out[above, 2] = z[above] + uz_top_full
        else:
            uz_top = float(u_grid[nz, 0, 0, 2])
            sz = np.where(z >= 0.0, 1.0, -1.0)
            out[inside, 2] = z[inside] + sz[inside] * u_interp[inside, 2] + uz_top
            above = z > half_l
            out[above, 2] = z[above] + 2.0 * uz_top
        return out

    rows = load_curve_csv_rows(pkg.csv_path)
    rod_base_z = rig.upper_rod.location.z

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
            def_pts = map_3d_u(intact_rest, u_cur)
            _apply_coords_mm(intact_obj, def_pts)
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
            # Upper broken half translates strictly as a rigid body with the coasting upper grip!
            top_plastic_el = (
                float(u_post.reshape(nz + 1, ny + 1, nx + 1, 3)[nz, 0, 0, 2])
                if full_z_mode
                else 2.0 * float(u_post.reshape(nz + 1, ny + 1, nx + 1, 3)[nz, 0, 0, 2])
            )
            elastic_recoil_gap = max(0.0, end_disp_mm - top_plastic_el)
            recoil_shift = coast_mm + elastic_recoil_gap
            jaw_disp_mm = top_plastic_el + recoil_shift
            rig.upper_grip.location.z = (half_l + jaw_disp_mm) * MM_TO_BU
            rig.upper_rod.location.z = rod_base_z + jaw_disp_mm * MM_TO_BU
            high_pts[:, 2] += recoil_shift
            _apply_coords_mm(low_obj, low_pts)
            _apply_coords_mm(high_obj, high_pts)
            g_pts = map_3d_u(np.array([[0.0, 0.0, g0], [0.0, 0.0, g1]]), u_post)
            gz0_mm, gz1_mm = compute_post_fracture_gauge_z_mm(
                (float(g_pts[0, 2]), float(g_pts[1, 2])),
                (g0, g1),
                z_site,
                recoil_shift,
            )
            g_low.location.z = gz0_mm * MM_TO_BU
            g_high.location.z = gz1_mm * MM_TO_BU

    checkup_indices = [
        0,
        round(0.51 * spec.total_frames),
        max(0, round((spec.loading_timeline.final_separation_s or 14.5) * spec.studio_camera_imaging.fps) - 1),
        min(spec.total_frames - 1, round((spec.loading_timeline.final_separation_s or 14.5) * spec.studio_camera_imaging.fps) + 30),
    ]
    return set_frame, checkup_indices, {}


def _setup_unclamped_slip_actor(spec: ComposedSampleSpec, pkg, rig: StudioRig):
    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    slip_data = reconstruct_slip_from_csv(pkg.csv_path, spec)
    frames = slip_data["frames"]

    half_l = 0.5 * ms.free_length_mm
    embed = ac.embed_length_mm
    w_mm, t_mm = ms.width_mm, ms.thickness_mm or ms.width_mm
    z_vals = np.linspace(-half_l - embed, half_l + embed, 96)
    bar_obj, bar_rest = _build_bar_mesh_obj(
        "Slip_Coupon", (-0.5 * w_mm, 0.5 * w_mm), (-0.5 * t_mm, 0.5 * t_mm), z_vals, 8, 4, rig.materials["steel"], col=rig.collection
    )
    # Subtle matte jaw-scuff band inside initial upper embed zone [half_l + 1.0 .. half_l + embed - 1.5]
    scuff_z0 = half_l + 0.5 * embed
    scuff_h = max(4.0, embed - 3.0)
    scuff_obj = add_box(
        "Slip_JawScuffBand",
        (w_mm * MM_TO_BU * 1.006, t_mm * MM_TO_BU * 1.012, scuff_h * MM_TO_BU),
        loc=(0.0, 0.0, scuff_z0 * MM_TO_BU),
        mat=rig.materials["scuff"],
        bevel=0.0,
        col=rig.collection,
    )
    g0, g1 = ms.gauge_span_mm
    g_low = add_box("Slip_GaugeLow", (w_mm * MM_TO_BU * 1.015, t_mm * MM_TO_BU * 1.025, 0.0042), mat=rig.materials["ink_dark"], bevel=0.0, col=rig.collection)
    g_high = add_box("Slip_GaugeHigh", (w_mm * MM_TO_BU * 1.015, t_mm * MM_TO_BU * 1.025, 0.0042), mat=rig.materials["ink_dark"], bevel=0.0, col=rig.collection)
    rod_base_z = rig.upper_rod.location.z

    def set_frame(i: int) -> None:
        fr = frames[i]
        ch_bu = fr.crosshead_disp_mm * MM_TO_BU
        rig.upper_grip.location.z = half_l * MM_TO_BU + ch_bu
        rig.upper_rod.location.z = rod_base_z + ch_bu

        z_def, sc = evaluate_elastic_bar_from_strain(fr.eps_uni, bar_rest[:, 2], ms.free_length_mm, ms.poisson_ratio)
        pts = np.column_stack([bar_rest[:, 0] * sc, bar_rest[:, 1] * sc, z_def + half_l - (-half_l + half_l)])
        # evaluate_elastic_bar_from_strain anchors z = -half_l at -half_l (lower grip stationary!)
        pts = np.column_stack([bar_rest[:, 0] * sc, bar_rest[:, 1] * sc, z_def])
        _apply_coords_mm(bar_obj, pts)

        z_marks, _ = evaluate_elastic_bar_from_strain(
            fr.eps_uni, np.array([g0, g1, scuff_z0], dtype=np.float64), ms.free_length_mm, ms.poisson_ratio
        )
        g_low.location.z = float(z_marks[0]) * MM_TO_BU
        g_high.location.z = float(z_marks[1]) * MM_TO_BU
        scuff_obj.location.z = float(z_marks[2]) * MM_TO_BU

    pull_f = slip_data["pullout_frame"] or round(0.8 * spec.total_frames)
    checkup_indices = [0, round(0.40 * spec.total_frames), max(0, pull_f - 25), min(spec.total_frames - 1, pull_f + 45)]
    return set_frame, checkup_indices, {"slip_reconstruction": {k: v for k, v in slip_data.items() if k != "frames"}}


def _setup_cfrp_rigid_bullet_actor(scene, spec: ComposedSampleSpec, pkg, rig: StudioRig, out_dir: Path):
    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    csv_rows = load_curve_csv_rows(pkg.csv_path)
    cfrp_data = reconstruct_cfrp_from_csv(pkg.csv_path, spec)
    frames = cfrp_data["frames"]

    burst_plan = build_rigid_burst_plan(
        spec,
        csv_rows,
        delam_drop_frames=cfrp_data["delam_drop_frames"],
        tear_start_frame=cfrp_data["tear_start_frame"],
        full_sep_frame=cfrp_data["full_sep_frame"],
    )

    half_l = 0.5 * ms.free_length_mm
    embed = ac.embed_length_mm
    w_mm, t_mm = ms.width_mm, ms.thickness_mm or ms.width_mm
    g0, g1 = ms.gauge_span_mm
    mat_cfrp, mat_core = rig.materials["cfrp"], rig.materials["cfrp_core"]

    tow_actors = []
    for tow in burst_plan.tows:
        xb = (-0.5 * w_mm + tow.x0_frac * w_mm, -0.5 * w_mm + tow.x1_frac * w_mm)
        yb = (-0.5 * t_mm + tow.y0_frac * t_mm, -0.5 * t_mm + tow.y1_frac * t_mm)
        # Intact / lower mesh: full span when intact, or [-half_l-embed .. z_break_mm] when split!
        z_intact = np.linspace(-half_l - embed, half_l + embed, 56)
        z_low = np.linspace(-half_l - embed, tow.z_break_mm, 34)
        z_high = np.linspace(tow.z_break_mm, half_l + embed, 34)

        obj_full, rest_full = _build_bar_mesh_obj(
            f"CFRP_TowFull_{tow.tow_idx:02d}", xb, yb, z_intact, 1, 1, mat_cfrp, col=rig.collection
        )
        obj_low, rest_low = _build_bar_mesh_obj(
            f"CFRP_TowLow_{tow.tow_idx:02d}", xb, yb, z_low, 1, 1, mat_cfrp, mat_core, cap_top=True, col=rig.collection
        )
        obj_high, rest_high = _build_bar_mesh_obj(
            f"CFRP_TowHigh_{tow.tow_idx:02d}", xb, yb, z_high, 1, 1, mat_cfrp, mat_core, cap_bottom=True, col=rig.collection
        )

        # Per-tow segmented front/back gauge ink ticks on outer front/back faces (iy == 0 or ny_tows-1)
        ticks = []
        if tow.iy == 0 or tow.iy == ms.tow_grid[1] - 1:
            tw_bu = max(0.002, (xb[1] - xb[0]) * MM_TO_BU * 0.98)
            ty_bu = (yb[1] - yb[0]) * MM_TO_BU * 1.04
            xc = 0.5 * (xb[0] + xb[1])
            yc = 0.5 * (yb[0] + yb[1])
            t_low = add_box(f"CFRP_TickLow_{tow.tow_idx:02d}", (tw_bu, ty_bu, 0.0040), mat=rig.materials["ink_light"], bevel=0.0, col=rig.collection)
            t_high = add_box(f"CFRP_TickHigh_{tow.tow_idx:02d}", (tw_bu, ty_bu, 0.0040), mat=rig.materials["ink_light"], bevel=0.0, col=rig.collection)
            ticks = [(t_low, xc, yc, g0, "lower"), (t_high, xc, yc, g1, "upper")]

        tow_actors.append((tow, obj_full, rest_full, obj_low, rest_low, obj_high, rest_high, ticks))

    # Bake genuine Blender 5.2.1 Bullet Rigid Body carbon splinters!
    splinter_objs, baked_matrices, bullet_telemetry = build_and_bake_bullet_splinters(
        scene,
        spec,
        burst_plan,
        rig.passive_colliders,
        mat_cfrp,
        mat_core,
        rig.collection,
    )

    # Audit bristle straightness (second difference == 0) & post-snap zero oscillation mathematically!
    f_post1 = min(spec.total_frames - 1, burst_plan.full_sep_frame + 1)
    f_post2 = min(spec.total_frames - 1, burst_plan.full_sep_frame + 25)
    max_curv_mm = 0.0
    max_post_motion_mm = 0.0
    for tow, _, _, _, r_low, _, _, _ in tow_actors:
        # Centerline along z_low above root
        c1, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, r_low, "lower", frames[f_post1])
        c2, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, r_low, "lower", frames[f_post2])
        max_post_motion_mm = max(max_post_motion_mm, float(np.max(np.abs(c2 - c1))))
        # Check colinearity of pivoted portion (select slices by rest Z coordinate >= z_root)
        centers = c1.reshape(-1, 4, 3).mean(axis=1)
        rest_z_slices = r_low[:, 2].reshape(-1, 4)[:, 0]
        z_root = max(-half_l, tow.z_break_mm - max(14.0, spec.failure_post.debond_length_mm))
        active_pts = centers[rest_z_slices >= z_root - 1e-6]
        if len(active_pts) >= 3:
            p_a, p_b = active_pts[0], active_pts[-1]
            span = p_b - p_a
            norm = float(np.linalg.norm(span))
            if norm > 1e-6:
                for p_m in active_pts[1:-1]:
                    dist_line = float(np.linalg.norm(np.cross(p_m - p_a, span)) / norm)
                    max_curv_mm = max(max_curv_mm, dist_line)

    bristle_audit = {
        "max_bristle_straightness_deviation_mm": round(max_curv_mm, 8),
        "max_lower_bristle_post_snap_motion_mm": round(max_post_motion_mm, 8),
        "strictly_straight_bristles": bool(max_curv_mm < 1e-5),
        "strictly_zero_post_oscillation": bool(max_post_motion_mm == 0.0),
    }

    telemetry_dir = out_dir / "telemetry"
    telemetry_dir.mkdir(parents=True, exist_ok=True)
    traj_digest = compute_trajectory_digest(pkg)
    spec_digest = compute_spec_digest(spec)
    (telemetry_dir / f"{spec.sample_id}_bullet_telemetry.json").write_text(
        json.dumps(
            {
                **bullet_telemetry,
                "bristle_audit": bristle_audit,
                "trajectory_sha256": traj_digest,
                "render_spec_sha256": spec_digest,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    rod_base_z = rig.upper_rod.location.z

    def set_frame(i: int) -> None:
        fr = frames[i]
        jaw_bu = compute_clamped_cfrp_upper_jaw_disp_mm(fr, ms.free_length_mm, ms.poisson_ratio) * MM_TO_BU
        rig.upper_grip.location.z = half_l * MM_TO_BU + jaw_bu
        rig.upper_rod.location.z = rod_base_z + jaw_bu

        for tow, obj_full, rest_full, obj_low, rest_low, obj_high, rest_high, ticks in tow_actors:
            has_snapped = fr.rupture_step_reached >= tow.snap_step_order
            is_delam = (not has_snapped) and (tow.delam_tier > 0) and (fr.active_delam_stage >= tow.delam_tier)

            if not has_snapped and not is_delam:
                obj_full.hide_render = False
                obj_low.hide_render = True
                obj_high.hide_render = True
                pts_full, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_full, "lower", fr)
                _apply_coords_mm(obj_full, pts_full)
            else:
                obj_full.hide_render = True
                obj_low.hide_render = False
                obj_high.hide_render = False
                pts_low, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_low, "lower", fr)
                pts_high, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_high, "upper", fr)
                _apply_coords_mm(obj_low, pts_low)
                _apply_coords_mm(obj_high, pts_high)

            for tick_obj, xc, yc, z_mark, side_half in ticks:
                probe = np.array([[xc, yc, z_mark]], dtype=np.float64)
                use_half = "lower" if (not has_snapped and not is_delam) else side_half
                pt_m, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, probe, use_half, fr)
                tick_obj.location = (float(pt_m[0, 0]) * MM_TO_BU, float(pt_m[0, 1]) * MM_TO_BU, float(pt_m[0, 2]) * MM_TO_BU)

        pose_baked_splinters(splinter_objs, baked_matrices, burst_plan, i)

    d2_f = cfrp_data["delam_drop_frames"][-1] if cfrp_data["delam_drop_frames"] else round(0.6 * spec.total_frames)
    sep_f = cfrp_data["full_sep_frame"]
    if sep_f is None:
        checkup_indices = [0, round(0.35 * spec.total_frames), round(0.70 * spec.total_frames), spec.total_frames - 1]
    else:
        checkup_indices = [0, min(sep_f - 4, d2_f + 12), sep_f, min(spec.total_frames - 1, sep_f + 28)]
    return set_frame, checkup_indices, {"bullet_telemetry": bullet_telemetry, "bristle_audit": bristle_audit}


def _encode_png_sequence_to_mp4(frames_dir: Path, out_mp4: Path, fps: int, crf: int) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(fps),
        "-i",
        str(frames_dir / "frame_%04d.png"),
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg encoding failed ({proc.returncode}):\n{proc.stderr[-1200:]}")


def run_blender_render(spec_json: Path, out_dir: Path, *, render_video: bool = False) -> dict[str, Any]:
    from mathutils import Vector

    t0 = time.monotonic()
    spec = ComposedSampleSpec.from_json(spec_json)
    pkg = load_trajectory_package(out_dir, spec.sample_id)
    npz = np.load(pkg.npz_path, allow_pickle=False)
    solver_kind = str(npz["solver_kind"])

    scene = clear_blender_scene()
    rig = build_isolated_studio(scene, spec)

    if solver_kind == "calculix_3d":
        set_frame, checkup_indices, extra_report = _setup_calculix_ductile_actor(spec, pkg, rig)
    else:
        mech = str(npz["mechanism"])
        if mech == "coulomb_stick_slip":
            set_frame, checkup_indices, extra_report = _setup_unclamped_slip_actor(spec, pkg, rig)
        elif mech == "laminate_delam_progressive_burst":
            set_frame, checkup_indices, extra_report = _setup_cfrp_rigid_bullet_actor(scene, spec, pkg, rig, out_dir)
        else:
            raise ValueError(f"Unknown contact_laminate mechanism: {mech!r}")

    import bpy

    # 1. Always render 4 key checkup frames + 1:1 fracture/jaw macro close-up
    vis_dir = out_dir / "visual_checkups" / spec.sample_id
    vis_dir.mkdir(parents=True, exist_ok=True)
    saved_checkups: list[str] = []
    for idx in checkup_indices:
        set_frame(idx)
        out_png = vis_dir / f"f_{idx:04d}.png"
        scene.render.filepath = str(out_png)
        bpy.ops.render.render(write_still=True)
        saved_checkups.append(str(out_png))

    # Macro close-up on fracture zone (or upper jaw mouth for unclamped slip)
    orig_loc = rig.camera.location.copy()
    orig_rot = rig.camera.rotation_euler.copy()
    orig_lens = rig.camera.data.lens
    macro_z = (
        0.5 * spec.material_specimen.free_length_mm * MM_TO_BU
        if spec.apparatus_clamp.clamp_state == "未夹紧"
        else spec.failure_post.site_coord_mm * MM_TO_BU
    )
    macro_target = Vector((0.0, 0.0, macro_z))
    set_frame(checkup_indices[2])
    rig.camera.data.lens = 115.0
    rig.camera.location = macro_target + (orig_loc - rig.cam_target) * 0.42
    rig.camera.rotation_euler = (macro_target - rig.camera.location).to_track_quat("-Z", "Y").to_euler()
    macro_png = vis_dir / "closeup_fracture.png"
    scene.render.filepath = str(macro_png)
    bpy.ops.render.render(write_still=True)
    saved_checkups.append(str(macro_png))

    # Restore exact fixed camera
    rig.camera.location = orig_loc
    rig.camera.rotation_euler = orig_rot
    rig.camera.data.lens = orig_lens

    mp4_path = None
    mp4_sha256 = None
    traj_digest = compute_trajectory_digest(pkg)
    spec_digest = compute_spec_digest(spec)
    rendered_unique_frames = len(saved_checkups)

    if not render_video:
        mp4_path, mp4_sha256 = resolve_preserved_mp4_binding(
            vis_dir, out_dir, spec.sample_id, traj_digest, spec_digest
        )

    # 2. Optional full MP4 sequence rendering
    if render_video:
        tmp_frames = out_dir / "_tmp_frames" / spec.sample_id
        if tmp_frames.exists():
            shutil.rmtree(tmp_frames)
        tmp_frames.mkdir(parents=True, exist_ok=True)

        rows = load_curve_csv_rows(pkg.csv_path)
        fps = spec.studio_camera_imaging.fps
        f_load_start = round(spec.loading_timeline.load_start_s * fps)
        # Identify true terminal motionless frame (after crosshead stops AND all Bullet splinters settle)
        stationary_from = spec.total_frames
        if spec.loading_timeline.final_separation_s is not None:
            f_sep = round(spec.loading_timeline.final_separation_s * fps)
            f_coast_end = f_sep + round((spec.failure_post.coasting_duration_s + 0.5) * fps) + 45
            if spec.failure_post.free_shard_count > 0:
                f_coast_end = max(f_coast_end, f_sep + round(1.8 * fps))
            if f_coast_end < spec.total_frames - 2:
                stationary_from = f_coast_end

        idle_master: Path | None = None
        tail_master: Path | None = None
        unique_count = 0
        for i in range(spec.total_frames):
            dst = tmp_frames / f"frame_{i:04d}.png"
            if i < max(1, f_load_start - 1) and rows[i]["crosshead_disp_mm"] == 0.0:
                if idle_master is None:
                    set_frame(i)
                    scene.render.filepath = str(dst)
                    bpy.ops.render.render(write_still=True)
                    idle_master = dst
                    unique_count += 1
                else:
                    shutil.copyfile(idle_master, dst)
            elif i > stationary_from and abs(rows[i]["crosshead_disp_mm"] - rows[stationary_from]["crosshead_disp_mm"]) < 1e-6:
                if tail_master is None:
                    set_frame(i)
                    scene.render.filepath = str(dst)
                    bpy.ops.render.render(write_still=True)
                    tail_master = dst
                    unique_count += 1
                else:
                    shutil.copyfile(tail_master, dst)
            else:
                set_frame(i)
                scene.render.filepath = str(dst)
                bpy.ops.render.render(write_still=True)
                unique_count += 1

        mp4_out = out_dir / "videos" / f"{spec.sample_id}.mp4"
        _encode_png_sequence_to_mp4(tmp_frames, mp4_out, fps, spec.studio_camera_imaging.crf_and_noise[0])
        shutil.rmtree(tmp_frames, ignore_errors=True)
        mp4_path = str(mp4_out)
        mp4_sha256 = sha256_file(mp4_out)
        rendered_unique_frames = unique_count

    report = {
        "sample_id": spec.sample_id,
        "render_seconds": round(time.monotonic() - t0, 3),
        "rendered_unique_frames": rendered_unique_frames,
        "checkup_pngs": saved_checkups,
        "mp4_path": mp4_path,
        "mp4_sha256": mp4_sha256,
        "trajectory_sha256": traj_digest,
        "render_spec_sha256": spec_digest,
        **extra_report,
    }
    (vis_dir / "render_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec-json", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--video", action="store_true")
    # Strip Blender's own CLI flags before `--`
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    args = parser.parse_args(argv)
    rep = run_blender_render(args.spec_json, args.out_dir, render_video=args.video)
    print(json.dumps(rep, ensure_ascii=False))


if __name__ == "__main__":
    main()
