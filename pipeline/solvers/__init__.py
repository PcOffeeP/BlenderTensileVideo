"""Pluggable dual physics solver dispatcher emitting standardized TrajectoryPackage."""

from __future__ import annotations

from pathlib import Path

from pipeline.blocks.definitions import ComposedSampleSpec
from pipeline.blocks.validator import ValidationError, validate_sample
from pipeline.trajectories.package import (
    TrajectoryPackage,
    load_trajectory_package,
    remap_basis_trajectory,
)

from .calculix_3d import CCX_BIN, solve_calculix_3d
from .contact_laminate import (
    reconstruct_cfrp_from_csv,
    reconstruct_slip_from_csv,
    solve_contact_or_laminate,
)


def solve_trajectory(
    spec: ComposedSampleSpec,
    out_dir: Path,
    *,
    force_rerun: bool = False,
    plot_checkup: bool = True,
) -> TrajectoryPackage:
    """Validate 5-block spec and solve/remap into a standardized TrajectoryPackage."""
    validate_sample(spec, allow_populated_d2_d6=False)
    backend = spec.loading_timeline.solver_backend
    if backend == "calculix_3d":
        return solve_calculix_3d(spec, out_dir, force_rerun=force_rerun, plot_checkup=plot_checkup)
    if backend == "contact_laminate":
        return solve_contact_or_laminate(spec, out_dir, plot_checkup=plot_checkup)
    if backend == "basis_remap":
        assert spec.loading_timeline.basis_trajectory_id is not None
        basis_pkg = load_trajectory_package(out_dir, spec.loading_timeline.basis_trajectory_id)
        if basis_pkg.populated_spec.track != "1A" or basis_pkg.populated_spec.pool != "train":
            raise ValidationError(
                f"Track 2 basis_trajectory_id must reference a Track 1A train trajectory; got {basis_pkg.sample_id!r} "
                f"(track={basis_pkg.populated_spec.track!r}, pool={basis_pkg.populated_spec.pool!r})"
            )
        return remap_basis_trajectory(spec, basis_pkg, out_dir, plot_checkup=plot_checkup)
    raise ValueError(f"Unsupported solver_backend: {backend!r}")


__all__ = [
    "CCX_BIN",
    "reconstruct_cfrp_from_csv",
    "reconstruct_slip_from_csv",
    "solve_calculix_3d",
    "solve_contact_or_laminate",
    "solve_trajectory",
]
