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
from pipeline.fracture_rb.bullet_fracture import (
    compute_clamped_cfrp_upper_jaw_disp_mm,
    evaluate_rigid_cfrp_tow_coords,
)
from pipeline.fracture_rb.energy_budget import (
    build_rigid_burst_plan,
    compute_releasable_strain_energy_J,
    tow_grid_partitions,
)
from pipeline.renderer.blender_runner import (
    compute_post_fracture_gauge_z_mm,
    resolve_preserved_mp4_binding,
)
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


def test_round2_small_delam_drop_and_20step_rupture_and_invalid_tow_budget(tmp_path: Path):
    # Round-2 #1: 4% (and 1% minimum) first-stage stiffness_drop_frac recovers both delamination onset frames cleanly
    base_cfrp = load_composition("t1b_anom_cfrp_delam")
    st0_small = replace(base_cfrp.failure_post.delam_stages[0], stiffness_drop_frac=0.04)
    st1 = base_cfrp.failure_post.delam_stages[1]
    small_delam_spec = replace(
        base_cfrp,
        sample_id="t1b_cfrp_small_delam_04",
        failure_post=replace(base_cfrp.failure_post, delam_stages=(st0_small, st1)),
    )
    validate_sample(small_delam_spec)
    small_pkg = solve_trajectory(small_delam_spec, tmp_path, plot_checkup=False)
    small_rec = reconstruct_cfrp_from_csv(small_pkg.csv_path, small_delam_spec)
    assert small_rec["delam_drop_frames"] == [319, 364]

    st0_min = replace(base_cfrp.failure_post.delam_stages[0], stiffness_drop_frac=0.01)
    min_delam_spec = replace(
        base_cfrp,
        sample_id="t1b_cfrp_min_delam_01",
        failure_post=replace(base_cfrp.failure_post, delam_stages=(st0_min, st1)),
    )
    min_pkg = solve_trajectory(min_delam_spec, tmp_path, plot_checkup=False)
    min_rec = reconstruct_cfrp_from_csv(min_pkg.csv_path, min_delam_spec)
    assert min_rec["delam_drop_frames"] == [319, 364]

    # Round-2 #2a: 20-tow / 20-step rupture starts at exact F392 (zero 4-frame lag) and matches curve surviving area frame-by-frame
    step20_spec = replace(
        base_cfrp,
        sample_id="t1b_cfrp_20step",
        failure_post=replace(base_cfrp.failure_post, progression_frames=20),
    )
    validate_sample(step20_spec)
    step20_pkg = solve_trajectory(step20_spec, tmp_path, plot_checkup=False)
    verify_trajectory_physics(step20_pkg)
    step20_rec = reconstruct_cfrp_from_csv(step20_pkg.csv_path, step20_spec)
    assert step20_rec["tear_start_frame"] == 392
    assert step20_rec["full_sep_frame"] == 411
    step20_rows = load_curve_csv_rows(step20_pkg.csv_path)
    step20_plan = build_rigid_burst_plan(
        step20_spec,
        step20_rows,
        delam_drop_frames=step20_rec["delam_drop_frames"],
        tear_start_frame=step20_rec["tear_start_frame"],
        full_sep_frame=step20_rec["full_sep_frame"],
    )
    for f_idx in range(392, 412):
        fr = step20_rec["frames"][f_idx]
        unsnapped_area = sum(t.area_frac for t in step20_plan.tows if fr.rupture_step_reached < t.snap_step_order)
        assert unsnapped_area == pytest.approx(fr.surviving_area_frac, abs=1e-4)
        if f_idx < 411:
            assert unsnapped_area > 0.0
        else:
            assert unsnapped_area == 0.0

    # Round-2 #2b: progression_frames > nx_tows * ny_tows (e.g., 2x2 = 4 tows with 5 steps) rejected before & inside partitioner
    invalid_2x2_5step = replace(
        base_cfrp,
        sample_id="t1b_cfrp_2x2_5step",
        material_specimen=replace(base_cfrp.material_specimen, tow_grid=(2, 2)),
        failure_post=replace(base_cfrp.failure_post, progression_frames=5),
    )
    with pytest.raises(ValidationError, match="cannot exceed total tow count"):
        validate_sample(invalid_2x2_5step)
    with pytest.raises(ValueError, match="exceeds total tow count"):
        tow_grid_partitions(2, 2, 900000103, progression_frames=5)


