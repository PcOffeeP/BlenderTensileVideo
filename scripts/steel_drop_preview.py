"""One-off Q235B dual grip loss preview. No training or evaluation export.

Run in background Blender with the solved t1b_a11_sudden directory, then run
the same script in the host Python environment with --sync. See pipeline/README.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.studio.builder import MM_TO_BU, clear_blender_scene
from pipeline.timeline.scheduler import compute_trajectory_digest, load_render_trajectory, sha256_file

SOURCE = "t1b_a11_sudden"
SAMPLE = "t1b_a11_steel_drop"
STOP_MM = 21.5
BULLET_FPS = 100
VIDEO_FPS = 30
FRAMES = 180
UNLOAD = 105
UNLOCK = UNLOAD + 4


def drop_path(ms, embed):
    """Gravity acts only after loss of BOTH axial constraints. Bake a guided box onto a stop."""
    import bpy
    from pipeline.post_fracture.bullet_engine import _add_rigidbody

    scene = clear_blender_scene()
    scene.render.fps = BULLET_FPS
    scene.frame_start = 1
    scene.frame_end = FRAMES - UNLOCK
    length = ms.free_length_mm + 2 * embed
    half = length / 2

    def box(location, dims, kind):
        bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, location * MM_TO_BU))
        obj = bpy.context.object
        obj.dimensions = np.array(dims) * MM_TO_BU
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        rb = _add_rigidbody(scene, obj, kind, collision_shape="BOX")
        rb.collision_margin = 0.00005
        rb.restitution = 0.36
        return obj

    box(-half - STOP_MM - 3, (32, 32, 6), "PASSIVE")
    strip = box(0, (ms.width_mm, ms.thickness_mm, length), "ACTIVE")
    strip.lock_location = (True, True, False)
    strip.lock_rotation = (True, True, True)
    strip.rigid_body.mass = ms.density_kg_m3 * length * ms.area0_mm2 * 1e-9
    strip.rigid_body.linear_damping = 0
    world = scene.rigidbody_world
    world.substeps_per_frame = 40
    world.solver_iterations = 30
    world.point_cache.frame_start, world.point_cache.frame_end = 1, scene.frame_end
    frames = []
    for frame in range(1, scene.frame_end + 1):
        scene.frame_set(frame)
        m = strip.evaluated_get(bpy.context.evaluated_depsgraph_get()).matrix_world
        if not np.allclose(np.array(m)[:3, :3], np.eye(3), atol=1e-6) or m.translation.xy.length > 1e-6:
            raise ValueError("Rigid strip left the axial guide")
        frames.append(-m.translation.z / MM_TO_BU)
    return np.array(frames)


def plan(pkg, path):
    """Retain the solved loading and short recovery. The unloaded head brakes independently."""
    from pipeline.timeline.scheduler import load_curve_csv_rows
    from pipeline.verify import verify_trajectory_physics

    verify_trajectory_physics(pkg)
    spec = pkg.populated_spec
    from pipeline.presets import load_composition
    if (spec.sample_id != SOURCE or spec.experiment != load_composition(SOURCE).experiment
            or spec.experiment.material_specimen.preset_id != "q235_flat_bar"
            or spec.experiment.apparatus_clamp.embed_length_mm != 16
            or spec.pool != "val" or spec.production.timeline.fps != VIDEO_FPS):
        raise ValueError("Expected the Q235B sudden-release reference")
    loss = pkg.summary["unload_frame"]
    onset = pkg.summary["slip_onset_frame"]
    idx = np.arange(FRAMES)
    samples = np.rint(np.interp(idx, [0, UNLOAD - (loss - onset), UNLOAD, UNLOCK],
                                [0, onset, loss, loss + UNLOCK - UNLOAD])).astype(int)
    head = np.minimum(samples, loss + 1)
    drop = np.r_[np.zeros(UNLOCK), path]
    with np.load(pkg.npz_path) as data:
        jaw = data["frame_jaw_disp_mm"][head]
        tip = data["frame_tip_mm"][samples] - drop
    rows = load_curve_csv_rows(pkg.csv_path)
    curve = [dict(rows[k], frame_idx=i, time_sec=round(i / VIDEO_FPS, 6),
                  crosshead_disp_mm=rows[head[i]]["crosshead_disp_mm"]) for i, k in enumerate(samples)]
    gap = jaw - tip - 16
    clear = np.flatnonzero(gap > 0)
    if (not clear.size or clear[0] <= UNLOCK or np.any(gap[clear[0]:] <= 0)
            or np.any(16 + tip[clear[0]:] >= jaw[UNLOAD]) or np.ptp(jaw[UNLOCK:]) > 1e-6
            or abs(jaw[-1] - jaw[UNLOAD]) > 0.3):
        raise ValueError("Top must clear the stationary grip by rigid descent")
    if (abs(path[0]) > 1e-5 or abs(path[-1] - STOP_MM) > 0.01 or max(path) > STOP_MM + 1e-4
            or np.min(path) < -1e-5 or np.ptp(path[-10:]) > 1e-4):
        raise ValueError("Invalid released strip trajectory or stop penetration")
    if curve[UNLOAD - 1]["load_kN"] <= 0 or any(r["load_kN"] for r in curve[UNLOAD:]):
        raise ValueError("The guided descent requires complete unloading")
    for row in curve[int(clear[0]):]:
        row["curve_regime"] = "pulled_out"
    return curve, dict(source_frame=samples, head_frame=head, drop_mm=drop, jaw_mm=jaw, tip_mm=tip,
                       gap_mm=gap, bullet_time_s=np.maximum(0, idx - UNLOCK) / BULLET_FPS)


def fit_guide(rig):
    """Recess the lower housing, pedestal and tray. The housing face is the stop."""
    import bpy
    objects = bpy.data.objects
    old = objects["Val_LowerGrip_WedgeDie_F"].dimensions.z
    depth = (16 + STOP_MM) * MM_TO_BU
    for part in rig.lower_grip.children:
        if "WedgeDie" in part.name:
            part.scale.z *= depth / old
            part.location.z = -depth / 2
        elif "Rim" in part.name or "Socket" in part.name:
            part.location.z *= depth / old
        else:
            part.location.z -= depth - old
    objects["Val_LowerPedestal"].location.z -= depth - .05
    for obj in rig.collection.objects:
        if obj.name.startswith(("Val_Tray", "Val_CatchTray")):
            obj.location.z -= depth
    # Improve contrast on the fixed camera without tinting the steel.
    wall = objects["Val_Backdrop"].active_material
    wall.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (.085, .105, .13, 1)
    # Resolve longitudinal rolling grain at the actual width of the coupon.
    nt = rig.materials["steel"].node_tree
    by_type = {node.type: node for node in nt.nodes}
    by_type["MAPPING"].inputs["Scale"].default_value = (32, 12, 1.65)
    by_type["TEX_NOISE"].inputs["Scale"].default_value = 10
    by_type["TEX_NOISE"].inputs["Detail"].default_value = 3
    grain = by_type["VALTORGB"].color_ramp.elements
    grain[0].color, grain[1].color = (.19, .21, .24, 1), (.52, .55, .58, 1)
    by_type["BSDF_PRINCIPLED"].inputs["Roughness"].default_value = .30
    scuff = {node.type: node for node in rig.materials["scuff"].node_tree.nodes}
    scuff["TEX_WAVE"].inputs["Distortion"].default_value = 4.0
    scuff["VALTORGB"].color_ramp.elements[0].color = (.04, .05, .06, 1)
    scuff["VALTORGB"].color_ramp.elements[1].color = (.18, .19, .21, 1)
    for name in ("Slide_GaugeLow", "Slide_GaugeHigh"):
        objects[name].scale.z = 2
    rig.materials["ink_dark"].node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (
        .012, .015, .018, 1
    )


def render(pkg, out, check_only):
    import bpy
    import shutil
    from pipeline.render.actors import setup_rigid_slide_actor
    from pipeline.render.runner import _encode_png_sequence_to_mp4
    from pipeline.studio.builder import build_isolated_studio
    from pipeline.timeline.scheduler import write_curve_csv

    spec = pkg.populated_spec
    path = drop_path(spec.experiment.material_specimen, 16)
    curve, state = plan(pkg, path)
    scene = clear_blender_scene()
    studio = replace(spec.production.studio, offset_xy=(0, -.155), elevation_deg=1.5, azimuth_deg=-13.5)
    setup = replace(spec, production=replace(spec.production, studio=studio))
    rig = build_isolated_studio(scene, setup)
    rig.camera.location = rig.cam_target + (rig.camera.location - rig.cam_target) * 1.075
    pose, _, _ = setup_rigid_slide_actor(scene, setup, pkg, rig, out)
    fit_guide(rig)
    objects = bpy.data.objects
    bar, band, low, high = (objects[name] for name in
                            ("Slide_Coupon", "Slide_JawScuffBand", "Slide_GaugeLow", "Slide_GaugeHigh"))
    dies = [(o, o.location.y) for root in (rig.lower_grip, rig.upper_grip) for o in root.children
            if any(name in o.name for name in ("WedgeDie", "Rim", "Socket"))]
    # No topology changes, only nodal motion and rigid translation.
    adj = {}
    for edge in bar.data.edges:
        a, b = edge.vertices
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    visited, stack = set(), [next(iter(adj))]
    while stack:
        vertex = stack.pop()
        if vertex not in visited:
            visited.add(vertex)
            stack.extend(adj[vertex] - visited)
    if len(visited) != len(adj):
        raise ValueError("Disconnected specimen shell")
    frames = out / ("check" if check_only else "frames")
    frames.mkdir(exist_ok=True)
    clear = int(np.flatnonzero(state["gap_mm"] > 0)[0])
    records = []
    last = None
    for i, frame in enumerate(state["source_frame"]):
        pose(int(frame))
        if i > UNLOAD + 1:
            rig.upper_grip.location.z, rig.upper_rod.location.z = stopped
        elif i == UNLOAD + 1:
            stopped = rig.upper_grip.location.z, rig.upper_rod.location.z
        for die, y0 in dies:
            release = UNLOCK if die.parent == rig.lower_grip else UNLOAD
            die.location.y = y0 + np.sign(y0) * (0.25 * MM_TO_BU if i >= release else 0)
        dz = state["drop_mm"][i] * MM_TO_BU
        bar.location.z = -dz
        for obj in (band, low, high):
            obj.location.z -= dz
        bpy.context.view_layer.update()
        records.append(measure(objects, bar, band, low, high))
        if check_only and i not in (0, UNLOAD, UNLOCK + 4, clear, FRAMES - 1):
            continue
        png = frames / f"frame_{i:04d}.png"
        key = (int(frame), round(dz, 10))
        if key == last:
            shutil.copyfile(frames / f"frame_{i-1:04d}.png", png)
        else:
            scene.render.filepath = str(png)
            bpy.ops.render.render(write_still=True)
        last = key
    audit(records, state)
    if check_only:
        return
    np.savez(out / "motion.npz", **state, measured_mm=np.array(records))
    write_curve_csv(out / f"{SAMPLE}.csv", curve)
    _encode_png_sequence_to_mp4(frames, out / f"{SAMPLE}.mp4", VIDEO_FPS, studio.crf_and_noise[0])
    (out / "render.json").write_text(json.dumps(binding(pkg, out), indent=2))


def binding(pkg, out):
    return {"source_sha256": compute_trajectory_digest(pkg),
            "sha256": {name: sha256_file(out / name)
                       for name in ("motion.npz", f"{SAMPLE}.csv", f"{SAMPLE}.mp4")}}


def measure(objects, bar, band, low, high):
    import bpy
    dg = bpy.context.evaluated_depsgraph_get()

    def xyz(obj):
        obj = obj.evaluated_get(dg)
        buf = np.empty(3 * len(obj.data.vertices), dtype="f")
        obj.data.vertices.foreach_get("co", buf)
        return (buf.reshape(-1, 3) @ np.asarray(obj.matrix_world.to_3x3()).T
                + np.asarray(obj.matrix_world.translation)) / MM_TO_BU

    v = xyz(bar)
    if np.min(np.diff(v[:, 2].reshape(-1, 45)[:, 0])) <= 0:
        raise ValueError("Folded specimen mesh")
    parts = np.vstack([v, xyz(band)])

    def die(side, member):
        return xyz(objects[f"Val_{side}Grip_{member}"])

    ygap = min(min(parts[:, 1].min() - die(side, "WedgeDie_F")[:, 1].max(),
                   die(side, "WedgeDie_B")[:, 1].min() - parts[:, 1].max())
               for side in ("Upper", "Lower"))
    if (xyz(low)[:, 2].min() <= die("Lower", "WedgeDie_F")[:, 2].max()
            or xyz(high)[:, 2].max() >= die("Upper", "WedgeDie_F")[:, 2].min()):
        raise ValueError("Gauge ink enters the jaws")
    if xyz(objects["Val_LowerPedestal"])[:, 2].max() < die("Lower", "Collar")[:, 2].min():
        raise ValueError("Detached lower support")
    floor = max(die("Lower", "HydHousing")[:, 2].max(), xyz(objects["Val_LowerPedestal"])[:, 2].max(),
                xyz(objects["Val_CatchTrayFloor"])[:, 2].max())
    cap = die("Upper", "HydHousing")[:, 2].min() - parts[:, 2].max()
    return [v[:, 2].max(), v[:, 2].min(), xyz(low)[:, 2].mean(), xyz(high)[:, 2].mean(),
            die("Upper", "WedgeDie_F")[:, 2].min(), die("Lower", "WedgeDie_F")[:, 2].max(),
            ygap, parts[:, 2].min() - floor, cap]


def audit(records, state):
    tip, bottom, low, high, upper, lower, normal, stop, cap = np.array(records).T
    if not (normal.min() > 0 and stop.min() > -1e-4 and abs(stop[-1]) < 1e-4 and cap.min() > 0):
        raise ValueError(f"Bad guide clearance {normal.min()}, {stop.min()}, {stop[-1]}, {cap.min()}")
    if not (np.allclose(upper - tip, state["gap_mm"], atol=1e-4, rtol=0)
            and np.allclose(upper - 55, state["jaw_mm"], atol=1e-4, rtol=0)
            and np.allclose(lower, -55, atol=1e-4, rtol=0)
            and np.allclose(-71 - bottom, state["drop_mm"], atol=1e-4, rtol=0)):
        raise ValueError("Grip positions disagree with the actual mesh")
    for z in (tip, low, high):
        if not np.allclose(z[UNLOCK:] + state["drop_mm"][UNLOCK:], z[UNLOCK], atol=1e-4, rtol=0):
            raise ValueError("The whole specimen and both marks must descend as one body")
    print("Final gap, guide clearance, min stop distance:", upper[-1]-tip[-1], normal.min(), stop.min())


def sync(pkg, out):
    """Check that the two clips share the measured clock. Keep all records local to the preview."""
    import subprocess
    from pipeline.verify import compose_sync_verification_video, probe_mp4_stream

    report = binding(pkg, out)
    if json.loads((out / "render.json").read_text()) != report:
        raise ValueError("Mismatched steel preview inputs")
    with np.load(out / "motion.npz") as motion:
        _, state = plan(pkg, motion["drop_mm"][UNLOCK:])
        for key, values in state.items():
            if not np.array_equal(motion[key], values):
                raise ValueError(f"Inconsistent motion channel {key}")
        measured = motion["measured_mm"]
        audit(measured, state)
    spec = replace(pkg.populated_spec, title_zh="金属双端失压预览 · 上夹牵引与标距变化")
    video = out / f"{SAMPLE}.mp4"
    curves = out / f"{SAMPLE}_sync_verify.mp4"
    compose_sync_verification_video(spec, video, out / f"{SAMPLE}.csv", curves)
    for clip, width in ((video, 960), (curves, 1600)):
        stream = probe_mp4_stream(clip)
        if ((stream["width"], stream["height"], stream["nb_frames"]) != (width, 720, FRAMES)
                or not np.allclose(stream["pts_table"], np.arange(FRAMES)/VIDEO_FPS, atol=1e-6, rtol=0)):
            raise ValueError(f"Bad video dimensions or timestamps: {clip}")
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(clip), "-f", "null", "-"], check=True)
    report["sha256"][curves.name] = sha256_file(curves)
    onset = int(np.flatnonzero(state["source_frame"] >= pkg.summary["slip_onset_frame"])[0])
    clear = int(np.flatnonzero(state["gap_mm"] > 0)[0])
    # A change in the sign of velocity brackets contact between video samples.
    rebound = int(np.flatnonzero(np.diff(state["drop_mm"]) < -0.01)[0])
    report.update(
        sample_id=SAMPLE, source=SOURCE, source_seed=spec.seed, scope="独立动作预览，未收录",
        user_visual="待确认", user_labels="待确认", fps=VIDEO_FPS, frames=FRAMES,
        expected_labels=dict(material="金属", outcome="未呈现破坏", mechanism="不适用", site="不适用",
                             clamp="未夹紧", camera="无"),
        assumptions="Q235B 钢板。上夹牵引消失后停机，下夹另行失压，留有导向槽。下滑阶段采用轴向刚体重力与槽底碰撞。",
        limits="下夹失压由作者设定。两阶段独立，忽略导向摩擦，恢复系数未经标定。曲线仅示上夹牵引、横梁和标距，不含槽底碰撞力。",
        slip_onset_frame=onset, unload_frame=UNLOAD, head_stop_frame=UNLOAD+1, lower_unlock_frame=UNLOCK,
        upper_exit_frame=clear, first_rebound_sample=rebound, gravity_samples_per_s=BULLET_FPS,
        upper_tip_recovery_mm=float(state["tip_mm"][UNLOAD-1] - state["tip_mm"][UNLOCK]),
        rigid_descent_mm=float(state["drop_mm"][-1]), final_clearance_mm=float(state["gap_mm"][-1]),
        min_normal_gap_mm=float(measured[:, 6].min()), min_stop_clearance_mm=float(measured[:, 7].min()),
        min_upper_cap_clearance_mm=float(measured[:, 8].min()),
        mark_spacing_change_during_drop_mm=float(np.ptp(measured[UNLOCK:, 3] - measured[UNLOCK:, 2])),
    )
    (out / f"{SAMPLE}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else None)
    pkg = load_render_trajectory(args.source.resolve(), SOURCE)
    out = args.out_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    if args.sync:
        sync(pkg, out)
    else:
        render(pkg, out, args.check_only)


if __name__ == "__main__":
    main()
