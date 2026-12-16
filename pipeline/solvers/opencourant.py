"""
OpenCourant (community continuation of OpenRadioss, AGPLv3) Explicit FEM Solver Plugin Contract.

Designed for seamless plug-in once the side-conversation ARM64 Docker image probe completes:
  - Pre-flight runtime health check (docker binary + daemon + pinned ARM64 image tag)
  - Quasi-static energy conservation gate (KE / IE <= max_ke_ie_ratio, default 0.05)
  - Standardized Radioss/OpenCourant `.rad` deck generation (/DT/AMS, /MAT/LAW36, /MAT/LAW54+/LAW117, /INTER/TYPE7)
  - Standardized `th_to_csv` parser converting OpenCourant time-history outputs into isomorphic PhysicalTrajectory
"""

from __future__ import annotations

import csv
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.spec.definitions import MeasuredDeformation, SampleSpec, experiment_physics_fingerprint

from .base import PhysicalTrajectory, save_physical_trajectory


class OpenCourantUnavailableError(RuntimeError):
    """Raised when Docker daemon or pinned OpenCourant ARM64 image is not available locally."""


class QuasiStaticEnergyViolation(ValueError):
    """Raised when explicit solver kinetic energy exceeds quasi-static threshold (KE / IE > ceiling)."""


@dataclass(frozen=True)
class ContainerHealth:
    docker_found: bool
    daemon_running: bool
    image_present: bool
    image: str
    detail: str

    @property
    def ready(self) -> bool:
        return self.docker_found and self.daemon_running and self.image_present