def test_round2_track2_coasting_tow_seed_parity_and_rejected_overrides(tmp_path: Path):
    # Round-2 #3: Verify Track 2 honors coasting_disp_mm=20.0, preserves exact per-step tow surviving area across seeds,
    # and rejects un-solvable physical overrides (e.g. stiffness_drop_frac or site_coord_mm).
    basis_spec = compose_sample(
        sample_id="t1a_cfrp_basis_r2",
        title_zh="Track 1A CFRP Basis R2",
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
    solve_trajectory(basis_spec, tmp_path, plot_checkup=False)

    t2_spec = compose_sample(
        sample_id="vtrain_cfrp_coast20_r2",
        title_zh="Track 2 CFRP Coast 20mm",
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
            "basis_trajectory_id": "t1a_cfrp_basis_r2",
        },
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="track2_workbench_fast",
        overrides={"failure_post": {"coasting_disp_mm": 20.0}},
    )
    t2_pkg = solve_trajectory(t2_spec, tmp_path, plot_checkup=False)
    verify_trajectory_physics(t2_pkg)
    t2_rows = load_curve_csv_rows(t2_pkg.csv_path)
    # G4 = 24.0s * 30fps = F720 -> end stroke must equal requested 20.0 mm (not basis 14.5 mm!)
    assert (t2_rows[-1]["crosshead_disp_mm"] - t2_rows[720]["crosshead_disp_mm"]) == pytest.approx(20.0, abs=1e-5)

    # Surviving tow area at F718 (step 0) must match basis seed 700000055 (~0.3657), not target seed 200000055 (~0.3795)
    t2_rec = reconstruct_cfrp_from_csv(t2_pkg.csv_path, t2_pkg.populated_spec)
    t2_plan = build_rigid_burst_plan(
        t2_pkg.populated_spec,
        t2_rows,
        delam_drop_frames=t2_rec["delam_drop_frames"],
        tear_start_frame=t2_rec["tear_start_frame"],
        full_sep_frame=t2_rec["full_sep_frame"],
    )
    for f_idx in (718, 719, 720):
        fr = t2_rec["frames"][f_idx]
        unsnapped_area = sum(t.area_frac for t in t2_plan.tows if fr.rupture_step_reached < t.snap_step_order)
        assert unsnapped_area == pytest.approx(fr.surviving_area_frac, abs=1e-4)

    # merge_render_spec succeeds with un-remapped preset request, but rejects stiffness_drop_frac override (Round-2 #4b)
    merged_ok = merge_render_spec(t2_spec, t2_pkg)
    assert merged_ok.loading_timeline.basis_physics_seed == 700000055
    bad_stage0 = replace(t2_spec.failure_post.delam_stages[0], stiffness_drop_frac=0.25)
    bad_t2_req = replace(
        t2_spec,
        failure_post=replace(t2_spec.failure_post, delam_stages=(bad_stage0, t2_spec.failure_post.delam_stages[1])),
    )
    with pytest.raises(ValidationError, match="re-run `solve`"):
        merge_render_spec(bad_t2_req, t2_pkg)
    with pytest.raises(ValidationError, match="stiffness_drop_frac"):
        solve_trajectory(bad_t2_req, tmp_path, plot_checkup=False)


