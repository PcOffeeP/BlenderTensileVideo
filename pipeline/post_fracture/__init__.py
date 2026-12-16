"""Layer 3B: General post-fracture energy budget, Bullet rigid-body engine, and pluggable fracture geometry."""

from .bullet_engine import bake_rigid_shards, pose_baked_shards
from .cfrp_bristle import (
    BristleStubPlan,
    CFRPBurstPlan,
    CFRPFrameKinematics,
    build_cfrp_burst_plan,
    compute_clamped_cfrp_upper_jaw_disp_mm,
    evaluate_rigid_cfrp_tow_coords,
)
from .energy_budget import (
    ShardSpec,
    compute_releasable_strain_energy_J,
    enforce_kinetic_energy_budget,
)

__all__ = [
    "BristleStubPlan",
    "CFRPBurstPlan",
    "CFRPFrameKinematics",
    "ShardSpec",
    "bake_rigid_shards",
    "build_cfrp_burst_plan",
    "compute_clamped_cfrp_upper_jaw_disp_mm",
    "compute_releasable_strain_energy_J",
    "enforce_kinetic_energy_budget",
    "evaluate_rigid_cfrp_tow_coords",
    "pose_baked_shards",
]
