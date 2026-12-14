"""Non-rendering Blender integration checks. Run in a clean process or an isolated lab."""

import itertools

from mathutils import Vector

from pipeline.gates.anti_leakage import check_source
from pipeline.schema.parameters import require

from .scene import bounds, laboratory, project
from .specimens import section


def _positions(lab):
    return [obj.matrix_world.translation.copy() for obj in lab.debris.objects]


def _paint_points(lab, parent):
    """Compare visible paint in the remnant frame, independent of Bullet translation and roll."""
    remnant = lab.debris.objects[0]
    inverse = remnant.matrix_world.inverted()
    marks = [o for o in lab.scene.objects if o.name.startswith("paint.") and not o.hide_render]
    require(len(marks) == 10, "missing or duplicate A12 markings")
    require(all(o.parent == parent and o.active_material == lab.mats["ink"] for o in marks), "A12 ink")
    marks.sort(key=lambda o: (inverse @ o.matrix_world @ o.data.vertices[0].co).z)
    return [inverse @ o.matrix_world @ v.co for o in marks for v in o.data.vertices]


def _check_debris(lab):
    """Measure post-release visibility and settling from Bullet transforms, never animation keys."""
    debris = lab.debris
    s = lab.motion.s
    release = debris.post
    lab.pose(release - 1)
    require(all(o.hide_render for o in debris.objects), "premature release")
    if s.archetype == "A12":
        clamped = _paint_points(lab, None)
    lab.pose(release)
    if s.archetype == "A12":
        released = _paint_points(lab, debris.objects[0])
        require(
            all((a - b).length < 1e-6 for a, b in zip(clamped, released, strict=True)),
            "A12 paint shift",
        )
    require(all(not o.hide_render and not o.rigid_body.kinematic for o in debris.objects), "release")
    initial = _positions(lab)
    w, h = s.imaging.resolution
    fractions = []
    previous = initial
    for index in range(release + 1, release + 16):
        lab.pose(index)
        visible = 0.0
        for point, start, volume in zip(_positions(lab), previous, debris.volumes):
            x, y = project(lab.scene, point)
            if (point - start).length > 1e-4 and 0 <= x < w and 0 <= y < h:
                visible += volume
        if index >= release + 2:
            fractions.append(visible / sum(debris.volumes))
        previous = _positions(lab)
    require(min(fractions) >= 0.60, "lost moving debris")
    last = s.total_frames - 1
    lab.pose(last - 5)
    previous = _positions(lab)
    lab.pose(last)
    delta = max((a - b).length for a, b in zip(_positions(lab), previous))
    require(delta < 0.003, "unsettled debris")
    # Reject escapes below the tray and static bodies hanging clear of all supports.
    # This geometric bound is a preflight screen, not proof of contact forces.
    for obj in debris.objects:
        points = [obj.matrix_world @ v.co for v in obj.data.vertices]
        z = min(v.z for v in points)
        require(
            -0.92 <= z <= -0.48
            and abs(obj.matrix_world.translation.x) < 0.98
            and abs(obj.matrix_world.translation.y) < 0.8,
            "body outside receiver",
        )
    return {
        "bodies": len(initial),
        "min_moving_fraction": min(fractions),
        "volume_error": debris.volume_error,
        "last_5_frame_drift": delta,
    }


def _layer_edges(lab, frame):
    """Measure clear projected gaps including both front and rear faces."""
    m = lab.motion
    n = len(section(m.s))
    gaps = []
    widths = []
    for side in (-1, 1) if frame.separated else (0,):
        point, _ = m.point(m.s.fracture.site_coord, frame, side)
        layers = [obj for obj in lab.dynamic if obj.name.startswith(f"coupon.{side}.")]
        require(len(layers) == 6, "missing laminate")
        edge = []
        for layer in layers:
            verts = layer.data.vertices
            # At the break the corresponding section is the terminal ring.
            if side:
                start = 0 if side > 0 else len(verts) - n
            else:
                start = min(range(0, len(verts), n), key=lambda j: abs(verts[j].co.z - point))
            ring = [layer.matrix_world @ verts[start + j].co for j in range(n)]
            xs = [p.x for p in ring]
            px = [project(lab.scene, p)[0] for p in ring]
            edge.append((min(xs), max(xs), min(px), max(px)))
        for left, right in itertools.pairwise(edge):
            gaps.append(right[0] - left[1])
            widths.append(right[2] - left[3])
    require(min(gaps) > 0 and min(widths) >= 3, "insufficient projected layer gap")
    return min(gaps), min(widths)


def inspect_source(s, sources):
    check_source(s, "eval")
    with laboratory(s, sources) as lab:
        m = lab.motion
        report = {"source_id": s.source_id, "crop": lab.crop}
        if s.camera.framing == "完整机架" and not lab.crop:
            w, h = s.imaging.resolution
            x0, y0, x1, y1 = bounds(
                lab.scene,
                [
                    obj.matrix_world @ Vector(v)
                    for obj in lab.scene.objects
                    if obj.name.startswith(("Guide", "Frame", "Tray"))
                    for v in obj.bound_box
                ],
            )
            require(0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h, "frame or tray cropped")
        diameter = s.geometry.width_or_diameter
        x0, _ = project(lab.scene, (-diameter / 2, 0, 0))
        x1, _ = project(lab.scene, (diameter / 2, 0, 0))
        require(x1 - x0 >= 18, "insufficient projected width")
        report["initial_width_px"] = x1 - x0
        if lab.debris:
            report.update(_check_debris(lab))
        else:
            anchor = m.post or m.onset or m.stop
            checks = sorted(
                {0, anchor - 1, anchor, min(s.total_frames - 1, anchor + 20), s.total_frames - 1}
            )
            if s.archetype == "A07":
                checks = sorted(set(checks) | {m.onset - 1, m.onset})
            observations = []
            for i in checks:
                frame = lab.pose(i)
                observations.append(lab.roi_observation(frame))
                if frame.delamination:
                    report.setdefault("layer_edges", []).append(_layer_edges(lab, frame))
                require(all(not obj.data.validate(verbose=False) for obj in lab.dynamic), "invalid mesh")
            require(all(visible == 1 for _, _, visible in observations), "key region out of bounds")
            require(any(a >= 0.65 or b >= 12 for a, b, _ in observations) == s.positive("A14"), "anomaly")
            report["observations"] = observations
        return report
