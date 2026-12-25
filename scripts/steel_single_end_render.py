"""Blender player for exported steel edge and end-face histories. No solver imports."""

import argparse
import json
import shutil
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.render.mesh_ops import build_bar_mesh_obj, apply_coords_mm
from pipeline.render.runner import _encode_png_sequence_to_mp4
from pipeline.spec.definitions import SampleSpec
from pipeline.studio.builder import MM_TO_BU, build_isolated_studio, clear_blender_scene
from pipeline.timeline.scheduler import sha256_file


def finish(rig):
    import bpy

    objects = bpy.data.objects
    wall = objects["Val_Backdrop"].active_material
    wall.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.085, 0.105, 0.13, 1)
    # Resolve longitudinal rolling grain at the actual width of the coupon.
    nt = rig.materials["steel"].node_tree
    by_type = {node.type: node for node in nt.nodes}
    by_type["MAPPING"].inputs["Scale"].default_value = (32, 12, 1.65)
    by_type["TEX_NOISE"].inputs["Scale"].default_value = 10
    by_type["TEX_NOISE"].inputs["Detail"].default_value = 3
    grain = by_type["VALTORGB"].color_ramp.elements
    grain[0].color, grain[1].color = (0.19, 0.21, 0.24, 1), (0.52, 0.55, 0.58, 1)
    by_type["BSDF_PRINCIPLED"].inputs["Roughness"].default_value = 0.30
    scuff = {node.type: node for node in rig.materials["scuff"].node_tree.nodes}
    scuff["TEX_WAVE"].inputs["Distortion"].default_value = 4.0
    scuff["VALTORGB"].color_ramp.elements[0].color = (0.04, 0.05, 0.06, 1)
    scuff["VALTORGB"].color_ramp.elements[1].color = (0.18, 0.19, 0.21, 1)
    rig.materials["ink_dark"].node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (
        0.009,
        0.012,
        0.014,
        1,
    )


def specimen(rig, w, h, levels):
    # The gauge marks and the narrow witness line below the upper die are surface faces.
    bands = [(-27.5, 0.4), (27.5, 0.4), (53.6, 0.24)]
    rings = np.unique(np.r_[-71.0, levels, [m + s * r for m, r in bands for s in (-1, 1)]])
    obj, rest = build_bar_mesh_obj(
        "Steel", (-w / 2, w / 2), (-h / 2, h / 2), rings, 4, 2, rig.materials["steel"], col=rig.collection
    )
    obj.data.materials.append(rig.materials["ink_dark"])
    obj.data.materials.append(rig.materials["scuff"])
    for face in obj.data.polygons:
        z = face.center.z / MM_TO_BU
        if any(abs(z - m) < r for m, r in bands):
            face.material_index = 1
        elif 55 < z < levels[-1] - 0.001:
            face.material_index = 2
    return obj, rest


def deform(rest, levels, w, edges, face):
    xyz = rest.copy()
    frac = rest[:, 0] / w + 0.5
    for j, k in enumerate([0, 2]):
        a, b = [np.interp(rest[:, 2], levels, edges[:, side, j]) for side in range(2)]
        xyz[:, k] += a * (1 - frac) + b * frac
        xyz[-15:, k] = rest[-15:, k] + face[:, j]
    rings = xyz.reshape(-1, 15, 3)
    if (
        np.min(np.diff(rings[:, :, 2], axis=0)) <= 0
        or np.min(np.diff(xyz[:, 0].reshape(-1, 5), axis=1)) <= 0
    ):
        raise ValueError("Fold in deformed steel")
    return xyz


def measure(bar, state, i):
    import bpy

    dg = bpy.context.evaluated_depsgraph_get()

    def points(obj):
        obj = obj.evaluated_get(dg)
        buf = np.empty(3 * len(obj.data.vertices), dtype="f")
        obj.data.vertices.foreach_get("co", buf)
        return (
            buf.reshape(-1, 3) @ np.asarray(obj.matrix_world.to_3x3()).T
            + np.asarray(obj.matrix_world.translation)
        ) / MM_TO_BU

    v = points(bar)

    def part(side, name):
        return points(bpy.data.objects[f"Val_{side}Grip_{name}"])

    z = v[:, 2]
    lip = min(part("Upper", "WedgeDie_" + s)[:, 2].min() for s in "FB")
    lower = max(part("Lower", "WedgeDie_" + s)[:, 2].max() for s in "FB")
    normal = min(
        min(
            v[:, 1].min() - part(side, "WedgeDie_F")[:, 1].max(),
            part(side, "WedgeDie_B")[:, 1].min() - v[:, 1].max(),
        )
        for side in ("Upper", "Lower")
    )
    if (
        normal <= 0
        or part("Upper", "HydHousing")[:, 2].min() <= z.max()
        or part("Lower", "HydHousing")[:, 2].max() >= z.min()
    ):
        raise ValueError("Die or housing penetration")
    gauges = [z[r * 15 : (r + 1) * 15].mean() for r in (8, 22)]
    result = [lip, lower, z.max(), z.min(), v[-8, 0], *gauges]
    expected = [
        55 + state["jaw"][i],
        -55,
        lip - state["gap"][i],
        -71,
        state["face"][i, 7, 0],
        *state["gauges"][i],
    ]
    if not np.allclose(result, expected, rtol=0, atol=0.0001):
        raise ValueError((i, result, expected))
    return result + [normal]


