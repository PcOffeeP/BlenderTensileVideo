"""
Upstream physical curve conservation, ffprobe best_effort_timestamp_time media verification,
rigid-fracture Bullet telemetry audit, and downstream SourceTimeline / 28-col label mapper.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from pipeline.blocks.definitions import ComposedSampleSpec
from pipeline.blocks.validator import validate_sample
from pipeline.trajectories.package import (
    TrajectoryPackage,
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


def verify_trajectory_physics(pkg: TrajectoryPackage) -> dict[str, Any]:
    """Verify physical conservation & D2-D6 solver back-fill on a solved TrajectoryPackage."""
    spec = pkg.populated_spec
    validate_sample(spec, allow_populated_d2_d6=True)

    md = spec.loading_timeline.measured_deformation
    if md.gauge_stretch_ratio is None or md.min_neck_area_ratio is None or md.strain_distribution is None:
        raise AssertionError(f"Solver failed to populate D2-D6 MeasuredDeformation for {spec.sample_id}")

    rows = load_curve_csv_rows(pkg.csv_path)
    if len(rows) != spec.total_frames:
        raise AssertionError(f"CSV row count {len(rows)} != total_frames {spec.total_frames}")

    # Monotonic crosshead travel
    disps = [r["crosshead_disp_mm"] for r in rows]
    if any(b < a - 1e-5 for a, b in zip(disps, disps[1:])):
        raise AssertionError(f"Non-monotonic crosshead displacement in {spec.sample_id}")

    # Peak load positive & bounded engineering/true stress relationship
    peak_load = max(r["load_kN"] for r in rows)
    if peak_load <= 0.1:
        raise AssertionError(f"Unrealistically low peak load {peak_load} kN in {spec.sample_id}")

    a0 = spec.material_specimen.area0_mm2
    for r in rows:
        expected_s_eng = (r["load_kN"] * 1000.0) / a0
        if abs(r["eng_stress_MPa"] - expected_s_eng) > 0.05:
            raise AssertionError(f"Engineering stress mismatch at frame {r['frame_idx']}")
        if not (0.0 <= r["min_area_ratio"] <= 1.0001):
            raise AssertionError(f"Invalid min_area_ratio {r['min_area_ratio']} at frame {r['frame_idx']}")

    # Verify CalculiX FEA fracture threshold was genuinely attained on complete-fracture specimens
    if (
        spec.failure_post.outcome == "完全断裂"
        and spec.material_specimen.failure_true_strain is not None
        and "cutoff_true_strain" in pkg.summary
    ):
        attained = float(pkg.summary["cutoff_true_strain"])
        target_et = float(spec.material_specimen.failure_true_strain)
        if abs(attained - target_et) > 1e-3:
            raise AssertionError(
                f"Solved FEA cutoff_true_strain {attained:.6f} != configured failure_true_strain {target_et:.6f}"
            )
    if spec.failure_post.outcome == "完全断裂" and spec.loading_timeline.final_separation_s is not None:
        fps = spec.studio_camera_imaging.fps
        f_full_sep = round(spec.loading_timeline.final_separation_s * fps)
        if f_full_sep > 0 and rows[f_full_sep - 1]["load_kN"] <= 1e-5:
            raise AssertionError(f"Premature zero load before G4 final_separation_s at F{f_full_sep - 1}")
        for r in rows[f_full_sep:]:
            if r["load_kN"] > 1e-5:
                raise AssertionError(f"Non-zero load {r['load_kN']} at/after G4 complete separation F{r['frame_idx']}")

    # Unclamped slip check: high crosshead travel, purely elastic small gauge strain
    if spec.apparatus_clamp.clamp_state == "未夹紧":
        max_strain = max(r["extensometer_strain"] for r in rows)
        if max_strain >= 0.02 or disps[-1] < 0.35 * spec.apparatus_clamp.embed_length_mm:
            raise AssertionError(f"Unclamped slip invariants failed: max_strain={max_strain}, end_disp={disps[-1]}")

    return {
        "sample_id": spec.sample_id,
        "frames": len(rows),
        "peak_load_kN": round(peak_load, 6),
        "end_crosshead_mm": round(disps[-1], 6),
        "physics_ok": True,
    }


def probe_mp4_stream(mp4_path: Path) -> dict[str, Any]:
    """Probe encoded H.264 stream dimensions, frame count, and best_effort_timestamp_time table."""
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
    spec: ComposedSampleSpec,
    pts_table: list[float],
    csv_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Build DEC-009 compatible SourceTimeline dictionary anchored strictly to ffprobe PTS table
    and solved CSV physical thresholds (local_neck_ratio <= 0.85).
    Compatible with both `pipeline.export.streaming.target` and downstream `SourceTimeline` / `classify_sample_bin`.
    """
    fps = int(spec.studio_camera_imaging.fps)
    lt = spec.loading_timeline
    fp = spec.failure_post
    ms = spec.material_specimen
    ac = spec.apparatus_clamp

    is_fractured = fp.outcome == "完全断裂" and lt.final_separation_s is not None
    # G4 (final_separation_s) is the exact complete separation frame
    f_post = round(lt.final_separation_s * fps) if is_fractured and lt.final_separation_s is not None else None
    f_pre = (f_post - 1) if f_post is not None else None

    has_delam = ms.material_family == "复材" and bool(fp.delam_stages)
    f_delam = round(fp.delam_stages[0].trigger_s * fps) if has_delam else None
    has_unclamped = ac.clamp_state == "未夹紧"
    f_unclamped = round((lt.first_event_s or lt.load_start_s) * fps) if has_unclamped else None
    has_explosive = fp.mechanism == "爆炸性断裂"
    has_partial_crack = fp.outcome == "局部破坏但仍连接"
    f_crack = round(lt.first_event_s * fps) if (has_partial_crack and lt.first_event_s is not None) else None

    # Locate first pre-fracture frame meeting DEC-009 local necking threshold (local_neck_ratio <= 0.85)
    f_neck: int | None = None
    if fp.mechanism == "韧性断裂" and lt.measured_deformation.strain_distribution == "局部集中":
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
    cuts = sorted({0, len(pts_table) // 2, *( [f_pre, f_post] if f_post is not None else [] ), len(pts_table) - 1})

    return {
        "source_id": spec.sample_id,
        "track": spec.track,
        "pool": spec.pool,
        "archetype": spec.archetype,
        "variant": spec.variant,
        "fold_assignment": {f"fold_{k}": fold_label for k in range(3)},
        "material_type": MATERIAL_TO_DOWNSTREAM[ms.material_family],
        "fps": fps,
        "total_frames": len(pts_table),
        "duration_sec": round(lt.duration_s, 6),
        "source_state": "发生断裂" if is_fractured else "未断裂",
        "fracture_frame_pre": f_pre,
        "fracture_frame_post": f_post,
        "t_frac_pre": pts_table[f_pre] if f_pre is not None else None,
        "t_frac_post": pts_table[f_post] if f_post is not None else None,
        "authoritative_mode": (
            "脆性断裂"
            if (is_fractured and fp.mechanism in ("界面脱粘", "爆炸性断裂", "脆性断裂"))
            else (fp.mechanism if (is_fractured and fp.mechanism in ("韧性断裂", "半脆半韧断裂")) else "无法判断")
        ),
        "authoritative_site": SITE_TO_DOWNSTREAM[fp.site_class] if is_fractured else "无法判断",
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
    pkg: TrajectoryPackage,
    out_dir: Path,
    *,
    require_video: bool = True,
    render_spec: ComposedSampleSpec | None = None,
    check_sync_video: bool = False,
) -> dict[str, Any]:
    """End-to-end verification of solved physics, provenance hashes, Bullet telemetry, and encoded MP4s."""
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
            f"{rep.get('trajectory_sha256')} != current TrajectoryPackage {expected_traj_sha} (re-run 'render')"
        )
    if rep.get("render_spec_sha256") != expected_spec_sha:
        raise AssertionError(
            f"Stale render spec for {active_spec.sample_id}: render_report render_spec_sha256 "
            f"{rep.get('render_spec_sha256')} != active spec {expected_spec_sha} (re-run 'render')"
        )

    # Check Bullet & rigid-bristle telemetry whenever free shards or CFRP delamination is active
    telem_path = out_dir / "telemetry" / f"{active_spec.sample_id}_bullet_telemetry.json"
    if active_spec.failure_post.free_shard_count > 0 or telem_path.is_file():
        telem = json.loads(telem_path.read_text(encoding="utf-8"))
        if telem.get("trajectory_sha256") != expected_traj_sha or telem.get("render_spec_sha256") != expected_spec_sha:
            raise AssertionError(f"Stale Bullet telemetry for {active_spec.sample_id} does not match current trajectory/spec")
        if not telem["energy_conservation_ok"]:
            raise AssertionError(f"Bullet kinetic energy exceeded U_e ceiling in {active_spec.sample_id}")
        if not telem["all_splinters_settled"]:
            raise AssertionError(f"Unsettled/floating Bullet splinters at end of {active_spec.sample_id}: {telem}")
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
            raise AssertionError(f"render_report for {active_spec.sample_id} has no mp4_sha256 (run 'render --video')")
        actual_mp4_sha = sha256_file(pure_mp4)
        if actual_mp4_sha != rep.get("mp4_sha256"):
            raise AssertionError(
                f"MP4 file hash mismatch for {active_spec.sample_id}: disk {actual_mp4_sha} != render_report {rep.get('mp4_sha256')}"
            )
        p_info = probe_mp4_stream(pure_mp4)
        exp_w, exp_h = active_spec.studio_camera_imaging.resolution
        if (p_info["width"], p_info["height"]) != (exp_w, exp_h):
            raise AssertionError(f"Pure MP4 resolution {(p_info['width'], p_info['height'])} != {(exp_w, exp_h)}")
        if p_info["nb_frames"] != active_spec.total_frames or p_info["codec_name"] != "h264" or p_info["pix_fmt"] != "yuv420p":
            raise AssertionError(f"Pure MP4 stream mismatch: {p_info}")

        csv_rows = load_curve_csv_rows(pkg.csv_path)
        timeline_entry = build_downstream_timeline_entry(active_spec, p_info["pts_table"], csv_rows=csv_rows)
        tl_dir = out_dir / "timelines"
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
            if (
                s_info["nb_frames"] != active_spec.total_frames
                or s_info["width"] != exp_w + 640
                or s_info["height"] != exp_h
            ):
                raise AssertionError(f"Sync MP4 stream mismatch: {s_info}")
            result["sync_mp4"] = {k: v for k, v in s_info.items() if k != "pts_table"}
            result["sync_mp4"] = {k: v for k, v in s_info.items() if k != "pts_table"}

    return result
