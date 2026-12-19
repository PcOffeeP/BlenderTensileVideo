"""
Mutually exclusive Train (Track 1A + Track 2) vs Val (Track 1B) Blender 5.2.1 studio builders.

Preserves all machine, grip, backdrop, and natural PBR material assets so visual staging
co-varies with physical parameter changes while enforcing strict Train/Val pool isolation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from pipeline.spec.definitions import SampleSpec

MM_TO_BU = 0.01


@dataclass
class StudioRig:
    collection: Any
    lower_grip: Any
    upper_grip: Any
    upper_rod: Any
    camera: Any
    passive_colliders: list[Any]
    materials: dict[str, Any]
    cam_target: Any
    cam_pos: Any


def clear_blender_scene():
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    scene.gravity = (0.0, 0.0, -98.1)
    return scene


def _ensure_nodes(mat):
    if getattr(mat, "node_tree", None) is None:
        mat.use_nodes = True
    return mat.node_tree


def _link_obj(obj, col):
    if obj.name not in col.objects:
        col.objects.link(obj)
    return obj


def add_box(
    name: str,
    size: tuple[float, float, float],
    loc=(0.0, 0.0, 0.0),
    rot=(0.0, 0.0, 0.0),
    mat=None,
    bevel=0.003,
    col=None,
):
    import bmesh
    import bpy
    from mathutils import Euler, Vector

    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=Vector(size), verts=bm.verts)
    mesh = bpy.data.meshes.new(name + "_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = Vector(loc)
    obj.rotation_euler = Euler(rot, "XYZ")
    if mat is not None:
        obj.data.materials.append(mat)
    _link_obj(obj, col)
    if bevel > 0:
        mod = obj.modifiers.new("Bevel", "BEVEL")
        mod.width = bevel
        mod.segments = 2
        mod.limit_method = "ANGLE"
    return obj


def add_cyl(
    name: str,
    radius: float,
    depth: float,
    loc=(0.0, 0.0, 0.0),
    rot=(0.0, 0.0, 0.0),
    segs=32,
    mat=None,
    bevel=0.002,
    col=None,
):
    import bmesh
    import bpy
    from mathutils import Euler, Vector

    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=radius, radius2=radius, depth=depth)
    mesh = bpy.data.meshes.new(name + "_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = Vector(loc)
    obj.rotation_euler = Euler(rot, "XYZ")
    if mat is not None:
        obj.data.materials.append(mat)
    _link_obj(obj, col)
    if bevel > 0:
        mod = obj.modifiers.new("Bevel", "BEVEL")
        mod.width = bevel
        mod.segments = 2
        mod.limit_method = "ANGLE"
    return obj


def _make_matte_machine_mat(name: str, rgb: tuple[float, float, float], metallic=0.30, roughness=0.55):
    import bpy

    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*rgb, 1.0)
    nt = _ensure_nodes(mat)
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Roughness"].default_value = roughness
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _make_brushed_steel_mat():
    import bpy

    mat = bpy.data.materials.new("Natural_Brushed_Steel")
    mat.diffuse_color = (0.60, 0.62, 0.65, 1.0)
    nt = _ensure_nodes(mat)
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    tex = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (12.0, 12.0, 180.0)
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 18.0
    noise.inputs["Detail"].default_value = 8.0
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.25
    ramp.color_ramp.elements[0].color = (0.50, 0.52, 0.55, 1.0)
    ramp.color_ramp.elements[1].position = 0.78
    ramp.color_ramp.elements[1].color = (0.68, 0.70, 0.73, 1.0)
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.05
    bsdf.inputs["Metallic"].default_value = 0.84
    bsdf.inputs["Roughness"].default_value = 0.36
    nt.links.new(tex.outputs["Object"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], noise.inputs["Vector"])
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _make_steel_fracture_core_mat():
    return _make_matte_machine_mat("Natural_Steel_FractureCore", (0.28, 0.29, 0.31), metallic=0.45, roughness=0.78)


def _make_cfrp_natural_mat():
    import bpy

    mat = bpy.data.materials.new("Natural_CFRP_Graphite")
    mat.diffuse_color = (0.024, 0.026, 0.030, 1.0)
    nt = _ensure_nodes(mat)
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    tex = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (85.0, 24.0, 8.0)
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.wave_type = "BANDS"
    wave.bands_direction = "X"
    wave.inputs["Scale"].default_value = 9.5
    wave.inputs["Distortion"].default_value = 0.25
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.20
    ramp.color_ramp.elements[0].color = (0.012, 0.013, 0.016, 1.0)
    ramp.color_ramp.elements[1].position = 0.85
    ramp.color_ramp.elements[1].color = (0.045, 0.048, 0.055, 1.0)
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.10
    bsdf.inputs["Metallic"].default_value = 0.14
    bsdf.inputs["Roughness"].default_value = 0.35
    nt.links.new(tex.outputs["Object"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], wave.inputs["Vector"])
    nt.links.new(wave.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(wave.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _make_cfrp_split_core_mat():
    return _make_matte_machine_mat("Natural_CFRP_ExposedCore", (0.13, 0.135, 0.148), metallic=0.06, roughness=0.72)


def _make_grip_scuff_mat(pitch_mm=None, height_mm=None):
    if pitch_mm is None:
        return _make_matte_machine_mat("Natural_JawScuffBand", (0.36, 0.38, 0.41), metallic=0.58, roughness=0.62)
    mat = _make_matte_machine_mat("JawImprint", (0.12, 0.13, 0.15), metallic=0.38, roughness=0.76)
    nt = mat.node_tree
    tex = nt.nodes.new("ShaderNodeTexCoord")
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.bands_direction = "Z"
    wave.inputs["Scale"].default_value = math.tau * height_mm / (20 * pitch_mm)
    wave.inputs["Distortion"].default_value = 1.4
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (0.044, 0.050, 0.06, 1)
    ramp.color_ramp.elements[1].color = (0.22, 0.24, 0.26, 1)
    nt.links.new(tex.outputs["Generated"], wave.inputs["Vector"])
    nt.links.new(wave.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], nt.nodes.get("Principled BSDF").inputs["Base Color"])
    return mat


def _make_ink_mat(rgb=(0.93, 0.94, 0.96)):
    return _make_matte_machine_mat("GaugeInk_Matte", rgb, metallic=0.02, roughness=0.82)


def _configure_render_settings(scene, spec: SampleSpec) -> None:
    sc = spec.production.studio
    tl = spec.production.timeline
    w, h = sc.resolution
    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = 100
    scene.render.fps = tl.fps
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.compression = 15
    scene.render.use_motion_blur = sc.motion_blur_shutter > 0.0
    if scene.render.use_motion_blur:
        scene.render.motion_blur_shutter = sc.motion_blur_shutter

    if sc.render_style == "blender_workbench":
        scene.render.engine = "BLENDER_WORKBENCH"
    else:
        scene.render.engine = "BLENDER_EEVEE"
        eevee = scene.eevee
        if hasattr(eevee, "taa_render_samples"):
            eevee.taa_render_samples = sc.eevee_samples
        if hasattr(eevee, "use_shadows"):
            eevee.use_shadows = True
        if hasattr(eevee, "use_raytracing"):
            eevee.use_raytracing = False

    vs = scene.view_settings
    try:
        vs.view_transform = "AgX"
        vs.look = "AgX - Medium High Contrast"
    except Exception:
        vs.view_transform = "Standard"
    vs.exposure = -0.15
    vs.gamma = 1.0


def _setup_world_and_lights(scene, col, lighting_preset: str) -> None:
    import bpy
    from mathutils import Vector

    world = bpy.data.worlds.new("StudioWorld")
    scene.world = world
    nt = _ensure_nodes(world)
    bg = nt.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.20, 0.22, 0.24, 1.0)
        bg.inputs["Strength"].default_value = 0.55

    if lighting_preset == "三点光学实验室柔光":
        specs = (
            ("ValKey", (-1.55, -2.25, 1.35), 185.0, 1.85),
            ("ValFill", (1.85, -1.95, 0.45), 95.0, 2.00),
            ("ValRim", (-0.30, 0.90, 1.70), 80.0, 1.30),
        )
    elif lighting_preset == "侧逆轮廓柔光":
        specs = (
            ("TrainSideKey", (1.90, -1.80, 1.25), 195.0, 1.70),
            ("TrainRim", (-1.30, 0.85, 1.55), 115.0, 1.50),
        )
    else:
        specs = (
            ("TrainFrontKey", (1.65, -2.15, 1.45), 175.0, 1.95),
            ("TrainLeftFill", (-1.80, -1.85, 0.55), 95.0, 2.15),
            ("TrainTop", (0.25, -0.75, 2.10), 65.0, 1.45),
        )

    target = Vector((0.0, 0.0, 0.08))
    for name, loc, energy, sz in specs:
        ldata = bpy.data.lights.new(name, type="AREA")
        ldata.energy = energy
        ldata.shape = "RECTANGLE"
        ldata.size = sz
        ldata.size_y = sz * 1.2
        lobj = bpy.data.objects.new(name, ldata)
        lobj.location = Vector(loc)
        lobj.rotation_euler = (target - lobj.location).to_track_quat("-Z", "Y").to_euler()
        _link_obj(lobj, col)


def build_isolated_studio(scene, spec: SampleSpec) -> StudioRig:
    import bpy
    from mathutils import Vector

    _configure_render_settings(scene, spec)
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    sc = spec.production.studio

    col = bpy.data.collections.new(f"Studio_{spec.pool}_{spec.sample_id}")
    scene.collection.children.link(col)
    _setup_world_and_lights(scene, col, sc.lighting_preset)

    half_l = ms.free_length_mm * 0.5 * MM_TO_BU
    spec_w = ms.width_mm * MM_TO_BU
    spec_t = (ms.thickness_mm or ms.width_mm) * MM_TO_BU
    embed = ac.embed_length_mm * MM_TO_BU

    materials = {
        "steel": _make_brushed_steel_mat(),
        "steel_core": _make_steel_fracture_core_mat(),
        "cfrp": _make_cfrp_natural_mat(),
        "cfrp_core": _make_cfrp_split_core_mat(),
        "scuff": (_make_grip_scuff_mat(ac.serration_pitch_mm, ac.embed_length_mm - 3.0)
                  if ac.slip_mode != "natural" else _make_grip_scuff_mat()),
        "ink_light": _make_ink_mat((0.92, 0.94, 0.96)),
        "ink_dark": _make_ink_mat((0.12, 0.13, 0.15)),
    }

    if ac.slip_mode == "specimen_recoil":
        materials["polymer"] = _make_matte_machine_mat(
            "TealPolymer", (0.023, 0.116, 0.147), metallic=0.0, roughness=0.48
        )
    passive_colliders: list[Any] = []

    if spec.pool == "train":
        frame_mat = _make_matte_machine_mat("Train_SlateFrame", (0.14, 0.16, 0.19), metallic=0.28, roughness=0.56)
        grip_mat = _make_matte_machine_mat("Train_BoltedGrip", (0.20, 0.22, 0.25), metallic=0.42, roughness=0.46)
        bolt_mat = _make_matte_machine_mat("Train_BoltDark", (0.05, 0.055, 0.062), metallic=0.55, roughness=0.40)
        bg_rgb = (0.75, 0.78, 0.82) if sc.background_type == "冷灰工业墙" else (0.68, 0.70, 0.73)
        bg_mat = _make_matte_machine_mat("Train_BackdropMat", bg_rgb, metallic=0.0, roughness=0.92)

        if sc.machine_asset_id == "train_wide_slate_dual_col":
            for sx, side in ((-1, "L"), (1, "R")):
                add_box(f"Train_Col_{side}", (0.09, 0.11, 3.8), loc=(sx * 0.72, 0.10, 0.18), mat=frame_mat, bevel=0.008, col=col)
            add_box("Train_TopBeam", (1.68, 0.26, 0.16), loc=(0.0, 0.10, 1.72), mat=frame_mat, bevel=0.01, col=col)
        elif sc.machine_asset_id == "train_single_col_cantilever":
            add_box("Train_SingleCantileverCol", (0.18, 0.22, 3.8), loc=(-0.54, 0.16, 0.18), mat=frame_mat, bevel=0.01, col=col)
            add_box("Train_CantileverTopArm", (0.86, 0.26, 0.16), loc=(-0.22, 0.08, 1.70), mat=frame_mat, bevel=0.01, col=col)
            add_box("Train_CantileverBaseArm", (0.86, 0.26, 0.14), loc=(-0.22, 0.08, -half_l - embed - 0.24), mat=frame_mat, bevel=0.008, col=col)
        else:
            raise ValueError(f"Unsupported train machine_asset_id: {sc.machine_asset_id!r}")

        tray = add_box("Train_BasePlaten", (5.60, 3.20, 0.40), loc=(0.0, -0.20, -half_l - embed - 0.46), mat=frame_mat, bevel=0.008, col=col)
        passive_colliders.append(tray)

        def make_train_grip(name: str, lip_z: float, sign: int):
            root = bpy.data.objects.new(f"{name}_Root", None)
            root.location = Vector((0.0, 0.0, lip_z))
            _link_obj(root, col)
            jaw_h = embed + 0.02
            if sc.grip_asset_id == "train_flat_bolted_plate":
                for sy, sname in ((-1, "F"), (1, "B")):
                    plate = add_box(
                        f"{name}_Plate_{sname}",
                        (max(spec_w * 2.5, 0.32), 0.052, jaw_h),
                        loc=(0.0, sy * (spec_t * 0.5 + 0.0265), sign * (jaw_h * 0.5)),
                        mat=grip_mat,
                        bevel=0.003,
                        col=col,
                    )
                    plate.parent = root
                    if sign < 0:
                        passive_colliders.append(plate)
                for bx in (-0.11, 0.11):
                    for bz_f in (0.30, 0.72):
                        b = add_cyl(
                            f"{name}_Bolt_{bx:.2f}_{bz_f:.2f}",
                            0.018,
                            0.032,
                            loc=(bx, -(spec_t * 0.5 + 0.056), sign * (jaw_h * bz_f)),
                            rot=(math.radians(90.0), 0.0, 0.0),
                            segs=6,
                            mat=bolt_mat,
                            bevel=0.001,
                            col=col,
                        )
                        b.parent = root
                blk = add_box(f"{name}_Mount", (0.28, 0.20, 0.09), loc=(0.0, 0.0, sign * (jaw_h + 0.045)), mat=frame_mat, bevel=0.005, col=col)
                blk.parent = root
                if sign < 0:
                    passive_colliders.append(blk)
            elif sc.grip_asset_id == "train_clevis_pin_grip":
                for sy, sname in ((-1, "F"), (1, "B")):
                    jaw = add_box(
                        f"{name}_ClevisJaw_{sname}",
                        (max(spec_w * 2.1, 0.22), 0.040, jaw_h),
                        loc=(0.0, sy * (spec_t * 0.5 + 0.021), sign * (jaw_h * 0.5)),
                        mat=grip_mat,
                        bevel=0.002,
                        col=col,
                    )
                    jaw.parent = root
                    if sign < 0:
                        passive_colliders.append(jaw)
                for sx, sname in ((-1, "L"), (1, "R")):
                    ear = add_box(
                        f"{name}_ClevisFork_{sname}",
                        (0.045, 0.16, 0.15),
                        loc=(sx * 0.135, 0.0, sign * (jaw_h + 0.06)),
                        mat=frame_mat,
                        bevel=0.004,
                        col=col,
                    )
                    ear.parent = root
                pin = add_cyl(
                    f"{name}_ClevisPin",
                    0.028,
                    0.36,
                    loc=(0.0, 0.0, sign * (jaw_h + 0.075)),
                    rot=(0.0, math.radians(90.0), 0.0),
                    segs=20,
                    mat=bolt_mat,
                    bevel=0.002,
                    col=col,
                )
                pin.parent = root
                if sign < 0:
                    passive_colliders.append(pin)
            else:
                raise ValueError(f"Unsupported train grip_asset_id: {sc.grip_asset_id!r}")
            return root

        lower_grip = make_train_grip("Train_LowerGrip", -half_l, -1)
        upper_grip = make_train_grip("Train_UpperGrip", half_l, +1)
        upper_rod = add_cyl("Train_UpperRod", 0.040, 1.35, loc=(0.0, 0.0, half_l + embed + 0.72), mat=grip_mat, col=col)
        add_cyl("Train_LowerPost", 0.055, 0.30, loc=(0.0, 0.0, -half_l - embed - 0.15), mat=grip_mat, col=col)
        add_box("Train_Backdrop", (6.2, 0.05, 5.0), loc=(0.0, 1.25, 0.20), mat=bg_mat, bevel=0.0, col=col)
    else:
        frame_mat = _make_matte_machine_mat("Val_CharcoalFrame", (0.095, 0.102, 0.115), metallic=0.22, roughness=0.62)
        wedge_mat = _make_matte_machine_mat("Val_HydraulicBody", (0.15, 0.16, 0.18), metallic=0.35, roughness=0.50)
        die_mat = _make_matte_machine_mat("Val_SerratedDie", (0.25, 0.27, 0.30), metallic=0.50, roughness=0.44)
        bg_mat = _make_matte_machine_mat("Val_WarmOpticalWall", (0.71, 0.69, 0.65), metallic=0.0, roughness=0.93)

        for sx, side in ((-1, "L"), (1, "R")):
            add_cyl(f"Val_Rod_{side}", 0.042, 3.6, loc=(sx * 0.50, 0.08, 0.18), mat=die_mat, col=col)
        add_box("Val_Crosshead", (1.26, 0.28, 0.15), loc=(0.0, 0.08, 1.56), mat=frame_mat, bevel=0.012, col=col)

        bench_mat = _make_matte_machine_mat("Val_OpticalBenchTop", (0.34, 0.35, 0.37), metallic=0.18, roughness=0.68)
        tray_top_z = -half_l - embed - 0.11
        tray_w, tray_d, tray_thick = 9.20, 4.60, 0.90
        tray_floor = add_box("Val_CatchTrayFloor", (tray_w, tray_d, tray_thick), loc=(0.0, -0.35, tray_top_z - 0.5 * tray_thick), mat=bench_mat, bevel=0.004, col=col)
        passive_colliders.append(tray_floor)
        for sx, sname in ((-1, "L"), (1, "R")):
            lip = add_box(f"Val_TrayLipX_{sname}", (0.24, tray_d, 0.80), loc=(sx * (0.5 * tray_w - 0.12), -0.35, tray_top_z + 0.35), mat=wedge_mat, bevel=0.0, col=col)
            lip.hide_render = True
            passive_colliders.append(lip)
        for sy, sname in ((-1, "F"), (1, "B")):
            lip_h = 0.65 if sy < 0 else 0.85
            lip = add_box(f"Val_TrayLipY_{sname}", (tray_w, 0.24, lip_h), loc=(0.0, -0.35 + sy * (0.5 * tray_d - 0.12), tray_top_z + 0.5 * lip_h), mat=wedge_mat, bevel=0.0, col=col)
            lip.hide_render = True
            passive_colliders.append(lip)

        def make_hydraulic_grip(name: str, lip_z: float, sign: int):
            root = bpy.data.objects.new(f"{name}_Root", None)
            root.location = Vector((0.0, 0.0, lip_z))
            _link_obj(root, col)
            jaw_h = embed + 0.018
            for sy, sname in ((-1, "F"), (1, "B")):
                die = add_box(
                    f"{name}_WedgeDie_{sname}",
                    (max(spec_w * 2.1, 0.23), 0.045, jaw_h),
                    loc=(0.0, sy * (spec_t * 0.5 + 0.023), sign * (jaw_h * 0.5)),
                    mat=die_mat,
                    bevel=0.002,
                    col=col,
                )
                die.parent = root
                if sign < 0:
                    passive_colliders.append(die)
            if ac.slip_mode != "natural":
                # Recessed fasteners on the visible face of the insert.
                for side in (-1, 1):
                    for z_frac in (0.24, 0.76):
                        x = side * max(spec_w * 0.74, 0.08)
                        for part, radius, depth, mat, sides in (
                            ("Rim", 0.019, 0.002, frame_mat, 24), ("Socket", 0.010, 0.003, wedge_mat, 6)
                        ):
                            screw = add_cyl(
                                f"{name}_{part}_{side}_{z_frac}", radius, depth,
                                loc=(x, -(spec_t * 0.5 + 0.0455), sign * jaw_h * z_frac),
                                rot=(math.pi / 2, 0, 0), segs=sides, mat=mat, bevel=0.0003, col=col,
                            )
                            screw.parent = root
            # A solid cylindrical sleeve would intersect the intact embedded
            # bar. Keep its outer end fixed and seat it behind the open dies.
            housing_end = jaw_h * 1.08 + 0.0795
            housing_start = jaw_h if ac.slip_mode != "natural" else jaw_h * 0.08 + 0.0045
            housing = add_cyl(
                f"{name}_HydHousing",
                0.155,
                housing_end - housing_start,
                loc=(0.0, 0.0, sign * (housing_start + housing_end) * 0.5),
                segs=24,
                mat=wedge_mat,
                bevel=0.006,
                col=col,
            )
            housing.parent = root
            if sign < 0:
                passive_colliders.append(housing)
            collar = add_cyl(
                f"{name}_Collar",
                0.090,
                0.06,
                loc=(0.0, 0.0, sign * (jaw_h + 0.11)),
                segs=24,
                mat=frame_mat,
                bevel=0.004,
                col=col,
            )
            collar.parent = root
            return root

        lower_grip = make_hydraulic_grip("Val_LowerGrip", -half_l, -1)
        upper_grip = make_hydraulic_grip("Val_UpperGrip", half_l, +1)
        upper_rod = add_cyl("Val_ActuatorRod", 0.044, 1.25, loc=(0.0, 0.0, half_l + embed + 0.68), mat=die_mat, col=col)
        add_cyl("Val_LowerPedestal", 0.060, 0.16, loc=(0.0, 0.0, -half_l - embed - 0.09), mat=die_mat, col=col)
        add_box("Val_Backdrop", (6.0, 0.05, 5.0), loc=(0.0, 1.15, 0.18), mat=bg_mat, bevel=0.0, col=col)

    proj, lens_mm = sc.projection_and_lens
    cdata = bpy.data.cameras.new(f"Cam_{spec.sample_id}")
    if proj == "正交":
        cdata.type = "ORTHO"
        cdata.ortho_scale = 3.2 if sc.framing == "完整机架" else 1.85
        dist = 3.6
    else:
        cdata.type = "PERSP"
        cdata.lens = float(lens_mm or 65.0)
        cdata.sensor_width = 36.0
        span_bu = 3.25 if sc.framing == "完整机架" else (1.05 if sc.framing == "紧景试样" else 1.88)
        dist = span_bu * (cdata.lens / 26.0)

    az = math.radians(sc.azimuth_deg)
    el = math.radians(sc.elevation_deg)
    cam_target = Vector((sc.offset_xy[0], 0.0, 0.08 + sc.offset_xy[1]))
    direction = Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))
    cam_pos = cam_target + direction * dist

    cobj = bpy.data.objects.new(f"Cam_{spec.sample_id}", cdata)
    cobj.location = cam_pos
    cobj.rotation_euler = (cam_target - cam_pos).to_track_quat("-Z", "Y").to_euler()
    if abs(sc.roll_deg) > 1e-6:
        cobj.rotation_euler.rotate_axis("Z", math.radians(sc.roll_deg))
    _link_obj(cobj, col)
    scene.camera = cobj

    return StudioRig(
        collection=col,
        lower_grip=lower_grip,
        upper_grip=upper_grip,
        upper_rod=upper_rod,
        camera=cobj,
        passive_colliders=passive_colliders,
        materials=materials,
        cam_target=cam_target,
        cam_pos=cam_pos,
    )
