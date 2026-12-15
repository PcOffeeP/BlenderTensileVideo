"""
Headless Blender 5.2.1 Rigid Straight-Wedge Delamination, 1-Frame Stiff Bristle Arrest,
and Bullet Rigid Body Carbon-Splinter / Shard Baker.

Zero soft Gaussian bowing, zero post-fracture sin/cos oscillation:
  1. Pre-fracture: load-bearing core tows stay 100% straight and taut; outer delaminated plies
     hinge open strictly as straight rigid flat wedges (d^2x/dz^2 == 0).
  2. Burst frame: snapping tows release elastic stretch in 1 frame into completely stationary
     stiff straight jagged residual bristles (0.000000 mm/frame post-snap local motion).
  3. Detached splinters: simulated sequentially by Blender's Bullet Rigid Body engine under
     real 9.81 m/s^2 gravity and convex-hull collisions with lower grip & catch tray.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from pipeline.blocks.definitions import ComposedSampleSpec
from pipeline.fracture_rb.energy_budget import BristleStubPlan, RigidBurstPlan
from pipeline.solvers.contact_laminate import (
    ReconstructedCFRPFrame,
    evaluate_elastic_bar_from_strain,
)
from pipeline.studios.builder import MM_TO_BU


def _so3_rotation_matrix(rx_rad: float, ry_rad: float) -> np.ndarray:
    """Exact 3x3 orthogonal matrix R = R_y(ry_rad) @ R_x(rx_rad) in SO(3) (R.T @ R = I, det = +1)."""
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
    """
    Rotate the free flap half-space rigidly in SE(3) around `pivot_xyz_mm`.
    Preserves all 3D Euclidean distances, corner-to-corner diagonals, and 90-deg edge dot products.
    """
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
    fr: ReconstructedCFRPFrame,
    free_length_mm: float,
    poisson_ratio: float,
) -> float:
    """
    Specimen-end displacement at the clamped upper jaw (excluding machine-frame compliance F / K_m
    while intact tows still carry load, so clamped coupons experience zero artificial jaw slip).
    """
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
    spec: ComposedSampleSpec,
    tow: BristleStubPlan,
    rest_xyz_mm: np.ndarray,
    half: str,
    fr: ReconstructedCFRPFrame,
) -> tuple[np.ndarray, bool]:
    """
    Pure-NumPy SE(3) piecewise-rigid kinematics for one CFRP fiber tow half ('lower' or 'upper').
    Returns (world_coords_mm, hide_render).

    Mathematically guaranteed:
      - Full 3x3 SO(3) orthogonal hinge rotation on finite-width plies & bristles (zero shear,
        exact corner-to-corner diagonal & perpendicular dot-product invariance, d^2x/dz^2 == 0).
      - Once tow has snapped (fr.rupture_step_reached >= tow.snap_step_order), lower bristle coordinates
        are 100% invariant across all subsequent frames (zero wobble!), and upper bristle translates
        strictly rigidly with crosshead_disp_mm.
    """
    ms = spec.material_specimen
    fp = spec.failure_post
    free_l = ms.free_length_mm
    half_l = 0.5 * free_l
    nu = ms.poisson_ratio
    t_mm = ms.thickness_mm if ms.thickness_mm is not None else ms.width_mm
    xc_tow = (-0.5 + 0.5 * (tow.x0_frac + tow.x1_frac)) * ms.width_mm
    yc_tow = (-0.5 + 0.5 * (tow.y0_frac + tow.y1_frac)) * t_mm

    x0 = rest_xyz_mm[:, 0]
    y0 = rest_xyz_mm[:, 1]
    z0 = rest_xyz_mm[:, 2]

    has_snapped = fr.rupture_step_reached >= tow.snap_step_order
    is_delam_active = (not has_snapped) and (tow.delam_tier > 0) and (fr.active_delam_stage >= tow.delam_tier)

    if not has_snapped and not is_delam_active:
        # Intact load-bearing tow: render only 'lower' full-span object (hide 'upper') for seamless continuity
        if half == "upper":
            return rest_xyz_mm.copy(), True
        z_def, sc = evaluate_elastic_bar_from_strain(fr.eps_uni, z0, free_l, nu)
        out = np.column_stack([x0 * sc, y0 * sc, z_def])
        return out, False

    if is_delam_active:
        # Outer ply has split at z_break_mm! Both lower and upper segments are visible;
        # the delaminated flap side pivots rigidly in SO(3) as a STRAIGHT flat wedge from z_root to z_break_mm!
        z_def, sc = evaluate_elastic_bar_from_strain(fr.eps_uni, z0, free_l, nu)
        base_pts = np.column_stack([x0 * sc, y0 * sc, z_def])

        flap_half = "upper" if tow.delam_root_sign > 0 else "lower"
        stage_idx = min(len(fp.delam_stages) - 1, tow.delam_tier - 1)
        tier_open_frac = 1.0 if fr.active_delam_stage > tow.delam_tier else fr.wedge_open_frac
        wedge_deg = fp.delam_stages[stage_idx].wedge_angle_deg * tier_open_frac
        theta_x = math.radians(math.copysign(wedge_deg, tow.post_splay_x_deg))
        theta_y = math.radians(math.copysign(wedge_deg * 0.45, tow.post_splay_y_deg))

        if half == flap_half:
            z_root = (
                min(half_l - 2.0, tow.z_break_mm + fp.debond_length_mm)
                if half == "upper"
                else max(-half_l + 2.0, tow.z_break_mm - fp.debond_length_mm)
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

    # Tow HAS SNAPPED! Instantaneous 1-frame elastic tension release into stationary rigid straight bristles!
    theta_x = math.radians(tow.post_splay_x_deg)
    theta_y = math.radians(tow.post_splay_y_deg)
    hinge_span = max(14.0, fp.debond_length_mm)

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
    else:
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


def _add_rigidbody(scene, obj, body_type: str, *, collision_shape: str = "CONVEX_HULL"):
    import bpy

    view_layer = scene.view_layers[0]
    with bpy.context.temp_override(
        scene=scene,
        view_layer=view_layer,
        object=obj,
        active_object=obj,
        selected_objects=[obj],
        selected_editable_objects=[obj],
    ):
        res = bpy.ops.rigidbody.object_add(type=body_type)
        if "FINISHED" not in res:
            raise RuntimeError(f"Failed to add rigidbody ({body_type}) to {obj.name}")
    rb = obj.rigid_body
    rb.collision_shape = collision_shape
    rb.use_margin = True
    rb.collision_margin = 0.0004
    rb.friction = 0.72
    rb.restitution = 0.14
    return rb


def _build_tapered_splinter_mesh(name: str, dims_mm: tuple[float, float, float], seed_idx: int, mat_outer, mat_core):
    """Build a sharp jagged convex carbon splinter (slightly tapered prism, zero cell_fracture dependency)."""
    import bmesh
    import bpy
    from mathutils import Vector

    lz, wx, ty = (d * MM_TO_BU for d in dims_mm)
    bm = bmesh.new()
    # 8-vertex asymmetric splinter wedge so it looks like a torn carbon lamina sliver rather than a brick
    skew = 0.18 * lz * (1.0 if seed_idx % 2 == 0 else -1.0)
    taper_top = 0.42
    taper_bot = 0.55
    pts = [
        (-0.5 * wx * taper_bot, -0.5 * ty, -0.5 * lz),
        (0.5 * wx, -0.5 * ty, -0.5 * lz + skew),
        (0.5 * wx, 0.5 * ty, -0.5 * lz + skew),
        (-0.5 * wx * taper_bot, 0.5 * ty, -0.5 * lz),
        (-0.5 * wx, -0.5 * ty * taper_top, 0.5 * lz - skew),
        (0.5 * wx * taper_top, -0.5 * ty * taper_top, 0.5 * lz),
        (0.5 * wx * taper_top, 0.5 * ty * taper_top, 0.5 * lz),
        (-0.5 * wx, 0.5 * ty * taper_top, 0.5 * lz - skew),
    ]
    vs = [bm.verts.new(Vector(p)) for p in pts]
    faces = [
        (0, 3, 2, 1),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (1, 2, 6, 5),
        (2, 3, 7, 6),
        (3, 0, 4, 7),
    ]
    for f_idx, f in enumerate(faces):
        bf = bm.faces.new([vs[k] for k in f])
        bf.material_index = 1 if f_idx in (0, 1, 3) else 0
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    mesh = bpy.data.meshes.new(name + "_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    obj.data.materials.append(mat_outer)
    obj.data.materials.append(mat_core)
    return obj


def build_and_bake_bullet_splinters(
    scene,
    spec: ComposedSampleSpec,
    burst_plan: RigidBurstPlan,
    passive_colliders: list[Any],
    mat_outer,
    mat_core,
    collection,
) -> tuple[list[Any], list[list[Any]], dict[str, Any]]:
    """
    Create ACTIVE Bullet Rigid Body carbon splinters, register PASSIVE grip/tray colliders,
    step scene sequentially from frame 1..total_frames once to bake exact world transforms into memory,
    then remove rigidbody_world dependence so random/checkup frame rendering replays 100% deterministically!
    """
    import bpy
    from mathutils import Euler, Vector

    fps = float(spec.studio_camera_imaging.fps)
    total_frames = spec.total_frames

    for pobj in passive_colliders:
        _add_rigidbody(scene, pobj, "PASSIVE", collision_shape="BOX")

    splinter_objs: list[Any] = []
    for sp in burst_plan.splinters:
        obj = _build_tapered_splinter_mesh(
            f"CFRP_Splinter_{sp.splinter_id:02d}",
            sp.dims_mm,
            sp.splinter_id,
            mat_outer,
            mat_core,
        )
        collection.objects.link(obj)
        rb = _add_rigidbody(scene, obj, "ACTIVE", collision_shape="CONVEX_HULL")
        rb.mass = max(1e-6, sp.mass_kg)
        rb.linear_damping = spec.failure_post.motion_damping * 0.45
        rb.angular_damping = 0.55
        rb.use_deactivation = True

        # Convert mm -> BU (1 BU = 0.1 m) and m/s -> BU/s (1 m/s = 10 BU/s)
        c_bu = Vector(tuple(c * MM_TO_BU for c in sp.origin_mm))
        v_bu_s = Vector(tuple(v * 10.0 for v in sp.vel_m_s))
        rot0 = Euler(sp.rot_euler_rad, "XYZ")
        dt = 1.0 / fps
        rot_prev = Euler(
            (
                sp.rot_euler_rad[0] - sp.omega_rad_s[0] * dt,
                sp.rot_euler_rad[1] - sp.omega_rad_s[1] * dt,
                sp.rot_euler_rad[2] - sp.omega_rad_s[2] * dt,
            ),
            "XYZ",
        )

        # Blender frame index is 1-based; sp.release_frame is 0-based!
        # At Blender frame f_rel (= sp.release_frame), splinter is primed at origin with velocity v_bu_s;
        # at Blender frame f_rel + 1 (= 0-based frame sp.release_frame), kinematic=False so Bullet flies it!
        f_rel_1b = max(2, sp.release_frame)
        rb.kinematic = True
        rb.keyframe_insert(data_path="kinematic", frame=1)
        rb.keyframe_insert(data_path="kinematic", frame=f_rel_1b)

        obj.location = c_bu - v_bu_s * dt
        obj.rotation_euler = rot_prev
        obj.keyframe_insert(data_path="location", frame=1)
        obj.keyframe_insert(data_path="rotation_euler", frame=1)
        if f_rel_1b - 1 > 1:
            obj.keyframe_insert(data_path="location", frame=f_rel_1b - 1)
            obj.keyframe_insert(data_path="rotation_euler", frame=f_rel_1b - 1)

        obj.location = c_bu
        obj.rotation_euler = rot0
        obj.keyframe_insert(data_path="location", frame=f_rel_1b)
        obj.keyframe_insert(data_path="rotation_euler", frame=f_rel_1b)

        rb.kinematic = False
        rb.keyframe_insert(data_path="kinematic", frame=f_rel_1b + 1)
        if obj.animation_data and obj.animation_data.action:
            action = obj.animation_data.action
            fcurves = getattr(action, "fcurves", None)
            if fcurves is not None:
                for fc in fcurves:
                    for kp in fc.keyframe_points:
                        kp.interpolation = "LINEAR"
        splinter_objs.append(obj)

    rw = scene.rigidbody_world
    rw.substeps_per_frame = max(24, spec.studio_camera_imaging.substeps_per_frame)
    rw.solver_iterations = 28
    rw.point_cache.frame_start = 1
    rw.point_cache.frame_end = total_frames

    # Sequential Bullet simulation step 1..total_frames -> record exact world transforms
    baked_matrices: list[list[Any]] = []
    for f_0b in range(total_frames):
        scene.frame_set(f_0b + 1)
        frame_mats = [obj.matrix_world.copy() for obj in splinter_objs]
        baked_matrices.append(frame_mats)

    # Compute physical Bullet telemetry before detaching live RB cache
    tray_z_mm = (-0.5 * spec.material_specimen.free_length_mm - spec.apparatus_clamp.embed_length_mm - 17.0)
    per_shard_telemetry = []
    for idx, sp in enumerate(burst_plan.splinters):
        rel_0b = sp.release_frame
        p_rel = baked_matrices[min(total_frames - 1, rel_0b)][idx].translation
        p_next = baked_matrices[min(total_frames - 1, rel_0b + 1)][idx].translation
        p_end_prev = baked_matrices[max(0, total_frames - 2)][idx].translation
        p_end = baked_matrices[total_frames - 1][idx].translation
        disp_step1_mm = float((p_next - p_rel).length / MM_TO_BU)
        end_speed_m_s = float(((p_end - p_end_prev).length / MM_TO_BU) * 1e-3 * fps)
        end_z_mm = float(p_end.z / MM_TO_BU)
        per_shard_telemetry.append(
            {
                "splinter_id": sp.splinter_id,
                "release_frame": rel_0b,
                "planned_ke_J": round(sp.ke_total_J, 7),
                "first_step_disp_mm": round(disp_step1_mm, 3),
                "terminal_z_mm": round(end_z_mm, 3),
                "terminal_speed_m_s": round(end_speed_m_s, 5),
                "settled_on_support": bool(end_speed_m_s < 0.08 and end_z_mm >= tray_z_mm - 12.0),
            }
        )

    # Detach rigidbody properties & animation data so frame-by-frame pose_splinters() owns matrix_world 100%
    view_layer = scene.view_layers[0]
    for obj in [*splinter_objs, *passive_colliders]:
        if obj.rigid_body is not None:
            with bpy.context.temp_override(
                scene=scene,
                view_layer=view_layer,
                object=obj,
                active_object=obj,
                selected_objects=[obj],
                selected_editable_objects=[obj],
            ):
                bpy.ops.rigidbody.object_remove()
        if obj.animation_data is not None:
            obj.animation_data_clear()

    telemetry = {
        "sample_id": spec.sample_id,
        "pre_fracture_load_kN": round(burst_plan.pre_fracture_load_kN, 4),
        "releasable_strain_energy_J": round(burst_plan.releasable_strain_energy_J, 6),
        "kinetic_budget_ceiling_J": round(burst_plan.kinetic_budget_ceiling_J, 6),
        "total_splinter_ke_J": round(burst_plan.total_splinter_ke_J, 6),
        "energy_conservation_ok": bool(burst_plan.total_splinter_ke_J <= burst_plan.kinetic_budget_ceiling_J + 1e-9),
        "splinter_count": len(splinter_objs),
        "all_splinters_settled": all(item["settled_on_support"] for item in per_shard_telemetry),
        "splinters": per_shard_telemetry,
    }
    return splinter_objs, baked_matrices, telemetry


def pose_baked_splinters(
    splinter_objs: list[Any],
    baked_matrices: list[list[Any]],
    burst_plan: RigidBurstPlan,
    frame_0based: int,
) -> None:
    """Apply baked Bullet world transforms & pre-release visibility at exact 0-based video frame."""
    mats = baked_matrices[frame_0based]
    for idx, (obj, sp) in enumerate(zip(splinter_objs, burst_plan.splinters)):
        visible = frame_0based >= sp.release_frame
        obj.hide_render = not visible
        obj.hide_viewport = not visible
        if visible:
            obj.matrix_world = mats[idx]
