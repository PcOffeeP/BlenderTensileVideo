"""
Offline regression test suite for the 4-layer dual-solver tensile video & physics pipeline
(CalculiX 2.23 + OpenCourant ARM64 Explicit FEM, zero hand-coded physics solvers).

Runs 100% offline with zero live Docker / CalculiX / Blender runtime requirements.
"""

from __future__ import annotations

import ast
import csv
import json
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pytest

import pipeline
from pipeline.cli import main as cli_main
from pipeline.cli import merge_render_spec, run_static_audit
from pipeline.post_fracture import (
    CFRPFrameKinematics,
    ShardSpec,
    build_cfrp_burst_plan,
    compute_clamped_cfrp_upper_jaw_disp_mm,
    compute_releasable_strain_energy_J,
    enforce_kinetic_energy_budget,
    evaluate_rigid_cfrp_tow_coords,
)
from pipeline.post_fracture.bullet_engine import plan_shard_release_schedule
from pipeline.presets import list_presets, load_composition
from pipeline.render.actors import (
    assign_cfrp_tick_side,
    compute_field_3d_checkup_indices,
    compute_rigid_slide_upper_jaw_disp_mm,
    resolve_studio_marker_flags,
)
from pipeline.render.mesh_ops import compute_post_fracture_gauge_z_mm, resolve_preserved_mp4_binding
from pipeline.solvers import (
    SOLVER_REGISTRY,
    CalculiXSolver,
    OpenCourantSolver,
    OpenCourantUnavailableError,
    QuasiStaticEnergyViolation,
    build_opencourant_rad_deck,
    check_opencourant_runtime,
    ensure_solver_compatible,
    load_physical_trajectory,
    parse_opencourant_cfrp_results,
    parse_opencourant_slip_results,
    parse_opencourant_th_csv,
    parse_vtk_erosion_series,
    resolve_docker_binary,
    save_physical_trajectory,
    validate_quasi_static_energy,
)
from pipeline.solvers.calculix import build_c3d8i_octant_mesh, build_calculix_inp_text
from pipeline.spec import (
    PARAMETER_64_MAP,
    MeasuredDeformation,
    SampleSpec,
    ValidationError,
    audit_isolation_pool_disjointness,
    experiment_physics_fingerprint,
    randomize_studio_for_sample,
    resolve_spec_path,
    validate_batch_diversity,
    validate_sample,
)
from pipeline.spec.definitions import DelamStage
from pipeline.spec.geometry import tow_grid_partitions
from pipeline.timeline import (
    load_curve_csv_rows,
    schedule_render_trajectory,
    sha256_file,
)
from pipeline.verify import build_downstream_timeline_entry, verify_trajectory_physics

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_synthetic_slip_th_csv(
    path: Path,
    deck_meta: dict,
    *,
    bar_follow_frac_initial: float = 0.20,
    bar_stick_cap_mm: float = 0.15,
) -> None:
    """Synthesize a realistic 33-column th_to_csv_linuxa64 file matching OpenCourant slip + /TH/NODE/3 output."""
    t_clamp = float(deck_meta["t_clamp"])
    t_end = float(deck_meta["t_end"])
    t_ramp = float(deck_meta["t_ramp"])
    u_pull = float(deck_meta["u_pull"])
    embed = float(deck_meta["embed_length_mm"])

    cols = [
        "time",
        "INTERNAL ENERGY",
        "KINETIC ENERGY",
        "X-MOMENTUM",
        "Y-MOMENTUM",
        "Z-MOMENTUM",
        "MASS",
        "TIME STEP",
        "ROTATION ENERGY",
        "EXTERNAL WORK",
        "SPRING ENERGY",
        "CONTACT ENERGY",
        "HOURGLASS ENERGY",
        "ELASTIC CONTACT ENERGY",
        "FRICTIONAL CONTACT ENERGY",
        "DAMPING CONTACT ENERGY ",
        "PLASTIC WORK",
        "ADDED MASS",
        "PERCENTAGE ADDED MASS",
        "INLET MASS",
        "OUTLET MASS",
        "INLET ENERGY",
        "OUTLET ENERGY",
        "NO NAME",
        "Grip_Contact_Force                       1 Grip_Specimen_StickSlip_Contact          var 24",
        "Grip_Contact_Force                       1 Grip_Specimen_StickSlip_Contact          var 25",
        "Grip_Contact_Force                       1 Grip_Specimen_StickSlip_Contact          var 26",
        "Grip_Contact_Force                       1 Grip_Specimen_StickSlip_Contact          var 27",
        "Grip_Contact_Force                       1 Grip_Specimen_StickSlip_Contact          var 28",
        "Grip_Contact_Force                       1 Grip_Specimen_StickSlip_Contact          var 29",
        "Bar_Top_Disp                             428 Bar_Top                                  var 30",
        "Slip_Lip_Nodes                           363 Bar_Lip                                  var 31",
        "Slip_Lip_Nodes                           623 Jaw_Lip                                  var 32",
    ]
    n = 331
    t = np.linspace(0.0, t_end, n)
    dt = float(t[1] - t[0])
    v_c = u_pull / ((t_end - t_clamp) - 0.5 * t_ramp)
    dt_p = np.maximum(0.0, t - t_clamp)
    u = np.where(dt_p <= t_ramp, 0.5 * v_c * dt_p * dt_p / t_ramp, v_c * (dt_p - 0.5 * t_ramp))

    # Static peak ~3.8 kN -> decaying stick-slip sawtooth -> exact 0 kN past u >= embed
    fz = np.zeros(n, dtype=np.float64)
    for k in range(n):
        if t[k] <= t_clamp:
            fz[k] = 0.0
        elif u[k] <= 1.2:
            fz[k] = 3.8 * (u[k] / 1.2)
        elif u[k] < embed + 0.2:
            rem = max(0.0, 1.0 - (u[k] - 1.2) / (embed - 1.0))
            fz[k] = max(0.0, (1.4 + 2.2 * rem) * (0.78 + 0.22 * np.sin(u[k] * 2.5)))
        else:
            fz[k] = 0.0
    imp_z = -np.cumsum(fz) * dt
    fc = np.cumsum(fz * np.gradient(u))
    # Simulate non-zero end-of-clamping nodal Z offset (-0.16 mm) so baseline subtraction is always exercised
    bar_clamp_offset = -0.16

    with path.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=cols)
        w.writeheader()
        for k in range(n):
            row = {c: 0.0 for c in cols}
            row["time"] = round(float(t[k]), 6)
            row["INTERNAL ENERGY"] = round(0.02 * float(fz[k]), 6)
            row["KINETIC ENERGY"] = 0.0005
            row["EXTERNAL WORK"] = round(float(fc[k]), 6)
            row["FRICTIONAL CONTACT ENERGY"] = round(float(fc[k]), 6)
            row[cols[29]] = round(float(imp_z[k]), 6)
            row[cols[30]] = round(0.01 * float(fz[k]), 6)
            bar_rel = min(bar_stick_cap_mm, bar_follow_frac_initial * float(u[k])) if t[k] > t_clamp else 0.0
            row[cols[31]] = round(bar_clamp_offset * min(1.0, float(t[k]) / max(1e-6, t_clamp)) + bar_rel, 6)
            row[cols[32]] = round(float(u[k]), 6)
            w.writerow(row)


def _write_synthetic_cfrp_th_csv_and_vtk(dir_path: Path, deck_meta: dict, *, high_ke: bool = False) -> tuple[Path, list[Path]]:
    """Synthesize a realistic th_to_csv_linuxa64 CSV + VTK erosion snapshot matching probe3_cfrp output."""
    t_end = float(deck_meta["t_end"])
    t_ramp = float(deck_meta["t_ramp"])
    u_max = float(deck_meta["u_max"])
    n = 281
    t = np.linspace(0.0, t_end, n)
    v_c = u_max / (t_end - 0.5 * t_ramp)
    u = np.where(t <= t_ramp, 0.5 * v_c * t * t / t_ramp, v_c * (t - 0.5 * t_ramp))
    du = np.gradient(u)

    # Linear loading -> ply1 delam drop -> peak ~28 kN -> complete brittle drop to 0 kN
    f = np.zeros(n, dtype=np.float64)
    ie = np.zeros(n, dtype=np.float64)
    ke = np.zeros(n, dtype=np.float64)
    for k in range(n):
        if u[k] < 0.55:
            f[k] = 33.0 * u[k]
            ie[k] = 0.5 * f[k] * u[k]
            ke[k] = (0.12 if high_ke else 0.0005) * ie[k]
        elif u[k] < 0.88:
            f[k] = 16.0 + 36.0 * (u[k] - 0.55)
            ie[k] = 5.0 + 0.5 * f[k] * (u[k] - 0.55)
            ke[k] = (0.12 if high_ke else 0.001) * ie[k]
        elif u[k] < 0.94:
            f[k] = 10.0 * (1.0 - (u[k] - 0.88) / 0.06)
            ie[k] = 8.0
            ke[k] = 2.4
        else:
            f[k] = 0.0
            ie[k] = 8.0
            ke[k] = 1.6
    ext_w = np.cumsum(f * du)

    csv_path = dir_path / "cfrpT01.csv"
    cols = ["time", "INTERNAL ENERGY", "KINETIC ENERGY", "EXTERNAL WORK"]
    with csv_path.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=cols)
        w.writeheader()
        for k in range(n):
            w.writerow(
                {
                    "time": round(float(t[k]), 6),
                    "INTERNAL ENERGY": round(float(ie[k]), 6),
                    "KINETIC ENERGY": round(float(ke[k]), 6),
                    "EXTERNAL WORK": round(float(ext_w[k]), 6),
                }
            )

    vtk_path = dir_path / "cfrpA040.vtk"
    vtk_path.write_text(
        "# vtk DataFile Version 2.0\n"
        "Synthetic OpenCourant Erosion Snapshot\n"
        "CELL_DATA 10\n"
        "SCALARS PART_ID int 1\nLOOKUP_TABLE default\n"
        "1 1 2 2 3 4 5 5 5 5\n"
        "SCALARS EROSION_STATUS int 1\nLOOKUP_TABLE default\n"
        "0 0 0 1 1 0 0 0 1 1\n",
        encoding="utf-8",
    )
    return csv_path, [vtk_path]


# ---------------------------------------------------------------------------
# 1. Dual-Solver Closure: Legacy Removal & Strict Unidirectional DAG
# ---------------------------------------------------------------------------


def test_dual_solver_registry_and_legacy_retirement() -> None:
    assert set(SOLVER_REGISTRY.keys()) == {"calculix", "opencourant"}
    for rel in (
        "pipeline/assets",
        "pipeline/engines",
        "pipeline/export",
        "pipeline/gates",
        "pipeline/schema",
        "pipeline/run_batch.py",
        "pipeline/blocks",
        "pipeline/trajectories",
        "pipeline/fracture_rb",
        "pipeline/studios",
        "pipeline/renderer",
        "pipeline/solvers/contact_laminate.py",
        "pipeline/solvers/slip_contact.py",
        "pipeline/solvers/laminate_tows.py",
        "pipeline/presets/solver/slip_contact_legacy.json",
        "pipeline/presets/solver/laminate_tows_legacy.json",
        "tests/test_eval_pilot.py",
        "tests/test_eval_preflight.py",
        "tests/test_pipeline_schema_and_isolation.py",
    ):
        assert not (REPO_ROOT / rel).exists(), f"Retired path still exists: {rel}"

    # Verify dual-solver composition backend routing
    assert load_composition("t1a_metal_ductile_fea").production.solver.backend == "calculix"
    assert load_composition("t1b_anom_unclamped_slip").production.solver.backend == "opencourant"
    assert load_composition("t1b_anom_cfrp_delam").production.solver.backend == "opencourant"


