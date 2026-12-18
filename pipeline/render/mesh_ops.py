"""Reusable Blender specimen mesh & fracture-cap utilities (pure geometry, zero solver imports)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from pipeline.studio.builder import MM_TO_BU
from pipeline.timeline.scheduler import sha256_file


def build_bar_mesh_obj(
    name: str,
    x_bounds_mm: tuple[float, float],
    y_bounds_mm: tuple[float, float],
    z_values_mm: np.ndarray,
    nx: int,
    ny: int,
    mat_outer,
    mat_cap=None,
    cap_bottom: bool = False,
    cap_top: bool = False,
    col=None,
    smooth_sides: bool = False,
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
    for zv in z_values_mm:
        layer = []
        for yv in ys:
            row = []
            for xv in xs:
                v = bm.verts.new(Vector((xv * MM_TO_BU, yv * MM_TO_BU, float(zv) * MM_TO_BU)))
                row.append(v)
                rest_mm.append((float(xv), float(yv), float(zv)))
            layer.append(row)
        grid.append(layer)

    for iz in range(nz):
        for ix in range(nx):
            f_front = bm.faces.new((grid[iz][0][ix], grid[iz][0][ix + 1], grid[iz + 1][0][ix + 1], grid[iz + 1][0][ix]))
            f_back = bm.faces.new((grid[iz][ny][ix + 1], grid[iz][ny][ix], grid[iz + 1][ny][ix], grid[iz + 1][ny][ix + 1]))
            if smooth_sides:
                f_front.smooth = True
                f_back.smooth = True
        for iy in range(ny):
            f_left = bm.faces.new((grid[iz][iy + 1][0], grid[iz][iy][0], grid[iz + 1][iy][0], grid[iz + 1][iy + 1][0]))
            f_right = bm.faces.new((grid[iz][iy][nx], grid[iz][iy + 1][nx], grid[iz + 1][iy + 1][nx], grid[iz + 1][iy][nx]))
            if smooth_sides:
                f_left.smooth = True
                f_right.smooth = True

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
    if smooth_sides:
        mod = obj.modifiers.new(name="SmoothSidesEdgeSplit", type="EDGE_SPLIT")
        mod.use_edge_angle = True
        mod.split_angle = math.radians(38.0)
    col.objects.link(obj)
    return obj, np.array(rest_mm, dtype=np.float64)


def apply_coords_mm(obj, coords_mm: np.ndarray) -> None:
    flat_bu = (coords_mm * MM_TO_BU).astype(np.float32).ravel()
    obj.data.vertices.foreach_set("co", flat_bu)
    obj.data.update()


def shear_cup_cone_offset_mm(
    x_mm: np.ndarray,
    y_mm: np.ndarray,
    width_mm: float,
    thick_mm: float,
    angle_deg: float,
) -> np.ndarray:
    slope = math.tan(math.radians(min(55.0, max(15.0, angle_deg)))) * 0.34
    xn = x_mm / max(1e-6, 0.5 * width_mm)
    yn = y_mm / max(1e-6, 0.5 * thick_mm)
    r2 = np.minimum(1.0, 0.7 * (xn ** 2) + 0.3 * (yn ** 2))
    cup = -0.85 * (1.0 - r2)
    rough = 0.24 * np.sin(x_mm * 1.45 + 0.5) * np.cos(y_mm * 2.1)
    return slope * x_mm + cup + rough


def compute_post_fracture_gauge_z_mm(
    g_pts_z_mm: tuple[float, float],
    gauge_span_mm: tuple[float, float],
    z_site_mm: float,
    recoil_shift_mm: float,
) -> tuple[float, float]:
    """Attach each gauge mark rigidly to its post-fracture remnant (lower < z_site_mm, upper >= z_site_mm)."""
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
