"""Blender 5.2 player for the complete A/B/C takes. No dynamics in the renderer."""

import argparse
import json
import shutil
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steel_single_end_render as view


def setup(rig, scene, key, close, ms, length):
    import bpy
    from mathutils import Vector

    view.finish(rig)
    view.flat_finish(rig, length)
    scene.view_settings.exposure -= 0.33
    cam = rig.camera
    cam.location = rig.cam_target + (cam.location - rig.cam_target) * 0.842
    if close:
        # Keep the whole lateral path inside the fixed field of view.
        target = Vector(
            (0.008 if key == "C" else 0.042, -ms.thickness_mm * 0.005, 0.562 if key == "C" else 0.557)
        )
        cam.location = target + Vector((-0.20, -2.8, -0.012))
        cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
        cam.data.lens = 728.0 if key == "C" else 860.0
    # Retain the original wedge dimensions. Darken the recessed hex sockets
    # and keep the front plate in relief under a narrow grazing reflection.
    socket = rig.materials["ink_dark"].copy()
    shader = socket.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (0.008, 0.009, 0.011, 1)
    shader.inputs["Roughness"].default_value = 0.82
    for ob in scene.objects:
        if "_Socket_" in ob.name:
            ob.active_material = socket
        if "_Rim_" in ob.name:
            ob.active_material = rig.materials["steel"]
        if any(token in ob.name for token in ("_HydHousing", "Val_Rod_", "_Collar", "_Rim_")):
            for poly in ob.data.polygons:
                poly.use_smooth = abs(poly.normal.z) < 0.1
            for edge in ob.data.edges:
                a, b = (ob.data.vertices[i].co for i in edge.vertices)
                edge.use_edge_sharp = abs(a.z - b.z) < 1.0e-6
    from pipeline.studio.builder import add_cyl

    for side in ("L", "R"):
        rod = bpy.data.objects["Val_Rod_" + side]
        rod.active_material = rig.materials["steel"].copy()
        rod_tree = rod.active_material.node_tree
        rod_tree.nodes.get("Principled BSDF").inputs["Roughness"].default_value = 0.28
        for radius, height, offset, mat in (
            (0.068, 0.022, 0.011, socket),
            (0.059, 0.045, 0.044, rod.active_material),
        ):
            add_cyl(
                f"Foot_{side}_{height}",
                radius,
                height,
                loc=(rod.location.x, rod.location.y, -0.82 + offset),
                mat=mat,
                col=rig.collection,
                segs=64,
            )
    steel = rig.materials["steel"].node_tree
    detail = {n.type: n for n in steel.nodes}
    detail["MAPPING"].inputs["Scale"].default_value = (198, 15, 12)
    detail["TEX_NOISE"].inputs["Detail"].default_value = 5.0
    detail["VALTORGB"].color_ramp.elements[0].color = (0.26, 0.28, 0.30, 1.0)
    detail["VALTORGB"].color_ramp.elements[1].color = (0.56, 0.59, 0.63, 1.0)
    detail["BSDF_PRINCIPLED"].inputs["Roughness"].default_value = 0.38
    wall = bpy.data.objects["Val_Backdrop"].active_material.node_tree
    wall.nodes.get("Principled BSDF").inputs["Base Color"].default_value = (0.047, 0.062, 0.083, 1)
    bpy.data.lights["ValKey"].color = (1.0, 0.959, 0.887)
    bpy.data.lights["ValFill"].color = (0.76, 0.86, 1.0)
    bpy.data.lights["ValRim"].energy = 115
    strip = bpy.data.objects["ValFill"]
    strip.location = Vector((0.93, -2.36, 0.70))
    strip.rotation_euler = (-strip.location).to_track_quat("-Z", "Y").to_euler()
    strip.data.size = 0.56
    strip.data.size_y = 2.2
    strip.data.energy = 48
    return {
        "lens_mm": float(cam.data.lens),
        "location_bu": list(cam.location),
        "rotation_rad": list(cam.rotation_euler),
    }


def check_surface(obj):
    """The mesh has unused interior grid points. Check the actual surface graph."""
    import bmesh

    mesh = bmesh.new()
    try:
        mesh.from_mesh(obj.data)
        if not mesh.faces or any(not edge.is_manifold for edge in mesh.edges):
            raise ValueError("Open or nonmanifold steel surface")
        unseen = set(mesh.faces)
        stack = [unseen.pop()]
        while stack:
            for edge in stack.pop().edges:
                for face in edge.link_faces:
                    if face in unseen:
                        unseen.remove(face)
                        stack.append(face)
        if unseen or obj.modifiers:
            raise ValueError("Expected one fixed-topology steel surface")
        return len(mesh.faces)
    finally:
        mesh.free()


def check_supports(record):
    """Axial contact/overlap of evaluated, aligned parts in this fixed studio."""
    import bpy

    dg = bpy.context.evaluated_depsgraph_get()

    def extent(name):
        ob = bpy.data.objects["Val_" + name].evaluated_get(dg)
        vertices = np.empty(3 * len(ob.data.vertices), dtype="f")
        ob.data.vertices.foreach_get("co", vertices)
        world = vertices.reshape(-1, 3) @ np.asarray(ob.matrix_world.to_3x3()).T + np.asarray(
            ob.matrix_world.translation
        )
        return np.array([world.min(axis=0), world.max(axis=0)]) / view.MM_TO_BU

    top = extent("UpperGrip_HydHousing")
    bottom = extent("LowerGrip_HydHousing")
    rod = extent("ActuatorRod")
    support = extent("LowerPedestal")
    meets = [(rod, top), (rod, extent("Crosshead")), (bottom, support), (support, extent("CatchTrayFloor"))]
    for side, body in (("Upper", top), ("Lower", bottom)):
        for end in ("F", "B"):
            meets.append((body, extent(side + "Grip_WedgeDie_" + end)))
    for a, b in meets:
        overlap = np.minimum(a[1], b[1]) - np.maximum(a[0], b[0])
        if min(overlap[:2]) <= 0 or overlap[2] < -0.0001:
            raise ValueError("Detached mounting component")
    return min(top[0, 2] - record[2], record[3] - bottom[1, 2])


