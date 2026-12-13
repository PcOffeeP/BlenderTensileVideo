"""Clipped 3-D Voronoi cells for the gauge solid. Runs in Blender's Python."""

from math import cos, sin, tau
from random import Random

from pipeline.schema.parameters import require

from .specimens import SHARD_HALF_SPAN, Solid, loft, section


def cells(m):
    import bmesh
    from mathutils import Vector

    s = m.s
    require(s.positive("A10"), "explosive source required")
    f = m.frame(m.post - 1)
    width = s.geometry.width_or_diameter / 2
    depth = (s.geometry.thickness or width * 2) / 2
    center = s.fracture.site_coord
    ends = [m.point(center + sign * SHARD_HALF_SPAN, f) for sign in (-1, 1)]
    blank = loft(
        "blank", [[(x * width * scale, y * depth * scale, z) for x, y in section(s)] for z, scale in ends]
    )
    base = bmesh.new()
    try:
        vs = [base.verts.new(p) for p in blank.vertices]
        for face in blank.faces:
            base.faces.new([vs[j] for j in face])
        base.normal_update()
        volume = base.calc_volume()
        rng = Random(s.seed)
        n = s.post.free_shard_count
        seeds = []
        for i in range(n):
            angle = tau * rng.random()
            radius = 0.8 * rng.random() ** 0.5
            z = ends[0][0] + (ends[1][0] - ends[0][0]) * (i + 0.15 + 0.7 * rng.random()) / n
            seeds.append(Vector((width * radius * cos(angle), depth * radius * sin(angle), z)))
        pieces = []
        for i, a in enumerate(seeds):
            cell = base.copy()
            try:
                for b in sorted((p for p in seeds if p is not a), key=lambda p: (p - a).length_squared):
                    normal = (b - a).normalized()
                    mid = (a + b) * 0.5
                    if all((v.co - mid).dot(normal) <= 1e-7 for v in cell.verts):
                        continue
                    cut = bmesh.ops.bisect_plane(
                        cell,
                        geom=[*cell.verts, *cell.edges, *cell.faces],
                        plane_co=mid,
                        plane_no=normal,
                        dist=1e-7,
                        clear_outer=True,
                        use_snap_center=False,
                    )
                    edges = [
                        e for e in cut["geom_cut"] if isinstance(e, bmesh.types.BMEdge) and e.is_boundary
                    ]
                    require(edges, "unclosed Voronoi cut")
                    bmesh.ops.contextual_create(cell, geom=edges)
                bmesh.ops.recalc_face_normals(cell, faces=list(cell.faces))
                cell.normal_update()
                require(len(cell.faces) >= 4 and all(e.is_manifold for e in cell.edges), "cell manifold")
                cell.verts.index_update()
                solid = Solid(
                    f"shard.{i}",
                    [tuple(v.co) for v in cell.verts],
                    [tuple(v.index for v in face.verts) for face in cell.faces],
                )
                pieces.append((solid, cell.calc_volume()))
            finally:
                cell.free()
        error = abs(sum(v for _, v in pieces) / volume - 1)
        require(error < 0.01 and all(v > 0 for _, v in pieces), "cell volumes")
        return pieces, error
    finally:
        base.free()