def check_opencourant_runtime(image: str) -> ContainerHealth:
    """Read-only preflight probe checking Docker CLI, daemon status, and pinned OpenCourant image."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return ContainerHealth(False, False, False, image, "docker CLI not found in PATH")
    info = subprocess.run([docker_bin, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=10)
    if info.returncode != 0:
        return ContainerHealth(True, False, False, image, f"docker daemon unreachable: {info.stderr.strip()[:200]}")
    inspect = subprocess.run([docker_bin, "image", "inspect", image], capture_output=True, text=True, timeout=10)
    if inspect.returncode != 0:
        return ContainerHealth(True, True, False, image, f"pinned image not pulled locally: {image}")
    return ContainerHealth(True, True, True, image, f"docker {info.stdout.strip()} ready with {image}")


def validate_quasi_static_energy(
    kinetic_energy_J: np.ndarray,
    internal_energy_J: np.ndarray,
    *,
    max_ratio: float = 0.05,
    min_ie_floor_J: float = 1e-4,
) -> dict[str, Any]:
    """
    Enforce explicit quasi-static fidelity gate: max(KE / IE) over loaded states <= max_ratio (default 5%).
    Raises QuasiStaticEnergyViolation immediately if inertial ringing contaminates the tensile curve.
    """
    ke = np.asarray(kinetic_energy_J, dtype=np.float64)
    ie = np.asarray(internal_energy_J, dtype=np.float64)
    if len(ke) != len(ie) or len(ke) == 0:
        raise ValueError("kinetic_energy_J and internal_energy_J must be non-empty arrays of equal length")
    active = ie >= min_ie_floor_J
    if not np.any(active):
        return {"max_ke_ie_ratio": 0.0, "peak_ke_J": float(np.max(ke)), "peak_ie_J": float(np.max(ie)), "ok": True}
    ratios = ke[active] / ie[active]
    max_obs = float(np.max(ratios))
    if max_obs > max_ratio:
        raise QuasiStaticEnergyViolation(
            f"OpenCourant quasi-static violation: max(KE/IE)={max_obs:.4f} exceeds ceiling {max_ratio:.4f}. "
            "Reduce imposed velocity or tune /DT/AMS adaptive mass scaling."
        )
    return {
        "max_ke_ie_ratio": round(max_obs, 6),
        "peak_ke_J": round(float(np.max(ke)), 6),
        "peak_ie_J": round(float(np.max(ie)), 6),
        "ok": True,
    }


def build_opencourant_rad_deck(spec: SampleSpec) -> tuple[str, str]:
    """
    Generate OpenCourant/Radioss starter (`_0000.rad`) and engine (`_0001.rad`) header cards
    matching the sample's physics mechanism (LAW36 plasticity / LAW54+LAW117 composite / TYPE7 friction).
    """
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    fr = spec.experiment.failure_rule

    if ac.clamp_state == "未夹紧":
        law_comment = "# Mechanism: Unclamped Coulomb Stick-Slip (/INTER/TYPE7 static/kinetic friction)"
        law_card = "/INTER/TYPE7/1\nUnclamped_Grip_Contact"
    elif ms.material_family == "复材" and fr.delam_stages:
        law_comment = "# Mechanism: CFRP Hashin Intralaminar (/MAT/LAW54) + Cohesive Delam (/MAT/LAW117)"
        law_card = "/MAT/LAW54/1\nCFRP_Ply_Hashin\n/MAT/LAW117/2\nCFRP_Cohesive_Interface"
    else:
        law_comment = "# Mechanism: Continuum Elasto-Plastic / Brittle (/MAT/LAW36 + /FAIL)"
        law_card = "/MAT/LAW36/1\nContinuum_Tabulated"

    starter = "\n".join(
        [
            "#RADIOSS STARTER",
            "/BEGIN",
            f"{spec.sample_id[:80]}",
            "      2026         0",
            "                  kg                  mm                  ms",
            "                  kg                  mm                  ms",
            law_comment,
            law_card,
            "/DT/AMS",
            "               0.670               0.000",
            "/END",
        ]
    ) + "\n"

    engine = "\n".join(
        [
            f"/RUN/{spec.sample_id[:70]}/1/",
            "               100.0",
            "/ANIM/DT",
            "                 0.0                 1.0",
            "/TFILE",
            "                 0.2",
            "/DT/AMS",
            "               0.670              1.0E-3",
            "/END",
        ]
    ) + "\n"
    return starter, engine


def parse_opencourant_th_csv(
    th_csv_path: Path,
    spec: SampleSpec,
) -> PhysicalTrajectory:
    """
    Convert OpenCourant `th_to_csv` tabular history output into an isomorphic PhysicalTrajectory,
    enforcing the quasi-static KE/IE gate before returning.
    Expected columns: disp_mm, load_kN, gauge_elong_mm, min_area_ratio, kinetic_energy_J, internal_energy_J
    (optional: local_neck_ratio, regime).
    """
    ms = spec.experiment.material_specimen
    sv = spec.production.solver
    a0 = ms.area0_mm2
    rows: list[dict[str, str]] = []
    with th_csv_path.open("r", encoding="utf-8", newline="") as fp:
        for row in csv.DictReader(fp):
            rows.append(row)
    if len(rows) < 2:
        raise ValueError(f"OpenCourant TH CSV has too few rows: {len(rows)}")

    disps = np.array([float(r["disp_mm"]) for r in rows], dtype=np.float64)
    loads = np.maximum(0.0, np.array([float(r["load_kN"]) for r in rows], dtype=np.float64))
    gauge_els = np.array([float(r["gauge_elong_mm"]) for r in rows], dtype=np.float64)
    min_area = np.clip(np.array([float(r["min_area_ratio"]) for r in rows], dtype=np.float64), 0.0, 1.0)
    local_neck = np.clip(
        np.array([float(r.get("local_neck_ratio", r["min_area_ratio"])) for r in rows], dtype=np.float64),
        0.0,
        1.0,
    )
    ke = np.array([float(r["kinetic_energy_J"]) for r in rows], dtype=np.float64)
    ie = np.array([float(r["internal_energy_J"]) for r in rows], dtype=np.float64)
    energy_report = validate_quasi_static_energy(ke, ie, max_ratio=sv.max_ke_ie_ratio)

    e_engs = gauge_els / ms.gauge_length_mm
    eng_stresses = (loads * 1000.0) / a0
    a_cur = np.maximum(1e-9, min_area * a0)
    true_stresses = np.where(min_area > 1e-6, (loads * 1000.0) / a_cur, 0.0)
    true_strains = np.where(min_area > 1e-6, np.maximum(np.log1p(np.maximum(0.0, e_engs)), -np.log(np.maximum(1e-6, min_area))), 0.0)
    regimes = tuple(r.get("regime", "loading") or "loading" for r in rows)

    zero_after_peak = np.where((np.arange(len(loads)) > int(np.argmax(loads))) & (loads <= 1e-5))[0]
    sep_idx = int(zero_after_peak[0]) if (spec.experiment.failure_rule.outcome == "完全断裂" and len(zero_after_peak)) else None
    pre_slice = slice(0, sep_idx if sep_idx is not None else len(loads))
    min_a_pre = float(np.min(min_area[pre_slice])) if len(min_area[pre_slice]) else 1.0

    measured = MeasuredDeformation(
        gauge_stretch_ratio=round(float(np.max(e_engs[pre_slice])), 6),
        strain_distribution="局部集中" if float(np.min(local_neck[pre_slice])) < 0.88 else "均匀",
        min_neck_area_ratio=round(min_a_pre, 6),
        neck_zone_width_mm=0.0,
        neck_center_z_mm=round(spec.experiment.failure_rule.site_coord_mm, 3),
    )

    driver = (
        "rigid_slide"
        if spec.experiment.apparatus_clamp.clamp_state == "未夹紧"
        else ("multi_tow_rigid" if ms.material_family == "复材" and spec.experiment.failure_rule.delam_stages else "field_3d")
    )
    return PhysicalTrajectory(
        sample_id=spec.sample_id,
        backend="opencourant",
        provenance="opencourant_explicit_fem",
        driver_mode=driver,  # type: ignore[arg-type]
        experiment_sha256=experiment_physics_fingerprint(spec.experiment),
        disps_mm=disps,
        loads_kN=loads,
        gauge_elongs_mm=gauge_els,
        extensometer_strains=e_engs,
        min_area_ratios=min_area,
        local_neck_ratios=local_neck,
        eng_stresses_MPa=eng_stresses,
        true_strains=true_strains,
        true_stresses_MPa=true_stresses,
        regimes=regimes,
        first_event_idx=int(np.argmax(loads)),
        separation_idx=sep_idx,
        measured_deformation=measured,
        field_arrays={
            "kinetic_energy_J": ke,
            "internal_energy_J": ie,
        },
        summary={
            "peak_load_kN": round(float(np.max(loads)), 6),
            "energy_gate": energy_report,
            "opencourant_image": sv.opencourant_image,
        },
    )


class OpenCourantSolver:
    """Docker-backed OpenCourant explicit FEM plugin (ready for side-conversation probe hookup)."""

    name = "opencourant"

    def solve(
        self,
        spec: SampleSpec,
        out_dir: Path,
        *,
        force_rerun: bool = False,
    ) -> PhysicalTrajectory:
        sv = spec.production.solver
        health = check_opencourant_runtime(sv.opencourant_image)
        if not health.ready:
            raise OpenCourantUnavailableError(
                f"OpenCourant explicit FEM runtime not ready ({health.detail}). "
                "Complete the ARM64 Docker/OpenCourant probe and pull the pinned image before invoking backend='opencourant'."
            )
        oc_dir = out_dir / "opencourant" / spec.sample_id
        oc_dir.mkdir(parents=True, exist_ok=True)
        starter, engine = build_opencourant_rad_deck(spec)
        (oc_dir / f"{spec.sample_id}_0000.rad").write_text(starter, encoding="utf-8")
        (oc_dir / f"{spec.sample_id}_0001.rad").write_text(engine, encoding="utf-8")
        th_csv = oc_dir / f"{spec.sample_id}_th.csv"
        if not th_csv.is_file():
            raise NotImplementedError(
                "OpenCourant container execution hook is staged pending final starter/engine mesh card calibration "
                "from the side-conversation ARM64 probe."
            )
        traj = parse_opencourant_th_csv(th_csv, spec)
        return save_physical_trajectory(traj, out_dir)
