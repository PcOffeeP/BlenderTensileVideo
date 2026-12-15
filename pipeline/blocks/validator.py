"""
Cross-block physical law & structural anti-leakage validator for ComposedSampleSpec.

Enforces all 8 /grill-me invariants mechanically before any solver or Blender process starts.
"""

from __future__ import annotations

import math
from dataclasses import fields

from .definitions import ComposedSampleSpec

TRAIN_MACHINE_ASSETS = frozenset({"train_wide_slate_dual_col", "train_single_col_cantilever"})
VAL_MACHINE_ASSETS = frozenset({"val_compact_charcoal_portal"})

TRAIN_GRIP_ASSETS = frozenset({"train_flat_bolted_plate", "train_clevis_pin_grip"})
VAL_GRIP_ASSETS = frozenset({"val_hydraulic_serrated_wedge"})

TRAIN_BACKGROUNDS = frozenset({"冷灰工业墙", "简化纯色板"})
VAL_BACKGROUNDS = frozenset({"暖石光学实验台"})

TRAIN_LIGHTING = frozenset({"正面工业柔光", "侧逆轮廓柔光"})
VAL_LIGHTING = frozenset({"三点光学实验室柔光"})


class ValidationError(ValueError):
    """Raised when a 5-block composition violates physics, timeline, or Train/Val isolation contracts."""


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


