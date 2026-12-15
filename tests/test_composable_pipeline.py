"""
Offline unit & contract tests for the composable 5-block virtual tensile pipeline.
Runs cleanly in CI without Blender (bpy), matplotlib, or CalculiX (ccx) installed.
"""

from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from pipeline import (
    PARAMETER_64_MAP,
    ComposedSampleSpec,
    MeasuredDeformation,
    ValidationError,
    audit_isolation_pool_disjointness,
    build_downstream_timeline_entry,
    compose_sample,
    list_presets,
    load_composition,
    remap_basis_trajectory,
    run_static_audit,
    solve_trajectory,
    validate_sample,
    verify_trajectory_physics,
)
from pipeline.fracture_rb.bullet_fracture import evaluate_rigid_cfrp_tow_coords
from pipeline.fracture_rb.energy_budget import build_rigid_burst_plan, compute_releasable_strain_energy_J
from pipeline.solvers.calculix_3d import parse_frd_displacements, quarter_polygon_area
from pipeline.solvers.contact_laminate import reconstruct_cfrp_from_csv, reconstruct_slip_from_csv
from pipeline.trajectories.package import load_curve_csv_rows


def _resolve_attr(obj, dotted: str):
    cur = obj
    for part in dotted.split("."):
        cur = getattr(cur, part)
    return cur


def test_64_parameter_complete_mapping_and_static_audit():
    expected_codes = (
        [f"A{i}" for i in range(1, 5)]
        + [f"B{i}" for i in range(1, 8)]
        + [f"C{i}" for i in range(1, 7)]
        + [f"D{i}" for i in range(1, 7)]
        + [f"E{i}" for i in range(1, 12)]
        + [f"F{i}" for i in range(1, 5)]
        + [f"G{i}" for i in range(1, 6)]
        + [f"H{i}" for i in range(1, 7)]
        + [f"I{i}" for i in range(1, 8)]
        + [f"J{i}" for i in range(1, 9)]
    )
    assert len(expected_codes) == 64
    assert list(PARAMETER_64_MAP.keys()) == expected_codes
    assert len(set(PARAMETER_64_MAP.values())) == 64

    spec = load_composition("t1a_metal_ductile_fea")
    for code, path in PARAMETER_64_MAP.items():
        # Every mapped field must exist on ComposedSampleSpec without AttributeError
        _resolve_attr(spec, path)

    audit = run_static_audit()
    assert audit["ok"] is True
    assert audit["mapped_parameter_count"] == 64
    assert set(audit["validated_compositions"]) >= {
        "t1a_metal_ductile_fea",
        "t1b_anom_unclamped_slip",
        "t1b_anom_cfrp_delam",
        "vtrain_track2_metal_ductile_45s",
    }
    assert all(audit_isolation_pool_disjointness().values())
    assert len(list_presets()["material_specimen"]) >= 2


def test_forbid_manual_d2_d6_in_track_1a_and_1b():
    spec = load_composition("t1a_metal_ductile_fea")
    cheated = spec.with_measured_deformation(MeasuredDeformation(gauge_stretch_ratio=0.25))
    with pytest.raises(ValidationError, match="forbids manually specifying D2-D6"):
        validate_sample(cheated, allow_populated_d2_d6=False)
    # Allowed only when solver populates D2-D6
    validate_sample(cheated, allow_populated_d2_d6=True)


@pytest.mark.parametrize(
    "bad_override,err_substr",
    [
        ({"failure_post": {"allow_flexible_bending": True}}, "allow_flexible_bending"),
        ({"failure_post": {"post_oscillation_amp": 0.05}}, "post_oscillation_amp"),
        ({"failure_post": {"snap_duration_frames": 6}}, "snap_duration_frames"),
        ({"failure_post": {"eta_ke_max": 0.65}}, "eta_ke_max"),
        ({"studio_camera_imaging": {"resolution": [1280, 720]}}, "865,000"),
        ({"studio_camera_imaging": {"motion_blur_shutter": 0.5}}, "Motion blur"),
        ({"apparatus_clamp": {"machine_asset_id": "train_wide_slate_dual_col"}}, "Val forbidden machine_asset_id"),
        ({"studio_camera_imaging": {"projection_and_lens": ["透视", 50.0]}}, "68..78mm"),
    ],
)
def test_rigidity_imaging_and_isolation_redlines(bad_override, err_substr):
    with pytest.raises(ValidationError, match=err_substr):
        load_composition("t1b_anom_cfrp_delam", overrides=bad_override)