def test_round2_cli_spec_json_overrides_timeline_failclosed_sync_and_preview_hash(tmp_path: Path, monkeypatch):
    # Round-2 #5: build_downstream_timeline_entry must fail closed when csv_rows is omitted on localized ductile metal
    pts = [round(i / 30.0, 6) for i in range(600)]
    ductile_spec = load_composition("t1a_metal_ductile_fea").with_measured_deformation(
        MeasuredDeformation(
            gauge_stretch_ratio=0.25,
            strain_distribution="局部集中",
            min_neck_area_ratio=0.44,
            neck_zone_width_mm=10.0,
            neck_center_z_mm=0.0,
        )
    )
    with pytest.raises(ValueError, match="csv_rows is required"):
        build_downstream_timeline_entry(ductile_spec, pts)

    # Round-2 #4a, #6, #7: --spec-json + --overrides propagation, FPS rejection, preview hash preservation, and sync-video overwrite
    spec = load_composition("t1b_anom_unclamped_slip")
    spec_file = tmp_path / "slip_recipe.json"
    spec.to_json(spec_file)
    pkg = solve_trajectory(spec, tmp_path, plot_checkup=False)

    repo_root = Path(__file__).resolve().parents[1]
    fake_blender = tmp_path / "fake_blender_r2.py"
    fake_blender.write_text(
        f"#!{sys.executable}\n"
        f"import json, sys; sys.path.insert(0, {str(repo_root)!r})\n"
        "from pathlib import Path\n"
        "from pipeline.blocks.definitions import ComposedSampleSpec\n"
        "from pipeline.renderer.blender_runner import resolve_preserved_mp4_binding\n"
        "from pipeline.trajectories.package import compute_spec_digest, compute_trajectory_digest, load_trajectory_package, sha256_file\n"
        "argv = sys.argv[sys.argv.index('--') + 1:]\n"
        "spec_p = Path(argv[argv.index('--spec-json') + 1])\n"
        "out_d = Path(argv[argv.index('--out-dir') + 1])\n"
        "is_vid = '--video' in argv\n"
        "s_obj = ComposedSampleSpec.from_json(spec_p)\n"
        "pkg = load_trajectory_package(out_d, s_obj.sample_id)\n"
        "vis = out_d / 'visual_checkups' / s_obj.sample_id\n"
        "vis.mkdir(parents=True, exist_ok=True)\n"
        "t_sha = compute_trajectory_digest(pkg)\n"
        "s_sha = compute_spec_digest(s_obj)\n"
        "if is_vid:\n"
        "    mp4 = out_d / 'videos' / f'{s_obj.sample_id}.mp4'\n"
        "    mp4.parent.mkdir(parents=True, exist_ok=True)\n"
        "    w, h = s_obj.studio_camera_imaging.resolution\n"
        "    mp4.write_text(json.dumps({'w': w, 'h': h, 'n': s_obj.total_frames}), encoding='utf-8')\n"
        "    mp4_path, mp4_sha = str(mp4), sha256_file(mp4)\n"
        "else:\n"
        "    mp4_path, mp4_sha = resolve_preserved_mp4_binding(vis, out_d, s_obj.sample_id, t_sha, s_sha)\n"
        "rep = {'sample_id': s_obj.sample_id, 'mp4_path': mp4_path, 'mp4_sha256': mp4_sha, "
        "'trajectory_sha256': t_sha, 'render_spec_sha256': s_sha}\n"
        "(vis / 'render_report.json').write_text(json.dumps(rep), encoding='utf-8')\n",
        encoding="utf-8",
    )
    fake_blender.chmod(0o755)
    monkeypatch.setattr("pipeline.cli.BLENDER_BIN", fake_blender)

    def fake_probe(mp4_p: Path):
        meta = json.loads(mp4_p.read_text(encoding="utf-8"))
        n = int(meta["n"])
        pts_t = [round(i / 30.0, 6) for i in range(n)]
        return {
            "codec_name": "h264",
            "width": int(meta["w"]),
            "height": int(meta["h"]),
            "pix_fmt": "yuv420p",
            "nb_frames": n,
            "pts_first": pts_t[0],
            "pts_last": pts_t[-1],
            "pts_table": pts_t,
        }

    sync_calls: list[tuple[int, int]] = []

    def fake_compose_sync(eff_spec, pure_p, csv_p, out_sync_p, *, decoded_strip_jpg=None):
        w, h = eff_spec.studio_camera_imaging.resolution
        sync_calls.append((w + 640, h))
        out_sync_p.parent.mkdir(parents=True, exist_ok=True)
        out_sync_p.write_text(json.dumps({"w": w + 640, "h": h, "n": eff_spec.total_frames}), encoding="utf-8")
        return {"width": w + 640, "height": h}

    monkeypatch.setattr("pipeline.renderer.verify.probe_mp4_stream", fake_probe)
    monkeypatch.setattr("pipeline.cli.compose_sync_verification_video", fake_compose_sync)

    # 1. Initial 960x720 render --video -> render (preview) -> sync-video (Round-2 #7)
    cli_main(["render", "--spec-json", str(spec_file), "--out-dir", str(tmp_path), "--video"])
    cli_main(["render", "--spec-json", str(spec_file), "--out-dir", str(tmp_path)])
    cli_main(["sync-video", "--spec-json", str(spec_file), "--out-dir", str(tmp_path)])
    assert sync_calls == [(1600, 720)]

    # 2. --spec-json + FPS override without re-solve must fail with ValidationError (Round-2 #4a)
    with pytest.raises(ValidationError, match="re-run `solve`"):
        cli_main(
            [
                "render",
                "--spec-json",
                str(spec_file),
                "--out-dir",
                str(tmp_path),
                "--overrides",
                '{"studio_camera_imaging":{"resolution":[640,480],"fps":24}}',
            ]
        )

    # 3. Re-render at 640x480 with --spec-json + --overrides while 1600x720 sync MP4 still sits on disk -> sync-video must succeed! (Round-2 #4a & #6)
    ovr_640 = '{"studio_camera_imaging":{"resolution":[640,480]}}'
    cli_main(["render", "--spec-json", str(spec_file), "--out-dir", str(tmp_path), "--overrides", ovr_640, "--video"])
    cli_main(["sync-video", "--spec-json", str(spec_file), "--out-dir", str(tmp_path), "--overrides", ovr_640])
    assert sync_calls == [(1600, 720), (1280, 480)]