def test_render_and_post_fracture_never_import_solvers() -> None:
    for subdir in ("pipeline/render", "pipeline/post_fracture", "pipeline/studio"):
        for py_file in sorted((REPO_ROOT / subdir).rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith("pipeline.solvers"), f"{py_file} imports {alias.name}"
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith("pipeline.solvers"), f"{py_file} imports from {node.module}"


# ---------------------------------------------------------------------------
# 2. 64-Parameter Map, Spec Validation, MPI Cap, & Anti-Reskin Diversity
# ---------------------------------------------------------------------------


def test_static_audit_and_64_parameter_paths() -> None:
    rep = run_static_audit()
    assert rep["ok"] is True
    assert rep["mapped_parameter_count"] == 64
    assert rep["unique_train_physics"] >= 2

    spec = load_composition("t1a_metal_ductile_fea")
    for _, dotted in PARAMETER_64_MAP.items():
        _ = resolve_spec_path(spec, dotted)
    assert SampleSpec.from_dict(spec.to_dict()) == spec

    # MPI rank cap [1, 8] prevents Apple Silicon spin-lock contention
    bad_mpi = replace(
        spec,
        production=replace(spec.production, solver=replace(spec.production.solver, mpi_ranks=12)),
    )
    with pytest.raises(ValidationError, match="mpi_ranks"):
        validate_sample(bad_mpi)


def test_train_val_isolation_and_anti_reskin_diversity() -> None:
    assert all(audit_isolation_pool_disjointness().values())
    s1 = load_composition("t1a_metal_ductile_fea")
    reskinned = replace(
        s1,
        sample_id="vtrain_reskin_clone",
        track="2",
        seed=200000999,
        production=replace(
            s1.production,
            studio=randomize_studio_for_sample(s1.production.studio, seed=200000999, pool="train"),
            timeline=replace(s1.production.timeline, duration_s=35.0, final_separation_s=24.0, post_observe_s=11.0),
        ),
    )
    assert experiment_physics_fingerprint(s1.experiment) == experiment_physics_fingerprint(reskinned.experiment)
    with pytest.raises(ValidationError, match="Duplicate physical experiment"):
        validate_batch_diversity([s1, reskinned])

    s2 = load_composition("vtrain_metal_ductile_variant_45s")
    assert validate_batch_diversity([s1, s2])["unique_train_physics"] == 2

    # Numerically identical JSON int vs float (thickness_mm=4 vs 4.0) must hash identically and be blocked
    int_dict = s1.to_dict()
    int_dict["sample_id"] = "vtrain_int_float_clone"
    int_dict["track"] = "2"
    int_dict["seed"] = 200001001
    int_dict["experiment"]["material_specimen"]["thickness_mm"] = 4
    int_dict["production"]["studio"] = asdict(
        randomize_studio_for_sample(s1.production.studio, seed=200001001, pool="train")
    )
    int_clone = SampleSpec.from_dict(int_dict)
    assert int_clone.experiment == s1.experiment
    assert experiment_physics_fingerprint(int_clone.experiment) == experiment_physics_fingerprint(s1.experiment)
    with pytest.raises(ValidationError, match="Duplicate physical experiment"):
        validate_batch_diversity([s1, int_clone])

    # Real thickness change (4.0 -> 4.5) must still pass batch diversity
    diff_thick = replace(
        int_clone,
        sample_id="vtrain_real_thick_change",
        experiment=replace(
            int_clone.experiment,
            material_specimen=replace(int_clone.experiment.material_specimen, thickness_mm=4.5),
        ),
    )
    assert validate_batch_diversity([s1, diff_thick])["unique_train_physics"] == 2


def test_input_spec_forbids_manual_d2_d6_and_high_stiffness_bending() -> None:
    base = load_composition("t1b_anom_cfrp_delam")
    with pytest.raises(ValidationError, match="D2-D6"):
        validate_sample(base.with_measured_deformation(MeasuredDeformation(gauge_stretch_ratio=0.01)))
    with pytest.raises(ValidationError, match="allow_flexible_bending"):
        validate_sample(
            replace(
                base,
                experiment=replace(
                    base.experiment,
                    failure_rule=replace(base.experiment.failure_rule, allow_flexible_bending=True),
                ),
            )
        )


# ---------------------------------------------------------------------------
# 3. OpenCourant Native Deck Generation, OrbStack Fallback, & Offline Parsing
# ---------------------------------------------------------------------------


def test_opencourant_native_cards_and_no_type7_ams_mixing() -> None:
    # Unclamped slip: /SURF/PART/EXT + /INTER/TYPE7 + /DT/NODA/CST + /DT/INTER/CST, strictly NO /DT/AMS!
    slip_spec = load_composition("t1b_anom_unclamped_slip")
    s_starter, s_engine, s_meta = build_opencourant_rad_deck(slip_spec)
    assert "/SURF/PART/EXT/1" in s_starter
    assert "/INTER/TYPE7/1" in s_starter
    assert "/DT/NODA/CST/0" in s_engine and "/DT/INTER/CST/0" in s_engine
    assert "/DT/AMS" not in s_starter and "/DT/AMS" not in s_engine and "/AMS" not in s_starter
    assert s_meta["embed_length_mm"] == slip_spec.experiment.apparatus_clamp.embed_length_mm

    # Parameter sensitivity: changing static_friction_limit_kN must change calibrated Stfac
    slip_higher = replace(
        slip_spec,
        experiment=replace(
            slip_spec.experiment,
            apparatus_clamp=replace(slip_spec.experiment.apparatus_clamp, static_friction_limit_kN=2.0),
        ),
    )
    _, _, s_meta_low = build_opencourant_rad_deck(slip_higher)
    assert s_meta_low["stfac"] < s_meta["stfac"]

    # CFRP delamination: native /PROP/CONNECT + /MAT/LAW59 + /FAIL/CONNECT + /FAIL/TENSSTRAIN + /DT/AMS
    # Strictly zero legacy LS-DYNA /MAT/LAW54 or /MAT/LAW117 cards!
    cfrp_spec = load_composition("t1b_anom_cfrp_delam")
    c_starter, c_engine, c_meta = build_opencourant_rad_deck(cfrp_spec)
    assert "/PROP/CONNECT/2" in c_starter
    assert "/MAT/LAW59/5" in c_starter
    assert "/FAIL/CONNECT/5" in c_starter
    assert "/FAIL/TENSSTRAIN/1" in c_starter
    assert "/AMS" in c_starter and "/DT/AMS/0" in c_engine
    assert "/MAT/LAW54" not in c_starter and "/MAT/LAW117" not in c_starter
    assert len(c_meta["ply_fail_strains"]) == 4


def test_resolve_docker_binary_skips_dangling_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dangling = tmp_path / "dangling_docker"
    dangling.symlink_to(tmp_path / "nonexistent_target")
    good = tmp_path / "orb_docker"
    good.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    good.chmod(0o755)

    monkeypatch.setenv("DOCKER_BIN", str(dangling))
    monkeypatch.setattr("pipeline.solvers.opencourant.ORBSTACK_DOCKER_BIN", good)
    assert resolve_docker_binary() == str(good)


def test_opencourant_slip_offline_parse_schedule_and_zero_resolve_reschedule(tmp_path: Path) -> None:
    spec = load_composition("t1b_anom_unclamped_slip")
    _, _, meta = build_opencourant_rad_deck(spec)
    csv_path = tmp_path / "slipT01.csv"
    _write_synthetic_slip_th_csv(csv_path, meta)

    phys = save_physical_trajectory(parse_opencourant_slip_results(csv_path, spec, meta), tmp_path)
    assert phys.backend == "opencourant" and phys.driver_mode == "rigid_slide"
    assert phys.summary["pullout_disp_mm"] is not None
    assert phys.peak_load_kN > 2.0

    pkg = schedule_render_trajectory(spec, phys, tmp_path, plot_checkup=False)
    chk = verify_trajectory_physics(pkg)
    assert chk["physics_ok"] is True
    npz = np.load(pkg.npz_path, allow_pickle=False)
    pull_f = int(npz["pullout_frame"])
    assert 0 < pull_f < spec.total_frames
    rows = load_curve_csv_rows(pkg.csv_path)
    assert all(r["load_kN"] == 0.0 for r in rows[pull_f:])

    # Merge render spec allows visual studio overrides and blocks physics drift
    vis_ok = replace(spec, production=replace(spec.production, studio=replace(spec.production.studio, azimuth_deg=-11.0)))
    assert merge_render_spec(vis_ok, pkg).production.studio.azimuth_deg == -11.0
    phys_changed = replace(
        spec,
        experiment=replace(
            spec.experiment,
            apparatus_clamp=replace(spec.experiment.apparatus_clamp, static_friction_limit_kN=5.5),
        ),
    )
    with pytest.raises(ValidationError, match="re-run `solve`"):
        merge_render_spec(phys_changed, pkg)


def test_opencourant_cfrp_offline_parse_energy_gate_vtk_and_reschedule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = load_composition("t1b_anom_cfrp_delam")
    _, _, meta = build_opencourant_rad_deck(spec)
    csv_path, vtk_paths = _write_synthetic_cfrp_th_csv_and_vtk(tmp_path, meta, high_ke=False)

    snaps = parse_vtk_erosion_series(vtk_paths)
    assert snaps[0]["deleted_ply_bricks"] == 4 and snaps[0]["deleted_cohesive_bricks"] == 2

    phys = save_physical_trajectory(parse_opencourant_cfrp_results(csv_path, vtk_paths, spec, meta), tmp_path)
    assert phys.backend == "opencourant" and phys.driver_mode == "multi_tow_rigid"
    assert phys.summary["pre_fracture_energy_gate"]["ok"] is True
    assert phys.summary["deleted_ply_bricks"] == 4 and phys.summary["deleted_cohesive_bricks"] == 2

    # High pre-fracture kinetic energy (>5% IE) must trigger QuasiStaticEnergyViolation
    bad_dir = tmp_path / "bad_ke"
    bad_dir.mkdir()
    bad_csv, bad_vtks = _write_synthetic_cfrp_th_csv_and_vtk(bad_dir, meta, high_ke=True)
    with pytest.raises(QuasiStaticEnergyViolation, match="quasi-static violation"):
        parse_opencourant_cfrp_results(bad_csv, bad_vtks, spec, meta)

    # Schedule onto 20s @ 30fps, then reschedule SAME PhysicalTrajectory onto 28s @ 25fps without re-solving!
    pkg20 = schedule_render_trajectory(spec, phys, tmp_path, plot_checkup=False)
    assert verify_trajectory_physics(pkg20)["frames"] == 600

    spec28 = replace(
        spec,
        production=replace(
            spec.production,
            timeline=replace(
                spec.production.timeline,
                duration_s=28.0,
                load_start_s=1.4,
                first_event_s=11.0,
                final_separation_s=20.0,
                post_observe_s=8.0,
                fps=25,
            ),
        ),
    )
    loaded_phys = load_physical_trajectory(tmp_path, spec.sample_id)
    pkg28 = schedule_render_trajectory(spec28, loaded_phys, tmp_path / "resched", plot_checkup=False)
    assert verify_trajectory_physics(pkg28)["frames"] == 700
    rows28 = load_curve_csv_rows(pkg28.csv_path)
    f_sep28 = round(20.0 * 25)
    assert rows28[f_sep28 - 1]["load_kN"] > 0.0 and rows28[f_sep28]["load_kN"] == 0.0

    # Generic CFRP rigid burst plan + SO(3) zero-oscillation check
    npz20 = np.load(pkg20.npz_path, allow_pickle=False)
    plan = build_cfrp_burst_plan(
        spec,
        load_curve_csv_rows(pkg20.csv_path),
        delam_drop_frames=[int(x) for x in npz20["delam_drop_frames"]],
        tear_start_frame=int(npz20["tear_start_frame"]),
        full_sep_frame=int(npz20["full_sep_frame"]),
    )
    assert plan.total_splinter_ke_J <= plan.kinetic_budget_ceiling_J + 1e-12
    tow = plan.tows[0]
    rest_box = np.array(
        [
            [-1.0, -0.5, tow.z_break_mm - 20.0],
            [1.0, -0.5, tow.z_break_mm - 20.0],
            [-1.0, -0.5, tow.z_break_mm],
            [1.0, -0.5, tow.z_break_mm],
        ],
        dtype=np.float64,
    )
    fr1 = CFRPFrameKinematics(500, 3.0, 0.0, 2, 1.0, 2, True)
    fr2 = CFRPFrameKinematics(540, 5.0, 0.0, 2, 1.0, 2, True)
    p1, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_box, "lower", fr1)
    p2, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest_box, "lower", fr2)
    assert np.max(np.abs(p2 - p1)) == 0.0
    assert compute_clamped_cfrp_upper_jaw_disp_mm(fr1, 110.0, 0.3) == pytest.approx(3.0)

    # Missing container runtime raises clean OpenCourantUnavailableError
    monkeypatch.setattr(
        "pipeline.solvers.opencourant.check_opencourant_runtime",
        lambda img, expected_digest=None: type("H", (), {"ready": False, "docker_bin": None, "detail": "orbstack stopped"})(),
    )
    with pytest.raises(OpenCourantUnavailableError, match="orbstack stopped"):
        OpenCourantSolver().solve(spec, tmp_path / "no_docker", force_rerun=True)


def test_generic_th_csv_energy_gate_and_shard_budget(tmp_path: Path) -> None:
    spec = load_composition("t1b_anom_cfrp_delam")
    assert validate_quasi_static_energy(np.array([0.0, 0.01]), np.array([0.0, 1.0]), max_ratio=0.05)["ok"] is True
    with pytest.raises(QuasiStaticEnergyViolation):
        validate_quasi_static_energy(np.array([0.0, 0.09]), np.array([0.0, 1.0]), max_ratio=0.05)

    th_csv = tmp_path / "generic_th.csv"
    th_csv.write_text(
        "disp_mm,load_kN,gauge_elong_mm,min_area_ratio,kinetic_energy_J,internal_energy_J,regime\n"
        "0.0,0.0,0.0,1.0,0.0,0.0,idle\n"
        "0.8,20.0,0.40,0.996,0.010,1.00,elastic\n"
        "1.1,0.0,0.0,0.0,0.010,1.00,fracture\n",
        encoding="utf-8",
    )
    phys = parse_opencourant_th_csv(th_csv, spec)
    assert phys.separation_idx == 2

    u_e = compute_releasable_strain_energy_J(25.0, 110.0, 30.0, 135000.0)
    shards = [
        ShardSpec(k, 400, (0.0, 0.0, 0.0), (15.0, 2.0, 1.0), (0.0, 0.0, 0.0), 0.05, (25.0, 0.0, 0.0), (10.0, 0.0, 0.0), "box")
        for k in range(5)
    ]
    _, total_ke = enforce_kinetic_energy_budget(shards, 0.25 * u_e)
    assert total_ke <= 0.25 * u_e + 1e-12


# ---------------------------------------------------------------------------
# 4. CalculiX Offline Mock, Mesh Helpers, & CLI
# ---------------------------------------------------------------------------


