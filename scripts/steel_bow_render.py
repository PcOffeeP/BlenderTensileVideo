"""Fixed-camera Blender playback of the solved spring strip sections."""

import argparse
import json
from pathlib import Path
import shutil
import sys
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from steel_single_end_render import (
    SampleSpec,
    MM_TO_BU,
    clear_blender_scene,
    build_isolated_studio,
    finish,
    specimen,
    apply_coords_mm,
    _encode_png_sequence_to_mp4,
    sha256_file,
)


def shape(rest, stations, sections, tip):
    # Three longitudinal rails, swept across nominal strip width. End face uses all solved nodes.
    posed = rest.copy()
    for j in range(3):
        ids = np.arange(len(rest)) // 5 % 3 == j
        for axis in range(3):
            values = sections[:, j, axis] - stations * (axis == 2)
            posed[ids, axis] = np.interp(rest[ids, 2], stations, values) + (
                0.0 if axis == 1 else rest[ids, axis]
            )
    posed[-15:] = rest[-15:] + tip
    grid = posed.reshape(-1, 3, 5, 3)
    if np.min(np.diff(grid[:, :, :, 2], axis=0)) <= 0 or np.min(np.diff(grid[:, :, :, 1], axis=1)) <= 0:
        raise ValueError("Folded strip")
    return posed


def measure(bar, rest, frame, data):
    import bpy

    dg = bpy.context.evaluated_depsgraph_get()

    def xyz(obj):
        obj = obj.evaluated_get(dg)
        v = np.empty(3 * len(obj.data.vertices), dtype="f")
        obj.data.vertices.foreach_get("co", v)
        return (
            v.reshape(-1, 3) @ np.asarray(obj.matrix_world.to_3x3()).T
            + np.array(obj.matrix_world.translation)
        ) / MM_TO_BU

    v = xyz(bar)

    def part(side, name):
        return xyz(bpy.data.objects[f"Val_{side}Grip_{name}"])

    def clear(side):
        upper = side == "Upper"
        front, back = (part(side, "WedgeDie_" + s) for s in "FB")
        lip = front[:, 2].min() if upper else front[:, 2].max()
        # Clip each longitudinal edge at the die lip as well as testing embedded vertices.
        rings = v.reshape(-1, 15, 3)
        mask = v[:, 2] >= lip if upper else v[:, 2] <= lip
        if not mask.any():
            return lip, 1.0
        ends = [np.interp(lip, r[:, 2], r[:, 1]) for r in rings.transpose(1, 0, 2)]
        y = np.r_[v[mask, 1], ends]
        return lip, min(y.min() - front[:, 1].max(), back[:, 1].min() - y.max())

    upper, gu = clear("Upper")
    lower, gl = clear("Lower")
    cap = min(
        part("Upper", "HydHousing")[:, 2].min() - v[:, 2].max(),
        v[:, 2].min() - part("Lower", "HydHousing")[:, 2].max(),
    )
    if min(cap, gu, gl) < -1.0e-4 or np.max(abs(v[rest[:, 2] <= -55] - rest[rest[:, 2] <= -55])) > 0.0001:
        raise ValueError(("Interference or moving bottom", frame, gu, gl, cap))
    centers = [v[rest[:, 2] == z][7] for z in (-27.5, 0.0, 27.5)]
    if not np.allclose(centers, data["sections"][frame, [6, 12, 18], 1], rtol=0, atol=0.0001):
        raise ValueError("Material mark mismatch")
    if not np.allclose(
        [upper - 55, lower, upper - v[:, 2].max()],
        [data["jaw"][frame], -55, data["gap"][frame]],
        atol=0.0001,
        rtol=0,
    ):
        raise ValueError("Lip/end face mismatch")
    return [upper, lower, v[:, 2].max(), gu, gl, cap, centers[1][1]]


def render(folder, preview):
    import bpy

    spec = SampleSpec.from_json(folder / "studio.json")
    ms = spec.experiment.material_specimen
    scene = clear_blender_scene()
    rig = build_isolated_studio(scene, spec)
    cam = rig.camera
    cam.location = rig.cam_target + (cam.location - rig.cam_target) * 0.765
    finish(rig)
    bpy.data.objects["Val_Backdrop"].scale.x *= 2.0
    scene.view_settings.exposure -= 0.48
    data = dict(np.load(folder / "motion.npz"))
    levels = data["levels"]
    obj, rest = specimen(rig, ms.width_mm, ms.thickness_mm, levels)
    # Smooth shading along the solved curved faces only. Keep the edges sharp.
    for face in obj.data.polygons:
        if abs(face.normal.y) > 0.99:
            face.use_smooth = True
    for edge in obj.data.edges:
        ends = rest[list(edge.vertices)]
        if np.allclose(abs(ends[:, 0]), ms.width_mm / 2) or np.allclose(ends[:, 2], levels[-1]):
            edge.use_edge_sharp = True
    rod = rig.upper_rod.location.z
    frames = folder / ("check" if preview else "frames")
    frames.mkdir(exist_ok=True)
    records = []
    dies = [
        (p, p.location.y)
        for p in rig.upper_grip.children
        if any(n in p.name for n in ("WedgeDie", "Rim", "Socket"))
    ]
    for i, step in enumerate(data["step"]):
        dz = data["jaw"][i] * MM_TO_BU
        rig.upper_grip.location.z = 55 * MM_TO_BU + dz
        rig.upper_rod.location.z = rod + dz
        for p, y in dies:
            p.location.y = y + np.sign(y) * MM_TO_BU * (data["clearance"][i] - 0.05)
        apply_coords_mm(obj, shape(rest, levels, data["sections"][i], data["tip"][i]))
        bpy.context.view_layer.update()
        records.append(measure(obj, rest, i, data))
        if preview and i not in (0, 60, 63, 68, 119):
            continue
        png = frames / f"frame_{i:04d}.png"
        if not preview and i and step == data["step"][i - 1]:
            shutil.copyfile(frames / f"frame_{i - 1:04d}.png", png)
        else:
            scene.render.filepath = str(png)
            bpy.ops.render.render(write_still=True)
    if not preview:
        video = folder / (spec.sample_id + ".mp4")
        _encode_png_sequence_to_mp4(frames, video, 30, 15)
        np.save(folder / "evaluated.npy", records)
        (folder / "binding.json").write_text(
            json.dumps(
                {
                    f: sha256_file(folder / f)
                    for f in (video.name, "motion.npz", "studio.json", "curve.csv", "evaluated.npy")
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])
    render(args.folder, args.check)
