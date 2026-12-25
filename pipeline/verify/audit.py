"""
Upstream physical curve conservation, ffprobe best_effort_timestamp_time media verification,
rigid-fracture Bullet telemetry audit, and downstream DEC-009 SourceTimeline mapper.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.spec.definitions import SampleSpec
from pipeline.spec.geometry import compute_cfrp_tow_break_z_mm
from pipeline.spec.validator import classify_fracture_site_mm, validate_sample
from pipeline.timeline.scheduler import (
    RenderTrajectory,
    SUDDEN_JAW_SPEED_LIMIT_MM_S,
    compute_spec_digest,
    compute_trajectory_digest,
    load_curve_csv_rows,
    sha256_file,
)

SITE_TO_DOWNSTREAM = {
    "标距内": "标距内",
    "标距外非根部": "标距外非根部",
    "夹口根部": "夹持根部",
    "不适用": "无法判断",
}

MATERIAL_TO_DOWNSTREAM = {
    "金属": "金属",
    "高分子": "高分子",
    "复材": "复材",
    "陶瓷": "其他(无机非)",
}


def _verify_slip_release(pkg: RenderTrajectory, rows: list[dict[str, Any]], data) -> None:
    ac = pkg.populated_spec.experiment.apparatus_clamp
    onset = pkg.summary["slip_onset_frame"]
    loss = pkg.summary["unload_frame"]
    clear = pkg.summary["pullout_frame"]
    end = pkg.summary["travel_end_frame"]
    tl = pkg.populated_spec.production.timeline
    recoil = ac.slip_mode == "specimen_recoil"
    if not (0 < onset < loss < clear < end < len(rows) - 1
            and (recoil or end - clear == round(tl.coasting_duration_s * tl.fps))):
        raise AssertionError("Invalid slip release event order")
    jaw, lip, tip = (data[key] for key in ("frame_jaw_disp_mm", "frame_bar_lip_mm", "frame_tip_mm"))
    slip = data["frame_slip_mm"]
    flags = data["frame_is_pulled_out"]
    contact = data["frame_rem_contact_mm"]
    if not all(x.shape == (len(rows),) and np.isfinite(x).all() for x in (jaw, lip, tip, slip, flags, contact)):
        raise AssertionError("Missing or nonfinite slip samples")
    if not np.allclose(jaw - lip, slip, rtol=0, atol=1e-7) or max(slip[:onset]) >= 0.05 or slip[onset] < 0.05:
        raise AssertionError("Incorrect relative slip or onset")
    if recoil:
        release, stop = pkg.summary["release_frame"], pkg.summary["jaw_stop_frame"]
        if not (release == loss - 1 and clear == loss + 1 and stop == clear + 1 and end == stop + 3):
            raise AssertionError("Invalid recoil timing")
        # Freeze the loaded lip in world space. A jaw-only withdrawal must fail.
        if (tip[stop] + ac.embed_length_mm >= jaw[release]
                or tip[release] - tip[end] < ac.embed_length_mm
                or jaw[end] - jaw[release] > 0.05 * ac.embed_length_mm):
            raise AssertionError("Specimen must recoil past the original jaw")
        axis = data["frame_axis_mm"]
        ms = pkg.populated_spec.experiment.material_specimen
        if (axis.shape != (len(rows), 25) or not np.isfinite(axis).all()
                or np.any(axis[:, 0] != 0) or not np.allclose(axis[:, -1], lip)
                or np.min(np.diff(axis, axis=1)) <= -ms.free_length_mm / 24
                or np.any(axis[end:] != axis[end])):
            raise AssertionError("Invalid recoil specimen stations")
        gauge = axis[:, 18] - axis[:, 6]
        if (not np.allclose(gauge, [r["gauge_elong_mm"] for r in rows], atol=1e-6)
                or not np.allclose(gauge / ms.gauge_length_mm, data["frame_eps_uni"], atol=1e-7)
                or not gauge[release] > gauge[loss] > gauge[clear] > gauge[end]
                or abs(gauge[end]) > 0.1 * gauge[release]):
            raise AssertionError("Missing or inconsistent gauge recoil")
    elif ac.slip_mode == "sudden_release":
        if not 2 <= loss - onset <= 4 or max(slip[:loss]) > ac.embed_length_mm * 0.05:
            raise AssertionError("Expected micro-slip and immediate unloading")
        # A visual pacing bound, not a measured machine specification.
        if np.max(np.abs(np.diff(jaw))) * tl.fps > SUDDEN_JAW_SPEED_LIMIT_MM_S:
            raise AssertionError("Excessive sudden-release jaw speed")
        if np.any(np.diff(jaw[clear:end + 1], n=2) >= 0):
            raise AssertionError("Expected smooth braking after exit")
    elif clear - loss != 3 or slip[loss - 1] < ac.embed_length_mm / 2:
        raise AssertionError("Missing progressive slip or rapid exit")
    if rows[loss - 1]["load_kN"] <= 0 or any(r["load_kN"] != 0 for r in rows[loss:]):
        raise AssertionError("Incorrect load drop at release")
    if np.any(contact[:loss] <= 0) or np.any(contact[loss:] != 0) or tip[loss] <= tip[clear]:
        raise AssertionError("Missing contact loss or tip recoil")
    outside = jaw - tip >= ac.embed_length_mm
    if (int(data["pullout_frame"]) != clear or not np.array_equal(flags, outside)
            or not np.array_equal(outside, np.arange(len(rows)) >= clear)):
        raise AssertionError("Tip geometry disagrees with pullout frame")
    coast_mm = pkg.populated_spec.experiment.failure_rule.coasting_disp_mm
    if recoil:
        if abs(jaw[stop] - jaw[release] - coast_mm) > 1e-3 or np.ptp(jaw[stop:]) > 1e-5:
            raise AssertionError("Incorrect recoil coasting travel")
    elif abs(jaw[end] - jaw[clear] - coast_mm) > 1e-6 or np.any(np.diff(jaw[clear:end+1]) <= 0):
        raise AssertionError("Incorrect release coasting travel")
    if any(np.any(a[end:] != a[end]) for a in (jaw, lip, tip, data["frame_eps_uni"])):
        raise AssertionError("Unexpected motion in stationary tail")


def verify_trajectory_physics(pkg: RenderTrajectory) -> dict[str, Any]:
    spec = pkg.populated_spec
    validate_sample(spec, allow_populated_d2_d6=True)

    md = spec.measured_deformation
    if md.gauge_stretch_ratio is None or md.min_neck_area_ratio is None or md.strain_distribution is None:
        raise AssertionError(f"Solver failed to populate D2-D6 MeasuredDeformation for {spec.sample_id}")

    rows = load_curve_csv_rows(pkg.csv_path)
    if len(rows) != spec.total_frames:
        raise AssertionError(f"CSV row count {len(rows)} != total_frames {spec.total_frames}")

    disps = [r["crosshead_disp_mm"] for r in rows]
    if any(b < a - 1e-5 for a, b in zip(disps, disps[1:])):
        raise AssertionError(f"Non-monotonic crosshead displacement in {spec.sample_id}")

    peak_load = max(r["load_kN"] for r in rows)
    if peak_load <= 0.1:
        raise AssertionError(f"Unrealistically low peak load {peak_load} kN in {spec.sample_id}")

    a0 = spec.experiment.material_specimen.area0_mm2
    for r in rows:
        expected_s_eng = (r["load_kN"] * 1000.0) / a0
        if abs(r["eng_stress_MPa"] - expected_s_eng) > 0.05:
            raise AssertionError(f"Engineering stress mismatch at frame {r['frame_idx']}")
        if not (0.0 <= r["min_area_ratio"] <= 1.0001):
            raise AssertionError(f"Invalid min_area_ratio {r['min_area_ratio']} at frame {r['frame_idx']}")

    fr = spec.experiment.failure_rule
    ms = spec.experiment.material_specimen
    tl = spec.production.timeline
    if fr.outcome == "完全断裂" and ms.failure_true_strain is not None and "cutoff_true_strain" in pkg.summary:
        attained = float(pkg.summary["cutoff_true_strain"])
        target_et = float(ms.failure_true_strain)
        if abs(attained - target_et) > 1e-3:
            raise AssertionError(
                f"Solved FEA cutoff_true_strain {attained:.6f} != configured failure_true_strain {target_et:.6f}"
            )
    if fr.outcome == "完全断裂" and tl.final_separation_s is not None:
        f_full_sep = round(tl.final_separation_s * tl.fps)
        if f_full_sep > 0 and rows[f_full_sep - 1]["load_kN"] <= 1e-5:
            raise AssertionError(f"Premature zero load before G4 final_separation_s at F{f_full_sep - 1}")
        for r in rows[f_full_sep:]:
            if r["load_kN"] > 1e-5:
                raise AssertionError(f"Non-zero load {r['load_kN']} at/after G4 complete separation F{r['frame_idx']}")

    if spec.experiment.apparatus_clamp.clamp_state == "未夹紧":
        max_strain = max(r["extensometer_strain"] for r in rows)
        # A11 admission stays below 2%. The independent motion preview is not an A11 sample.
        preview = spec.experiment.apparatus_clamp.slip_mode == "specimen_recoil"
        if max_strain >= (0.13 if preview else 0.02) or disps[-1] < 0.35 * spec.experiment.apparatus_clamp.embed_length_mm:
            raise AssertionError(f"Unclamped slip invariants failed: max_strain={max_strain}, end_disp={disps[-1]}")

    if pkg.driver_mode in ("multi_tow_rigid", "rigid_slide") and pkg.npz_path.is_file():
        npz_chk = np.load(pkg.npz_path, allow_pickle=False)
        if spec.experiment.apparatus_clamp.slip_mode != "natural":
            _verify_slip_release(pkg, rows, npz_chk)
        if "frame_jaw_disp_mm" in npz_chk:
            frame_jaw = npz_chk["frame_jaw_disp_mm"]
            k_m = float(spec.experiment.apparatus_clamp.machine_stiffness_kN_per_mm)
            for idx_f, r in enumerate(rows):
                expected_diff = float(r["load_kN"]) / k_m
                actual_diff = float(r["crosshead_disp_mm"]) - float(frame_jaw[idx_f])
                if abs(actual_diff - expected_diff) > 1e-3:
                    raise AssertionError(
                        f"Machine compliance mismatch at frame {idx_f}: ch-jaw={actual_diff:.6f}mm != F/k_m={expected_diff:.6f}mm"
                    )

    # Enforce quasi-static energy ratio ceiling recorded in summary against current solver spec
    req_ke_ie = float(spec.production.solver.max_ke_ie_ratio)
    for gate_key in ("pre_fracture_energy_gate", "energy_gate"):
        gate = pkg.summary.get(gate_key)
        if isinstance(gate, dict) and "max_ke_ie_ratio" in gate:
            obs = float(gate["max_ke_ie_ratio"])
            if obs > req_ke_ie + 1e-12:
                raise AssertionError(
                    f"Recorded {gate_key}.max_ke_ie_ratio={obs:.6f} exceeds solver ceiling {req_ke_ie:.6f}"
                )

    return {
        "sample_id": spec.sample_id,
        "frames": len(rows),
        "peak_load_kN": round(peak_load, 6),
        "end_crosshead_mm": round(disps[-1], 6),
        "physics_ok": True,
    }


def probe_mp4_stream(mp4_path: Path) -> dict[str, Any]:
    if not mp4_path.is_file():
        raise FileNotFoundError(f"MP4 not found: {mp4_path}")
    cmd_stream = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,nb_frames,pix_fmt,r_frame_rate",
        "-of",
        "json",
        str(mp4_path),
    ]
    info = json.loads(subprocess.check_output(cmd_stream, text=True))["streams"][0]
    cmd_pts = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "frame=best_effort_timestamp_time",
        "-of",
        "csv=p=0",
        str(mp4_path),
    ]
    pts_lines = [ln.strip().rstrip(",") for ln in subprocess.check_output(cmd_pts, text=True).splitlines() if ln.strip()]
    pts = [float(x) for x in pts_lines]
    if any(b <= a for a, b in zip(pts, pts[1:])):
        raise AssertionError(f"Non-monotonic PTS timestamps in {mp4_path}")
    return {
        "codec_name": info["codec_name"],
        "width": int(info["width"]),
        "height": int(info["height"]),
        "pix_fmt": info["pix_fmt"],
        "nb_frames": len(pts),
        "pts_first": pts[0],
        "pts_last": pts[-1],
        "pts_table": pts,
    }


def build_downstream_timeline_entry(
    spec: SampleSpec,
    pts_table: list[float],
    csv_rows: list[dict[str, Any]] | None = None,
    *,
    delam_drop_frames: list[int] | None = None,
    slip_onset_frame: int | None = None,
) -> dict[str, Any]:
    tl = spec.production.timeline
    fps = int(tl.fps)
    fr = spec.experiment.failure_rule
    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    md = spec.measured_deformation

    is_fractured = fr.outcome == "完全断裂" and tl.final_separation_s is not None
    f_post = round(tl.final_separation_s * fps) if (is_fractured and tl.final_separation_s is not None) else None
    f_pre = (f_post - 1) if f_post is not None else None

    has_delam = ms.material_family == "复材" and bool(fr.delam_stages)
    if has_delam:
        if delam_drop_frames:
            f_delam: int | None = int(delam_drop_frames[0])
        else:
            f_start = round(tl.load_start_s * fps)
            f_end = (f_post - (max(1, fr.progression_steps or 1) - 1)) if f_post is not None else len(pts_table)
            f_delam = f_start + round(fr.delam_stages[0].trigger_progress * max(1, f_end - 1 - f_start))
    else:
        f_delam = None

    has_unclamped = ac.clamp_state == "未夹紧"
    if has_unclamped:
        if slip_onset_frame is not None:
            f_unclamped: int | None = int(slip_onset_frame)
        else:
            eff_slip_s = tl.first_event_s if tl.first_event_s is not None else max(tl.load_start_s + 0.5, 2.6)
            f_unclamped = round(eff_slip_s * fps)
    else:
        f_unclamped = None
    has_explosive = fr.mechanism == "爆炸性断裂"
    has_partial_crack = fr.outcome == "局部破坏但仍连接"
    f_crack = round(tl.first_event_s * fps) if (has_partial_crack and tl.first_event_s is not None) else None

    f_neck: int | None = None
    if fr.mechanism == "韧性断裂" and md.strain_distribution == "局部集中":
        if csv_rows is None:
            raise ValueError(
                f"csv_rows is required in build_downstream_timeline_entry for localized ductile specimen "
                f"{spec.sample_id!r} to derive DEC-009 local_neck_ratio <= 0.85 t_necking_start"
            )
        limit_f = f_post if f_post is not None else len(csv_rows)
        for r in csv_rows[:limit_f]:
            if r["load_kN"] > 1e-4 and r["local_neck_ratio"] <= 0.85:
                f_neck = int(r["frame_idx"])
                break

    fold_label = "virtual_train" if spec.pool == "train" else "virtual_eval"
    if is_fractured:
        actual_z = float(md.neck_center_z_mm) if md.neck_center_z_mm is not None else float(fr.site_coord_mm)
        actual_site_class = classify_fracture_site_mm(actual_z, ms.gauge_span_mm, ms.free_length_mm)
        if actual_site_class != fr.site_class:
            raise ValueError(
                f"Solved/actual fracture center z={actual_z:.3f}mm classifies as {actual_site_class!r} "
                f"(gauge_span_mm={ms.gauge_span_mm}), contradicting configured site_class={fr.site_class!r} "
                f"for {spec.sample_id!r}."
            )
        if ms.material_family == "复材":
            z_breaks = compute_cfrp_tow_break_z_mm(
                ms.tow_grid[0],
                ms.tow_grid[1],
                spec.seed,
                ms.free_length_mm,
                fr.site_coord_mm,
                fr.bristle_stagger_mm,
            )
            tow_classes = {
                classify_fracture_site_mm(float(zb), ms.gauge_span_mm, ms.free_length_mm)
                for zb in z_breaks
            }
            if tow_classes != {fr.site_class}:
                raise ValueError(
                    f"CFRP fracture zone [{float(z_breaks.min()):.3f}, {float(z_breaks.max()):.3f}]mm "
                    f"(classes={sorted(tow_classes)}) crosses out of configured site_class={fr.site_class!r} "
                    f"for {spec.sample_id!r}."
                )
    cuts = sorted({0, len(pts_table) // 2, *([f_pre, f_post] if f_post is not None else []), len(pts_table) - 1})

    return {
        "source_id": spec.sample_id,
        "track": spec.track,
        "pool": spec.pool,
        "archetype": spec.archetype,
        "variant": spec.variant,
        "fold_assignment": ({} if spec.experiment.apparatus_clamp.slip_mode == "specimen_recoil"
                            else {f"fold_{k}": fold_label for k in range(3)}),
        "material_type": MATERIAL_TO_DOWNSTREAM[ms.material_family],
        "fps": fps,
        "total_frames": len(pts_table),
        "duration_sec": round(tl.duration_s, 6),
        "source_state": "发生断裂" if is_fractured else "未断裂",
        "fracture_frame_pre": f_pre,
        "fracture_frame_post": f_post,
        "t_frac_pre": pts_table[f_pre] if f_pre is not None else None,
        "t_frac_post": pts_table[f_post] if f_post is not None else None,
        "authoritative_mode": (
            fr.mechanism
            if (is_fractured and fr.mechanism in ("脆性断裂", "韧性断裂", "半脆半韧断裂"))
            else "无法判断"
        ),
        "authoritative_site": SITE_TO_DOWNSTREAM[fr.site_class] if is_fractured else "无法判断",
        "is_composite": ms.material_family == "复材",
        "has_delamination": has_delam,
        "t_necking_start": pts_table[f_neck] if f_neck is not None else None,
        "delamination_start_sec": pts_table[f_delam] if f_delam is not None else None,
        "video_anomaly_spans": [],
        "fracture_window_unjudgeable": False,
        "video_anomaly_unknown_spans": [],
        "source_video_anomaly_unknown": False,
        "source_video_anomaly_unlocalized": False,
        "has_unclamped": has_unclamped,
        "unclamped_start_sec": pts_table[f_unclamped] if f_unclamped is not None else None,
        "has_explosive_fracture": has_explosive,
        "explosive_start_sec": pts_table[f_post] if (has_explosive and f_post is not None) else None,
        "has_partial_crack": has_partial_crack,
        "crack_start_sec": pts_table[f_crack] if f_crack is not None else None,
        "curve_path": f"curves/{spec.sample_id}.csv",
        "timestamp_source": "ffprobe_best_effort_timestamp_time",
        "eval_sample_t_ends": [pts_table[i] for i in cuts if 0 <= i < len(pts_table)],
    }


def verify_rendered_sample(
    pkg: RenderTrajectory,
    out_dir: Path,
    *,
    require_video: bool = True,
    render_spec: SampleSpec | None = None,
    check_sync_video: bool = False,
) -> dict[str, Any]:
    active_spec = render_spec or pkg.populated_spec
    validate_sample(active_spec, allow_populated_d2_d6=True)
    phys = verify_trajectory_physics(pkg)
    result: dict[str, Any] = {"physics": phys}

    expected_traj_sha = compute_trajectory_digest(pkg)
    expected_spec_sha = compute_spec_digest(active_spec)

    report_path = out_dir / "visual_checkups" / active_spec.sample_id / "render_report.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"Missing render_report.json for {active_spec.sample_id}: {report_path}")
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    if rep.get("trajectory_sha256") != expected_traj_sha:
        raise AssertionError(
            f"Stale render artifact for {active_spec.sample_id}: render_report trajectory_sha256 "
            f"{rep.get('trajectory_sha256')} != current RenderTrajectory {expected_traj_sha}"
        )
    if rep.get("render_spec_sha256") != expected_spec_sha:
        raise AssertionError(
            f"Stale render spec for {active_spec.sample_id}: render_report render_spec_sha256 "
            f"{rep.get('render_spec_sha256')} != active spec {expected_spec_sha}"
        )

    telem_path = out_dir / "telemetry" / f"{active_spec.sample_id}_bullet_telemetry.json"
    if active_spec.experiment.failure_rule.free_shard_count > 0 or telem_path.is_file():
        telem = json.loads(telem_path.read_text(encoding="utf-8"))
        if telem.get("trajectory_sha256") != expected_traj_sha or telem.get("render_spec_sha256") != expected_spec_sha:
            raise AssertionError(f"Stale Bullet telemetry for {active_spec.sample_id}")
        if not telem["energy_conservation_ok"]:
            raise AssertionError(f"Bullet kinetic energy exceeded U_e ceiling in {active_spec.sample_id}")
        if not telem["all_splinters_settled"]:
            raise AssertionError(f"Unsettled/floating Bullet splinters at end of {active_spec.sample_id}")
        ba = telem.get("bristle_audit") or {}
        if not ba.get("strictly_straight_bristles", False):
            raise AssertionError(f"Non-straight curved bristles detected: {ba}")
        if not ba.get("strictly_zero_post_oscillation", False):
            raise AssertionError(f"Non-zero post-snap bristle oscillation detected: {ba}")
        result["bullet_and_rigidity"] = {
            "splinter_count": telem["splinter_count"],
            "releasable_strain_energy_J": telem["releasable_strain_energy_J"],
            "total_splinter_ke_J": telem["total_splinter_ke_J"],
            "all_splinters_settled": telem["all_splinters_settled"],
            "bristle_audit": ba,
        }

    if require_video:
        pure_mp4 = out_dir / "videos" / f"{active_spec.sample_id}.mp4"
        if not rep.get("mp4_sha256"):
            raise AssertionError(f"render_report for {active_spec.sample_id} has no mp4_sha256")
        actual_mp4_sha = sha256_file(pure_mp4)
        if actual_mp4_sha != rep.get("mp4_sha256"):
            raise AssertionError(f"MP4 file hash mismatch for {active_spec.sample_id}")
        p_info = probe_mp4_stream(pure_mp4)
        exp_w, exp_h = active_spec.production.studio.resolution
        if (p_info["width"], p_info["height"]) != (exp_w, exp_h):
            raise AssertionError(f"Pure MP4 resolution {(p_info['width'], p_info['height'])} != {(exp_w, exp_h)}")
        if p_info["nb_frames"] != active_spec.total_frames or p_info["codec_name"] != "h264" or p_info["pix_fmt"] != "yuv420p":
            raise AssertionError(f"Pure MP4 stream mismatch: {p_info}")

        csv_rows = load_curve_csv_rows(pkg.csv_path)
        timeline_entry = build_downstream_timeline_entry(
            active_spec,
            p_info["pts_table"],
            csv_rows=csv_rows,
            delam_drop_frames=pkg.summary.get("delam_drop_frames"),
            slip_onset_frame=pkg.summary.get("slip_onset_frame"),
        )
        preview = active_spec.experiment.apparatus_clamp.slip_mode == "specimen_recoil"
        tl_dir = out_dir / ("preview_timelines" if preview else "timelines")
        tl_dir.mkdir(parents=True, exist_ok=True)
        (tl_dir / f"{active_spec.sample_id}.timeline.json").write_text(
            json.dumps(timeline_entry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        result["pure_mp4"] = {k: v for k, v in p_info.items() if k != "pts_table"}
        result["timeline_entry"] = timeline_entry

        if check_sync_video:
            sync_mp4 = out_dir / "videos" / f"{active_spec.sample_id}_sync_verify.mp4"
            if not sync_mp4.is_file():
                raise FileNotFoundError(f"Missing sync verification MP4: {sync_mp4}")
            s_info = probe_mp4_stream(sync_mp4)
            if s_info["nb_frames"] != active_spec.total_frames or s_info["width"] != exp_w + 640 or s_info["height"] != exp_h:
                raise AssertionError(f"Sync MP4 stream mismatch: {s_info}")
            result["sync_mp4"] = {k: v for k, v in s_info.items() if k != "pts_table"}

    return result