def validate_sample(spec: ComposedSampleSpec, *, allow_populated_d2_d6: bool = False) -> None:
    """Validate all 5 blocks and their cross-block physical & anti-leakage couplings."""
    audit_isolation_pool_disjointness()

    ms = spec.material_specimen
    ac = spec.apparatus_clamp
    lt = spec.loading_timeline
    fp = spec.failure_post
    sc = spec.studio_camera_imaging

    # 1. Track <-> Pool & Namespace / Seed Isolation (Q1, Q2, Q6)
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

    # 2. Render Engine & Structural Asset/Camera Isolation (Q6: no fake ΔE, strict structural split)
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
        _check(ac.machine_asset_id in TRAIN_MACHINE_ASSETS, f"Train forbidden machine_asset_id: {ac.machine_asset_id}")
        _check(ac.grip_asset_id in TRAIN_GRIP_ASSETS, f"Train forbidden grip_asset_id: {ac.grip_asset_id}")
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
        _check(ac.machine_asset_id in VAL_MACHINE_ASSETS, f"Val forbidden machine_asset_id: {ac.machine_asset_id}")
        _check(ac.grip_asset_id in VAL_GRIP_ASSETS, f"Val forbidden grip_asset_id: {ac.grip_asset_id}")
        _check(sc.background_type in VAL_BACKGROUNDS, f"Val forbidden background_type: {sc.background_type}")
        _check(sc.lighting_preset in VAL_LIGHTING, f"Val forbidden lighting_preset: {sc.lighting_preset}")
        _check(proj == "透视" and lens is not None and 68.0 <= lens <= 78.0, f"Val lens must be 68..78mm: {lens}")
        _check(-14.0 <= sc.azimuth_deg <= -6.0, f"Val azimuth_deg must be in [-14, -6]: {sc.azimuth_deg}")

    # 3. Specimen Geometry & Constitutive Sanity (Block 1)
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

    # 4. Dependent Deformation D2-D6 Control Rule (Q4) & Dual Solver Routing (Q5)
    md = lt.measured_deformation
    if not allow_populated_d2_d6:
        _check(
            lt.basis_physics_seed is None,
            "basis_physics_seed is solver-derived from Track 1A basis during Track 2 remapping and cannot be set in input specs",
        )
    if spec.track in ("1A", "1B"):
        _check(lt.solver_backend in ("calculix_3d", "contact_laminate"), f"1A/1B requires physics solver: {lt.solver_backend}")
        _check(lt.basis_trajectory_id is None, "1A/1B must solve physics directly, not remap basis_trajectory_id")
        _check(lt.basis_physics_seed is None, "1A/1B direct physics solve forbids basis_physics_seed")
        if not allow_populated_d2_d6:
            for f in fields(md):
                _check(
                    getattr(md, f.name) is None,
                    f"1A/1B forbids manually specifying D2-D6 ({f.name}); must be solver_derived (None)",
                )
    else:
        _check(
            lt.solver_backend == "basis_remap" and bool(lt.basis_trajectory_id),
            "Track 2 must set solver_backend='basis_remap' and reference a Track 1A basis_trajectory_id",
        )
        if lt.basis_physics_seed is not None:
            _check(
                100_000_000 <= lt.basis_physics_seed <= 799_999_999,
                f"Track 2 basis_physics_seed must belong to Train 1A seed range [100M, 800M), got {lt.basis_physics_seed}",
            )

    if ac.clamp_state == "未夹紧":
        _check(
            lt.solver_backend in ("contact_laminate", "basis_remap"),
            "Unclamped Coulomb stick-slip must route to 'contact_laminate' (or Track 2 'basis_remap')",
        )
        _check(
            ac.static_friction_limit_kN is not None and ac.static_friction_limit_kN > 0.0,
            "Unclamped mode requires positive static_friction_limit_kN",
        )
        _check(fp.outcome == "未呈现破坏", "Unclamped slip specimen must have outcome='未呈现破坏'")
    _check(
        ac.load_axis == "竖直" and ac.motion_mode == "下定上动",
        f"Milestone 1 composable solver/studio supports load_axis='竖直' and motion_mode='下定上动'; got ({ac.load_axis!r}, {ac.motion_mode!r})",
    )

    # 5. Timeline & Coasting Bounds (Block 3 + Block 4)
    _check(lt.duration_s >= 5.0 and 0.1 <= lt.load_start_s < 0.6 * lt.duration_s, "Invalid duration_s / load_start_s")
    if fp.outcome == "完全断裂":
        _check(
            lt.first_event_s is not None and lt.final_separation_s is not None,
            "Complete fracture requires first_event_s and final_separation_s",
        )
        _check(
            lt.load_start_s < lt.first_event_s <= lt.final_separation_s < lt.duration_s - 1.0,
            "Non-monotonic fracture timeline",
        )
        _check(
            fp.progression_frames is not None and fp.progression_frames >= 1,
            "Complete fracture requires progression_frames >= 1",
        )
        if ms.material_family == "复材" and fp.progression_frames > 1:
            n_tows_total = ms.tow_grid[0] * ms.tow_grid[1]
            _check(
                fp.progression_frames <= n_tows_total,
                f"CFRP progression_frames ({fp.progression_frames}) cannot exceed total tow count ({n_tows_total})",
            )
        tear_onset_s = lt.final_separation_s - (fp.progression_frames - 1) / sc.fps
        _check(tear_onset_s > lt.load_start_s + 0.1, "progression_frames begins before or too close to load_start_s")
        _check(
            lt.final_separation_s + fp.coasting_duration_s <= lt.duration_s - 0.2,
            "Post-fracture coasting exceeds video duration_s",
        )
    elif fp.outcome == "未呈现破坏":
        _check(
            lt.final_separation_s is None and fp.progression_frames is None and fp.free_shard_count == 0,
            "Intact specimen cannot have G4, E8, or free_shard_count > 0",
        )
    else:
        raise ValidationError(
            f"Outcome {fp.outcome!r} (partial crack bridge) is scheduled for Milestone 2 3D notch-COD solver and not yet active"
        )

    # 6. High-Stiffness Brittle / CFRP Rigidity & Bullet Energy Budget Redlines (Q3)
    is_high_stiffness_or_brittle = (
        ms.elastic_modulus_MPa >= 50_000.0
        or fp.mechanism in ("脆性断裂", "界面脱粘", "爆炸性断裂")
        or ms.material_family in ("复材", "陶瓷")
    )
    if is_high_stiffness_or_brittle:
        _check(
            not fp.allow_flexible_bending,
            f"High-stiffness/brittle specimen (E={ms.elastic_modulus_MPa} MPa) forbids allow_flexible_bending=True",
        )
        _check(
            fp.post_oscillation_amp == 0.0,
            f"High-stiffness/brittle specimen forbids post_oscillation_amp > 0 (got {fp.post_oscillation_amp})",
        )
        _check(
            fp.delam_opening_style in ("none", "rigid_straight_wedge"),
            f"Delamination on rigid laminate must be 'rigid_straight_wedge', got {fp.delam_opening_style!r}",
        )
        _check(
            fp.snap_duration_frames in (1, 2),
            f"Rigid snap_duration_frames must be 1 or 2 frames, got {fp.snap_duration_frames}",
        )

    if fp.free_shard_count > 0:
        _check(
            fp.free_segment_motion == "Bullet刚体崩飞落台",
            "free_shard_count > 0 requires free_segment_motion='Bullet刚体崩飞落台'",
        )
        _check(0.0 < fp.eta_ke_max <= 0.35, f"Bullet kinetic energy fraction eta_ke_max must be in (0, 0.35]: {fp.eta_ke_max}")
        _check(all(d > 0.1 for d in fp.splinter_dimensions_mm), "Invalid splinter_dimensions_mm")

    if fp.delam_stages:
        _check(ms.material_family == "复材" and fp.delam_opening_style == "rigid_straight_wedge", "Delam stages require CFRP rigid_straight_wedge")
        prev_t = lt.load_start_s
        load_window_s = (lt.final_separation_s if lt.final_separation_s is not None else lt.duration_s) - lt.load_start_s
        min_first_delam_s = lt.load_start_s + max(0.25, 0.055 * load_window_s)
        cum_drop = 0.0
        min_stage_gap_s = 3.0 / sc.fps
        for idx_st, st in enumerate(fp.delam_stages):
            if idx_st == 0:
                _check(
                    st.trigger_s >= min_first_delam_s - 1e-9,
                    f"First delam_stage trigger_s ({st.trigger_s}) must follow toe-in ramp (>= {min_first_delam_s:.4f}s)",
                )
            else:
                _check(
                    st.trigger_s >= prev_t + min_stage_gap_s - 1e-9,
                    f"Delam stage {idx_st} trigger_s ({st.trigger_s}) must follow previous stage ({prev_t}) by >= 3 frames ({min_stage_gap_s:.4f}s)",
                )
            if lt.final_separation_s is not None:
                prog_span_s = ((fp.progression_frames or 1) - 1) / sc.fps
                _check(
                    st.trigger_s < lt.final_separation_s - prog_span_s - 0.2,
                    "Delam stage must precede tearing onset window",
                )
            _check(0.01 <= st.stiffness_drop_frac <= 0.45, f"Invalid stiffness_drop_frac: {st.stiffness_drop_frac}")
            _check(0.5 <= st.wedge_angle_deg <= 12.0, f"Rigid wedge angle out of realistic [0.5, 12] deg: {st.wedge_angle_deg}")
            cum_drop += st.stiffness_drop_frac
            prev_t = st.trigger_s
        _check(cum_drop < 0.70, f"Cumulative delamination stiffness drop >= 70%: {cum_drop:.3f}")

    # 7. Imaging & Pixel Budget Invariants (Block 5: J1-J8)
    w, h = sc.resolution
    _check(w % 2 == 0 and h % 2 == 0 and w >= 160 and h >= 160, f"Resolution must be even integers >=160: {sc.resolution}")
    _check(w * h <= 865_000, f"Pixel area {w * h} exceeds downstream ceiling 865,000 px ({sc.resolution})")
    _check(sc.motion_blur_shutter == 0.0 or fp.mechanism == "爆炸性断裂", "Motion blur must stay 0.0 except optional explosive shards")
    _check(math.isfinite(sc.defocus_radius_px) and sc.defocus_radius_px >= 0.0, "Invalid defocus_radius_px")
    _check(
        sc.occlusion == "无" and sc.defocus_radius_px == 0.0,
        f"Milestone 1 composable renderer requires occlusion='无' and defocus_radius_px=0.0 until Milestone 2 compositor anomalies; got occlusion={sc.occlusion!r}, defocus_radius_px={sc.defocus_radius_px}",
    )
