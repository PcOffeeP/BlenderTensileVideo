"""Layer 2 pluggable displacement-domain physics solver registry & dispatcher."""

from __future__ import annotations

from pathlib import Path

from pipeline.spec.definitions import SampleSpec
from pipeline.spec.validator import validate_sample

from .base import (
    DriverMode,
    PhysicalTrajectory,
    PhysicsSolver,
    ensure_experiment_matches,
    load_physical_trajectory,
    save_physical_trajectory,
)
from .calculix import CCX_BIN, CalculiXSolver
from .laminate_tows import LaminateTowsLegacySolver
from .opencourant import (
    ContainerHealth,
    OpenCourantSolver,
    OpenCourantUnavailableError,
    QuasiStaticEnergyViolation,
    build_opencourant_rad_deck,
    check_opencourant_runtime,
    parse_opencourant_th_csv,
    validate_quasi_static_energy,
)
from .slip_contact import SlipContactLegacySolver

SOLVER_REGISTRY: dict[str, PhysicsSolver] = {
    "calculix": CalculiXSolver(),
    "opencourant": OpenCourantSolver(),
    "slip_contact_legacy": SlipContactLegacySolver(),
    "laminate_tows_legacy": LaminateTowsLegacySolver(),
}


def get_solver(backend: str) -> PhysicsSolver:
    if backend not in SOLVER_REGISTRY:
        raise ValueError(f"Unsupported solver backend {backend!r}; registered: {sorted(SOLVER_REGISTRY)}")
    return SOLVER_REGISTRY[backend]


def solve_physical_trajectory(
    spec: SampleSpec,
    out_dir: Path,
    *,
    force_rerun: bool = False,
) -> PhysicalTrajectory:
    """Validate SampleSpec and run its registered displacement-domain physics solver."""
    validate_sample(spec, allow_populated_d2_d6=False)
    solver = get_solver(spec.production.solver.backend)
    return solver.solve(spec, out_dir, force_rerun=force_rerun)


__all__ = [
    "CCX_BIN",
    "CalculiXSolver",
    "ContainerHealth",
    "DriverMode",
    "LaminateTowsLegacySolver",
    "OpenCourantSolver",
    "OpenCourantUnavailableError",
    "PhysicalTrajectory",
    "PhysicsSolver",
    "QuasiStaticEnergyViolation",
    "SOLVER_REGISTRY",
    "SlipContactLegacySolver",
    "build_opencourant_rad_deck",
    "check_opencourant_runtime",
    "ensure_experiment_matches",
    "get_solver",
    "load_physical_trajectory",
    "parse_opencourant_th_csv",
    "save_physical_trajectory",
    "solve_physical_trajectory",
    "validate_quasi_static_energy",
]
