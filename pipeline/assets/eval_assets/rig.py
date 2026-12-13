"""Eval-only laboratory asset builders. All objects belong to the supplied scene."""

from math import cos, radians, sin, tau

import bpy
from mathutils import Vector


def material(name, color, metallic, roughness):
    def linear(channel):
        v = channel / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    rgb = tuple(map(linear, bytes.fromhex(color[1:]))) + (1.0,)
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = rgb
    shader = next(node for node in mat.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    shader.inputs["Base Color"].default_value = rgb
    shader.inputs["Metallic"].default_value = metallic
    shader.inputs["Roughness"].default_value = roughness
    return mat


def link(scene, name, data, location):
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    obj.location = location
    return obj


def mesh(scene, name, vertices, faces, mat, center=(0, 0, 0), bevel=0):
    data = bpy.data.meshes.new(name)
    data.from_pydata(vertices, [], faces)
    data.update()
    data.materials.append(mat)
    obj = link(scene, name, data, center)
    if bevel:
        modifier = obj.modifiers.new("Edge radius", "BEVEL")
        modifier.width = bevel
        modifier.segments = 3
    return obj


def block(scene, name, center, size, mat, bevel=0.004):
    x, y, z = (length / 2 for length in size)
    verts = [(i * x, j * y, k * z) for k in (-1, 1) for i, j in [(-1, -1), (1, -1), (1, 1), (-1, 1)]]
    faces = [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return mesh(scene, name, verts, faces, mat, center, bevel)


def cylinder(scene, name, center, radius, length, mat, n=32):
    v = [
        (radius * cos(tau * i / n), radius * sin(tau * i / n), z)
        for z in (-length / 2, length / 2)
        for i in range(n)
    ]
    faces = [tuple(reversed(range(n))), tuple(range(n, n * 2))]
    faces.extend((i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n))
    return mesh(scene, name, v, faces, mat, center, 0.001)


def create_lab(scene, s):
    a = s.appearance
    body = material("Enamel", a.fixture_hex, 0.34, 0.3)
    steel = material("Machined", a.fixture_hex, 0.82, 0.22)
    ink = material("Paint", a.fixture_hex, 0.05, 0.75)
    wall = material("Optical bench", a.bg_hex, 0, 0.84)
    coupon = material("Coupon", a.specimen_hex, 0.58 if s.material.family == "金属" else 0.05, 0.48)
    block(scene, "Backdrop", (0, 1, 0), (7, 0.05, 7), wall)
    for sign in (-1, 1):
        cylinder(scene, "Guide", (sign * 0.56, 0.08, 0.2), 0.043, 3.3, steel)
        block(scene, "Frame", (0, 0.08, sign * 1.35 + 0.32), (1.32, 0.32, 0.16), body, 0.022)
    tray = [block(scene, "Tray", (0, 0.0, -0.912), (1.94, 1.56, 0.04), steel)]
    for sign in (-1, 1):
        tray.append(block(scene, "Lip", (sign * 0.96, 0, -0.81), (0.02, 1.56, 0.18), body))
        tray.append(block(scene, "Lip", (0, sign * 0.77, -0.81), (1.94, 0.02, 0.18), body))
    moving = []
    half = s.geometry.free_length / 2
    depth = (s.geometry.thickness or s.geometry.width_or_diameter) / 2
    for side in (-1, 1):
        root = link(scene, "Grip", None, (0, 0, side * half))
        start = set(scene.objects)
        # Each opposing jaw touches the coupon on its Y face. The housing starts
        # beyond the embedded material, so it cannot hide the free gauge.
        for sign in (-1, 1):
            block(
                scene, "Die", (0, sign * (depth + 0.032), side * 0.085), (0.265, 0.064, 0.17), steel, 0.002
            )
            block(
                scene,
                "Wedge",
                (0, sign * (depth + 0.092), side * 0.104),
                (0.318, 0.056, 0.152),
                body,
                0.008,
            )
            for i in range(-5, 6):
                block(
                    scene,
                    "Tooth",
                    (i * 0.021, sign * (depth + 0.065), side * 0.014),
                    (0.009, 0.002, 0.023),
                    steel,
                    0.0006,
                )
        for x in (-0.115, 0.115):
            nut = cylinder(scene, "Fastener", (x, -depth - 0.124, side * 0.102), 0.014, 0.016, steel, 6)
            nut.rotation_euler.x = radians(90)
        block(scene, "Head", (0, 0, side * 0.217), (0.36, 0.272, 0.09), body, 0.012)
        for j in range(3):
            cylinder(scene, "Coupling", (0, 0, side * (0.275 + j * 0.019)), 0.082 - j * 0.008, 0.02, steel)
        for obj in set(scene.objects) - start:
            obj.parent = root
        # A telescoping ram ends inside the crosshead throughout the stroke.
        end = side * 1.35 + 0.32
        reach = abs(end - side * half) - 0.32
        ram = cylinder(scene, "Ram", (0, 0, end - side * reach / 2), 0.046, reach, steel)
        moving.append((side, root, ram, reach, end))
    for pos, power, size in (
        ((-2, -2.5, 2.4), 260, 2.2),
        ((2, -1, 1), 110, 1.8),
        ((0.6, 0.7, 1.8), 190, 1.4),
    ):
        data = bpy.data.lights.new("Softbox", "AREA")
        data.energy = power
        data.shape = "DISK"
        data.size = size
        light = link(scene, "Softbox", data, pos)
        light.rotation_euler = (-light.location).to_track_quat("-Z", "Y").to_euler()
    return {"specimen": coupon, "ink": ink}, moving, tray


def pose_grips(moving, half, frame):
    for side, root, ram, reach, end in moving:
        shift = frame.low if side < 0 else frame.high
        root.location.z = side * half + shift
        length = reach - side * shift
        ram.scale.z = length / reach
        ram.location.z = end - side * length / 2


def camera(scene, s, travel):
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_percentage = 100
    scene.render.resolution_x, scene.render.resolution_y = s.imaging.resolution
    scene.render.fps = s.imaging.fps
    scene.render.use_motion_blur = s.imaging.motion_blur_shutter > 0
    if scene.render.use_motion_blur:
        scene.render.motion_blur_shutter = s.imaging.motion_blur_shutter
    scene.eevee.taa_render_samples = 16
    scene.frame_start, scene.frame_end = 1, s.total_frames
    data = bpy.data.cameras.new("Lab camera")
    data.lens = s.camera.lens_mm
    data.sensor_fit = "VERTICAL"
    data.sensor_height = 24
    data.type = "PERSP"
    full = s.camera.framing == "完整机架"
    center = Vector((0, 0, 0.2 if full else travel / 2))
    az, el = map(radians, (s.camera.azimuth_deg, s.camera.elevation_deg))
    direction = Vector((sin(az) * cos(el), -cos(az) * cos(el), sin(el)))
    # Common framing uses the larger stroke of the whole counterfactual group.
    height = 3.64 if full else 1.82 + travel
    distance = height * data.lens / data.sensor_height
    cam = link(scene, "Lab camera", data, center + direction * distance)
    cam.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam
    return cam
