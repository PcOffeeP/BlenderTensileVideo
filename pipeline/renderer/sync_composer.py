"""
Fast side-by-side live-curve synchronization verification MP4 composer ('左纯净视频｜右实时动态红点曲线').

Lazy-imports matplotlib & PIL inside compose_sync_verification_video() so CI / headless Blender
can import pipeline.renderer cleanly without matplotlib installed.
"""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from pipeline.blocks.definitions import ComposedSampleSpec
from pipeline.trajectories.package import load_curve_csv_rows


def _load_font(size: int):
    from PIL import ImageFont

    for candidate in (
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ):
        p = Path(candidate)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                continue
    return ImageFont.load_default()


def _to_px(ax, xs: np.ndarray, ys: np.ndarray, img_h: int) -> np.ndarray:
    pts = ax.transData.transform(np.column_stack([xs, ys]))
    out = np.empty_like(pts)
    out[:, 0] = pts[:, 0]
    out[:, 1] = img_h - pts[:, 1]
    return out


def compose_sync_verification_video(
    spec: ComposedSampleSpec,
    pure_mp4: Path,
    csv_path: Path,
    out_sync_mp4: Path,
    *,
    decoded_strip_jpg: Path | None = None,
) -> dict[str, Any]:
    """Pipe pure MP4 + live red-dot curve dashboard directly into ffmpeg (~3s for 600 frames)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from PIL import Image, ImageDraw

    plt.rcParams["font.sans-serif"] = ["PingFang SC", "Hiragino Sans GB", "Heiti TC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    left_w, height = spec.studio_camera_imaging.resolution
    right_w = 640
    full_w = left_w + right_w
    hud_h = 68
    plot_h = height - hud_h
    fps = spec.studio_camera_imaging.fps

    rows = load_curve_csv_rows(csv_path)
    n_frames = len(rows)
    t = np.array([r["time_sec"] for r in rows])
    disp = np.array([r["crosshead_disp_mm"] for r in rows])
    g_el = np.array([r["gauge_elong_mm"] for r in rows])
    load = np.array([r["load_kN"] for r in rows])
    s_eng = np.array([r["eng_stress_MPa"] for r in rows])
    s_true = np.array([r["true_stress_MPa"] for r in rows])
    e_eng = np.array([r["extensometer_strain"] for r in rows]) * 100.0
    e_true = np.array([r["true_strain"] for r in rows]) * 100.0
    a_rat = np.array([r["min_area_ratio"] for r in rows])

    dpi = 100
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(right_w / dpi, plot_h / dpi), dpi=dpi)
    fig.patch.set_facecolor("#F8FAFC")

    ax1.set_facecolor("#FFFFFF")
    ax1.plot(disp, load, color="#CBD5E1", lw=2.0)
    ax1.set_title("① 实时载荷 - 横梁位移 (F - ΔL)", fontsize=11, fontweight="bold")
    ax1.set_xlabel("横梁总位移 ΔL (mm)", fontsize=9.5)
    ax1.set_ylabel("载荷 F (kN)", fontsize=9.5)
    ax1.grid(True, alpha=0.3, linestyle="--")

    ax2.set_facecolor("#FFFFFF")
    if spec.apparatus_clamp.clamp_state == "未夹紧":
        ax2.plot(t, disp, color="#CBD5E1", lw=1.8)
        ax2.plot(t, g_el, color="#FDE68A", lw=1.8)
        ax2.set_title("② 横梁总位移 vs 标距材料伸长 (滑移分叉)", fontsize=11, fontweight="bold")
        ax2.set_xlabel("时间 t (s)", fontsize=9.5)
        ax2.set_ylabel("位移 / 伸长 (mm)", fontsize=9.5)
        trace2_a = (t, disp, "#1E293B")
        trace2_b = (t, g_el, "#D97706")
    elif spec.material_specimen.material_family == "复材":
        ax2.plot(t, a_rat, color="#DDD6FE", lw=2.0)
        ax2.set_title("② 有效承载碳纤核芯截面比 (A_surv / A_0)", fontsize=11, fontweight="bold")
        ax2.set_xlabel("时间 t (s)", fontsize=9.5)
        ax2.set_ylabel("承载面积比", fontsize=9.5)
        ax2.set_ylim(-0.05, 1.08)
        trace2_a = (t, a_rat, "#7C3AED")
        trace2_b = None
    else:
        pre = load > 1e-4
        ax2.plot(e_eng[pre], s_eng[pre], color="#CCFBF1", lw=2.0)
        ax2.plot(e_true[pre], s_true[pre], color="#FECACA", lw=2.0)
        ax2.set_title("② 工程应力-应变 vs 真应力-真应变", fontsize=11, fontweight="bold")
        ax2.set_xlabel("应变 (%)", fontsize=9.5)
        ax2.set_ylabel("应力 (MPa)", fontsize=9.5)
        trace2_a = (e_eng, s_eng, "#0F766E")
        trace2_b = (e_true, s_true, "#DC2626")
    ax2.grid(True, alpha=0.3, linestyle="--")

    fig.tight_layout(pad=1.2)
    fig.canvas.draw()
    px1 = _to_px(ax1, disp, load, plot_h)
    px2_a = _to_px(ax2, trace2_a[0], trace2_a[1], plot_h)
    px2_b = _to_px(ax2, trace2_b[0], trace2_b[1], plot_h) if trace2_b is not None else None

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    bg_plot = Image.open(buf).convert("RGB").resize((right_w, plot_h))

    font_title = _load_font(14)
    font_hud = _load_font(12)

    dec_cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(pure_mp4),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    out_sync_mp4.parent.mkdir(parents=True, exist_ok=True)
    enc_cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{full_w}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out_sync_mp4),
    ]

    dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE)
    enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE)
    assert dec.stdout is not None and enc.stdin is not None

    frame_bytes = left_w * height * 3
    captured_strip: list[tuple[int, Image.Image]] = []
    strip_targets = {0, round(0.55 * n_frames), round(0.685 * n_frames), round(0.690 * n_frames), round(0.71 * n_frames), n_frames - 15}

    for idx in range(n_frames):
        raw = dec.stdout.read(frame_bytes)
        if len(raw) < frame_bytes:
            break
        left_im = Image.frombytes("RGB", (left_w, height), raw)
        canvas = Image.new("RGB", (full_w, height), (15, 23, 42))
        canvas.paste(left_im, (0, 0))

        panel = Image.new("RGB", (right_w, height), (15, 23, 42))
        panel.paste(bg_plot, (0, hud_h))
        draw = ImageDraw.Draw(panel)

        r = rows[idx]
        badge = f"Track {spec.track} ({spec.pool.upper()})"
        draw.text((14, 10), f"[{badge}] {spec.title_zh}", fill=(241, 245, 249), font=font_title)
        draw.text(
            (14, 38),
            f"F{idx:04d} | t={r['time_sec']:5.2f}s | ΔL={r['crosshead_disp_mm']:6.2f}mm | F={r['load_kN']:6.2f}kN | A/A0={r['min_area_ratio']:5.3f}",
            fill=(148, 163, 184),
            font=font_hud,
        )

        # Draw live trace 1 + red dot
        if idx >= 1:
            pts1 = [(float(px1[k, 0]), float(px1[k, 1]) + hud_h) for k in range(idx + 1)]
            draw.line(pts1, fill="#1D4ED8", width=3)
            pts2a = [(float(px2_a[k, 0]), float(px2_a[k, 1]) + hud_h) for k in range(idx + 1)]
            draw.line(pts2a, fill=trace2_a[2], width=3)
            if px2_b is not None and trace2_b is not None:
                pts2b = [(float(px2_b[k, 0]), float(px2_b[k, 1]) + hud_h) for k in range(idx + 1) if rows[k]["load_kN"] > 1e-4]
                if len(pts2b) >= 2:
                    draw.line(pts2b, fill=trace2_b[2], width=2)

        for pt in ((px1[idx, 0], px1[idx, 1] + hud_h), (px2_a[idx, 0], px2_a[idx, 1] + hud_h)):
            cx_p, cy_p = float(pt[0]), float(pt[1])
            draw.ellipse([cx_p - 5, cy_p - 5, cx_p + 5, cy_p + 5], fill="#EF4444", outline="#FFFFFF", width=2)

        canvas.paste(panel, (left_w, 0))
        enc.stdin.write(canvas.tobytes())
        if decoded_strip_jpg is not None and idx in strip_targets:
            captured_strip.append((idx, canvas.copy()))

    enc.stdin.close()
    dec.stdout.close()
    dec.wait()
    if enc.wait() != 0:
        raise RuntimeError(f"Sync video encoding failed for {out_sync_mp4}")

    if decoded_strip_jpg is not None and captured_strip:
        tw, th = 640, 288
        cols = 2
        n_rows = (len(captured_strip) + 1) // 2
        sheet = Image.new("RGB", (tw * cols, th * n_rows), (12, 16, 24))
        for k, (f_i, im) in enumerate(captured_strip):
            rr, cc = divmod(k, cols)
            sheet.paste(im.resize((tw, th), Image.Resampling.LANCZOS), (cc * tw, rr * th))
        decoded_strip_jpg.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(decoded_strip_jpg, quality=92)

    return {"sync_mp4_path": str(out_sync_mp4), "frames_composed": n_frames}
