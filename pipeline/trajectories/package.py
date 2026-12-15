"""
Unified TrajectoryPackage representation (.csv + _field.npz + _meta.json + 4-in-1 checkup .png)
plus Track 2 time-axis remapping over Track 1A solved FEA/physics basis fields.

NOTE: matplotlib is lazy-imported inside plot_trajectory_checkup() so Blender's bundled Python
can import this module cleanly without matplotlib installed.
"""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.blocks.definitions import ComposedSampleSpec, DelamStage, MeasuredDeformation
from pipeline.blocks.validator import ValidationError, validate_sample

CSV_COLUMNS: tuple[str, ...] = (
    "frame_idx",
    "time_sec",
    "crosshead_disp_mm",
    "gauge_elong_mm",
    "extensometer_strain",
    "min_area_ratio",
    "local_neck_ratio",
    "load_kN",
    "eng_stress_MPa",
    "true_strain",
    "true_stress_MPa",
    "nominal_load_norm",
    "curve_regime",
)

TEMPORAL_1D_NPZ_KEYS: frozenset[str] = frozenset((*CSV_COLUMNS, "frame_fea_s", "frame_coast_mm"))


@dataclass(frozen=True)
class TrajectoryPackage:
    sample_id: str
    provenance: str
    populated_spec: ComposedSampleSpec
    csv_path: Path
    npz_path: Path
    meta_path: Path
    checkup_png_path: Path | None
    summary: dict[str, Any]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_trajectory_digest(pkg: TrajectoryPackage) -> str:
    h = hashlib.sha256()
    h.update(b"csv:")
    h.update(sha256_file(pkg.csv_path).encode("ascii"))
    h.update(b"|npz:")
    h.update(sha256_file(pkg.npz_path).encode("ascii"))
    return h.hexdigest()


def compute_spec_digest(spec: ComposedSampleSpec) -> str:
    canonical = json.dumps(spec.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_curve_csv(csv_path: Path, rows: list[dict[str, Any]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(CSV_COLUMNS))
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] for k in CSV_COLUMNS})


