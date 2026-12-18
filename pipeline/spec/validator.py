"""
Cross-layer physical law, structural Train/Val isolation, and anti-reskin batch diversity validator.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import fields, replace
from typing import Any

from .definitions import (
    PoolKind,
    SampleSpec,
    StudioCameraSpec,
    experiment_physics_fingerprint,
)
from .geometry import compute_cfrp_tow_break_z_mm

TRAIN_MACHINE_ASSETS = frozenset({"train_wide_slate_dual_col", "train_single_col_cantilever"})
VAL_MACHINE_ASSETS = frozenset({"val_compact_charcoal_portal"})

TRAIN_GRIP_ASSETS = frozenset({"train_flat_bolted_plate", "train_clevis_pin_grip"})
VAL_GRIP_ASSETS = frozenset({"val_hydraulic_serrated_wedge"})

TRAIN_BACKGROUNDS = frozenset({"冷灰工业墙", "简化纯色板"})
VAL_BACKGROUNDS = frozenset({"暖石光学实验台"})

TRAIN_LIGHTING = frozenset({"正面工业柔光", "侧逆轮廓柔光"})
VAL_LIGHTING = frozenset({"三点光学实验室柔光"})

_TRAIN_MACHINE_TYPE_BY_ASSET = {
    "train_wide_slate_dual_col": "双柱工业机架",
    "train_single_col_cantilever": "单柱装置",
}
_TRAIN_GRIP_TYPE_BY_ASSET = {
    "train_flat_bolted_plate": "平板螺栓压夹",
    "train_clevis_pin_grip": "销轴连接楔夹",
}


class ValidationError(ValueError):
    """Raised when a SampleSpec or batch violates physics, timeline, isolation, or diversity contracts."""


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise ValidationError(msg)


def audit_isolation_pool_disjointness() -> dict[str, bool]:
    """Verify Train (1A + Track 2) vs Val (1B) asset registries are strictly mutually exclusive."""
    _check(TRAIN_MACHINE_ASSETS.isdisjoint(VAL_MACHINE_ASSETS), "Machine asset pools overlap")
    _check(TRAIN_GRIP_ASSETS.isdisjoint(VAL_GRIP_ASSETS), "Grip asset pools overlap")
    _check(TRAIN_BACKGROUNDS.isdisjoint(VAL_BACKGROUNDS), "Background pools overlap")
    _check(TRAIN_LIGHTING.isdisjoint(VAL_LIGHTING), "Lighting pools overlap")
    return {
        "machines_disjoint": True,
        "grips_disjoint": True,
        "backgrounds_disjoint": True,
        "lighting_disjoint": True,
    }


def randomize_studio_for_sample(
    base_studio: StudioCameraSpec,
    *,
    seed: int,
    pool: PoolKind,
) -> StudioCameraSpec:
    """
    Deterministically vary background, machine/grip assets, lighting, and camera view within
    the sample's legal Train/Val isolation pool so visual staging co-varies with physical changes.
    """
    rng = random.Random(seed ^ 0x5F3759DF)
    if pool == "train":
        machine_asset = rng.choice(sorted(TRAIN_MACHINE_ASSETS))
        grip_asset = rng.choice(sorted(TRAIN_GRIP_ASSETS))
        bg = rng.choice(sorted(TRAIN_BACKGROUNDS))
        lighting = rng.choice(sorted(TRAIN_LIGHTING))
        band = rng.choice(("pos", "neg"))
        azimuth = round(rng.uniform(8.5, 27.5) if band == "pos" else rng.uniform(-27.5, -16.5), 2)
        elevation = round(rng.uniform(-4.5, 5.5), 2)
        lens_band = rng.choice(("wide", "tele"))
        lens_mm = round(rng.uniform(38.0, 62.0) if lens_band == "wide" else rng.uniform(96.0, 108.0), 1)
        return replace(
            base_studio,
            machine_type=_TRAIN_MACHINE_TYPE_BY_ASSET[machine_asset],  # type: ignore[arg-type]
            grip_type=_TRAIN_GRIP_TYPE_BY_ASSET[grip_asset],  # type: ignore[arg-type]
            machine_asset_id=machine_asset,
            grip_asset_id=grip_asset,
            background_type=bg,  # type: ignore[arg-type]
            lighting_preset=lighting,  # type: ignore[arg-type]
            azimuth_deg=azimuth,
            elevation_deg=elevation,
            projection_and_lens=("透视", lens_mm),
            offset_xy=(round(rng.uniform(-0.04, 0.04), 3), round(rng.uniform(-0.04, 0.04), 3)),
        )

    azimuth = round(rng.uniform(-13.5, -6.5), 2)
    elevation = round(rng.uniform(-3.0, 4.0), 2)
    lens_mm = round(rng.uniform(69.0, 77.0), 1)
    return replace(
        base_studio,
        machine_type="门式机架",
        grip_type="液压锯齿楔形",
        machine_asset_id="val_compact_charcoal_portal",
        grip_asset_id="val_hydraulic_serrated_wedge",
        background_type="暖石光学实验台",
        lighting_preset="三点光学实验室柔光",
        azimuth_deg=azimuth,
        elevation_deg=elevation,
        projection_and_lens=("透视", lens_mm),
        offset_xy=(round(rng.uniform(-0.03, 0.03), 3), round(rng.uniform(-0.03, 0.03), 3)),
    )


def classify_fracture_site_mm(
    z_mm: float,
    gauge_span_mm: tuple[float, float],
    free_length_mm: float,
    *,
    grip_root_margin_mm: float = 4.0,
) -> str:
    """Classify fracture z-coordinate against gauge span [g0, g1] and grip root ±(L/2 - margin)."""
    g0, g1 = float(gauge_span_mm[0]), float(gauge_span_mm[1])
    half_free = 0.5 * float(free_length_mm)
    zf = float(z_mm)
    if g0 <= zf <= g1:
        return "标距内"
    if abs(zf) >= half_free - grip_root_margin_mm:
        return "夹口根部"
    return "标距外非根部"


def validate_sample(spec: SampleSpec, *, allow_populated_d2_d6: bool = False) -> None:
    """Validate decoupled ExperimentSpec + ProductionSpec + cross-layer invariants."""
    audit_isolation_pool_disjointness()

    ms = spec.experiment.material_specimen
    ac = spec.experiment.apparatus_clamp
    fr = spec.experiment.failure_rule
    tl = spec.production.timeline
    sc = spec.production.studio
    sv = spec.production.solver
    md = spec.measured_deformation

    # 1. Track <-> Pool & Namespace / Seed Isolation
    if spec.track in ("1A", "2"):
        _check(spec.pool == "train", f"Track {spec.track} must map to pool='train', got {spec.pool!r}")
        _check(
            spec.sample_id.startswith(("t1a_", "vtrain_")),
            f"Train sample_id must start with t1a_ or vtrain_: {spec.sample_id!r}",
        )
        _check(100_000_000 <= spec.seed <= 799_999_999, f"Train seed out of [1e8, 8e8): {spec.seed}")
    elif spec.track == "1B":
        _check(spec.pool == "val", f"Track 1B must map to pool='val', got {spec.pool!r}")
        _check(
            spec.sample_id.startswith(("t1b_", "veval_")),
            f"Val sample_id must start with t1b_ or veval_: {spec.sample_id!r}",
        )
        _check(900_000_000 <= spec.seed <= 999_999_999, f"Val seed out of [9e8, 1e9): {spec.seed}")
    else:
        raise ValidationError(f"Unknown track: {spec.track!r}")

    # 2. Render Engine & Structural Asset/Camera Isolation
    if spec.track in ("1A", "1B"):
        _check(
            sc.render_style == "blender_eevee_pbr",
            f"Track {spec.track} requires 'blender_eevee_pbr', got {sc.render_style!r}",
        )
    else:
        _check(
            sc.render_style in ("blender_eevee_pbr", "blender_workbench"),
            f"Invalid Track 2 render_style: {sc.render_style!r}",
        )

    proj, lens = sc.projection_and_lens
    if spec.pool == "train":
        _check(sc.machine_asset_id in TRAIN_MACHINE_ASSETS, f"Train forbidden machine_asset_id: {sc.machine_asset_id}")
        _check(sc.grip_asset_id in TRAIN_GRIP_ASSETS, f"Train forbidden grip_asset_id: {sc.grip_asset_id}")
        _check(sc.background_type in TRAIN_BACKGROUNDS, f"Train forbidden background_type: {sc.background_type}")
        _check(sc.lighting_preset in TRAIN_LIGHTING, f"Train forbidden lighting_preset: {sc.lighting_preset}")
        if proj == "透视":
            _check(
                lens is not None and (35.0 <= lens <= 64.0 or 95.0 <= lens <= 110.0),
                f"Train perspective lens_mm must stay outside Val [68,78] band: {lens}",
            )
            _check(
                (8.0 <= sc.azimuth_deg <= 28.0) or (-28.0 <= sc.azimuth_deg <= -16.0),
                f"Train azimuth_deg must stay outside Val [-14,-6] band: {sc.azimuth_deg}",
            )
    else:
        _check(sc.machine_asset_id in VAL_MACHINE_ASSETS, f"Val forbidden machine_asset_id: {sc.machine_asset_id}")
        _check(sc.grip_asset_id in VAL_GRIP_ASSETS, f"Val forbidden grip_asset_id: {sc.grip_asset_id}")
        _check(sc.background_type in VAL_BACKGROUNDS, f"Val forbidden background_type: {sc.background_type}")
        _check(sc.lighting_preset in VAL_LIGHTING, f"Val forbidden lighting_preset: {sc.lighting_preset}")
        _check(proj == "透视" and lens is not None and 68.0 <= lens <= 78.0, f"Val lens must be 68..78mm: {lens}")
        _check(-14.0 <= sc.azimuth_deg <= -6.0, f"Val azimuth_deg must be in [-14, -6]: {sc.azimuth_deg}")

    # 3. Specimen Geometry & Constitutive Sanity (ExperimentSpec)
    _check(
        ms.profile == "平板" and ms.section_shape == "矩形" and ms.geometric_feature == "无特征",
        f"Milestone 1 solver & renderer support rectangular flat bars without cutouts "
        f"(profile='平板', section_shape='矩形', geometric_feature='无特征'); "
        f"got profile={ms.profile!r}, section_shape={ms.section_shape!r}, geometric_feature={ms.geometric_feature!r}",
    )
    _check(ms.free_length_mm >= 40.0 and ms.width_mm > 0.5, "Invalid free_length_mm or width_mm")
    if ms.section_shape == "圆形":
        _check(ms.thickness_mm is None, "Circular section must have thickness_mm=None")
    else:
        _check(ms.thickness_mm is not None and ms.thickness_mm > 0.05, "Rectangular/sheet requires thickness_mm > 0")
    g0, g1 = ms.gauge_span_mm
    half_free = 0.5 * ms.free_length_mm
    _check(g0 < g1 and g0 >= -half_free + 2.0 and g1 <= half_free - 2.0, "gauge_span_mm must lie inside free_length_mm")
    _check(
        abs(ms.imperfection_center_z_mm) <= half_free - 8.0,
        f"imperfection_center_z_mm {ms.imperfection_center_z_mm} must stay >= 8mm inside free span ±{half_free}",
    )
    _check(ms.elastic_modulus_MPa > 10.0 and 0.0 <= ms.poisson_ratio < 0.5, "Invalid E or nu")
    _check(ac.embed_length_mm >= 8.0 and ac.machine_stiffness_kN_per_mm > 1.0, "Invalid embed or machine stiffness")

    # 4. Dependent Deformation D2-D6 Control & Solver Routing
    if not allow_populated_d2_d6:
        for f in fields(md):
            _check(
                getattr(md, f.name) is None,
                f"Input spec forbids manually specifying D2-D6 ({f.name}); must remain None until solved",
            )

    _check(sv.timeout_sec > 0, f"Solver timeout_sec must be > 0, got {sv.timeout_sec}")
    _check(0.0 < sv.max_ke_ie_ratio <= 0.05, f"Solver max_ke_ie_ratio must lie in (0, 0.05], got {sv.max_ke_ie_ratio}")
    _check(1 <= sv.mpi_ranks <= 8, f"Solver mpi_ranks must lie in [1, 8] to avoid MPI spin-lock contention, got {sv.mpi_ranks}")
    if sv.backend == "opencourant":
        _check(
            isinstance(sv.opencourant_digest, str) and sv.opencourant_digest.strip().startswith("sha256:"),
            f"OpenCourant solver requires a pinned sha256 opencourant_digest (empty/None disables pinning); got {sv.opencourant_digest!r}",
        )

    _check(ac.slip_mode in ("natural", "gradual_release", "sudden_release", "specimen_recoil"), "Invalid slip_mode")
    if ac.slip_mode != "natural":
        _check(ac.clamp_state == "未夹紧", "Release slip_mode requires 未夹紧")
        _check(ac.serration_pitch_mm > 0, "Invalid release serration pitch")
        if ac.slip_mode == "specimen_recoil":
            _check(spec.archetype == "recoil_preview" and spec.pool == "val" and spec.variant == "pos",
                   "Recoil is a preview only, outside A11 batch admission")
            _check(ms.preset_id == "elastic_polymer_strip" and ms.material_family == "高分子"
                   and ms.profile == "平板" and (g0, g1) == (-half_free / 2, half_free / 2)
                   and sc.surface_finish == "丝光高分子", "Recoil requires the polymer strip and quarter gauges")
            _check(0 < fr.coasting_disp_mm <= 0.05 * ac.embed_length_mm
                   and round(tl.coasting_duration_s * tl.fps) == 3, "Invalid recoil coast")
        else:
            _check(ms.material_family == "金属" and ms.profile == "平板" and ms.yield_stress_MPa is not None,
                   "Release slip_mode requires an elastic metal plate with a yield limit")
    if ac.clamp_state == "未夹紧":
        _check(
            sv.backend == "opencourant",
            f"Unclamped stick-slip requires backend='opencourant', got {sv.backend!r}",
        )
        _check(
            ac.static_friction_limit_kN is not None and ac.static_friction_limit_kN > 0.0,
            "Unclamped mode requires positive static_friction_limit_kN",
        )
        _check(fr.outcome == "未呈现破坏", "Unclamped slip specimen must have outcome='未呈现破坏'")
    elif ms.material_family == "复材" and fr.delam_stages:
        _check(
            sv.backend == "opencourant",
            f"CFRP delamination requires backend='opencourant', got {sv.backend!r}",
        )

    _check(
        ac.load_axis == "竖直" and ac.motion_mode == "下定上动",
        f"Current studio/solver supports load_axis='竖直' and motion_mode='下定上动'; got ({ac.load_axis!r}, {ac.motion_mode!r})",
    )

    # 5. Director Timeline Bounds (ProductionSpec.timeline)
    is_slip_driver = ac.clamp_state == "未夹紧"
    is_cfrp_driver = (not is_slip_driver) and (ms.material_family == "复材") and (sv.backend == "opencourant")
    if ac.slip_mode != "natural":
        _check(tl.displacement_profile == "分阶段变化", "Release requires displacement_profile='分阶段变化'")
        _check(fr.machine_stop_rule == "短续行自动停机", "Release requires machine_stop_rule='短续行自动停机'")
        _check(0.0 < fr.coasting_disp_mm < max(6.0, 0.375 * ac.embed_length_mm)
               and round(tl.coasting_duration_s * tl.fps) >= 1, "Invalid release coasting distance or duration")
    elif is_slip_driver or is_cfrp_driver:
        driver_label = "unclamped slip (rigid_slide)" if is_slip_driver else "CFRP laminate (multi_tow_rigid)"
        _check(
            tl.displacement_profile == "近似匀速",
            f"Timeline displacement_profile={tl.displacement_profile!r} is not implemented for {driver_label}; "
            "only '近似匀速' is supported.",
        )
    else:
        _check(
            tl.displacement_profile in ("近似匀速", "弹塑双段匀速"),
            f"Milestone 1 field_3d timeline scheduler supports displacement_profile in ('近似匀速', '弹塑双段匀速'); "
            f"got {tl.displacement_profile!r}",
        )
    _check(tl.duration_s >= 5.0 and 0.1 <= tl.load_start_s < 0.6 * tl.duration_s, "Invalid duration_s / load_start_s")
    if fr.outcome == "完全断裂":
        _check(
            fr.site_class in ("标距内", "标距外非根部"),
            f"Milestone 1 fracture site_class must be '标距内' or '标距外非根部' "
            f"(fracture center stays >= 9mm inside free span away from grip roots); got {fr.site_class!r}",
        )
        _check(
            abs(fr.site_coord_mm) <= half_free - 9.0,
            f"Fracture site_coord_mm ({fr.site_coord_mm}) must stay >= 9.0mm inside free span ±{half_free}",
        )
        expected_site_class = classify_fracture_site_mm(fr.site_coord_mm, ms.gauge_span_mm, ms.free_length_mm)
        _check(
            expected_site_class == fr.site_class,
            f"Fracture site_class={fr.site_class!r} contradicts site_coord_mm={fr.site_coord_mm} "
            f"for gauge_span_mm={ms.gauge_span_mm} (classified as {expected_site_class!r})",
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
            _check(
                tow_classes == {fr.site_class},
                f"CFRP fracture zone spans [{float(z_breaks.min()):.3f}, {float(z_breaks.max()):.3f}] mm "
                f"(classes={sorted(tow_classes)}), crossing out of configured site_class={fr.site_class!r} "
                f"for gauge_span_mm={ms.gauge_span_mm}",
            )
        _check(
            tl.first_event_s is not None and tl.final_separation_s is not None,
            "Complete fracture requires first_event_s and final_separation_s",
        )
        _check(
            tl.post_observe_s is not None,
            "Complete fracture requires non-null post_observe_s",
        )
        expected_post_s = tl.duration_s - tl.final_separation_s
        _check(
            abs(tl.post_observe_s - expected_post_s) <= 0.10,
            f"Timeline post_observe_s ({tl.post_observe_s:.4f}s) must match duration_s - final_separation_s "
            f"({expected_post_s:.4f}s) within 0.10s",
        )
        _check(
            fr.progression_steps is not None and fr.progression_steps >= 1,
            "Complete fracture requires progression_steps >= 1",
        )
        f_start_q = round(tl.load_start_s * tl.fps)
        f_event_q = round(tl.first_event_s * tl.fps)
        f_frac_q = round(tl.final_separation_s * tl.fps)
        if is_cfrp_driver:
            # CFRP multi_tow_rigid derives tear onset from progression_steps, allowing 1-step (same frame)
            # or 2-step (adjacent frame) brittle snap when delam_stages is empty.
            _check(
                tl.load_start_s < tl.first_event_s <= tl.final_separation_s < tl.duration_s - 1.0,
                "Non-monotonic fracture timeline (must satisfy load_start_s < first_event_s <= final_separation_s)",
            )
            f_tear_q = f_frac_q - (fr.progression_steps - 1)
            _check(
                f_start_q < f_event_q <= f_tear_q <= f_frac_q,
                f"Quantized CFRP fracture frames inconsistent: load_start=F{f_start_q}, "
                f"first_event=F{f_event_q}, tear_onset=F{f_tear_q}, separation=F{f_frac_q} at fps={tl.fps}",
            )
        else:
            # field_3d anchors first_event_s onto an interior pre-fracture FEA state, requiring distinct frames
            # for load_start < first_event < final_loaded (f_frac - 1) < separation (f_frac).
            _check(
                tl.load_start_s < tl.first_event_s < tl.final_separation_s < tl.duration_s - 1.0,
                "Non-monotonic fracture timeline (must satisfy load_start_s < first_event_s < final_separation_s)",
            )
            _check(
                f_start_q < f_event_q < f_frac_q - 1,
                f"Quantized fracture timeline frames cannot represent distinct load_start (F{f_start_q}), "
                f"first_event (F{f_event_q}), final loaded frame (F{f_frac_q - 1}), and separation (F{f_frac_q}) at fps={tl.fps}",
            )
            _check(
                abs(fr.site_coord_mm - ms.imperfection_center_z_mm) <= 2.0,
                f"field_3d fracture site_coord_mm ({fr.site_coord_mm}) must stay aligned within 2.0mm of "
                f"imperfection_center_z_mm ({ms.imperfection_center_z_mm}) so solved neck matches rendered split",
            )
            imp_site_class = classify_fracture_site_mm(ms.imperfection_center_z_mm, ms.gauge_span_mm, ms.free_length_mm)
            _check(
                imp_site_class == fr.site_class,
                f"field_3d imperfection_center_z_mm ({ms.imperfection_center_z_mm}) classifies as {imp_site_class!r}, "
                f"contradicting site_class={fr.site_class!r}",
            )
        if ms.material_family == "复材" and fr.progression_steps > 1:
            n_tows_total = ms.tow_grid[0] * ms.tow_grid[1]
            _check(
                fr.progression_steps <= n_tows_total,
                f"CFRP progression_steps ({fr.progression_steps}) cannot exceed total tow count ({n_tows_total})",
            )
        tear_onset_s = tl.final_separation_s - (fr.progression_steps - 1) / tl.fps
        _check(tear_onset_s > tl.load_start_s + 0.1, "progression_steps begins before or too close to load_start_s")
        if fr.machine_stop_rule == "短续行自动停机":
            _check(
                tl.final_separation_s + tl.coasting_duration_s <= tl.duration_s - 0.2,
                "Post-fracture coasting exceeds video duration_s",
            )
    elif fr.outcome == "未呈现破坏":
        _check(
            fr.site_class == "不适用",
            f"Intact specimen (outcome='未呈现破坏') must set site_class='不适用', got {fr.site_class!r}",
        )
        _check(
            tl.final_separation_s is None and fr.progression_steps is None and fr.free_shard_count == 0,
            "Intact specimen cannot have G4, E8, or free_shard_count > 0",
        )
        _check(
            not fr.delam_stages,
            "Intact specimen (outcome='未呈现破坏') cannot configure delamination damage stages",
        )
        if is_slip_driver or tl.first_event_s is not None:
            eff_first_s = tl.first_event_s if tl.first_event_s is not None else max(tl.load_start_s + 0.5, 2.6)
            f_start_q = round(tl.load_start_s * tl.fps)
            f_event_q = round(eff_first_s * tl.fps)
            total_f = spec.total_frames
            _check(
                tl.load_start_s < eff_first_s < tl.duration_s - 0.2 and f_start_q < f_event_q < total_f - 1,
                f"Intact/slip first_event_s={eff_first_s} (F{f_event_q}) must lie strictly between "
                f"load_start_s={tl.load_start_s} (F{f_start_q}) and video end (F{total_f - 1})",
            )
    else:
        raise ValidationError(
            f"Outcome {fr.outcome!r} (partial crack bridge) is scheduled for Milestone 2 and not yet active"
        )

    # 6. High-Stiffness Rigidity, Delam Progress, & Bullet Energy Budget Redlines
    is_high_stiffness_or_brittle = (
        ms.elastic_modulus_MPa >= 50_000.0
        or fr.mechanism in ("脆性断裂", "界面脱粘", "爆炸性断裂")
        or ms.material_family in ("复材", "陶瓷")
    )
    if is_high_stiffness_or_brittle:
        _check(
            not fr.allow_flexible_bending,
            f"High-stiffness/brittle specimen (E={ms.elastic_modulus_MPa} MPa) forbids allow_flexible_bending=True",
        )
        _check(
            fr.post_oscillation_amp == 0.0,
            f"High-stiffness/brittle specimen forbids post_oscillation_amp > 0 (got {fr.post_oscillation_amp})",
        )
        _check(
            fr.delam_opening_style in ("none", "rigid_straight_wedge"),
            f"Delamination on rigid laminate must be 'rigid_straight_wedge', got {fr.delam_opening_style!r}",
        )
        _check(
            fr.snap_duration_frames in (1, 2),
            f"Rigid snap_duration_frames must be 1 or 2 frames, got {fr.snap_duration_frames}",
        )

    if fr.free_shard_count > 0:
        _check(
            fr.free_segment_motion == "Bullet刚体崩飞落台",
            "free_shard_count > 0 requires free_segment_motion='Bullet刚体崩飞落台'",
        )
        _check(0.0 < fr.eta_ke_max <= 0.35, f"Bullet kinetic energy fraction eta_ke_max must be in (0, 0.35]: {fr.eta_ke_max}")
        _check(all(d > 0.1 for d in fr.splinter_dimensions_mm), "Invalid splinter_dimensions_mm")

    if fr.delam_stages:
        _check(
            ms.material_family == "复材" and fr.delam_opening_style == "rigid_straight_wedge",
            "Delam stages require CFRP rigid_straight_wedge",
        )
        _check(
            len(fr.delam_stages) <= 2,
            f"OpenCourant 4-ply laminate supports at most 2 pre-peak delamination stages (2 outer plies); got {len(fr.delam_stages)}",
        )
        prev_p = 0.055
        cum_drop = 0.0
        for idx_st, st in enumerate(fr.delam_stages):
            _check(
                prev_p <= st.trigger_progress <= 0.94,
                f"Delam stage {idx_st} trigger_progress ({st.trigger_progress}) must be monotonic within [{prev_p:.3f}, 0.94]",
            )
            if idx_st > 0:
                _check(
                    st.trigger_progress >= prev_p + 0.04,
                    f"Delam stage {idx_st} trigger_progress ({st.trigger_progress}) too close to previous ({prev_p})",
                )
            _check(
                0.10 <= st.stiffness_drop_frac <= 0.36,
                f"stiffness_drop_frac ({st.stiffness_drop_frac}) must lie in supported 4-ply thickness range [0.10, 0.36]",
            )
            _check(0.5 <= st.wedge_angle_deg <= 12.0, f"Rigid wedge angle out of realistic [0.5, 12] deg: {st.wedge_angle_deg}")
            cum_drop += st.stiffness_drop_frac
            prev_p = st.trigger_progress
        _check(cum_drop < 0.70, f"Cumulative delamination stiffness drop >= 70%: {cum_drop:.3f}")

    # 7. Imaging & Pixel Budget Invariants
    w, h = sc.resolution
    _check(w % 2 == 0 and h % 2 == 0 and w >= 160 and h >= 160, f"Resolution must be even integers >=160: {sc.resolution}")
    _check(w * h <= 865_000, f"Pixel area {w * h} exceeds downstream ceiling 865,000 px ({sc.resolution})")
    _check(sc.motion_blur_shutter == 0.0 or fr.mechanism == "爆炸性断裂", "Motion blur must stay 0.0 except optional explosive shards")
    _check(math.isfinite(sc.defocus_radius_px) and sc.defocus_radius_px >= 0.0, "Invalid defocus_radius_px")
    _check(
        sc.occlusion == "无" and sc.defocus_radius_px == 0.0,
        f"Milestone 1 renderer requires occlusion='无' and defocus_radius_px=0.0; got occlusion={sc.occlusion!r}, defocus_radius_px={sc.defocus_radius_px}",
    )
    _check(
        sc.markers in ("无", "标准双标距细线", "双标距线+哑光夹口咬痕带"),
        f"Milestone 1 renderer supports markers in ('无', '标准双标距细线', '双标距线+哑光夹口咬痕带'); got {sc.markers!r}",
    )
    if ac.clamp_state == "未夹紧":
        _check(
            sc.markers == "双标距线+哑光夹口咬痕带",
            f"Unclamped slip (A11) requires jaw scuff-band reference markers='双标距线+哑光夹口咬痕带'; got {sc.markers!r}",
        )


def validate_batch_diversity(specs: Sequence[SampleSpec]) -> dict[str, Any]:
    """
    Enforce the anti-reskin batch invariant:
      - Within the training pool, no two distinct samples may share an identical physical
        ExperimentSpec fingerprint (i.e. forbidding 'same tensile physics, only swapped background/duration').
    """
    seen_train: dict[str, str] = {}
    fingerprints: dict[str, str] = {}
    for spec in specs:
        validate_sample(spec, allow_populated_d2_d6=any(getattr(spec.measured_deformation, f.name) is not None for f in fields(spec.measured_deformation)))
        fp = experiment_physics_fingerprint(spec.experiment)
        fingerprints[spec.sample_id] = fp
        if spec.pool == "train":
            prev_id = seen_train.get(fp)
            if prev_id is not None and prev_id != spec.sample_id:
                raise ValidationError(
                    f"Duplicate physical experiment detected in train batch: {spec.sample_id!r} shares identical "
                    f"ExperimentSpec physics fingerprint ({fp[:12]}) with {prev_id!r}. "
                    "Vary specimen/constitutive/clamping physics alongside randomized studio staging instead of reskinning."
                )
            seen_train[fp] = spec.sample_id
    return {
        "total_samples": len(specs),
        "unique_train_physics": len(seen_train),
        "fingerprints": fingerprints,
    }
