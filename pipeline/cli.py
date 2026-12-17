"""
Stage-separated CLI & subprocess Blender launcher for the 4-layer decoupled tensile pipeline.

Stages:
  - `python3 -m pipeline presets`      : List all Experiment/Production presets & compositions
  - `python3 -m pipeline audit`        : Static 64-parameter map, Train/Val isolation & anti-reskin batch diversity audit
  - `python3 -m pipeline compose ...`  : Assemble & validate a decoupled SampleSpec JSON
  - `python3 -m pipeline solve ...`    : Run displacement-domain physics solver (+ director timeline schedule unless --physical-only)
  - `python3 -m pipeline schedule ...` : Re-schedule an existing PhysicalTrajectory onto a new TimelinePlan without re-solving physics
  - `python3 -m pipeline render ...`   : Run pure data-driven headless Blender 5.2.1 (+ generic Bullet RB)
  - `python3 -m pipeline sync-video`   : Compose 1600x720 live-curve sync MP4 & run full verification
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

from pipeline.presets import _deep_merge, compose_sample, list_presets, load_composition
from pipeline.solvers import load_physical_trajectory, solve_physical_trajectory
from pipeline.spec.definitions import (
    PARAMETER_64_MAP,
    SampleSpec,
    experiment_physics_fingerprint,
    resolve_spec_path,
)
from pipeline.spec.validator import (
    ValidationError,
    audit_isolation_pool_disjointness,
    validate_batch_diversity,
    validate_sample,
)
from pipeline.timeline import (
    RenderTrajectory,
    load_render_trajectory,
    schedule_render_trajectory,
)
from pipeline.verify import (
    compose_sync_verification_video,
    verify_rendered_sample,
    verify_trajectory_physics,
)

BLENDER_BIN = Path(os.environ.get("BLENDER_BIN", "/Applications/Blender.app/Contents/MacOS/Blender"))
RUNNER_SCRIPT = Path(__file__).resolve().parent / "render" / "runner.py"


def solve_and_schedule(
    spec: SampleSpec,
    out_dir: Path,
    *,
    force_rerun: bool = False,
    plot_checkup: bool = True,
) -> RenderTrajectory:
    """Two-stage convenience helper: displacement-domain physics solve -> director timeline schedule."""
    phys = solve_physical_trajectory(spec, out_dir, force_rerun=force_rerun)
    return schedule_render_trajectory(spec, phys, out_dir, plot_checkup=plot_checkup)


def merge_render_spec(requested_spec: SampleSpec, pkg: RenderTrajectory) -> SampleSpec:
    """
    Propagate visual studio/camera overrides into rendering while rejecting changes to
    physical ExperimentSpec, TimelinePlan, SolverConfig, or seed that require re-solve/re-schedule.
    """
    solved = pkg.populated_spec
    physics_or_timeline_changed = (
        requested_spec.sample_id != solved.sample_id
        or requested_spec.track != solved.track
        or requested_spec.pool != solved.pool
        or requested_spec.archetype != solved.archetype
        or requested_spec.variant != solved.variant
        or requested_spec.pair_group_id != solved.pair_group_id
        or requested_spec.seed != solved.seed
        or requested_spec.experiment != solved.experiment
        or requested_spec.production.timeline != solved.production.timeline
        or requested_spec.production.solver != solved.production.solver
    )
    if physics_or_timeline_changed:
        raise ValidationError(
            f"Sample identity, experiment, timeline, solver, or seed changed relative to RenderTrajectory for {solved.sample_id!r}; "
            "re-run `solve` or `schedule` before `render` / `sync-video`."
        )
    expected_exp_sha = experiment_physics_fingerprint(requested_spec.experiment)
    recorded_exp_sha = pkg.summary.get("experiment_sha256")
    if recorded_exp_sha != expected_exp_sha:
        raise ValidationError(
            f"RenderTrajectory experiment_sha256 ({recorded_exp_sha!r}) does not match current "
            f"experiment fingerprint ({expected_exp_sha!r}) for {solved.sample_id!r}; "
            "re-run `solve` or `schedule` before `render` / `sync-video`."
        )

    effective = replace(
        solved,
        title_zh=requested_spec.title_zh,
        production=replace(solved.production, studio=requested_spec.production.studio),
    )
    validate_sample(effective, allow_populated_d2_d6=True)
    return effective


def render_sample(
    spec: SampleSpec,
    pkg: RenderTrajectory,
    out_dir: Path,
    *,
    render_video: bool = False,
    blender_bin: Path | None = None,
) -> dict[str, Any]:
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
    if len(PARAMETER_64_MAP) != 64:
        raise AssertionError(f"Expected 64 mapped parameters (A1-J8), got {len(PARAMETER_64_MAP)}")
    disjoint = audit_isolation_pool_disjointness()
    presets = list_presets()
    specs: list[SampleSpec] = []
    for comp_id in presets["compositions"]:
        spec = load_composition(comp_id)
        validate_sample(spec)
        for code, dotted in PARAMETER_64_MAP.items():
            resolve_spec_path(spec, dotted)
        specs.append(spec)
    diversity = validate_batch_diversity(specs)
    return {
        "ok": True,
        "mapped_parameter_count": len(PARAMETER_64_MAP),
        "isolation_pools": disjoint,
        "presets": presets,
        "validated_compositions": [s.sample_id for s in specs],
        "unique_train_physics": diversity["unique_train_physics"],
    }


def _resolve_spec_from_args(args: argparse.Namespace) -> SampleSpec:
    overrides = json.loads(args.overrides) if getattr(args, "overrides", None) else None
    allow_d2_d6 = getattr(args, "command", None) in ("render", "sync-video")
    if getattr(args, "spec_json", None):
        raw_dict = json.loads(Path(args.spec_json).read_text(encoding="utf-8"))
        if overrides:
            raw_dict = _deep_merge(raw_dict, overrides)
        spec = SampleSpec.from_dict(raw_dict)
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
        failure_rule=args.failure_rule,
        timeline=args.timeline,
        studio=args.studio,
        solver=args.solver,
        overrides=overrides,
        randomize_studio=bool(getattr(args, "randomize_studio", False)),
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python3 -m pipeline", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("presets", help="List all Experiment/Production presets and compositions")
    sub.add_parser("audit", help="Run 64-parameter, isolation, and anti-reskin batch diversity audit")

    p_comp = sub.add_parser("compose", help="Assemble a decoupled Experiment+Production SampleSpec JSON")
    p_comp.add_argument("--composition")
    p_comp.add_argument("--sample-id")
    p_comp.add_argument("--title", default="Custom Decoupled Sample")
    p_comp.add_argument("--track", choices=("1A", "1B", "2"), default="1B")
    p_comp.add_argument("--archetype", default="A07")
    p_comp.add_argument("--seed", type=int, default=900000100)
    p_comp.add_argument("--material-specimen")
    p_comp.add_argument("--apparatus-clamp")
    p_comp.add_argument("--failure-rule")
    p_comp.add_argument("--timeline")
    p_comp.add_argument("--studio")
    p_comp.add_argument("--solver")
    p_comp.add_argument("--randomize-studio", action="store_true")
    p_comp.add_argument("--overrides")
    p_comp.add_argument("--out-json", type=Path, required=True)

    p_solve = sub.add_parser("solve", help="Run displacement-domain physics solver (+ timeline schedule)")
    p_solve.add_argument("--composition")
    p_solve.add_argument("--spec-json")
    p_solve.add_argument("--overrides")
    p_solve.add_argument("--out-dir", type=Path, required=True)
    p_solve.add_argument("--force-rerun", action="store_true")
    p_solve.add_argument("--physical-only", action="store_true")
    p_solve.add_argument("--no-plot", action="store_true")

    p_sched = sub.add_parser("schedule", help="Schedule an existing PhysicalTrajectory onto a new TimelinePlan")
    p_sched.add_argument("--composition")
    p_sched.add_argument("--spec-json")
    p_sched.add_argument("--overrides")
    p_sched.add_argument("--out-dir", type=Path, required=True)
    p_sched.add_argument("--no-plot", action="store_true")

    p_rend = sub.add_parser("render", help="Render checkups / full MP4 from RenderTrajectory in Blender")
    p_rend.add_argument("--composition")
    p_rend.add_argument("--spec-json")
    p_rend.add_argument("--overrides")
    p_rend.add_argument("--out-dir", type=Path, required=True)
    p_rend.add_argument("--video", action="store_true")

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
        phys = solve_physical_trajectory(spec, args.out_dir, force_rerun=args.force_rerun)
        if args.physical_only:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "sample_id": phys.sample_id,
                        "backend": phys.backend,
                        "driver_mode": phys.driver_mode,
                        "num_steps": phys.num_steps,
                        "peak_load_kN": round(phys.peak_load_kN, 6),
                        "npz_path": str(phys.npz_path),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        pkg = schedule_render_trajectory(spec, phys, args.out_dir, plot_checkup=not args.no_plot)
        p_chk = verify_trajectory_physics(pkg)
        print(
            json.dumps(
                {
                    "ok": True,
                    "sample_id": pkg.sample_id,
                    "provenance": pkg.provenance,
                    "driver_mode": pkg.driver_mode,
                    "csv_path": str(pkg.csv_path),
                    "npz_path": str(pkg.npz_path),
                    "checkup_png": str(pkg.checkup_png_path) if pkg.checkup_png_path else None,
                    "summary": pkg.summary,
                    "physics_check": p_chk,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "schedule":
        spec = _resolve_spec_from_args(args)
        phys = load_physical_trajectory(args.out_dir, spec.sample_id)
        pkg = schedule_render_trajectory(spec, phys, args.out_dir, plot_checkup=not args.no_plot)
        p_chk = verify_trajectory_physics(pkg)
        print(
            json.dumps(
                {
                    "ok": True,
                    "sample_id": pkg.sample_id,
                    "driver_mode": pkg.driver_mode,
                    "csv_path": str(pkg.csv_path),
                    "npz_path": str(pkg.npz_path),
                    "physics_check": p_chk,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "render":
        spec = _resolve_spec_from_args(args)
        pkg = load_render_trajectory(args.out_dir, spec.sample_id)
        effective_spec = merge_render_spec(spec, pkg)
        rep = render_sample(spec, pkg, args.out_dir, render_video=args.video)
        ver = verify_rendered_sample(pkg, args.out_dir, require_video=args.video, render_spec=effective_spec)
        print(json.dumps({"ok": True, "render": rep, "verification": ver}, ensure_ascii=False, indent=2))
        return

    if args.command == "sync-video":
        spec = _resolve_spec_from_args(args)
        pkg = load_render_trajectory(args.out_dir, spec.sample_id)
        effective_spec = merge_render_spec(spec, pkg)
        verify_rendered_sample(pkg, args.out_dir, require_video=True, render_spec=effective_spec, check_sync_video=False)
        pure_mp4 = args.out_dir / "videos" / f"{effective_spec.sample_id}.mp4"
        sync_mp4 = args.out_dir / "videos" / f"{effective_spec.sample_id}_sync_verify.mp4"
        strip_jpg = args.out_dir / "videos" / f"{effective_spec.sample_id}_decoded_strip.jpg"
        comp_rep = compose_sync_verification_video(effective_spec, pure_mp4, pkg.csv_path, sync_mp4, decoded_strip_jpg=strip_jpg)
        ver = verify_rendered_sample(pkg, args.out_dir, require_video=True, render_spec=effective_spec, check_sync_video=True)
        print(json.dumps({"ok": True, "sync": comp_rep, "verification": ver}, ensure_ascii=False, indent=2))
        return
