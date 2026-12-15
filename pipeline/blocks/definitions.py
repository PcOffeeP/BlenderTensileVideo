"""
Orthogonal 5-block configuration dataclasses mapping all 10 categories / 64 items (A1-J8)
from docs/video-generation-parameters.md plus physical constitutive & solver parameters.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

TrackKind = Literal["1A", "1B", "2"]
PoolKind = Literal["train", "val"]
SolverKind = Literal["calculix_3d", "contact_laminate", "basis_remap"]


@dataclass(frozen=True)
class MaterialSpecimenBlock:
    """Block 1: Material & Structure (A1-A4, 4 items) + Specimen Geometry (B1-B7, 7 items) + Constitutive."""

    preset_id: str
    # A1-A4 (4 items)
    material_family: Literal["金属", "高分子", "复材", "陶瓷"]  # A1
    grade_name: str  # A2
    internal_structure: Literal["均质", "层合", "编织", "纤维束"]  # A3
    fiber_orientation: Literal["平行", "斜交", "垂直", "不适用"]  # A4
    # B1-B7 (7 items)
    profile: Literal["圆棒", "平板", "狗骨", "窄条", "薄膜", "纤维束"]  # B1
    section_shape: Literal["圆形", "矩形", "薄片", "纤维束"]  # B2
    free_length_mm: float  # B3
    width_mm: float  # B4 (width or diameter in mm)
    thickness_mm: float | None  # B5 (None for circular rod)
    gauge_span_mm: tuple[float, float]  # B6 (e.g. (-25.0, 25.0))
    geometric_feature: Literal["无特征", "过渡肩", "单侧缺口", "双侧缺口", "中心孔"]  # B7
    # Physical constitutive independent variables (drive D2-D6 via FEA / constitutive solver!)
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
    fea_mesh_resolution: tuple[int, int, int, int] = (8, 4, 24, 16)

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
class ApparatusClampBlock:
    """Block 2: Apparatus & Clamping (C1-C6, 6 items) + Machine Stiffness & Coulomb Contact."""

    preset_id: str
    machine_type: Literal["门式机架", "单柱装置", "双柱工业机架", "仅夹具与传力杆"]  # C1
    grip_type: Literal["平板螺栓压夹", "销轴连接楔夹", "液压锯齿楔形", "开槽筒夹", "气动平口"]  # C2
    embed_length_mm: float  # C3
    load_axis: Literal["竖直", "水平", "倾斜"]  # C4
    motion_mode: Literal["下定上动", "上定下动", "双向对拉"]  # C5
    clamp_state: Literal["正常", "未夹紧"]  # C6
    # Asset isolation IDs & physical stiffness/contact parameters
    machine_asset_id: str = "train_wide_slate_dual_col"
    grip_asset_id: str = "train_flat_bolted_plate"
    machine_stiffness_kN_per_mm: float = 120.0
    static_friction_limit_kN: float | None = None
    kinetic_friction_ratio: float = 0.36
    crosshead_slip_speed_mm_s: float = 1.34
    serration_slide_frames: int = 16


@dataclass(frozen=True)
class MeasuredDeformation:
    """
    Dependent deformation metrics D2-D6 (5 items).
    In Track 1A / 1B inputs these MUST remain None ('solver_derived') and are populated by the physics solver.
    """

    gauge_stretch_ratio: float | None = None  # D2 (L_end / L_0 - 1.0)
    strain_distribution: Literal["均匀", "局部集中"] | None = None  # D3
    min_neck_area_ratio: float | None = None  # D4 (A_min / A_0)
    neck_zone_width_mm: float | None = None  # D5
    neck_center_z_mm: float | None = None  # D6


@dataclass(frozen=True)
class LoadingTimelineBlock:
    """Block 3: Loading Control (D1) + Dependent D2-D6 + Video Timeline (G1-G5, 5 items)."""

    preset_id: str
    displacement_profile: Literal["近似匀速", "弹塑双段匀速", "缓起加速", "分段停载"]  # D1
    duration_s: float  # G1
    load_start_s: float  # G2
    first_event_s: float | None  # G3 (first crack / necking / slip / delam onset)
    final_separation_s: float | None  # G4 (complete separation time, None if intact)
    post_observe_s: float | None  # G5 (duration_s - final_separation_s, None if intact)
    solver_backend: SolverKind = "calculix_3d"
    measured_deformation: MeasuredDeformation = MeasuredDeformation()
    basis_trajectory_id: str | None = None  # Required for Track 2 time-remapping reuse
    basis_physics_seed: int | None = None   # Populated by remap_basis_trajectory so tow partitions match basis CSV


@dataclass(frozen=True)
class DelamStage:
    """Single delamination drop event along loading timeline."""

    trigger_s: float
    stiffness_drop_frac: float
    wedge_angle_deg: float
    peeled_outer_tows: int
    eject_early_slivers: int = 0


@dataclass(frozen=True)
class FailurePostBlock:
    """Block 4: Failure & Fracture (E1-E11, 11 items) + Post-Fracture Dynamics (F1-F4, 4 items)."""

    preset_id: str
    # E1-E11 (11 items)
    outcome: Literal["未呈现破坏", "局部破坏但仍连接", "完全断裂"]  # E1
    mechanism: Literal["韧性断裂", "脆性断裂", "半脆半韧断裂", "界面脱粘", "爆炸性断裂", "不适用"]  # E2
    site_class: Literal["标距内", "标距外非根部", "夹口根部", "不适用"]  # E3
    site_coord_mm: float  # E4
    crack_init_count: Literal["一处", "双侧", "多处", "不适用"]  # E5
    crack_angle_deg: float  # E6
    surface_morphology: Literal["较平直", "剪切杯锥", "参差刚性纤维簇", "碎裂多面体", "不适用"]  # E7
    progression_frames: int | None  # E8
    debond_length_mm: float  # E9
    debond_opening_mm: float  # E10
    event_order: Literal["同时开始", "分层先于断裂", "开裂后断裂", "不适用"]  # E11
    # F1-F4 (4 items)
    machine_stop_rule: Literal["断后即停", "短续行自动停机", "全程不停"]  # F1
    free_shard_count: int  # F2
    free_segment_motion: Literal["静止硬直断茬", "刚性平移无摆动", "残段脱夹滑落", "Bullet刚体崩飞落台"]  # F3
    motion_damping: float  # F4
    # Strict rigidity & Bullet energy budget controls
    allow_flexible_bending: bool = False
    post_oscillation_amp: float = 0.0
    delam_opening_style: Literal["none", "rigid_straight_wedge"] = "none"
    snap_duration_frames: int = 1
    coasting_disp_mm: float = 0.0
    coasting_duration_s: float = 0.25
    bristle_stagger_mm: float = 10.5
    bristle_splay_deg_max: float = 4.5
    eta_ke_max: float = 0.28
    splinter_dimensions_mm: tuple[float, float, float] = (16.0, 1.5, 0.65)
    delam_stages: tuple[DelamStage, ...] = ()


@dataclass(frozen=True)
class StudioCameraImagingBlock:
    """Block 5: Camera Framing (H1-H6, 6) + Appearance/Studio (I1-I7, 7) + Imaging/Quality (J1-J8, 8)."""

    preset_id: str
    # H1-H6 (6 items)
    azimuth_deg: float  # H1
    elevation_deg: float  # H2
    roll_deg: float  # H3
    framing: Literal["完整机架", "两端夹具与试样", "紧景试样"]  # H4
    offset_xy: tuple[float, float]  # H5
    projection_and_lens: tuple[Literal["正交", "透视"], float | None]  # H6 (projection, lens_mm)
    # I1-I7 (7 items)
    render_style: Literal["blender_eevee_pbr", "blender_workbench"]  # I1
    specimen_natural_palette: str  # I2 (natural material finish ID, no artificial ΔE fake color)
    surface_finish: Literal["冷轧拉丝钢", "单向/编织碳纤", "哑光工程陶瓷", "丝光高分子"]  # I3
    fixture_finish_id: str  # I4
    background_type: Literal["冷灰工业墙", "简化纯色板", "暖石光学实验台"]  # I5
    lighting_preset: Literal["正面工业柔光", "侧逆轮廓柔光", "三点光学实验室柔光"]  # I6
    markers: Literal["无", "标准双标距细线", "双标距线+哑光夹口咬痕带", "散斑纹理"]  # I7
    # J1-J8 (8 items)
    aspect_ratio: Literal["4:3", "16:9", "9:16", "1:1"]  # J1
    resolution: tuple[int, int]  # J2
    fps: Literal[24, 25, 30]  # J3
    substeps_per_frame: int  # J4
    motion_blur_shutter: float  # J5 (0.0 = disabled for crisp scientific clarity)
    defocus_radius_px: float  # J6
    crf_and_noise: tuple[int, float]  # J7
    occlusion: Literal["无", "非关键角落遮挡", "关键断口遮挡", "关键夹口遮挡"]  # J8
    eevee_samples: int = 20


@dataclass(frozen=True)
class ComposedSampleSpec:
    """Complete orthogonal 5-block sample specification."""

    sample_id: str
    title_zh: str
    track: TrackKind  # "1A" | "1B" | "2"
    pool: PoolKind  # "train" (1A, 2) | "val" (1B)
    archetype: str  # e.g. "A01", "A07", "A11"
    variant: Literal["pos", "neg"]
    seed: int
    material_specimen: MaterialSpecimenBlock
    apparatus_clamp: ApparatusClampBlock
    loading_timeline: LoadingTimelineBlock
    failure_post: FailurePostBlock
    studio_camera_imaging: StudioCameraImagingBlock
    pair_group_id: str | None = None

    @property
    def total_frames(self) -> int:
        return round(self.loading_timeline.duration_s * self.studio_camera_imaging.fps)

    def with_measured_deformation(self, measured: MeasuredDeformation) -> ComposedSampleSpec:
        return replace(
            self,
            loading_timeline=replace(self.loading_timeline, measured_deformation=measured),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ComposedSampleSpec:
        ms = dict(d["material_specimen"])
        ms["gauge_span_mm"] = tuple(ms["gauge_span_mm"])
        ms["tow_grid"] = tuple(ms.get("tow_grid", (1, 1)))
        ms["fea_mesh_resolution"] = tuple(ms.get("fea_mesh_resolution", (8, 4, 24, 16)))

        lt = dict(d["loading_timeline"])
        md = lt.get("measured_deformation") or {}
        lt["measured_deformation"] = MeasuredDeformation(**md)

        fp = dict(d["failure_post"])
        fp["splinter_dimensions_mm"] = tuple(fp.get("splinter_dimensions_mm", (16.0, 1.5, 0.65)))
        fp["delam_stages"] = tuple(DelamStage(**st) for st in fp.get("delam_stages", ()))

        sc = dict(d["studio_camera_imaging"])
        sc["offset_xy"] = tuple(sc["offset_xy"])
        sc["projection_and_lens"] = (sc["projection_and_lens"][0], sc["projection_and_lens"][1])
        sc["resolution"] = tuple(sc["resolution"])
        sc["crf_and_noise"] = (int(sc["crf_and_noise"][0]), float(sc["crf_and_noise"][1]))

        return cls(
            sample_id=d["sample_id"],
            title_zh=d["title_zh"],
            track=d["track"],
            pool=d["pool"],
            archetype=d["archetype"],
            variant=d.get("variant", "pos"),
            seed=int(d["seed"]),
            material_specimen=MaterialSpecimenBlock(**ms),
            apparatus_clamp=ApparatusClampBlock(**d["apparatus_clamp"]),
            loading_timeline=LoadingTimelineBlock(**lt),
            failure_post=FailurePostBlock(**fp),
            studio_camera_imaging=StudioCameraImagingBlock(**sc),
            pair_group_id=d.get("pair_group_id"),
        )

    @classmethod
    def from_json(cls, path: Path) -> ComposedSampleSpec:
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


# Explicit 1-to-1 trace table covering all 64 parameters (A1-J8) from docs/video-generation-parameters.md
PARAMETER_64_MAP: dict[str, str] = {
    "A1": "material_specimen.material_family",
    "A2": "material_specimen.grade_name",
    "A3": "material_specimen.internal_structure",
    "A4": "material_specimen.fiber_orientation",
    "B1": "material_specimen.profile",
    "B2": "material_specimen.section_shape",
    "B3": "material_specimen.free_length_mm",
    "B4": "material_specimen.width_mm",
    "B5": "material_specimen.thickness_mm",
    "B6": "material_specimen.gauge_span_mm",
    "B7": "material_specimen.geometric_feature",
    "C1": "apparatus_clamp.machine_type",
    "C2": "apparatus_clamp.grip_type",
    "C3": "apparatus_clamp.embed_length_mm",
    "C4": "apparatus_clamp.load_axis",
    "C5": "apparatus_clamp.motion_mode",
    "C6": "apparatus_clamp.clamp_state",
    "D1": "loading_timeline.displacement_profile",
    "D2": "loading_timeline.measured_deformation.gauge_stretch_ratio",
    "D3": "loading_timeline.measured_deformation.strain_distribution",
    "D4": "loading_timeline.measured_deformation.min_neck_area_ratio",
    "D5": "loading_timeline.measured_deformation.neck_zone_width_mm",
    "D6": "loading_timeline.measured_deformation.neck_center_z_mm",
    "E1": "failure_post.outcome",
    "E2": "failure_post.mechanism",
    "E3": "failure_post.site_class",
    "E4": "failure_post.site_coord_mm",
    "E5": "failure_post.crack_init_count",
    "E6": "failure_post.crack_angle_deg",
    "E7": "failure_post.surface_morphology",
    "E8": "failure_post.progression_frames",
    "E9": "failure_post.debond_length_mm",
    "E10": "failure_post.debond_opening_mm",
    "E11": "failure_post.event_order",
    "F1": "failure_post.machine_stop_rule",
    "F2": "failure_post.free_shard_count",
    "F3": "failure_post.free_segment_motion",
    "F4": "failure_post.motion_damping",
    "G1": "loading_timeline.duration_s",
    "G2": "loading_timeline.load_start_s",
    "G3": "loading_timeline.first_event_s",
    "G4": "loading_timeline.final_separation_s",
    "G5": "loading_timeline.post_observe_s",
    "H1": "studio_camera_imaging.azimuth_deg",
    "H2": "studio_camera_imaging.elevation_deg",
    "H3": "studio_camera_imaging.roll_deg",
    "H4": "studio_camera_imaging.framing",
    "H5": "studio_camera_imaging.offset_xy",
    "H6": "studio_camera_imaging.projection_and_lens",
    "I1": "studio_camera_imaging.render_style",
    "I2": "studio_camera_imaging.specimen_natural_palette",
    "I3": "studio_camera_imaging.surface_finish",
    "I4": "studio_camera_imaging.fixture_finish_id",
    "I5": "studio_camera_imaging.background_type",
    "I6": "studio_camera_imaging.lighting_preset",
    "I7": "studio_camera_imaging.markers",
    "J1": "studio_camera_imaging.aspect_ratio",
    "J2": "studio_camera_imaging.resolution",
    "J3": "studio_camera_imaging.fps",
    "J4": "studio_camera_imaging.substeps_per_frame",
    "J5": "studio_camera_imaging.motion_blur_shutter",
    "J6": "studio_camera_imaging.defocus_radius_px",
    "J7": "studio_camera_imaging.crf_and_noise",
    "J8": "studio_camera_imaging.occlusion",
}