def load_curve_csv_rows(csv_path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as fp:
        for r in csv.DictReader(fp):
            item: dict[str, Any] = {"frame_idx": int(r["frame_idx"]), "curve_regime": r.get("curve_regime", "")}
            for col in CSV_COLUMNS:
                if col not in ("frame_idx", "curve_regime"):
                    item[col] = float(r[col])
            rows.append(item)
    return rows


def load_trajectory_package(out_dir: Path, sample_id: str) -> TrajectoryPackage:
    meta_path = out_dir / "curves" / f"{sample_id}_meta.json"
    csv_path = out_dir / "curves" / f"{sample_id}.csv"
    npz_path = out_dir / "trajectories" / f"{sample_id}_field.npz"
    png_path = out_dir / "checkups" / f"{sample_id}_curve_4in1.png"
    if not (meta_path.is_file() and csv_path.is_file() and npz_path.is_file()):
        raise FileNotFoundError(f"Incomplete TrajectoryPackage for {sample_id!r} under {out_dir}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    spec = ComposedSampleSpec.from_dict(meta["populated_spec"])
    return TrajectoryPackage(
        sample_id=sample_id,
        provenance=meta["provenance"],
        populated_spec=spec,
        csv_path=csv_path,
        npz_path=npz_path,
        meta_path=meta_path,
        checkup_png_path=png_path if png_path.is_file() else None,
        summary=meta["summary"],
    )


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = min(1.0, max(0.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def _validate_basis_remap_compatibility(spec: ComposedSampleSpec, basis_pkg: TrajectoryPackage) -> None:
    """Enforce permanent no-train Track 1B quarantine & physical configuration compatibility."""
    b_spec = basis_pkg.populated_spec
    if spec.track != "2" or spec.pool != "train":
        raise ValidationError(f"remap_basis_trajectory is restricted to Track 2 train samples, got track={spec.track!r}")
    if b_spec.track != "1A" or b_spec.pool != "train" or basis_pkg.provenance.startswith("remapped_from:"):
        raise ValidationError(
            f"Track 2 basis_trajectory_id must come from a Track 1A ('train') primary solved basis; "
            f"rejected {basis_pkg.sample_id!r} (track={b_spec.track!r}, pool={b_spec.pool!r}, provenance={basis_pkg.provenance!r})"
        )
    if spec.material_specimen != b_spec.material_specimen:
        raise ValidationError("Track 2 material_specimen must match Track 1A basis material_specimen")
    ac, bac = spec.apparatus_clamp, b_spec.apparatus_clamp
    ac_phys = replace(
        ac,
        preset_id="",
        machine_type=bac.machine_type,
        grip_type=bac.grip_type,
        machine_asset_id=bac.machine_asset_id,
        grip_asset_id=bac.grip_asset_id,
    )
    if ac_phys != replace(bac, preset_id=""):
        raise ValidationError("Track 2 clamping/contact physics parameters must match Track 1A basis")
    fp, bfp = spec.failure_post, b_spec.failure_post
    if (
        fp.outcome != bfp.outcome
        or fp.mechanism != bfp.mechanism
        or fp.site_class != bfp.site_class
        or abs(fp.site_coord_mm - bfp.site_coord_mm) > 1e-6
        or fp.progression_frames != bfp.progression_frames
        or fp.delam_opening_style != bfp.delam_opening_style
        or len(fp.delam_stages) != len(bfp.delam_stages)
    ):
        raise ValidationError("Track 2 failure outcome/mechanism/site/progression_frames/delam_stages must match basis")
    for st, bst in zip(fp.delam_stages, bfp.delam_stages):
        if abs(st.stiffness_drop_frac - bst.stiffness_drop_frac) > 1e-6:
            raise ValidationError(
                f"Track 2 delam_stages stiffness_drop_frac ({st.stiffness_drop_frac}) cannot override basis ({bst.stiffness_drop_frac})"
            )


def remap_basis_trajectory(
    spec: ComposedSampleSpec,
    basis_pkg: TrajectoryPackage,
    out_dir: Path,
    *,
    plot_checkup: bool = True,
) -> TrajectoryPackage:
    """
    Remap a banked Track 1A FEA/physics TrajectoryPackage onto Track 2's timeline & fps
    without re-running heavy 3D FEA. Preserves discrete multi-frame rupture steps, crisp delamination
    drops, and resamples all per-frame .npz arrays to target frame count.
    """
    _validate_basis_remap_compatibility(spec, basis_pkg)

    basis_rows = load_curve_csv_rows(basis_pkg.csv_path)
    basis_npz = dict(np.load(basis_pkg.npz_path, allow_pickle=False))
    b_spec = basis_pkg.populated_spec
    b_lt = b_spec.loading_timeline
    b_fps = b_spec.studio_camera_imaging.fps
    b_total = len(basis_rows)
    b_start = round(b_lt.load_start_s * b_fps)
    is_fractured = spec.failure_post.outcome == "完全断裂" and spec.loading_timeline.final_separation_s is not None
    prog = max(1, spec.failure_post.progression_frames or 1) if is_fractured else 1

    b_sep = round((b_lt.final_separation_s or b_lt.duration_s) * b_fps) if is_fractured else (b_total - 1)
    b_tear_start = b_sep - (prog - 1) if is_fractured else (b_total - 1)

    t_lt = spec.loading_timeline
    t_fps = spec.studio_camera_imaging.fps
    t_total = spec.total_frames
    t_start = round(t_lt.load_start_s * t_fps)
    t_sep = round((t_lt.final_separation_s or t_lt.duration_s) * t_fps) if is_fractured else (t_total - 1)
    t_tear_start = t_sep - (prog - 1) if is_fractured else (t_total - 1)

    # Proportionally scale delamination stage triggers onto Track 2's pre-tear loading span
    # while guaranteeing >= 3 frames separation and valid post-toe-in / pre-tear bounds BEFORE writing files!
    b_load_span = max(1, (b_tear_start - 1) - b_start)
    t_load_span = max(1, (t_tear_start - 1) - t_start)
    b_delam_knots: list[int] = [round(b_st.trigger_s * b_fps) for b_st in b_spec.failure_post.delam_stages]
    t_delam_knots: list[int] = []
    remapped_delam_stages: list[DelamStage] = []
    n_stages = len(b_delam_knots)
    if n_stages > 0:
        t_window_s = (t_lt.final_separation_s if t_lt.final_separation_s is not None else t_lt.duration_s) - t_lt.load_start_s
        min_first_s = t_lt.load_start_s + max(0.25, 0.055 * t_window_s)
        min_first_f = max(t_start + 4, int(np.floor(min_first_s * t_fps)))
        while round(min_first_f / t_fps, 6) < min_first_s - 1e-9:
            min_first_f += 1
        if is_fractured and t_lt.final_separation_s is not None:
            strict_cutoff_s = t_lt.final_separation_s - ((prog - 1) / t_fps) - 0.2
            cand_last = min(t_tear_start - 4, int(np.ceil(strict_cutoff_s * t_fps)))
            while cand_last >= min_first_f - 1 and not (round(cand_last / t_fps, 6) < strict_cutoff_s - 1e-9):
                cand_last -= 1
            max_last_f = cand_last
        else:
            max_last_f = t_total - 6
        if min_first_f + 3 * (n_stages - 1) > max_last_f:
            raise ValidationError(
                f"Track 2 loading span ({t_load_span} frames) is too short to fit {n_stages} delamination stages "
                f"with >= 3-frame spacing (min_first_f={min_first_f}, max_last_f={max_last_f})"
            )
        raw_tfs = [
            t_start + round(((bf - b_start) / b_load_span) * t_load_span)
            for bf in b_delam_knots
        ]
        proj_tfs = [0] * n_stages
        proj_tfs[0] = max(min_first_f, raw_tfs[0])
        for idx_s in range(1, n_stages):
            proj_tfs[idx_s] = max(proj_tfs[idx_s - 1] + 3, raw_tfs[idx_s])
        proj_tfs[-1] = min(max_last_f, proj_tfs[-1])
        for idx_s in range(n_stages - 2, -1, -1):
            proj_tfs[idx_s] = min(proj_tfs[idx_s], proj_tfs[idx_s + 1] - 3)
        t_delam_knots = proj_tfs
        for t_st, tf in zip(spec.failure_post.delam_stages, t_delam_knots):
            remapped_delam_stages.append(replace(t_st, trigger_s=round(tf / t_fps, 6)))

    basis_md: MeasuredDeformation = b_spec.loading_timeline.measured_deformation
    inherited_phys_seed = (
        b_spec.loading_timeline.basis_physics_seed
        if b_spec.loading_timeline.basis_physics_seed is not None
        else b_spec.seed
    )
    spec_with_stages = replace(
        spec,
        loading_timeline=replace(spec.loading_timeline, basis_physics_seed=inherited_phys_seed),
        failure_post=(
            replace(spec.failure_post, delam_stages=tuple(remapped_delam_stages))
            if remapped_delam_stages
            else spec.failure_post
        ),
    )
    populated_spec = spec_with_stages.with_measured_deformation(replace(basis_md))
    # Fail closed BEFORE writing any CSV / NPZ / meta files if remapped spec violates any block invariant!
    validate_sample(populated_spec, allow_populated_d2_d6=True)

    # Build piecewise knot anchors preserving 1-to-1 discrete steps across delamination drops & progressive tearing
    t_knots = [0, t_start]
    b_knots = [0.0, float(b_start)]
    for tf, bf in zip(t_delam_knots, b_delam_knots):
        for off in (-1, 0, 1, 2, 3):
            tk = tf + off
            bk = bf + off
            if t_knots[-1] < tk < t_tear_start - 1 and b_knots[-1] < bk < b_tear_start - 1:
                t_knots.append(tk)
                b_knots.append(float(bk))
    if is_fractured:
        if t_tear_start - 1 > t_knots[-1]:
            t_knots.append(t_tear_start - 1)
            b_knots.append(float(b_tear_start - 1))
        for k in range(prog):
            t_knots.append(t_tear_start + k)
            b_knots.append(float(b_tear_start + k))
        if t_total - 1 > t_sep:
            t_knots.append(t_total - 1)
            b_knots.append(float(b_total - 1))
    else:
        t_knots.append(t_total - 1)
        b_knots.append(float(b_total - 1))

    t_knots_arr = np.array(t_knots, dtype=np.float64)
    b_knots_arr = np.array(b_knots, dtype=np.float64)
    mapped_s = np.interp(np.arange(t_total, dtype=np.float64), t_knots_arr, b_knots_arr)

    src_idx = np.arange(b_total, dtype=np.float64)
    numeric_cols = [c for c in CSV_COLUMNS if c not in ("frame_idx", "time_sec", "curve_regime")]
    src_arrays = {c: np.array([r[c] for r in basis_rows], dtype=np.float64) for c in numeric_cols}
    sep_disp_mm = float(basis_rows[b_sep]["crosshead_disp_mm"]) if is_fractured else 0.0
    frame_coast_new = np.zeros(t_total, dtype=np.float64)

    new_rows: list[dict[str, Any]] = []
    for i in range(t_total):
        ms = float(mapped_s[i])
        nearest = min(b_total - 1, max(0, round(ms)))
        if is_fractured and i >= t_sep:
            regime = "fracture" if i == t_sep else "unloaded"
            coast_mm = spec.failure_post.coasting_disp_mm * _smoothstep(
                0.0, max(0.01, spec.failure_post.coasting_duration_s), (i - t_sep) / t_fps
            )
            frame_coast_new[i] = coast_mm
        else:
            regime = basis_rows[nearest]["curve_regime"]
            coast_mm = 0.0
        row: dict[str, Any] = {
            "frame_idx": i,
            "time_sec": round(i / t_fps, 6),
            "curve_regime": regime,
        }
        for c in numeric_cols:
            if is_fractured and i >= t_sep and c == "crosshead_disp_mm":
                row[c] = round(sep_disp_mm + coast_mm, 6)
            elif is_fractured and i >= t_sep and c in ("load_kN", "eng_stress_MPa", "true_stress_MPa", "nominal_load_norm"):
                row[c] = 0.0
            elif is_fractured and i >= t_sep and b_spec.material_specimen.material_family == "复材" and c in ("min_area_ratio", "local_neck_ratio", "gauge_elong_mm", "extensometer_strain", "true_strain"):
                row[c] = 0.0
            else:
                val = float(np.interp(ms, src_idx, src_arrays[c]))
                row[c] = round(val, 4 if "MPa" in c else 6)
        new_rows.append(row)

    csv_path = out_dir / "curves" / f"{spec.sample_id}.csv"
    write_curve_csv(csv_path, new_rows)

    remapped_npz: dict[str, Any] = {}
    for key, arr in basis_npz.items():
        if key == "frame_fea_s":
            b_fea_s = arr
            new_fea_s = np.empty(t_total, dtype=np.float64)
            valid_mask = b_fea_s >= 0.0
            valid_x = src_idx[valid_mask]
            valid_y = b_fea_s[valid_mask]
            for i in range(t_total):
                if is_fractured and i >= t_sep:
                    new_fea_s[i] = -1.0
                else:
                    new_fea_s[i] = float(np.interp(min(float(valid_x[-1]), mapped_s[i]), valid_x, valid_y))
            remapped_npz[key] = new_fea_s
        elif key == "frame_coast_mm" and is_fractured:
            remapped_npz[key] = frame_coast_new
        elif key in src_arrays and arr.ndim == 1 and len(arr) == b_total:
            # Keep contact_laminate per-frame NPZ channels strictly synchronized with remapped CSV!
            remapped_npz[key] = np.array([r[key] for r in new_rows], dtype=np.float64)
        elif key in TEMPORAL_1D_NPZ_KEYS and arr.ndim == 1 and len(arr) == b_total and np.issubdtype(arr.dtype, np.floating):
            remapped_npz[key] = np.interp(mapped_s, src_idx, arr)
        else:
            # Spatial mesh arrays (e.g. zs, rest_xyz, step_u, u_post_plastic) stay untouched even if len(zs) == b_total!
            remapped_npz[key] = arr

    npz_path = out_dir / "trajectories" / f"{spec.sample_id}_field.npz"
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(npz_path, **remapped_npz)
    summary = {
        **basis_pkg.summary,
        "remapped_from": basis_pkg.sample_id,
        "total_frames": t_total,
        "duration_s": t_lt.duration_s,
    }
    if is_fractured and "full_sep_frame" in summary:
        summary["tear_start_frame"] = t_tear_start
        summary["full_sep_frame"] = t_sep
    if t_delam_knots:
        summary["delam_stage_frames"] = t_delam_knots

    meta_path = out_dir / "curves" / f"{spec.sample_id}_meta.json"
    meta_payload = {
        "sample_id": spec.sample_id,
        "provenance": f"remapped_from:{basis_pkg.provenance}:{basis_pkg.sample_id}",
        "populated_spec": populated_spec.to_dict(),
        "summary": summary,
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    pkg = TrajectoryPackage(
        sample_id=spec.sample_id,
        provenance=meta_payload["provenance"],
        populated_spec=populated_spec,
        csv_path=csv_path,
        npz_path=npz_path,
        meta_path=meta_path,
        checkup_png_path=None,
        summary=summary,
    )
    if plot_checkup:
        png_path = plot_trajectory_checkup(pkg, out_dir / "checkups" / f"{spec.sample_id}_curve_4in1.png")
        pkg = replace(pkg, checkup_png_path=png_path)
    return pkg


def plot_trajectory_checkup(pkg: TrajectoryPackage, out_png: Path) -> Path:
    """Render 4-in-1 upstream physical verification chart (lazy-imports matplotlib)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["PingFang SC", "Hiragino Sans GB", "Heiti TC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    rows = load_curve_csv_rows(pkg.csv_path)
    t = np.array([r["time_sec"] for r in rows])
    disp = np.array([r["crosshead_disp_mm"] for r in rows])
    g_el = np.array([r["gauge_elong_mm"] for r in rows])
    e_eng = np.array([r["extensometer_strain"] for r in rows]) * 100.0
    e_true = np.array([r["true_strain"] for r in rows]) * 100.0
    s_eng = np.array([r["eng_stress_MPa"] for r in rows])
    s_true = np.array([r["true_stress_MPa"] for r in rows])
    load = np.array([r["load_kN"] for r in rows])
    a_rat = np.array([r["min_area_ratio"] for r in rows])

    fig, axes = plt.subplots(2, 2, figsize=(12.5, 8.2), dpi=130)
    fig.suptitle(f"{pkg.populated_spec.title_zh}  [{pkg.provenance}]", fontsize=13, fontweight="bold")

    ax = axes[0, 0]
    ax.plot(disp, load, color="#1D4ED8", lw=2.0)
    ax.set_title("① 载荷 - 横梁总位移 (F - ΔL)")
    ax.set_xlabel("横梁位移 ΔL (mm)")
    ax.set_ylabel("载荷 F (kN)")
    ax.grid(True, alpha=0.3, linestyle="--")

    ax = axes[0, 1]
    pre = load > 1e-4
    ax.plot(e_eng[pre], s_eng[pre], color="#0F766E", lw=2.0, label="工程应力-应变")
    ax.plot(e_true[pre], s_true[pre], color="#B91C1C", lw=1.8, linestyle="--", label="真应力-真应变")
    ax.set_title("② 工程 / 真应力 - 应变对比")
    ax.set_xlabel("应变 (%)")
    ax.set_ylabel("应力 (MPa)")
    ax.legend(loc="best", fontsize=9)
    ax.grid(True, alpha=0.3, linestyle="--")

    ax = axes[1, 0]
    ax.plot(t, disp, color="#334155", lw=1.9, label="横梁总位移 (mm)")
    ax.plot(t, g_el, color="#D97706", lw=2.0, label="标距材料伸长 (mm)")
    ax.set_title("③ 时间轴：横梁位移 vs 标距材料伸长")
    ax.set_xlabel("时间 t (s)")
    ax.set_ylabel("位移 / 伸长 (mm)")
    ax.legend(loc="best", fontsize=9)
    ax.grid(True, alpha=0.3, linestyle="--")

    ax = axes[1, 1]
    ax.plot(t, a_rat, color="#7C3AED", lw=2.0, label="最小有效承载截面比 A_min/A_0")
    ax.set_title("④ 有效承载截面比演化")
    ax.set_xlabel("时间 t (s)")
    ax.set_ylabel("A_min / A_0")
    ax.set_ylim(-0.04, 1.06)
    ax.legend(loc="best", fontsize=9)
    ax.grid(True, alpha=0.3, linestyle="--")

    fig.tight_layout(rect=(0, 0, 1, 0.95))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png)
    plt.close(fig)
    return out_png
