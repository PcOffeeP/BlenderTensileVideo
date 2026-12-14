"""Measure geometry in the scene used for the encoded source."""

from pipeline.assets.eval_assets.rig import link
from pipeline.schema.parameters import require

from .inspect_scene import _layer_edges
from .scene import project


def bake_shards(lab):
    """Advance the Bullet world exactly once. Rebuild still renders from the sampled transforms."""
    debris, m, scene = lab.debris, lab.motion, lab.scene
    total = sum(debris.volumes)
    w, h = m.s.imaging.resolution
    matrices = {}
    fractions = []
    for i in range(debris.post - 1, m.s.total_frames):
        debris.advance(i)
        matrices[i] = [obj.matrix_world.copy() for obj in debris.objects]
        if debris.post + 2 <= i <= debris.post + 15:
            visible = 0.0
            for before, after, volume in zip(matrices[i - 1], matrices[i], debris.volumes, strict=True):
                x, y = project(scene, after.translation)
                if (before.translation - after.translation).length > 1e-4 and 0 <= x < w and 0 <= y < h:
                    visible += volume
            fractions.append(visible / total)
    require(len(fractions) == 14 and min(fractions) >= 0.6, "insufficient moving debris")
    last = max(matrices)
    drift = max(
        (a.translation - b.translation).length
        for a, b in zip(matrices[last - 5], matrices[last], strict=True)
    )
    require(drift < 0.003, "moving debris at end")
    heights = []
    for obj in debris.objects:
        z = min((obj.matrix_world @ v.co).z for v in obj.data.vertices)
        t = obj.matrix_world.translation
        require(-0.92 <= z <= -0.48 and abs(t.x) < 0.98 and abs(t.y) < 0.8, "shard outside receiver")
        heights.append(z)
    support = support_chain(scene, debris.objects)
    require(support["suspended_count"] == 0, f"unverified contact: {support}")
    scene.rigidbody_world.enabled = False
    proxies = []
    for obj in debris.objects:
        obj.hide_render = True
        proxies.append(link(scene, "Baked shard", obj.data, (0, 0, 0)))
    lab.debris = None
    stats = dict(
        free_shard_count=len(proxies), volume_error=debris.volume_error,
        visible_moving_fraction=min(fractions), moving_volume_fractions=fractions,
        last_five_frame_drift=drift, terminal_min_z=heights, **support,
    )
    return proxies, matrices, stats


def measure_coupon(lab, frame, stats):
    """Count load paths separately on each ply. An unbroken bridge is one continuous solid."""
    coupons = [obj for obj in lab.dynamic if obj.name.startswith("coupon.")]
    m = lab.motion
    n = 6 if m.s.material.structure == "层合" else 1
    intact = sum(o.name.startswith("coupon.0.") or o.name.startswith("coupon.bridge") for o in coupons)
    if frame.separated:
        lower = sum(o.name.startswith("coupon.-1.") for o in coupons)
        upper = sum(o.name.startswith("coupon.1.") for o in coupons)
        require(not intact and lower == n and upper == (0 if frame.degrip else n), "split pieces")
    else:
        require(len(coupons) == intact == n, "missing load path")
    if frame.index == m.s.total_frames - 1 and m.s.post.machine_stop_rule == "延迟续行停止":
        # Occlusion by the circular end faces can obscure a real 3-D opening.
        # Test the closest projected edges, not just the two axis endpoints.
        def ys(side):
            body, = (o for o in coupons if o.name.startswith(f"coupon.{side}."))
            return [project(lab.scene, body.matrix_world @ v.co)[1] for v in body.data.vertices]

        stats["terminal_gap_px"] = min(ys(1)) - max(ys(-1))
        require(stats["terminal_gap_px"] >= 2.0, "projected ends overlap")
    if frame.delamination:
        gap, opening = _layer_edges(lab, frame)
        stats["min_layer_gap"] = min(stats.get("min_layer_gap", gap), gap)
        stats["opening_px"] = min(stats.get("opening_px", opening), opening)
        # Layer translations in _piece are ordered at every axial station.
        stats["penetration"] = gap <= 0
    if m.s.positive("A09") and frame.crack:
        verts = coupons[0].data.vertices
        # Both notch mouths in the XZ contour, and the two inner tips.
        xy = [project(lab.scene, v.co) for v in verts]
        opening = min(abs(xy[j][1] - xy[j + 2][1]) for j in (3, 12))
        ratio = abs(verts[4].co.x - verts[13].co.x) / abs(verts[2].co.x - verts[11].co.x)
        stats.update(opening_px=max(opening, stats.get("opening_px", 0)), bridge_ratio=ratio)
        if opening >= 3:
            stats.setdefault("open_frames", []).append(frame.index)
    return bool(intact)


def support_chain(scene, objects, tolerance=0.0025):
    """Connect final convex shards to passive collision surfaces, including stacked shards.

    Tolerance is expressed in scene units. This is a geometric proximity test,
    not a contact-force estimate. Use unmodified mesh faces for Bullet's box
    and convex-hull shapes, including the actual world transform.
    """
    from mathutils.bvhtree import BVHTree

    def shape(obj):
        points = [obj.matrix_world @ v.co for v in obj.data.vertices]
        faces = [list(p.vertices) for p in obj.data.polygons]
        return BVHTree.FromPolygons(points, faces), points

    def near(first, second):
        a, vs = first
        b, ws = second
        return (a.overlap(b) or any(b.find_nearest(v, tolerance)[0] is not None for v in vs)
                or any(a.find_nearest(w, tolerance)[0] is not None for w in ws))

    supports = [(obj.name, shape(obj)) for obj in scene.objects
                if obj.rigid_body and obj.rigid_body.type == "PASSIVE"]
    pending = {i: shape(obj) for i, obj in enumerate(objects)}
    links = {}
    while pending:
        before = len(pending)
        for i, tree in list(pending.items()):
            for name, anchor in supports:
                if near(tree, anchor):
                    links[str(i)] = name
                    supports.append((f"piece-{i}", tree))
                    del pending[i]
                    break
        if before == len(pending):
            break
    return dict(suspended_count=len(pending), support_links=links, support_tolerance=tolerance)