def test_round2_asymmetric_gauge_remnant_attachment_and_so3_finite_width_ply_rigidity(tmp_path: Path):
    # Round-2 #8: Both gauge lines at [5.0, 45.0] above z_site=0.0 belong to upper remnant and keep constant 40.0 mm spacing
    z0_pre, z1_pre = compute_post_fracture_gauge_z_mm((5.0, 45.0), (5.0, 45.0), 0.0, 0.0)
    z0_post, z1_post = compute_post_fracture_gauge_z_mm((5.0, 45.0), (5.0, 45.0), 0.0, 6.5)
    assert (z0_pre, z1_pre) == pytest.approx((5.0, 45.0))
    assert (z0_post, z1_post) == pytest.approx((11.5, 51.5))
    assert (z1_post - z0_post) == pytest.approx(40.0, abs=1e-12)

    # Round-2 #9: Finite-width delaminated ply under live strain & wedge opening preserves all 3D diagonals and 90-deg dot products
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
    fr_open = cfrp_rec["frames"][380]  # Stage 2 open under actual strain
    fr_closed = replace(fr_open, active_delam_stage=0, wedge_open_frac=0.0)
    w_mm = cfrp_spec.material_specimen.width_mm
    t_mm = cfrp_spec.material_specimen.thickness_mm or w_mm
    half_l = 0.5 * cfrp_spec.material_specimen.free_length_mm

    checked_tows = 0
    for tow in cfrp_plan.tows:
        if tow.delam_tier > 0:
            flap_half = "upper" if tow.delam_root_sign > 0 else "lower"
            z_root = (
                min(half_l - 2.0, tow.z_break_mm + cfrp_spec.failure_post.debond_length_mm)
                if flap_half == "upper"
                else max(-half_l + 2.0, tow.z_break_mm - cfrp_spec.failure_post.debond_length_mm)
            )
            x0, x1 = -0.5 * w_mm + tow.x0_frac * w_mm, -0.5 * w_mm + tow.x1_frac * w_mm
            y0, y1 = -0.5 * t_mm + tow.y0_frac * t_mm, -0.5 * t_mm + tow.y1_frac * t_mm
            corners = np.array(
                [
                    [x0, y0, z_root],          # H0: hinge corner
                    [x0, y0, tow.z_break_mm],  # T0: same-side tip corner
                    [x1, y0, tow.z_break_mm],  # T1: width-adjacent tip corner
                    [x1, y1, tow.z_break_mm],  # T2: opposite 3D tip corner
                ],
                dtype=np.float64,
            )
            fr_tier_closed = replace(fr_open, active_delam_stage=tow.delam_tier, wedge_open_frac=0.0)
            pts_closed, _ = evaluate_rigid_cfrp_tow_coords(cfrp_spec, tow, corners, flap_half, fr_tier_closed)
            pts_open, _ = evaluate_rigid_cfrp_tow_coords(cfrp_spec, tow, corners, flap_half, fr_open)
            # Ensure tip genuinely rotated open relative to un-hinged reference
            assert float(np.linalg.norm(pts_open[1] - pts_closed[1])) > 0.5

            # All pairwise distances (including 2D face diagonal H0-T1 and 3D space diagonal H0-T2) must match!
            for i_a in range(4):
                for i_b in range(i_a + 1, 4):
                    d_closed = float(np.linalg.norm(pts_closed[i_b] - pts_closed[i_a]))
                    d_open = float(np.linalg.norm(pts_open[i_b] - pts_open[i_a]))
                    assert d_open == pytest.approx(d_closed, abs=1e-10)

            # Orthogonal edges (T0 - H0) vs (T1 - T0) and (T0 - H0) vs (T2 - T1) must stay 90 deg (dot == 0.0)!
            axial_vec = pts_open[1] - pts_open[0]
            width_vec = pts_open[2] - pts_open[1]
            thick_vec = pts_open[3] - pts_open[2]
            assert float(np.dot(axial_vec, width_vec)) == pytest.approx(0.0, abs=1e-10)
            assert float(np.dot(axial_vec, thick_vec)) == pytest.approx(0.0, abs=1e-10)
            checked_tows += 1
    assert checked_tows >= 8