def test_calculix_mesh_and_mocked_displacement_solve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = load_composition(
        "t1a_metal_ductile_fea",
        overrides={
            "experiment": {
                "material_specimen": {"imperfection_center_z_mm": 6.0},
                "failure_rule": {"site_coord_mm": 6.0},
            }
        },
    )
    mesh = build_c3d8i_octant_mesh(spec)
    assert mesh["full_z_mode"] is True
    assert "*ELEMENT, TYPE=C3D8I" in build_calculix_inp_text(spec, mesh)

    rest_xyz = mesh["rest_xyz"]
    n_nodes = rest_xyz.shape[0]
    fea_dir = tmp_path / "fea"
    fea_dir.mkdir(parents=True, exist_ok=True)
    fake_frd = fea_dir / f"{spec.sample_id}.frd"
    fake_dat = fea_dir / f"{spec.sample_id}.dat"

    def make_fake_u(eps_z: float) -> np.ndarray:
        u = np.zeros((n_nodes, 3), dtype=np.float64)
        z = rest_xyz[:, 2]
        neck = 1.0 + 1.8 * eps_z * np.exp(-0.5 * ((z - 6.0) / 10.0) ** 2)
        radial_shrink = 1.0 - (1.0 / np.sqrt(np.maximum(1.0, (1.0 + eps_z) * neck)))
        u[:, 0] = -rest_xyz[:, 0] * radial_shrink
        u[:, 1] = -rest_xyz[:, 1] * radial_shrink
        u[:, 2] = (z - z[0]) * eps_z
        return u

    fake_steps = [(round(0.05 * k, 6), make_fake_u(0.032 * k)) for k in range(1, 21)]
    fake_rf = {t: (3000.0 + 2500.0 * min(1.0, t * 2.0) - 800.0 * max(0.0, t - 0.5)) for t, _ in fake_steps}

    monkeypatch.setattr("pipeline.solvers.calculix.CCX_BIN", Path("/bin/sh"))

    def fake_run(cmd, cwd, capture_output, text, env, timeout):
        fake_frd.write_text("mock", encoding="utf-8")
        fake_dat.write_text("mock", encoding="utf-8")
        return type("Proc", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr("pipeline.solvers.calculix.subprocess.run", fake_run)
    monkeypatch.setattr("pipeline.solvers.calculix.parse_frd_displacements", lambda p, n: fake_steps)
    monkeypatch.setattr("pipeline.solvers.calculix.parse_dat_rf_top", lambda p: fake_rf)

    phys = CalculiXSolver().solve(spec, tmp_path)
    assert phys.driver_mode == "field_3d"
    assert abs(float(phys.measured_deformation.neck_center_z_mm) - 6.0) < 2.0

    pkg = schedule_render_trajectory(spec, phys, tmp_path, plot_checkup=False)
    assert verify_trajectory_physics(pkg)["physics_ok"] is True

    pts = [i / 30.0 for i in range(spec.total_frames)]
    with pytest.raises(ValueError, match="csv_rows is required"):
        build_downstream_timeline_entry(pkg.populated_spec, pts, csv_rows=None)
    tl_entry = build_downstream_timeline_entry(pkg.populated_spec, pts, csv_rows=load_curve_csv_rows(pkg.csv_path))
    assert tl_entry["t_necking_start"] is not None and tl_entry["t_necking_start"] < tl_entry["t_frac_post"]


def test_mesh_helpers_and_offline_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    gz0, gz1 = compute_post_fracture_gauge_z_mm((-26.0, 26.0), (-25.0, 25.0), 0.0, 4.5)
    assert gz0 == pytest.approx(-26.0) and gz1 == pytest.approx(30.5)

    mp4 = tmp_path / "videos" / "s1.mp4"
    mp4.parent.mkdir(parents=True, exist_ok=True)
    mp4.write_bytes(b"mp4-bytes")
    vis = tmp_path / "visual_checkups" / "s1"
    vis.mkdir(parents=True, exist_ok=True)
    (vis / "render_report.json").write_text(
        json.dumps({"trajectory_sha256": "t1", "render_spec_sha256": "sp1", "mp4_sha256": sha256_file(mp4)}),
        encoding="utf-8",
    )
    assert resolve_preserved_mp4_binding(vis, tmp_path, "s1", "t1", "sp1") == (str(mp4), sha256_file(mp4))

    cli_main(["presets"])
    out_p = json.loads(capsys.readouterr().out)
    assert out_p["solver"] == ["calculix_default", "opencourant_explicit_arm64"]

    cli_main(["audit"])
    assert json.loads(capsys.readouterr().out)["ok"] is True

    spec_file = tmp_path / "cfrp.json"
    cli_main(["compose", "--composition", "t1b_anom_cfrp_delam", "--out-json", str(spec_file)])
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert pipeline.list_presets()["compositions"] == list_presets()["compositions"]


# ---------------------------------------------------------------------------
# 5. Round-1 Review Regression Guards (BLOCK #1 - #7)
# ---------------------------------------------------------------------------


def test_cfrp_pre_fracture_single_ke_spike_cannot_bypass_gate(tmp_path: Path) -> None:
    """BLOCK #1: A single pre-fracture KE/IE=12% spike before any load drop must fail the 5% gate."""
    base_cfrp = load_composition("t1b_anom_cfrp_delam")
    # Monotonic pre-peak curve has zero pre-peak delamination drops -> match delam_stages=()
    spec = replace(
        base_cfrp,
        experiment=replace(
            base_cfrp.experiment,
            failure_rule=replace(base_cfrp.experiment.failure_rule, delam_stages=(), delam_opening_style="none"),
        ),
    )
    _, _, meta = build_opencourant_rad_deck(spec)
    t_end = float(meta["t_end"])
    t_ramp = float(meta["t_ramp"])
    u_max = float(meta["u_max"])
    n = 200
    t = np.linspace(0.0, t_end, n)
    v_c = u_max / (t_end - 0.5 * t_ramp)
    u = np.where(t <= t_ramp, 0.5 * v_c * t * t / t_ramp, v_c * (t - 0.5 * t_ramp))
    du = np.gradient(u)

    # Monotonic rise to peak at u=1.0, then sharp complete drop to 0 kN
    f = np.where(u <= 1.0, 28.0 * u, 0.0)
    ie = np.where(u <= 1.0, np.maximum(0.5 * f * u, 0.0), 14.0)
    ke_ok = np.where(u <= 1.0, 0.001 * ie, 4.2)  # Post-fracture KE = 30% IE is legitimate
    ext_w = np.cumsum(f * du)

    vtk_path = tmp_path / "cfrpA040.vtk"
    vtk_path.write_text(
        "# vtk DataFile Version 2.0\nCELL_DATA 2\n"
        "SCALARS PART_ID int 1\nLOOKUP_TABLE default\n1 5\n"
        "SCALARS EROSION_STATUS int 1\nLOOKUP_TABLE default\n0 0\n",
        encoding="utf-8",
    )

    def write_csv(path: Path, ke_arr: np.ndarray) -> None:
        with path.open("w", encoding="utf-8", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=["time", "INTERNAL ENERGY", "KINETIC ENERGY", "EXTERNAL WORK"])
            w.writeheader()
            for k in range(n):
                w.writerow(
                    {
                        "time": round(float(t[k]), 6),
                        "INTERNAL ENERGY": round(float(ie[k]), 6),
                        "KINETIC ENERGY": round(float(ke_arr[k]), 6),
                        "EXTERNAL WORK": round(float(ext_w[k]), 6),
                    }
                )

    ok_csv = tmp_path / "ok.csv"
    write_csv(ok_csv, ke_ok)
    phys = parse_opencourant_cfrp_results(ok_csv, [vtk_path], spec, meta)
    assert phys.summary["pre_fracture_energy_gate"]["ok"] is True
    assert phys.summary["post_fracture_ke_release_ratio"] >= 0.25

    # Inject a SINGLE pre-fracture 12% KE spike while load is still rising monotonically
    ke_spike = ke_ok.copy()
    spike_idx = int(np.searchsorted(u, 0.55))
    ke_spike[spike_idx] = 0.12 * ie[spike_idx]
    bad_csv = tmp_path / "single_spike.csv"
    write_csv(bad_csv, ke_spike)
    with pytest.raises(QuasiStaticEnergyViolation, match="quasi-static violation"):
        parse_opencourant_cfrp_results(bad_csv, [vtk_path], spec, meta)


def test_cfrp_transient_zero_with_reload_not_treated_as_complete_separation(tmp_path: Path) -> None:
    """BLOCK #2: Transient zero followed by sustained 16 kN reload must NOT be marked complete separation."""
    spec = load_composition("t1b_anom_cfrp_delam")
    _, _, meta = build_opencourant_rad_deck(spec)
    t_end = float(meta["t_end"])
    t_ramp = float(meta["t_ramp"])
    u_max = float(meta["u_max"])
    n = 200
    t = np.linspace(0.0, t_end, n)
    v_c = u_max / (t_end - 0.5 * t_ramp)
    u = np.where(t <= t_ramp, 0.5 * v_c * t * t / t_ramp, v_c * (t - 0.5 * t_ramp))
    du = np.gradient(u)

    # Peak 30 kN -> brief 0 kN dip -> sustained 16 kN reload through end
    f = np.zeros(n, dtype=np.float64)
    for k in range(n):
        if u[k] <= 0.9:
            f[k] = 33.3 * u[k]
        elif u[k] <= 1.0:
            f[k] = 0.0
        else:
            f[k] = 16.0
    ie = np.maximum(0.5 * f * u, 0.01)
    ke = 0.001 * ie
    ext_w = np.cumsum(f * du)

    csv_path = tmp_path / "reload.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=["time", "INTERNAL ENERGY", "KINETIC ENERGY", "EXTERNAL WORK"])
        w.writeheader()
        for k in range(n):
            w.writerow(
                {
                    "time": round(float(t[k]), 6),
                    "INTERNAL ENERGY": round(float(ie[k]), 6),
                    "KINETIC ENERGY": round(float(ke[k]), 6),
                    "EXTERNAL WORK": round(float(ext_w[k]), 6),
                }
            )
    with pytest.raises(ValueError, match="sustained complete separation"):
        parse_opencourant_cfrp_results(csv_path, [], spec, meta)

    # Also verify generic parse_opencourant_th_csv rejects transient zero followed by reload
    th_reload = tmp_path / "generic_reload.csv"
    th_reload.write_text(
        "disp_mm,load_kN,gauge_elong_mm,min_area_ratio,kinetic_energy_J,internal_energy_J,regime\n"
        "0.0,0.0,0.0,1.0,0.0,0.0,idle\n"
        "0.6,25.0,0.30,0.996,0.010,1.00,elastic\n"
        "0.8,0.0,0.35,0.996,0.010,1.00,delam_drop\n"
        "1.0,16.0,0.45,0.995,0.010,1.20,delam_reload\n",
        encoding="utf-8",
    )
    assert parse_opencourant_th_csv(th_reload, spec).separation_idx is None


def test_slip_deck_geometry_matches_render_actors_span_and_embed() -> None:
    """BLOCK #3: Solved unclamped slip bar spans [-L/2, +L/2+embed] with upper jaw lip at +L/2."""
    base = load_composition("t1b_anom_unclamped_slip")
    for embed in (16.0, 22.0):
        spec = replace(
            base,
            experiment=replace(
                base.experiment,
                apparatus_clamp=replace(base.experiment.apparatus_clamp, embed_length_mm=embed),
            ),
        )
        L = float(spec.experiment.material_specimen.free_length_mm)
        starter, _, meta = build_opencourant_rad_deck(spec)
        lines = starter.splitlines()

        node_z: dict[int, float] = {}
        bar_nids: set[int] = set()
        jaw_nids: set[int] = set()
        section = ""
        for ln in lines:
            if ln.startswith("/"):
                section = ln.strip()
                continue
            if section == "/NODE":
                parts = ln.split()
                if len(parts) == 4:
                    node_z[int(parts[0])] = float(parts[3])
            elif section == "/BRICK/1":
                parts = [int(x) for x in ln.split()]
                bar_nids.update(parts[1:])
            elif section == "/BRICK/2":
                parts = [int(x) for x in ln.split()]
                jaw_nids.update(parts[1:])

        bar_zs = [node_z[n] for n in bar_nids]
        jaw_zs = [node_z[n] for n in jaw_nids]
        assert min(bar_zs) == pytest.approx(-0.5 * L)
        assert max(bar_zs) == pytest.approx(0.5 * L + embed)
        assert any(abs(z - 0.5 * L) < 1e-6 for z in bar_zs)
        assert min(jaw_zs) == pytest.approx(0.5 * L)
        assert max(jaw_zs) == pytest.approx(0.5 * L + embed + 2.0)
        assert meta["z_fixed_mm"] == pytest.approx(-0.5 * L)
        assert meta["z_upper_jaw_lip_mm"] == pytest.approx(0.5 * L)
        assert meta["z_bar_top_mm"] == pytest.approx(0.5 * L + embed)


def test_reschedule_rejects_solver_config_change_and_tightened_ke_gate(tmp_path: Path) -> None:
    """BLOCK #4: Rescheduling cannot bypass solver_config changes or tightened max_ke_ie_ratio."""
    spec = load_composition("t1b_anom_cfrp_delam")
    _, _, meta = build_opencourant_rad_deck(spec)
    csv_path, vtk_paths = _write_synthetic_cfrp_th_csv_and_vtk(tmp_path, meta, high_ke=False)
    phys = save_physical_trajectory(parse_opencourant_cfrp_results(csv_path, vtk_paths, spec, meta), tmp_path)
    loaded = load_physical_trajectory(tmp_path, spec.sample_id)

    # Tightening max_ke_ie_ratio below observed (~0.001) must fail during schedule and verify
    tighter = replace(
        spec,
        production=replace(spec.production, solver=replace(spec.production.solver, max_ke_ie_ratio=0.0001)),
    )
    with pytest.raises(ValidationError, match="Tightened max_ke_ie_ratio"):
        schedule_render_trajectory(tighter, loaded, tmp_path / "tight", plot_checkup=False)

    # Mutating mpi_ranks or opencourant_digest must be rejected without re-solve
    diff_ranks = replace(
        spec,
        production=replace(spec.production, solver=replace(spec.production.solver, mpi_ranks=2)),
    )
    with pytest.raises(ValidationError, match="mpi_ranks"):
        ensure_solver_compatible(diff_ranks, loaded)

    diff_digest = replace(
        spec,
        production=replace(
            spec.production,
            solver=replace(spec.production.solver, opencourant_digest="sha256:0000000000000000"),
        ),
    )
    with pytest.raises(ValidationError, match="opencourant_digest"):
        schedule_render_trajectory(diff_digest, loaded, tmp_path / "diff_dig", plot_checkup=False)

    # Round-2 BLOCK #1: Legacy PhysicalTrajectory missing solver_config (or missing key) MUST be rejected!
    legacy_empty = replace(loaded, solver_config={})
    with pytest.raises(ValidationError, match="missing solver_config"):
        schedule_render_trajectory(diff_ranks, legacy_empty, tmp_path / "legacy_empty", plot_checkup=False)
    with pytest.raises(ValidationError, match="missing solver_config"):
        ensure_solver_compatible(spec, legacy_empty)

    partial_cfg = dict(loaded.solver_config)
    partial_cfg.pop("mpi_ranks", None)
    legacy_partial = replace(loaded, solver_config=partial_cfg)
    with pytest.raises(ValidationError, match="missing required solver_config key 'mpi_ranks'"):
        schedule_render_trajectory(spec, legacy_partial, tmp_path / "legacy_partial", plot_checkup=False)

    # Modern PhysicalTrajectory with ONLY TimelinePlan changed succeeds without re-solving
    timeline_only = replace(
        spec,
        production=replace(
            spec.production,
            timeline=replace(spec.production.timeline, duration_s=24.0, final_separation_s=16.0, post_observe_s=8.0),
        ),
    )
    pkg_ok = schedule_render_trajectory(timeline_only, loaded, tmp_path / "timeline_only", plot_checkup=False)
    assert verify_trajectory_physics(pkg_ok)["physics_ok"] is True


def test_field_3d_respects_first_event_s_and_validator_guards_m1_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BLOCK #5 & #6: field_3d honors first_event_s + displacement_profile; validator rejects unsupported profiles/geometries."""
    spec = load_composition("t1a_metal_ductile_fea")

    # BLOCK #5: Unsupported displacement profiles rejected upfront (including 弹塑双段匀速 on slip & CFRP drivers)
    for bad_prof in ("缓起加速", "分段停载"):
        bad_spec = replace(
            spec,
            production=replace(
                spec.production,
                timeline=replace(spec.production.timeline, displacement_profile=bad_prof),  # type: ignore[arg-type]
            ),
        )
        with pytest.raises(ValidationError, match="displacement_profile"):
            validate_sample(bad_spec)

    for non_field_cid in ("t1b_anom_unclamped_slip", "t1b_anom_cfrp_delam"):
        nf_spec = load_composition(non_field_cid)
        nf_bi = replace(
            nf_spec,
            production=replace(
                nf_spec.production,
                timeline=replace(nf_spec.production.timeline, displacement_profile="弹塑双段匀速"),
            ),
        )
        with pytest.raises(ValidationError, match="not implemented"):
            validate_sample(nf_bi)

    # Round-2 BLOCK #2: first_event_s colliding with final loaded frame (F434) or separation (F435) must fail loudly
    for bad_t in (14.466667, 14.5):
        bad_event_spec = replace(
            spec,
            production=replace(
                spec.production,
                timeline=replace(spec.production.timeline, first_event_s=bad_t),
            ),
        )
        with pytest.raises(ValidationError, match="Quantized fracture timeline|Non-monotonic fracture timeline"):
            validate_sample(bad_event_spec)

    # Placeable near-fracture first_event_s=14.4 (F432 < F434) passes validation
    spec_14_4 = replace(
        spec,
        production=replace(
            spec.production,
            timeline=replace(spec.production.timeline, first_event_s=14.4),
        ),
    )
    validate_sample(spec_14_4)

    # Round-3 regression guard: CFRP 1-step (same frame F413) & 2-step (adjacent F412->F413) brittle snap
    # without pre-delamination must validate, schedule, and pass verify_trajectory_physics.
    cfrp_base = load_composition("t1b_anom_cfrp_delam")
    for p_steps, km_val, ev_s, exp_tear_f in ((1, 120.0, 13.766667, 413), (2, 2500.0, 13.733333, 412)):
        brittle_cfrp = replace(
            cfrp_base,
            sample_id=f"t1b_cfrp_brittle_{p_steps}step",
            experiment=replace(
                cfrp_base.experiment,
                apparatus_clamp=replace(
                    cfrp_base.experiment.apparatus_clamp,
                    machine_stiffness_kN_per_mm=km_val,
                ),
                failure_rule=replace(
                    cfrp_base.experiment.failure_rule,
                    delam_stages=(),
                    delam_opening_style="none",
                    debond_length_mm=0.0,
                    debond_opening_mm=0.0,
                    progression_steps=p_steps,
                ),
            ),
            production=replace(
                cfrp_base.production,
                timeline=replace(
                    cfrp_base.production.timeline,
                    first_event_s=ev_s,
                    final_separation_s=13.766667,
                ),
            ),
        )
        validate_sample(brittle_cfrp)
        _, _, b_meta = build_opencourant_rad_deck(brittle_cfrp)
        b_dir = tmp_path / f"brittle_{p_steps}"
        b_dir.mkdir()
        b_csv, b_vtks = _write_synthetic_cfrp_th_csv_and_vtk(b_dir, b_meta, high_ke=False)
        b_phys = parse_opencourant_cfrp_results(b_csv, b_vtks, brittle_cfrp, b_meta)
        b_pkg = schedule_render_trajectory(brittle_cfrp, b_phys, b_dir, plot_checkup=False)
        assert verify_trajectory_physics(b_pkg)["physics_ok"] is True
        b_npz = np.load(b_pkg.npz_path, allow_pickle=False)
        assert int(b_npz["tear_start_frame"]) == exp_tear_f
        assert int(b_npz["full_sep_frame"]) == 413
        b_rows = load_curve_csv_rows(b_pkg.csv_path)
        assert b_rows[412]["load_kN"] > 0.0 and b_rows[413]["load_kN"] == 0.0

        # Switching ONLY backend to calculix (which emits field_3d) must fail upfront in validate_sample
        brittle_ccx = replace(
            brittle_cfrp,
            production=replace(
                brittle_cfrp.production,
                solver=replace(brittle_cfrp.production.solver, backend="calculix"),
            ),
        )
        with pytest.raises(ValidationError, match="Quantized fracture timeline|Non-monotonic fracture timeline"):
            validate_sample(brittle_ccx)

    # BLOCK #6: Unsupported Milestone-1 geometries (cutout / circular rod) rejected upfront
    with_hole = replace(
        spec,
        experiment=replace(
            spec.experiment,
            material_specimen=replace(spec.experiment.material_specimen, geometric_feature="中心孔"),
        ),
    )
    with pytest.raises(ValidationError, match="geometric_feature"):
        validate_sample(with_hole)

    round_rod = replace(
        spec,
        experiment=replace(
            spec.experiment,
            material_specimen=replace(
                spec.experiment.material_specimen,
                profile="圆棒",
                section_shape="圆形",
                thickness_mm=None,
            ),
        ),
    )
    with pytest.raises(ValidationError, match="Milestone 1"):
        validate_sample(round_rod)

    # BLOCK #5: field_3d scheduler honors first_event_s and distinguishes 近似匀速 vs 弹塑双段匀速
    mesh = build_c3d8i_octant_mesh(spec)
    rest_xyz = mesh["rest_xyz"]
    n_nodes = rest_xyz.shape[0]
    fea_dir = tmp_path / "fea"
    fea_dir.mkdir(parents=True, exist_ok=True)
    fake_frd = fea_dir / f"{spec.sample_id}.frd"
    fake_dat = fea_dir / f"{spec.sample_id}.dat"

    def make_fake_u(eps_z: float) -> np.ndarray:
        u = np.zeros((n_nodes, 3), dtype=np.float64)
        z = rest_xyz[:, 2]
        neck = 1.0 + 1.8 * eps_z * np.exp(-0.5 * (z / 10.0) ** 2)
        radial_shrink = 1.0 - (1.0 / np.sqrt(np.maximum(1.0, (1.0 + eps_z) * neck)))
        u[:, 0] = -rest_xyz[:, 0] * radial_shrink
        u[:, 1] = -rest_xyz[:, 1] * radial_shrink
        u[:, 2] = (z - z[0]) * eps_z
        return u

    fake_steps = [(round(0.05 * k, 6), make_fake_u(0.032 * k)) for k in range(1, 21)]
    fake_rf = {t: (3000.0 + 2500.0 * min(1.0, t * 2.0) - 800.0 * max(0.0, t - 0.5)) for t, _ in fake_steps}
    monkeypatch.setattr("pipeline.solvers.calculix.CCX_BIN", Path("/bin/sh"))
    monkeypatch.setattr(
        "pipeline.solvers.calculix.subprocess.run",
        lambda *a, **kw: (
            fake_frd.write_text("m", encoding="utf-8"),
            fake_dat.write_text("m", encoding="utf-8"),
            type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})(),
        )[-1],
    )
    monkeypatch.setattr("pipeline.solvers.calculix.parse_frd_displacements", lambda p, n: fake_steps)
    monkeypatch.setattr("pipeline.solvers.calculix.parse_dat_rf_top", lambda p: fake_rf)

    phys = CalculiXSolver().solve(spec, tmp_path)

    # Also check BLOCK #4 on CalculiX mesh resolution mutation
    diff_mesh = replace(
        spec,
        production=replace(spec.production, solver=replace(spec.production.solver, fea_mesh_resolution=(2, 2, 10))),
    )
    with pytest.raises(ValidationError, match="fea_mesh_resolution"):
        schedule_render_trajectory(diff_mesh, phys, tmp_path / "diff_mesh", plot_checkup=False)

    # Compare first_event_s=11.2 vs first_event_s=7.5
    spec_early = replace(
        spec,
        production=replace(
            spec.production,
            timeline=replace(spec.production.timeline, first_event_s=7.5),
        ),
    )
    pkg_late = schedule_render_trajectory(spec, phys, tmp_path / "late", plot_checkup=False)
    pkg_early = schedule_render_trajectory(spec_early, phys, tmp_path / "early", plot_checkup=False)
    rows_late = load_curve_csv_rows(pkg_late.csv_path)
    rows_early = load_curve_csv_rows(pkg_early.csv_path)
    t_neck_late = next(r["time_sec"] for r in rows_late if r["local_neck_ratio"] <= 0.85)
    t_neck_early = next(r["time_sec"] for r in rows_early if r["local_neck_ratio"] <= 0.85)
    assert t_neck_early < t_neck_late - 2.0

    pkg_14_4 = schedule_render_trajectory(spec_14_4, phys, tmp_path / "ev_14_4", plot_checkup=False)
    rows_14_4 = load_curve_csv_rows(pkg_14_4.csv_path)
    assert phys.first_event_idx is not None
    event_d = float(phys.disps_mm[phys.first_event_idx])
    f_14_4 = round(14.4 * spec.production.timeline.fps)
    assert rows_14_4[f_14_4]["crosshead_disp_mm"] == pytest.approx(event_d, abs=1e-4)
    assert rows_14_4[f_14_4 - 1]["crosshead_disp_mm"] < event_d

    # Compare 近似匀速 vs 弹塑双段匀速 explicitly
    spec_uniform = replace(
        spec,
        production=replace(
            spec.production,
            timeline=replace(spec.production.timeline, displacement_profile="近似匀速"),
        ),
    )
    spec_bilinear = replace(
        spec,
        production=replace(
            spec.production,
            timeline=replace(spec.production.timeline, displacement_profile="弹塑双段匀速"),
        ),
    )
    pkg_uni = schedule_render_trajectory(spec_uniform, phys, tmp_path / "uni", plot_checkup=False)
    pkg_bi = schedule_render_trajectory(spec_bilinear, phys, tmp_path / "bi", plot_checkup=False)
    rows_uni = load_curve_csv_rows(pkg_uni.csv_path)
    rows_bi = load_curve_csv_rows(pkg_bi.csv_path)
    mid_f = round(3.0 * spec.production.timeline.fps)
    assert abs(rows_bi[mid_f]["crosshead_disp_mm"] - rows_uni[mid_f]["crosshead_disp_mm"]) > 0.1


