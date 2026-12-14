"""Closed solids in local machine coordinates, +Z loading, camera on the -Y side."""

from dataclasses import dataclass
from math import cos, sin, tau

from pipeline.engines.mechanics import smooth

SHARD_HALF_SPAN = 0.16


@dataclass(frozen=True)
class Solid:
    name: str
    vertices: list
    faces: list
    finish: str = "specimen"


def loft(name, rings, finish="specimen"):
    n = len(rings[0])
    verts = [point for ring in rings for point in ring]
    faces = [tuple(reversed(range(n))), tuple(range(len(verts) - n, len(verts)))]
    for base in range(0, len(verts) - n, n):
        for j in range(n):
            x, y = base + j, base + (j + 1) % n
            faces.append((x, y, y + n, x + n))
    return Solid(name, verts, faces, finish)


def section(s):
    if s.geometry.section == "圆形":
        return [(cos(i * tau / 32), sin(i * tau / 32)) for i in range(32)]
    # Extra cross-section points allow a jagged face without a pre-event seam.
    return [
        (x, y)
        for y in (-1, 1)
        for x in ([i / 8 for i in range(-8, 9)] if y < 0 else [i / 8 for i in range(8, -9, -1)])
    ]


def axial_grid(m):
    s = m.s
    edge = m.half + s.fixture.embed_length
    return sorted({-edge, edge, *s.geometry.gauge_span, *[m.half * i / 48 for i in range(-48, 49)]})


def _origins(s):
    z = s.fracture.site_coord
    return (z - 0.085, z, z + 0.085) if s.fracture.crack_init_count == "多处" else (z,)


def _ply_coords(m, f, z, x, y, side, layer, layers, end_z):
    """Shared material + delamination/splay/broom/explosion point mapping for both solids and markings."""
    s = m.s
    width = s.geometry.width_or_diameter
    thickness = s.geometry.thickness or width
    center = s.fracture.site_coord
    origins = _origins(s)
    delam_stagger = (0.048, 0.028, 0.058, 0.032, 0.064, 0.038)
    broom_stagger = (0.038, 0.018, 0.048, 0.024, 0.054, 0.028)
    exp_stagger = (0.024, 0.008, 0.030, 0.012, 0.026, 0.006)
    free_span = max(1e-6, (end_z + m.half) if side < 0 else ((m.half - end_z) if side > 0 else 1.0))

    axial, scale = m.point(z, f, side)
    u = 0.0
    if side < 0 and z > -m.half:
        u = min(1.0, max(0.0, (z + m.half) / free_span))
    elif side > 0 and z < m.half:
        u = min(1.0, max(0.0, (m.half - z) / free_span))

    # For laminates the camera views the cut edge. Stack across X so
    # every ply and interface remains visible when the free ends peel.
    x0 = width * ((layer + (1 + x) / 2) / layers - 0.5)
    across = 2 * x0 / width
    y0 = thickness * y / 2
    zz = axial
    if not side and f.crack and z in origins:
        # The initiating slit tapers to a ligament on the opposite edge.
        # A nonzero remainder preserves connectivity through the last pre-frame.
        if s.fracture.crack_init_count == "双侧":
            x0 *= 1 - 0.86 * f.crack
        else:
            sign = -1 if z < center else 1
            x0 -= sign * width * 0.86 * f.crack * ((1 + sign * across) / 2)
    if side and z == end_z:
        # The same two mating surfaces are translated apart, never mirrored.
        if s.fracture.surface_morphology == "曲折锯齿":
            zz += 0.0025 * sin(13 * x + 5 * y)
        elif s.archetype == "A10" and s.variant == "neg" and s.material.family == "陶瓷":
            # Shallow, continuous facet in the single-origin ceramic control.
            zz += 0.0035 * (1 - abs(x + 0.18))
        elif s.material.family == "复材" and not (f.delamination or s.source_id.endswith("cfrp_broom") or s.positive("A10")):
            zz += 0.0015 * sin(17 * x + layer)
    if s.positive("A10") and side and u > 0:
        # Jagged splintered / shattered residual stubs instead of flat knife-cut ends.
        if layers > 1:
            ply_i = layer if side < 0 else (layers - 1 - layer)
            zz += side * (
                exp_stagger[ply_i] * f.release * (u ** 1.45)
                + 0.0055 * (u ** 3) * (0.55 + 0.45 * sin(13 * x + 2.1 * layer))
            )
            x0 += (layer - (layers - 1) / 2) * 0.009 * f.release * (u ** 2.1)
            y0 += (1 if (layer + (1 if side > 0 else 0)) % 2 == 0 else -1) * 0.004 * f.release * (u ** 2.1)
        else:
            zz += side * (
                0.008 * f.release * (u ** 1.5)
                + 0.0085 * (u ** 3) * (0.55 + 0.45 * sin(9 * x + 3 * y + (1.2 if side > 0 else 0.0)))
            )
    if layers > 1 and f.delamination:
        distance = 2 * abs(z - center) / s.fracture.debond_length
        # Pre-break: layered interlaminar peeling with slight natural ply asymmetry while keeping
        # strict X monotonicity across all 6 plies and >= 3 px projected gaps.
        ply_dist = abs(layer - (layers - 1) / 2)
        falloff = smooth(1 - distance ** (1.85 + 0.35 * ply_dist))
        offset = (layer - (layers - 1) / 2) * f.delamination * falloff * s.fracture.debond_opening
        if side:
            # Post-break: smooth cantilevered fibrous splay + staggered ply recoil so the two halves
            # visibly snap apart into flared, jagged laminate strips instead of a closed lantern.
            ply_i = layer if side < 0 else (layers - 1 - layer)
            splay = f.release * (u ** 1.65)
            offset = (layer - (layers - 1) / 2) * (
                s.fracture.debond_opening * 0.40 * falloff
                + (s.fracture.debond_opening * 0.95 + 0.016) * splay
            )
            y0 += (1 if (layer + (1 if side > 0 else 0)) % 2 == 0 else -1) * 0.011 * splay * (0.45 + 0.28 * ply_dist)
            zz += side * (
                delam_stagger[ply_i] * f.release * (u ** 1.4)
                + 0.0075 * f.release * (u ** 3) * (0.55 + 0.45 * sin(14 * x + 2.1 * layer))
            )
        else:
            y0 += (1 if layer % 2 == 0 else -1) * 0.0035 * f.delamination * falloff * (0.3 + 0.3 * ply_dist)
        x0 += offset
    if s.source_id.endswith("cfrp_broom") and side and u > 0:
        # Independent splayed fibrous broom tufts with staggered tip lengths, zero free shards.
        ply_i = layer if side < 0 else (layers - 1 - layer)
        splay = f.release * (u ** 1.85)
        x0 += (layer - (layers - 1) / 2) * 0.017 * splay + across * 0.005 * splay
        y0 += (1 if (layer + (1 if side > 0 else 0)) % 2 == 0 else -1) * 0.009 * splay
        zz += side * (
            broom_stagger[ply_i] * f.release * (u ** 1.4)
            + 0.0065 * f.release * (u ** 3) * (0.55 + 0.45 * cos(16 * x + 1.9 * layer))
        )
    return x0 * scale, y0 * scale, zz