def test_cloud_codex_tier_open_jaw_compliance_fea_cutoff_spatial_zs_and_deferred_guards(tmp_path: Path):
    base_cfrp = load_composition("t1b_anom_cfrp_delam")

    # 1. Close-spacing 2-stage delamination (0.15s = 4.5 frames apart) recovers both drops; <3 frames rejected
    st0, st1 = base_cfrp.failure_post.delam_stages
    close_ok = replace(
        base_cfrp,
        sample_id="t1b_cfrp_close_delam_ok",
        failure_post=replace(base_cfrp.failure_post, delam_stages=(st0, replace(st1, trigger_s=st0.trigger_s + 0.15))),
    )
    validate_sample(close_ok)
    close_pkg = solve_trajectory(close_ok, tmp_path, plot_checkup=False)
    close_rec = reconstruct_cfrp_from_csv(close_pkg.csv_path, close_ok)
    assert close_rec["delam_drop_frames"] == [319, 323]

    too_close = replace(
        base_cfrp,
        failure_post=replace(base_cfrp.failure_post, delam_stages=(st0, replace(st1, trigger_s=st0.trigger_s + 0.03))),
    )
    with pytest.raises(ValidationError, match=">= 3 frames"):
        validate_sample(too_close)

    # 2. Tier-1 delaminated flaps remain 100% open (no 50% re-close glitch) on the first frame of Stage 2 (F364)
    cfrp_pkg = solve_trajectory(base_cfrp, tmp_path, plot_checkup=False)
    cfrp_rec = reconstruct_cfrp_from_csv(cfrp_pkg.csv_path, base_cfrp)
    cfrp_plan = build_rigid_burst_plan(
        base_cfrp,
        load_curve_csv_rows(cfrp_pkg.csv_path),
        delam_drop_frames=cfrp_rec["delam_drop_frames"],
        tear_start_frame=cfrp_rec["tear_start_frame"],
        full_sep_frame=cfrp_rec["full_sep_frame"],
    )
    tier1_tow = next(t for t in cfrp_plan.tows if t.delam_tier == 1)
    flap_half = "upper" if tier1_tow.delam_root_sign > 0 else "lower"
    probe_tip = np.array([[0.0, 0.0, tier1_tow.z_break_mm]], dtype=np.float64)
    pt_363, _ = evaluate_rigid_cfrp_tow_coords(base_cfrp, tier1_tow, probe_tip, flap_half, cfrp_rec["frames"][363])
    pt_364, _ = evaluate_rigid_cfrp_tow_coords(base_cfrp, tier1_tow, probe_tip, flap_half, cfrp_rec["frames"][364])
    assert abs(float(pt_364[0, 0]) - float(pt_363[0, 0])) < 0.05  # stays fully open instead of halving lateral offset

    # 3. Clamped CFRP jaw displacement excludes machine compliance (zero relative slip even at K_m = 1.1 kN/mm)
    soft_frame_cfrp = replace(
        base_cfrp,
        sample_id="t1b_cfrp_soft_km",
        apparatus_clamp=replace(base_cfrp.apparatus_clamp, machine_stiffness_kN_per_mm=1.1),
    )
    soft_pkg = solve_trajectory(soft_frame_cfrp, tmp_path, plot_checkup=False)
    soft_rec = reconstruct_cfrp_from_csv(soft_pkg.csv_path, soft_frame_cfrp)
    fr_pre_tear = soft_rec["frames"][408]
    assert fr_pre_tear.crosshead_disp_mm > 30.0  # large load-frame compliance
    jaw_disp = compute_clamped_cfrp_upper_jaw_disp_mm(
        fr_pre_tear, soft_frame_cfrp.material_specimen.free_length_mm, soft_frame_cfrp.material_specimen.poisson_ratio
    )
    half_l = 0.5 * soft_frame_cfrp.material_specimen.free_length_mm
    core_tow = next(t for t in cfrp_plan.tows if t.delam_tier == 0)
    upper_tab_pt, _ = evaluate_rigid_cfrp_tow_coords(
        soft_frame_cfrp, core_tow, np.array([[0.0, 0.0, half_l + 10.0]]), "lower", fr_pre_tear
    )
    # Relative slip between upper embedded coupon tab and clamped jaw must be identically 0.0 mm!
    assert (float(upper_tab_pt[0, 2]) - (half_l + 10.0)) == pytest.approx(jaw_disp, abs=1e-9)

    # 4. Spatial `zs` array with len(zs) == b_total (600) is NOT time-warped to 1350 during Track 2 remapping
    from pipeline.trajectories.package import TrajectoryPackage, write_curve_csv

    b_spec = load_composition("t1a_metal_ductile_fea").with_measured_deformation(
        MeasuredDeformation(0.25, "局部集中", 0.44, 10.0, 0.0)
    )
    b_csv = tmp_path / "curves" / "t1a_metal_ductile_fea.csv"
    b_npz = tmp_path / "trajectories" / "t1a_metal_ductile_fea_field.npz"
    b_meta = tmp_path / "curves" / "t1a_metal_ductile_fea_meta.json"
    b_rows = [
        {
            "frame_idx": i,
            "time_sec": round(i / 30.0, 6),
            "crosshead_disp_mm": min(25.0, 0.05 * i),
            "gauge_elong_mm": min(12.0, 0.025 * i),
            "extensometer_strain": min(0.24, 0.0005 * i),
            "min_area_ratio": 0.80,
            "local_neck_ratio": 0.80,
            "load_kN": 14.0 if (18 <= i < 435) else 0.0,
            "eng_stress_MPa": (14000.0 / 37.5) if (18 <= i < 435) else 0.0,
            "true_strain": 0.22,
            "true_stress_MPa": 460.0 if (18 <= i < 435) else 0.0,
            "nominal_load_norm": 1.0 if (18 <= i < 435) else 0.0,
            "curve_regime": "necking" if i < 435 else "unloaded",
        }
        for i in range(600)
    ]
    write_curve_csv(b_csv, b_rows)
    b_npz.parent.mkdir(parents=True, exist_ok=True)
    spatial_zs_600 = np.linspace(0.0, 55.0, 600, dtype=np.float64)  # exact same length 600 as b_total!
    np.savez_compressed(
        b_npz,
        solver_kind=np.array("calculix_3d"),
        zs=spatial_zs_600,
        frame_fea_s=np.array([float(i) if i < 435 else -1.0 for i in range(600)], dtype=np.float64),
        frame_coast_mm=np.zeros(600, dtype=np.float64),
    )
    b_meta.write_text(
        json.dumps(
            {"sample_id": "t1a_metal_ductile_fea", "provenance": "calculix_3d_fea_direct", "populated_spec": b_spec.to_dict(), "summary": {}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    fake_basis_pkg = TrajectoryPackage("t1a_metal_ductile_fea", "calculix_3d_fea_direct", b_spec, b_csv, b_npz, b_meta, None, {})
    t2_metal = load_composition("vtrain_track2_metal_ductile_45s")
    remapped_pkg = remap_basis_trajectory(t2_metal, fake_basis_pkg, tmp_path, plot_checkup=False)
    rem_npz = dict(np.load(remapped_pkg.npz_path, allow_pickle=False))
    assert len(rem_npz["frame_fea_s"]) == 1350
    assert len(rem_npz["zs"]) == 600 and np.allclose(rem_npz["zs"], spatial_zs_600)

    # 5. Deferred Milestone 2 motion_mode, load_axis, occlusion, defocus, and unreachable FEA failure_true_strain fail closed
    with pytest.raises(ValidationError, match="motion_mode"):
        load_composition("t1a_metal_ductile_fea", overrides={"apparatus_clamp": {"motion_mode": "双向对拉"}})
    with pytest.raises(ValidationError, match="occlusion"):
        load_composition("t1a_metal_ductile_fea", overrides={"studio_camera_imaging": {"occlusion": "关键断口遮挡"}})
    with pytest.raises(ValidationError, match="defocus_radius_px"):
        load_composition("t1a_metal_ductile_fea", overrides={"studio_camera_imaging": {"defocus_radius_px": 12.0}})

    # Unreachable failure_true_strain=2.40 against cached synthetic .frd (max true strain ~0.95) must raise ValueError
    import hashlib

    high_et_spec = replace(
        load_composition("t1a_metal_ductile_fea", overrides={"material_specimen": {"failure_true_strain": 2.40}}),
        sample_id="t1a_metal_unreachable_et",
    )
    mesh_h = build_c3d8i_octant_mesh(high_et_spec)
    inp_h = build_calculix_inp_text(high_et_spec, mesh_h)
    fea_d = tmp_path / "fea"
    fea_d.mkdir(parents=True, exist_ok=True)
    (fea_d / f"{high_et_spec.sample_id}.inp.sha256").write_text(hashlib.sha256(inp_h.encode("utf-8")).hexdigest() + "\n")
    n_n = len(mesh_h["rest_xyz"])
    frd_l = ["    1C", "  100CL  101 1.00000E+00        2                     1", " -4  DISP        4    1"]
    for nid_1b in range(1, n_n + 1):
        x, y, z = mesh_h["rest_xyz"][nid_1b - 1]
        frd_l.append(f" -1{nid_1b:10d}{-0.10 * x:12.5E}{-0.10 * y:12.5E}{2.0 * z / 55.0:12.5E}")
    frd_l.append(" -3")
    (fea_d / f"{high_et_spec.sample_id}.frd").write_text("\n".join(frd_l) + "\n")
    (fea_d / f"{high_et_spec.sample_id}.dat").write_text(
        " total force (fx,fy,fz) for set TOP and time  1.000000E+00\n  0.0E+00  0.0E+00  3.200000E+03\n"
    )
    with pytest.raises(ValueError, match="below configured failure_true_strain"):
        solve_calculix_3d(high_et_spec, tmp_path, force_rerun=False, plot_checkup=False)


def test_round3_early_15s_delam_compressed_track2_stage_spacing_and_seed_quarantine(tmp_path: Path):
    base_cfrp = load_composition("t1b_anom_cfrp_delam")
    st0, st1 = base_cfrp.failure_post.delam_stages

    # 1. Early delamination at 1.5s (F45 -> F46 drop at ~8.49% peak load) detected for both 9.5% and 4% drop;
    #    bidirectional check: removing stage 1 detects ONLY [364].
    for drop_val, sid in ((0.095, "t1b_early_095"), (0.04, "t1b_early_040")):
        early_spec = replace(
            base_cfrp,
            sample_id=sid,
            loading_timeline=replace(base_cfrp.loading_timeline, first_event_s=1.5),
            failure_post=replace(
                base_cfrp.failure_post,
                delam_stages=(replace(st0, trigger_s=1.5, stiffness_drop_frac=drop_val), st1),
            ),
        )
        validate_sample(early_spec)
        early_pkg = solve_trajectory(early_spec, tmp_path, plot_checkup=False)
        early_rec = reconstruct_cfrp_from_csv(early_pkg.csv_path, early_spec)
        assert early_rec["delam_drop_frames"] == [46, 364]

    single_stage_spec = replace(
        base_cfrp,
        sample_id="t1b_single_364",
        loading_timeline=replace(base_cfrp.loading_timeline, first_event_s=12.1),
        failure_post=replace(base_cfrp.failure_post, delam_stages=(st1,)),
    )
    single_pkg = solve_trajectory(single_stage_spec, tmp_path, plot_checkup=False)
    single_rec = reconstruct_cfrp_from_csv(single_pkg.csv_path, single_stage_spec)
    assert single_rec["delam_drop_frames"] == [364]

    # 2. Track 2 compressing 10.6s/10.7s basis stages into 8.5s separation preserves >=3-frame stage gap & reconstructs both;
    #    impossibly short Track 2 window fails BEFORE writing CSV/NPZ/meta files!
    b_close = compose_sample(
        sample_id="t1a_cfrp_106_107",
        title_zh="1A Close Delam Basis",
        track="1A",
        archetype="A07",
        seed=200000077,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="train_dual_col_bolted_clamped",
        loading_timeline="t1b_cfrp_delam_burst_20s",
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="train_eevee_industrial_slate",
        overrides={
            "studio_camera_imaging": {"surface_finish": "单向/编织碳纤"},
            "failure_post": {
                "delam_stages": [
                    {**st0.__dict__, "trigger_s": 10.6},
                    {**st1.__dict__, "trigger_s": 10.7},
                ]
            },
        },
    )
    solve_trajectory(b_close, tmp_path, plot_checkup=False)

    t2_compressed = compose_sample(
        sample_id="vtrain_cfrp_85s_compressed",
        title_zh="Track 2 Compressed 8.5s",
        track="2",
        archetype="A07",
        seed=200000088,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="train_dual_col_bolted_clamped",
        loading_timeline={
            "preset_id": "t2_short",
            "displacement_profile": "近似匀速",
            "duration_s": 12.0,
            "load_start_s": 0.6,
            "first_event_s": 6.4,
            "final_separation_s": 8.5,
            "post_observe_s": 3.5,
            "solver_backend": "basis_remap",
            "measured_deformation": {},
            "basis_trajectory_id": "t1a_cfrp_106_107",
        },
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="track2_workbench_fast",
        overrides={
            "failure_post": {
                "delam_stages": [
                    {**st0.__dict__, "trigger_s": 6.4},
                    {**st1.__dict__, "trigger_s": 6.6},
                ]
            }
        },
    )
    t2_comp_pkg = solve_trajectory(t2_compressed, tmp_path, plot_checkup=False)
    verify_trajectory_physics(t2_comp_pkg)
    assert t2_comp_pkg.populated_spec.loading_timeline.basis_physics_seed == 200000077
    rem_trigs = [st.trigger_s for st in t2_comp_pkg.populated_spec.failure_post.delam_stages]
    assert rem_trigs[1] - rem_trigs[0] >= 3.0 / 30.0 - 1e-9
    t2_comp_rec = reconstruct_cfrp_from_csv(t2_comp_pkg.csv_path, t2_comp_pkg.populated_spec)
    assert len(t2_comp_rec["delam_drop_frames"]) == 2

    # Exact 3-frame boundary [F30, F33] at 24fps succeeds (cutoff 33.52 -> F33 legal, reconstructs [31, 34])
    t2_exact_fit_24fps = replace(
        t2_compressed,
        sample_id="vtrain_cfrp_exact_fit_f30_f33",
        studio_camera_imaging=replace(t2_compressed.studio_camera_imaging, fps=24),
        loading_timeline=replace(
            t2_compressed.loading_timeline,
            duration_s=5.5,
            load_start_s=1.0,
            first_event_s=1.26,
            final_separation_s=1.68,
            post_observe_s=3.82,
        ),
        failure_post=replace(
            t2_compressed.failure_post,
            delam_stages=(
                replace(st0, trigger_s=1.255),
                replace(st1, trigger_s=1.385),
            ),
        ),
    )
    validate_sample(t2_exact_fit_24fps)
    fit_pkg = solve_trajectory(t2_exact_fit_24fps, tmp_path, plot_checkup=False)
    verify_trajectory_physics(fit_pkg)
    fit_rec = reconstruct_cfrp_from_csv(fit_pkg.csv_path, fit_pkg.populated_spec)
    assert fit_rec["delam_drop_frames"] == [31, 34]

    # Exact integer-frame cutoff at 25fps (9.0s - 2/25 - 0.2 = 8.72s == F218) steps back to F217 and reconstructs [175, 218]
    b_25 = compose_sample(
        sample_id="t1a_cfrp_106_134",
        title_zh="1A Late Second Stage Basis",
        track="1A",
        archetype="A07",
        seed=700000077,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="train_dual_col_bolted_clamped",
        loading_timeline="t1b_cfrp_delam_burst_20s",
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="train_eevee_industrial_slate",
        overrides={
            "studio_camera_imaging": {"surface_finish": "单向/编织碳纤"},
            "failure_post": {
                "delam_stages": [
                    {**st0.__dict__, "trigger_s": 10.6},
                    {**st1.__dict__, "trigger_s": 13.4},
                ]
            },
        },
    )
    solve_trajectory(b_25, tmp_path, plot_checkup=False)

    t2_25fps_9s = compose_sample(
        sample_id="vtrain_cfrp_25fps_9s_int_cutoff",
        title_zh="Track 2 25fps Integer Cutoff",
        track="2",
        archetype="A07",
        seed=200000091,
        material_specimen="t700_cfrp_laminate_20tow",
        apparatus_clamp="train_dual_col_bolted_clamped",
        loading_timeline={
            "preset_id": "t2_25fps",
            "displacement_profile": "近似匀速",
            "duration_s": 12.0,
            "load_start_s": 0.6,
            "first_event_s": 6.4,
            "final_separation_s": 9.0,
            "post_observe_s": 3.0,
            "solver_backend": "basis_remap",
            "measured_deformation": {},
            "basis_trajectory_id": "t1a_cfrp_106_134",
        },
        failure_post="cfrp_rigid_wedge_bullet_burst",
        studio_camera_imaging="track2_workbench_fast",
        overrides={
            "studio_camera_imaging": {"fps": 25},
            "failure_post": {
                "delam_stages": [
                    {**st0.__dict__, "trigger_s": 6.4},
                    {**st1.__dict__, "trigger_s": 8.6},
                ]
            },
        },
    )
    pkg_25 = solve_trajectory(t2_25fps_9s, tmp_path, plot_checkup=False)
    verify_trajectory_physics(pkg_25)
    assert [round(st.trigger_s * 25) for st in pkg_25.populated_spec.failure_post.delam_stages] == [174, 217]
    rec_25 = reconstruct_cfrp_from_csv(pkg_25.csv_path, pkg_25.populated_spec)
    assert rec_25["delam_drop_frames"] == [175, 218]

    # Shifting load_start_s to 1.01s pushes min_first_f to F31 (31 + 3 = 34 > 33) -> fails BEFORE writing any files!
    t2_too_tight = replace(
        t2_exact_fit_24fps,
        sample_id="vtrain_cfrp_too_tight_no_files",
        loading_timeline=replace(
            t2_exact_fit_24fps.loading_timeline,
            load_start_s=1.01,
            first_event_s=1.26,
        ),
        failure_post=replace(
            t2_exact_fit_24fps.failure_post,
            delam_stages=(
                replace(st0, trigger_s=1.26),
                replace(st1, trigger_s=1.39),
            ),
        ),
    )
    validate_sample(t2_too_tight)
    with pytest.raises(ValidationError, match="too short"):
        solve_trajectory(t2_too_tight, tmp_path, plot_checkup=False)
    assert not (tmp_path / "curves" / "vtrain_cfrp_too_tight_no_files.csv").exists()
    assert not (tmp_path / "trajectories" / "vtrain_cfrp_too_tight_no_files_field.npz").exists()

    # 3. Direct 1A/1B or input specs specifying basis_physics_seed (e.g. smuggling Val seed 900000002 into 1A) rejected!
    with pytest.raises(ValidationError, match="basis_physics_seed"):
        compose_sample(
            sample_id="t1a_smuggled_val_seed",
            title_zh="Illegal Val Physics Seed",
            track="1A",
            archetype="A07",
            seed=700000055,
            material_specimen="t700_cfrp_laminate_20tow",
            apparatus_clamp="train_dual_col_bolted_clamped",
            loading_timeline="t1b_cfrp_delam_burst_20s",
            failure_post="cfrp_rigid_wedge_bullet_burst",
            studio_camera_imaging="train_eevee_industrial_slate",
            overrides={
                "studio_camera_imaging": {"surface_finish": "单向/编织碳纤"},
                "loading_timeline": {"basis_physics_seed": 900000002},
            },
        )


@pytest.mark.blender
@pytest.mark.skipif(not BLENDER_BIN.is_file(), reason="Blender 5.2.1 binary not installed")
def test_blender_single_column_cantilever_and_clevis_pin_studio_objects(tmp_path: Path):
    # BLOCK #10 + Round-2 #8: Verify single-column cantilever & clevis-pin grip asset IDs + live Blender asymmetric gauge [5, 45] callback
    repo_root = Path(__file__).resolve().parents[1]
    expr = (
        "import json, sys, numpy as np; "
        f"sys.path.insert(0, {str(repo_root)!r}); "
        "from pathlib import Path; "
        "from pipeline import MeasuredDeformation, load_composition; "
        "from pipeline.renderer.blender_runner import _setup_calculix_ductile_actor; "
        "from pipeline.studios import MM_TO_BU, build_isolated_studio, clear_blender_scene; "
        "from pipeline.trajectories.package import TrajectoryPackage, write_curve_csv; "
        "spec = load_composition('t1a_metal_ductile_fea', overrides={'apparatus_clamp': {"
        "'machine_type': '单柱装置', 'grip_type': '销轴连接楔夹', "
        "'machine_asset_id': 'train_single_col_cantilever', 'grip_asset_id': 'train_clevis_pin_grip'}, "
        "'material_specimen': {'gauge_span_mm': [5.0, 45.0]}}).with_measured_deformation("
        "MeasuredDeformation(0.2, '局部集中', 0.5, 8.0, 0.0)); "
        "sc = clear_blender_scene(); "
        "rig = build_isolated_studio(sc, spec); "
        "names = sorted(o.name for o in sc.objects); "
        "assert 'Train_SingleCantileverCol' in names and 'Train_Col_L' not in names, names; "
        "assert 'Train_LowerGrip_ClevisPin' in names and not any('Bolt' in n for n in names), names; "
        f"td = Path({str(tmp_path)!r}); "
        "npz_p = td / 'asym_field.npz'; csv_p = td / 'asym.csv'; meta_p = td / 'asym_meta.json'; "
        "zs = np.linspace(-55.0, 55.0, 5); zeros_u = np.zeros((5 * 3 * 3, 3), dtype=np.float64); "
        "np.savez_compressed(npz_p, solver_kind=np.array('calculix_3d'), rest_xyz=zeros_u, "
        "step_u=np.stack([zeros_u, zeros_u]), u_post_plastic=zeros_u, "
        "frame_fea_s=np.array([0.0, -1.0]), frame_coast_mm=np.array([0.0, 6.5]), "
        "end_disp_mm=np.array(0.0), nx=np.array(2), ny=np.array(2), nz=np.array(4), iz_gauge=np.array(3), zs=zs); "
        "row0 = {'frame_idx': 0, 'time_sec': 0.0, 'crosshead_disp_mm': 0.0, 'gauge_elong_mm': 0.0, "
        "'extensometer_strain': 0.0, 'min_area_ratio': 1.0, 'local_neck_ratio': 1.0, 'load_kN': 0.0, "
        "'eng_stress_MPa': 0.0, 'true_strain': 0.0, 'true_stress_MPa': 0.0, 'nominal_load_norm': 0.0, 'curve_regime': 'idle'}; "
        "row1 = {**row0, 'frame_idx': 1, 'time_sec': 0.033333, 'crosshead_disp_mm': 6.5, 'curve_regime': 'unloaded'}; "
        "write_curve_csv(csv_p, [row0, row1]); meta_p.write_text('{}', encoding='utf-8'); "
        "pkg = TrajectoryPackage('t1a_metal_ductile_fea', 'test', spec, csv_p, npz_p, meta_p, None, {}); "
        "set_f, _, _ = _setup_calculix_ductile_actor(spec, pkg, rig); "
        "set_f(1); "
        "z_low_mm = sc.objects['GaugeLine_Low'].location.z / MM_TO_BU; "
        "z_high_mm = sc.objects['GaugeLine_High'].location.z / MM_TO_BU; "
        "assert abs(z_low_mm - 11.5) < 1e-5 and abs(z_high_mm - 51.5) < 1e-5, (z_low_mm, z_high_mm); "
        "print('STUDIO_ASSET_CHECK_OK')"
    )
    proc = subprocess.run(
        [str(BLENDER_BIN), "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", expr],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0 and "STUDIO_ASSET_CHECK_OK" in proc.stdout, proc.stderr
