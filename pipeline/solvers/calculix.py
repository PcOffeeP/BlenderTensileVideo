"""
CalculiX 2.23 3D NLGEOM C3D8I Finite Element Continuum Solver (pure displacement domain).

Preserves all verified Track 1 FEA invariants:
  - C3D8I incompatible-mode hexahedra preventing hourglass divergence
  - Exact nodal planes on gauge_span_mm endpoints (including off-center imperfection full-Z mode)
  - Fixed-width Fortran .frd nodal displacement parsing + MIDBOUND full-perimeter shoelace area integral
  - 48-step bisection root-finding at exact failure_true_strain cutoff
  - Pure displacement-domain PhysicalTrajectory output (zero dependency on video seconds or fps!)
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import subprocess
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.spec.definitions import MeasuredDeformation, SampleSpec, experiment_physics_fingerprint

from .base import PhysicalTrajectory, save_physical_trajectory

CCX_BIN = Path(os.environ.get("CCX_BIN", "/opt/miniconda3/envs/calculix/bin/ccx"))


def build_c3d8i_octant_mesh(spec: SampleSpec) -> dict[str, Any]:
    ms = spec.experiment.material_specimen
    assert ms.thickness_mm is not None, "3D bar mesh expects rectangular thickness_mm"
    lx = ms.width_mm * 0.5
    ly = ms.thickness_mm * 0.5
    lz = ms.free_length_mm * 0.5
    g0, g1 = ms.gauge_span_mm
    z0 = float(ms.imperfection_center_z_mm)
    nx, ny, nz_g, nz_o = spec.production.solver.fea_mesh_resolution

    xs = np.linspace(0.0, lx, nx + 1)
    ys = np.linspace(0.0, ly, ny + 1)
    full_z_mode = abs(z0) > 1e-6 or abs(g0 + g1) > 1e-6

    if not full_z_mode:
        lg = ms.gauge_length_mm * 0.5
        nz = nz_g + nz_o
        ug = np.linspace(0.0, 1.0, nz_g + 1)
        zg = lg * (0.52 * ug + 0.48 * (ug ** 1.65))
        uo = np.linspace(0.0, 1.0, nz_o + 1)[1:]
        zo = lg + (lz - lg) * (0.75 * uo + 0.25 * (uo ** 1.35))
        zs = np.concatenate([zg, zo])
        iz_g_low, iz_g_high, iz_neck_seed = 0, nz_g, 0
    else:
        landmarks = sorted({round(-lz, 8), round(g0, 8), round(z0, 8), round(g1, 8), round(lz, 8)})
        seg_pts: list[np.ndarray] = []
        total_target = max(40, nz_g + nz_o + 12)
        for a, b in zip(landmarks, landmarks[1:]):
            n_seg = max(4, round(total_target * (b - a) / (2.0 * lz)))
            arr = np.linspace(a, b, n_seg + 1)
            seg_pts.append(arr if not seg_pts else arr[1:])
        zs = np.concatenate(seg_pts)
        nz = len(zs) - 1
        iz_g_low = int(np.argmin(np.abs(zs - g0)))
        iz_g_high = int(np.argmin(np.abs(zs - g1)))
        iz_neck_seed = int(np.argmin(np.abs(zs - z0)))
        assert abs(float(zs[iz_g_low]) - g0) < 1e-7 and abs(float(zs[iz_g_high]) - g1) < 1e-7

    def nid(ix: int, iy: int, iz: int) -> int:
        return iz * (nx + 1) * (ny + 1) + iy * (nx + 1) + ix + 1

    def perimeter_ids(iz_plane: int) -> list[int]:
        return (
            [nid(ix, 0, iz_plane) for ix in range(nx + 1)]
            + [nid(nx, iy, iz_plane) for iy in range(1, ny + 1)]
            + [nid(ix, ny, iz_plane) for ix in range(nx - 1, -1, -1)]
            + [nid(0, iy, iz_plane) for iy in range(ny - 1, 0, -1)]
        )

    imp = ms.imperfection_frac
    hw = max(2.0, ms.imperfection_halfwidth_mm)
    nodes: list[tuple[int, float, float, float]] = []
    rest_xyz = np.zeros(((nx + 1) * (ny + 1) * (nz + 1), 3), dtype=np.float64)
    sets: dict[str, Any] = {
        "XSYM": [],
        "YSYM": [],
        "ZBOT": [],
        "TOP": [],
        "GAUGE": [],
        "MIDBOUND": perimeter_ids(iz_neck_seed),
        "GAUGEBOUND": perimeter_ids(iz_g_high),
        "ALL_PERIMETERS": [perimeter_ids(iz) for iz in range(nz + 1)],
    }
    sets["ZSYM"] = sets["ZBOT"]

    for iz, z in enumerate(zs):
        taper = 1.0 - imp * math.exp(-0.5 * ((float(z) - z0) / hw) ** 2)
        for iy, y in enumerate(ys):
            for ix, x in enumerate(xs):
                n = nid(ix, iy, iz)
                xp = float(x * taper)
                nodes.append((n, xp, float(y), float(z)))
                rest_xyz[n - 1] = (xp, float(y), float(z))
                if ix == 0:
                    sets["XSYM"].append(n)
                if iy == 0:
                    sets["YSYM"].append(n)
                if iz == 0:
                    sets["ZBOT"].append(n)
                if iz == nz:
                    sets["TOP"].append(n)
                if iz == iz_g_high:
                    sets["GAUGE"].append(n)

    elems: list[tuple[int, ...]] = []
    eid = 1
    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                elems.append(
                    (
                        eid,
                        nid(ix, iy, iz),
                        nid(ix + 1, iy, iz),
                        nid(ix + 1, iy + 1, iz),
                        nid(ix, iy + 1, iz),
                        nid(ix, iy, iz + 1),
                        nid(ix + 1, iy, iz + 1),
                        nid(ix + 1, iy + 1, iz + 1),
                        nid(ix, iy + 1, iz + 1),
                    )
                )
                eid += 1

    return dict(
        nodes=nodes,
        rest_xyz=rest_xyz,
        elems=elems,
        sets=sets,
        nx=nx,
        ny=ny,
        nz=nz,
        iz_gauge=iz_g_high,
        iz_gauge_low=iz_g_low,
        iz_neck_seed=iz_neck_seed,
        full_z_mode=full_z_mode,
        zs=zs,
    )


def _format_nset(name: str, ids: list[int]) -> str:
    lines = [f"*NSET, NSET={name}"]
    for i in range(0, len(ids), 10):
        lines.append(", ".join(str(v) for v in ids[i : i + 10]))
    return "\n".join(lines)


def build_calculix_inp_text(spec: SampleSpec, mesh: dict[str, Any]) -> str:
    ms = spec.experiment.material_specimen
    E = ms.elastic_modulus_MPa
    sy = ms.yield_stress_MPa or 315.0
    ey = sy / E
    n_exp = ms.swift_hardening_n if ms.swift_hardening_n is not None else 0.20
    e0 = ms.swift_eps0 if ms.swift_eps0 is not None else 0.014
    k_swift = sy / ((ey + e0) ** n_exp)

    et_grid = np.concatenate(
        [
            np.array([ey]),
            np.linspace(ey + 0.0015, 0.04, 12),
            np.linspace(0.05, 0.35, 20),
            np.linspace(0.40, 1.40, 20),
        ]
    )
    pl_lines = []
    for et in et_grid:
        st = k_swift * ((float(et) + e0) ** n_exp)
        ep = max(0.0, float(et) - st / E)
        pl_lines.append(f"{st:.4f}, {ep:.6f}")

    scale_z = 2.0 if mesh.get("full_z_mode") else 1.0
    u_step1 = round(0.0045 * (0.5 * ms.free_length_mm) * scale_z, 4)
    u_step2 = round(0.23 * (0.5 * ms.free_length_mm) * scale_z, 4)

    lines = [
        "*HEADING",
        f"Decoupled Pipeline 3D NLGEOM C3D8I FEA ({spec.sample_id})",
        "*NODE",
        *[f"{n}, {x:.6f}, {y:.6f}, {z:.6f}" for n, x, y, z in mesh["nodes"]],
        "*ELEMENT, TYPE=C3D8I, ELSET=EALL",
        *[f"{e[0]}, " + ", ".join(str(v) for v in e[1:]) for e in mesh["elems"]],
        _format_nset("XSYM", mesh["sets"]["XSYM"]),
        _format_nset("YSYM", mesh["sets"]["YSYM"]),
        _format_nset("ZSYM", mesh["sets"]["ZSYM"]),
        _format_nset("TOP", mesh["sets"]["TOP"]),
        _format_nset("GAUGE", mesh["sets"]["GAUGE"]),
        "*MATERIAL, NAME=CONTINUUM_MAT",
        "*ELASTIC",
        f"{E:.1f}, {ms.poisson_ratio:.3f}",
        "*PLASTIC",
        *pl_lines,
        "*SOLID SECTION, ELSET=EALL, MATERIAL=CONTINUUM_MAT",
        "*BOUNDARY",
        "XSYM, 1, 1, 0.0",
        "YSYM, 2, 2, 0.0",
        "ZSYM, 3, 3, 0.0",
        "*STEP, NLGEOM, INC=100",
        "*STATIC",
        "0.008, 0.10, 1e-6, 0.01",
        "*BOUNDARY",
        f"TOP, 3, 3, {u_step1}",
        "*NODE FILE",
        "U",
        "*NODE PRINT, NSET=TOP, TOTALS=ONLY",
        "RF",
        "*END STEP",
        "*STEP, NLGEOM, INC=400",
        "*STATIC",
        "0.01, 0.90, 1e-6, 0.015",
        "*BOUNDARY",
        f"TOP, 3, 3, {u_step2}",
        "*NODE FILE",
        "U",
        "*NODE PRINT, NSET=TOP, TOTALS=ONLY",
        "RF",
        "*END STEP",
    ]
    return "\n".join(lines) + "\n"


def parse_frd_displacements(frd_path: Path, n_nodes: int) -> list[tuple[float, np.ndarray]]:
    lines = frd_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    steps: list[tuple[float, np.ndarray]] = []
    i = 0
    n_lines = len(lines)
    while i < n_lines:
        ln = lines[i]
        if ln.startswith("  100C"):
            t_val = float(ln[12:24])
            if i + 1 < n_lines and "DISP" in lines[i + 1]:
                i += 1
                while i < n_lines and not lines[i].startswith(" -1") and not lines[i].startswith(" -3"):
                    i += 1
                u_arr = np.zeros((n_nodes, 3), dtype=np.float64)
                count = 0
                while i < n_lines and not lines[i].startswith(" -3"):
                    row = lines[i]
                    if row.startswith(" -1"):
                        nid_val = int(row[3:13])
                        u_arr[nid_val - 1, 0] = float(row[13:25])
                        u_arr[nid_val - 1, 1] = float(row[25:37])
                        u_arr[nid_val - 1, 2] = float(row[37:49])
                        count += 1
                    i += 1
                if count == n_nodes:
                    steps.append((round(t_val, 6), u_arr))
                continue
        i += 1
    return steps


def parse_dat_rf_top(dat_path: Path) -> dict[float, float]:
    text = dat_path.read_text(encoding="utf-8", errors="ignore")
    out: dict[float, float] = {}
    pat = re.compile(
        r"total force \(fx,fy,fz\) for set TOP and time\s+([0-9.E+-]+)\s*\n\s*"
        r"([0-9.E+-]+)\s+([0-9.E+-]+)\s+([0-9.E+-]+)"
    )
    for m in pat.finditer(text):
        out[round(float(m.group(1)), 6)] = float(m.group(4))
    return out


def quarter_polygon_area(rest_xyz: np.ndarray, u_arr: np.ndarray, perimeter_ids: list[int]) -> float:
    idx = np.array(perimeter_ids, dtype=np.int64) - 1
    xy = rest_xyz[idx, :2] + u_arr[idx, :2]
    x, y = xy[:, 0], xy[:, 1]
    area_q = 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
    return 4.0 * area_q


class CalculiXSolver:
    """Displacement-domain CalculiX 2.23 C3D8I finite element continuum solver."""

    name = "calculix"

    def solve(
        self,
        spec: SampleSpec,
        out_dir: Path,
        *,
        force_rerun: bool = False,
    ) -> PhysicalTrajectory:
        ms = spec.experiment.material_specimen
        ac = spec.experiment.apparatus_clamp
        fr = spec.experiment.failure_rule
        sv = spec.production.solver

        fea_dir = out_dir / "fea"
        fea_dir.mkdir(parents=True, exist_ok=True)
        job = spec.sample_id
        inp_path = fea_dir / f"{job}.inp"
        frd_path = fea_dir / f"{job}.frd"
        dat_path = fea_dir / f"{job}.dat"
        hash_path = fea_dir / f"{job}.inp.sha256"

        mesh = build_c3d8i_octant_mesh(spec)
        inp_text = build_calculix_inp_text(spec, mesh)
        inp_hash = hashlib.sha256(inp_text.encode("utf-8")).hexdigest()

        cached_ok = (
            not force_rerun
            and frd_path.is_file()
            and dat_path.is_file()
            and hash_path.is_file()
            and hash_path.read_text(encoding="utf-8").strip() == inp_hash
        )
        if not cached_ok:
            if not CCX_BIN.is_file():
                raise RuntimeError(f"CalculiX binary not found at {CCX_BIN}; install calculix or set CCX_BIN")
            inp_path.write_text(inp_text, encoding="utf-8")
            env = os.environ.copy()
            env.setdefault("OMP_NUM_THREADS", "4")
            t0 = time.monotonic()
            proc = subprocess.run(
                [str(CCX_BIN), "-i", job],
                cwd=str(fea_dir),
                capture_output=True,
                text=True,
                env=env,
                timeout=sv.timeout_sec,
            )
            elapsed = time.monotonic() - t0
            if proc.returncode != 0 or not frd_path.is_file():
                raise RuntimeError(f"ccx failed ({proc.returncode}):\n{proc.stdout[-1500:]}\n{proc.stderr[-1000:]}")
            hash_path.write_text(inp_hash + "\n", encoding="utf-8")
            solve_seconds = round(elapsed, 3)
        else:
            solve_seconds = 0.0

        rest_xyz = mesh["rest_xyz"]
        n_nodes = rest_xyz.shape[0]
        nx, ny, nz = mesh["nx"], mesh["ny"], mesh["nz"]
        iz_g = mesh["iz_gauge"]
        iz_g_low = mesh.get("iz_gauge_low", 0)
        full_z_mode = bool(mesh.get("full_z_mode", False))
        all_perims: list[list[int]] = mesh["sets"]["ALL_PERIMETERS"]
        gauge_mb_ids = mesh["sets"]["GAUGEBOUND"]

        def nid(ix: int, iy: int, iz: int) -> int:
            return iz * (nx + 1) * (ny + 1) + iy * (nx + 1) + ix + 1

        top_center_idx = nid(0, 0, nz) - 1
        gauge_center_idx = nid(0, 0, iz_g) - 1
        gauge_low_center_idx = nid(0, 0, iz_g_low) - 1

        def measure_field_metrics(u_arr: np.ndarray) -> tuple[float, float, float, float]:
            if not full_z_mode:
                free_el = 2.0 * float(u_arr[top_center_idx, 2])
                gauge_el = 2.0 * float(u_arr[gauge_center_idx, 2])
                a_min = quarter_polygon_area(rest_xyz, u_arr, all_perims[0])
                a_ref = quarter_polygon_area(rest_xyz, u_arr, gauge_mb_ids)
                return free_el, gauge_el, a_min, a_ref
            free_el = float(u_arr[top_center_idx, 2] - u_arr[nid(0, 0, 0) - 1, 2])
            gauge_el = float(u_arr[gauge_center_idx, 2] - u_arr[gauge_low_center_idx, 2])
            areas = [quarter_polygon_area(rest_xyz, u_arr, p_ids) for p_ids in all_perims]
            a_min = float(min(areas))
            a_ref = max(float(areas[iz_g_low]), float(areas[iz_g]))
            return free_el, gauge_el, a_min, a_ref

        frd_steps = parse_frd_displacements(frd_path, n_nodes)
        rf_by_t = parse_dat_rf_top(dat_path)

        a0 = ms.area0_mm2
        k_m = ac.machine_stiffness_kN_per_mm
        _, _, a0_mid, a0_ref = measure_field_metrics(np.zeros((n_nodes, 3), dtype=np.float64))
        raw_steps: list[dict[str, Any]] = [
            dict(
                t_fea=0.0,
                u=np.zeros((n_nodes, 3), dtype=np.float64),
                load_kN=0.0,
                free_elong_mm=0.0,
                crosshead_mm=0.0,
                gauge_elong_mm=0.0,
                a_min_mm2=a0_mid,
                a_ref_mm2=a0_ref,
            )
        ]
        for t_val, u_arr in frd_steps:
            if t_val not in rf_by_t:
                continue
            load_kN = max(0.0, 4.0 * rf_by_t[t_val] / 1000.0)
            free_el, gauge_el, a_min, a_ref = measure_field_metrics(u_arr)
            raw_steps.append(
                dict(
                    t_fea=t_val,
                    u=u_arr,
                    load_kN=load_kN,
                    free_elong_mm=free_el,
                    crosshead_mm=free_el + load_kN / k_m,
                    gauge_elong_mm=gauge_el,
                    a_min_mm2=a_min,
                    a_ref_mm2=a_ref,
                )
            )

        cutoff_et = ms.failure_true_strain or 0.80

        def et_of_u(u_arr: np.ndarray) -> float:
            _, _, am, _ = measure_field_metrics(u_arr)
            return math.log(a0_mid / am)

        bracketed_cutoff = False
        valid_steps: list[dict[str, Any]] = []
        for k, st in enumerate(raw_steps):
            et = (
                math.log(a0_mid / st["a_min_mm2"])
                if st["a_min_mm2"] < 0.995 * a0_mid
                else math.log(1.0 + st["gauge_elong_mm"] / ms.gauge_length_mm)
            )
            if et <= cutoff_et:
                valid_steps.append(st)
                if abs(et - cutoff_et) <= 1e-6:
                    bracketed_cutoff = True
                    break
            else:
                prev = raw_steps[k - 1]
                lo_a, hi_a = 0.0, 1.0
                for _ in range(48):
                    mid_a = 0.5 * (lo_a + hi_a)
                    u_mid = (1.0 - mid_a) * prev["u"] + mid_a * st["u"]
                    if et_of_u(u_mid) < cutoff_et:
                        lo_a = mid_a
                    else:
                        hi_a = mid_a
                alpha = 0.5 * (lo_a + hi_a)
                u_cut = (1.0 - alpha) * prev["u"] + alpha * st["u"]
                load_cut = (1.0 - alpha) * prev["load_kN"] + alpha * st["load_kN"]
                free_cut, gauge_cut, a_min_cut, a_ref_cut = measure_field_metrics(u_cut)
                valid_steps.append(
                    dict(
                        t_fea=(1.0 - alpha) * prev["t_fea"] + alpha * st["t_fea"],
                        u=u_cut,
                        load_kN=load_cut,
                        free_elong_mm=free_cut,
                        crosshead_mm=free_cut + load_cut / k_m,
                        gauge_elong_mm=gauge_cut,
                        a_min_mm2=a_min_cut,
                        a_ref_mm2=a_ref_cut,
                    )
                )
                bracketed_cutoff = True
                break

        if fr.outcome == "完全断裂" and not bracketed_cutoff:
            max_et = et_of_u(raw_steps[-1]["u"]) if len(raw_steps) > 1 else 0.0
            raise ValueError(
                f"CalculiX 3D FEA steps reached max true strain {max_et:.6f}, below configured "
                f"failure_true_strain={cutoff_et:.6f} for complete-fracture specimen {spec.sample_id!r}"
            )

        uts_idx = max(range(len(valid_steps)), key=lambda idx: valid_steps[idx]["load_kN"])
        uts_disp = float(valid_steps[uts_idx]["crosshead_mm"])
        end_disp = float(valid_steps[-1]["crosshead_mm"])
        step_u = np.stack([s["u"] for s in valid_steps], axis=0)

        # Permanent plastic geometry after elastic unloading at fracture
        E = ms.elastic_modulus_MPa
        sy = ms.yield_stress_MPa or 315.0
        nu = ms.poisson_ratio
        last_u_pre = step_u[-1].copy()
        last_load_pre = float(valid_steps[-1]["load_kN"])
        el_spring = (last_load_pre * 1000.0 / a0) / E
        u_post_plastic = last_u_pre.copy()
        z_anchor = -0.5 * ms.free_length_mm if full_z_mode else 0.0
        u_post_plastic[:, 2] -= el_spring * (rest_xyz[:, 2] - z_anchor)
        u_post_plastic[:, 0] += nu * el_spring * rest_xyz[:, 0]
        u_post_plastic[:, 1] += nu * el_spring * rest_xyz[:, 1]
        _, post_gauge_el, post_a_min, post_a_ref = measure_field_metrics(u_post_plastic)

        disps = np.array([s["crosshead_mm"] for s in valid_steps], dtype=np.float64)
        loads = np.array([s["load_kN"] for s in valid_steps], dtype=np.float64)
        gauge_els = np.array([s["gauge_elong_mm"] for s in valid_steps], dtype=np.float64)
        e_engs = gauge_els / ms.gauge_length_mm
        a_mins = np.array([s["a_min_mm2"] for s in valid_steps], dtype=np.float64)
        a_refs = np.array([s["a_ref_mm2"] for s in valid_steps], dtype=np.float64)
        min_area_ratios = np.minimum(1.0, a_mins / a0)
        local_neck_ratios = np.minimum(1.0, a_mins / np.maximum(1e-9, a_refs))
        eng_stresses = (loads * 1000.0) / a0
        true_stresses = (loads * 1000.0) / np.maximum(1e-9, a_mins)
        true_strains = np.array(
            [
                math.log(1.0 + e_engs[k])
                if true_stresses[k] <= sy
                else max(math.log(1.0 + e_engs[k]), math.log(a0_mid / a_mins[k]))
                for k in range(len(valid_steps))
            ],
            dtype=np.float64,
        )

        regimes: list[str] = []
        for k in range(len(valid_steps)):
            if k == 0:
                regimes.append("idle")
            elif true_stresses[k] < 25.0:
                regimes.append("toe_in")
            elif true_stresses[k] <= sy * 0.99:
                regimes.append("elastic")
            elif true_strains[k] <= 0.015:
                regimes.append("yield")
            elif disps[k] <= uts_disp:
                regimes.append("hardening")
            else:
                regimes.append("necking")

        # Extract D2-D6 directly from solved 3D FEA field
        zs = mesh["zs"]
        a_z = np.array([quarter_polygon_area(rest_xyz, last_u_pre, p_ids) for p_ids in all_perims], dtype=np.float64)
        iz_min_solved = int(np.argmin(a_z))
        solved_neck_center_z = 0.0 if not full_z_mode else float(zs[iz_min_solved])
        half_loss_level = 0.5 * (float(a_z[iz_min_solved]) + float(a_z[iz_g]))
        neck_mask = a_z <= half_loss_level
        if np.any(neck_mask):
            z_span = float(np.max(zs[neck_mask]) - np.min(zs[neck_mask]))
            full_neck_w = (2.0 * z_span) if not full_z_mode else max(2.0, z_span)
        else:
            full_neck_w = 12.0

        measured = MeasuredDeformation(
            gauge_stretch_ratio=round(float(gauge_els[-1]) / ms.gauge_length_mm, 6),
            strain_distribution="局部集中" if (a_mins[-1] / a_refs[-1]) < 0.88 else "均匀",
            min_neck_area_ratio=round(float(a_mins[-1]) / a0, 6),
            neck_zone_width_mm=round(full_neck_w, 3),
            neck_center_z_mm=round(solved_neck_center_z, 3),
        )

        # First necking index (DEC-009 local_neck_ratio <= 0.85) or UTS index
        neck_candidates = np.where((loads > 1e-4) & (local_neck_ratios <= 0.85))[0]
        first_event_idx = int(neck_candidates[0]) if len(neck_candidates) else int(uts_idx)
        sep_idx = (len(valid_steps) - 1) if fr.outcome == "完全断裂" else None

        yield_candidates = np.where(eng_stresses >= float(ms.yield_stress_MPa or 200.0))[0]
        knee_idx = int(yield_candidates[0]) if len(yield_candidates) else max(1, min(14, len(valid_steps) // 5))
        field_arrays = {
            "rest_xyz": rest_xyz,
            "step_u": step_u,
            "u_post_plastic": u_post_plastic,
            "end_disp_mm": np.array(end_disp, dtype=np.float64),
            "knee_disp_mm": np.array(float(disps[knee_idx]), dtype=np.float64),
            "uts_disp_mm": np.array(uts_disp, dtype=np.float64),
            "post_gauge_elong_mm": np.array(post_gauge_el, dtype=np.float64),
            "post_a_min_mm2": np.array(post_a_min, dtype=np.float64),
            "post_a_ref_mm2": np.array(post_a_ref, dtype=np.float64),
            "a0_mid_mm2": np.array(a0_mid, dtype=np.float64),
            "nx": np.array(nx, dtype=np.int64),
            "ny": np.array(ny, dtype=np.int64),
            "nz": np.array(nz, dtype=np.int64),
            "iz_gauge": np.array(iz_g, dtype=np.int64),
            "iz_gauge_low": np.array(iz_g_low, dtype=np.int64),
            "full_z_mode": np.array(1 if full_z_mode else 0, dtype=np.int64),
            "zs": zs,
        }

        summary = {
            "ccx_converged_steps": len(valid_steps),
            "solve_seconds": solve_seconds,
            "cached": cached_ok,
            "peak_load_kN": round(float(np.max(loads)), 6),
            "uts_MPa": round(float(np.max(eng_stresses)), 4),
            "cutoff_crosshead_mm": round(end_disp, 6),
            "cutoff_true_strain": round(et_of_u(last_u_pre), 6),
            "post_plastic_gauge_elong_mm": round(post_gauge_el, 6),
        }

        traj = PhysicalTrajectory(
            sample_id=spec.sample_id,
            backend=self.name,
            provenance="calculix_3d_fea_direct",
            driver_mode="field_3d",
            experiment_sha256=experiment_physics_fingerprint(spec.experiment),
            disps_mm=disps,
            loads_kN=loads,
            gauge_elongs_mm=gauge_els,
            extensometer_strains=e_engs,
            min_area_ratios=min_area_ratios,
            local_neck_ratios=local_neck_ratios,
            eng_stresses_MPa=eng_stresses,
            true_strains=true_strains,
            true_stresses_MPa=true_stresses,
            regimes=tuple(regimes),
            first_event_idx=first_event_idx,
            separation_idx=sep_idx,
            measured_deformation=measured,
            field_arrays=field_arrays,
            summary=summary,
            solver_config={**asdict(sv), "sample_seed": int(spec.seed)},
        )
        return save_physical_trajectory(traj, out_dir)