def _piece(m, f, grid, side, layer, layers):
    s = m.s
    end_z = grid[-1] if side < 0 else (grid[0] if side > 0 else None)
    profile = section(s)
    rings = [
        [_ply_coords(m, f, z, x, y, side, layer, layers, end_z) for x, y in profile]
        for z in grid
    ]
    return loft(f"coupon.{side}.{layer}", rings)


def _bridge(m, f):
    """Extrude a single concave XZ contour. Both crack roots retain a central ligament."""
    s = m.s
    half = s.geometry.width_or_diameter / 2
    z0 = s.fracture.site_coord
    zc, scale = m.point(z0, f)
    edge = m.half + s.fixture.embed_length
    width = half * scale
    notch = 0.84 if s.geometry.feature == "双侧缺口" else 1.0
    tip = width * 0.28
    mouth = 0.013 * f.crack
    path = []
    for sign in (1, -1):
        for z in (-edge, -m.half):
            material_z = sign * z
            axial, stretch = m.point(material_z, f)
            path.append((sign * half * stretch, axial))

        def add(x, dz):
            path.append((sign * x, zc + sign * dz))

        add(width, -0.016)
        add(width * notch, -mouth)
        add(tip, 0)
        add(width * notch, mouth)
        add(width, 0.016)
        for z in (m.half, edge):
            axial, stretch = m.point(sign * z, f)
            path.append((sign * half * stretch, axial))
    thickness = s.geometry.thickness
    # XZ counterclockwise faces point towards -Y. Extrude towards -Y with smooth thickness transition.
    return loft(
        "coupon.bridge",
        [
            [
                (x, y * (1 + (scale - 1) * smooth(1 - abs(z - zc) / 0.05)), z)
                for x, z in path
            ]
            for y in (thickness / 2, -thickness / 2)
        ],
    )


