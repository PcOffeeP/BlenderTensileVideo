"""One Bullet world per isolated scene. No jumping ahead in the point cache."""

from random import Random

import bpy
from mathutils import Vector

from pipeline.assets.eval_assets.rig import mesh
from pipeline.schema.parameters import require

from .fragments import cells
from .specimens import markings, solids


def body(scene, obj, kind):
    layer = scene.view_layers[0]
    with bpy.context.temp_override(
        scene=scene,
        view_layer=layer,
        object=obj,
        active_object=obj,
        selected_objects=[obj],
        selected_editable_objects=[obj],
    ):
        require("FINISHED" in bpy.ops.rigidbody.object_add(type=kind), "Bullet object")
    rb = obj.rigid_body
    rb.collision_shape = "BOX" if kind == "PASSIVE" else "CONVEX_HULL"
    rb.use_margin = True
    rb.collision_margin = 0.0001
    rb.friction = 0.7
    rb.restitution = 0.12
    return rb


class Debris:
    def __init__(self, scene, m, tray, materials):
        self.scene = scene
        drop = m.s.archetype == "A12"
        self.post = m.post + 5 if drop else m.post
        self.index = -1
        self.objects = []
        self.paint = []
        if drop:
            # Release the upper remnant at the last clamped shape. Continue with
            # Bullet, not an unconstrained falling segment drawn through the lower jaw.
            clamped = m.frame(self.post - 1)
            upper = next(x for x in solids(m, clamped) if x.name == "coupon.1.0")
            volume = (
                (m.half + m.s.fixture.embed_length - m.s.fracture.site_coord)
                * m.s.geometry.width_or_diameter
                * m.s.geometry.thickness
            )
            parts = [(upper, volume)]
            self.volume_error = None
        else:
            parts, self.volume_error = cells(m)
        self.volumes = [v for _, v in parts]
        rng = Random(m.s.seed)
        for obj in tray:
            body(scene, obj, "PASSIVE")
        for obj in list(scene.objects):
            if obj.name.startswith(("Head", "Wedge", "Die")) and obj.parent.location.z < 0:
                body(scene, obj, "PASSIVE")
        world = scene.rigidbody_world
        world.substeps_per_frame = m.s.imaging.substeps_per_frame
        world.solver_iterations = 20 if drop else 40
        # The world remains at rest until the two kinematic priming frames.
        world.point_cache.frame_start = self.post - 2
        world.point_cache.frame_end = m.s.total_frames
        for part, volume in parts:
            center = sum((Vector(p) for p in part.vertices), Vector()) / len(part.vertices)
            obj = mesh(
                scene,
                part.name,
                [Vector(p) - center for p in part.vertices],
                part.faces,
                materials[part.finish],
                center,
            )
            if drop:
                # Keep the ink in the remnant's local frame, outside the collision hull.
                for mark in markings(m, clamped, upper_only=True):
                    paint = mesh(scene, mark.name, mark.vertices, mark.faces, materials[mark.finish])
                    paint.parent = obj
                    paint.location = -center
                    self.paint.append(paint)
            rb = body(scene, obj, "ACTIVE")
            rb.mass = volume * 1600
            rb.linear_damping = 0.58 if drop else 0.45
            rb.angular_damping = 0.65
            rb.use_deactivation = True
            if not drop:
                # Small convex shards on the steel tray need damping and a
                # longer contact solve to suppress persistent rocking while
                # preserving energetic radial scatter on release.
                rb.linear_damping = 0.58
                rb.angular_damping = 0.92
                rb.deactivate_linear_velocity = 0.15
                rb.deactivate_angular_velocity = 3.0
                rb.friction = 0.85
                rb.restitution = 0.06
            velocity = Vector(
                (rng.uniform(-1.18, 1.18), rng.uniform(-0.52, 0.52), rng.uniform(-0.22, 0.62))
            )
            if drop:
                velocity = Vector((0.53, -0.18, -0.16))
            # Blender frames are 1-based. Last clamped frame is self.post in Blender.
            rb.kinematic = True
            rb.keyframe_insert(data_path="kinematic", frame=self.post)
            for t, offset in ((self.post - 1, -1), (self.post, 0)):
                obj.location = center + velocity * (offset / m.fps)
                obj.keyframe_insert(data_path="location", frame=t)
            rb.kinematic = False
            rb.keyframe_insert(data_path="kinematic", frame=self.post + 1)
            self.objects.append(obj)

    def advance(self, index):
        require(index >= self.index, "Bullet cannot rewind")
        for i in range(self.index + 1, index + 1):
            self.scene.frame_set(i + 1)
        self.index = index
        for obj in self.objects + self.paint:
            obj.hide_render = index < self.post
