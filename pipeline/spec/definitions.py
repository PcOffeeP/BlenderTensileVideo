"""
Layer 1 specification dataclasses cleanly separating:
  1. ExperimentSpec (physics causes: material, geometry, clamping mechanics, failure physics — ZERO video seconds)
  2. ProductionSpec (director & tooling: timeline pacing, studio/camera/imaging assets, numerical solver settings)
  3. MeasuredDeformation (solver-derived D2-D6 outputs)

Maps all 64 parameters (A1-J8) from docs/video-generation-parameters.md 1-to-1 with zero duplication.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

TrackKind = Literal["1A", "1B", "2"]
PoolKind = Literal["train", "val"]
SolverBackend = Literal["calculix", "opencourant"]


@dataclass(frozen=True)
class MaterialSpecimenSpec:
    """Physics input: Material & Structure (A1-A4) + Specimen Geometry (B1-B7) + Constitutive laws."""

    preset_id: str
    # A1-A4
    material_family: Literal["金属", "高分子", "复材", "陶瓷"]  # A1
    grade_name: str  # A2
    internal_structure: Literal["均质", "层合", "编织", "纤维束"]  # A3
    fiber_orientation: Literal["平行", "斜交", "垂直", "不适用"]  # A4
    # B1-B7
    profile: Literal["圆棒", "平板", "狗骨", "窄条", "薄膜", "纤维束"]  # B1
    section_shape: Literal["圆形", "矩形", "薄片", "纤维束"]  # B2
    free_length_mm: float  # B3
    width_mm: float  # B4
    thickness_mm: float | None  # B5
    gauge_span_mm: tuple[float, float]  # B6
    geometric_feature: Literal["无特征", "过渡肩", "单侧缺口", "双侧缺口", "中心孔"]  # B7
    # Constitutive & physical imperfection parameters
    elastic_modulus_MPa: float
    poisson_ratio: float
    density_kg_m3: float = 7850.0
    yield_stress_MPa: float | None = None
    swift_hardening_n: float | None = None
    swift_eps0: float | None = None
    failure_true_strain: float | None = None
    failure_eng_strain: float | None = None
    imperfection_center_z_mm: float = 0.0
    imperfection_frac: float = 0.003
    imperfection_halfwidth_mm: float = 12.0
    tow_grid: tuple[int, int] = (1, 1)

    @property
    def area0_mm2(self) -> float:
        if self.section_shape == "圆形":
            return math.pi * (0.5 * self.width_mm) ** 2
        assert self.thickness_mm is not None
        return self.width_mm * self.thickness_mm

    @property
    def gauge_length_mm(self) -> float:
        return float(self.gauge_span_mm[1] - self.gauge_span_mm[0])


@dataclass(frozen=True)
class ApparatusClampSpec:
    """Physics input: Clamping boundary mechanics (C3-C6) + machine stiffness & Coulomb friction."""

    preset_id: str
    embed_length_mm: float  # C3
    load_axis: Literal["竖直", "水平", "倾斜"]  # C4
    motion_mode: Literal["下定上动", "上定下动", "双向对拉"]  # C5
    clamp_state: Literal["正常", "未夹紧"]  # C6
    machine_stiffness_kN_per_mm: float = 120.0
    static_friction_limit_kN: float | None = None
    kinetic_friction_ratio: float = 0.36
    serration_pitch_mm: float = 0.72
    slip_mode: Literal["natural", "gradual_release", "sudden_release", "specimen_recoil"] = "natural"


@dataclass(frozen=True)
class DelamStage:
    """
    Single delamination drop stage anchored in dimensionless physical loading progress
    `trigger_progress` in (0, 1) (fraction of pre-rupture stroke — ZERO video seconds!).
    """

    trigger_progress: float
    stiffness_drop_frac: float
    wedge_angle_deg: float
    peeled_outer_tows: int
    eject_early_slivers: int = 0


@dataclass(frozen=True)
class FailureRuleSpec:
    """Physics input: Failure mechanism (E1-E11), post-fracture physical rules (F1-F4), & rigidity caps."""

    preset_id: str
    # E1-E11
    outcome: Literal["未呈现破坏", "局部破坏但仍连接", "完全断裂"]  # E1
    mechanism: Literal["韧性断裂", "脆性断裂", "半脆半韧断裂", "界面脱粘", "爆炸性断裂", "不适用"]  # E2
    site_class: Literal["标距内", "标距外非根部", "夹口根部", "不适用"]  # E3
    site_coord_mm: float  # E4
    crack_init_count: Literal["一处", "双侧", "多处", "不适用"]  # E5
    crack_angle_deg: float  # E6
    surface_morphology: Literal["较平直", "剪切杯锥", "参差刚性纤维簇", "碎裂多面体", "不适用"]  # E7
    progression_steps: int | None  # E8 (discrete rupture progression steps/frames)
    debond_length_mm: float  # E9
    debond_opening_mm: float  # E10
    event_order: Literal["同时开始", "分层先于断裂", "开裂后断裂", "不适用"]  # E11
    # F1-F4
    machine_stop_rule: Literal["断后即停", "短续行自动停机", "全程不停"]  # F1
    free_shard_count: int  # F2
    free_segment_motion: Literal["静止硬直断茬", "刚性平移无摆动", "残段脱夹滑落", "Bullet刚体崩飞落台"]  # F3
    motion_damping: float  # F4
    # Rigidity & energy conservation bounds
    allow_flexible_bending: bool = False
    post_oscillation_amp: float = 0.0
    delam_opening_style: Literal["none", "rigid_straight_wedge"] = "none"
    snap_duration_frames: int = 1
    coasting_disp_mm: float = 0.0
    bristle_stagger_mm: float = 10.5
    bristle_splay_deg_max: float = 4.5
    eta_ke_max: float = 0.28
    splinter_dimensions_mm: tuple[float, float, float] = (16.0, 1.5, 0.65)
    delam_stages: tuple[DelamStage, ...] = ()


@dataclass(frozen=True)
class ExperimentSpec:
    """Pure physical experiment input (causes only; zero video timestamps, camera, or solver tooling)."""

    material_specimen: MaterialSpecimenSpec
    apparatus_clamp: ApparatusClampSpec
    failure_rule: FailureRuleSpec


@dataclass(frozen=True)
class TimelinePlan:
    """Director timeline pacing (D1 + G1-G5 + J3) mapping physical displacement -> video frames."""

    preset_id: str
    displacement_profile: Literal["近似匀速", "弹塑双段匀速", "缓起加速", "分段停载", "分阶段变化"]  # D1
    duration_s: float  # G1
    load_start_s: float  # G2
    first_event_s: float | None  # G3
    final_separation_s: float | None  # G4
    post_observe_s: float | None  # G5
    fps: Literal[24, 25, 30] = 30  # J3
    coasting_duration_s: float = 0.25


@dataclass(frozen=True)
class StudioCameraSpec:
    """Visual staging & imaging (C1-C2 machine/grip appearance + H1-H6 + I1-I7 + J1-J2, J4-J8)."""

    preset_id: str
    # C1-C2 visual apparatus identity & pool asset IDs
    machine_type: Literal["门式机架", "单柱装置", "双柱工业机架", "仅夹具与传力杆"]  # C1
    grip_type: Literal["平板螺栓压夹", "销轴连接楔夹", "液压锯齿楔形", "开槽筒夹", "气动平口"]  # C2
    machine_asset_id: str
    grip_asset_id: str
    # H1-H6 camera
    azimuth_deg: float  # H1
    elevation_deg: float  # H2
    roll_deg: float  # H3
    framing: Literal["完整机架", "两端夹具与试样", "紧景试样"]  # H4
    offset_xy: tuple[float, float]  # H5
    projection_and_lens: tuple[Literal["正交", "透视"], float | None]  # H6
    # I1-I7 appearance & studio
    render_style: Literal["blender_eevee_pbr", "blender_workbench"]  # I1
    specimen_natural_palette: str  # I2
    surface_finish: Literal["冷轧拉丝钢", "单向/编织碳纤", "哑光工程陶瓷", "丝光高分子"]  # I3
    fixture_finish_id: str  # I4
    background_type: Literal["冷灰工业墙", "简化纯色板", "暖石光学实验台"]  # I5
    lighting_preset: Literal["正面工业柔光", "侧逆轮廓柔光", "三点光学实验室柔光"]  # I6
    markers: Literal["无", "标准双标距细线", "双标距线+哑光夹口咬痕带", "散斑纹理"]  # I7
    # J1-J2, J4-J8 imaging & physics substeps
    aspect_ratio: Literal["4:3", "16:9", "9:16", "1:1"]  # J1
    resolution: tuple[int, int]  # J2
    substeps_per_frame: int  # J4
    motion_blur_shutter: float  # J5
    defocus_radius_px: float  # J6
    crf_and_noise: tuple[int, float]  # J7
    occlusion: Literal["无", "非关键角落遮挡", "关键断口遮挡", "关键夹口遮挡"]  # J8
    eevee_samples: int = 20


@dataclass(frozen=True)
class SolverConfig:
    """Numerical solver backend & execution guardrails (decoupled from physical experiment spec)."""

    preset_id: str
    backend: SolverBackend = "calculix"
    fea_mesh_resolution: tuple[int, int, int, int] = (8, 4, 24, 16)
    timeout_sec: int = 120
    max_ke_ie_ratio: float = 0.05
    opencourant_image: str = "docker.io/opencourant/opencourant:latest"
    opencourant_digest: str = "sha256:b3f042fe55bd856476bd1acc8ba9c55faa3f964e9d53b53eba3b3c7de5e4e874"
    mpi_ranks: int = 4


@dataclass(frozen=True)
class ProductionSpec:
    """Non-physical production controls: director timeline, visual studio/camera, & numerical solver."""

    timeline: TimelinePlan
    studio: StudioCameraSpec
    solver: SolverConfig


@dataclass(frozen=True)
class MeasuredDeformation:
    """Solver-derived deformation metrics D2-D6 (5 items; MUST remain None in input specs)."""

    gauge_stretch_ratio: float | None = None  # D2
    strain_distribution: Literal["均匀", "局部集中"] | None = None  # D3
    min_neck_area_ratio: float | None = None  # D4
    neck_zone_width_mm: float | None = None  # D5
    neck_center_z_mm: float | None = None  # D6


@dataclass(frozen=True)
class SampleSpec:
    """Complete decoupled sample specification."""

    sample_id: str
    title_zh: str
    track: TrackKind
    pool: PoolKind
    archetype: str
    variant: Literal["pos", "neg"]
    seed: int
    experiment: ExperimentSpec
    production: ProductionSpec
    measured_deformation: MeasuredDeformation = MeasuredDeformation()
    pair_group_id: str | None = None

    @property
    def total_frames(self) -> int:
        return round(self.production.timeline.duration_s * self.production.timeline.fps)

    def with_measured_deformation(self, measured: MeasuredDeformation) -> SampleSpec:
        return replace(self, measured_deformation=measured)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # Keep pre-release spec digests stable for all existing trajectories.
        if self.experiment.apparatus_clamp.slip_mode == "natural":
            data["experiment"]["apparatus_clamp"].pop("slip_mode")
        return data

    def to_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SampleSpec:
        exp = d["experiment"]
        ms = dict(exp["material_specimen"])
        ms["gauge_span_mm"] = tuple(ms["gauge_span_mm"])
        ms["tow_grid"] = tuple(ms.get("tow_grid", (1, 1)))

        ac = dict(exp["apparatus_clamp"])

        fr = dict(exp["failure_rule"])
        fr["splinter_dimensions_mm"] = tuple(fr.get("splinter_dimensions_mm", (16.0, 1.5, 0.65)))
        fr["delam_stages"] = tuple(DelamStage(**st) for st in fr.get("delam_stages", ()))

        prod = d["production"]
        tl = dict(prod["timeline"])
        sc = dict(prod["studio"])
        sc["offset_xy"] = tuple(sc["offset_xy"])
        sc["projection_and_lens"] = (sc["projection_and_lens"][0], sc["projection_and_lens"][1])
        sc["resolution"] = tuple(sc["resolution"])
        sc["crf_and_noise"] = (int(sc["crf_and_noise"][0]), float(sc["crf_and_noise"][1]))

        sv = dict(prod["solver"])
        sv["fea_mesh_resolution"] = tuple(sv.get("fea_mesh_resolution", (8, 4, 24, 16)))

        md = dict(d.get("measured_deformation") or {})

        return cls(
            sample_id=d["sample_id"],
            title_zh=d["title_zh"],
            track=d["track"],
            pool=d["pool"],
            archetype=d["archetype"],
            variant=d.get("variant", "pos"),
            seed=int(d["seed"]),
            experiment=ExperimentSpec(
                material_specimen=MaterialSpecimenSpec(**ms),
                apparatus_clamp=ApparatusClampSpec(**ac),
                failure_rule=FailureRuleSpec(**fr),
            ),
            production=ProductionSpec(
                timeline=TimelinePlan(**tl),
                studio=StudioCameraSpec(**sc),
                solver=SolverConfig(**sv),
            ),
            measured_deformation=MeasuredDeformation(**md),
            pair_group_id=d.get("pair_group_id"),
        )

    @classmethod
    def from_json(cls, path: Path) -> SampleSpec:
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


def _canonicalize_fingerprint_value(val: Any) -> Any:
    """Normalize int/float numeric representations (e.g., 4 vs 4.0, -0.0 vs 0.0) while preserving booleans."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        fval = float(val)
        return 0.0 if fval == 0.0 else fval
    if isinstance(val, dict):
        return {k: _canonicalize_fingerprint_value(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_canonicalize_fingerprint_value(v) for v in val]
    return val


def experiment_physics_fingerprint(experiment: ExperimentSpec) -> str:
    """
    Canonical SHA-256 fingerprint of effective physical experiment parameters (ignoring preset_id labels,
    JSON int-vs-float notation differences, and inactive mechanism fields such as unclamped friction
    on normally clamped specimens).
    Used by batch diversity gates to block 'same physics + swapped background/duration' duplicate videos.
    """
    payload = _canonicalize_fingerprint_value(asdict(experiment))
    for section in ("material_specimen", "apparatus_clamp", "failure_rule"):
        payload[section].pop("preset_id", None)
    # Strip inactive mechanism parameters so tweaking unused knobs cannot fake physics diversity
    if experiment.apparatus_clamp.slip_mode == "natural":
        payload["apparatus_clamp"].pop("slip_mode")
    else:
        # Imprint spacing only changes shading. Normalize to the original
        # default to preserve digests for existing default-pitch decks.
        payload["apparatus_clamp"]["serration_pitch_mm"] = ApparatusClampSpec.serration_pitch_mm
    if experiment.apparatus_clamp.clamp_state != "未夹紧":
        payload["apparatus_clamp"].pop("static_friction_limit_kN", None)
        payload["apparatus_clamp"].pop("kinetic_friction_ratio", None)
    if experiment.material_specimen.material_family != "复材":
        payload["material_specimen"].pop("tow_grid", None)
        payload["failure_rule"].pop("delam_stages", None)
        payload["failure_rule"].pop("debond_length_mm", None)
        payload["failure_rule"].pop("bristle_stagger_mm", None)
        payload["failure_rule"].pop("bristle_splay_deg_max", None)
    if experiment.failure_rule.free_shard_count == 0:
        payload["failure_rule"].pop("splinter_dimensions_mm", None)
        payload["failure_rule"].pop("eta_ke_max", None)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def resolve_spec_path(spec: SampleSpec, dotted_path: str) -> Any:
    """Resolve a dotted attribute path from PARAMETER_64_MAP against a SampleSpec instance."""
    cur: Any = spec
    for part in dotted_path.split("."):
        if not hasattr(cur, part):
            raise AttributeError(f"Path {dotted_path!r} failed at segment {part!r} on {type(cur).__name__}")
        cur = getattr(cur, part)
    return cur


# Explicit 1-to-1 trace table covering all 64 parameters (A1-J8) from docs/video-generation-parameters.md
PARAMETER_64_MAP: dict[str, str] = {
    "A1": "experiment.material_specimen.material_family",
    "A2": "experiment.material_specimen.grade_name",
    "A3": "experiment.material_specimen.internal_structure",
    "A4": "experiment.material_specimen.fiber_orientation",
    "B1": "experiment.material_specimen.profile",
    "B2": "experiment.material_specimen.section_shape",
    "B3": "experiment.material_specimen.free_length_mm",
    "B4": "experiment.material_specimen.width_mm",
    "B5": "experiment.material_specimen.thickness_mm",
    "B6": "experiment.material_specimen.gauge_span_mm",
    "B7": "experiment.material_specimen.geometric_feature",
    "C1": "production.studio.machine_type",
    "C2": "production.studio.grip_type",
    "C3": "experiment.apparatus_clamp.embed_length_mm",
    "C4": "experiment.apparatus_clamp.load_axis",
    "C5": "experiment.apparatus_clamp.motion_mode",
    "C6": "experiment.apparatus_clamp.clamp_state",
    "D1": "production.timeline.displacement_profile",
    "D2": "measured_deformation.gauge_stretch_ratio",
    "D3": "measured_deformation.strain_distribution",
    "D4": "measured_deformation.min_neck_area_ratio",
    "D5": "measured_deformation.neck_zone_width_mm",
    "D6": "measured_deformation.neck_center_z_mm",
    "E1": "experiment.failure_rule.outcome",
    "E2": "experiment.failure_rule.mechanism",
    "E3": "experiment.failure_rule.site_class",
    "E4": "experiment.failure_rule.site_coord_mm",
    "E5": "experiment.failure_rule.crack_init_count",
    "E6": "experiment.failure_rule.crack_angle_deg",
    "E7": "experiment.failure_rule.surface_morphology",
    "E8": "experiment.failure_rule.progression_steps",
    "E9": "experiment.failure_rule.debond_length_mm",
    "E10": "experiment.failure_rule.debond_opening_mm",
    "E11": "experiment.failure_rule.event_order",
    "F1": "experiment.failure_rule.machine_stop_rule",
    "F2": "experiment.failure_rule.free_shard_count",
    "F3": "experiment.failure_rule.free_segment_motion",
    "F4": "experiment.failure_rule.motion_damping",
    "G1": "production.timeline.duration_s",
    "G2": "production.timeline.load_start_s",
    "G3": "production.timeline.first_event_s",
    "G4": "production.timeline.final_separation_s",
    "G5": "production.timeline.post_observe_s",
    "H1": "production.studio.azimuth_deg",
    "H2": "production.studio.elevation_deg",
    "H3": "production.studio.roll_deg",
    "H4": "production.studio.framing",
    "H5": "production.studio.offset_xy",
    "H6": "production.studio.projection_and_lens",
    "I1": "production.studio.render_style",
    "I2": "production.studio.specimen_natural_palette",
    "I3": "production.studio.surface_finish",
    "I4": "production.studio.fixture_finish_id",
    "I5": "production.studio.background_type",
    "I6": "production.studio.lighting_preset",
    "I7": "production.studio.markers",
    "J1": "production.studio.aspect_ratio",
    "J2": "production.studio.resolution",
    "J3": "production.timeline.fps",
    "J4": "production.studio.substeps_per_frame",
    "J5": "production.studio.motion_blur_shutter",
    "J6": "production.studio.defocus_radius_px",
    "J7": "production.studio.crf_and_noise",
    "J8": "production.studio.occlusion",
}