def render(work, key, close, check, locked=False, geometry=False):
    import bpy

    job = work / key
    spec = view.SampleSpec.from_json(job / "studio.json")
    ms = spec.experiment.material_specimen
    scene = view.clear_blender_scene()
    rig = view.build_isolated_studio(scene, spec)
    with np.load(job / "motion.npz") as data:
        state = dict(data)
    levels = state["levels"]
    params = setup(rig, scene, key, close, ms, levels[-1] + 71.0)
    obj, rest = view.specimen(rig, ms.width_mm, ms.thickness_mm, levels)
    rod = rig.upper_rod.location.z
    name = "detail" if close else "clean"
    if locked:
        if not close or not check:
            raise ValueError("No-slip reference is only for the macro checks")
        # Same steel deformation and force, with the jaw following the end.
        # This is an optical control, not a second run under the same drive.
        name = "locked"
        if key == "C":
            # Preserve the initial eccentric shape and cross-section angles.
            # Each ring still translates with the longitudinal centre motion.
            # Otherwise a rotating end changes the height of its highest corner.
            tip = state["face"][:, 7, 1].copy()
            for field in (state["face"], state["edges"]):
                center = field[..., 1].mean(axis=-1, keepdims=True)
                field[...] = field[0].copy()
                field[..., 1] += center - center[0]
            state["face"][..., 1] = state["face"][0, :, 1].copy() + (tip - tip[0])[:, None]
            state["edges"][:, -1] = state["face"][:, [5, 9]]
            state["jaw"] = state["jaw"][0] + tip - tip[0]
        else:
            state["jaw"] = state["bar"]
        state["gap"] = np.full_like(state["jaw"], state["gap"][0])
    frames = job / (name + ("_check" if check else "_frames"))
    if geometry:
        faces = check_surface(obj)
        end_clearances = []
    else:
        frames.mkdir(exist_ok=True)
    records = []
    if len(state["step"]) != round(spec.production.timeline.duration_s * spec.production.timeline.fps):
        raise ValueError("Timeline mismatch")
    for i, step in enumerate(state["step"]):
        dz = state["jaw"][i] * view.MM_TO_BU
        rig.upper_grip.location.z = 55 * view.MM_TO_BU + dz
        rig.upper_rod.location.z = rod + dz
        xyz = view.deform(rest, levels, ms.width_mm, state["edges"][i], state["face"][i])
        view.apply_coords_mm(obj, xyz)
        bpy.context.view_layer.update()
        records.append(view.measure(obj, state, i))
        if geometry:
            end_clearances.append(check_supports(records[-1]))
            continue
        if check and i not in (0, 239, 240, 245, 359):
            continue
        png = frames / f"frame_{i:04d}.png"
        if not check and i and step == state["step"][i - 1]:
            shutil.copyfile(frames / f"frame_{i - 1:04d}.png", png)
        else:
            scene.render.filepath = str(png)
            bpy.ops.render.render(write_still=True)
    if geometry:
        data = np.asarray(records)
        np.testing.assert_allclose(data[:, 1] - data[:, 3], 16.0, atol=0.0001, rtol=0)
        np.save(job / "geometry.npy", data)
        report = {
            "frames": len(records),
            "connected_surface_faces": faces,
            "min_die_normal_clearance_mm": float(data[:, -1].min()),
            "min_housing_end_clearance_mm": float(min(end_clearances)),
            "lower_overlap_mm": float(np.mean(data[:, 1] - data[:, 3])),
            "inputs": {n: view.sha256_file(job / n) for n in ("geometry.npy", "studio.json", "motion.npz")},
        }
        (job / "geometry.json").write_text(json.dumps(report, indent=2) + "\n")
        return
    if locked:
        names = ["motion.npz", "studio.json"] + [
            f"locked_check/frame_{i:04d}.png" for i in (0, 239, 240, 245, 359)
        ]
        inputs = {n: view.sha256_file(job / n) for n in names}
        (job / "locked.json").write_text(json.dumps({"camera": params, "inputs": inputs}, indent=2) + "\n")
    if not check:
        video = work.parent / "release" / name / (key + ".mp4")
        view._encode_png_sequence_to_mp4(frames, video, spec.production.timeline.fps, 15)
        np.save(job / (name + ".npy"), np.array(records))
        source = {
            n: view.sha256_file(job / n)
            for n in ("studio.json", "motion.npz", "event.json", "curve.csv", name + ".npy")
        }
        (job / (name + ".json")).write_text(
            json.dumps(
                {
                    "camera": params,
                    "blender": bpy.app.version_string,
                    "inputs": source,
                    "video_sha256": view.sha256_file(video),
                },
                indent=2,
            )
            + "\n"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("keys")
    parser.add_argument("--check", action="store_true")
    auxiliary = parser.add_mutually_exclusive_group()
    auxiliary.add_argument("--locked", action="store_true")
    auxiliary.add_argument("--geometry", action="store_true")
    parser.add_argument("--view", choices=("clean", "detail", "both"), default="both")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])
    for k in args.keys:
        if args.geometry:
            render(args.work, k, False, True, geometry=True)
            continue
        if args.locked:
            render(args.work, k, True, True, locked=True)
            continue
        for name in ("clean", "detail"):
            if args.view in ("both", name):
                render(args.work, k, name == "detail", args.check)
