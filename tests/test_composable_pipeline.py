"""
Offline regression test suite for the 4-layer decoupled tensile video & physics pipeline.

Verifies:
  1. Legacy pipeline directories/tests are completely retired; strict unidirectional DAG (render/post_fracture never import solvers)
  2. Complete 64-parameter (A1-J8) 1-to-1 trace onto decoupled ExperimentSpec / ProductionSpec
  3. Anti-reskin batch diversity gate & synchronized Train/Val studio randomization
  4. Pure displacement-domain PhysicalTrajectory -> independent TimelinePlan rescheduling without re-solving physics
  5. CalculiX 3D FEA (mocked offline), slip_contact_legacy, & laminate_tows_legacy isomorphic outputs + physics conservation
  6. OpenCourant explicit FEM plugin contract, .rad card builder, th_to_csv parser, and KE/IE <= 5% energy gate
  7. Generic post_fracture ShardSpec energy budget + CFRP rigid SO(3) straightness & zero post-snap oscillation
  8. CLI commands, merge_render_spec guards, and SHA-256 provenance verification
"""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

import pipeline
from pipeline.cli import main as cli_main
from pipeline.cli import merge_render_spec, run_static_audit, solve_and_schedule
from pipeline.post_fracture import (
    CFRPFrameKinematics,
    ShardSpec,
    build_cfrp_burst_plan,
    compute_clamped_cfrp_upper_jaw_disp_mm,
    compute_releasable_strain_energy_J,
    enforce_kinetic_energy_budget,
    evaluate_rigid_cfrp_tow_coords,
)
from pipeline.presets import compose_sample, list_presets, load_composition
from pipeline.render.mesh_ops import compute_post_fracture_gauge_z_mm, resolve_preserved_mp4_binding
from pipeline.solvers import (
    CalculiXSolver,
    OpenCourantSolver,
    OpenCourantUnavailableError,
    QuasiStaticEnergyViolation,
    build_opencourant_rad_deck,
    load_physical_trajectory,
    parse_opencourant_th_csv,
    solve_physical_trajectory,
    validate_quasi_static_energy,
)
from pipeline.solvers.calculix import build_c3d8i_octant_mesh, build_calculix_inp_text
from pipeline.spec import (
    PARAMETER_64_MAP,
    DelamStage,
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
from pipeline.timeline import (
    compute_spec_digest,
    compute_trajectory_digest,
    load_curve_csv_rows,
    load_render_trajectory,
    schedule_render_trajectory,
    sha256_file,
)
from pipeline.verify import build_downstream_timeline_entry, verify_rendered_sample, verify_trajectory_physics

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. Architectural Hygiene: Legacy Retirement & Strict Unidirectional DAG
# ---------------------------------------------------------------------------


def test_legacy_pipeline_modules_and_tests_removed() -> None:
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
        "tests/test_eval_pilot.py",
        "tests/test_eval_preflight.py",
        "tests/test_pipeline_schema_and_isolation.py",
    ):
        assert not (REPO_ROOT / rel).exists(), f"Legacy path should be retired: {rel}"