def test_train_cannot_borrow_val_assets_or_camera_band():
    with pytest.raises(ValidationError, match="Train forbidden grip_asset_id"):
        load_composition(
            "t1a_metal_ductile_fea",
            overrides={"apparatus_clamp": {"grip_asset_id": "val_hydraulic_serrated_wedge"}},
        )
    with pytest.raises(ValidationError, match="outside Val \\[68,78\\]"):
        load_composition(
            "t1a_metal_ductile_fea",
            overrides={"studio_camera_imaging": {"projection_and_lens": ["透视", 72.0]}},
        )


def test_unclamped_coulomb_slip_and_pure_csv_blind_reconstruction(tmp_path: Path):
    spec = load_composition("t1b_anom_unclamped_slip")
    pkg = solve_trajectory(spec, tmp_path, plot_checkup=False)
    phys = verify_trajectory_physics(pkg)
    assert phys["physics_ok"] is True

    # Wipe curve_regime strings completely to prove pure numeric CSV reconstruction!
    rows = list(csv.DictReader(pkg.csv_path.open("r", encoding="utf-8")))
    for r in rows:
        r["curve_regime"] = ""
    blind_csv = tmp_path / "blind_slip.csv"
    with blind_csv.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    rec = reconstruct_slip_from_csv(blind_csv, spec)
    assert rec["slip_onset_frame"] is not None and 70 <= rec["slip_onset_frame"] <= 85
    assert rec["pullout_frame"] is not None and 465 <= rec["pullout_frame"] <= 495
    pull_f = rec["pullout_frame"]
    assert all(fr.rem_contact_mm == 0.0 and fr.load_kN == 0.0 for fr in rec["frames"][pull_f:])
    assert all(fr.rem_contact_mm >= 0.0 for fr in rec["frames"])


def test_cfrp_rigid_straight_wedge_zero_oscillation_and_energy_budget(tmp_path: Path):
    spec = load_composition("t1b_anom_cfrp_delam")
    pkg = solve_trajectory(spec, tmp_path, plot_checkup=False)
    verify_trajectory_physics(pkg)

    # Wipe curve_regime strings completely to verify blind numeric reconstruction
    rows = list(csv.DictReader(pkg.csv_path.open("r", encoding="utf-8")))
    for r in rows:
        r["curve_regime"] = ""
    blind_csv = tmp_path / "blind_cfrp.csv"
    with blind_csv.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    rec = reconstruct_cfrp_from_csv(blind_csv, spec)
    assert len(rec["delam_drop_frames"]) == 2
    assert rec["tear_start_frame"] == 411
    assert rec["full_sep_frame"] == 413

    num_rows = load_curve_csv_rows(blind_csv)
    plan = build_rigid_burst_plan(
        spec,
        num_rows,
        delam_drop_frames=rec["delam_drop_frames"],
        tear_start_frame=rec["tear_start_frame"],
        full_sep_frame=rec["full_sep_frame"],
    )
    assert plan.releasable_strain_energy_J > 0.5
    assert plan.total_splinter_ke_J <= plan.kinetic_budget_ceiling_J + 1e-12
    assert len(plan.splinters) == 14

    # Mathematical straightness (d^2x/dz^2 == 0) & zero post-snap oscillation proof on every tow
    frames = rec["frames"]
    for tow in plan.tows:
        z_line = np.linspace(-60.0, tow.z_break_mm, 25)
        rest = np.column_stack([np.zeros_like(z_line), np.zeros_like(z_line), z_line])

        # 1. During pre-fracture Stage-2 delamination (F380): straight hinge above root, zero bow!
        c_delam, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest, "lower", frames[380])
        z_root_delam = max(-60.0 + 2.0, tow.z_break_mm - spec.failure_post.debond_length_mm)
        flap_pts = c_delam[z_line >= z_root_delam + 1e-4]
        if len(flap_pts) >= 3:
            pa, pb = flap_pts[0], flap_pts[-1]
            span = pb - pa
            for pm in flap_pts[1:-1]:
                dev = float(np.linalg.norm(np.cross(pm - pa, span)) / np.linalg.norm(span))
                assert dev < 1e-10, f"Curved pre-fracture delamination detected on tow {tow.tow_idx}: {dev}"

        # 2. Post-fracture (F414 vs F450 vs F590): razor-straight bristle AND exact 0.000000 mm motion!
        c_414, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest, "lower", frames[414])
        c_450, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest, "lower", frames[450])
        c_590, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest, "lower", frames[590])
        assert float(np.max(np.abs(c_450 - c_414))) == 0.0
        assert float(np.max(np.abs(c_590 - c_414))) == 0.0

        z_root_post = max(-60.0, tow.z_break_mm - max(14.0, spec.failure_post.debond_length_mm))
        bristle_pts = c_414[z_line >= z_root_post + 1e-4]
        if len(bristle_pts) >= 3:
            pa, pb = bristle_pts[0], bristle_pts[-1]
            span = pb - pa
            for pm in bristle_pts[1:-1]:
                dev = float(np.linalg.norm(np.cross(pm - pa, span)) / np.linalg.norm(span))
                assert dev < 1e-10, f"Curved post-fracture bristle detected on tow {tow.tow_idx}: {dev}"


