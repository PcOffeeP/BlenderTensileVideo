"""
Unified TrajectoryPackage representation (.csv + _field.npz + _meta.json + 4-in-1 checkup .png)
plus Track 2 time-axis remapping over Track 1A solved FEA/physics basis fields.

NOTE: matplotlib is lazy-imported inside plot_trajectory_checkup() so Blender's bundled Python
can import this module cleanly without matplotlib installed.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.blocks.definitions import ComposedSampleSpec, MeasuredDeformation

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


def remap_basis_trajectory(
    spec: ComposedSampleSpec,
    basis_pkg: TrajectoryPackage,
    out_dir: Path,
    *,
    plot_checkup: bool = True,
) -> TrajectoryPackage:
    """
    Remap a banked Track 1A FEA/physics TrajectoryPackage onto Track 2's timeline & fps
    without re-running heavy 3D FEA. Preserves physical equilibrium at every resampled phase.
    """
    basis_rows = load_curve_csv_rows(basis_pkg.csv_path)
    basis_npz = dict(np.load(basis_pkg.npz_path, allow_pickle=False))
    b_lt = basis_pkg.populated_spec.loading_timeline
    b_fps = basis_pkg.populated_spec.studio_camera_imaging.fps
    b_total = len(basis_rows)
    b_start = round(b_lt.load_start_s * b_fps)
    b_sep = round(b_lt.final_separation_s * b_fps) if b_lt.final_separation_s is not None else (b_total - 1)

    t_lt = spec.loading_timeline
    t_fps = spec.studio_camera_imaging.fps
    t_total = spec.total_frames
    t_start = round(t_lt.load_start_s * t_fps)
    t_sep = round(t_lt.final_separation_s * t_fps) if t_lt.final_separation_s is not None else (t_total - 1)

    def map_index(i: int) -> float:
        if i <= t_start:
            return float(b_start) * (i / max(1, t_start))
        if t_lt.final_separation_s is not None and i >= t_sep:
            post_frac = min(1.0, (i - t_sep) / max(1, (t_total - 1) - t_sep))
            return float(b_sep) + post_frac * max(0, (b_total - 1) - b_sep)
        p = (i - t_start) / max(1, (t_sep - 1) - t_start)
        return float(b_start) + p * max(1, (b_sep - 1) - b_start)

    src_idx = np.arange(b_total, dtype=np.float64)
    mapped_s = np.array([map_index(i) for i in range(t_total)], dtype=np.float64)

    numeric_cols = [c for c in CSV_COLUMNS if c not in ("frame_idx", "time_sec", "curve_regime")]
    src_arrays = {c: np.array([r[c] for r in basis_rows], dtype=np.float64) for c in numeric_cols}

    new_rows: list[dict[str, Any]] = []
    for i in range(t_total):
        ms = float(mapped_s[i])
        nearest = min(b_total - 1, max(0, round(ms)))
        row: dict[str, Any] = {
            "frame_idx": i,
            "time_sec": round(i / t_fps, 6),
            "curve_regime": basis_rows[nearest]["curve_regime"],
        }
        for c in numeric_cols:
            if t_lt.final_separation_s is not None and i >= t_sep and c in ("load_kN", "eng_stress_MPa", "true_stress_MPa", "nominal_load_norm"):
                row[c] = 0.0
            else:
                val = float(np.interp(ms, src_idx, src_arrays[c]))
                row[c] = round(val, 4 if "MPa" in c else 6)
        new_rows.append(row)

    csv_path = out_dir / "curves" / f"{spec.sample_id}.csv"
    write_curve_csv(csv_path, new_rows)

    remapped_npz = dict(basis_npz)
    if "frame_fea_s" in basis_npz:
        b_fea_s = basis_npz["frame_fea_s"]
        new_fea_s = np.empty(t_total, dtype=np.float64)
        for i in range(t_total):
            if t_lt.final_separation_s is not None and i >= t_sep:
                new_fea_s[i] = -1.0
            else:
                valid_mask = b_fea_s >= 0.0
                valid_x = src_idx[valid_mask]
                valid_y = b_fea_s[valid_mask]
                new_fea_s[i] = float(np.interp(min(float(valid_x[-1]), mapped_s[i]), valid_x, valid_y))
        remapped_npz["frame_fea_s"] = new_fea_s
    if "frame_coast_mm" in basis_npz:
        remapped_npz["frame_coast_mm"] = np.interp(mapped_s, src_idx, basis_npz["frame_coast_mm"])

    npz_path = out_dir / "trajectories" / f"{spec.sample_id}_field.npz"
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(npz_path, **remapped_npz)

    basis_md: MeasuredDeformation = basis_pkg.populated_spec.loading_timeline.measured_deformation
    populated_spec = spec.with_measured_deformation(replace(basis_md))
    summary = {
        **basis_pkg.summary,
        "remapped_from": basis_pkg.sample_id,
        "total_frames": t_total,
        "duration_s": t_lt.duration_s,
    }
    meta_path = out_dir / "curves" / f"{spec.sample_id}_meta.json"
    meta_payload = {
        "sample_id": spec.sample_id,
        "provenance": f"remapped_from:{basis_pkg.provenance}:{basis_pkg.sample_id}",
        "populated_spec": populated_spec.to_dict(),
        "summary": summary,
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    png_path = None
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
