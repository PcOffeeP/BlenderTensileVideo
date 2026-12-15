"""
Composable Virtual Tensile Video Pipeline (`pipeline`).

Uses PEP 562 lazy attribute loading so stdlib-only submodules (such as legacy
`python3 -S -m pipeline.gates.anti_leakage`) can import `pipeline` without requiring NumPy at package init.
"""

from __future__ import annotations

from typing import Any

_BLOCK_EXPORTS = {
    "PARAMETER_64_MAP",
    "ApparatusClampBlock",
    "ComposedSampleSpec",
    "DelamStage",
    "FailurePostBlock",
    "LoadingTimelineBlock",
    "MaterialSpecimenBlock",
    "MeasuredDeformation",
    "StudioCameraImagingBlock",
    "ValidationError",
    "audit_isolation_pool_disjointness",
    "validate_sample",
}
_PRESET_EXPORTS = {"compose_sample", "list_presets", "load_block_preset", "load_composition"}
_CLI_EXPORTS = {"merge_render_spec", "render_sample", "run_static_audit"}
_SOLVER_EXPORTS = {"solve_trajectory"}
_TRAJ_EXPORTS = {
    "TrajectoryPackage",
    "compute_spec_digest",
    "compute_trajectory_digest",
    "load_trajectory_package",
    "remap_basis_trajectory",
}
_RENDER_EXPORTS = {
    "build_downstream_timeline_entry",
    "compose_sync_verification_video",
    "verify_rendered_sample",
    "verify_trajectory_physics",
}

__all__ = sorted(
    _BLOCK_EXPORTS | _PRESET_EXPORTS | _CLI_EXPORTS | _SOLVER_EXPORTS | _TRAJ_EXPORTS | _RENDER_EXPORTS
)


def __getattr__(name: str) -> Any:
    if name in _BLOCK_EXPORTS:
        from . import blocks
        return getattr(blocks, name)
    if name in _PRESET_EXPORTS:
        from . import presets
        return getattr(presets, name)
    if name in _CLI_EXPORTS:
        from . import cli
        return getattr(cli, name)
    if name in _SOLVER_EXPORTS:
        from . import solvers
        return getattr(solvers, name)
    if name in _TRAJ_EXPORTS:
        from . import trajectories
        return getattr(trajectories, name)
    if name in _RENDER_EXPORTS:
        from . import renderer
        return getattr(renderer, name)
    raise AttributeError(f"module 'pipeline' has no attribute {name!r}")