def test_opencourant_digest_verification_fail_closed_and_immutable_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BLOCK #7: Digest mismatch or unreadable RepoDigests fails closed; matching digest runs immutable repo@sha256 ref."""
    spec = load_composition("t1b_anom_unclamped_slip")
    expected_dig = spec.production.solver.opencourant_digest
    assert expected_dig and expected_dig.startswith("sha256:")
    pinned_ref = f"opencourant/opencourant@{expected_dig}"

    monkeypatch.setattr("pipeline.solvers.opencourant.resolve_docker_binary", lambda: "/mock/docker")

    # (a) Mismatch -> ready=False & OpenCourantUnavailableError
    def run_mismatch(cmd, **kw):
        if cmd[1] == "info":
            return type("P", (), {"returncode": 0, "stdout": "29.8.2 aarch64", "stderr": ""})()
        return type("P", (), {"returncode": 0, "stdout": json.dumps(["opencourant/opencourant@sha256:deadbeef"]), "stderr": ""})()

    monkeypatch.setattr("pipeline.solvers.opencourant.subprocess.run", run_mismatch)
    h_bad = check_opencourant_runtime(spec.production.solver.opencourant_image, expected_digest=expected_dig)
    assert h_bad.ready is False and h_bad.digest_ok is False and h_bad.resolved_image_ref is None
    with pytest.raises(OpenCourantUnavailableError, match="digest mismatch"):
        OpenCourantSolver().solve(spec, tmp_path / "mismatch", force_rerun=True)

    # (b) Empty RepoDigests -> ready=False & OpenCourantUnavailableError
    def run_empty_dig(cmd, **kw):
        if cmd[1] == "info":
            return type("P", (), {"returncode": 0, "stdout": "29.8.2 aarch64", "stderr": ""})()
        return type("P", (), {"returncode": 0, "stdout": "[]", "stderr": ""})()

    monkeypatch.setattr("pipeline.solvers.opencourant.subprocess.run", run_empty_dig)
    h_empty = check_opencourant_runtime(spec.production.solver.opencourant_image, expected_digest=expected_dig)
    assert h_empty.ready is False and h_empty.digest_ok is False
    with pytest.raises(OpenCourantUnavailableError, match="RepoDigests"):
        OpenCourantSolver().solve(spec, tmp_path / "empty_dig", force_rerun=True)

    # (c) Exact match -> ready=True, runs immutable repo@sha256 ref, records verified digest
    _, _, deck_meta = build_opencourant_rad_deck(spec)
    docker_run_cmds: list[list[str]] = []

    def run_match(cmd, **kw):
        if cmd[1] == "info":
            return type("P", (), {"returncode": 0, "stdout": "29.8.2 aarch64", "stderr": ""})()
        if cmd[1] == "image":
            return type("P", (), {"returncode": 0, "stdout": json.dumps([pinned_ref]), "stderr": ""})()
        docker_run_cmds.append(list(cmd))
        oc_dir = Path(cmd[cmd.index("-v") + 1].split(":", 1)[0])
        job = spec.sample_id[:36]
        _write_synthetic_slip_th_csv(oc_dir / f"{job}T01.csv", deck_meta)
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr("pipeline.solvers.opencourant.subprocess.run", run_match)
    h_ok = check_opencourant_runtime(spec.production.solver.opencourant_image, expected_digest=expected_dig)
    assert h_ok.ready is True and h_ok.digest_ok is True and h_ok.resolved_image_ref == pinned_ref

    phys = OpenCourantSolver().solve(spec, tmp_path / "match_run", force_rerun=True)
    assert len(docker_run_cmds) == 1
    assert pinned_ref in docker_run_cmds[0]
    assert spec.production.solver.opencourant_image not in docker_run_cmds[0]
    assert phys.summary["opencourant_digest"] == expected_dig
    assert phys.summary["opencourant_resolved_image"] == pinned_ref

    # Round-2 NON-BLOCKING: Empty string or None digest rejected by both validator and OpenCourantSolver.solve
    for empty_dig in ("", None):
        unpinned = replace(
            spec,
            production=replace(spec.production, solver=replace(spec.production.solver, opencourant_digest=empty_dig)),
        )
        with pytest.raises(ValidationError, match="pinned sha256 opencourant_digest"):
            validate_sample(unpinned)
        with pytest.raises(OpenCourantUnavailableError, match="pinned sha256 opencourant_digest"):
            OpenCourantSolver().solve(unpinned, tmp_path / f"unpinned_{empty_dig}", force_rerun=True)


# ---------------------------------------------------------------------------
# 6. Cloud Codex P2 Hardening Regression Guards (All 9 Findings)
# ---------------------------------------------------------------------------