def flat_finish(rig, length):
    """Fixed surface texture on the die and witness band for the microscope view."""
    import bpy

    die = bpy.data.objects["Val_UpperGrip_WedgeDie_F"].active_material.node_tree
    tex = die.nodes.new("ShaderNodeTexCoord")
    noise = die.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 275
    noise.inputs["Detail"].default_value = 4
    ramp = die.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (0.026, 0.031, 0.036, 1)
    ramp.color_ramp.elements[1].color = (0.099, 0.115, 0.135, 1)
    die.links.new(tex.outputs["Generated"], noise.inputs["Vector"])
    die.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    die.links.new(ramp.outputs["Color"], die.nodes.get("Principled BSDF").inputs["Base Color"])
    steel = {n.type: n for n in rig.materials["steel"].node_tree.nodes}
    steel["MAPPING"].inputs["Scale"].default_value = (146, 12, 8)
    steel["BUMP"].inputs["Strength"].default_value = 0.015
    scuff = {n.type: n for n in rig.materials["scuff"].node_tree.nodes}
    scuff["TEX_WAVE"].inputs["Scale"].default_value = 6.283185 * length / (20 * 0.72)
    scuff["TEX_WAVE"].inputs["Distortion"].default_value = 0.68
    ramp = scuff["VALTORGB"].color_ramp
    ramp.elements[0].position = 0.06
    ramp.elements[1].position = 0.20
    ramp.elements[0].color = (0.095, 0.103, 0.119, 1)
    ramp.elements[1].color = (0.22, 0.235, 0.25, 1)
    nt = rig.materials["scuff"].node_tree
    rough = nt.nodes.new("ShaderNodeTexNoise")
    rough.inputs["Scale"].default_value = 260
    tint = nt.nodes.new("ShaderNodeMixRGB")
    tint.blend_type = "MULTIPLY"
    tint.inputs[0].default_value = 0.65
    nt.links.new(scuff["TEX_COORD"].outputs["Generated"], rough.inputs["Vector"])
    nt.links.new(rough.outputs["Fac"], tint.inputs[2])
    nt.links.new(scuff["VALTORGB"].outputs["Color"], tint.inputs[1])
    nt.links.new(tint.outputs[0], scuff["BSDF_PRINCIPLED"].inputs["Base Color"])


def render(out, check, macro, locked=False):
    import bpy

    spec = SampleSpec.from_json(out / "studio.json")
    ms = spec.experiment.material_specimen
    scene = clear_blender_scene()
    rig = build_isolated_studio(scene, spec)
    cam = rig.camera
    cam.location = rig.cam_target + (cam.location - rig.cam_target) * 0.765
    if macro and spec.sample_id in ("flat_a", "flat_b"):
        from mathutils import Vector

        target = Vector((0.048, -0.02, 0.555))
        cam.location = target + Vector((-0.18, -2.80, -0.016))
        cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
        cam.data.lens = 880.0
    elif macro:
        cam.location.z += 0.54
        cam.data.lens *= 7.5
        scene.render.resolution_x, scene.render.resolution_y = 512, 384
    finish(rig)
    motion = "locked.npz" if locked else "motion.npz"
    state = dict(np.load(out / motion))
    levels = state["levels"]
    if spec.sample_id in ("flat_a", "flat_b"):
        flat_finish(rig, levels[-1] + 71)
        scene.view_settings.exposure -= 0.40
    obj, rest = specimen(rig, ms.width_mm, ms.thickness_mm, levels)
    rod = rig.upper_rod.location.z
    views = "locked" if locked else ("detail" if macro else "full")
    frames = out / (views + ("_check" if check else "_frames"))
    frames.mkdir(exist_ok=True)
    records = []
    for i, step in enumerate(state["step"]):
        dz = state["jaw"][i] * MM_TO_BU
        rig.upper_grip.location.z = 55 * MM_TO_BU + dz
        rig.upper_rod.location.z = rod + dz
        xyz = deform(rest, levels, ms.width_mm, state["edges"][i], state["face"][i])
        apply_coords_mm(obj, xyz)
        bpy.context.view_layer.update()
        records.append(measure(obj, state, i))
        if check and i not in (0, 60, 61, len(state["step"]) - 1):
            continue
        png = frames / f"frame_{i:04d}.png"
        if not check and i and step == state["step"][i - 1]:
            shutil.copyfile(frames / f"frame_{i - 1:04d}.png", png)
        else:
            scene.render.filepath = str(png)
            bpy.ops.render.render(write_still=True)
    if not check:
        video = out / (spec.sample_id + ("_detail" if macro else "") + ".mp4")
        _encode_png_sequence_to_mp4(frames, video, 30, 15)
        np.save(out / (views + ".npy"), np.array(records))
        names = [video.name, "motion.npz", "studio.json", "curve.csv", views + ".npy"]
        (out / (views + ".json")).write_text(json.dumps({f: sha256_file(out / f) for f in names}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--macro", action="store_true")
    parser.add_argument("--locked", action="store_true")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])
    render(args.out, args.check or args.locked, args.macro or args.locked, args.locked)
