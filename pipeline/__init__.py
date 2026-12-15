"""
Composable Virtual Tensile Video Pipeline (`pipeline`).

Provides 5 orthogonal parameter blocks covering all 10 categories / 64 parameters (A1-J8),
atomic JSON preset packs, dual physics solver backends (CalculiX 3D FEA & Contact/Laminate Damage)
emitting standardized TrajectoryPackages, Blender 5.2.1 Bullet Rigid Body fracture dynamics,
and Train (1A + Track 2) vs Val (1B) isolated studio builders.
"""

from .blocks import (
    PARAMETER_64_MAP,
    ApparatusClampBlock,
    ComposedSampleSpec,
    DelamStage,
    FailurePostBlock,
    LoadingTimelineBlock,
    MaterialSpecimenBlock,
    MeasuredDeformation,
    StudioCameraImagingBlock,
    ValidationError,
    audit_isolation_pool_disjointness,
    validate_sample,
)
from .cli import render_sample, run_static_audit
from .presets import compose_sample, list_presets, load_block_preset, load_composition
from .renderer import (
    build_downstream_timeline_entry,
    compose_sync_verification_video,
    verify_rendered_sample,
    verify_trajectory_physics,
)
from .solvers import solve_trajectory
from .trajectories import TrajectoryPackage, load_trajectory_package, remap_basis_trajectory

__all__ = [
    "PARAMETER_64_MAP",
    "ApparatusClampBlock",
    "ComposedSampleSpec",
    "DelamStage",
    "FailurePostBlock",
    "LoadingTimelineBlock",
    "MaterialSpecimenBlock",
    "MeasuredDeformation",
    "StudioCameraImagingBlock",
    "TrajectoryPackage",
    "ValidationError",
    "audit_isolation_pool_disjointness",
    "build_downstream_timeline_entry",
    "compose_sample",
    "compose_sync_verification_video",
    "list_presets",
    "load_block_preset",
    "load_composition",
    "load_trajectory_package",
    "remap_basis_trajectory",
    "render_sample",
    "run_static_audit",
    "solve_trajectory",
    "validate_sample",
    "verify_rendered_sample",
    "verify_trajectory_physics",
]
