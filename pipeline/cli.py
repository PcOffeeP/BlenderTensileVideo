"""
Stage-separated CLI & subprocess Blender launcher for the composable virtual tensile pipeline.

Stages can be invoked independently:
  - `python3 -m pipeline presets`     : List all atomic 5-block presets & compositions
  - `python3 -m pipeline compose ...` : Assemble & validate a 5-block sample recipe JSON
  - `python3 -m pipeline solve ...`   : Run physics solver (CalculiX 3D / Contact-Laminate / Track 2 remap) WITHOUT Blender
  - `python3 -m pipeline render ...`  : Run headless Blender 5.2.1 (+ Bullet RB) from an existing TrajectoryPackage
  - `python3 -m pipeline sync-video`  : Compose 1600x720 side-by-side live-curve MP4 & run full verification
  - `python3 -m pipeline audit`       : Static 64-parameter coverage, preset validation, & Train/Val isolation audit
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from pipeline.blocks.definitions import PARAMETER_64_MAP, ComposedSampleSpec, MeasuredDeformation
from pipeline.blocks.validator import ValidationError, audit_isolation_pool_disjointness, validate_sample
from pipeline.presets import _deep_merge, compose_sample, list_presets, load_composition
from pipeline.renderer.sync_composer import compose_sync_verification_video
from pipeline.renderer.verify import verify_rendered_sample, verify_trajectory_physics
from pipeline.solvers import solve_trajectory
from pipeline.trajectories.package import TrajectoryPackage, load_trajectory_package

BLENDER_BIN = Path(os.environ.get("BLENDER_BIN", "/Applications/Blender.app/Contents/MacOS/Blender"))
RUNNER_SCRIPT = Path(__file__).resolve().parent / "renderer" / "blender_runner.py"


def merge_render_spec(requested_spec: ComposedSampleSpec, pkg: TrajectoryPackage) -> ComposedSampleSpec:
    """
    Propagate studio/camera/imaging overrides into rendering while rejecting physics or FPS changes
    that have not been re-solved into `pkg`.
    """
    solved = pkg.populated_spec
    if (
        requested_spec.loading_timeline.basis_physics_seed is not None
        and requested_spec.loading_timeline.basis_physics_seed != solved.loading_timeline.basis_physics_seed
    ):
        raise ValidationError("Track 2 basis_physics_seed mismatch relative to solved TrajectoryPackage")
    empty_md = MeasuredDeformation()
    req_lt = replace(requested_spec.loading_timeline, measured_deformation=empty_md, basis_physics_seed=None)
    sol_lt = replace(solved.loading_timeline, measured_deformation=empty_md, basis_physics_seed=None)
    # For Track 2 remapped packages, ONLY delam_stages trigger_s were remapped from basis;
    # all physical DelamStage parameters (stiffness_drop_frac, wedge_angle_deg, peeled_outer_tows, eject_early_slivers)
    # must match `solved` or trigger a re-solve error!
    req_fp = requested_spec.failure_post
    sol_fp = solved.failure_post
    if solved.track == "2" and len(req_fp.delam_stages) == len(sol_fp.delam_stages):
        req_fp = replace(
            req_fp,
            delam_stages=tuple(
                replace(rq_st, trigger_s=sol_st.trigger_s)
                for rq_st, sol_st in zip(req_fp.delam_stages, sol_fp.delam_stages)
            ),
        )

    physics_changed = (
        requested_spec.sample_id != solved.sample_id
        or requested_spec.track != solved.track
        or requested_spec.pool != solved.pool
        or requested_spec.seed != solved.seed
        or requested_spec.material_specimen != solved.material_specimen
        or replace(requested_spec.apparatus_clamp, machine_asset_id=solved.apparatus_clamp.machine_asset_id, grip_asset_id=solved.apparatus_clamp.grip_asset_id, machine_type=solved.apparatus_clamp.machine_type, grip_type=solved.apparatus_clamp.grip_type)
        != solved.apparatus_clamp
        or req_lt != sol_lt
        or req_fp != sol_fp
        or requested_spec.studio_camera_imaging.fps != solved.studio_camera_imaging.fps
    )
    if physics_changed:
        raise ValidationError(
            f"Physics, timeline, seed, or FPS changed relative to solved TrajectoryPackage for {solved.sample_id!r}; "
            "re-run `solve` before `render` or `sync-video`."
        )

    effective_apparatus = replace(
        solved.apparatus_clamp,
        machine_type=requested_spec.apparatus_clamp.machine_type,
        grip_type=requested_spec.apparatus_clamp.grip_type,
        machine_asset_id=requested_spec.apparatus_clamp.machine_asset_id,
        grip_asset_id=requested_spec.apparatus_clamp.grip_asset_id,
    )
    effective = replace(
        solved,
        title_zh=requested_spec.title_zh,
        apparatus_clamp=effective_apparatus,
        studio_camera_imaging=requested_spec.studio_camera_imaging,
    )
    validate_sample(effective, allow_populated_d2_d6=True)
    return effective


def render_sample(
    spec: ComposedSampleSpec,
    pkg: TrajectoryPackage,
    out_dir: Path,
    *,
    render_video: bool = False,
    blender_bin: Path | None = None,
) -> dict[str, Any]:
    """Launch headless Blender 5.2.1 subprocess driven by merged effective spec + TrajectoryPackage."""
    resolved_bin = blender_bin or BLENDER_BIN
    if not resolved_bin.is_file():
        raise RuntimeError(f"Blender binary not found at {resolved_bin}")
    effective_spec = merge_render_spec(spec, pkg)
    spec_path = out_dir / "specs" / f"{effective_spec.sample_id}.composed.json"
    effective_spec.to_json(spec_path)

    cmd = [
        str(resolved_bin),
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        str(RUNNER_SCRIPT),
        "--",
        "--spec-json",
        str(spec_path),
        "--out-dir",
        str(out_dir),
    ]
    if render_video:
        cmd.append("--video")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Blender render failed ({proc.returncode}):\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}")

    report_path = out_dir / "visual_checkups" / effective_spec.sample_id / "render_report.json"
    return json.loads(report_path.read_text(encoding="utf-8"))


def run_static_audit() -> dict[str, Any]:
    """Verify 64-parameter mapping, Train/Val pool disjointness, and all registered compositions."""
    if len(PARAMETER_64_MAP) != 64:
        raise AssertionError(f"Expected 64 mapped parameters (A1-J8), got {len(PARAMETER_64_MAP)}")
    disjoint = audit_isolation_pool_disjointness()
    presets = list_presets()
    validated_compositions: list[str] = []
    for comp_id in presets["compositions"]:
        spec = load_composition(comp_id)
        validate_sample(spec)
        validated_compositions.append(spec.sample_id)
    return {
        "ok": True,
        "mapped_parameter_count": len(PARAMETER_64_MAP),
        "isolation_pools": disjoint,
        "presets": presets,
        "validated_compositions": validated_compositions,
    }


def _resolve_spec_from_args(args: argparse.Namespace) -> ComposedSampleSpec:
    overrides = json.loads(args.overrides) if getattr(args, "overrides", None) else None
    allow_d2_d6 = getattr(args, "command", None) in ("render", "sync-video")
    if getattr(args, "spec_json", None):
        raw_dict = json.loads(Path(args.spec_json).read_text(encoding="utf-8"))
        if overrides:
            raw_dict = _deep_merge(raw_dict, overrides)
        spec = ComposedSampleSpec.from_dict(raw_dict)
        validate_sample(spec, allow_populated_d2_d6=allow_d2_d6)
        return spec
    if getattr(args, "composition", None):
        return load_composition(args.composition, overrides=overrides)
    return compose_sample(
        sample_id=args.sample_id,
        title_zh=args.title,
        track=args.track,
        archetype=args.archetype,
        seed=args.seed,
        material_specimen=args.material_specimen,
        apparatus_clamp=args.apparatus_clamp,
        loading_timeline=args.loading_timeline,
        failure_post=args.failure_post,
        studio_camera_imaging=args.studio_camera_imaging,
        overrides=overrides,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python3 -m pipeline", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("presets", help="List all atomic 5-block presets and compositions")
    sub.add_parser("audit", help="Run static 64-parameter, preset, and Train/Val isolation audit")

    p_comp = sub.add_parser("compose", help="Assemble 5 blocks into a validated JSON spec")
    p_comp.add_argument("--composition", help="Pre-registered composition ID")
    p_comp.add_argument("--sample-id")
    p_comp.add_argument("--title", default="Custom Composed Sample")
    p_comp.add_argument("--track", choices=("1A", "1B", "2"), default="1B")
    p_comp.add_argument("--archetype", default="A07")
    p_comp.add_argument("--seed", type=int, default=900000100)
    p_comp.add_argument("--material-specimen")
    p_comp.add_argument("--apparatus-clamp")
    p_comp.add_argument("--loading-timeline")
    p_comp.add_argument("--failure-post")
    p_comp.add_argument("--studio-camera-imaging")
    p_comp.add_argument("--overrides", help="JSON dict of block overrides")
    p_comp.add_argument("--out-json", type=Path, required=True)

    p_solve = sub.add_parser("solve", help="Run physics solver -> TrajectoryPackage (no Blender needed)")
    p_solve.add_argument("--composition")
    p_solve.add_argument("--spec-json")
    p_solve.add_argument("--overrides")
    p_solve.add_argument("--out-dir", type=Path, required=True)
    p_solve.add_argument("--force-rerun", action="store_true")
    p_solve.add_argument("--no-plot", action="store_true")

    p_rend = sub.add_parser("render", help="Render checkups / full MP4 from solved TrajectoryPackage in Blender")
    p_rend.add_argument("--composition")
    p_rend.add_argument("--spec-json")
    p_rend.add_argument("--overrides")
    p_rend.add_argument("--out-dir", type=Path, required=True)
    p_rend.add_argument("--video", action="store_true", help="Render full H.264 MP4 sequence")

    p_sync = sub.add_parser("sync-video", help="Compose 1600x720 live-curve sync MP4 and verify all gates")
    p_sync.add_argument("--composition")
    p_sync.add_argument("--spec-json")
    p_sync.add_argument("--overrides")
    p_sync.add_argument("--out-dir", type=Path, required=True)

    args = parser.parse_args(argv)

    if args.command == "presets":
        print(json.dumps(list_presets(), ensure_ascii=False, indent=2))
        return

    if args.command == "audit":
        print(json.dumps(run_static_audit(), ensure_ascii=False, indent=2))
        return

    if args.command == "compose":
        spec = _resolve_spec_from_args(args)
        spec.to_json(args.out_json)
        print(json.dumps({"ok": True, "sample_id": spec.sample_id, "out_json": str(args.out_json)}, ensure_ascii=False))
        return

    if args.command == "solve":
        spec = _resolve_spec_from_args(args)
        pkg = solve_trajectory(
            spec,
            args.out_dir,
            force_rerun=args.force_rerun,
            plot_checkup=not args.no_plot,
        )
        phys = verify_trajectory_physics(pkg)
        print(
            json.dumps(
                {
                    "ok": True,
                    "sample_id": pkg.sample_id,
                    "provenance": pkg.provenance,
                    "csv_path": str(pkg.csv_path),
                    "npz_path": str(pkg.npz_path),
                    "checkup_png": str(pkg.checkup_png_path) if pkg.checkup_png_path else None,
                    "summary": pkg.summary,
                    "physics_check": phys,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "render":
        spec = _resolve_spec_from_args(args)
        pkg = load_trajectory_package(args.out_dir, spec.sample_id)
        effective_spec = merge_render_spec(spec, pkg)
        rep = render_sample(spec, pkg, args.out_dir, render_video=args.video)
        ver = verify_rendered_sample(pkg, args.out_dir, require_video=args.video, render_spec=effective_spec)
        print(json.dumps({"ok": True, "render": rep, "verification": ver}, ensure_ascii=False, indent=2))
        return

    if args.command == "sync-video":
        spec = _resolve_spec_from_args(args)
        pkg = load_trajectory_package(args.out_dir, spec.sample_id)
        effective_spec = merge_render_spec(spec, pkg)
        # Pre-check primary MP4 + trajectory/spec hashes BEFORE piping frames (do not validate old sync MP4 about to be replaced)
        verify_rendered_sample(
            pkg,
            args.out_dir,
            require_video=True,
            render_spec=effective_spec,
            check_sync_video=False,
        )
        pure_mp4 = args.out_dir / "videos" / f"{effective_spec.sample_id}.mp4"
        sync_mp4 = args.out_dir / "videos" / f"{effective_spec.sample_id}_sync_verify.mp4"
        strip_jpg = args.out_dir / "videos" / f"{effective_spec.sample_id}_decoded_strip.jpg"
        comp_rep = compose_sync_verification_video(
            effective_spec,
            pure_mp4,
            pkg.csv_path,
            sync_mp4,
            decoded_strip_jpg=strip_jpg,
        )
        ver = verify_rendered_sample(
            pkg,
            args.out_dir,
            require_video=True,
            render_spec=effective_spec,
            check_sync_video=True,
        )
        print(json.dumps({"ok": True, "sync": comp_rep, "verification": ver}, ensure_ascii=False, indent=2))
        return
