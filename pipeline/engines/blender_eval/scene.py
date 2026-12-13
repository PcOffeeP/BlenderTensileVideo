"""Temporary, isolated Lab scene. This module never executes a render or saves a file."""

from contextlib import contextmanager
from math import ceil

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

from pipeline.assets.eval_assets import rig
from pipeline.engines.mechanics import Motion
from pipeline.schema.parameters import require

from .compositor import defocus
from .dynamics import Debris
from .specimens import markings, solids


def project(scene, point):
    p = world_to_camera_view(scene, scene.camera, Vector(point))
    require(p.z > 0, "point behind camera")
    return p.x * scene.render.resolution_x, p.y * scene.render.resolution_y


def bounds(scene, points):
    x, y = zip(*(project(scene, p) for p in points))
    return min(x), min(y), max(x), max(y)


def group_travel(s, sources):
    # Posed jaw endpoints are evaluated once for every member, before camera fitting.
    def stroke(item):
        motion = Motion(item)
        return motion.frame(motion.stop).high

    return max(
        stroke(item) for item in sources if item.material == s.material and item.geometry == s.geometry
    )


def fit_roi(scene, roots, travel, pad=0.18):
    """Fit the physical projection to the two jaw positions without stretching either axis."""
    points = []
    for side, root, *_ in roots:
        for obj in root.children:
            if obj.name.startswith("Die"):
                for corner in obj.bound_box:
                    v = obj.matrix_world @ Vector(corner)
                    points.extend([v, v + Vector((0, 0, travel if side > 0 else 0))])
    x0, y0, x1, y1 = bounds(scene, points)
    w, h = scene.render.resolution_x, scene.render.resolution_y
    scale = max((x1 - x0) / w, (y1 - y0) / h) * (1 + 2 * pad)
    data = scene.camera.data
    data.sensor_height *= scale
    data.shift_x = ((x0 + x1) / 2 - w / 2) / (h * scale)
    data.shift_y = ((y0 + y1) / 2 - h / 2) / (h * scale)
    scene.view_layers[0].update()
    x0, y0, x1, y1 = bounds(scene, points)
    require(0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h, "crop excludes jaw")
    return x0, y0, x1, y1


class Lab:
    def __init__(self, scene, s, sources):
        require(s.pool == "eval" and s in sources and s.render_engine == "BLENDER_EEVEE", "eval only")
        self.scene = scene
        self.motion = m = Motion(s)
        travel = group_travel(s, sources)
        self.mats, self.moving, tray = rig.create_lab(scene, s)
        self.camera = rig.camera(scene, s, travel)
        self.dynamic = []
        self.blur = defocus(scene) if s.imaging.defocus_radius else None
        self.obstacle = None
        if s.imaging.occlusion != "无":
            self.obstacle = rig.block(
                scene, "Foreground", (0, 0, 0), (0.225, 0.028, 0.14), self.mats["ink"]
            )
        self.debris = (
            Debris(scene, m, tray, self.mats["specimen"])
            if s.positive("A10") or s.archetype == "A12"
            else None
        )
        scene.view_layers[0].update()
        self.crop = (
            fit_roi(scene, self.moving, travel) if s.imaging.aspect_and_band == "w_200_400" else None
        )

    def pose(self, i):
        scene, m = self.scene, self.motion
        s = m.s
        f = m.frame(i)
        if self.debris:
            self.debris.advance(i)
        else:
            scene.frame_set(i + 1)
        rig.pose_grips(self.moving, m.half, f)
        for obj in self.dynamic:
            data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.meshes.remove(data)
        self.dynamic = []
        for part in solids(m, f) + markings(m, f):
            if f.degrip and part.name.startswith("coupon.1."):
                continue
            self.dynamic.append(
                rig.mesh(scene, part.name, part.vertices, part.faces, self.mats[part.finish])
            )
        active = m.post is not None and m.post - ceil(0.6 * m.fps) <= i <= m.post + 4 * m.fps
        if s.archetype == "A12":
            # Open in the two frames before hand-off, retaining the release timing.
            spread = min(1.0, max(0.0, (i - m.post - 2) / 2))
            for obj in self.moving[1][1].children:
                if obj.name.startswith(("Wedge", "Die", "Fastener", "Tooth")):
                    if "closed_y" not in obj:
                        obj["closed_y"] = obj.location.y
                    y = obj["closed_y"]
                    obj.location.y = y + (0.11 if y > 0 else -0.11) * spread
        if self.blur is not None:
            radius = s.imaging.defocus_radius if active else 0.0
            self.blur.default_value = (radius,) * len(self.blur.default_value)
        if self.obstacle:
            self.obstacle.hide_render = not active
            center = Vector((0, 0, s.fracture.site_coord + f.high / 2))
            if s.imaging.occlusion == "非关键角落遮挡":
                center.x += 0.56
                center.z += 0.48
            self.obstacle.location = center.lerp(self.camera.location, 0.085)
        scene.view_layers[0].update()
        return f

    def roi_observation(self, frame):
        """Evaluate visibility of the critical region on the camera plane."""
        s = self.motion.s
        center = s.fracture.site_coord + frame.high / 2
        half = s.geometry.width_or_diameter / 2
        x0, y0, x1, y1 = bounds(
            self.scene, [(x, 0, center + dz) for x in (-half, half) for dz in (-0.035, 0.035)]
        )
        area = (x1 - x0) * (y1 - y0)

        def intersection(a, b, c, d):
            if a <= x0 and b <= y0 and c >= x1 and d >= y1:
                return 1.0
            return max(0, min(c, x1) - max(a, x0)) * max(0, min(d, y1) - max(b, y0)) / area

        visible = intersection(0, 0, *s.imaging.resolution)
        hidden = 0.0
        if self.obstacle and not self.obstacle.hide_render:
            rect = bounds(
                self.scene, [self.obstacle.matrix_world @ Vector(v) for v in self.obstacle.bound_box]
            )
            hidden = intersection(*rect)
        return hidden, self.blur.default_value[0] if self.blur is not None else 0.0, visible


@contextmanager
def laboratory(s, sources):
    """Only synchronous work inside this scope. Never change the active window or save."""
    require(bpy.app.version[:3] == (5, 2, 1), "Blender 5.2.1 required")
    # Include the private Bullet collection and actions created by kinematic keyframes.
    owned = set()

    def remember():
        # Restrict cleanup to data linked to this temporary scene. The caller may
        # have other scenes open or create unrelated objects during inspection.
        for obj in scene.objects:
            owned.add(obj)
            if obj.data:
                owned.add(obj.data)
            if obj.animation_data and obj.animation_data.action:
                owned.add(obj.animation_data.action)
            owned.update(slot.material for slot in obj.material_slots if slot.material)
        if scene.compositing_node_group:
            owned.add(scene.compositing_node_group)
        if scene.rigidbody_world and scene.rigidbody_world.collection:
            owned.add(scene.rigidbody_world.collection)

    scene = bpy.data.scenes.new("Eval laboratory")
    try:
        lab = Lab(scene, s, sources)
        owned.update(lab.mats.values())
        yield lab
    finally:
        remember()
        bpy.data.batch_remove(ids=[scene, *owned])