def test_cloud_p2_bounds_stop_rules_and_fracture_plane_alignment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers intact preview bounds, slip first_event_s bounds, machine_stop_rule, and neck/site alignment."""
    # (1) Intact 10s field_3d preview indices must stay strictly within [0, 299]
    idx_intact = compute_field_3d_checkup_indices(total_frames=300, fps=30, final_separation_s=None)
    assert len(idx_intact) == 4 and all(0 <= i < 300 for i in idx_intact) and idx_intact[-1] == 299

    # (2) Intact slip first_event_s beyond duration_s must fail upfront in validate_sample
    slip = load_composition("t1b_anom_unclamped_slip")
    slip_oob = replace(
        slip,
        production=replace(slip.production, timeline=replace(slip.production.timeline, first_event_s=25.0)),
    )
    with pytest.raises(ValidationError, match="first_event_s"):
        validate_sample(slip_oob)

    # (3) Metal imperfection_center_z_mm misaligned with site_coord_mm must fail upfront
    metal = load_composition("t1a_metal_ductile_fea")
    misaligned = replace(
        metal,
        experiment=replace(
            metal.experiment,
            material_specimen=replace(metal.experiment.material_specimen, imperfection_center_z_mm=20.0),
        ),
    )
    with pytest.raises(ValidationError, match="site_coord_mm"):
        validate_sample(misaligned)

    # (4) machine_stop_rule ('断后即停', '短续行自动停机', '全程不停') honored on field_3d
    mesh = build_c3d8i_octant_mesh(metal)
    rest_xyz = mesh["rest_xyz"]
    n_nodes = rest_xyz.shape[0]
    fea_dir = tmp_path / "fea"
    fea_dir.mkdir(parents=True, exist_ok=True)
    fake_frd = fea_dir / f"{metal.sample_id}.frd"
    fake_dat = fea_dir / f"{metal.sample_id}.dat"

    def make_fake_u(eps_z: float) -> np.ndarray:
        u = np.zeros((n_nodes, 3), dtype=np.float64)
        z = rest_xyz[:, 2]
        neck = 1.0 + 1.8 * eps_z * np.exp(-0.5 * (z / 10.0) ** 2)
        radial_shrink = 1.0 - (1.0 / np.sqrt(np.maximum(1.0, (1.0 + eps_z) * neck)))
        u[:, 0] = -rest_xyz[:, 0] * radial_shrink
        u[:, 1] = -rest_xyz[:, 1] * radial_shrink
        u[:, 2] = (z - z[0]) * eps_z
        return u

    fake_steps = [(round(0.05 * k, 6), make_fake_u(0.032 * k)) for k in range(1, 21)]
    fake_rf = {t: (3000.0 + 2500.0 * min(1.0, t * 2.0) - 800.0 * max(0.0, t - 0.5)) for t, _ in fake_steps}
    monkeypatch.setattr("pipeline.solvers.calculix.CCX_BIN", Path("/bin/sh"))
    monkeypatch.setattr(
        "pipeline.solvers.calculix.subprocess.run",
        lambda *a, **kw: (
            fake_frd.write_text("m", encoding="utf-8"),
            fake_dat.write_text("m", encoding="utf-8"),
            type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})(),
        )[-1],
    )
    monkeypatch.setattr("pipeline.solvers.calculix.parse_frd_displacements", lambda p, n: fake_steps)
    monkeypatch.setattr("pipeline.solvers.calculix.parse_dat_rf_top", lambda p: fake_rf)
    phys_m = CalculiXSolver().solve(metal, tmp_path)

    metal_stop = replace(
        metal,
        experiment=replace(metal.experiment, failure_rule=replace(metal.experiment.failure_rule, machine_stop_rule="断后即停")),
    )
    phys_stop = replace(phys_m, experiment_sha256=experiment_physics_fingerprint(metal_stop.experiment))
    pkg_stop = schedule_render_trajectory(metal_stop, phys_stop, tmp_path / "stop", plot_checkup=False)
    rows_stop = load_curve_csv_rows(pkg_stop.csv_path)
    f_sep = round(metal.production.timeline.final_separation_s * metal.production.timeline.fps)  # type: ignore[operator]
    assert rows_stop[-1]["crosshead_disp_mm"] == pytest.approx(rows_stop[f_sep]["crosshead_disp_mm"], abs=1e-6)

    metal_run = replace(
        metal,
        experiment=replace(metal.experiment, failure_rule=replace(metal.experiment.failure_rule, machine_stop_rule="全程不停")),
    )
    phys_run = replace(phys_m, experiment_sha256=experiment_physics_fingerprint(metal_run.experiment))
    pkg_run = schedule_render_trajectory(metal_run, phys_run, tmp_path / "run", plot_checkup=False)
    rows_run = load_curve_csv_rows(pkg_run.csv_path)
    assert rows_run[-1]["crosshead_disp_mm"] > rows_run[f_sep + 30]["crosshead_disp_mm"] + 2.0


def test_cloud_p2_cfrp_tow_area_stiffness_solved_delam_anchor_and_slip_ke_gate(tmp_path: Path) -> None:
    """Covers CFRP surviving area, stiffness_drop_frac deck linkage, solved delam mapping, first_event_s anchor, and slip energy gate."""
    cfrp = load_composition("t1b_anom_cfrp_delam")

    # (5) Changing stiffness_drop_frac must change generated OpenCourant laminate ply thicknesses & starter deck
    s1, _, m1 = build_opencourant_rad_deck(cfrp)
    st0 = replace(cfrp.experiment.failure_rule.delam_stages[0], stiffness_drop_frac=0.30)
    cfrp_thick_outer = replace(
        cfrp,
        experiment=replace(
            cfrp.experiment,
            failure_rule=replace(
                cfrp.experiment.failure_rule,
                delam_stages=(st0, *cfrp.experiment.failure_rule.delam_stages[1:]),
            ),
        ),
    )
    s2, _, m2 = build_opencourant_rad_deck(cfrp_thick_outer)
    assert m2["ply_thicknesses_mm"][0] > m1["ply_thicknesses_mm"][0] + 0.25
    assert s1 != s2

    # (6) Surviving area during intermediate CFRP rupture must match tow_grid_partitions() exactly
    #     (requires a stiff load frame so multi-step collapse stays monotonically reachable without snap-back)
    csv_path, vtk_paths = _write_synthetic_cfrp_th_csv_and_vtk(tmp_path, m1, high_ke=False)
    cfrp_prog3 = replace(
        cfrp,
        experiment=replace(
            cfrp.experiment,
            apparatus_clamp=replace(cfrp.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=2500.0),
            failure_rule=replace(cfrp.experiment.failure_rule, progression_steps=3),
        ),
    )
    phys = parse_opencourant_cfrp_results(csv_path, vtk_paths, cfrp_prog3, m1)
    nx_t, ny_t = cfrp_prog3.experiment.material_specimen.tow_grid
    raw_w, raw_t, snap_step = tow_grid_partitions(nx_t, ny_t, cfrp_prog3.seed, 3)
    tow_areas = np.array([float(raw_w[ix] * raw_t[iy]) for ix in range(nx_t) for iy in range(ny_t)], dtype=np.float64)
    tear_idx = int(phys.summary["tear_start_step_idx"])
    assert phys.local_neck_ratios[tear_idx] == pytest.approx(float(np.sum(tow_areas[snap_step > 0])), abs=1e-6)
    assert phys.local_neck_ratios[tear_idx + 1] == pytest.approx(float(np.sum(tow_areas[snap_step > 1])), abs=1e-6)

    # (7) Delamination indices derived strictly from solved load drops (never fabricating extra stages):
    #     - 1 drop in synthetic CSV -> 1 solved stage AND frame_active_delam_stage never exceeds 1 even at tear/post frames
    delam_steps = phys.field_arrays["delam_step_indices"].tolist()
    assert len(delam_steps) == 1

    # (7b) Zero solved pre-peak drops with configured delam_stages MUST fail loudly (never fabricate triggers)
    t_end, t_ramp, u_max = float(m1["t_end"]), float(m1["t_ramp"]), float(m1["u_max"])
    n_mono = 200
    t_m = np.linspace(0.0, t_end, n_mono)
    v_m = u_max / (t_end - 0.5 * t_ramp)
    u_m = np.where(t_m <= t_ramp, 0.5 * v_m * t_m * t_m / t_ramp, v_m * (t_m - 0.5 * t_ramp))
    f_m = np.where(u_m <= 1.0, 28.0 * u_m, 0.0)
    ie_m = np.where(u_m <= 1.0, np.maximum(0.5 * f_m * u_m, 0.0), 14.0)
    ke_m = np.where(u_m <= 1.0, 0.001 * ie_m, 2.5)
    ew_m = np.cumsum(f_m * np.gradient(u_m))
    mono_csv = tmp_path / "mono_no_drop.csv"
    with mono_csv.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=["time", "INTERNAL ENERGY", "KINETIC ENERGY", "EXTERNAL WORK"])
        w.writeheader()
        for k in range(n_mono):
            w.writerow(
                {
                    "time": round(float(t_m[k]), 6),
                    "INTERNAL ENERGY": round(float(ie_m[k]), 6),
                    "KINETIC ENERGY": round(float(ke_m[k]), 6),
                    "EXTERNAL WORK": round(float(ew_m[k]), 6),
                }
            )
    with pytest.raises(ValueError, match="zero pre-peak delamination load drops"):
        parse_opencourant_cfrp_results(mono_csv, vtk_paths, cfrp, m1)

    # (8) Rescheduling CFRP with different first_event_s anchors delam_drop_frames[0] exactly onto first_event_s,
    #     and activated stage count across all frames never exceeds solved drop count (1)
    spec_11s = replace(
        cfrp_prog3,
        production=replace(
            cfrp_prog3.production,
            timeline=replace(
                cfrp_prog3.production.timeline,
                duration_s=28.0,
                load_start_s=1.4,
                first_event_s=11.0,
                final_separation_s=20.0,
                post_observe_s=8.0,
                fps=25,
            ),
        ),
    )
    pkg_11s = schedule_render_trajectory(spec_11s, phys, tmp_path / "cfrp_11s", plot_checkup=False)
    assert pkg_11s.summary["delam_drop_frames"][0] == round(11.0 * 25)
    npz_11s = np.load(pkg_11s.npz_path, allow_pickle=False)
    assert int(np.max(npz_11s["frame_active_delam_stage"])) == 1

    # (8b) Changing spec.seed on solved CFRP trajectory MUST be rejected (prevents tow_grid_partitions mismatch)
    cfrp_diff_seed = replace(cfrp_prog3, seed=cfrp_prog3.seed + 1)
    with pytest.raises(ValidationError, match="sample_seed"):
        schedule_render_trajectory(cfrp_diff_seed, phys, tmp_path / "cfrp_diff_seed", plot_checkup=False)

    # (8c) Two-stage CFRP with real 2 pre-peak load drops:
    #      - At first_event_s=12.0s, stage-2 activation, early splinter release, AND 2nd CSV load drop must occur
    #        on the EXACT same frame (zero 1-frame drift).
    #      - Tight spacing F406 -> [406, 409] < F411 passes and aligns, while F407 fails loudly!
    n_2d = 281
    t_2d = np.linspace(0.0, t_end, n_2d)
    u_2d = np.where(t_2d <= t_ramp, 0.5 * v_m * t_2d * t_2d / t_ramp, v_m * (t_2d - 0.5 * t_ramp))
    f_2d = np.zeros(n_2d, dtype=np.float64)
    ie_2d = np.zeros(n_2d, dtype=np.float64)
    ke_2d = np.zeros(n_2d, dtype=np.float64)
    for k in range(n_2d):
        uk = u_2d[k]
        if uk < 0.72:
            f_2d[k] = 35.0 * uk
            ie_2d[k] = 0.5 * f_2d[k] * uk
            ke_2d[k] = 0.001 * ie_2d[k]
        elif uk < 0.76:
            f_2d[k] = 25.2 - 55.0 * (uk - 0.72)  # Drop #1 (~25.2 -> 23.0 kN)
            ie_2d[k] = 9.0
            ke_2d[k] = 0.002 * ie_2d[k]
        elif uk < 0.94:
            f_2d[k] = 23.0 + 26.0 * (uk - 0.76)  # Reload to ~27.7 kN
            ie_2d[k] = 11.0
            ke_2d[k] = 0.002 * ie_2d[k]
        elif uk < 0.98:
            f_2d[k] = 27.68 - 42.0 * (uk - 0.94)  # Drop #2 (~27.7 -> 26.0 kN)
            ie_2d[k] = 13.0
            ke_2d[k] = 0.002 * ie_2d[k]
        elif uk < 1.10:
            f_2d[k] = 26.0 + 18.0 * (uk - 0.98)  # Reload to peak ~28.2 kN
            ie_2d[k] = 15.0
            ke_2d[k] = 0.002 * ie_2d[k]
        elif uk < 1.15:
            f_2d[k] = 10.0 * (1.0 - (uk - 1.10) / 0.05)
            ie_2d[k] = 15.0
            ke_2d[k] = 3.0
        else:
            f_2d[k] = 0.0
            ie_2d[k] = 15.0
            ke_2d[k] = 2.0
    ew_2d = np.cumsum(f_2d * np.gradient(u_2d))
    csv_2d = tmp_path / "cfrp_2drop.csv"
    with csv_2d.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=["time", "INTERNAL ENERGY", "KINETIC ENERGY", "EXTERNAL WORK"])
        w.writeheader()
        for k in range(n_2d):
            w.writerow(
                {
                    "time": round(float(t_2d[k]), 6),
                    "INTERNAL ENERGY": round(float(ie_2d[k]), 6),
                    "KINETIC ENERGY": round(float(ke_2d[k]), 6),
                    "EXTERNAL WORK": round(float(ew_2d[k]), 6),
                }
            )
    phys_2drop = parse_opencourant_cfrp_results(csv_2d, vtk_paths, cfrp_prog3, m1)
    assert len(phys_2drop.field_arrays["delam_step_indices"]) == 2

    for label, ev_s, exp_gap in (
        ("default_8_2s", 8.2, None),
        ("mid_12_0s", 12.0, None),
        ("tight_402_gap5", 402 / 30.0, 5),
        ("tight_403_gap4", 403 / 30.0, 4),
        ("tight_406_gap3", 406 / 30.0, 3),
    ):
        sp_case = replace(
            cfrp_prog3,
            production=replace(cfrp_prog3.production, timeline=replace(cfrp_prog3.production.timeline, first_event_s=ev_s)),
        )
        pkg_case = schedule_render_trajectory(sp_case, phys_2drop, tmp_path / f"cfrp_{label}", plot_checkup=False)
        f1_c, f2_c = pkg_case.summary["delam_drop_frames"]
        rows_c = load_curve_csv_rows(pkg_case.csv_path)
        npz_c = np.load(pkg_case.npz_path, allow_pickle=False)
        assert f1_c == round(ev_s * 30)
        if exp_gap is not None:
            assert (f2_c - f1_c) == exp_gap
        assert f2_c < pkg_case.summary["tear_start_frame"]
        # Stage 1 & Stage 2: exact frame-locked transition from non-drop/stage-(k-1) to drop/stage-k with strict load drop
        assert rows_c[f1_c - 1]["curve_regime"] != "delam_drop"
        assert rows_c[f1_c]["curve_regime"] == "delam_drop"
        assert rows_c[f1_c]["load_kN"] < rows_c[f1_c - 1]["load_kN"]
        assert int(npz_c["frame_active_delam_stage"][f1_c - 1]) == 0
        assert int(npz_c["frame_active_delam_stage"][f1_c]) == 1

        # Verify stage-2 onset across ALL spacings (including 3/4/5-frame tight schedules):
        # prior peak frame is ALWAYS delam_reload (stage 1), trigger frame ALWAYS switches to delam_drop (stage 2)
        assert int(npz_c["frame_active_delam_stage"][f2_c - 1]) == 1
        assert int(npz_c["frame_active_delam_stage"][f2_c]) == 2
        assert rows_c[f2_c - 1]["curve_regime"] == "delam_reload"
        assert rows_c[f2_c]["curve_regime"] == "delam_drop"
        assert rows_c[f2_c]["load_kN"] < rows_c[f2_c - 1]["load_kN"]
        plan_c = build_cfrp_burst_plan(
            pkg_case.populated_spec,
            rows_c,
            delam_drop_frames=[f1_c, f2_c],
            tear_start_frame=int(npz_c["tear_start_frame"]),
            full_sep_frame=int(npz_c["full_sep_frame"]),
        )
        early_rel = sorted({sh.release_frame for sh in plan_c.shards if sh.release_frame < int(npz_c["tear_start_frame"])})
        assert early_rel == [f2_c]

    cfrp_tight = replace(
        cfrp_prog3,
        production=replace(cfrp_prog3.production, timeline=replace(cfrp_prog3.production.timeline, first_event_s=407 / 30.0)),
    )
    with pytest.raises(ValidationError, match="Cannot schedule 2 CFRP delamination"):
        schedule_render_trajectory(cfrp_tight, phys_2drop, tmp_path / "cfrp_2drop_tight", plot_checkup=False)

    # (5b) Out-of-range stiffness_drop_frac (<0.10 or >0.36) rejected upfront in validate_sample (no silent clipping)
    for bad_drop in (0.03, 0.08, 0.41):
        bad_st = replace(cfrp.experiment.failure_rule.delam_stages[0], stiffness_drop_frac=bad_drop)
        bad_cfrp = replace(
            cfrp,
            experiment=replace(
                cfrp.experiment,
                failure_rule=replace(
                    cfrp.experiment.failure_rule,
                    delam_stages=(bad_st, *cfrp.experiment.failure_rule.delam_stages[1:]),
                ),
            ),
        )
        with pytest.raises(ValidationError, match="stiffness_drop_frac"):
            validate_sample(bad_cfrp)

    spec_7s = replace(
        spec_11s,
        production=replace(spec_11s.production, timeline=replace(spec_11s.production.timeline, first_event_s=7.0)),
    )
    pkg_7s = schedule_render_trajectory(spec_7s, phys, tmp_path / "cfrp_7s", plot_checkup=False)
    assert pkg_7s.summary["delam_drop_frames"][0] == round(7.0 * 25)

    # (9) Unclamped slip parser enforces strict KE/IE ceiling directly on INTERNAL ENERGY (cannot be masked by huge EXTERNAL WORK)
    slip = load_composition("t1b_anom_unclamped_slip")
    _, _, s_meta = build_opencourant_rad_deck(slip)
    slip_csv = tmp_path / "slip_ok.csv"
    _write_synthetic_slip_th_csv(slip_csv, s_meta)
    slip_phys = parse_opencourant_slip_results(slip_csv, slip, s_meta)
    assert slip_phys.summary["energy_gate"]["ok"] is True

    # (9b) Verify unclamped_start_sec matches scheduled slip_onset_frame for both first_event_s=None and explicit value
    pts_slip = [round(i / 30.0, 6) for i in range(slip.total_frames)]
    for ev_val in (None, 4.0):
        slip_ev = replace(
            slip,
            production=replace(slip.production, timeline=replace(slip.production.timeline, first_event_s=ev_val)),
        )
        pkg_ev = schedule_render_trajectory(slip_ev, slip_phys, tmp_path / f"slip_ev_{ev_val}", plot_checkup=False)
        tl_ev = build_downstream_timeline_entry(
            pkg_ev.populated_spec,
            pts_slip,
            csv_rows=load_curve_csv_rows(pkg_ev.csv_path),
            slip_onset_frame=pkg_ev.summary.get("slip_onset_frame"),
        )
        assert tl_ev["unclamped_start_sec"] == pts_slip[int(pkg_ev.summary["slip_onset_frame"])]
        # Even without explicit slip_onset_frame kwarg, fallback matches scheduler
        tl_ev_fb = build_downstream_timeline_entry(pkg_ev.populated_spec, pts_slip)
        assert tl_ev_fb["unclamped_start_sec"] == pts_slip[int(pkg_ev.summary["slip_onset_frame"])]

    # Fixed IE=1.0 J, huge EXTERNAL WORK=500 J, KE=0.12 J (KE/IE=12% > 5%, even though KE/EW=0.024%) -> MUST FAIL!
    slip_bad_csv = tmp_path / "slip_bad_ke_ie.csv"
    with slip_csv.open("r", encoding="utf-8", newline="") as fin:
        reader = csv.DictReader(fin)
        fnames = list(reader.fieldnames or [])
        s_rows = list(reader)
    for r in s_rows:
        if float(r["time"]) >= float(s_meta["t_clamp"]) + 2.0:
            r["INTERNAL ENERGY"] = "1.0"
            r["EXTERNAL WORK"] = "500.0"
            r["FRICTIONAL CONTACT ENERGY"] = "499.0"
            r["KINETIC ENERGY"] = "0.12"
    with slip_bad_csv.open("w", encoding="utf-8", newline="") as fout:
        writer = csv.DictWriter(fout, fieldnames=fnames)
        writer.writeheader()
        writer.writerows(s_rows)
    with pytest.raises(QuasiStaticEnergyViolation, match="quasi-static violation"):
        parse_opencourant_slip_results(slip_bad_csv, slip, s_meta)


def test_intact_cfrp_bounds_loading_and_rejects_solved_fracture(tmp_path: Path) -> None:
    """Intact CFRP must reject delamination stages, cap deck pull below ply failure, and reject fractured solves."""
    base = load_composition("t1b_anom_cfrp_delam")
    # (1) Intact CFRP with leftover delam_stages must fail validation
    intact_with_delam = replace(
        base,
        experiment=replace(
            base.experiment,
            failure_rule=replace(
                base.experiment.failure_rule,
                outcome="未呈现破坏",
                site_class="不适用",
                progression_steps=None,
                free_shard_count=0,
            ),
        ),
        production=replace(
            base.production,
            timeline=replace(base.production.timeline, final_separation_s=None),
        ),
    )
    with pytest.raises(ValidationError, match="delamination"):
        validate_sample(intact_with_delam)

    # (2) Valid intact CFRP (delam_stages=()) caps deck u_max strictly below lowest ply failure threshold
    intact_ok = replace(
        intact_with_delam,
        experiment=replace(
            intact_with_delam.experiment,
            failure_rule=replace(intact_with_delam.experiment.failure_rule, delam_stages=()),
        ),
    )
    validate_sample(intact_ok)
    _, _, intact_meta = build_opencourant_rad_deck(intact_ok)
    min_ply_u = min(intact_meta["ply_fail_strains"]) * intact_ok.experiment.material_specimen.free_length_mm
    assert intact_meta["u_max"] < 0.85 * min_ply_u

    # (3) Feeding a fractured CFRP TH CSV / VTK into intact parser MUST raise ValueError (never silently suppress)
    _, _, frac_meta = build_opencourant_rad_deck(base)
    frac_csv, frac_vtks = _write_synthetic_cfrp_th_csv_and_vtk(tmp_path, frac_meta)
    with pytest.raises(ValueError, match="contradicting requested intact outcome"):
        parse_opencourant_cfrp_results(frac_csv, frac_vtks, intact_ok, frac_meta)

    # (4) Feeding a genuinely elastic intact TH CSV (no drop, no erosion) succeeds cleanly
    intact_csv = tmp_path / "intact_cfrp_th.csv"
    intact_vtk = tmp_path / "intact_cfrp.vtk"
    t_end = float(intact_meta["t_end"])
    t_ramp = float(intact_meta["t_ramp"])
    u_max = float(intact_meta["u_max"])
    ts = np.linspace(0.0, t_end, 121)
    u = np.where(
        ts <= t_ramp,
        0.5 * (u_max / (t_end - 0.5 * t_ramp)) * (ts**2) / t_ramp,
        0.5 * (u_max / (t_end - 0.5 * t_ramp)) * t_ramp + (u_max / (t_end - 0.5 * t_ramp)) * (ts - t_ramp),
    )
    k_eff = 20.0
    ew = 0.5 * k_eff * (u**2)
    with intact_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "INTERNAL ENERGY", "KINETIC ENERGY", "EXTERNAL WORK"])
        for tk, ewk in zip(ts, ew):
            w.writerow([f"{tk:.6f}", f"{ewk:.6f}", f"{0.005 * ewk:.6f}", f"{ewk:.6f}"])
    intact_vtk.write_text(
        "# vtk DataFile Version 2.0\nintact\nASCII\nCELL_DATA 4\n"
        "SCALARS PART_ID int 1\nLOOKUP_TABLE default\n1 2 3 4\n"
        "SCALARS EROSION_STATUS int 1\nLOOKUP_TABLE default\n1 1 1 1\n",
        encoding="utf-8",
    )
    phys_intact = parse_opencourant_cfrp_results(intact_csv, [intact_vtk], intact_ok, intact_meta)
    assert phys_intact.separation_idx is None
    assert phys_intact.summary["deleted_ply_bricks"] == 0


def test_cfrp_early_slivers_scheduled_per_delam_stage() -> None:
    """Early slivers must honor each delamination stage's quota and release on that stage's drop frame."""
    base = load_composition("t1b_anom_cfrp_delam")
    dummy_rows = [
        {"frame": i, "time_sec": i / 30.0, "crosshead_disp_mm": 0.01 * i, "load_kN": 10.0}
        for i in range(base.total_frames)
    ]

    # (1) Single-stage recipe with eject_early_slivers=2 must release 2 slivers at delam_drop_frames[0]
    one_stage_spec = replace(
        base,
        experiment=replace(
            base.experiment,
            failure_rule=replace(
                base.experiment.failure_rule,
                delam_stages=(
                    DelamStage(
                        trigger_progress=0.65,
                        stiffness_drop_frac=0.18,
                        wedge_angle_deg=4.5,
                        peeled_outer_tows=2,
                        eject_early_slivers=2,
                    ),
                ),
                free_shard_count=10,
            ),
        ),
    )
    plan_1 = build_cfrp_burst_plan(
        one_stage_spec,
        dummy_rows,
        delam_drop_frames=[246],
        tear_start_frame=406,
        full_sep_frame=408,
    )
    rel_1 = [s.release_frame for s in plan_1.shards]
    assert rel_1.count(246) == 2
    assert all(rf >= 406 for rf in rel_1[2:])

    # (2) Two-stage recipe with stage0=2, stage1=3 must release 2 at stage0 frame and 3 at stage1 frame
    two_stage_spec = replace(
        base,
        experiment=replace(
            base.experiment,
            failure_rule=replace(
                base.experiment.failure_rule,
                delam_stages=(
                    DelamStage(
                        trigger_progress=0.58,
                        stiffness_drop_frac=0.14,
                        wedge_angle_deg=4.0,
                        peeled_outer_tows=2,
                        eject_early_slivers=2,
                    ),
                    DelamStage(
                        trigger_progress=0.82,
                        stiffness_drop_frac=0.16,
                        wedge_angle_deg=6.0,
                        peeled_outer_tows=2,
                        eject_early_slivers=3,
                    ),
                ),
                free_shard_count=12,
            ),
        ),
    )
    plan_2 = build_cfrp_burst_plan(
        two_stage_spec,
        dummy_rows,
        delam_drop_frames=[246, 326],
        tear_start_frame=406,
        full_sep_frame=408,
    )
    rel_2 = [s.release_frame for s in plan_2.shards]
    assert rel_2[:2] == [246, 246]
    assert rel_2[2:5] == [326, 326, 326]
    assert all(rf >= 406 for rf in rel_2[5:])


def test_cfrp_short_collapse_preserves_exact_interpolated_loads_without_overshoot(tmp_path: Path) -> None:
    """Short CFRP collapse span (< 0.04mm) must stay within [u_pre_end, u_sep] and never fabricate loads."""
    spec = load_composition("t1b_anom_cfrp_delam")
    _, _, meta = build_opencourant_rad_deck(spec)
    t_end = float(meta["t_end"])
    t_ramp = float(meta["t_ramp"])
    u_max = float(meta["u_max"])
    n = 281
    t = np.linspace(0.0, t_end, n)
    v_c = u_max / (t_end - 0.5 * t_ramp)
    u = np.where(t <= t_ramp, 0.5 * v_c * t * t / t_ramp, v_c * (t - 0.5 * t_ramp))
    du = np.gradient(u)

    # Construct a realistic curve with 2 pre-peak delam drops and a narrow ~0.016 mm collapse (2 raw steps)
    f = np.zeros(n, dtype=np.float64)
    ie = np.zeros(n, dtype=np.float64)
    ke = np.zeros(n, dtype=np.float64)
    for k in range(n):
        if k < 105:
            f[k] = 25.0 * (k / 104.0)
        elif k < 108:
            f[k] = 25.0 - 2.0 * ((k - 104) / 3.0)  # gradual 3-step delam drop 1 (monotonic at 120 kN/mm, snaps back at 20 kN/mm)
        elif k < 126:
            f[k] = 23.0 + 4.0 * ((k - 107) / 18.0)
        elif k < 129:
            f[k] = 27.0 - 1.5 * ((k - 125) / 3.0)  # gradual 3-step delam drop 2
        elif k <= 145:
            f[k] = 25.5 + 2.5 * ((k - 128) / 17.0)
        elif k <= 149:
            f[k] = 28.0 - 3.0 * (k - 145)  # k=149 -> 16.0 kN
        elif k == 150:
            f[k] = 2.15  # rapid real collapse midpoint (~0.008 mm after k=149)
        elif k == 151:
            f[k] = 0.50  # sustained separation (<= 0.70 kN, span ~0.016 mm < 0.04 mm)
        else:
            f[k] = 0.0
        ie[k] = max(0.01, 0.5 * f[k] * max(u[k], 0.05)) if k <= 149 else 14.0
        ke[k] = 0.002 * ie[k] if k <= 149 else 3.0

    ext_w = np.cumsum(f * du)
    csv_path = tmp_path / "short_collapse_T01.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=["time", "INTERNAL ENERGY", "KINETIC ENERGY", "EXTERNAL WORK"])
        w.writeheader()
        for k in range(n):
            w.writerow(
                {
                    "time": f"{float(t[k]):.12f}",
                    "INTERNAL ENERGY": f"{float(ie[k]):.12f}",
                    "KINETIC ENERGY": f"{float(ke[k]):.12f}",
                    "EXTERNAL WORK": f"{float(ext_w[k]):.12f}",
                }
            )
    vtk_path = tmp_path / "shortA040.vtk"
    vtk_path.write_text(
        "# vtk DataFile Version 2.0\nshort\nASCII\nCELL_DATA 6\n"
        "SCALARS PART_ID int 1\nLOOKUP_TABLE default\n1 2 3 4 5 5\n"
        "SCALARS EROSION_STATUS int 1\nLOOKUP_TABLE default\n0 0 1 1 0 1\n",
        encoding="utf-8",
    )

    # Also check snap-back rejection & stiff-machine 3-step exact equilibrium on narrow ~0.016 mm collapse
    spec_snap_bad = replace(
        spec,
        experiment=replace(spec.experiment, failure_rule=replace(spec.experiment.failure_rule, progression_steps=3)),
    )
    with pytest.raises(ValueError, match="Snap-back instability"):
        parse_opencourant_cfrp_results(csv_path, [vtk_path], spec_snap_bad, meta)

    # Default 1-step snap-through on 120 kN/mm passes cleanly with zero loaded states past u_sep
    phys_1step = parse_opencourant_cfrp_results(csv_path, [vtk_path], spec, meta)
    load_raw = np.maximum(0.0, np.where(du > 1e-8, np.gradient(ext_w) / np.maximum(du, 1e-8), 0.0))
    load_raw[:2] = 0.0
    pk = float(np.max(load_raw))
    pk_i = int(np.argmax(load_raw))
    sep_th = max(0.35, 0.025 * pk)
    sep_i = next(k for k in range(pk_i + 1, len(load_raw)) if load_raw[k] <= sep_th and float(np.max(load_raw[k:])) <= sep_th)
    u_sep = float(u[sep_i])
    jaw_1 = phys_1step.field_arrays["step_jaw_disp_mm"]
    k_m_def = spec.experiment.apparatus_clamp.machine_stiffness_kN_per_mm
    # Verify every loaded step lies directly on an UNFILTERED adjacent raw OpenCourant segment (no gap bridging)
    for k_chk in range(phys_1step.num_steps):
        if phys_1step.loads_kN[k_chk] > 1e-5:
            assert float(jaw_1[k_chk]) < u_sep
            assert abs(float(phys_1step.loads_kN[k_chk]) - float(np.interp(float(jaw_1[k_chk]), u, load_raw))) < 1e-3
        assert abs((float(phys_1step.disps_mm[k_chk]) - float(jaw_1[k_chk])) - float(phys_1step.loads_kN[k_chk]) / k_m_def) < 1e-6

    # Soft load frame (k_m=20 kN/mm) causes pre-peak delamination snap-back -> must fail loudly (no gap interpolation)
    spec_soft_pre_snap = replace(
        spec,
        experiment=replace(
            spec.experiment,
            apparatus_clamp=replace(spec.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=20.0),
        ),
    )
    with pytest.raises(ValueError, match="Pre-rupture snap-back instability"):
        parse_opencourant_cfrp_results(csv_path, [vtk_path], spec_soft_pre_snap, meta)

    # Stiff load frame (k_m=2500 kN/mm) sustains monotonic 3-step collapse with exact (u_jaw, F) pairing
    spec_stiff3 = replace(
        spec,
        experiment=replace(
            spec.experiment,
            apparatus_clamp=replace(spec.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=2500.0),
            failure_rule=replace(spec.experiment.failure_rule, progression_steps=3),
        ),
    )
    phys = parse_opencourant_cfrp_results(csv_path, [vtk_path], spec_stiff3, meta)
    pre_end = sep_i - 1
    while pre_end > pk_i and load_raw[pre_end] < 0.15 * pk:
        pre_end -= 1
    u_span = float(u[sep_i] - u[pre_end])
    assert u_span < 0.04  # genuinely shorter than old hard-coded 0.04 mm floor

    tear_idx = int(phys.summary["tear_start_step_idx"])
    sep_idx = int(phys.separation_idx)
    prog = sep_idx - tear_idx + 1
    assert prog == 3
    step_jaw = phys.field_arrays["step_jaw_disp_mm"]
    for k_chk in range(tear_idx - 1, sep_idx + 1):
        assert abs((float(phys.disps_mm[k_chk]) - float(step_jaw[k_chk])) - float(phys.loads_kN[k_chk]) / 2500.0) < 1e-6
    for df in range(prog - 1):
        u_probe = float(u[pre_end]) + ((df + 1) / prog) * u_span
        assert u_probe < u_sep
        assert abs(float(step_jaw[tear_idx + df]) - u_probe) < 1e-6
        expected_f = float(np.interp(u_probe, u, load_raw))
        assert abs(float(phys.loads_kN[tear_idx + df]) - expected_f) < 1e-6


def test_downstream_authoritative_mode_aligns_explosive_and_debond_to_undetermined() -> None:
    """Explosive fracture and interfacial debonding must export authoritative_mode='无法判断' (aligned with video_0040)."""
    from pipeline.verify.audit import build_downstream_timeline_entry

    cfrp = load_composition("t1b_anom_cfrp_delam")
    pts = [i / 30.0 for i in range(600)]
    f_post = round(cfrp.production.timeline.final_separation_s * cfrp.production.timeline.fps)

    explosive_spec = replace(
        cfrp,
        experiment=replace(cfrp.experiment, failure_rule=replace(cfrp.experiment.failure_rule, mechanism="爆炸性断裂")),
    )
    entry_exp = build_downstream_timeline_entry(explosive_spec, pts)
    assert entry_exp["authoritative_mode"] == "无法判断"
    assert entry_exp["has_explosive_fracture"] is True
    assert entry_exp["explosive_start_sec"] == pts[f_post]

    debond_spec = replace(
        cfrp,
        experiment=replace(cfrp.experiment, failure_rule=replace(cfrp.experiment.failure_rule, mechanism="界面脱粘")),
    )
    entry_debond = build_downstream_timeline_entry(debond_spec, pts)
    assert entry_debond["authoritative_mode"] == "无法判断"
    assert entry_debond["has_explosive_fracture"] is False

    brittle_spec = replace(
        cfrp,
        experiment=replace(cfrp.experiment, failure_rule=replace(cfrp.experiment.failure_rule, mechanism="脆性断裂")),
    )
    entry_brittle = build_downstream_timeline_entry(brittle_spec, pts)
    assert entry_brittle["authoritative_mode"] == "脆性断裂"


def test_slip_onset_precedes_load_peak_and_aligns_with_unclamped_pts(tmp_path: Path) -> None:
    """Sustained relative slip starting before load peak must anchor first_event_idx and unclamped_start_sec."""
    slip = load_composition("t1b_anom_unclamped_slip")
    _, _, s_meta = build_opencourant_rad_deck(slip)
    slip_csv = tmp_path / "slip_early_onset.csv"
    _write_synthetic_slip_th_csv(slip_csv, s_meta)
    phys = parse_opencourant_slip_results(slip_csv, slip, s_meta)

    onset_idx = int(phys.first_event_idx)
    peak_idx = int(phys.summary["peak_step_idx"])
    step_slip = phys.field_arrays["step_slip_mm"]
    assert onset_idx < peak_idx
    assert step_slip[onset_idx] >= 0.05
    assert np.all(step_slip[:onset_idx] < 0.05)

    for ev_s in (2.6, 4.0):
        spec_ev = replace(
            slip,
            production=replace(slip.production, timeline=replace(slip.production.timeline, first_event_s=ev_s)),
        )
        pkg = schedule_render_trajectory(spec_ev, phys, tmp_path / f"slip_sched_{ev_s}", plot_checkup=False)
        npz = np.load(pkg.npz_path, allow_pickle=False)
        f_slip = int(pkg.summary["slip_onset_frame"])
        assert f_slip == round(ev_s * 30)
        # All frames strictly before unclamped_start_sec must stay below slip onset threshold
        assert float(np.max(npz["frame_slip_mm"][:f_slip])) < 0.05 + 1e-6
        assert float(npz["frame_slip_mm"][f_slip]) >= 0.05 - 1e-6
        pts = [round(i / 30.0, 6) for i in range(spec_ev.total_frames)]
        tl = build_downstream_timeline_entry(pkg.populated_spec, pts, slip_onset_frame=f_slip)
        assert tl["unclamped_start_sec"] == pts[f_slip]


def test_fracture_site_class_validation_export_guard_and_studio_markers() -> None:
    """site_class must match geometry before solving and after solving; markers option must map cleanly."""
    metal = load_composition("t1a_metal_ductile_fea")
    # (1) Changing only site_class to '夹口根部' must fail validation (cannot produce misleading label)
    bad_grip_root = replace(
        metal,
        experiment=replace(
            metal.experiment,
            failure_rule=replace(metal.experiment.failure_rule, site_class="夹口根部"),
        ),
    )
    with pytest.raises(ValidationError, match="site_class"):
        validate_sample(bad_grip_root)

    # (2) Changing site_class to '标距外非根部' while keeping z=0mm inside [-25,25] must fail
    bad_mismatch = replace(
        metal,
        experiment=replace(
            metal.experiment,
            failure_rule=replace(metal.experiment.failure_rule, site_class="标距外非根部"),
        ),
    )
    with pytest.raises(ValidationError, match="contradicts site_coord_mm"):
        validate_sample(bad_mismatch)

    # (3) Valid off-gauge fracture ('标距外非根部' at z=32mm, gauge=[-25,25], free=±55mm) passes validation & export
    valid_off_gauge = replace(
        metal,
        experiment=replace(
            metal.experiment,
            material_specimen=replace(metal.experiment.material_specimen, imperfection_center_z_mm=32.0),
            failure_rule=replace(metal.experiment.failure_rule, site_class="标距外非根部", site_coord_mm=32.0),
        ),
    )
    validate_sample(valid_off_gauge)
    pts = [round(i / 30.0, 6) for i in range(valid_off_gauge.total_frames)]
    dummy_metal_rows = [
        {"frame_idx": i, "load_kN": 10.0, "local_neck_ratio": 1.0 if i < 330 else 0.80}
        for i in range(valid_off_gauge.total_frames)
    ]
    pop_ok = valid_off_gauge.with_measured_deformation(
        MeasuredDeformation(
            gauge_stretch_ratio=0.1,
            strain_distribution="局部集中",
            min_neck_area_ratio=0.45,
            neck_zone_width_mm=12.0,
            neck_center_z_mm=31.8,
        )
    )
    tl_ok = build_downstream_timeline_entry(pop_ok, pts, csv_rows=dummy_metal_rows)
    assert tl_ok["authoritative_site"] == "标距外非根部"

    # (4) If solved neck_center_z_mm lands inside gauge [-25,25] while configured '标距外非根部', export MUST raise
    pop_bad = valid_off_gauge.with_measured_deformation(
        MeasuredDeformation(
            gauge_stretch_ratio=0.1,
            strain_distribution="局部集中",
            min_neck_area_ratio=0.45,
            neck_zone_width_mm=12.0,
            neck_center_z_mm=0.0,
        )
    )
    with pytest.raises(ValueError, match="contradicting configured site_class"):
        build_downstream_timeline_entry(pop_bad, pts, csv_rows=dummy_metal_rows)

    # (5) Studio markers mapping + validation of unimplemented options
    assert resolve_studio_marker_flags("无") == {"gauge_marks": False, "scuff_band": False}
    assert resolve_studio_marker_flags("标准双标距细线") == {"gauge_marks": True, "scuff_band": False}
    assert resolve_studio_marker_flags("双标距线+哑光夹口咬痕带") == {"gauge_marks": True, "scuff_band": True}
    bad_markers = replace(
        metal,
        production=replace(metal.production, studio=replace(metal.production.studio, markers="散斑纹理")),
    )
    with pytest.raises(ValidationError, match="markers"):
        validate_sample(bad_markers)

    # Non-slip metal specimen permits markers='无'; A11 unclamped slip requires jaw scuff-band reference
    validate_sample(
        replace(
            metal,
            production=replace(metal.production, studio=replace(metal.production.studio, markers="无")),
        )
    )
    slip = load_composition("t1b_anom_unclamped_slip")
    validate_sample(slip)
    for forbidden_slip_marker in ("无", "标准双标距细线"):
        bad_slip_markers = replace(
            slip,
            production=replace(slip.production, studio=replace(slip.production.studio, markers=forbidden_slip_marker)),
        )
        with pytest.raises(ValidationError, match="scuff-band reference"):
            validate_sample(bad_slip_markers)


def test_merge_render_spec_rejects_stale_experiment_sha256(tmp_path: Path) -> None:
    """Reuse path (`render`/`sync-video`) must reject RenderTrajectory whose summary experiment_sha256 is stale."""
    slip = load_composition("t1b_anom_unclamped_slip")
    _, _, s_meta = build_opencourant_rad_deck(slip)
    slip_csv = tmp_path / "slip_reuse.csv"
    _write_synthetic_slip_th_csv(slip_csv, s_meta)
    phys = parse_opencourant_slip_results(slip_csv, slip, s_meta)
    pkg = schedule_render_trajectory(slip, phys, tmp_path / "out", plot_checkup=False)

    # Matching experiment_sha256 succeeds
    eff = merge_render_spec(slip, pkg)
    assert eff.sample_id == slip.sample_id

    # Stale / mismatched experiment_sha256 (e.g., from pre-normalization package) MUST fail
    stale_pkg = replace(pkg, summary={**pkg.summary, "experiment_sha256": "0" * 64})
    with pytest.raises(ValidationError, match="experiment_sha256"):
        merge_render_spec(slip, stale_pkg)
    missing_pkg = replace(pkg, summary={k: v for k, v in pkg.summary.items() if k != "experiment_sha256"})
    with pytest.raises(ValidationError, match="experiment_sha256"):
        merge_render_spec(slip, missing_pkg)


def test_unreleased_bullet_shards_excluded_from_active_collision_world() -> None:
    """Staged Bullet shards must stay off collision layer 0 and parked until release while preserving priming."""
    early = plan_shard_release_schedule(shard_id=0, release_frame=246)
    burst = plan_shard_release_schedule(shard_id=5, release_frame=411)
    earliest = plan_shard_release_schedule(shard_id=1, release_frame=2)

    # Unreleased layer (1) must be strictly disjoint from active collision layer (0)
    assert early["unreleased_collision_layer"] != early["active_collision_layer"]
    assert burst["f_rel_1b"] == 411
    assert burst["prime_start_1b"] == 410
    assert burst["dynamic_start_1b"] == 412
    # Parked outside simulation volume before velocity priming so early slivers never hit future shards
    assert burst["park_end_1b"] == 409
    assert burst["park_loc_bu"][0] >= 50.0 and burst["park_loc_bu"] != early["park_loc_bu"]
    # Minimum release frame (2) skips parking cleanly while still keeping layer 1 through priming
    assert earliest["f_rel_1b"] == 2
    assert earliest["prime_start_1b"] == 1
    assert earliest["dynamic_start_1b"] == 3
    assert earliest["park_end_1b"] is None


def test_rigid_slide_upper_jaw_removes_machine_compliance(tmp_path: Path) -> None:
    """
    Rendered slip kinematics with non-zero bar-lip follow & finite frame stiffness must reject
    snap-back on ultra-soft frames (k_m=2.0 kN/mm) and preserve exact raw Jaw_Lip on valid frames:
      (1) ch - jaw == load / k_m (exact machine compliance);
      (2) visible jaw-vs-coupon-lip slip == frame_slip_mm (exact solved nodal slip);
      (3) gauge span elongation == exported gauge_elong_mm (exact Hooke's law).
    """
    from pipeline.spec.geometry import evaluate_slip_bar_coords

    base_slip = load_composition("t1b_anom_unclamped_slip")
    # Ultra-soft 2.0 kN/mm frame causes sawtooth snap-back -> must fail loudly rather than clamping jaw kinematics
    soft_snap_slip = replace(
        base_slip,
        experiment=replace(
            base_slip.experiment,
            apparatus_clamp=replace(base_slip.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=2.0),
        ),
    )
    validate_sample(soft_snap_slip)
    _, _, s_meta = build_opencourant_rad_deck(soft_snap_slip)
    slip_csv = tmp_path / "soft_slip.csv"
    # Non-zero bar-lip follow (0.70*u up to 0.40 mm) tests local grip motion + finite machine compliance together!
    _write_synthetic_slip_th_csv(slip_csv, s_meta, bar_follow_frac_initial=0.70, bar_stick_cap_mm=0.40)
    with pytest.raises(ValueError, match="Slip snap-back instability"):
        parse_opencourant_slip_results(slip_csv, soft_snap_slip, s_meta)

    # Realistic finite frame stiffness (k_m=30.0 kN/mm) keeps raw ch monotonic and preserves exact raw Jaw_Lip
    km_finite = 30.0
    soft_slip = replace(
        base_slip,
        experiment=replace(
            base_slip.experiment,
            apparatus_clamp=replace(base_slip.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=km_finite),
        ),
    )
    phys = parse_opencourant_slip_results(slip_csv, soft_slip, s_meta)
    with slip_csv.open("r", encoding="utf-8", newline="") as fp:
        raw_rows = list(csv.DictReader(fp))
    jaw_col = next(c for c in raw_rows[0] if "Jaw_Lip" in c)
    t_arr = np.array([float(r["time"]) for r in raw_rows], dtype=np.float64)
    pull_mask = t_arr >= float(s_meta["t_clamp"]) - 1e-9
    raw_jaw = np.array([float(r[jaw_col]) for r in raw_rows], dtype=np.float64)[pull_mask]
    raw_u_jaw = np.maximum(0.0, raw_jaw - raw_jaw[0])
    assert np.allclose(phys.field_arrays["step_jaw_disp_mm"], raw_u_jaw, atol=1e-9)

    pkg = schedule_render_trajectory(soft_slip, phys, tmp_path / "soft_out", plot_checkup=False)
    assert verify_trajectory_physics(pkg)["physics_ok"] is True

    npz = np.load(pkg.npz_path, allow_pickle=False)
    rows = load_curve_csv_rows(pkg.csv_path)
    ms = soft_slip.experiment.material_specimen
    half_l = 0.5 * ms.free_length_mm
    g0, g1 = ms.gauge_span_mm

    frame_ch = npz["frame_crosshead_mm"]
    frame_jaw = npz["frame_jaw_disp_mm"]
    frame_bar_lip = npz["frame_bar_lip_mm"]
    frame_slip = npz["frame_slip_mm"]
    frame_eps = npz["frame_eps_uni"]

    peak_f = int(np.argmax([r["load_kN"] for r in rows]))
    assert rows[peak_f]["load_kN"] / km_finite >= 0.10

    probe_s = np.array([g0, g1, half_l], dtype=np.float64)
    for i, r in enumerate(rows):
        # (1) Exact machine compliance across ALL 600 frames
        assert abs((float(frame_ch[i]) - float(frame_jaw[i])) - float(r["load_kN"]) / km_finite) < 1e-4
        # (2) Exact visible jaw-lip vs coupon-lip slip AND (3) exact gauge elongation
        z_p, _ = evaluate_slip_bar_coords(
            float(frame_eps[i]), float(frame_bar_lip[i]), probe_s, ms.free_length_mm, ms.gauge_span_mm, ms.poisson_ratio
        )
        visible_slip = (half_l + float(frame_jaw[i])) - float(z_p[2])
        gauge_elong = (float(z_p[1]) - float(z_p[0])) - (g1 - g0)
        assert abs(visible_slip - float(frame_slip[i])) < 1e-6
        assert abs(gauge_elong - float(r["gauge_elong_mm"])) < 1e-5


def test_cfrp_d4_invariance_compliance_and_whole_zone_site_checks(tmp_path: Path) -> None:
    """
    Regression suite for:
    (1) A07 D4 min_neck_area_ratio invariant to progression_steps (excludes post-fracture residual ligament);
    (2) A07 exact per-frame machine compliance ch - jaw == F / k_m across collapse & low k_m;
    (3) A07 whole-fracture-zone site_class validation & tick-mark half assignment.
    """
    base = load_composition("t1b_anom_cfrp_delam")
    _, _, meta = build_opencourant_rad_deck(base)
    csv_p, vtks = _write_synthetic_cfrp_th_csv_and_vtk(tmp_path, meta)

    # (1) D4 must stay identical for progression_steps=3 vs progression_steps=1 at the same machine stiffness
    spec_p1_stiff = replace(
        base,
        experiment=replace(
            base.experiment,
            apparatus_clamp=replace(base.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=2500.0),
            failure_rule=replace(base.experiment.failure_rule, progression_steps=1),
        ),
    )
    spec_p3_stiff = replace(
        spec_p1_stiff,
        experiment=replace(
            spec_p1_stiff.experiment,
            failure_rule=replace(spec_p1_stiff.experiment.failure_rule, progression_steps=3),
        ),
    )
    phys_p3 = parse_opencourant_cfrp_results(csv_p, vtks, spec_p3_stiff, meta)
    phys_p1 = parse_opencourant_cfrp_results(csv_p, vtks, spec_p1_stiff, meta)
    assert phys_p3.measured_deformation.min_neck_area_ratio == phys_p1.measured_deformation.min_neck_area_ratio
    assert phys_p3.measured_deformation.min_neck_area_ratio > 0.98

    # (2) Machine compliance ch - jaw == F / k_m holds across all frames for valid stiff frames;
    #     ultra-soft frame (2 kN/mm) causing pre-peak delamination snap-back must fail loudly.
    for km in (120.0, 250.0):
        spec_km = replace(
            base,
            experiment=replace(
                base.experiment,
                apparatus_clamp=replace(base.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=km),
            ),
        )
        phys_km = parse_opencourant_cfrp_results(csv_p, vtks, spec_km, meta)
        pkg_km = schedule_render_trajectory(spec_km, phys_km, tmp_path / f"cfrp_km_{int(km)}", plot_checkup=False)
        assert verify_trajectory_physics(pkg_km)["physics_ok"] is True
        npz_km = np.load(pkg_km.npz_path, allow_pickle=False)
        rows_km = load_curve_csv_rows(pkg_km.csv_path)
        jaw_km = npz_km["frame_jaw_disp_mm"]
        for i_f, r in enumerate(rows_km):
            assert abs((r["crosshead_disp_mm"] - float(jaw_km[i_f])) - r["load_kN"] / km) < 1e-4

    spec_km_soft = replace(
        base,
        experiment=replace(
            base.experiment,
            apparatus_clamp=replace(base.experiment.apparatus_clamp, machine_stiffness_kN_per_mm=2.0),
        ),
    )
    with pytest.raises(ValueError, match="Pre-rupture snap-back instability"):
        parse_opencourant_cfrp_results(csv_p, vtks, spec_km_soft, meta)

    # (3) Whole-fracture-zone site_class rejects center=20mm when staggered tows cross gauge boundary ±25mm
    crossing = replace(
        base,
        experiment=replace(
            base.experiment,
            failure_rule=replace(base.experiment.failure_rule, site_coord_mm=20.0, site_class="标距内"),
        ),
    )
    with pytest.raises(ValidationError, match="crossing out of configured site_class"):
        validate_sample(crossing)

    # Valid off-gauge fracture (center=+36mm, all tows in (25, 46)) passes validation
    off_pos = replace(
        base,
        experiment=replace(
            base.experiment,
            failure_rule=replace(base.experiment.failure_rule, site_coord_mm=36.0, site_class="标距外非根部"),
        ),
    )
    validate_sample(off_pos)

    # (4) Tick-mark half assignment for positive off-gauge, negative off-gauge, and in-gauge breaks
    g0, g1 = base.experiment.material_specimen.gauge_span_mm
    assert (assign_cfrp_tick_side(g0, 36.0), assign_cfrp_tick_side(g1, 36.0)) == ("lower", "lower")
    assert (assign_cfrp_tick_side(g0, -36.0), assign_cfrp_tick_side(g1, -36.0)) == ("upper", "upper")
    assert (assign_cfrp_tick_side(g0, 0.0), assign_cfrp_tick_side(g1, 0.0)) == ("lower", "upper")


def test_slip_nodal_th_drives_onset_and_overrides_and_nonblocking_guards(tmp_path: Path) -> None:
    """
    Regression suite for:
    (1) A11 slip onset & remaining contact follow solved /TH/NODE/3 Bar_Lip/Jaw_Lip nodal DZ;
    (2) load_composition applies top-level sample_id/seed overrides & rejects unknown keys;
    (3) NON-BLOCKING guards: max_ke_ie_ratio <= 0.05, post_observe_s consistency, identity merge guard, inactive friction dedup.
    """
    slip = load_composition("t1b_anom_unclamped_slip")
    starter, _, s_meta = build_opencourant_rad_deck(slip)
    assert "/TH/NODE/3" in starter and "Bar_Lip" in starter and "Jaw_Lip" in starter

    # High initial bar-lip follow (0.85 * u up to 0.50 mm) delays true nodal slip relative to raw jaw pull
    csv_fast = tmp_path / "slip_fast.csv"
    csv_slow = tmp_path / "slip_slow.csv"
    _write_synthetic_slip_th_csv(csv_fast, s_meta, bar_follow_frac_initial=0.10, bar_stick_cap_mm=0.05)
    _write_synthetic_slip_th_csv(csv_slow, s_meta, bar_follow_frac_initial=0.85, bar_stick_cap_mm=0.50)
    phys_fast = parse_opencourant_slip_results(csv_fast, slip, s_meta)
    phys_slow = parse_opencourant_slip_results(csv_slow, slip, s_meta)
    assert int(phys_slow.first_event_idx) > int(phys_fast.first_event_idx)
    assert phys_slow.field_arrays["step_rem_contact_mm"][int(phys_fast.first_event_idx)] > phys_fast.field_arrays["step_rem_contact_mm"][int(phys_fast.first_event_idx)]

    # Top-level overrides in load_composition derive a new sample without clobbering original sample_id
    derived = load_composition(
        "t1b_anom_cfrp_delam",
        overrides={"sample_id": "t1b_derived_cfrp_01", "seed": 900000099},
    )
    assert derived.sample_id == "t1b_derived_cfrp_01"
    assert derived.seed == 900000099
    with pytest.raises(ValidationError, match="Unsupported top-level override"):
        load_composition("t1b_anom_cfrp_delam", overrides={"nonexistent_key": 123})

    # Tightened max_ke_ie_ratio <= 0.05 & G5 post_observe_s guard
    metal = load_composition("t1a_metal_ductile_fea")
    with pytest.raises(ValidationError, match="max_ke_ie_ratio"):
        validate_sample(
            replace(metal, production=replace(metal.production, solver=replace(metal.production.solver, max_ke_ie_ratio=0.08)))
        )
    with pytest.raises(ValidationError, match="post_observe_s"):
        validate_sample(
            replace(metal, production=replace(metal.production, timeline=replace(metal.production.timeline, duration_s=25.0)))
        )
    with pytest.raises(ValidationError, match="non-null post_observe_s"):
        validate_sample(
            replace(metal, production=replace(metal.production, timeline=replace(metal.production.timeline, post_observe_s=None)))
        )
    # Intact specimen still permits post_observe_s=None
    validate_sample(
        replace(slip, production=replace(slip.production, timeline=replace(slip.production.timeline, post_observe_s=None)))
    )

    # Inactive unclamped friction parameter change on clamped metal must still deduplicate as same physics
    metal_fric = replace(
        metal,
        sample_id="vtrain_metal_fake_fric",
        track="2",
        seed=200001055,
        experiment=replace(
            metal.experiment,
            apparatus_clamp=replace(metal.experiment.apparatus_clamp, kinetic_friction_ratio=0.42),
        ),
        production=replace(
            metal.production,
            studio=randomize_studio_for_sample(metal.production.studio, seed=200001055, pool="train"),
        ),
    )
    assert experiment_physics_fingerprint(metal.experiment) == experiment_physics_fingerprint(metal_fric.experiment)
    with pytest.raises(ValidationError, match="Duplicate physical experiment"):
        validate_batch_diversity([metal, metal_fric])

    # merge_render_spec must reject variant / archetype mismatch
    pkg_slip = schedule_render_trajectory(slip, phys_fast, tmp_path / "slip_id_guard", plot_checkup=False)
    with pytest.raises(ValidationError, match="Sample identity"):
        merge_render_spec(replace(slip, variant="neg"), pkg_slip)


@pytest.mark.parametrize("mode", ["gradual", "sudden"])
def test_a11_loss_recoil_then_geometric_exit(tmp_path: Path, mode: str) -> None:
    spec = load_composition(f"t1b_a11_{mode}")
    starter, engine, meta = build_opencourant_rad_deck(spec)
    assert f"{meta['release_end_ms']:20.8f}{0.:20.8f}" in starter
    assert "/TFILE/4\n            0.050000" in engine
    assert meta["release_jaw_mm"] == pytest.approx(11.6 if mode == "gradual" else 0.576)
    assert spec.production.timeline.displacement_profile == "分阶段变化"
    assert spec.experiment.failure_rule.machine_stop_rule == "短续行自动停机"
    natural = load_composition("t1b_anom_unclamped_slip")
    assert natural.experiment.apparatus_clamp.slip_mode == "natural"
    assert natural.production.timeline.displacement_profile == "近似匀速"
    assert natural.experiment.failure_rule.machine_stop_rule == "全程不停"
    for patch, reason in [
        ({"timeline": {"displacement_profile": "近似匀速"}}, "displacement_profile"),
        ({"failure_rule": {"machine_stop_rule": "全程不停"}}, "machine_stop_rule"),
        ({"failure_rule": {"coasting_disp_mm": 0.0}}, "coasting"),
        ({"timeline": {"coasting_duration_s": 0.0}}, "coasting"),
    ]:
        with pytest.raises(ValidationError, match=reason):
            load_composition(spec.sample_id, overrides=patch)

    path = tmp_path / "release.csv"
    # Start with the natural pullout fixture. Its late unloading must be rejected.
    _write_synthetic_slip_th_csv(path, meta)
    with pytest.raises(ValueError, match="sustained unloading"):
        parse_opencourant_slip_results(path, spec, meta)
    with path.open() as f:
        header, *rows = csv.reader(f)
    t = np.array([float(row[0]) for row in rows])
    loss = np.searchsorted(t, meta["release_end_ms"])
    impulse = 0.0
    for i, row in enumerate(rows):
        if meta["t_clamp"] < t[i] and i < loss:
            impulse -= min(1.0, (t[i] - meta["t_clamp"]) / 4) * 0.2
        row[29] = str(impulse)
        row[30] = str(min(0.08, float(row[32]) / 5) * 0.75 ** max(0, i - loss))
    with path.open("w", newline="") as f:
        csv.writer(f).writerows([header, *rows])
    phys = parse_opencourant_slip_results(path, spec, meta)
    assert phys.summary["unload_step_idx"] < phys.summary["pullout_step_idx"]
    pkg = schedule_render_trajectory(spec, phys, tmp_path, plot_checkup=False)
    assert verify_trajectory_physics(pkg)["physics_ok"]
    summary = pkg.summary
    start, zero, clear = (summary[k] for k in ("slip_onset_frame", "unload_frame", "pullout_frame"))
    if mode == "sudden":
        assert 2 <= zero - start <= 4  # Loss of grip remains abrupt.
        assert clear - zero > spec.production.timeline.fps
    else:
        assert clear - zero == 3 and clear - start > 100
    curve = load_curve_csv_rows(pkg.csv_path)
    end = summary["travel_end_frame"]
    ch = np.array([r["crosshead_disp_mm"] for r in curve])
    assert end - clear == round(spec.production.timeline.coasting_duration_s * spec.production.timeline.fps)
    assert np.all(np.diff(ch[clear:end + 1]) > 0)
    assert ch[end] - ch[clear] == pytest.approx(spec.experiment.failure_rule.coasting_disp_mm)
    assert end < len(ch) - 1 and np.all(ch[end:] == ch[end])
    assert curve[zero - 1]["load_kN"] > 0
    assert all(r["load_kN"] == 0 for r in curve[zero:])
    timeline = build_downstream_timeline_entry(pkg.populated_spec, [r["time_sec"] for r in curve])
    assert timeline["unclamped_start_sec"] == curve[start]["time_sec"]
    assert timeline["source_state"] == "未断裂" and timeline["fracture_frame_post"] is None
    data = dict(np.load(pkg.npz_path))
    assert data["frame_tip_mm"][zero] > data["frame_tip_mm"][zero+1] > data["frame_tip_mm"][clear]
    assert data["frame_rem_contact_mm"][zero] == 0 and not data["frame_is_pulled_out"][zero]
    if mode == "sudden":
        assert summary["max_crosshead_disp_mm"] == phys.summary["max_crosshead_disp_mm"]
        assert summary["rendered_max_crosshead_disp_mm"] == max(ch) < summary["max_crosshead_disp_mm"]
        jaw = data["frame_jaw_disp_mm"]
        assert np.abs(np.diff(jaw)).max() <= 0.4
        assert jaw[zero + 3] - jaw[zero] < 1.0
        assert np.all(np.diff(jaw[clear:end + 1], n=2) < 0)
        assert np.ptp(np.diff(jaw[zero + 1:clear + 1])) < 1e-6
        fast = replace(spec.production.timeline, coasting_duration_s=0.25)
        with pytest.raises(ValidationError, match="jaw speed"):
            schedule_render_trajectory(replace(spec, production=replace(spec.production, timeline=fast)),
                                       phys, tmp_path / "too_fast", plot_checkup=False)
        # Regression: moving most of the embed in two frames must fail even
        # if the slip and crosshead channels have been changed in lockstep.
        for key in ("frame_jaw_disp_mm", "frame_crosshead_mm", "frame_slip_mm"):
            data[key][zero + 2] += 7.5
        np.savez(pkg.npz_path, **data)
        with pytest.raises(AssertionError, match="jaw speed"):
            verify_trajectory_physics(pkg)
        for key in ("frame_jaw_disp_mm", "frame_crosshead_mm", "frame_slip_mm"):
            data[key][zero + 2] -= 7.5
    data["frame_tip_mm"][clear] += 5.0
    np.savez(pkg.npz_path, **data)
    with pytest.raises(AssertionError, match="recoil|Tip geometry"):
        verify_trajectory_physics(pkg)

    too_late = replace(spec.production.timeline, first_event_s=spec.production.timeline.duration_s - 0.3)
    with pytest.raises(ValidationError, match="Insufficient frames"):
        schedule_render_trajectory(replace(spec, production=replace(spec.production, timeline=too_late)),
                                   phys, tmp_path, plot_checkup=False)


def test_a11_invalid_release_config() -> None:
    for cid, mode in (("t1a_metal_ductile_fea", "gradual_release"), ("t1b_a11_sudden", "typo")):
        with pytest.raises(ValidationError, match="slip_mode"):
            load_composition(cid, overrides={"apparatus_clamp": {"slip_mode": mode}})


def test_recoil_preview_requires_specimen_motion(tmp_path: Path) -> None:
    spec = load_composition("t1b_a11_recoil")
    with pytest.raises(ValidationError, match="preview only"):
        validate_sample(replace(spec, archetype="A11"))
    with pytest.raises(ValidationError, match="quarter gauges"):
        load_composition(spec.sample_id, overrides={"material_specimen": {"gauge_span_mm": [-25, 25]}})
    deck, _, meta = build_opencourant_rad_deck(spec)
    assert all(name in deck for name in ("Axis_06", "Axis_18", "JawFront", "JawBack"))
    coords = np.loadtxt(deck.split("/NODE\n")[1].split("/BRICK/1")[0].splitlines())
    elements = np.loadtxt(deck.split("/BRICK/1\n")[1].split("/BRICK/2")[0].splitlines(), dtype=int)
    nodes = coords[np.isin(coords[:, 0], elements[:, 1:])]
    nx, ny, nz_free, nz_embed = spec.production.solver.fea_mesh_resolution
    z = np.unique(nodes[:, 3])
    lip = spec.experiment.material_specimen.free_length_mm / 2
    assert (len(np.unique(nodes[:, 1])) - 1, len(np.unique(nodes[:, 2])) - 1) == (nx, ny)
    assert (sum(z < lip), sum(z > lip)) == (nz_free, nz_embed)
    assert len(elements) == nx * ny * (nz_free + nz_embed)
    bad = replace(spec.production.solver, fea_mesh_resolution=(8, 4, 24, 16))
    with pytest.raises(ValueError, match="mesh metadata"):
        build_opencourant_rad_deck(replace(spec, production=replace(spec.production, solver=bad)))
    # Synthetic TH channels exercise data plumbing only. Traction vanishes
    # before the tip clears, and both gauges keep moving after clearance.
    t = np.arange(0, meta["t_end"], 0.05)
    start, trigger = meta["t_clamp"], meta["release_start_ms"]
    ramp = np.clip((t - start) / (trigger - start), 0, 1)
    jaw = 13.75 * ramp + 0.2 * np.clip(t - trigger, 0, 1)
    tip = np.interp(t - trigger, [-1, 0, 0.5, 1, 1.5, 3], [11, 11, 7, 1, -0.3, 0]) * ramp
    pinch = np.where(t < trigger + 0.4, 0.08, 0)
    channels = {
        "time": t, "INTERNAL ENERGY": np.ones_like(t), "KINETIC ENERGY": np.where(t > trigger, 0.2, 0.01),
        "FRICTIONAL CONTACT ENERGY": t * 0,
        **{f"Grip_Contact_Force {i}": t * 0 for i in range(5)},
        "Grip_Contact_Force 5": -np.cumsum(0.05 * 0.4 * ramp * (t < trigger + 0.45)),
        "Jaw_Lip": jaw, "Bar_Lip": tip, "Bar_Top": tip, "JawFront": pinch, "JawBack": -pinch,
        **{f"Axis_{i:02d}": tip * i / 24 for i in range(1, 24)},
        **{f"Face_{side}_{i}": t * 0 for side in "FB" for i in range(45)},
    }
    path = tmp_path / "recoil.csv"

    def parse():
        with path.open("w", newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(channels.keys())
            writer.writerows(zip(*channels.values()))
        return parse_opencourant_slip_results(path, spec, meta)

    phys = parse()
    pkg = schedule_render_trajectory(spec, phys, tmp_path, plot_checkup=False)
    assert verify_trajectory_physics(pkg)["physics_ok"]
    pts = np.arange(spec.total_frames) / spec.production.timeline.fps
    entry = build_downstream_timeline_entry(pkg.populated_spec, pts, slip_onset_frame=pkg.summary["slip_onset_frame"])
    assert entry["fold_assignment"] == {} and entry["has_unclamped"] and entry["fracture_frame_post"] is None
    start_frame = pkg.summary["release_frame"]
    clear = pkg.summary["pullout_frame"]
    data = dict(np.load(pkg.npz_path))
    assert data["frame_eps_uni"][clear] > 0
    assert data["frame_tip_mm"][clear] + 8 < data["frame_jaw_disp_mm"][start_frame]
    axis = data["frame_axis_mm"]
    axis[clear, 18] += 1
    np.savez(pkg.npz_path, **data)
    with pytest.raises(AssertionError, match="gauge recoil"):
        verify_trajectory_physics(pkg)
    axis[clear, 18] -= 1
    # Even consistent relative slip and force cannot justify a stationary
    # specimen if the entire exit was generated by raising the grip.
    tip_shift = data["frame_tip_mm"][start_frame] - data["frame_tip_mm"][start_frame:]
    for key in ("frame_tip_mm", "frame_jaw_disp_mm", "frame_slip_mm", "frame_crosshead_mm"):
        data[key][start_frame:] += tip_shift
    np.savez(pkg.npz_path, **data)
    with pytest.raises(AssertionError, match="original jaw"):
        verify_trajectory_physics(pkg)
    channels["Face_F_1"][-1] = -0.05
    with pytest.raises(ValueError, match="normal clearance"):
        parse()
    channels["Face_F_1"][-1] = 0
    channels["KINETIC ENERGY"][int((trigger - 1) / 0.05)] = 0.2
    with pytest.raises(ValueError, match="quasi-static"):
        parse()