def solids(m, f):
    """Only material carrying load. Loose Voronoi pieces are built once at release."""
    s = m.s
    if s.positive("A09") and f.crack:
        return [_bridge(m, f)]
    grid = axial_grid(m)
    center = s.fracture.site_coord
    if not f.separated and f.crack:
        # Keep slit width independent of the spacing of the axial integration grid.
        for origin in _origins(s):
            grid = sorted(
                [z for z in grid if abs(z - origin) > 0.002] + [origin - 0.0015, origin, origin + 0.0015]
            )
    if not f.separated and s.geometry.feature == "双侧缺口":
        # Identical intact machined notches in the scratch and crack controls.
        grid = sorted(set(grid + [center - 0.03, center, center + 0.03]))
    layers = 6 if s.material.structure == "层合" else 1
    if f.separated:
        band = SHARD_HALF_SPAN if s.positive("A10") else 0
        parts = [
            (-1, [z for z in grid if z < center - band] + [center - band]),
            (1, [center + band] + [z for z in grid if z > center + band]),
        ]
    else:
        parts = [(0, grid)]
    result = []
    for side, grid in parts:
        for layer in range(layers):
            piece = _piece(m, f, grid, side, layer, layers)
            if s.geometry.feature == "双侧缺口":
                zc, _ = m.point(center, f)
                piece = Solid(
                    piece.name,
                    [
                        (x * (1 - 0.16 * max(0, 1 - abs(z - zc) / 0.035)), y, z)
                        for x, y, z in piece.vertices
                    ],
                    piece.faces,
                )
            result.append(piece)
    return result


def markings(m, f, *, upper_only=False):
    """Material-attached paint, never used to determine connected components."""
    s = m.s
    marks = []
    width = s.geometry.width_or_diameter
    depth = (s.geometry.thickness or width) / 2
    if s.appearance.markers == "标距横线":
        coords = s.geometry.gauge_span
    else:
        coords = [m.half - 0.02 * i for i in range(-5, 5)]
    layers = 6 if s.material.structure == "层合" else 1
    center = s.fracture.site_coord
    band = SHARD_HALF_SPAN if (f.separated and s.positive("A10")) else 0.0
    for i, z in enumerate(coords):
        side = 1 if z > center else -1
        if (upper_only and side < 0) or (f.degrip and side > 0):
            continue
        if layers > 1:
            # Split laminate gauge marks per ply so paint follows each deformed ply surface
            # and never bridges open air between splayed layers.
            eff_side = side if f.separated else 0
            end_z = (center + side * band) if f.separated else None
            for layer in range(layers):
                x_lo = -0.88 if layer == 0 else -0.96
                x_hi = 0.88 if layer == layers - 1 else 0.96
                rings = []
                for dz in (-0.002, 0.002):
                    zm = z + dz
                    lx, ly, lz = _ply_coords(m, f, zm, x_lo, -1.0, eff_side, layer, layers, end_z)
                    rx, ry, rz = _ply_coords(m, f, zm, x_hi, -1.0, eff_side, layer, layers, end_z)
                    rings.append([
                        (lx, ly - 0.00055, lz),
                        (rx, ry - 0.00055, rz),
                        (rx, ry - 0.00010, rz),
                        (lx, ly - 0.00010, lz),
                    ])
                marks.append(loft(f"paint.{i}.{layer}", rings, "ink"))
            continue
        axial, scale = m.point(z, f, side)
        r = width * scale / 2
        if s.geometry.section == "圆形":
            rings = [
                [(x * (r + 0.0003), y * (r + 0.0003), axial + dz) for x, y in section(s)]
                for dz in (-0.002, 0.002)
            ]
        else:
            rings = [
                [
                    (x * r, y - depth * scale, axial + dz)
                    for x, y in ((-0.92, -0.00055), (0.92, -0.00055), (0.92, -0.0001), (-0.92, -0.0001))
                ]
                for dz in (-0.002, 0.002)
            ]
        marks.append(loft(f"paint.{i}", rings, "ink"))
    if not upper_only and s.archetype == "A09" and s.variant == "neg":
        z, scale = m.point(0, f)
        for i in (-1, 1):
            rings = [
                [
                    (i * x * width * scale, y - depth * scale, z + dz)
                    for x, y in ((0.14, -0.00055), (0.41, -0.00055), (0.41, -0.0001), (0.14, -0.0001))
                ]
                for dz in (-0.002, 0.002)
            ]
            if i < 0:
                rings = [list(reversed(ring)) for ring in rings]
            marks.append(loft(f"scratch.{i}", rings, "ink"))
    return marks
