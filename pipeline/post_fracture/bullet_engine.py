"""
Generic Blender 5.2.1 Bullet Rigid Body Shard Baker.

Consumes any list of generic `ShardSpec` objects (carbon splinters, ceramic chunks, degripped halves)
without knowing anything about specimen constitutive laws or solvers. Preserves real gravity (-98.1 BU/s^2
at MM_TO_BU=0.01), >=24 substeps/frame anti-tunneling, 2-frame LINEAR pre-release priming, and deterministic
world-matrix playback after detaching live RB cache.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .energy_budget import ShardSpec

MM_TO_BU = 0.01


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


def _build_shard_mesh(shard: ShardSpec, mat_outer, mat_core):
    import bmesh
    import bpy
    from mathutils import Vector

    name = f"BulletShard_{shard.shard_id:02d}"
    lz, wx, ty = (d * MM_TO_BU for d in shard.dims_mm)
    bm = bmesh.new()
    if shard.shape == "box":
        bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.scale(bm, vec=Vector((wx, ty, lz)), verts=bm.verts)
    else:
        skew = 0.18 * lz * (1.0 if shard.shard_id % 2 == 0 else -1.0)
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


def bake_rigid_shards(
    scene,
    shards: Sequence[ShardSpec],
    passive_colliders: Sequence[Any],
    *,
    sample_id: str,
    fps: float,
    total_frames: int,
    substeps_per_frame: int,
    motion_damping: float,
    support_floor_z_mm: float,
    materials: dict[str, Any],
    collection: Any,
    pre_fracture_load_kN: float = 0.0,
    releasable_strain_energy_J: float = 0.0,
    kinetic_budget_ceiling_J: float = 0.0,
) -> tuple[list[Any], list[list[Any]], dict[str, Any]]:
    """Simulate ACTIVE rigid shards against PASSIVE colliders once and bake deterministic world matrices."""
    import bpy
    from mathutils import Euler, Vector

    for pobj in passive_colliders:
        _add_rigidbody(scene, pobj, "PASSIVE", collision_shape="BOX")

    shard_objs: list[Any] = []
    dt = 1.0 / float(fps)
    for sp in shards:
        mat_outer = materials[sp.outer_material_key]
        mat_core = materials[sp.core_material_key]
        obj = _build_shard_mesh(sp, mat_outer, mat_core)
        collection.objects.link(obj)
        rb = _add_rigidbody(scene, obj, "ACTIVE", collision_shape="CONVEX_HULL")
        rb.mass = max(1e-6, sp.mass_kg)
        rb.linear_damping = motion_damping * 0.45
        rb.angular_damping = 0.55
        rb.use_deactivation = True

        c_bu = Vector(tuple(c * MM_TO_BU for c in sp.origin_mm))
        v_bu_s = Vector(tuple(v * 10.0 for v in sp.vel_m_s))
        rot0 = Euler(sp.rot_euler_rad, "XYZ")
        rot_prev = Euler(
            (
                sp.rot_euler_rad[0] - sp.omega_rad_s[0] * dt,
                sp.rot_euler_rad[1] - sp.omega_rad_s[1] * dt,
                sp.rot_euler_rad[2] - sp.omega_rad_s[2] * dt,
            ),
            "XYZ",
        )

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
            fcurves = getattr(obj.animation_data.action, "fcurves", None)
            if fcurves is not None:
                for fc in fcurves:
                    for kp in fc.keyframe_points:
                        kp.interpolation = "LINEAR"
        shard_objs.append(obj)

    rw = scene.rigidbody_world
    rw.substeps_per_frame = max(24, substeps_per_frame)
    rw.solver_iterations = 28
    rw.point_cache.frame_start = 1
    rw.point_cache.frame_end = total_frames

    baked_matrices: list[list[Any]] = []
    for f_0b in range(total_frames):
        scene.frame_set(f_0b + 1)
        baked_matrices.append([obj.matrix_world.copy() for obj in shard_objs])

    per_shard_telemetry = []
    for idx, sp in enumerate(shards):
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
                "shard_id": sp.shard_id,
                "release_frame": rel_0b,
                "planned_ke_J": round(sp.ke_total_J, 7),
                "first_step_disp_mm": round(disp_step1_mm, 3),
                "terminal_z_mm": round(end_z_mm, 3),
                "terminal_speed_m_s": round(end_speed_m_s, 5),
                "settled_on_support": bool(end_speed_m_s < 0.08 and end_z_mm >= support_floor_z_mm - 12.0),
            }
        )

    view_layer = scene.view_layers[0]
    for obj in [*shard_objs, *passive_colliders]:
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

    total_ke = sum(sp.ke_total_J for sp in shards)
    telemetry = {
        "sample_id": sample_id,
        "pre_fracture_load_kN": round(pre_fracture_load_kN, 4),
        "releasable_strain_energy_J": round(releasable_strain_energy_J, 6),
        "kinetic_budget_ceiling_J": round(kinetic_budget_ceiling_J, 6),
        "total_splinter_ke_J": round(total_ke, 6),
        "energy_conservation_ok": bool(total_ke <= kinetic_budget_ceiling_J + 1e-9),
        "splinter_count": len(shard_objs),
        "all_splinters_settled": all(item["settled_on_support"] for item in per_shard_telemetry),
        "splinters": per_shard_telemetry,
    }
    return shard_objs, baked_matrices, telemetry


def pose_baked_shards(
    shard_objs: Sequence[Any],
    baked_matrices: Sequence[Sequence[Any]],
    shards: Sequence[ShardSpec],
    frame_0based: int,
) -> None:
    mats = baked_matrices[frame_0based]
    for idx, (obj, sp) in enumerate(zip(shard_objs, shards)):
        visible = frame_0based >= sp.release_frame
        obj.hide_render = not visible
        obj.hide_viewport = not visible
        if visible:
            obj.matrix_world = mats[idx]
