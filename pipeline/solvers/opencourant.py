"""
OpenCourant (community continuation of OpenRadioss, AGPLv3) Native ARM64 Explicit FEM Solver.

Implements explicit FEM mechanisms directly in Docker/OrbStack ARM64 containers
(verified on docker.io/opencourant/opencourant:latest, digest sha256:b3f042fe...e874):
  1. Unclamped Coulomb Stick-Slip & Pullout (`clamp_state == "未夹紧"`):
     - Native /SURF/PART/EXT + /INTER/TYPE7 (Ifric=4 static->dynamic decay, Iform=1)
     - Uses /DT/NODA/CST/0 + /DT/INTER/CST/0 (STRICTLY NEVER mixed with /DT/AMS!)
     - Extracts instantaneous axial force via -d(interface_impulse_z)/dt from `th_to_csv_linuxa64`
  2. CFRP 4-Ply Cohesive Delamination & Progressive Fracture (`material_family == "复材"`):
     - Native 4 solid plies (/MAT/ELAST + /FAIL/TENSSTRAIN) + 3 cohesive adhesive interfaces
       (/PROP/CONNECT TYPE43 + /MAT/LAW59 + /FAIL/CONNECT IFAIL_SO=1 element deletion)
     - Uses /AMS + /DT/AMS/0 for quasi-static loading with pre-fracture KE/IE <= 5% gate
     - Extracts instantaneous force via d(EXTERNAL WORK)/du + real VTK EROSION_STATUS counts
  Units throughout: kg, mm, ms => Force = kN, Stress = GPa, Energy = J.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.spec.definitions import MeasuredDeformation, SampleSpec, experiment_physics_fingerprint
from pipeline.spec.geometry import (
    effective_free_length_mm,
    measure_elastic_elongations,
    smoothstep,
    tow_grid_partitions,
)

from .base import PhysicalTrajectory, save_physical_trajectory

ORBSTACK_DOCKER_BIN = Path("/Applications/OrbStack.app/Contents/MacOS/xbin/docker")
DEFAULT_OPENCOURANT_IMAGE = "docker.io/opencourant/opencourant:latest"
DEFAULT_OPENCOURANT_DIGEST = "sha256:b3f042fe55bd856476bd1acc8ba9c55faa3f964e9d53b53eba3b3c7de5e4e874"


class OpenCourantUnavailableError(RuntimeError):
    """Raised when OrbStack/Docker daemon or pinned OpenCourant ARM64 image is unavailable."""


class QuasiStaticEnergyViolation(ValueError):
    """Raised when explicit solver kinetic energy exceeds quasi-static threshold (KE / IE > ceiling)."""


@dataclass(frozen=True)
class ContainerHealth:
    docker_found: bool
    daemon_running: bool
    image_present: bool
    image: str
    detail: str
    docker_bin: str | None = None
    actual_digest: str | None = None
    digest_ok: bool = True
    resolved_image_ref: str | None = None

    @property
    def ready(self) -> bool:
        return self.docker_found and self.daemon_running and self.image_present and self.digest_ok


def _fmt_i(val: int, w: int = 10) -> str:
    return f"{val:>{w}d}"


def _fmt_f(val: float, w: int = 20) -> str:
    s = f"{val:.6G}"
    if "." not in s and "E" not in s and "e" not in s:
        s += "."
    return f"{s:>{w}s}"


def _write_id_list(ids: list[int]) -> list[str]:
    return ["".join(_fmt_i(x, 10) for x in ids[i : i + 10]) for i in range(0, len(ids), 10)]


def resolve_docker_binary() -> str | None:
    """
    Resolve a working, non-dangling docker CLI binary.
    Prefers DOCKER_BIN env var and OrbStack's xbin/docker over dangling /usr/local/bin/docker symlinks.
    """
    candidates: list[Path] = []
    env_bin = os.environ.get("DOCKER_BIN")
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(ORBSTACK_DOCKER_BIN)
    candidates.append(Path("/opt/homebrew/bin/docker"))
    which_bin = shutil.which("docker")
    if which_bin:
        candidates.append(Path(which_bin))

    for cand in candidates:
        try:
            if cand.exists() and cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        except OSError:
            continue
    return None


def _docker_env() -> dict[str, str]:
    env = os.environ.copy()
    if not env.get("DOCKER_HOST"):
        orb_sock = Path.home() / ".orbstack" / "run" / "docker.sock"
        if orb_sock.exists():
            env["DOCKER_HOST"] = f"unix://{orb_sock}"
    return env


def check_opencourant_runtime(
    image: str = DEFAULT_OPENCOURANT_IMAGE,
    expected_digest: str | None = None,
) -> ContainerHealth:
    """Read-only preflight probe checking working Docker CLI (with OrbStack fallback), daemon, and image."""
    docker_bin = resolve_docker_binary()
    if not docker_bin:
        return ContainerHealth(False, False, False, image, "No working docker CLI found (checked OrbStack & PATH)")
    env = _docker_env()
    info = subprocess.run(
        [docker_bin, "info", "--format", "{{.ServerVersion}} {{.Architecture}}"],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    if info.returncode != 0:
        return ContainerHealth(
            True,
            False,
            False,
            image,
            f"docker daemon unreachable ({info.stderr.strip()[:200]})",
            docker_bin=docker_bin,
        )
    inspect = subprocess.run(
        [docker_bin, "image", "inspect", "--format", "{{json .RepoDigests}}", image],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    if inspect.returncode != 0:
        return ContainerHealth(
            True,
            True,
            False,
            image,
            f"image not pulled locally: {image}",
            docker_bin=docker_bin,
        )
    digests_raw = inspect.stdout.strip()
    repo_digests: list[str] = []
    try:
        parsed = json.loads(digests_raw)
        if isinstance(parsed, list):
            repo_digests = [str(d).strip() for d in parsed if isinstance(d, str) and "@" in d]
    except Exception:
        repo_digests = []

    actual_digest: str | None = None
    resolved_ref: str | None = None
    digest_ok = True

    if expected_digest:
        for entry in repo_digests:
            _, dig = entry.split("@", 1)
            if dig == expected_digest:
                actual_digest = dig
                resolved_ref = entry
                break
        if resolved_ref is None:
            digest_ok = False
            if repo_digests:
                actual_digest = repo_digests[0].split("@", 1)[1]
                detail = (
                    f"docker {info.stdout.strip()} digest mismatch for {image}: "
                    f"got {actual_digest}, expected {expected_digest}"
                )
            else:
                detail = (
                    f"docker {info.stdout.strip()} missing/unreadable RepoDigests for {image}; "
                    f"cannot verify expected digest {expected_digest}"
                )
        else:
            detail = f"docker {info.stdout.strip()} ready with pinned {resolved_ref}"
    else:
        if repo_digests:
            resolved_ref = repo_digests[0]
            actual_digest = resolved_ref.split("@", 1)[1]
            detail = f"docker {info.stdout.strip()} ready with {resolved_ref}"
        else:
            resolved_ref = image
            detail = f"docker {info.stdout.strip()} ready with local image {image} (no RepoDigests)"

    return ContainerHealth(
        True,
        True,
        True,
        image,
        detail,
        docker_bin=docker_bin,
        actual_digest=actual_digest,
        digest_ok=digest_ok,
        resolved_image_ref=resolved_ref,
    )


def validate_quasi_static_energy(
    kinetic_energy_J: np.ndarray,
    internal_energy_J: np.ndarray,
    *,
    max_ratio: float = 0.05,
    min_ie_floor_J: float = 1e-4,
) -> dict[str, Any]:
    """Enforce explicit quasi-static fidelity gate: max(KE / IE) over loaded states <= max_ratio."""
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


def _smooth_pull_curve(t_arr: np.ndarray, *, t_start: float, t_end: float, u_max: float, t_ramp: float) -> np.ndarray:
    t_dur = max(1e-6, t_end - t_start)
    v_c = u_max / max(1e-6, t_dur - 0.5 * t_ramp)
    dt = np.maximum(0.0, t_arr - t_start)
    return np.where(dt <= t_ramp, 0.5 * v_c * dt * dt / max(1e-6, t_ramp), v_c * (dt - 0.5 * t_ramp))


def _build_slip_deck(spec: SampleSpec, job: str, *, upper_depth_mm: int | None = None) -> tuple[str, str, dict[str, Any]]:
    """
    Build parameter-driven OpenCourant deck for unclamped Coulomb stick-slip & full pullout.
    Strictly uses /INTER/TYPE7 (Ifric=4, Iform=1) + /DT/NODA/CST/0 + /DT/INTER/CST/0 (NO /DT/AMS!).
    """
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    L = float(ms.free_length_mm)
    W = float(ms.width_mm)
    T = float(ms.thickness_mm or ms.width_mm)
    embed = float(ac.embed_length_mm)
    E_GPa = float(ms.elastic_modulus_MPa) / 1000.0
    nu = float(ms.poisson_ratio)
    rho = float(ms.density_kg_m3) * 1e-9  # kg/mm^3

    # Align solved geometry strictly with render/actors.py:
    # - Lower grip holds specimen below z_fixed = -0.5 * L (free span spans [-0.5 * L, +0.5 * L])
    # - Upper jaw lower lip starts at z_jaw_bot = +0.5 * L; specimen extends embed_length_mm into the upper jaw
    #   up to z_bar_top = +0.5 * L + embed.
    z_fixed = -0.5 * L
    z_jaw_bot = 0.5 * L
    z_jaw_top = z_jaw_bot + embed + 2.0
    z_bar_top = z_jaw_bot + (embed if upper_depth_mm is None else upper_depth_mm)

    recoil = ac.slip_mode == "specimen_recoil"
    nx, ny = 4, 2
    nz_free, nz_embed = 24, (8 if recoil else 16)
    if recoil and spec.production.solver.fea_mesh_resolution != (nx, ny, nz_free, nz_embed):
        raise ValueError("Recoil mesh metadata must match the solved specimen grid")
    jaw_layers = nz_embed
    if upper_depth_mm is not None:
        # Single-end preview trims the bar only. Preserve the die and contact calibration.
        if recoil or not 1 <= upper_depth_mm <= embed:
            raise ValueError('Invalid upper insertion depth for steel preview')
        nz_embed = upper_depth_mm
    nz = nz_free + nz_embed
    xs = np.linspace(-0.5 * W, 0.5 * W, nx + 1)
    ys = np.linspace(-0.5 * T, 0.5 * T, ny + 1)
    zs = np.concatenate(
        [
            np.linspace(z_fixed, z_jaw_bot, nz_free + 1),
            np.linspace(z_jaw_bot, z_bar_top, nz_embed + 1)[1:],
        ]
    )

    nodes: list[tuple[int, float, float, float]] = []
    nid_map: dict[tuple[int, int, int], int] = {}
    nid = 1
    bot_nodes: list[int] = []
    bar_contact_nodes: list[int] = []
    bar_top_mid_node = -1
    bar_lip_node = -1

    for iz, zv in enumerate(zs):
        for iy, yv in enumerate(ys):
            for ix, xv in enumerate(xs):
                nodes.append((nid, float(xv), float(yv), float(zv)))
                nid_map[(ix, iy, iz)] = nid
                if iz == 0:
                    bot_nodes.append(nid)
                if zv >= z_jaw_bot - 4.0 and iy in (0, ny):
                    bar_contact_nodes.append(nid)
                if iz == nz and ix == nx // 2 and iy == ny // 2:
                    bar_top_mid_node = nid
                if iz == nz_free and ix == nx // 2 and iy == 0:
                    bar_lip_node = nid
                nid += 1

    bar_elems: list[tuple[int, ...]] = []
    eid = 1
    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                bar_elems.append(
                    (
                        eid,
                        nid_map[(ix, iy, iz)],
                        nid_map[(ix + 1, iy, iz)],
                        nid_map[(ix + 1, iy + 1, iz)],
                        nid_map[(ix, iy + 1, iz)],
                        nid_map[(ix, iy, iz + 1)],
                        nid_map[(ix + 1, iy, iz + 1)],
                        nid_map[(ix + 1, iy + 1, iz + 1)],
                        nid_map[(ix, iy + 1, iz + 1)],
                    )
                )
                eid += 1

    jaw_nx, jaw_nz = 4, jaw_layers
    j_xs = np.linspace(-0.5 * W - 2.0, 0.5 * W + 2.0, jaw_nx + 1)
    j_zs = np.linspace(z_jaw_bot, z_jaw_top, jaw_nz + 1)
    jaw_thick = 3.0
    gap_y = 0.22  # > GAPmin=0.20 -> zero initial penetration

    jaw_front_nodes: list[int] = []
    jaw_back_nodes: list[int] = []
    jaw_front_elems: list[tuple[int, ...]] = []
    jaw_back_elems: list[tuple[int, ...]] = []

    jaw_lip_node = -1

    def add_jaw(y_inner: float, y_outer: float, elem_list: list[tuple[int, ...]], node_list: list[int], *, capture_lip: bool = False) -> None:
        nonlocal nid, eid, jaw_lip_node
        jmap: dict[tuple[int, int, int], int] = {}
        y_vals = [y_outer, y_inner] if y_outer < y_inner else [y_inner, y_outer]
        for iz, zv in enumerate(j_zs):
            for iy, yv in enumerate(y_vals):
                for ix, xv in enumerate(j_xs):
                    nodes.append((nid, float(xv), float(yv), float(zv)))
                    jmap[(ix, iy, iz)] = nid
                    node_list.append(nid)
                    if capture_lip and iz == 0 and ix == jaw_nx // 2 and abs(yv - y_inner) < 1e-6:
                        jaw_lip_node = nid
                    nid += 1
        for iz in range(jaw_nz):
            for ix in range(jaw_nx):
                elem_list.append(
                    (
                        eid,
                        jmap[(ix, 0, iz)],
                        jmap[(ix + 1, 0, iz)],
                        jmap[(ix + 1, 1, iz)],
                        jmap[(ix, 1, iz)],
                        jmap[(ix, 0, iz + 1)],
                        jmap[(ix + 1, 0, iz + 1)],
                        jmap[(ix + 1, 1, iz + 1)],
                        jmap[(ix, 1, iz + 1)],
                    )
                )
                eid += 1

    add_jaw(-0.5 * T - gap_y, -0.5 * T - gap_y - jaw_thick, jaw_front_elems, jaw_front_nodes, capture_lip=True)
    add_jaw(+0.5 * T + gap_y, +0.5 * T + gap_y + jaw_thick, jaw_back_elems, jaw_back_nodes)

    front_master = nid
    nodes.append((front_master, 0.0, -0.5 * T - gap_y - jaw_thick - 2.0, 0.5 * (z_jaw_bot + z_jaw_top)))
    nid += 1
    back_master = nid
    nodes.append((back_master, 0.0, +0.5 * T + gap_y + jaw_thick + 2.0, 0.5 * (z_jaw_bot + z_jaw_top)))
    nid += 1

    # Parameter-driven contact calibration from ExperimentSpec.apparatus_clamp:
    # Probe2 reference: embed=18mm, Stfac=4.0 kN/mm, pinch=0.10mm, mu_s=0.50 -> peak ~0.77 kN.
    f_static_target = float(ac.static_friction_limit_kN or 4.20)
    mu_s = 1.1 if recoil else 0.50
    mu_d = max(0.06, min(mu_s * 0.85, mu_s * float(ac.kinetic_friction_ratio)))
    if recoil:
        # A separate effective penalty scale for the softer strip, not a measured grip force.
        stfac = 15.0 * f_static_target
    else:
        stfac = max(2.0, min(40.0, 4.0 * (f_static_target / 0.58) * (18.0 / max(8.0, embed))))
    pinch_mm = 0.22 if recoil else 0.16

    t_clamp = 6.0
    u_pull = round(embed + max(6.0, 0.375 * embed), 3)
    t_pull_dur = 17.5 if recoil else 60.0
    t_end = t_clamp + t_pull_dur
    t_ramp = 0.0 if recoil else 6.0

    pinch_pts = [
        (0.0, 0.0),
        (1.5, 0.25 * pinch_mm),
        (3.0, 0.75 * pinch_mm),
        (4.5, 0.98 * pinch_mm),
        (t_clamp, pinch_mm),
        (t_end + 5.0, pinch_mm),
    ]
    # The preview releases under tension and brakes immediately. The other
    # recipes use the original ramp and continue their withdrawal under no load.
    if recoil:
        release_t = t_end
        release_u = 0.125 * L
        u_pull = release_u + spec.experiment.failure_rule.coasting_disp_mm
        t_end += 7.0
        pull_pts = [(0.0, 0.0), (t_clamp, 0.0), (release_t, release_u),
                    (release_t + 1.0, u_pull), (t_end, u_pull)]
    else:
        t_pull_grid = np.linspace(t_clamp, t_end, 31)
        u_pull_grid = _smooth_pull_curve(t_pull_grid, t_start=t_clamp, t_end=t_end, u_max=u_pull, t_ramp=t_ramp)
        pull_pts = [(0.0, 0.0)] + [(float(tk), float(uk)) for tk, uk in zip(t_pull_grid, u_pull_grid)]
        if ac.slip_mode != "natural":
            fraction = {"gradual_release": 0.725, "sudden_release": 0.036}[ac.slip_mode]
            release_u = fraction * embed
            release_t = float(np.interp(release_u, u_pull_grid, t_pull_grid))

    # Prescribed loss of pinch, not a prediction of wedge instability.
    release_meta = {}
    if ac.slip_mode != "natural":
        pinch_pts[-1:] = [(release_t, pinch_mm), (release_t + 0.5, 0.0), (t_end + 5.0, 0.0)]
        release_meta = {"slip_mode": ac.slip_mode, "release_jaw_mm": release_u,
                        "release_start_ms": release_t, "release_end_ms": release_t + 0.5}

    lines: list[str] = [
        "#RADIOSS STARTER",
        "/BEGIN",
        job[:80],
        "      2021         0",
        "                  kg                  mm                  ms",
        "                  kg                  mm                  ms",
        "/TITLE",
        f"OpenCourant Unclamped Coulomb Stick-Slip ({spec.sample_id})",
        "/NODE",
    ]
    for n, x, y, z in nodes:
        lines.append(f"{n:10d}{x:20.6f}{y:20.6f}{z:20.6f}")

    lines += ["/BRICK/1", *["".join(f"{v:10d}" for v in e) for e in bar_elems]]
    lines += ["/BRICK/2", *["".join(f"{v:10d}" for v in e) for e in jaw_front_elems]]
    lines += ["/BRICK/3", *["".join(f"{v:10d}" for v in e) for e in jaw_back_elems]]

    lines += [
        "/PART/1",
        "Elastic_Specimen_Bar",
        f"{1:10d}{1:10d}",
        "/PART/2",
        "Front_Rigid_Jaw",
        f"{1:10d}{1:10d}",
        "/PART/3",
        "Back_Rigid_Jaw",
        f"{1:10d}{1:10d}",
        "/PROP/SOLID/1",
        "HEPH_Solid",
        f"{24:10d}{2:10d}{0:10d}{0:10d}{0:10d}{0:10d}{0:10d}{0:10d}{0.0:20.6f}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0:10d}{0:10d}{0:10d}",
        "/MAT/ELAST/1",
        "Linear_Elastic_Specimen",
        _fmt_f(rho),
        _fmt_f(E_GPa) + _fmt_f(nu),
        "/FUNCT/1",
        "Jaw_Pinch_Disp_mm",
        *[f"{tk:20.8f}{pk:20.8f}" for tk, pk in pinch_pts],
        "/FUNCT/2",
        "Upper_Jaw_Pull_Disp_mm",
        *[f"{tk:20.8f}{uk:20.8f}" for tk, uk in pull_pts],
        "/GRNOD/NODE/1",
        "Bar_Bottom_Fixed",
        *_write_id_list(bot_nodes),
        "/GRNOD/NODE/2",
        "Jaw_Front_Nodes",
        *_write_id_list(jaw_front_nodes),
        "/GRNOD/NODE/3",
        "Jaw_Back_Nodes",
        *_write_id_list(jaw_back_nodes),
        "/GRNOD/NODE/4",
        "Front_Master",
        _fmt_i(front_master),
        "/GRNOD/NODE/5",
        "Back_Master",
        _fmt_i(back_master),
        "/GRNOD/NODE/6",
        "Both_Masters",
        _fmt_i(front_master) + _fmt_i(back_master),
        "/GRNOD/NODE/7",
        "Bar_Contact_Nodes",
        *_write_id_list(bar_contact_nodes),
        "/GRNOD/PART/8",
        "Specimen_Bar_All_Nodes",
        _fmt_i(1),
        "/DAMP/1",
        "QuasiStatic_Bar_Rayleigh_Damp",
        f"{(4.0 if recoil else 400.0):20.6f}{2.0e-4:20.6f}{8:10d}{0:10d}{0:10d}{0:10d}",
        "/SURF/PART/EXT/1",
        "Jaws_Surface",
        _fmt_i(2) + _fmt_i(3),
        "/RBODY/1",
        "Front_Jaw_RBody",
        f"{front_master:10d}{0:10d}{0:10d}{0:10d}{0.002:20.6f}{2:10d}{0:10d}{1:10d}{0:10d}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0:10d}{0:10d}{0:10d}",
        "/RBODY/2",
        "Back_Jaw_RBody",
        f"{back_master:10d}{0:10d}{0:10d}{0:10d}{0.002:20.6f}{3:10d}{0:10d}{1:10d}{0:10d}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0:10d}{0:10d}{0:10d}",
        "/BCS/1",
        "Fix_Bar_Bottom",
        "   111 111         0         1",
        "/BCS/2",
        "Guide_Jaws_YZ_Only",
        "   100 111         0         6",
        "/IMPDISP/1",
        "Pinch_Front_PlusY",
        f"{1:10d}{'Y':>10s}{0:10d}{0:10d}{4:10d}{0:10d}{0:10d}",
        f"{1.0:20.6f}{1.0:20.6f}{0.0:20.6f}{1.0e20:20.6f}",
        "/IMPDISP/2",
        "Pinch_Back_MinusY",
        f"{1:10d}{'Y':>10s}{0:10d}{0:10d}{5:10d}{0:10d}{0:10d}",
        f"{1.0:20.6f}{-1.0:20.6f}{0.0:20.6f}{1.0e20:20.6f}",
        "/IMPDISP/3",
        "Pull_Jaws_Z",
        f"{2:10d}{'Z':>10s}{0:10d}{0:10d}{6:10d}{0:10d}{0:10d}",
        f"{1.0:20.6f}{1.0:20.6f}{0.0:20.6f}{1.0e20:20.6f}",
        "/INTER/TYPE7/1",
        "Grip_Specimen_StickSlip_Contact",
        f"{7:10d}{1:10d}{1:10d}{0:10d}{0:10d}{'':10s}{0:10d}{0:10d}{0:10d}{0:10d}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{'':20s}{0:10d}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0:10d}{0:10d}",
        f"{stfac:20.6f}{mu_s:20.6f}{0.20:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{'':7s}000{'':20s}{6:10d}{0.30:20.6f}{(1.0 if recoil else 0.30):20.6f}{0.0:20.6f}",
        f"{4:10d}{1:10d}{0.10:20.6f}{1:10d}{0:10d}{0:10d}{0.0:20.6f}{0:10d}",
        f"{mu_d:20.6f}{8.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0.0:20.6f}",
        "/TH/INTER/1",
        "Grip_Contact_Force",
        "DEF",
        _fmt_i(1),
        "/TH/NODE/2",
        "Bar_Top_Disp",
        "DZ",
        _fmt_i(bar_top_mid_node) + "          Bar_Top",
        "/TH/NODE/3",
        "Slip_Lip_Nodes",
        "DZ",
        f"{bar_lip_node:10d}{0:10d}Bar_Lip",
        f"{jaw_lip_node:10d}{0:10d}Jaw_Lip",
        *([f"{nid_map[(nx // 2, ny // 2, iz)]:10d}{0:10d}Axis_{iz:02d}"
           for iz in range(1, nz_free)] if recoil else []),
        *(["/TH/NODE/4", "Contact_Surfaces", "DY",
           f"{front_master:10d}{0:10d}JawFront", f"{back_master:10d}{0:10d}JawBack",
           *[f"{node:10d}{0:10d}Face_{side}_{node}"
             for side, iy in (("F", 0), ("B", ny)) for iz in range(nz_free, nz + 1)
             for ix in range(nx + 1) for node in [nid_map[ix, iy, iz]]]]
          if recoil else []),
        "/END",
    ]
    starter = "\n".join(lines) + "\n"

    engine_lines = [
        f"/RUN/{job[:70]}/1/",
        f"{t_end:20.6f}",
        "/VERS/2021",
        "/ANIM/DT",
        f"{0.0:20.6f}{t_end / 33.0:20.6f}",
        "/TFILE/4",
        f"{(0.05 if release_meta else t_end / 330.0):20.6f}",
        "/DT/NODA/CST/0",
        f"{0.90:20.6f}{(1.5e-4 if recoil else 3.5e-4):20.6f}",
        "/DT/INTER/CST/0",
        f"{0.90:20.6f}{(1.0e-4 if recoil else 2.5e-4):20.6f}",
        "/PRINT/-500",
        "/END",
    ]
    engine = "\n".join(engine_lines) + "\n"
    meta = {
        **release_meta,
        "mechanism": "coulomb_stick_slip",
        "t_clamp": t_clamp,
        "t_end": t_end,
        "t_ramp": t_ramp,
        "u_pull": u_pull,
        "stfac": round(stfac, 4),
        "mu_s": mu_s,
        "mu_d": round(mu_d, 4),
        "embed_length_mm": embed,
        "z_fixed_mm": round(z_fixed, 4),
        "z_upper_jaw_lip_mm": round(z_jaw_bot, 4),
        "z_bar_top_mm": round(z_bar_top, 4),
        "z_jaw_top_mm": round(z_jaw_top, 4),
        "bar_lip_node_id": int(bar_lip_node),
        "jaw_lip_node_id": int(jaw_lip_node),
    }
    return starter, engine, meta


def _build_cfrp_deck(spec: SampleSpec, job: str) -> tuple[str, str, dict[str, Any]]:
    """
    Build parameter-driven OpenCourant 4-ply CFRP + 3 cohesive adhesive interface deck:
      - Plies 1..4: /PROP/SOLID/1 + /MAT/ELAST + /FAIL/TENSSTRAIN (staggered by ExperimentSpec delam_stages)
      - Interfaces (Part 5): /PROP/CONNECT/2 (TYPE43) + /MAT/LAW59/5 + /FAIL/CONNECT/5 (IFAIL_SO=1 deletion)
      - Quasi-static acceleration: /AMS + /DT/AMS/0
    """
    ms = spec.experiment.material_specimen
    fr = spec.experiment.failure_rule
    L = float(ms.free_length_mm)
    W = float(ms.width_mm)
    T = float(ms.thickness_mm or 2.4)
    E_GPa = float(ms.elastic_modulus_MPa) / 1000.0
    nu = float(ms.poisson_ratio)
    rho = float(ms.density_kg_m3) * 1e-9

    nx = max(4, int(ms.tow_grid[0]))
    nz = 24
    coh_t = min(0.08, 0.035 * T)
    t_plies_total = T - 3.0 * coh_t
    # Connect configured delam_stages stiffness_drop_frac directly to outer ply thickness shares
    # (validator enforces 0.10 <= stiffness_drop_frac <= 0.36 and sum < 0.70 -> zero silent clipping).
    if len(fr.delam_stages) >= 2:
        f1 = float(fr.delam_stages[0].stiffness_drop_frac)
        f4 = float(fr.delam_stages[1].stiffness_drop_frac)
        f_core = 0.5 * (1.0 - f1 - f4)
        ply_thicknesses = [f1 * t_plies_total, f_core * t_plies_total, f_core * t_plies_total, f4 * t_plies_total]
    elif len(fr.delam_stages) == 1:
        f1 = float(fr.delam_stages[0].stiffness_drop_frac)
        f_rem = (1.0 - f1) / 3.0
        ply_thicknesses = [f1 * t_plies_total, f_rem * t_plies_total, f_rem * t_plies_total, f_rem * t_plies_total]
    else:
        eq = 0.25 * t_plies_total
        ply_thicknesses = [eq, eq, eq, eq]

    layer_thick = [
        ply_thicknesses[0],
        coh_t,
        ply_thicknesses[1],
        coh_t,
        ply_thicknesses[2],
        coh_t,
        ply_thicknesses[3],
    ]
    ys = [0.0]
    for dt in layer_thick:
        ys.append(ys[-1] + dt)
    ys_arr = np.array(ys, dtype=np.float64) - 0.5 * ys[-1]

    xs = np.linspace(-0.5 * W, 0.5 * W, nx + 1)
    zs = np.linspace(-0.5 * L, 0.5 * L, nz + 1)

    nodes: list[tuple[int, float, float, float]] = []
    nid_map: dict[tuple[int, int, int], int] = {}
    nid = 1
    bot_nodes: list[int] = []
    top_nodes: list[int] = []
    for iz, zv in enumerate(zs):
        for iy, yv in enumerate(ys_arr):
            for ix, xv in enumerate(xs):
                nodes.append((nid, float(xv), float(yv), float(zv)))
                nid_map[(ix, iy, iz)] = nid
                if iz == 0:
                    bot_nodes.append(nid)
                if iz == nz:
                    top_nodes.append(nid)
                nid += 1

    top_master = nid
    nodes.append((top_master, 0.0, 0.0, 0.5 * L + 2.0))
    nid += 1

    part_elems: dict[int, list[tuple[int, ...]]] = {p: [] for p in range(1, 6)}
    eid = 1
    ply_layer_to_part = {0: 1, 2: 2, 4: 3, 6: 4}
    for iz in range(nz):
        for iy in range(len(layer_thick)):
            pid = ply_layer_to_part.get(iy, 5)
            for ix in range(nx):
                if pid == 5:
                    # /PROP/CONNECT thickness normal along local Z (n1-n4 -> n5-n8 => +Y)
                    elem = (
                        eid,
                        nid_map[(ix, iy, iz)],
                        nid_map[(ix + 1, iy, iz)],
                        nid_map[(ix + 1, iy, iz + 1)],
                        nid_map[(ix, iy, iz + 1)],
                        nid_map[(ix, iy + 1, iz)],
                        nid_map[(ix + 1, iy + 1, iz)],
                        nid_map[(ix + 1, iy + 1, iz + 1)],
                        nid_map[(ix, iy + 1, iz + 1)],
                    )
                else:
                    elem = (
                        eid,
                        nid_map[(ix, iy, iz)],
                        nid_map[(ix + 1, iy, iz)],
                        nid_map[(ix + 1, iy + 1, iz)],
                        nid_map[(ix, iy + 1, iz)],
                        nid_map[(ix, iy, iz + 1)],
                        nid_map[(ix + 1, iy, iz + 1)],
                        nid_map[(ix + 1, iy + 1, iz + 1)],
                        nid_map[(ix, iy + 1, iz + 1)],
                    )
                part_elems[pid].append(elem)
                eid += 1

    eps_base = float(ms.failure_eng_strain or 0.0118)
    if len(fr.delam_stages) >= 2:
        p0 = float(fr.delam_stages[0].trigger_progress)
        p1 = float(fr.delam_stages[1].trigger_progress)
        e1 = max(0.55, min(0.76, 0.42 + 0.40 * p0)) * eps_base
        e4 = max(e1 / eps_base + 0.14, min(0.92, 0.52 + 0.44 * p1)) * eps_base
        ply_fail_strains = [
            round(e1, 6),
            round(1.06 * eps_base, 6),
            round(1.16 * eps_base, 6),
            round(e4, 6),
        ]
    elif len(fr.delam_stages) == 1:
        p0 = float(fr.delam_stages[0].trigger_progress)
        e1 = max(0.55, min(0.78, 0.42 + 0.40 * p0)) * eps_base
        ply_fail_strains = [
            round(e1, 6),
            round(1.06 * eps_base, 6),
            round(1.16 * eps_base, 6),
            round(0.94 * eps_base, 6),
        ]
    else:
        ply_fail_strains = [round(s * eps_base, 6) for s in (0.94, 0.99, 1.04, 0.96)]

    t_end = 20.0
    t_ramp = 1.5
    if fr.outcome == "完全断裂":
        u_max = round(max(2.2, 1.65 * eps_base * L), 4)
    else:
        # Intact CFRP must stay strictly below the lowest ply failure threshold so the solve
        # genuinely represents an unfractured elastic specimen rather than suppressing failure.
        min_ply_eps = min(ply_fail_strains)
        u_max = round(max(0.15, 0.72 * min_ply_eps * L), 4)
    t_grid = np.linspace(0.0, t_end, 41)
    u_grid = _smooth_pull_curve(t_grid, t_start=0.0, t_end=t_end, u_max=u_max, t_ramp=t_ramp)
    pull_pts = [(float(tk), float(uk)) for tk, uk in zip(t_grid, u_grid)]

    lines: list[str] = [
        "#RADIOSS STARTER",
        "/BEGIN",
        job[:80],
        "      2021         0",
        "                  kg                  mm                  ms",
        "                  kg                  mm                  ms",
        "/TITLE",
        f"OpenCourant CFRP 4-Ply Cohesive Delam & Progressive Fracture ({spec.sample_id})",
        "/NODE",
    ]
    for n, x, y, z in nodes:
        lines.append(f"{n:10d}{x:20.6f}{y:20.6f}{z:20.6f}")

    for pid in range(1, 6):
        lines.append(f"/BRICK/{pid}")
        for e in part_elems[pid]:
            lines.append("".join(f"{v:10d}" for v in e))

    for pid in range(1, 5):
        lines += [f"/PART/{pid}", f"CFRP_Ply_{pid}", f"{1:10d}{pid:10d}"]
    lines += [
        "/PART/5",
        "Epoxy_Cohesive_Interfaces",
        f"{2:10d}{5:10d}",
        "/PROP/SOLID/1",
        "HEPH_Solid_CFRP",
        f"{24:10d}{2:10d}{0:10d}{0:10d}{0:10d}{0:10d}{0:10d}{0:10d}{0.0:20.6f}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0:10d}{0:10d}{0:10d}",
        "/PROP/CONNECT/2",
        "Cohesive_Layer_Prop",
        f"{0:10d}{'':70s}{coh_t:20.6f}",
    ]

    for pid, eps_f in enumerate(ply_fail_strains, start=1):
        lines += [
            f"/MAT/ELAST/{pid}",
            f"CFRP_Ply_Mat_{pid}",
            _fmt_f(rho),
            _fmt_f(E_GPa) + _fmt_f(nu),
            f"/FAIL/TENSSTRAIN/{pid}",
            _fmt_f(eps_f * 0.96) + _fmt_f(eps_f) + _fmt_i(0) + _fmt_f(eps_f) + _fmt_f(eps_f * 1.05) + _fmt_i(1),
            _fmt_i(0) + _fmt_f(1.0) + _fmt_f(0.0),
            _fmt_i(0) + _fmt_f(1.0),
            _fmt_i(0),
        ]

    lines += [
        "/MAT/LAW59/5",
        "Epoxy_Cohesive_Connect",
        _fmt_f(1.20e-6),
        _fmt_f(3.5) + _fmt_f(1.3) + _fmt_i(0) + _fmt_i(0) + _fmt_f(0.0),
        _fmt_i(1) + _fmt_i(0) + _fmt_f(0.0),
        _fmt_i(3) + _fmt_i(4) + _fmt_f(0.0) + _fmt_f(1.0),
        "/FAIL/CONNECT/5",
        _fmt_f(0.12) + _fmt_f(2.0) + _fmt_f(1.0) + _fmt_i(0) + _fmt_i(0) + _fmt_i(1) + _fmt_i(0),
        _fmt_f(0.09) + _fmt_f(2.0) + _fmt_f(1.0) + _fmt_i(0),
        _fmt_f(0.0) + _fmt_f(0.0) + _fmt_f(0.0) + _fmt_f(0.0) + _fmt_f(0.0),
        _fmt_f(0.0) + _fmt_f(0.0) + _fmt_f(0.0),
        "/FUNCT/3",
        "Epoxy_Normal_Yield_GPa",
        f"{0.0:20.8f}{0.045:20.8f}",
        f"{1.0:20.8f}{0.045:20.8f}",
        "/FUNCT/4",
        "Epoxy_Shear_Yield_GPa",
        f"{0.0:20.8f}{0.035:20.8f}",
        f"{1.0:20.8f}{0.035:20.8f}",
        "/FUNCT/2",
        "Smooth_Top_Pull_mm",
        *[f"{tk:20.8f}{uk:20.8f}" for tk, uk in pull_pts],
        "/GRNOD/NODE/1",
        "Bottom_Fixed",
        *_write_id_list(bot_nodes),
        "/GRNOD/NODE/2",
        "Top_Grip_Nodes",
        *_write_id_list(top_nodes),
        "/GRNOD/NODE/3",
        "Top_Master",
        _fmt_i(top_master),
        "/RBODY/1",
        "Top_Rigid_Grip",
        f"{top_master:10d}{0:10d}{0:10d}{0:10d}{1.0e-3:20.6f}{2:10d}{0:10d}{1:10d}{0:10d}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0.0:20.6f}{0.0:20.6f}{0.0:20.6f}",
        f"{0:10d}{0:10d}{0:10d}",
        "/BCS/1",
        "Fix_Bottom",
        "   111 111         0         1",
        "/BCS/2",
        "Guide_Top_Z",
        "   110 111         0         3",
        "/IMPDISP/1",
        "Pull_Top_Z",
        f"{2:10d}{'Z':>10s}{0:10d}{0:10d}{3:10d}{0:10d}{0:10d}",
        f"{1.0:20.6f}{1.0:20.6f}{0.0:20.6f}{1.0e20:20.6f}",
        "/GRPART/PART/1",
        "All_Parts",
        _fmt_i(1) + _fmt_i(2) + _fmt_i(3) + _fmt_i(4) + _fmt_i(5),
        "/AMS",
        _fmt_i(1),
        "/TH/RBODY/1",
        "Top_Grip",
        "DEF",
        _fmt_i(1),
        "/END",
    ]
    starter = "\n".join(lines) + "\n"

    engine_lines = [
        f"/RUN/{job[:70]}/1/",
        f"{t_end:20.6f}",
        "/VERS/2021",
        "/ANIM/DT",
        f"{0.0:20.6f}{t_end / 40.0:20.6f}",
        "/ANIM/ELEM/VONM",
        "/TFILE/4",
        f"{t_end / 280.0:20.6f}",
        "/DT/AMS/0",
        f"{0.67:20.6f}{1.0e-3:20.6f}",
        "/PRINT/-500",
        "/END",
    ]
    engine = "\n".join(engine_lines) + "\n"
    meta = {
        "mechanism": "laminate_delam_progressive_burst",
        "t_end": t_end,
        "t_ramp": t_ramp,
        "u_max": u_max,
        "ply_fail_strains": ply_fail_strains,
        "coh_t_mm": round(coh_t, 4),
        "ply_thicknesses_mm": [round(pt, 4) for pt in ply_thicknesses],
    }
    return starter, engine, meta


def build_opencourant_rad_deck(spec: SampleSpec, *, job_name: str | None = None) -> tuple[str, str, dict[str, Any]]:
    """Generate verified native OpenCourant/Radioss starter & engine decks driven by ExperimentSpec."""
    job = (job_name or spec.sample_id)[:40]
    ac = spec.experiment.apparatus_clamp
    ms = spec.experiment.material_specimen
    if ac.clamp_state == "未夹紧":
        return _build_slip_deck(spec, job)
    if ms.material_family == "复材":
        return _build_cfrp_deck(spec, job)
    raise ValueError(
        f"OpenCourant solver handles unclamped stick-slip and CFRP cohesive delamination; "
        f"continuum {ms.material_family!r} (clamp={ac.clamp_state!r}) should route to backend='calculix'."
    )


def parse_vtk_erosion_series(vtk_paths: list[Path]) -> list[dict[str, int | str]]:
    """Parse PART_ID and EROSION_STATUS from anim_to_vtk_linuxa64 ASCII VTK snapshots."""
    snapshots: list[dict[str, int | str]] = []
    for vp in sorted(vtk_paths):
        lines = vp.read_text(encoding="utf-8", errors="ignore").splitlines()
        pids: list[int] = []
        eros: list[int] = []
        for idx, ln in enumerate(lines):
            if "SCALARS PART_ID" in ln:
                j = idx + 2
                while j < len(lines) and not lines[j].startswith(("SCALARS", "VECTORS", "CELL", "POINT")):
                    pids.extend(int(x) for x in lines[j].split())
                    j += 1
            elif "SCALARS EROSION_STATUS" in ln:
                j = idx + 2
                while j < len(lines) and not lines[j].startswith(("SCALARS", "VECTORS", "CELL", "POINT")):
                    eros.extend(int(x) for x in lines[j].split())
                    j += 1
        del_ply = sum(1 for p, e in zip(pids, eros) if p in (1, 2, 3, 4) and e == 0)
        del_coh = sum(1 for p, e in zip(pids, eros) if p == 5 and e == 0)
        snapshots.append(
            {
                "vtk": vp.name,
                "deleted_ply_bricks": del_ply,
                "deleted_cohesive_bricks": del_coh,
            }
        )
    return snapshots


def _read_radioss_th_csv(th_csv_path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with th_csv_path.open("r", encoding="utf-8", newline="") as fp:
        reader = csv.DictReader(fp)
        cols = list(reader.fieldnames or [])
        rows = list(reader)
    if len(rows) < 5:
        raise ValueError(f"OpenCourant TH CSV has too few rows: {len(rows)}")
    return cols, rows


def _recoil_nodes(cols, rows, mask, lip, trigger, loss):
    """Solve-derived axial stations and a conservative normal-gap check on both dies."""
    def channel(key):
        matches = [key] if key in cols else [c for c in cols if key in c]
        if len(matches) != 1:
            raise ValueError(f"Expected one recoil node channel for {key}")
        values = np.array([float(r[matches[0]]) for r in rows])[mask]
        if not np.isfinite(values).all():
            raise ValueError(f"Nonfinite recoil node {key}")
        return values

    axis = np.column_stack([np.zeros_like(lip), *[channel(f"Axis_{i:02d}") for i in range(1, 24)], lip])
    axis -= axis[0].copy()
    # Both rigid planes are initially 0.22 mm outside the undeformed surfaces.
    # A full plane underestimates distance to the finite die once a node exits.
    gaps = []
    for side, sign in (("Front", 1), ("Back", -1)):
        faces = [c for c in cols if f"Face_{side[0]}_" in c]
        if len(faces) != 45:
            raise ValueError("Incomplete recoil contact surface")
        face = np.column_stack([channel(c) for c in faces])
        gap = 0.22 + np.min(sign * face, axis=1) - sign * channel(f"Jaw{side}")
        if gap.min() <= 0 or gap[trigger] >= 0.20 or np.any(gap[loss:] < 0.20):
            raise ValueError("Expected normal clearance on both sides after unloading")
        gaps.append(gap)
    return axis, np.minimum(*gaps)


def parse_opencourant_slip_results(
    th_csv_path: Path,
    spec: SampleSpec,
    deck_meta: dict[str, Any],
    *,
    runtime_info: dict[str, Any] | None = None,
) -> PhysicalTrajectory:
    """Parse OpenCourant /INTER/TYPE7 unclamped stick-slip TH CSV into displacement-domain PhysicalTrajectory."""
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    cols, rows = _read_radioss_th_csv(th_csv_path)

    t = np.array([float(r["time"]) for r in rows], dtype=np.float64)
    ie = np.array([float(r["INTERNAL ENERGY"]) for r in rows], dtype=np.float64)
    ke = np.array([float(r["KINETIC ENERGY"]) for r in rows], dtype=np.float64)
    fc = np.array([float(r["FRICTIONAL CONTACT ENERGY"]) for r in rows], dtype=np.float64)
    ew = np.array([float(r.get("EXTERNAL WORK", 0.0)) for r in rows], dtype=np.float64)

    # Locate /TH/INTER/1 tangential Z impulse column (6th variable of Grip_Contact_Force: var 29)
    inter_cols = [c for c in cols if "Grip_Contact_Force" in c or "Grip_Specimen_StickSlip_Contact" in c]
    if len(inter_cols) < 6:
        raise ValueError(f"Expected 6 /TH/INTER/1 columns in {th_csv_path}, found {len(inter_cols)}")
    imp_z = np.array([float(r[inter_cols[5]]) for r in rows], dtype=np.float64)

    # Locate /TH/NODE/3 solved nodal Z displacements for Bar_Lip and Jaw_Lip (baseline-subtracted at t_clamp)
    bar_lip_cols = [c for c in cols if "Bar_Lip" in c]
    jaw_lip_cols = [c for c in cols if "Jaw_Lip" in c]
    if not bar_lip_cols or not jaw_lip_cols:
        raise ValueError(
            f"Expected /TH/NODE/3 'Bar_Lip' and 'Jaw_Lip' DZ columns in {th_csv_path} to measure "
            "true solved jaw-vs-specimen relative slip directly from FEM nodal motion."
        )
    bar_lip_dz_all = np.array([float(r[bar_lip_cols[0]]) for r in rows], dtype=np.float64)
    jaw_lip_dz_all = np.array([float(r[jaw_lip_cols[0]]) for r in rows], dtype=np.float64)

    t_clamp = float(deck_meta["t_clamp"])

    # Instantaneous axial contact force from impulse time derivative: F_z(t) = -d(impulse_z)/dt (kN)
    if ac.slip_mode != "natural" and (not np.isfinite(t).all() or np.any(np.diff(t) <= 0)):
        raise ValueError("Invalid release time history")
    signed_force = -np.gradient(imp_z, t)
    fz_all = np.maximum(0.0, signed_force)

    # Keep only the active pull phase (t >= t_clamp) and subtract end-of-clamping nodal baselines
    mask = t >= t_clamp - 1e-9
    bar_lip_pull = bar_lip_dz_all[mask]
    jaw_lip_pull = jaw_lip_dz_all[mask]
    bar_lip_rel = bar_lip_pull - float(bar_lip_pull[0])
    u_jaw = np.maximum(0.0, jaw_lip_pull - float(jaw_lip_pull[0]))
    nodal_slip_raw = np.maximum(0.0, u_jaw - bar_lip_rel)
    loads_raw = fz_all[mask]
    ke_pull = ke[mask]
    ie_pull = ie[mask]
    fc_pull = fc[mask]
    ew_pull = ew[mask]
    loads_raw[0] = 0.0

    # Identify exact complete pullout point (sustained zero contact force after slipping past ~75% embed)
    embed = float(ac.embed_length_mm)
    peak_raw = float(np.max(loads_raw)) if len(loads_raw) else 0.0
    zero_thresh = max(0.02, 0.015 * peak_raw)
    pullout_idx: int | None = None
    release = ac.slip_mode != "natural"
    recoil = ac.slip_mode == "specimen_recoil"
    release_fields = {}
    release_summary = {}
    if release:
        # Loss of traction can precede geometric exit by almost the entire embed.
        # Track the free tip separately from the contact reference at the lip.
        if deck_meta.get("slip_mode") != ac.slip_mode:
            raise ValueError("Slip release deck does not match slip_mode")
        top_col = next((c for c in cols if "Bar_Top" in c), None)
        if top_col is None:
            raise ValueError("Release requires solved Bar_Top displacement")
        top = np.array([float(r[top_col]) for r in rows])[mask]
        top -= top[0]
        if not all(np.isfinite(x).all() for x in (top, bar_lip_rel, u_jaw, loads_raw, ie_pull, ke_pull)):
            raise ValueError("Nonfinite release telemetry")
        trigger = int(np.searchsorted(t[mask], deck_meta["release_start_ms"]))
        # A reversal of friction is not loss of contact.
        active = np.flatnonzero(np.abs(signed_force[mask]) > 1e-5)
        loss = int(active[-1] + 1) if active.size else 0
        clear = np.flatnonzero(u_jaw - top >= embed)
        if not (0 < trigger < loss < len(u_jaw) and clear.size and loss < clear[0]
                and t[mask][loss] <= deck_meta["release_end_ms"] + 0.15):
            raise ValueError("Expected sustained unloading during pinch release before tip exit")
        pullout_idx = int(clear[0])
        if np.any(u_jaw[pullout_idx:] - top[pullout_idx:] < embed):
            raise ValueError("Tip re-entered the released jaw")
        crest = trigger + int(np.argmax(loads_raw[trigger:loss]))
        if recoil:
            axis, normal_gap = _recoil_nodes(cols, rows, mask, bar_lip_rel, trigger, loss)
            if (loads_raw[crest] < max(0.1, 0.8 * peak_raw) or top[trigger] - top[-1] < embed
                    or top[-1] + embed >= u_jaw[trigger] or u_jaw[-1] - u_jaw[trigger] > 0.05 * embed):
                raise ValueError("Specimen must recoil past the original jaw, without jaw withdrawal")
            release_fields.update(step_axis_mm=axis, step_normal_gap_mm=normal_gap)
        elif (loads_raw[crest] < max(0.1, 0.1 * peak_raw) or ms.yield_stress_MPa is None
              or peak_raw * 1000 / ms.area0_mm2 >= ms.yield_stress_MPa):
            raise ValueError("Insufficient residual load or elastic yield limit exceeded")
        if ac.slip_mode == "sudden_release" and (
            np.max(nodal_slip_raw[:loss]) > 0.05 * embed or loads_raw[crest] < 0.8 * peak_raw
        ):
            raise ValueError("Sudden release requires micro-slip and near-peak unloading")
        if ac.slip_mode == "gradual_release" and nodal_slip_raw[trigger] < 0.5 * embed:
            raise ValueError("Gradual release requires substantial prior slip")
        release_summary = dict(slip_mode=ac.slip_mode, release_trigger_step_idx=trigger,
                               release_crest_step_idx=crest, unload_step_idx=loss)
        release_fields["step_tip_mm"] = top
    else:
        for k in range(len(loads_raw)):
            if u_jaw[k] >= 0.75 * embed and float(np.max(loads_raw[k:])) <= zero_thresh:
                pullout_idx = k
                break

    # Enforce strict quasi-static KE / IE ceiling directly against internal energy over loaded slip states
    # (never substituting external work or frictional dissipation for internal energy).
    loaded_end = pullout_idx if (pullout_idx is not None and pullout_idx >= 2) else len(ke_pull)
    if recoil:
        # The free-end snap is dynamic. Audit the entire preload through pinch release onset.
        loaded_end = trigger + 1
        release_summary.update(energy_gate_through_step=trigger,
                               release_peak_ke_J=float(np.max(ke_pull[loaded_end:])),
                               normal_clear_step_idx=int(np.flatnonzero(normal_gap < 0.20)[-1] + 1))
    slip_energy_gate = validate_quasi_static_energy(
        ke_pull[:loaded_end],
        ie_pull[:loaded_end],
        max_ratio=spec.production.solver.max_ke_ie_ratio,
        min_ie_floor_J=0.05,
    )

    a0 = ms.area0_mm2
    E = ms.elastic_modulus_MPa
    nu = ms.poisson_ratio
    k_m = ac.machine_stiffness_kN_per_mm
    l_free_eff = effective_free_length_mm(ms.free_length_mm)
    c_spec = (1000.0 * l_free_eff) / (E * a0)

    n = len(u_jaw)
    loads = loads_raw.copy()
    if release:
        loads[loss:] = 0.0
    elif pullout_idx is not None:
        loads[pullout_idx:] = 0.0

    # Crosshead displacement = jaw displacement + machine compliance; reject snap-back rather than
    # silently clamping with maximum.accumulate (which would fabricate a different jaw trajectory).
    ch_disps = u_jaw + loads / k_m
    ch_disps[0] = 0.0
    neg_diffs = np.where(np.diff(ch_disps) < -1e-9)[0]
    if len(neg_diffs) > 0:
        bad_k = int(neg_diffs[0]) + 1
        raise ValueError(
            f"Slip snap-back instability at pull step {bad_k} "
            f"(u_jaw={float(u_jaw[bad_k]):.4f} mm, F={float(loads[bad_k]):.3f} kN, "
            f"ch={float(ch_disps[bad_k]):.4f} mm < prev_ch={float(ch_disps[bad_k - 1]):.4f} mm "
            f"at machine_stiffness={k_m} kN/mm) for {spec.sample_id!r}: "
            f"monotonic crosshead cannot follow sawtooth unloading steeper than machine_stiffness_kN_per_mm."
        )

    peak_idx = int(np.argmax(loads)) if n > 1 else 0
    gauge_els = np.zeros(n, dtype=np.float64)
    e_engs = np.zeros(n, dtype=np.float64)
    min_areas = np.ones(n, dtype=np.float64)
    eng_stresses = np.zeros(n, dtype=np.float64)
    true_strains = np.zeros(n, dtype=np.float64)
    true_stresses = np.zeros(n, dtype=np.float64)
    slips = np.zeros(n, dtype=np.float64)
    jaw_disps = np.zeros(n, dtype=np.float64)
    bar_lips = np.zeros(n, dtype=np.float64)
    rem_contacts = np.zeros(n, dtype=np.float64)
    eps_unis = np.zeros(n, dtype=np.float64)
    pulled_flags = np.zeros(n, dtype=np.int64)
    regimes: list[str] = []

    for k in range(n):
        is_out = (pullout_idx is not None) and (k >= pullout_idx)
        f_k = 0.0 if is_out else float(loads[k])
        s_eng = (f_k * 1000.0) / a0
        if recoil:
            g_el = axis[k, 18] - axis[k, 6]
            e_uni = g_el / ms.gauge_length_mm
        else:
            e_uni = s_eng / E
            g_el, _ = measure_elastic_elongations(e_uni, ms.free_length_mm, ms.gauge_span_mm)
        e_eng_act = g_el / ms.gauge_length_mm
        a_rat = (1.0 - nu * max(0.0, e_uni)) ** 2
        a_min = a0 * a_rat
        rem = 0.0 if is_out else max(0.0, embed - float(nodal_slip_raw[k]))
        # Use ONE consistent jaw trajectory (ch - F/k_m) and bar-lip trajectory (jaw - nodal_slip)
        # so ch - jaw == F/k_m AND jaw - bar_lip == nodal_slip hold simultaneously at every step.
        jaw_v = float(ch_disps[k]) if is_out else max(0.0, float(ch_disps[k]) - f_k / k_m)
        slip_v = float(ch_disps[k]) if is_out else float(nodal_slip_raw[k])
        bar_lip_v = 0.0 if is_out else max(0.0, jaw_v - slip_v)

        if release:
            slip_v = float(nodal_slip_raw[k])
            bar_lip_v = jaw_v - slip_v
            if recoil:
                bar_lip_v = float(bar_lip_rel[k])
                slip_v = jaw_v - bar_lip_v
            rem = 0.0 if k >= loss else max(0.0, embed + top[k] - jaw_v)

        gauge_els[k] = g_el
        e_engs[k] = e_eng_act
        min_areas[k] = a_rat
        eng_stresses[k] = s_eng
        true_strains[k] = math.log(1.0 + (e_eng_act if recoil else max(0.0, e_eng_act)))
        true_stresses[k] = (f_k * 1000.0) / max(1e-9, a_min)
        slips[k] = slip_v
        jaw_disps[k] = jaw_v
        bar_lips[k] = bar_lip_v
        rem_contacts[k] = rem
        eps_unis[k] = e_uni
        pulled_flags[k] = 1 if is_out else 0

    # Locate true sustained jaw-vs-specimen slip onset directly from relative slip displacement (>= 0.05 mm
    # sustained across consecutive steps) rather than waiting for peak friction load, so exported
    # unclamped_start_sec never lags behind genuine physical relative slip.
    slip_onset_thresh_mm = 0.05
    slip_onset_idx: int | None = None
    for k in range(1, n):
        win_end = min(n, k + 3)
        if slips[k] >= slip_onset_thresh_mm and bool(np.all(slips[k:win_end] >= slip_onset_thresh_mm)):
            slip_onset_idx = k
            break
    if slip_onset_idx is None:
        slip_onset_idx = max(1, peak_idx)

    for k in range(n):
        is_out = (pullout_idx is not None) and (k >= pullout_idx)
        if k == 0:
            regimes.append("idle")
        elif is_out:
            regimes.append("pulled_out")
        elif release and k >= loss:
            regimes.append("released")
        elif k < slip_onset_idx:
            regimes.append("toe_in" if k < max(2, slip_onset_idx // 3) else "elastic")
        else:
            regimes.append("stick_slip")

    pre_mask = loads > 1e-5
    min_a_pre = float(np.min(min_areas[pre_mask])) if np.any(pre_mask) else 1.0
    measured = MeasuredDeformation(
        gauge_stretch_ratio=round(float(np.max(e_engs)), 6),
        strain_distribution="均匀",
        min_neck_area_ratio=round(min_a_pre, 6),
        neck_zone_width_mm=0.0,
        neck_center_z_mm=round(spec.experiment.failure_rule.site_coord_mm, 3),
    )

    pullout_disp_mm = float(u_jaw[pullout_idx]) if pullout_idx is not None else None
    rt = runtime_info or {}
    summary: dict[str, Any] = {
        "mechanism": "coulomb_stick_slip",
        "solver_engine": "OpenCourant ARM64 Explicit FEM (/INTER/TYPE7 Ifric=4)",
        "opencourant_image": spec.production.solver.opencourant_image,
        "opencourant_resolved_image": rt.get("resolved_image_ref"),
        "opencourant_digest": rt.get("actual_digest"),
        "opencourant_expected_digest": spec.production.solver.opencourant_digest,
        "peak_load_kN": round(float(np.max(loads)), 6),
        "peak_step_idx": int(peak_idx),
        "slip_onset_step_idx": int(slip_onset_idx),
        "slip_onset_disp_mm": round(float(slips[slip_onset_idx]), 6),
        "energy_gate": slip_energy_gate,
        **release_summary,
        "pullout_step_idx": pullout_idx,
        "pullout_disp_mm": round(pullout_disp_mm, 4) if pullout_disp_mm is not None else None,
        "max_crosshead_disp_mm": round(float(ch_disps[-1]), 6),
        "max_extensometer_strain": round(float(np.max(e_engs)), 6),
        "total_frictional_energy_J": round(float(fc_pull[-1]), 6),
        "deck_calibration": deck_meta,
    }
    return PhysicalTrajectory(
        sample_id=spec.sample_id,
        backend="opencourant",
        provenance="opencourant_explicit_type7_slip",
        driver_mode="rigid_slide",
        experiment_sha256=experiment_physics_fingerprint(spec.experiment),
        disps_mm=ch_disps,
        loads_kN=loads,
        gauge_elongs_mm=gauge_els,
        extensometer_strains=e_engs,
        min_area_ratios=min_areas,
        local_neck_ratios=np.ones(n, dtype=np.float64),
        eng_stresses_MPa=eng_stresses,
        true_strains=true_strains,
        true_stresses_MPa=true_stresses,
        regimes=tuple(regimes),
        first_event_idx=slip_onset_idx,
        separation_idx=None,
        measured_deformation=measured,
        field_arrays={
            **release_fields,
            "step_slip_mm": slips,
            "step_jaw_disp_mm": jaw_disps,
            "step_bar_lip_mm": bar_lips,
            "step_rem_contact_mm": rem_contacts,
            "step_eps_uni": eps_unis,
            "step_is_pulled_out": pulled_flags,
            "pullout_step_idx": np.array(pullout_idx if pullout_idx is not None else -1, dtype=np.int64),
            "kinetic_energy_J": ke_pull,
            "internal_energy_J": ie_pull,
            "frictional_energy_J": fc_pull,
        },
        summary=summary,
        solver_config={**asdict(spec.production.solver), "sample_seed": int(spec.seed)},
    )


def parse_opencourant_cfrp_results(
    th_csv_path: Path,
    vtk_paths: list[Path],
    spec: SampleSpec,
    deck_meta: dict[str, Any],
    *,
    runtime_info: dict[str, Any] | None = None,
) -> PhysicalTrajectory:
    """
    Parse OpenCourant 4-ply + 3-cohesive-layer CFRP TH CSV & VTK erosion snapshots into
    displacement-domain PhysicalTrajectory (driver_mode='multi_tow_rigid'), enforcing the
    pre-fracture quasi-static energy gate (KE/IE <= max_ke_ie_ratio).
    """
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    fr = spec.experiment.failure_rule
    sv = spec.production.solver
    _, rows = _read_radioss_th_csv(th_csv_path)

    t = np.array([float(r["time"]) for r in rows], dtype=np.float64)
    ext_w = np.array([float(r["EXTERNAL WORK"]) for r in rows], dtype=np.float64)
    ie = np.array([float(r["INTERNAL ENERGY"]) for r in rows], dtype=np.float64)
    ke = np.array([float(r["KINETIC ENERGY"]) for r in rows], dtype=np.float64)

    t_end = float(deck_meta["t_end"])
    t_ramp = float(deck_meta["t_ramp"])
    u_max = float(deck_meta["u_max"])
    u_raw = _smooth_pull_curve(t, t_start=0.0, t_end=t_end, u_max=u_max, t_ramp=t_ramp)
    du = np.gradient(u_raw)
    load_raw = np.where(du > 1e-8, np.gradient(ext_w) / np.maximum(du, 1e-8), 0.0)
    load_raw[:2] = 0.0
    load_raw = np.maximum(0.0, load_raw)

    # Locate main peak and first fracture onset (first sharp load drop >= 15% of local peak or KE spike)
    peak_idx = int(np.argmax(load_raw))
    peak_load = float(load_raw[peak_idx])
    if peak_load <= 0.1:
        raise ValueError(f"OpenCourant CFRP peak load too low: {peak_load:.4f} kN")

    # Locate sustained complete separation after peak_idx: load must stay <= sep_thresh through the tail
    # (rejects transient zero followed by reloading).
    sep_raw_idx: int | None = None
    sep_thresh = max(0.35, 0.025 * peak_load)
    for k in range(peak_idx + 1, len(load_raw)):
        if load_raw[k] <= sep_thresh and float(np.max(load_raw[k:])) <= sep_thresh:
            sep_raw_idx = k
            break

    # Parse real VTK element erosion counts
    vtk_snaps = parse_vtk_erosion_series(vtk_paths)
    final_del_ply = int(vtk_snaps[-1]["deleted_ply_bricks"]) if vtk_snaps else 0
    final_del_coh = int(vtk_snaps[-1]["deleted_cohesive_bricks"]) if vtk_snaps else 0

    if fr.outcome == "完全断裂" and sep_raw_idx is None:
        tail_max = float(np.max(load_raw[peak_idx + 1 :])) if peak_idx + 1 < len(load_raw) else float(load_raw[-1])
        raise ValueError(
            f"OpenCourant CFRP run did not reach sustained complete separation by u_max={u_max}mm "
            f"(end load={load_raw[-1]:.3f} kN, post-peak tail max={tail_max:.3f} kN, peak={peak_load:.3f} kN)"
        )
    if fr.outcome != "完全断裂" and (
        sep_raw_idx is not None or final_del_ply > 0 or final_del_coh > 0 or float(load_raw[-1]) < 0.50 * peak_load
    ):
        raise ValueError(
            f"OpenCourant CFRP run exhibited fracture/erosion (sep_raw_idx={sep_raw_idx}, "
            f"deleted_ply_bricks={final_del_ply}, deleted_cohesive_bricks={final_del_coh}, "
            f"end_load={load_raw[-1]:.3f} kN vs peak={peak_load:.3f} kN), "
            f"contradicting requested intact outcome={fr.outcome!r}."
        )

    # Determine pre-failure segment end strictly from independent mechanical load history (NEVER using KE/IE
    # to truncate itself!). For intact CFRP, validate the full loaded trajectory; for fracturing CFRP, stop
    # at the first true load drop >= 8% relative to running peak after >= 15% of global peak.
    if fr.outcome == "完全断裂":
        pre_failure_end = peak_idx
        running_peak = 0.0
        for k in range(2, peak_idx + 1):
            if load_raw[k] > running_peak:
                running_peak = float(load_raw[k])
            elif running_peak >= 0.15 * peak_load and load_raw[k] < 0.92 * running_peak:
                pre_failure_end = max(1, k - 1)
                break
    else:
        pre_failure_end = len(load_raw) - 1

    # STRICT quasi-static energy gate on the intact pre-failure loading segment [0 .. pre_failure_end] inclusive
    pre_energy_gate = validate_quasi_static_energy(
        ke[: pre_failure_end + 1],
        ie[: pre_failure_end + 1],
        max_ratio=sv.max_ke_ie_ratio,
    )

    # Assemble clean displacement-domain trajectory aligned with scheduler's multi_tow_rigid contract:
    #   [0 .. n_pre] = pre-rupture loading (preserving real OpenCourant load-displacement & delam drops)
    #   [n_pre+1 .. n_pre+prog] = prog_steps progressive rupture frames ending at exact 0 kN separation
    is_fractured = fr.outcome == "完全断裂" and sep_raw_idx is not None
    prog_steps = max(1, fr.progression_steps or 1) if is_fractured else 1

    # Choose the contiguous pre-rupture prefix [0 .. pre_end_raw] just before final catastrophic collapse.
    # Under finite machine stiffness k_m, a displacement-controlled monotonic crosshead ch = u + F/k_m
    # must stay non-decreasing across every adjacent raw step up to peak load; if a soft frame causes
    # crosshead snap-back during a pre-peak delamination drop, fail loudly rather than skipping points
    # and linearly interpolating across the unreachable gap.
    a0 = ms.area0_mm2
    E0 = ms.elastic_modulus_MPa
    nu = ms.poisson_ratio
    k_m = ac.machine_stiffness_kN_per_mm
    l_free_eff = effective_free_length_mm(ms.free_length_mm)

    raw_limit = (sep_raw_idx - 1) if sep_raw_idx is not None else (len(u_raw) - 1)
    ch_raw_all = u_raw + load_raw / k_m
    pre_end_raw = 0
    ch_run_max = float(ch_raw_all[0])
    for k in range(1, raw_limit + 1):
        if k > peak_idx and load_raw[k] < 0.15 * peak_load:
            break
        if float(ch_raw_all[k]) < ch_run_max - 1e-12:
            if k <= peak_idx:
                raise ValueError(
                    f"Pre-rupture snap-back instability at raw step {k} "
                    f"(u={float(u_raw[k]):.4f} mm, F={float(load_raw[k]):.3f} kN, "
                    f"ch={float(ch_raw_all[k]):.4f} mm < ch_max={ch_run_max:.4f} mm at "
                    f"machine_stiffness={k_m} kN/mm) for {spec.sample_id!r}: "
                    f"monotonic crosshead cannot traverse a pre-peak delamination snap-back gap "
                    f"without fabricating interpolated states; increase machine_stiffness_kN_per_mm."
                )
            # Post-peak catastrophic snap-back onset: stop contiguously before the jump
            break
        pre_end_raw = k
        ch_run_max = float(ch_raw_all[k])
    if pre_end_raw < 3:
        raise ValueError(
            f"OpenCourant CFRP has fewer than 4 contiguous monotonic crosshead equilibrium states "
            f"at machine_stiffness={k_m} kN/mm for {spec.sample_id!r}."
        )
    u_pre_end = float(u_raw[pre_end_raw])

    # Detect actual solved pre-collapse load-drop events inside [0 .. pre_end_raw] using
    # local peak-to-trough unloading (>= 2.5% drop from established local peak, >= 8 raw steps apart)
    # so both sharp 1-step drops and multi-step ply/cohesive unloadings are captured directly.
    delam_drop_steps: list[int] = []
    local_pk = 0.0
    local_pk_idx = 0
    in_drop = False
    for k in range(4, peak_idx):
        fk = float(load_raw[k])
        if not in_drop:
            if fk >= local_pk:
                local_pk = fk
                local_pk_idx = k
            elif local_pk >= 0.15 * peak_load and (local_pk - fk) >= 0.025 * local_pk:
                if not delam_drop_steps or (k - delam_drop_steps[-1]) >= 8:
                    delam_drop_steps.append(k)
                in_drop = True
                local_pk = fk
                local_pk_idx = k
        else:
            if fk < local_pk:
                local_pk = fk
                local_pk_idx = k
            elif fk > local_pk * 1.005:
                # Reloading resumed after unloading trough
                in_drop = False
                local_pk = fk
                local_pk_idx = k

    # Resample pre-rupture OpenCourant response strictly along the contiguous prefix [0 .. pre_end_raw].
    # Every adjacent raw segment [k, k+1] has non-decreasing ch = u + F/k_m with zero skipped holes,
    # so linear interpolation of (u, f) stays strictly on solved adjacent segments and preserves ch monotonicity.
    n_pre = 240
    src_u_pre = u_raw[: pre_end_raw + 1]
    src_f_pre = load_raw[: pre_end_raw + 1]
    u_pre_grid = np.linspace(0.0, u_pre_end, n_pre + 1)
    f_pre_grid = np.interp(u_pre_grid, src_u_pre, src_f_pre)
    f_pre_grid[0] = 0.0
    # Guarantee positive load right before rupture so verify_trajectory_physics pre-fracture invariant holds
    if f_pre_grid[-1] < 0.15 * peak_load:
        raise ValueError(
            f"OpenCourant CFRP pre-rupture endpoint load fell to {f_pre_grid[-1]:.4f} kN (< 15% of peak {peak_load:.3f} kN)."
        )

    # Derive delamination indices strictly from solved OpenCourant pre-peak load drops.
    # Never fabricate synthetic delamination events when the solver produced zero drops!
    delam_prog_indices: list[int] = []
    if fr.delam_stages:
        if not delam_drop_steps:
            raise ValueError(
                f"OpenCourant CFRP solve produced zero pre-peak delamination load drops for {spec.sample_id!r}, "
                f"contradicting configured delam_stages ({len(fr.delam_stages)} stages)."
            )
        pre_grid_idx = np.arange(n_pre + 1, dtype=np.float64)
        for k_raw in delam_drop_steps[: len(fr.delam_stages)]:
            mapped_idx = int(round(float(np.interp(float(u_raw[k_raw]), u_pre_grid, pre_grid_idx))))
            mapped_idx = max(2, min(n_pre - 2, mapped_idx))
            if not delam_prog_indices or mapped_idx > delam_prog_indices[-1] + 2:
                delam_prog_indices.append(mapped_idx)

    disps: list[float] = []
    jaw_disps: list[float] = []
    loads: list[float] = []
    gauge_els: list[float] = []
    e_engs: list[float] = []
    min_areas: list[float] = []
    local_necks: list[float] = []
    eng_stresses: list[float] = []
    true_strains: list[float] = []
    true_stresses: list[float] = []
    regimes: list[str] = []
    eps_unis: list[float] = []
    active_delam: list[int] = []
    wedge_open: list[float] = []
    rupture_step: list[int] = []
    fully_sep: list[int] = []

    for k in range(n_pre + 1):
        u_k = float(u_pre_grid[k])
        f_k = float(f_pre_grid[k])
        ch_k = 0.0 if k == 0 else (u_k + f_k / k_m)
        eps_u = u_k / max(1e-9, l_free_eff)
        g_el, _ = measure_elastic_elongations(eps_u, ms.free_length_mm, ms.gauge_span_mm)
        e_eng = g_el / ms.gauge_length_mm
        a_rat = (1.0 - nu * eps_u) ** 2
        s_eng = (f_k * 1000.0) / a0
        s_true = (f_k * 1000.0) / max(1e-9, a_rat * a0)
        e_true = math.log(1.0 + max(0.0, e_eng))

        act_st = 0
        w_open = 0.0
        reg = "idle" if k == 0 else ("toe_in" if k < 10 else "elastic")
        for st_idx, k_tr in enumerate(delam_prog_indices, start=1):
            if k >= k_tr:
                act_st = st_idx
                w_open = smoothstep(0.0, 5.0, float(k - k_tr))
                reg = "delam_drop" if (k - k_tr) <= 4 else "delam_reload"

        disps.append(ch_k)
        jaw_disps.append(u_k)
        loads.append(f_k)
        gauge_els.append(g_el)
        e_engs.append(e_eng)
        min_areas.append(a_rat)
        local_necks.append(1.0)
        eng_stresses.append(s_eng)
        true_strains.append(e_true)
        true_stresses.append(s_true)
        regimes.append(reg)
        eps_unis.append(eps_u)
        active_delam.append(act_st)
        wedge_open.append(w_open)
        rupture_step.append(-1)
        fully_sep.append(0)

    tear_start_idx: int | None = None
    sep_idx: int | None = None
    if is_fractured and sep_raw_idx is not None:
        # Derive exact surviving cross-sectional area fractions from the same deterministic tow_grid_partitions
        # used by post_fracture/render so exported min_area_ratio & true_stress_MPa match visible surviving tows.
        nx_t, ny_t = ms.tow_grid
        raw_w, raw_t, snap_step = tow_grid_partitions(nx_t, ny_t, spec.seed, prog_steps)
        tow_areas = np.array(
            [float(raw_w[ix] * raw_t[iy]) for ix in range(nx_t) for iy in range(ny_t)],
            dtype=np.float64,
        )

        tear_start_idx = len(disps)
        u_sep_raw = float(u_raw[sep_raw_idx])
        u_collapse_span = u_sep_raw - u_pre_end
        if u_collapse_span <= 1e-6:
            raise ValueError(
                f"OpenCourant CFRP collapse span too narrow ({u_collapse_span:.6f} mm) to resolve "
                f"progression_steps={prog_steps} between u_pre_end={u_pre_end:.6f} and u_sep={u_sep_raw:.6f}."
            )
        for df in range(prog_steps):
            frac_d = (df + 1) / prog_steps
            u_probe = u_pre_end + frac_d * u_collapse_span
            if df < prog_steps - 1:
                f_k = float(np.interp(u_probe, u_raw, load_raw))
                if f_k <= 1e-5:
                    raise ValueError(
                        f"OpenCourant CFRP interpolated load dropped to {f_k:.6f} kN at intermediate rupture step "
                        f"{df + 1}/{prog_steps} (u={u_probe:.6f} mm <= u_sep={u_sep_raw:.6f} mm); "
                        "cannot fabricate empirical loads — reduce progression_steps or refine solver output."
                    )
                # Under monotonic crosshead control, an intermediate loaded equilibrium state (u_probe, f_k)
                # is physically reachable ONLY if ch_k = u_probe + f_k/k_m >= previous crosshead. Never detach
                # jaw displacement from u_probe or place loaded states past u_sep_raw!
                ch_k = u_probe + f_k / k_m
                if ch_k < disps[-1] - 1e-9:
                    raise ValueError(
                        f"Snap-back instability during CFRP collapse at step {df + 1}/{prog_steps}: "
                        f"u_probe + F/k_m = {ch_k:.6f} mm < previous crosshead {disps[-1]:.6f} mm "
                        f"(machine_stiffness={k_m} kN/mm cannot maintain monotonic quasi-static equilibrium "
                        f"across progression_steps={prog_steps}; use progression_steps=1 for dynamic snap-through "
                        "or a stiffer load frame)."
                    )
                u_jaw_k = u_probe
                surv_frac = float(np.sum(tow_areas[snap_step > df]))
                eps_u = u_jaw_k / max(1e-9, l_free_eff)
                g_el, _ = measure_elastic_elongations(eps_u, ms.free_length_mm, ms.gauge_span_mm)
                e_eng = g_el / ms.gauge_length_mm
                a_plate = a0 * ((1.0 - nu * eps_u) ** 2)
                a_surv = surv_frac * a_plate
                s_eng = (f_k * 1000.0) / a0
                s_true = (f_k * 1000.0) / max(1e-9, a_surv)

                disps.append(ch_k)
                jaw_disps.append(u_jaw_k)
                loads.append(f_k)
                gauge_els.append(g_el)
                e_engs.append(e_eng)
                min_areas.append(a_surv / a0)
                local_necks.append(surv_frac)
                eng_stresses.append(s_eng)
                true_strains.append(math.log(1.0 + max(0.0, e_eng)))
                true_stresses.append(s_true)
                regimes.append("fracture")
                eps_unis.append(eps_u)
                active_delam.append(len(delam_prog_indices))
                wedge_open.append(1.0 if delam_prog_indices else 0.0)
                rupture_step.append(df)
                fully_sep.append(0)
            else:
                sep_idx = len(disps)
                ch_k = max(disps[-1], u_sep_raw)
                disps.append(ch_k)
                jaw_disps.append(ch_k)
                loads.append(0.0)
                gauge_els.append(0.0)
                e_engs.append(0.0)
                min_areas.append(0.0)
                local_necks.append(0.0)
                eng_stresses.append(0.0)
                true_strains.append(0.0)
                true_stresses.append(0.0)
                regimes.append("fracture")
                eps_unis.append(0.0)
                active_delam.append(len(delam_prog_indices))
                wedge_open.append(1.0 if delam_prog_indices else 0.0)
                rupture_step.append(prog_steps - 1)
                fully_sep.append(1)

    loads_arr = np.array(loads, dtype=np.float64)
    e_engs_arr = np.array(e_engs, dtype=np.float64)
    min_areas_arr = np.array(min_areas, dtype=np.float64)
    # D4 (min_neck_area_ratio) must measure intact full-section material necking ONLY (never post-fracture
    # residual surviving-tow area fractions), so it remains invariant to progression_steps.
    intact_loads = loads_arr[: n_pre + 1]
    intact_areas = min_areas_arr[: n_pre + 1]
    pre_mask = intact_loads > 1e-5
    min_a_pre = float(np.min(intact_areas[pre_mask])) if np.any(pre_mask) else 1.0

    post_ke_peak = float(np.max(ke[pre_failure_end + 1 :])) if pre_failure_end + 1 < len(ke) else 0.0
    ie_peak = float(np.max(ie)) if len(ie) else 1.0

    measured = MeasuredDeformation(
        gauge_stretch_ratio=round(float(np.max(e_engs_arr)), 6),
        strain_distribution="均匀",
        min_neck_area_ratio=round(min_a_pre, 6),
        neck_zone_width_mm=0.0,
        neck_center_z_mm=round(fr.site_coord_mm, 3),
    )

    rt = runtime_info or {}
    summary: dict[str, Any] = {
        "mechanism": "laminate_delam_progressive_burst",
        "solver_engine": "OpenCourant ARM64 Explicit FEM (4-Ply + /MAT/LAW59 /FAIL/CONNECT)",
        "opencourant_image": sv.opencourant_image,
        "opencourant_resolved_image": rt.get("resolved_image_ref"),
        "opencourant_digest": rt.get("actual_digest"),
        "opencourant_expected_digest": sv.opencourant_digest,
        "peak_load_kN": round(float(np.max(loads_arr)), 6),
        "pre_failure_end_raw_idx": pre_failure_end,
        "pre_fracture_energy_gate": pre_energy_gate,
        "post_fracture_ke_release_ratio": round(post_ke_peak / max(1e-9, ie_peak), 4),
        "deleted_ply_bricks": final_del_ply,
        "deleted_cohesive_bricks": final_del_coh,
        "detected_raw_load_drop_steps": delam_drop_steps,
        "tear_start_step_idx": tear_start_idx,
        "full_sep_step_idx": sep_idx,
        "deck_calibration": deck_meta,
    }
    first_event_idx = delam_prog_indices[0] if delam_prog_indices else (tear_start_idx or n_pre)
    return PhysicalTrajectory(
        sample_id=spec.sample_id,
        backend="opencourant",
        provenance="opencourant_explicit_cfrp_cohesive",
        driver_mode="multi_tow_rigid",
        experiment_sha256=experiment_physics_fingerprint(spec.experiment),
        disps_mm=np.array(disps, dtype=np.float64),
        loads_kN=loads_arr,
        gauge_elongs_mm=np.array(gauge_els, dtype=np.float64),
        extensometer_strains=e_engs_arr,
        min_area_ratios=min_areas_arr,
        local_neck_ratios=np.array(local_necks, dtype=np.float64),
        eng_stresses_MPa=np.array(eng_stresses, dtype=np.float64),
        true_strains=np.array(true_strains, dtype=np.float64),
        true_stresses_MPa=np.array(true_stresses, dtype=np.float64),
        regimes=tuple(regimes),
        first_event_idx=first_event_idx,
        separation_idx=sep_idx,
        measured_deformation=measured,
        field_arrays={
            "step_jaw_disp_mm": np.array(jaw_disps, dtype=np.float64),
            "step_eps_uni": np.array(eps_unis, dtype=np.float64),
            "step_active_delam_stage": np.array(active_delam, dtype=np.int64),
            "step_wedge_open_frac": np.array(wedge_open, dtype=np.float64),
            "step_rupture_step": np.array(rupture_step, dtype=np.int64),
            "step_fully_separated": np.array(fully_sep, dtype=np.int64),
            "delam_step_indices": np.array(delam_prog_indices, dtype=np.int64),
            "n_pre_steps": np.array(n_pre, dtype=np.int64),
            "prog_steps": np.array(prog_steps, dtype=np.int64),
            "raw_kinetic_energy_J": ke,
            "raw_internal_energy_J": ie,
        },
        summary=summary,
        solver_config={**asdict(sv), "sample_seed": int(spec.seed)},
    )


def parse_opencourant_th_csv(th_csv_path: Path, spec: SampleSpec) -> PhysicalTrajectory:
    """
    Parse simplified generic tabular CSV (disp_mm, load_kN, gauge_elong_mm, min_area_ratio,
    kinetic_energy_J, internal_energy_J) into PhysicalTrajectory for lightweight offline contract tests.
    """
    ms = spec.experiment.material_specimen
    sv = spec.production.solver
    a0 = ms.area0_mm2
    with th_csv_path.open("r", encoding="utf-8", newline="") as fp:
        rows = list(csv.DictReader(fp))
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
    true_strains = np.where(
        min_area > 1e-6,
        np.maximum(np.log1p(np.maximum(0.0, e_engs)), -np.log(np.maximum(1e-6, min_area))),
        0.0,
    )
    regimes = tuple(r.get("regime", "loading") or "loading" for r in rows)

    peak_i = int(np.argmax(loads))
    sep_idx: int | None = None
    if spec.experiment.failure_rule.outcome == "完全断裂":
        for k in range(peak_i + 1, len(loads)):
            if loads[k] <= 1e-5 and float(np.max(loads[k:])) <= 1e-5:
                sep_idx = k
                break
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
        first_event_idx=peak_i,
        separation_idx=sep_idx,
        measured_deformation=measured,
        field_arrays={"kinetic_energy_J": ke, "internal_energy_J": ie},
        summary={"peak_load_kN": round(float(np.max(loads)), 6), "energy_gate": energy_report},
        solver_config={**asdict(sv), "sample_seed": int(spec.seed)},
    )


class OpenCourantSolver:
    """OrbStack/Docker ARM64 OpenCourant explicit FEM solver."""

    name = "opencourant"

    def solve(
        self,
        spec: SampleSpec,
        out_dir: Path,
        *,
        force_rerun: bool = False,
    ) -> PhysicalTrajectory:
        sv = spec.production.solver
        if not isinstance(sv.opencourant_digest, str) or not sv.opencourant_digest.strip().startswith("sha256:"):
            raise OpenCourantUnavailableError(
                f"OpenCourantSolver.solve requires a pinned sha256 opencourant_digest; got {sv.opencourant_digest!r}"
            )
        job = spec.sample_id[:36]
        oc_dir = out_dir / "opencourant" / spec.sample_id
        oc_dir.mkdir(parents=True, exist_ok=True)

        starter_text, engine_text, deck_meta = build_opencourant_rad_deck(spec, job_name=job)
        deck_hash = hashlib.sha256(
            f"{sv.opencourant_image}|{sv.opencourant_digest}|{sv.mpi_ranks}\n{starter_text}\n{engine_text}".encode("utf-8")
        ).hexdigest()

        hash_path = oc_dir / f"{job}.deck.sha256"
        run_meta_path = oc_dir / f"{job}.run_meta.json"
        th_csv_path = oc_dir / f"{job}T01.csv"
        cached_ok = (
            not force_rerun
            and th_csv_path.is_file()
            and hash_path.is_file()
            and run_meta_path.is_file()
            and hash_path.read_text(encoding="utf-8").strip() == deck_hash
        )

        solve_seconds = 0.0
        runtime_info: dict[str, Any] = {}
        if cached_ok:
            try:
                runtime_info = json.loads(run_meta_path.read_text(encoding="utf-8"))
                if sv.opencourant_digest and runtime_info.get("actual_digest") != sv.opencourant_digest:
                    cached_ok = False
            except Exception:
                cached_ok = False

        if not cached_ok:
            health = check_opencourant_runtime(sv.opencourant_image, expected_digest=sv.opencourant_digest)
            if not health.ready or not health.docker_bin or not health.resolved_image_ref:
                raise OpenCourantUnavailableError(
                    f"OpenCourant explicit FEM runtime not ready ({health.detail}). "
                    "Ensure OrbStack is running (`orbctl start`) and image "
                    f"{sv.opencourant_image} matching expected digest {sv.opencourant_digest or '<unpinned>'} is pulled."
                )

            # Clean stale artifacts from previous runs of this job
            for old in oc_dir.glob(f"{job}*"):
                if old.is_file():
                    old.unlink()
            (oc_dir / f"{job}_0000.rad").write_text(starter_text, encoding="utf-8")
            (oc_dir / f"{job}_0001.rad").write_text(engine_text, encoding="utf-8")

            ranks = max(1, min(8, int(sv.mpi_ranks)))
            container_cmd = (
                "set -e; "
                f"starter -i {job}_0000.rad -np {ranks} > starter.log 2>&1; "
                f"mpirun --allow-run-as-root -np {ranks} engine_ompi -i {job}_0001.rad > engine.log 2>&1; "
                f"th_to_csv_linuxa64 {job}T01; "
                f"for a in {job}A[0-9][0-9][0-9]; do [ -f \"$a\" ] && anim_to_vtk_linuxa64 \"$a\" > \"${{a}}.vtk\"; done"
            )
            cmd = [
                health.docker_bin,
                "run",
                "--rm",
                "-v",
                f"{oc_dir.resolve()}:/work",
                "-w",
                "/work",
                health.resolved_image_ref,
                "bash",
                "-c",
                container_cmd,
            ]
            t0 = time.monotonic()
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=sv.timeout_sec,
                env=_docker_env(),
            )
            solve_seconds = round(time.monotonic() - t0, 3)
            if proc.returncode != 0 or not th_csv_path.is_file():
                diag_chunks = [proc.stdout[-800:], proc.stderr[-800:]]
                for log_name in ("starter.log", "engine.log", f"{job}_0000.out", f"{job}_0001.out"):
                    lp = oc_dir / log_name
                    if lp.is_file():
                        txt = lp.read_text(encoding="utf-8", errors="ignore")
                        errs = [ln for ln in txt.splitlines() if any(k in ln.upper() for k in ("ERROR", "TERMIN", "NORMAL"))]
                        diag_chunks.append(f"--- {log_name} ---\n" + "\n".join(errs[-15:] or txt.splitlines()[-15:]))
                raise RuntimeError(f"OpenCourant failed (exit={proc.returncode}):\n" + "\n".join(diag_chunks))
            runtime_info = {
                "actual_digest": health.actual_digest,
                "resolved_image_ref": health.resolved_image_ref,
                "docker_bin": health.docker_bin,
                "solve_seconds": solve_seconds,
            }
            hash_path.write_text(deck_hash + "\n", encoding="utf-8")
            run_meta_path.write_text(json.dumps(runtime_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        vtk_paths = sorted(oc_dir.glob(f"{job}A*.vtk"))
        if spec.experiment.apparatus_clamp.clamp_state == "未夹紧":
            traj = parse_opencourant_slip_results(th_csv_path, spec, deck_meta, runtime_info=runtime_info)
        else:
            traj = parse_opencourant_cfrp_results(th_csv_path, vtk_paths, spec, deck_meta, runtime_info=runtime_info)

        traj.summary["solve_seconds"] = solve_seconds
        traj.summary["cached"] = cached_ok
        traj.summary["mpi_ranks"] = int(sv.mpi_ranks)
        return save_physical_trajectory(traj, out_dir)
