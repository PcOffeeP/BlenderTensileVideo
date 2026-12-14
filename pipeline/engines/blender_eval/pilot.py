"""Generate one isolated pilot, never write to a dataset or the review queue."""

import json
import time
from dataclasses import asdict
from math import ceil
from pathlib import Path

import bpy

from pipeline.assets.eval_assets.rig import link
from pipeline.engines.schedule import schedule, slow_prefix
from pipeline.schema.parameters import require
from pipeline.schema.samplers import build_eval_plan

from .evidence import bake_shards, measure_coupon
from .scene import laboratory, project


def _bake(lab):
    """Sample Bullet once, then use an unanimated mesh for still-image renders.

    Blender can rebuild the rigid body cache on a render depsgraph. Do not rely on
    its state matching the viewport depsgraph. The proxy shares the exact mesh.
    """
    scene, debris, motion = lab.scene, lab.debris, lab.motion
    (body,) = debris.objects
    poses = {}
    for i in range(debris.post - 1, motion.s.total_frames):
        debris.advance(i)
        poses[i] = body.matrix_world.copy()
    require(poses[debris.post].translation.z < poses[debris.post - 1].translation.z, "no release")
    require(-0.92 < poses[max(poses)].translation.z < -0.48, "outside receiver")
    scene.rigidbody_world.enabled = False
    proxy = link(scene, "Baked remnant", body.data, (0, 0, 0))
    for mark in debris.paint:
        mark.parent = proxy
    body.hide_render = True
    lab.debris = None
    return proxy, debris.paint, poses


def _settled(poses):
    """Reuse only an exactly stationary suffix of the baked world transforms."""
    last = max(poses)
    final = tuple(map(tuple, poses[last]))
    first = last
    while first - 1 in poses and tuple(map(tuple, poses[first - 1])) == final:
        first -= 1
    return first


def generate(source_id, output):
    """Yield after each rendered frame so an interactive Blender can remain responsive."""
    plan = build_eval_plan()
    s = next(x for x in plan if x.source_id == source_id)
    dest = Path(output) / s.source_id
    dest.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    with laboratory(s, plan) as lab:
        scene, m = lab.scene, lab.motion
        cfg = scene.render.image_settings
        cfg.file_format, cfg.color_mode, cfg.color_depth = "PNG", "RGB", "8"
        cfg.compression = 15
        scale = abs(project(scene, (0, 0, 0.5))[1] - project(scene, (0, 0, -0.5))[1])
        poses = {}
        shards, matrices, stats = [], {}, {}
        if s.positive("A10"):
            shards, matrices, stats = bake_shards(lab)
        elif lab.debris:
            proxy, paint, poses = _bake(lab)
        end = _settled(poses) if poses else None
        if s.archetype == "A14":
            end = min(m.post + 4 * m.fps + 1, s.total_frames - 1)
        elif m.post is not None and not (shards or poses):
            end = min(m.post + ceil(m.fps * s.post.motion_damping), s.total_frames - 1)
        plan_frames = schedule(m, scale, settled_from=end)
        indices = {i for i in plan_frames.indices if i == 0 or i > m.start}
        if slow_prefix(m):
            indices.add(m.start)
        rows = []
        seconds = 0.0
        for i in range(s.total_frames):
            f = lab.pose(i)
            if poses:
                visible = bool(f.degrip)
                proxy.hide_render = not visible
                for mark in paint:
                    mark.hide_render = not visible
                if visible:
                    proxy.matrix_world = poses[i]
                scene.view_layers[0].update()
                marks = [o for o in scene.objects if o.name.startswith("paint.") and not o.hide_render]
                require(len(marks) == 10 and all(o.active_material == lab.mats["ink"] for o in marks), "ink")
            if shards:
                for j, obj in enumerate(shards):
                    obj.hide_render = not f.separated
                    if f.separated:
                        obj.matrix_world = matrices[i][j]
                scene.view_layers[0].update()
            connected = measure_coupon(lab, f, stats)
            rows.append([*lab.roi_observation(f), f.neck_ratio, connected])
            if i not in indices:
                continue
            scene.render.filepath = str(dest / f"{i:05d}.png")
            begin = time.monotonic()
            result = bpy.ops.render.render(scene=scene.name, write_still=True)
            seconds += time.monotonic() - begin
            require("FINISHED" in result and Path(scene.render.filepath).is_file(), "render failed")
            yield i
        report = {
            "id": s.source_id,
            "configuration": asdict(s),
            "measurements": stats,
            "projected_scale": scale,
            "render_seconds": seconds,
            "elapsed_seconds": time.monotonic() - started,
            "render_indices": sorted(indices),
            "static_start": end,
            "dynamic_start": plan_frames.dynamic_start,
            "engine": scene.render.engine,
            "blender": bpy.app.version_string,
            "poses": {i: [list(row) for row in pose] for i, pose in poses.items()},
            "rows": rows,
        }
        (dest / "capture.json").write_text(json.dumps(report, allow_nan=False))