def test_energy_budget_clamps_excessive_splinter_kinetic_energy(tmp_path: Path):
    # Even with tiny pre-fracture load (low U_e) and huge splinter dims, total KE must strictly respect eta_ke_max * U_e
    spec = load_composition(
        "t1b_anom_cfrp_delam",
        overrides={
            "material_specimen": {"failure_eng_strain": 0.0008},
            "failure_post": {"splinter_dimensions_mm": [45.0, 6.0, 2.2], "free_shard_count": 24},
        },
    )
    pkg = solve_trajectory(spec, tmp_path, plot_checkup=False)
    rec = reconstruct_cfrp_from_csv(pkg.csv_path, spec)
    rows = load_curve_csv_rows(pkg.csv_path)
    plan = build_rigid_burst_plan(
        spec,
        rows,
        delam_drop_frames=rec["delam_drop_frames"],
        tear_start_frame=rec["tear_start_frame"],
        full_sep_frame=rec["full_sep_frame"],
    )
    assert plan.total_splinter_ke_J <= plan.kinetic_budget_ceiling_J + 1e-12
    assert compute_releasable_strain_energy_J(10.0, 100.0, 30.0, 100000.0) == pytest.approx(1.6666667, rel=1e-5)


def test_fixed_width_fortran_frd_parser_and_track2_basis_remap(tmp_path: Path):
    # Verify concatenated negative scientific notation (no separating spaces) parses cleanly
    frd_sample = "\n".join(
        [
            "    1C",
            "  100CL  101 0.250000000E+00        2                     1",
            " -4  DISP        4    1",
            " -5  D1          1    2    1    0",
            " -1         1-1.25000E-01-2.50000E-02 3.75000E-01",
            " -1         2-5.00000E-01-1.25000E-01-8.75000E-01",
            " -3",
        ]
    )
    frd_file = tmp_path / "concat_neg.frd"
    frd_file.write_text(frd_sample, encoding="utf-8")
    parsed = parse_frd_displacements(frd_file, 2)
    assert len(parsed) == 1
    t_val, u_arr = parsed[0]
    assert t_val == pytest.approx(0.25)
    assert tuple(u_arr[0]) == pytest.approx((-0.125, -0.025, 0.375))
    assert tuple(u_arr[1]) == pytest.approx((-0.5, -0.125, -0.875))

    # Verify shoelace quarter polygon area
    rest = np.array([[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [5.0, 2.0, 0.0], [0.0, 2.0, 0.0]])
    assert quarter_polygon_area(rest, np.zeros_like(rest), [1, 2, 3, 4]) == pytest.approx(40.0)

    # Verify Track 2 remapping over a solved basis TrajectoryPackage without running FEA
    basis_spec = compose_sample(
        sample_id="t1a_cfrp_basis",
        title_zh="Track 1A CFRP Basis",
        track="1A",
        archetype="A07",
        seed=700000055,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="train_dual_col_bolted_clamped",
        loading_timeline="t1b_cfrp_delam_burst_20s",
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="train_eevee_industrial_slate",
        overrides={"studio_camera_imaging": {"surface_finish": "单向/编织碳纤"}},
    )
    basis_pkg = solve_trajectory(basis_spec, tmp_path, plot_checkup=False)

    track2_spec = compose_sample(
        sample_id="vtrain_cfrp_aug_35s",
        title_zh="Track 2 Remapped CFRP 35s",
        track="2",
        archetype="A07",
        seed=200000055,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="train_dual_col_bolted_clamped",
        loading_timeline={
            "preset_id": "t2_35s",
            "displacement_profile": "近似匀速",
            "duration_s": 35.0,
            "load_start_s": 1.0,
            "first_event_s": 18.0,
            "final_separation_s": 24.0,
            "post_observe_s": 11.0,
            "solver_backend": "basis_remap",
            "measured_deformation": {},
            "basis_trajectory_id": "t1a_cfrp_basis",
        },
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="track2_workbench_fast",
    )
    t2_pkg = remap_basis_trajectory(track2_spec, basis_pkg, tmp_path, plot_checkup=False)
    assert t2_pkg.populated_spec.total_frames == 1050
    verify_trajectory_physics(t2_pkg)

    pts = [round(i / 30.0, 6) for i in range(1050)]
    tl = build_downstream_timeline_entry(
        replace(t2_pkg.populated_spec, failure_post=replace(t2_pkg.populated_spec.failure_post, site_class="夹口根部")),
        pts,
    )
    assert tl["authoritative_site"] == "夹持根部"
