"""
Offline & optional Blender smoke tests for the composable 5-block virtual tensile pipeline.
Offline tests run cleanly in CI without Blender (bpy), matplotlib, or CalculiX (ccx) installed.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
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
    compute_spec_digest,
    compute_trajectory_digest,
    list_presets,
    load_composition,
    merge_render_spec,
    remap_basis_trajectory,
    run_static_audit,
    solve_trajectory,
    validate_sample,
    verify_rendered_sample,
    verify_trajectory_physics,
)
from pipeline.cli import BLENDER_BIN, main as cli_main
from pipeline.export.streaming import reserved_truth, sample_indices, target as streaming_target
from pipeline.fracture_rb.bullet_fracture import evaluate_rigid_cfrp_tow_coords
from pipeline.fracture_rb.energy_budget import build_rigid_burst_plan, compute_releasable_strain_energy_J
from pipeline.solvers.calculix_3d import (
    build_c3d8i_octant_mesh,
    build_calculix_inp_text,
    parse_frd_displacements,
    quarter_polygon_area,
    solve_calculix_3d,
)
from pipeline.solvers.contact_laminate import reconstruct_cfrp_from_csv, reconstruct_slip_from_csv
from pipeline.trajectories.package import load_curve_csv_rows, sha256_file


def _resolve_attr(obj, dotted: str):
    cur = obj
    for part in dotted.split("."):
        cur = getattr(cur, part)
    return cur


def test_stdlib_only_anti_leakage_import_without_site_packages():
    repo_root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-B", "-S", "-m", "pipeline.gates.anti_leakage", "--check-plans"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Bare -S import failed:\n{proc.stderr}"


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
    for _, path in PARAMETER_64_MAP.items():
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
        ({"material_specimen": {"imperfection_center_z_mm": 55.0}}, "imperfection_center_z_mm"),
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


def test_cfrp_g4_exact_alignment_multi_progression_and_thin_plate_delam(tmp_path: Path):
    # BLOCK #5: G4 = 13.7s (F411) is exact complete separation across progression_frames=3 and progression_frames=5
    for prog in (1, 3, 5):
        spec = load_composition(
            "t1b_anom_cfrp_delam",
            overrides={
                "sample_id": f"t1b_cfrp_prog{prog}",
                "failure_post": {"progression_frames": prog},
            }
            if prog != 3
            else None,
        )
        if prog != 3:
            spec = replace(spec, sample_id=f"t1b_cfrp_prog{prog}")
        pkg = solve_trajectory(spec, tmp_path, plot_checkup=False)
        verify_trajectory_physics(pkg)

        num_rows = load_curve_csv_rows(pkg.csv_path)
        assert pkg.summary["full_sep_frame"] == 411
        assert pkg.summary["tear_start_frame"] == 411 - (prog - 1)
        assert num_rows[410]["load_kN"] > 0.0
        assert num_rows[411]["load_kN"] == 0.0

        # Wipe curve_regime to prove blind numeric reconstruction
        raw = list(csv.DictReader(pkg.csv_path.open("r", encoding="utf-8")))
        for r in raw:
            r["curve_regime"] = ""
        blind_csv = tmp_path / f"blind_prog_{prog}.csv"
        with blind_csv.open("w", encoding="utf-8", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=list(raw[0].keys()))
            w.writeheader()
            w.writerows(raw)

        rec = reconstruct_cfrp_from_csv(blind_csv, spec)
        assert len(rec["delam_drop_frames"]) == 2
        assert rec["tear_start_frame"] == 411 - (prog - 1)
        assert rec["full_sep_frame"] == 411

        pts = [round(i / 30.0, 6) for i in range(spec.total_frames)]
        tl = build_downstream_timeline_entry(pkg.populated_spec, pts, csv_rows=num_rows)
        assert tl["fracture_frame_pre"] == 410
        assert tl["fracture_frame_post"] == 411

        plan = build_rigid_burst_plan(
            spec,
            num_rows,
            delam_drop_frames=rec["delam_drop_frames"],
            tear_start_frame=rec["tear_start_frame"],
            full_sep_frame=rec["full_sep_frame"],
        )
        assert plan.total_splinter_ke_J <= plan.kinetic_budget_ceiling_J + 1e-12
        # At F411, every single tow must be snapped (zero surviving continuous tows)
        fr_sep = rec["frames"][411]
        assert all(fr_sep.rupture_step_reached >= tow.snap_step_order for tow in plan.tows)

        # Mathematical straightness & zero post-snap oscillation check for prog == 3
        if prog == 3:
            frames = rec["frames"]
            for tow in plan.tows:
                z_line = np.linspace(-60.0, tow.z_break_mm, 25)
                rest = np.column_stack([np.zeros_like(z_line), np.zeros_like(z_line), z_line])
                c_delam, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest, "lower", frames[380])
                z_root_delam = max(-58.0, tow.z_break_mm - spec.failure_post.debond_length_mm)
                flap_pts = c_delam[z_line >= z_root_delam + 1e-4]
                if len(flap_pts) >= 3:
                    pa, pb = flap_pts[0], flap_pts[-1]
                    span = pb - pa
                    for pm in flap_pts[1:-1]:
                        assert float(np.linalg.norm(np.cross(pm - pa, span)) / np.linalg.norm(span)) < 1e-10

                c_414, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest, "lower", frames[414])
                c_590, _ = evaluate_rigid_cfrp_tow_coords(spec, tow, rest, "lower", frames[590])
                assert float(np.max(np.abs(c_590 - c_414))) == 0.0

    # BLOCK #6: Thin 0.8 mm plate must recover exact same 2 delamination stages as 2.4 mm plate;
    # and corrupted curve missing delamination drops must fail closed!
    thin_spec = replace(
        load_composition("t1b_anom_cfrp_delam", overrides={"material_specimen": {"thickness_mm": 0.8}}),
        sample_id="t1b_cfrp_thin_08mm",
    )
    thin_pkg = solve_trajectory(thin_spec, tmp_path, plot_checkup=False)
    thin_rec = reconstruct_cfrp_from_csv(thin_pkg.csv_path, thin_spec)
    assert len(thin_rec["delam_drop_frames"]) == 2
    assert thin_rec["frames"][thin_rec["tear_start_frame"] - 2].active_delam_stage == 2

    # Fail-closed when spec declares delam_stages but curve has flat monotonic load
    flat_rows = list(csv.DictReader(thin_pkg.csv_path.open("r", encoding="utf-8")))
    for idx_r, r in enumerate(flat_rows[:409]):
        r["load_kN"] = f"{0.03 * idx_r:.6f}"
    corrupt_csv = tmp_path / "missing_delam.csv"
    with corrupt_csv.open("w", encoding="utf-8", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=list(flat_rows[0].keys()))
        w.writeheader()
        w.writerows(flat_rows)
    with pytest.raises(ValueError, match="recovered only 0 drops"):
        reconstruct_cfrp_from_csv(corrupt_csv, thin_spec)


def test_track2_rejects_1b_basis_and_preserves_all_tows_and_npz_lengths(tmp_path: Path):
    # BLOCK #1: Track 2 must reject permanent no-train Track 1B basis_trajectory_id!
    t1b_spec = load_composition("t1b_anom_cfrp_delam")
    solve_trajectory(t1b_spec, tmp_path, plot_checkup=False)

    illegal_t2 = compose_sample(
        sample_id="vtrain_illegal_from_1b",
        title_zh="Illegal Track 2 borrowing 1B",
        track="2",
        archetype="A07",
        seed=200000099,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="val_portal_hydraulic_clamped",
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
            "basis_trajectory_id": "t1b_anom_cfrp_delam",
        },
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="track2_workbench_fast",
        overrides={
            "apparatus_clamp": {
                "machine_type": "双柱工业机架",
                "grip_type": "平板螺栓压夹",
                "machine_asset_id": "train_wide_slate_dual_col",
                "grip_asset_id": "train_flat_bolted_plate",
            }
        },
    )
    with pytest.raises(ValidationError, match="Track 1A"):
        solve_trajectory(illegal_t2, tmp_path, plot_checkup=False)

    # BLOCK #2: Legitimate 1A -> Track 2 CFRP remapping preserves 3-step rupture, 0 unbroken tows at F720, and exact NPZ array lengths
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
    t2_pkg = solve_trajectory(track2_spec, tmp_path, plot_checkup=False)
    assert t2_pkg.populated_spec.total_frames == 1050
    verify_trajectory_physics(t2_pkg)

    t2_npz = dict(np.load(t2_pkg.npz_path, allow_pickle=False))
    for k_arr in ("crosshead_disp_mm", "extensometer_strain", "min_area_ratio", "load_kN"):
        assert len(t2_npz[k_arr]) == 1050

    t2_rec = reconstruct_cfrp_from_csv(t2_pkg.csv_path, t2_pkg.populated_spec)
    assert len(t2_rec["delam_drop_frames"]) == 2
    assert t2_rec["tear_start_frame"] == 718
    assert t2_rec["full_sep_frame"] == 720
    t2_rows = load_curve_csv_rows(t2_pkg.csv_path)
    t2_plan = build_rigid_burst_plan(
        t2_pkg.populated_spec,
        t2_rows,
        delam_drop_frames=t2_rec["delam_drop_frames"],
        tear_start_frame=t2_rec["tear_start_frame"],
        full_sep_frame=t2_rec["full_sep_frame"],
    )
    fr_720 = t2_rec["frames"][720]
    assert all(fr_720.rupture_step_reached >= tow.snap_step_order for tow in t2_plan.tows)


def test_timeline_streaming_consumer_and_necking_085_threshold(tmp_path: Path):
    # BLOCK #3 & #4: Verify local_neck_ratio <= 0.85 necking onset & full pipeline.export.streaming.target compatibility
    pts = [round(i / 30.0, 6) for i in range(600)]

    # 1. Ductile metal with local_neck_ratio crossing 0.85 at exact F396
    metal_spec = load_composition("t1a_metal_ductile_fea").with_measured_deformation(
        MeasuredDeformation(
            gauge_stretch_ratio=0.26,
            strain_distribution="局部集中",
            min_neck_area_ratio=0.45,
            neck_zone_width_mm=4.0,
            neck_center_z_mm=0.0,
        )
    )
    synthetic_metal_rows = [
        {
            "frame_idx": i,
            "time_sec": pts[i],
            "load_kN": 12.0 if (18 <= i < 435) else 0.0,
            "local_neck_ratio": 0.99 if i < 396 else (0.848 if i < 435 else 0.50),
        }
        for i in range(600)
    ]
    tl_metal = build_downstream_timeline_entry(metal_spec, pts, csv_rows=synthetic_metal_rows)
    assert tl_metal["t_necking_start"] == pts[396]
    assert tl_metal["fold_assignment"] == {"fold_0": "virtual_train", "fold_1": "virtual_train", "fold_2": "virtual_train"}

    def eval_streaming(tl_entry, f_idx: int):
        idxs = sample_indices(f_idx, tl_entry["fps"])
        return streaming_target(tl_entry, pts[f_idx], [pts[j] for j in idxs])

    assert eval_streaming(tl_metal, 306)["is_pre_fracture_warning"] is False
    assert eval_streaming(tl_metal, 395)["is_pre_fracture_warning"] is False
    w_396 = eval_streaming(tl_metal, 396)
    assert w_396["is_pre_fracture_warning"] is True
    assert w_396["head_state"] == "未断裂" and w_396["head_mode"] == "韧性断裂" and w_396["head_site"] == "标距内"
    post_435 = eval_streaming(tl_metal, 435)
    assert post_435["head_state"] == "发生断裂" and post_435["head_mode"] == "韧性断裂"

    # 2. Slip & CFRP timeline entries consumed cleanly by streaming_target & reserved_truth
    slip_pkg = solve_trajectory(load_composition("t1b_anom_unclamped_slip"), tmp_path, plot_checkup=False)
    tl_slip = build_downstream_timeline_entry(slip_pkg.populated_spec, pts, csv_rows=load_curve_csv_rows(slip_pkg.csv_path))
    assert tl_slip["fold_assignment"]["fold_0"] == "virtual_eval"
    assert eval_streaming(tl_slip, 300)["head_state"] == "未断裂"
    assert reserved_truth(tl_slip, pts[50])["未夹紧"] == 0
    assert reserved_truth(tl_slip, pts[120])["未夹紧"] == 1

    cfrp_pkg = solve_trajectory(load_composition("t1b_anom_cfrp_delam"), tmp_path, plot_checkup=False)
    tl_cfrp = build_downstream_timeline_entry(cfrp_pkg.populated_spec, pts, csv_rows=load_curve_csv_rows(cfrp_pkg.csv_path))
    assert eval_streaming(tl_cfrp, 200)["head_aux"] == [0, 0]
    assert eval_streaming(tl_cfrp, 350)["head_aux"] == [0, 1]
    assert eval_streaming(tl_cfrp, 411)["head_state"] == "发生断裂"


def test_stale_video_rejected_after_resolve_and_render_overrides_propagated(tmp_path: Path, monkeypatch):
    # BLOCK #7 & #8: Verify CLI render propagates imaging overrides, rejects physics overrides,
    # and rejects pairing an old rendered video/report with a newly re-solved G4 curve!
    spec = load_composition("t1b_anom_unclamped_slip")
    pkg = solve_trajectory(spec, tmp_path, plot_checkup=False)

    # Physics override on `render` without re-solving must be rejected
    changed_phys = load_composition("t1b_anom_unclamped_slip", overrides={"loading_timeline": {"first_event_s": 4.0}})
    with pytest.raises(ValidationError, match="re-run `solve`"):
        merge_render_spec(changed_phys, pkg)

    # Imaging override on `render` must propagate into serialized Blender spec & report hash
    repo_root = Path(__file__).resolve().parents[1]
    fake_blender = tmp_path / "fake_blender.py"
    fake_blender.write_text(
        f"#!{sys.executable}\n"
        f"import json, sys; sys.path.insert(0, {str(repo_root)!r})\n"
        "from pathlib import Path\n"
        "argv = sys.argv[sys.argv.index('--') + 1:]\n"
        "spec_p = Path(argv[argv.index('--spec-json') + 1])\n"
        "out_d = Path(argv[argv.index('--out-dir') + 1])\n"
        "spec = json.loads(spec_p.read_text(encoding='utf-8'))\n"
        "(out_d / 'captured_blender_spec.json').write_text(json.dumps(spec), encoding='utf-8')\n"
        "from pipeline.trajectories.package import compute_spec_digest, compute_trajectory_digest, load_trajectory_package, sha256_file\n"
        "from pipeline.blocks.definitions import ComposedSampleSpec\n"
        "s_obj = ComposedSampleSpec.from_dict(spec)\n"
        "pkg = load_trajectory_package(out_d, s_obj.sample_id)\n"
        "mp4 = out_d / 'videos' / f'{s_obj.sample_id}.mp4'\n"
        "mp4.parent.mkdir(parents=True, exist_ok=True)\n"
        "mp4.write_bytes(b'fake_mp4_payload')\n"
        "vis = out_d / 'visual_checkups' / s_obj.sample_id\n"
        "vis.mkdir(parents=True, exist_ok=True)\n"
        "rep = {'sample_id': s_obj.sample_id, 'mp4_path': str(mp4), 'mp4_sha256': sha256_file(mp4), "
        "'trajectory_sha256': compute_trajectory_digest(pkg), 'render_spec_sha256': compute_spec_digest(s_obj)}\n"
        "(vis / 'render_report.json').write_text(json.dumps(rep), encoding='utf-8')\n",
        encoding="utf-8",
    )
    fake_blender.chmod(0o755)
    monkeypatch.setattr("pipeline.cli.BLENDER_BIN", fake_blender)
    # Bypass ffprobe in this mock CLI wiring check by running checkup-only render first
    cli_main(
        [
            "render",
            "--composition",
            "t1b_anom_unclamped_slip",
            "--out-dir",
            str(tmp_path),
            "--overrides",
            '{"studio_camera_imaging":{"resolution":[640,480]}}',
        ]
    )
    captured = json.loads((tmp_path / "captured_blender_spec.json").read_text(encoding="utf-8"))
    assert captured["studio_camera_imaging"]["resolution"] == [640, 480]

    # Now re-solve under the same sample_id with modified first_event_s (3.8s instead of 2.6s) WITHOUT re-rendering:
    resolved_spec = load_composition("t1b_anom_unclamped_slip", overrides={"loading_timeline": {"first_event_s": 3.8}})
    new_pkg = solve_trajectory(resolved_spec, tmp_path, plot_checkup=False)
    with pytest.raises(AssertionError, match="Stale render artifact"):
        verify_rendered_sample(new_pkg, tmp_path, require_video=False)


def test_calculix_offcenter_imperfection_changes_inp_and_extracts_field_d6(tmp_path: Path):
    # BLOCK #9: Off-center imperfection_center_z_mm must alter FEA mesh/INP and extract D6 from solved field
    spec_center = load_composition("t1a_metal_ductile_fea")
    spec_off = replace(
        load_composition("t1a_metal_ductile_fea", overrides={"material_specimen": {"imperfection_center_z_mm": 15.0}}),
        sample_id="t1a_metal_off15",
    )
    mesh_c = build_c3d8i_octant_mesh(spec_center)
    mesh_o = build_c3d8i_octant_mesh(spec_off)
    assert mesh_c["full_z_mode"] is False
    assert mesh_o["full_z_mode"] is True
    inp_c = build_calculix_inp_text(spec_center, mesh_c)
    inp_o = build_calculix_inp_text(spec_off, mesh_o)
    assert inp_c != inp_o

    # Craft a cached synthetic .frd + .dat for spec_off where maximum necking actually localizes at z = -10.0 mm
    # (distinct from input +15.0 mm!) to prove D6 is extracted from the solved 3D field, not echoed from input!
    import hashlib

    fea_dir = tmp_path / "fea"
    fea_dir.mkdir(parents=True)
    inp_hash = hashlib.sha256(inp_o.encode("utf-8")).hexdigest()
    (fea_dir / f"{spec_off.sample_id}.inp.sha256").write_text(inp_hash + "\n", encoding="utf-8")

    rest = mesh_o["rest_xyz"]
    n_nodes = len(rest)
    # 2 converged increments: elastic (t=0.1) and necked at z=-10.0 mm (t=1.0)
    frd_lines = ["    1C"]
    dat_lines = []
    for t_step, uz_top, shrink_amp, fz_q in ((0.10, 0.5, 0.01, 2200.0), (1.00, 18.0, 0.38, 3600.0)):
        frd_lines.append(f"  100CL  101{t_step:12.5E}        2                     1")
        frd_lines.append(" -4  DISP        4    1")
        for nid_1b in range(1, n_nodes + 1):
            x, y, z = rest[nid_1b - 1]
            # Localize neck around z = -10.0 mm
            loc_neck = shrink_amp * np.exp(-0.5 * ((z - (-10.0)) / 6.0) ** 2)
            ux = -x * loc_neck
            uy = -y * loc_neck
            uz = uz_top * (z + 55.0) / 110.0
            frd_lines.append(f" -1{nid_1b:10d}{ux:12.5E}{uy:12.5E}{uz:12.5E}")
        frd_lines.append(" -3")
        dat_lines.append(f" total force (fx,fy,fz) for set TOP and time  {t_step:.6E}\n  0.0E+00  0.0E+00  {fz_q:.6E}\n")

    (fea_dir / f"{spec_off.sample_id}.frd").write_text("\n".join(frd_lines) + "\n", encoding="utf-8")
    (fea_dir / f"{spec_off.sample_id}.dat").write_text("\n".join(dat_lines) + "\n", encoding="utf-8")

    pkg_off = solve_calculix_3d(spec_off, tmp_path, force_rerun=False, plot_checkup=False)
    solved_d6 = pkg_off.populated_spec.loading_timeline.measured_deformation.neck_center_z_mm
    assert solved_d6 is not None and abs(solved_d6 - (-10.0)) <= 2.5


def test_fixed_width_fortran_frd_parser_and_energy_budget():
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
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as td:
        frd_file = Path(td) / "concat_neg.frd"
        frd_file.write_text(frd_sample, encoding="utf-8")
        parsed = parse_frd_displacements(frd_file, 2)
    assert len(parsed) == 1
    assert tuple(parsed[0][1][0]) == pytest.approx((-0.125, -0.025, 0.375))
    assert tuple(parsed[0][1][1]) == pytest.approx((-0.5, -0.125, -0.875))

    rest = np.array([[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [5.0, 2.0, 0.0], [0.0, 2.0, 0.0]])
    assert quarter_polygon_area(rest, np.zeros_like(rest), [1, 2, 3, 4]) == pytest.approx(40.0)
    assert compute_releasable_strain_energy_J(10.0, 100.0, 30.0, 100000.0) == pytest.approx(1.6666667, rel=1e-5)


def test_intact_cfrp_asymmetric_gauge_and_isometric_flap_length(tmp_path: Path):
    # Cloud review regressions:
    # 1. Intact clamped CFRP (outcome == '未呈现破坏') must NOT invent a rupture frame at 70% duration!
    intact_cfrp = compose_sample(
        sample_id="t1b_cfrp_intact_hold",
        title_zh="Intact Clamped CFRP",
        track="1B",
        archetype="A13",
        seed=900000188,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="val_portal_hydraulic_clamped",
        loading_timeline="t1b_unclamped_slip_20s",
        failure_post="intact_slip_pullout",
        studio_camera_imaging="val_eevee_optical_lab_front",
        overrides={"studio_camera_imaging": {"surface_finish": "单向/编织碳纤"}},
    )
    pkg_intact = solve_trajectory(intact_cfrp, tmp_path, plot_checkup=False)
    verify_trajectory_physics(pkg_intact)
    rows_intact = load_curve_csv_rows(pkg_intact.csv_path)
    assert pkg_intact.summary["full_sep_frame"] is None
    assert rows_intact[-1]["load_kN"] > 10.0 and rows_intact[-1]["min_area_ratio"] > 0.98
    rec_intact = reconstruct_cfrp_from_csv(pkg_intact.csv_path, intact_cfrp)
    assert rec_intact["full_sep_frame"] is None and not any(f.fully_separated for f in rec_intact["frames"])

    # 2. Asymmetric gauge span [5.0, 45.0] in calculix_3d places exact nodal planes at 5.0 and 45.0 mm
    asym_metal = replace(
        load_composition("t1a_metal_ductile_fea", overrides={"material_specimen": {"gauge_span_mm": [5.0, 45.0]}}),
        sample_id="t1a_metal_asym_gauge",
    )
    asym_mesh = build_c3d8i_octant_mesh(asym_metal)
    assert asym_mesh["full_z_mode"] is True
    assert float(asym_mesh["zs"][asym_mesh["iz_gauge_low"]]) == pytest.approx(5.0)
    assert float(asym_mesh["zs"][asym_mesh["iz_gauge"]]) == pytest.approx(45.0)

    # 3. Isometric 3D rotation of 26.0 mm delaminated flap preserves exact 26.000000 mm Euclidean arm length!
    from pipeline.solvers.contact_laminate import ReconstructedCFRPFrame

    cfrp_spec = load_composition("t1b_anom_cfrp_delam")
    cfrp_pkg = solve_trajectory(cfrp_spec, tmp_path, plot_checkup=False)
    cfrp_rec = reconstruct_cfrp_from_csv(cfrp_pkg.csv_path, cfrp_spec)
    cfrp_plan = build_rigid_burst_plan(
        cfrp_spec,
        load_curve_csv_rows(cfrp_pkg.csv_path),
        delam_drop_frames=cfrp_rec["delam_drop_frames"],
        tear_start_frame=cfrp_rec["tear_start_frame"],
        full_sep_frame=cfrp_rec["full_sep_frame"],
    )
    zero_strain_delam_fr = ReconstructedCFRPFrame(
        frame_idx=380,
        time_sec=12.666667,
        crosshead_disp_mm=0.0,
        eps_uni=0.0,
        load_kN=30.0,
        active_delam_stage=2,
        wedge_open_frac=1.0,
        surviving_area_frac=1.0,
        rupture_step_reached=-1,
        fully_separated=False,
        post_sep_coast_mm=0.0,
    )
    for tow in cfrp_plan.tows:
        if tow.delam_tier == 2:
            flap_half = "upper" if tow.delam_root_sign > 0 else "lower"
            z_root = (
                min(58.0, tow.z_break_mm + cfrp_spec.failure_post.debond_length_mm)
                if flap_half == "upper"
                else max(-58.0, tow.z_break_mm - cfrp_spec.failure_post.debond_length_mm)
            )
            probe = np.array([[0.0, 0.0, z_root], [0.0, 0.0, tow.z_break_mm]], dtype=np.float64)
            rot_pts, _ = evaluate_rigid_cfrp_tow_coords(cfrp_spec, tow, probe, flap_half, zero_strain_delam_fr)
            rest_arm_len = abs(tow.z_break_mm - z_root)
            rot_arm_len = float(np.linalg.norm(rot_pts[1] - rot_pts[0]))
            assert rot_arm_len == pytest.approx(rest_arm_len, abs=1e-11)


@pytest.mark.blender
@pytest.mark.skipif(not BLENDER_BIN.is_file(), reason="Blender 5.2.1 binary not installed")
def test_blender_single_column_cantilever_and_clevis_pin_studio_objects():
    # BLOCK #10: Verify single-column cantilever & clevis-pin grip asset IDs assemble distinct Blender 3D objects
    repo_root = Path(__file__).resolve().parents[1]
    expr = (
        "import json, sys; "
        f"sys.path.insert(0, {str(repo_root)!r}); "
        "from pipeline import load_composition; "
        "from pipeline.studios import build_isolated_studio, clear_blender_scene; "
        "spec = load_composition('t1a_metal_ductile_fea', overrides={'apparatus_clamp': {"
        "'machine_type': '单柱装置', 'grip_type': '销轴连接楔夹', "
        "'machine_asset_id': 'train_single_col_cantilever', 'grip_asset_id': 'train_clevis_pin_grip'}}); "
        "sc = clear_blender_scene(); "
        "build_isolated_studio(sc, spec); "
        "names = sorted(o.name for o in sc.objects); "
        "assert 'Train_SingleCantileverCol' in names and 'Train_Col_L' not in names, names; "
        "assert 'Train_LowerGrip_ClevisPin' in names and not any('Bolt' in n for n in names), names; "
        "print('STUDIO_ASSET_CHECK_OK')"
    )
    proc = subprocess.run(
        [str(BLENDER_BIN), "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", expr],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0 and "STUDIO_ASSET_CHECK_OK" in proc.stdout, proc.stderr
