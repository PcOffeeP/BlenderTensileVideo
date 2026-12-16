"""
4-Layer Decoupled Virtual Tensile Video & Physics Pipeline (`pipeline`).

Layers:
  1. `pipeline.spec`          : ExperimentSpec (physics causes) vs ProductionSpec (timeline/studio/solver) + validators
  2. `pipeline.solvers`       : Pluggable displacement-domain solvers (CalculiX, OpenCourant contract, legacy transitionals)
  3. `pipeline.timeline`      : Director timeline scheduler (PhysicalTrajectory -> RenderTrajectory)
     `pipeline.post_fracture` : Generic energy-budgeted Bullet rigid-body engine + pluggable fracture geometry
  4. `pipeline.studio`        : Mutually exclusive Train/Val studio builders & synchronized randomizer
     `pipeline.render`        : Pure data-driven Blender 5.2.1 runner (strictly zero imports from `pipeline.solvers`)
     `pipeline.verify`        : Physics conservation, ffprobe timestamp, & live-curve sync video verifier
"""

from __future__ import annotations

from typing import Any

_SPEC_EXPORTS = {
    "ApparatusClampSpec",
    "DelamStage",
    "ExperimentSpec",
    "FailureRuleSpec",
    "MaterialSpecimenSpec",
    "MeasuredDeformation",
    "PARAMETER_64_MAP",
    "ProductionSpec",
    "SampleSpec",
    "SolverConfig",
    "StudioCameraSpec",
    "TimelinePlan",
    "ValidationError",
    "audit_isolation_pool_disjointness",
    "experiment_physics_fingerprint",
    "randomize_studio_for_sample",
    "validate_batch_diversity",
    "validate_sample",
}
_PRESET_EXPORTS = {"compose_sample", "list_presets", "load_composition", "load_preset"}
_SOLVER_EXPORTS = {"PhysicalTrajectory", "get_solver", "load_physical_trajectory", "solve_physical_trajectory"}
_TIMELINE_EXPORTS = {
    "RenderTrajectory",
    "compute_spec_digest",
    "compute_trajectory_digest",
    "load_render_trajectory",
    "schedule_render_trajectory",
}
_CLI_EXPORTS = {"merge_render_spec", "render_sample", "run_static_audit", "solve_and_schedule"}
_VERIFY_EXPORTS = {
    "build_downstream_timeline_entry",
    "compose_sync_verification_video",
    "verify_rendered_sample",
    "verify_trajectory_physics",
}

__all__ = sorted(
    _SPEC_EXPORTS
    | _PRESET_EXPORTS
    | _SOLVER_EXPORTS
    | _TIMELINE_EXPORTS
    | _CLI_EXPORTS
    | _VERIFY_EXPORTS
)


def __getattr__(name: str) -> Any:
    if name in _SPEC_EXPORTS:
        from . import spec
        return getattr(spec, name)
    if name in _PRESET_EXPORTS:
        from . import presets
        return getattr(presets, name)
    if name in _SOLVER_EXPORTS:
        from . import solvers
        return getattr(solvers, name)
    if name in _TIMELINE_EXPORTS:
        from . import timeline
        return getattr(timeline, name)
    if name in _CLI_EXPORTS:
        from . import cli
        return getattr(cli, name)
    if name in _VERIFY_EXPORTS:
        from . import verify
        return getattr(verify, name)
    raise AttributeError(f"module 'pipeline' has no attribute {name!r}")