def test_render_and_post_fracture_never_import_solvers() -> None:
    """AST guard ensuring Layer 3B (post_fracture) and Layer 4B (render) never reverse-import Layer 2 (solvers)."""
    for subdir in ("pipeline/render", "pipeline/post_fracture", "pipeline/studio"):
        for py_file in sorted((REPO_ROOT / subdir).rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith("pipeline.solvers"), (
                            f"Forbidden reverse dependency in {py_file}: import {alias.name}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith("pipeline.solvers"), (
                        f"Forbidden reverse dependency in {py_file}: from {node.module} import ..."
                    )


# ---------------------------------------------------------------------------
# 2. 64-Parameter Map, Spec Decoupling, & Anti-Reskin Batch Diversity
# ---------------------------------------------------------------------------


def test_static_audit_and_64_parameter_paths() -> None:
    rep = run_static_audit()
    assert rep["ok"] is True
    assert rep["mapped_parameter_count"] == 64
    assert len(PARAMETER_64_MAP) == 64
    assert rep["unique_train_physics"] >= 2

    spec = load_composition("t1a_metal_ductile_fea")
    for code, dotted in PARAMETER_64_MAP.items():
        _ = resolve_spec_path(spec, dotted)
    # Round-trip JSON serialization
    assert SampleSpec.from_dict(spec.to_dict()) == spec


def test_train_val_isolation_and_synchronized_studio_randomization() -> None:
    disjoint = audit_isolation_pool_disjointness()
    assert all(disjoint.values())

    base_train = load_composition("t1a_metal_ductile_fea")
    for s in (100000101, 200000202, 300000303, 400000404):
        rnd_studio = randomize_studio_for_sample(base_train.production.studio, seed=s, pool="train")
        candidate = replace(
            base_train,
            sample_id=f"vtrain_rnd_{s}",
            track="2",
            seed=s,
            production=replace(base_train.production, studio=rnd_studio),
        )
        validate_sample(candidate)

    # Cross-pool contamination must be rejected
    bad_train = replace(
        base_train,
        production=replace(
            base_train.production,
            studio=replace(base_train.production.studio, machine_asset_id="val_compact_charcoal_portal"),
        ),
    )
    with pytest.raises(ValidationError, match="machine_asset_id"):
        validate_sample(bad_train)


def test_anti_reskin_batch_diversity_blocks_identical_physics() -> None:
    s1 = load_composition("t1a_metal_ductile_fea")
    # Same ExperimentSpec, only swapped studio + duration -> MUST BE REJECTED!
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

    # Varying real physics + randomized studio passes cleanly
    s2 = load_composition("vtrain_metal_ductile_variant_45s")
    assert experiment_physics_fingerprint(s1.experiment) != experiment_physics_fingerprint(s2.experiment)
    div = validate_batch_diversity([s1, s2])
    assert div["unique_train_physics"] == 2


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
# 3. Displacement-Domain Physics -> Independent Timeline Rescheduling
# ---------------------------------------------------------------------------


def test_cfrp_displacement_solve_and_zero_resolve_timeline_reschedule(tmp_path: Path) -> None:
    spec20 = load_composition("t1b_anom_cfrp_delam")
    phys = solve_physical_trajectory(spec20, tmp_path)
    assert phys.driver_mode == "multi_tow_rigid"
    assert phys.npz_path is not None and phys.npz_path.is_file()
    assert phys.peak_load_kN > 10.0

    # Schedule onto 20s @ 30fps
    pkg20 = schedule_render_trajectory(spec20, phys, tmp_path, plot_checkup=False)
    chk20 = verify_trajectory_physics(pkg20)
    assert chk20["physics_ok"] is True
    assert chk20["frames"] == 600
    npz20 = np.load(pkg20.npz_path, allow_pickle=False)
    assert str(npz20["driver_mode"]) == "multi_tow_rigid"
    assert len(npz20["frame_eps_uni"]) == 600
    assert len(npz20["delam_drop_frames"]) == 2
    assert npz20["delam_drop_frames"][1] - npz20["delam_drop_frames"][0] >= 3

    # Re-schedule the SAME PhysicalTrajectory onto 30s @ 25fps WITHOUT re-running physics solver!
    spec30 = replace(
        spec20,
        production=replace(
            spec20.production,
            timeline=replace(
                spec20.production.timeline,
                duration_s=30.0,
                load_start_s=1.5,
                first_event_s=12.0,
                final_separation_s=21.0,
                post_observe_s=9.0,
                fps=25,
            ),
        ),
    )
    loaded_phys = load_physical_trajectory(tmp_path, spec20.sample_id)
    pkg30 = schedule_render_trajectory(spec30, loaded_phys, tmp_path / "resched", plot_checkup=False)
    chk30 = verify_trajectory_physics(pkg30)
    assert chk30["frames"] == 750
    rows30 = load_curve_csv_rows(pkg30.csv_path)
    f_sep30 = round(21.0 * 25)
    assert rows30[f_sep30 - 1]["load_kN"] > 0.0
    assert rows30[f_sep30]["load_kN"] == 0.0


def test_slip_contact_displacement_solve_and_pullout_invariants(tmp_path: Path) -> None:
    spec = load_composition("t1b_anom_unclamped_slip")
    pkg = solve_and_schedule(spec, tmp_path, plot_checkup=False)
    chk = verify_trajectory_physics(pkg)
    assert chk["physics_ok"] is True
    assert pkg.driver_mode == "rigid_slide"

    npz = np.load(pkg.npz_path, allow_pickle=False)
    pull_f = int(npz["pullout_frame"])
    assert 0 < pull_f < spec.total_frames
    rows = load_curve_csv_rows(pkg.csv_path)
    assert all(r["load_kN"] == 0.0 for r in rows[pull_f:])
    assert float(npz["frame_rem_contact_mm"][pull_f]) == 0.0


def test_calculix_mesh_and_mocked_displacement_solve_reschedule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    inp = build_calculix_inp_text(spec, mesh)
    assert "*ELEMENT, TYPE=C3D8I" in inp and "*PLASTIC" in inp

    # Mock CalculiX .frd / .dat outputs offline to validate pure displacement solver + timeline scheduler
    rest_xyz = mesh["rest_xyz"]
    n_nodes = rest_xyz.shape[0]
    fea_dir = tmp_path / "fea"
    fea_dir.mkdir(parents=True, exist_ok=True)
    fake_frd = fea_dir / f"{spec.sample_id}.frd"
    fake_dat = fea_dir / f"{spec.sample_id}.dat"

    def make_fake_u(eps_z: float) -> np.ndarray:
        u = np.zeros((n_nodes, 3), dtype=np.float64)
        z = rest_xyz[:, 2]
        # Localized necking around z0 = 6.0 mm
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
        class Proc:
            returncode = 0
            stdout = ""
            stderr = ""
        return Proc()

    monkeypatch.setattr("pipeline.solvers.calculix.subprocess.run", fake_run)
    monkeypatch.setattr("pipeline.solvers.calculix.parse_frd_displacements", lambda p, n: fake_steps)
    monkeypatch.setattr("pipeline.solvers.calculix.parse_dat_rf_top", lambda p: fake_rf)

    phys = CalculiXSolver().solve(spec, tmp_path)
    assert phys.driver_mode == "field_3d"
    assert phys.measured_deformation.neck_center_z_mm is not None
    assert abs(phys.measured_deformation.neck_center_z_mm - 6.0) < 2.0
    assert phys.measured_deformation.strain_distribution == "局部集中"

    pkg = schedule_render_trajectory(spec, phys, tmp_path, plot_checkup=False)
    chk = verify_trajectory_physics(pkg)
    assert chk["physics_ok"] is True

    # Downstream DEC-009 timeline entry requires csv_rows for localized ductile necking
    pts = [i / 30.0 for i in range(spec.total_frames)]
    with pytest.raises(ValueError, match="csv_rows is required"):
        build_downstream_timeline_entry(pkg.populated_spec, pts, csv_rows=None)
    tl_entry = build_downstream_timeline_entry(pkg.populated_spec, pts, csv_rows=load_curve_csv_rows(pkg.csv_path))
    assert tl_entry["t_necking_start"] is not None
    assert tl_entry["t_necking_start"] < tl_entry["t_frac_post"]


# ---------------------------------------------------------------------------
# 4. OpenCourant Explicit FEM Plugin Contract & Energy Gate (Offline)
# ---------------------------------------------------------------------------


def test_opencourant_rad_deck_energy_gate_and_th_csv_parser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = load_composition(
        "t1b_anom_cfrp_delam",
        overrides={"production": {"solver": {"backend": "opencourant"}}},
    )
    starter, engine = build_opencourant_rad_deck(spec)
    assert "/MAT/LAW54/1" in starter and "/MAT/LAW117/2" in starter and "/DT/AMS" in starter
    assert "/ANIM/DT" in engine and "/TFILE" in engine

    # Quasi-static energy gate passes at KE/IE = 0.02 and blocks at 0.09 > 0.05
    ok_rep = validate_quasi_static_energy(np.array([0.0, 0.01, 0.02]), np.array([0.0, 1.0, 1.0]), max_ratio=0.05)
    assert ok_rep["ok"] is True and ok_rep["max_ke_ie_ratio"] == 0.02
    with pytest.raises(QuasiStaticEnergyViolation, match="quasi-static violation"):
        validate_quasi_static_energy(np.array([0.0, 0.09]), np.array([0.0, 1.0]), max_ratio=0.05)

    # Parse synthetic th_to_csv into isomorphic PhysicalTrajectory
    th_csv = tmp_path / "sample_th.csv"
    th_csv.write_text(
        "disp_mm,load_kN,gauge_elong_mm,min_area_ratio,kinetic_energy_J,internal_energy_J,regime\n"
        "0.0,0.0,0.0,1.0,0.0,0.0,idle\n"
        "0.6,12.0,0.28,0.998,0.004,0.40,elastic\n"
        "1.2,22.0,0.56,0.996,0.015,1.20,delam_drop\n"
        "1.3,0.0,0.0,0.0,0.010,1.20,fracture\n",
        encoding="utf-8",
    )
    phys = parse_opencourant_th_csv(th_csv, spec)
    assert phys.backend == "opencourant"
    assert phys.driver_mode == "multi_tow_rigid"
    assert phys.separation_idx == 3
    assert phys.summary["energy_gate"]["ok"] is True

    # Missing Docker daemon raises clean OpenCourantUnavailableError without mutating host
    monkeypatch.setattr(
        "pipeline.solvers.opencourant.check_opencourant_runtime",
        lambda img: type("H", (), {"ready": False, "detail": "docker daemon unreachable"})(),
    )
    with pytest.raises(OpenCourantUnavailableError, match="docker daemon unreachable"):
        OpenCourantSolver().solve(spec, tmp_path)


# ---------------------------------------------------------------------------
# 5. Generic Post-Fracture Energy Budget, SO(3) Bristles & Mesh Helpers
# ---------------------------------------------------------------------------


def test_generic_shard_energy_budget_and_cfrp_so3_rigidity(tmp_path: Path) -> None:
    u_e = compute_releasable_strain_energy_J(25.0, 110.0, 30.0, 135000.0)
    assert u_e > 0.0
    fast_shards = [
        ShardSpec(
            shard_id=k,
            release_frame=400,
            origin_mm=(0.0, 0.0, 0.0),
            dims_mm=(15.0, 2.0, 1.0),
            rot_euler_rad=(0.0, 0.0, 0.0),
            mass_kg=0.05,
            vel_m_s=(25.0, 0.0, 0.0),
            omega_rad_s=(10.0, 0.0, 0.0),
            shape="box",
        )
        for k in range(5)
    ]
    ceiling = 0.25 * u_e
    scaled, total_ke = enforce_kinetic_energy_budget(fast_shards, ceiling)
    assert total_ke <= ceiling + 1e-12
    assert len(scaled) == 5

    # Verify CFRP rigid burst plan & exact SO(3) straightness + zero post-snap oscillation
    spec = load_composition("t1b_anom_cfrp_delam")
    pkg = solve_and_schedule(spec, tmp_path, plot_checkup=False)
    rows = load_curve_csv_rows(pkg.csv_path)
    npz = np.load(pkg.npz_path, allow_pickle=False)
    plan = build_cfrp_burst_plan(
        spec,
        rows,
        delam_drop_frames=[int(x) for x in npz["delam_drop_frames"]],
        tear_start_frame=int(npz["tear_start_frame"]),
        full_sep_frame=int(npz["full_sep_frame"]),
    )
    assert plan.total_splinter_ke_J <= plan.kinetic_budget_ceiling_J + 1e-12
    assert len(plan.shards) == spec.experiment.failure_rule.free_shard_count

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
    # Upper jaw displacement excludes machine compliance before separation and follows crosshead after
    assert compute_clamped_cfrp_upper_jaw_disp_mm(fr1, 110.0, 0.3) == pytest.approx(3.0)


def test_post_fracture_gauge_and_preserved_mp4_binding(tmp_path: Path) -> None:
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
    p, h = resolve_preserved_mp4_binding(vis, tmp_path, "s1", "t1", "sp1")
    assert p == str(mp4) and h == sha256_file(mp4)
    assert resolve_preserved_mp4_binding(vis, tmp_path, "s1", "t2", "sp1") == (None, None)


# ---------------------------------------------------------------------------
# 6. CLI Commands, merge_render_spec, & Provenance Verification
# ---------------------------------------------------------------------------


def test_merge_render_spec_allows_studio_override_and_blocks_physics_drift(tmp_path: Path) -> None:
    spec = load_composition("t1b_anom_unclamped_slip")
    pkg = solve_and_schedule(spec, tmp_path, plot_checkup=False)

    # Changing visual studio camera azimuth within Val pool succeeds without re-solve
    visual_ok = replace(
        spec,
        production=replace(
            spec.production,
            studio=replace(spec.production.studio, azimuth_deg=-11.0),
        ),
    )
    merged = merge_render_spec(visual_ok, pkg)
    assert merged.production.studio.azimuth_deg == -11.0

    # Changing physics friction limit MUST be rejected
    phys_changed = replace(
        spec,
        experiment=replace(
            spec.experiment,
            apparatus_clamp=replace(spec.experiment.apparatus_clamp, static_friction_limit_kN=5.5),
        ),
    )
    with pytest.raises(ValidationError, match="re-run `solve`"):
        merge_render_spec(phys_changed, pkg)


def test_cli_end_to_end_presets_audit_compose_solve_schedule(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli_main(["presets"])
    out_p = json.loads(capsys.readouterr().out)
    assert "compositions" in out_p and "solver" in out_p

    cli_main(["audit"])
    out_a = json.loads(capsys.readouterr().out)
    assert out_a["ok"] is True and out_a["mapped_parameter_count"] == 64

    spec_file = tmp_path / "custom.json"
    cli_main(["compose", "--composition", "t1b_anom_cfrp_delam", "--out-json", str(spec_file)])
    assert json.loads(capsys.readouterr().out)["ok"] is True

    cli_main(["solve", "--spec-json", str(spec_file), "--out-dir", str(tmp_path), "--physical-only"])
    out_phys = json.loads(capsys.readouterr().out)
    assert out_phys["ok"] is True and out_phys["driver_mode"] == "multi_tow_rigid"

    cli_main([
        "schedule",
        "--spec-json",
        str(spec_file),
        "--overrides",
        json.dumps({"production": {"timeline": {"duration_s": 24.0, "final_separation_s": 16.0, "post_observe_s": 8.0}}}),
        "--out-dir",
        str(tmp_path),
        "--no-plot",
    ])
    out_sch = json.loads(capsys.readouterr().out)
    assert out_sch["ok"] is True and out_sch["physics_check"]["frames"] == 720
    assert pipeline.list_presets()["compositions"] == list_presets()["compositions"]
