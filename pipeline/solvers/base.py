"""
Layer 2 unified PhysicsSolver protocol and displacement-domain PhysicalTrajectory artifact.

Strictly free of video timestamps/fps: solvers map pure ExperimentSpec -> displacement-domain
physical response (crosshead_disp_mm -> load, strain, deformed area, 3D fields / kinematics).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np

from pipeline.spec.definitions import MeasuredDeformation, SampleSpec, experiment_physics_fingerprint
from pipeline.spec.validator import ValidationError

DriverMode = Literal["field_3d", "rigid_slide", "multi_tow_rigid"]


def smoothstep(e0: float, e1: float, x: float) -> float:
    if e1 <= e0:
        return 1.0 if x >= e1 else 0.0
    t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
    return t * t * (3.0 - 2.0 * t)


def free_mask_profile(s_mm: np.ndarray, free_length_mm: float) -> np.ndarray:
    half = free_length_mm * 0.5
    taper = 0.08 * half
    t = np.clip((half - np.abs(s_mm)) / taper, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def effective_free_length_mm(free_length_mm: float) -> float:
    s_grid = np.linspace(-0.5 * free_length_mm, 0.5 * free_length_mm, 481)
    return float(np.trapezoid(free_mask_profile(s_grid, free_length_mm), s_grid))


def measure_elastic_elongations(
    eps_uni: float,
    free_length_mm: float,
    gauge_span_mm: tuple[float, float],
) -> tuple[float, float]:
    half = 0.5 * free_length_mm
    s_grid = np.linspace(-half, half, 481)
    ds = float(s_grid[1] - s_grid[0])
    eps_grid = free_mask_profile(s_grid, free_length_mm) * eps_uni
    cum = np.zeros_like(s_grid)
    cum[1:] = np.cumsum(0.5 * (eps_grid[:-1] + eps_grid[1:]) * ds)
    g0, g1 = gauge_span_mm
    gauge_el = float(np.interp(g1, s_grid, cum) - np.interp(g0, s_grid, cum))
    return gauge_el, float(cum[-1])


@dataclass(frozen=True)
class PhysicalTrajectory:
    """
    Isomorphic displacement-domain physics output shared across CalculiX, OpenCourant,
    and transitional contact/laminate solvers. Zero dependency on video duration or fps.
    """

    sample_id: str
    backend: str
    provenance: str
    driver_mode: DriverMode
    experiment_sha256: str
    disps_mm: np.ndarray
    loads_kN: np.ndarray
    gauge_elongs_mm: np.ndarray
    extensometer_strains: np.ndarray
    min_area_ratios: np.ndarray
    local_neck_ratios: np.ndarray
    eng_stresses_MPa: np.ndarray
    true_strains: np.ndarray
    true_stresses_MPa: np.ndarray
    regimes: tuple[str, ...]
    first_event_idx: int | None
    separation_idx: int | None
    measured_deformation: MeasuredDeformation
    field_arrays: dict[str, np.ndarray]
    summary: dict[str, Any]
    solver_config: dict[str, Any] = field(default_factory=dict)
    npz_path: Path | None = None
    meta_path: Path | None = None

    @property
    def num_steps(self) -> int:
        return int(len(self.disps_mm))

    @property
    def peak_load_kN(self) -> float:
        return float(np.max(self.loads_kN)) if len(self.loads_kN) else 0.0


class PhysicsSolver(Protocol):
    name: str

    def solve(
        self,
        spec: SampleSpec,
        out_dir: Path,
        *,
        force_rerun: bool = False,
    ) -> PhysicalTrajectory: ...


def save_physical_trajectory(traj: PhysicalTrajectory, out_dir: Path) -> PhysicalTrajectory:
    """Persist displacement-domain PhysicalTrajectory to <out_dir>/physical/ for reuse across timeline reschedules."""
    phys_dir = out_dir / "physical"
    phys_dir.mkdir(parents=True, exist_ok=True)
    npz_path = phys_dir / f"{traj.sample_id}_physical.npz"
    meta_path = phys_dir / f"{traj.sample_id}_physical_meta.json"

    arrays: dict[str, Any] = {
        "disps_mm": np.asarray(traj.disps_mm, dtype=np.float64),
        "loads_kN": np.asarray(traj.loads_kN, dtype=np.float64),
        "gauge_elongs_mm": np.asarray(traj.gauge_elongs_mm, dtype=np.float64),
        "extensometer_strains": np.asarray(traj.extensometer_strains, dtype=np.float64),
        "min_area_ratios": np.asarray(traj.min_area_ratios, dtype=np.float64),
        "local_neck_ratios": np.asarray(traj.local_neck_ratios, dtype=np.float64),
        "eng_stresses_MPa": np.asarray(traj.eng_stresses_MPa, dtype=np.float64),
        "true_strains": np.asarray(traj.true_strains, dtype=np.float64),
        "true_stresses_MPa": np.asarray(traj.true_stresses_MPa, dtype=np.float64),
    }
    for k, v in traj.field_arrays.items():
        arrays[f"field__{k}"] = np.asarray(v)
    np.savez_compressed(npz_path, **arrays)

    meta = {
        "sample_id": traj.sample_id,
        "backend": traj.backend,
        "provenance": traj.provenance,
        "driver_mode": traj.driver_mode,
        "experiment_sha256": traj.experiment_sha256,
        "regimes": list(traj.regimes),
        "first_event_idx": traj.first_event_idx,
        "separation_idx": traj.separation_idx,
        "measured_deformation": {
            "gauge_stretch_ratio": traj.measured_deformation.gauge_stretch_ratio,
            "strain_distribution": traj.measured_deformation.strain_distribution,
            "min_neck_area_ratio": traj.measured_deformation.min_neck_area_ratio,
            "neck_zone_width_mm": traj.measured_deformation.neck_zone_width_mm,
            "neck_center_z_mm": traj.measured_deformation.neck_center_z_mm,
        },
        "solver_config": traj.solver_config,
        "summary": traj.summary,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return replace(traj, npz_path=npz_path, meta_path=meta_path)


def load_physical_trajectory(out_dir: Path, sample_id: str) -> PhysicalTrajectory:
    phys_dir = out_dir / "physical"
    npz_path = phys_dir / f"{sample_id}_physical.npz"
    meta_path = phys_dir / f"{sample_id}_physical_meta.json"
    if not (npz_path.is_file() and meta_path.is_file()):
        raise FileNotFoundError(f"Missing PhysicalTrajectory for {sample_id!r} under {phys_dir}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    raw = np.load(npz_path, allow_pickle=False)
    field_arrays = {k[len("field__") :]: raw[k] for k in raw.files if k.startswith("field__")}
    return PhysicalTrajectory(
        sample_id=meta["sample_id"],
        backend=meta["backend"],
        provenance=meta["provenance"],
        driver_mode=meta["driver_mode"],
        experiment_sha256=meta["experiment_sha256"],
        disps_mm=raw["disps_mm"],
        loads_kN=raw["loads_kN"],
        gauge_elongs_mm=raw["gauge_elongs_mm"],
        extensometer_strains=raw["extensometer_strains"],
        min_area_ratios=raw["min_area_ratios"],
        local_neck_ratios=raw["local_neck_ratios"],
        eng_stresses_MPa=raw["eng_stresses_MPa"],
        true_strains=raw["true_strains"],
        true_stresses_MPa=raw["true_stresses_MPa"],
        regimes=tuple(meta["regimes"]),
        first_event_idx=meta["first_event_idx"],
        separation_idx=meta["separation_idx"],
        measured_deformation=MeasuredDeformation(**meta["measured_deformation"]),
        field_arrays=field_arrays,
        summary=meta["summary"],
        solver_config=dict(meta.get("solver_config") or {}),
        npz_path=npz_path,
        meta_path=meta_path,
    )


def ensure_experiment_matches(spec: SampleSpec, traj: PhysicalTrajectory) -> None:
    expected = experiment_physics_fingerprint(spec.experiment)
    if traj.experiment_sha256 != expected:
        raise ValidationError(
            f"PhysicalTrajectory experiment_sha256 ({traj.experiment_sha256[:12]}) does not match "
            f"SampleSpec.experiment ({expected[:12]}) for {spec.sample_id!r}; re-run physics solve."
        )


REQUIRED_SOLVER_CONFIG_KEYS: tuple[str, ...] = (
    "fea_mesh_resolution",
    "opencourant_image",
    "opencourant_digest",
    "mpi_ranks",
    "sample_seed",
)


def ensure_solver_compatible(spec: SampleSpec, traj: PhysicalTrajectory) -> None:
    """
    Verify that rescheduling does not silently swap numerical solver parameters (backend, mesh,
    image/digest, mpi_ranks, sample_seed), reuse legacy PhysicalTrajectory artifacts lacking
    solver_config provenance, or tighten acceptance thresholds (max_ke_ie_ratio) past what the
    solved PhysicalTrajectory actually satisfies.
    """
    req = {**asdict(spec.production.solver), "sample_seed": int(spec.seed)}
    if traj.backend != req["backend"]:
        raise ValidationError(
            f"PhysicalTrajectory backend {traj.backend!r} != requested {req['backend']!r}; re-run physics solve."
        )
    if not isinstance(traj.solver_config, dict) or not traj.solver_config:
        raise ValidationError(
            f"PhysicalTrajectory for {spec.sample_id!r} is missing solver_config provenance (legacy artifact); "
            "re-run physics solve."
        )
    for key in REQUIRED_SOLVER_CONFIG_KEYS:
        if key not in traj.solver_config:
            raise ValidationError(
                f"PhysicalTrajectory for {spec.sample_id!r} is missing required solver_config key {key!r}; "
                "re-run physics solve."
            )
        old_val = traj.solver_config[key]
        new_val = req[key]
        if isinstance(old_val, list):
            old_val = tuple(old_val)
        if isinstance(new_val, list):
            new_val = tuple(new_val)
        if old_val != new_val:
            raise ValidationError(
                f"Solver parameter {key!r} changed ({old_val!r} -> {new_val!r}) relative to solved "
                f"PhysicalTrajectory for {spec.sample_id!r}; re-run physics solve."
            )

    req_max_ke_ie = float(spec.production.solver.max_ke_ie_ratio)
    for gate_key in ("pre_fracture_energy_gate", "energy_gate"):
        gate = traj.summary.get(gate_key)
        if isinstance(gate, dict) and "max_ke_ie_ratio" in gate:
            obs = float(gate["max_ke_ie_ratio"])
            if obs > req_max_ke_ie + 1e-12:
                raise ValidationError(
                    f"Tightened max_ke_ie_ratio ({req_max_ke_ie:.6f}) violated by solved PhysicalTrajectory "
                    f"observed {gate_key}.max_ke_ie_ratio={obs:.6f} for {spec.sample_id!r}; re-run physics solve."
                )
