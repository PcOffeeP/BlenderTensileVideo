"""
Pure data-driven Headless Blender 5.2.1 Runner.

Dispatches strictly by RenderTrajectory `driver_mode` via `ACTOR_DISPATCH` — zero imports from `pipeline.solvers`.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.render.actors import ACTOR_DISPATCH
from pipeline.render.mesh_ops import resolve_preserved_mp4_binding
from pipeline.spec.definitions import SampleSpec
from pipeline.studio.builder import MM_TO_BU, build_isolated_studio, clear_blender_scene
from pipeline.timeline.scheduler import (
    compute_spec_digest,
    compute_trajectory_digest,
    load_curve_csv_rows,
    load_render_trajectory,
    sha256_file,
)


def _encode_png_sequence_to_mp4(frames_dir: Path, out_mp4: Path, fps: int, crf: int) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(fps),
        "-i",
        str(frames_dir / "frame_%04d.png"),
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg encoding failed ({proc.returncode}):\n{proc.stderr[-1200:]}")


def run_blender_render(spec_json: Path, out_dir: Path, *, render_video: bool = False) -> dict[str, Any]:
    import bpy
    from mathutils import Vector

    t0 = time.monotonic()
    spec = SampleSpec.from_json(spec_json)
    pkg = load_render_trajectory(out_dir, spec.sample_id)

    if pkg.driver_mode not in ACTOR_DISPATCH:
        raise ValueError(f"Unsupported RenderTrajectory driver_mode: {pkg.driver_mode!r}")

    scene = clear_blender_scene()
    rig = build_isolated_studio(scene, spec)
    set_frame, checkup_indices, extra_report = ACTOR_DISPATCH[pkg.driver_mode](scene, spec, pkg, rig, out_dir)

    vis_dir = out_dir / "visual_checkups" / spec.sample_id
    vis_dir.mkdir(parents=True, exist_ok=True)
    saved_checkups: list[str] = []
    for idx in checkup_indices:
        set_frame(idx)
        out_png = vis_dir / f"f_{idx:04d}.png"
        scene.render.filepath = str(out_png)
        bpy.ops.render.render(write_still=True)
        saved_checkups.append(str(out_png))

    orig_loc = rig.camera.location.copy()
    orig_rot = rig.camera.rotation_euler.copy()
    orig_lens = rig.camera.data.lens
    macro_z = (
        0.5 * spec.experiment.material_specimen.free_length_mm * MM_TO_BU
        if spec.experiment.apparatus_clamp.clamp_state == "未夹紧"
        else spec.experiment.failure_rule.site_coord_mm * MM_TO_BU
    )
    macro_target = Vector((0.0, 0.0, macro_z))
    set_frame(checkup_indices[2])
    rig.camera.data.lens = 115.0
    rig.camera.location = macro_target + (orig_loc - rig.cam_target) * 0.42
    rig.camera.rotation_euler = (macro_target - rig.camera.location).to_track_quat("-Z", "Y").to_euler()
    macro_png = vis_dir / "closeup_fracture.png"
    scene.render.filepath = str(macro_png)
    bpy.ops.render.render(write_still=True)
    saved_checkups.append(str(macro_png))

    rig.camera.location = orig_loc
    rig.camera.rotation_euler = orig_rot
    rig.camera.data.lens = orig_lens

    mp4_path = None
    mp4_sha256 = None
    traj_digest = compute_trajectory_digest(pkg)
    spec_digest = compute_spec_digest(spec)
    rendered_unique_frames = len(saved_checkups)

    if not render_video:
        mp4_path, mp4_sha256 = resolve_preserved_mp4_binding(
            vis_dir, out_dir, spec.sample_id, traj_digest, spec_digest
        )
    else:
        tmp_frames = out_dir / "_tmp_frames" / spec.sample_id
        if tmp_frames.exists():
            shutil.rmtree(tmp_frames)
        tmp_frames.mkdir(parents=True, exist_ok=True)

        rows = load_curve_csv_rows(pkg.csv_path)
        tl = spec.production.timeline
        fps = tl.fps
        f_load_start = round(tl.load_start_s * fps)
        stationary_from = spec.total_frames
        if spec.experiment.apparatus_clamp.slip_mode != "natural":
            stationary_from = int(pkg.summary["travel_end_frame"])
        if tl.final_separation_s is not None:
            f_sep = round(tl.final_separation_s * fps)
            f_coast_end = f_sep + round((tl.coasting_duration_s + 0.5) * fps) + 45
            if spec.experiment.failure_rule.free_shard_count > 0:
                f_coast_end = max(f_coast_end, f_sep + round(1.8 * fps))
            if f_coast_end < spec.total_frames - 2:
                stationary_from = f_coast_end

        idle_master: Path | None = None
        tail_master: Path | None = None
        unique_count = 0
        for i in range(spec.total_frames):
            dst = tmp_frames / f"frame_{i:04d}.png"
            if i < max(1, f_load_start - 1) and rows[i]["crosshead_disp_mm"] == 0.0:
                if idle_master is None:
                    set_frame(i)
                    scene.render.filepath = str(dst)
                    bpy.ops.render.render(write_still=True)
                    idle_master = dst
                    unique_count += 1
                else:
                    shutil.copyfile(idle_master, dst)
            elif i > stationary_from and abs(rows[i]["crosshead_disp_mm"] - rows[stationary_from]["crosshead_disp_mm"]) < 1e-6:
                if tail_master is None:
                    set_frame(i)
                    scene.render.filepath = str(dst)
                    bpy.ops.render.render(write_still=True)
                    tail_master = dst
                    unique_count += 1
                else:
                    shutil.copyfile(tail_master, dst)
            else:
                set_frame(i)
                scene.render.filepath = str(dst)
                bpy.ops.render.render(write_still=True)
                unique_count += 1

        mp4_out = out_dir / "videos" / f"{spec.sample_id}.mp4"
        _encode_png_sequence_to_mp4(tmp_frames, mp4_out, fps, spec.production.studio.crf_and_noise[0])
        shutil.rmtree(tmp_frames, ignore_errors=True)
        mp4_path = str(mp4_out)
        mp4_sha256 = sha256_file(mp4_out)
        rendered_unique_frames = unique_count

    report = {
        "sample_id": spec.sample_id,
        "driver_mode": pkg.driver_mode,
        "render_seconds": round(time.monotonic() - t0, 3),
        "rendered_unique_frames": rendered_unique_frames,
        "checkup_pngs": saved_checkups,
        "mp4_path": mp4_path,
        "mp4_sha256": mp4_sha256,
        "trajectory_sha256": traj_digest,
        "render_spec_sha256": spec_digest,
        **extra_report,
    }
    (vis_dir / "render_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec-json", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--video", action="store_true")
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    args = parser.parse_args(argv)
    rep = run_blender_render(args.spec_json, args.out_dir, render_video=args.video)
    print(json.dumps(rep, ensure_ascii=False))


if __name__ == "__main__":
    main()
