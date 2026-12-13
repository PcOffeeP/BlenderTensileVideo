"""Typed inputs to rendering. Dimensions are in normalized material coordinates."""

from dataclasses import dataclass, fields
from math import isfinite
from types import UnionType
from typing import Literal, get_args, get_origin

from .archetypes import FAMILIES


@dataclass(frozen=True)
class Material:
    family: Literal["金属", "高分子", "复材", "陶瓷"]  # A1
    grade_name: str  # A2
    structure: Literal["均质", "层合", "编织", "纤维束"]  # A3
    fiber_orientation: Literal["平行", "斜交", "垂直", "不适用"]  # A4


@dataclass(frozen=True)
class Geometry:
    profile: Literal["圆棒", "平板", "狗骨", "窄条", "薄膜", "纤维束", "薄壁管"]  # B1
    section: Literal["圆形", "矩形", "薄片", "圆管", "纤维束"]  # B2
    free_length: float  # B3
    width_or_diameter: float  # B4
    thickness: float | None  # B5
    gauge_span: tuple[float, float]  # B6
    feature: Literal["无特征", "过渡肩", "单侧缺口", "双侧缺口", "中心孔"]  # B7


@dataclass(frozen=True)
class Fixture:
    machine_type: Literal["门式机架", "单柱装置", "仅夹具与传力杆"]  # C1
    grip_type: Literal[
        "液压锯齿楔形", "开槽筒夹", "旧双楔", "螺栓压板", "气动平口", "灌封端套", "分瓣承肩座"
    ]  # C2
    embed_length: float  # C3
    load_axis: Literal["竖直", "水平", "倾斜"]  # C4
    motion_mode: Literal["下定上动", "上定下动", "双向对拉"]  # C5
    clamp_state: Literal["正常", "未夹紧"]  # C6


@dataclass(frozen=True)
class Loading:
    displacement_profile: Literal["近似匀速", "缓起加速", "分段停载"]  # D1
    stretch_factor: float  # D2
    strain_distribution: Literal["均匀", "局部集中"]  # D3
    neck_amplitude: float  # D4
    neck_sigma: float  # D5
    neck_center: float  # D6


@dataclass(frozen=True)
class Fracture:
    outcome: Literal["未呈现破坏", "局部破坏但仍连接", "完全断裂"]  # E1
    mechanism: Literal["韧性断裂", "脆性断裂", "半脆半韧断裂", "界面脱粘", "爆炸性断裂", "不适用"]  # E2
    site_class: Literal["标距内", "标距外非根部", "夹口根部", "不适用"]  # E3
    site_coord: float  # E4
    crack_init_count: Literal["一处", "双侧", "多处", "不适用"]  # E5
    crack_angle_deg: float  # E6
    surface_morphology: Literal["较平直", "曲折锯齿", "参差纤维", "碎裂多面体"]  # E7
    progression_frames: int | None  # E8
    debond_length: float  # E9
    debond_opening: float  # E10
    event_order: Literal["同时开始", "分层先于断裂", "开裂后断裂", "不适用"]  # E11


@dataclass(frozen=True)
class Post:
    machine_stop_rule: Literal["断后即停", "延迟续行停止", "全程不停"]  # F1
    free_shard_count: int  # F2
    free_segment_motion: Literal["静止", "弹性回缩摆动", "残段脱夹滑落", "刚体多向崩散"]  # F3
    motion_damping: float  # F4


@dataclass(frozen=True)
class Timeline:
    duration_s: float  # G1
    load_start_s: float  # G2
    first_crack_s: float | None  # G3
    final_separation_s: float | None  # G4
    post_observe_s: float | None  # G5


@dataclass(frozen=True)
class Camera:
    azimuth_deg: float  # H1
    elevation_deg: float  # H2
    roll_deg: float  # H3
    framing: Literal["完整机架", "两端夹具与试样", "紧景试样"]  # H4
    offset_xy: tuple[float, float]  # H5
    projection: Literal["正交", "透视"]  # H6
    lens_mm: float | None  # H6


@dataclass(frozen=True)
class Appearance:
    render_style: Literal["blender_workbench", "blender_eevee_pbr"]  # I1
    specimen_hex: str  # I2
    surface_finish: Literal["拉丝金属", "哑光陶瓷", "编织碳纤", "丝光高分子", "粗糙磨砂", "半透明"]  # I3
    fixture_hex: str  # I4
    background_type: Literal["纯色板", "渐变灰", "简化工业墙", "实验室光学台"]  # I5
    bg_hex: str  # I5
    lighting_preset: Literal["正面柔光", "侧逆轮廓光", "三点实验室光", "强顶光"]  # I6
    markers: Literal["无", "标距横线", "夹口参考刻度", "散斑纹理", "假引伸计臂"]  # I7


@dataclass(frozen=True)
class Imaging:
    aspect_and_band: Literal["w_gt_400", "w_200_400", "w_le_200"]  # J1
    resolution: tuple[int, int]  # J2
    fps: Literal[25, 30]  # J3
    substeps_per_frame: int  # J4
    motion_blur_shutter: float  # J5
    defocus_radius: float  # J6
    crf_and_noise: tuple[int, float]  # J7
    occlusion: Literal["无", "非关键角落遮挡", "关键断口遮挡", "关键夹口遮挡"]  # J8


@dataclass(frozen=True)
class Source:
    source_id: str
    pool: Literal["eval", "train"]
    seed: int
    archetype: str
    variant: Literal["pos", "neg"]
    render_engine: str
    material: Material
    geometry: Geometry
    fixture: Fixture
    loading: Loading
    fracture: Fracture
    post: Post
    timeline: Timeline
    camera: Camera
    appearance: Appearance
    imaging: Imaging
    reference_source_id: None = None
    real_source_ids: tuple = ()

    @property
    def total_frames(self):
        return round(self.timeline.duration_s * self.imaging.fps)

    def positive(self, family):
        return self.archetype == family and self.variant == "pos"

    def validate(self):
        for field in fields(self):
            value = getattr(self, field.name)
            require(matches(value, field.type), field.name)
            if hasattr(field.type, "__dataclass_fields__"):
                for item in fields(value):
                    require(matches(getattr(value, item.name), item.type), f"{field.name}.{item.name}")
        require(not self.real_source_ids, "real_source_ids")
        require(
            self.archetype in FAMILIES and self.material.family in FAMILIES[self.archetype].materials,
            "archetype/material",
        )
        validate_timeline(self)
        validate_mechanics(self)
        validate_imaging(self)


def matches(value, kind):
    args = get_args(kind)
    if kind is None:
        return value is None
    if kind is float:
        return type(value) in (float, int) and isfinite(value)
    if get_origin(kind) is UnionType:
        return any(matches(value, part) for part in args)
    if get_origin(kind) is Literal:
        return any(type(value) is type(v) and value == v for v in args)
    if get_origin(kind) is tuple:
        return (
            type(value) is tuple
            and len(value) == len(args)
            and all(matches(v, t) for v, t in zip(value, args))
        )
    return type(value) is kind and (kind is not str or bool(value.strip()))


def require(condition, rule):
    if not condition:
        raise ValueError(rule)


def separation_window(duration):
    post_min = 2 if duration < 8 else 3.2
    return 0.45 * duration, min(0.85 * duration, duration - post_min)


def validate_timeline(s):
    t = s.timeline
    d, start, onset, end = t.duration_s, t.load_start_s, t.first_crack_s, t.final_separation_s
    frames, fps = s.fracture.progression_frames, s.imaging.fps
    if s.pool == "eval":
        require((12 <= d <= 30 or 60 <= d <= 120) and 0.5 <= start <= 1.5, "eval G1/G2")
    else:
        require(5 <= d <= 220, "G1")
        require((0 <= start <= 1) if d < 8 else (start == 0 or 0.2 <= start <= 3), "G2")
    if onset is not None:
        require(start < onset < d, "G2/G3")
    if s.fracture.outcome == "完全断裂":
        require(None not in (onset, end, frames, t.post_observe_s), "G3/G4/E8/G5 required")
        lo, hi = separation_window(d)
        require(lo <= end <= hi and onset <= end, "G4")
        require(abs(t.post_observe_s - (d - end)) <= 1e-6, "G5")
        require(
            (frames in (1, 2) or 10 <= frames <= 45)
            and round((end - onset) * fps) == frames
            and abs(end - onset - frames / fps) <= 1e-5,
            "E8",
        )
    else:
        require(end is frames is t.post_observe_s is None, "G4/E8/G5 forbidden")
        require((onset is not None) == (s.positive("A09") or s.positive("A11")), "G3")
        if onset is not None:
            require(d - onset >= (2 if d < 8 else 3.2) - 1e-6, "G3 observation")


SECTIONS = {"圆棒": "圆形", "薄膜": "薄片", "薄壁管": "圆管", "纤维束": "纤维束"}


def validate_mechanics(s):
    a, b, c, d, e, f = s.material, s.geometry, s.fixture, s.loading, s.fracture, s.post
    k = s.archetype
    composite = a.family == "复材"
    require(
        composite == (a.fiber_orientation != "不适用") and (composite or a.structure == "均质"), "A3/A4"
    )
    require(b.section == SECTIONS.get(b.profile, "矩形"), "B1/B2")
    # Normalized baselines (length 1.0, width 0.1, embed 0.12) shared with the sampler.
    require(
        0.85 <= b.free_length <= 1.20
        and 0.075 <= b.width_or_diameter <= 0.13
        and 0.096 <= c.embed_length <= 0.15,
        "B3/B4/C3",
    )
    if s.pool == "train":
        require((b.section == "圆形") == (c.grip_type in ("开槽筒夹", "分瓣承肩座")), "B2/C2")
    if k == "A09" and a.family == "金属":
        require(b.feature in ("单侧缺口", "双侧缺口"), "A09 notch")
    require(
        b.thickness is None
        if b.section == "圆形"
        else b.thickness is not None and 0 < b.thickness <= b.width_or_diameter,
        "B5",
    )
    lo, hi = b.gauge_span
    half = b.free_length / 2
    require(-half < lo < 0 < hi < half, "B6")
    require((c.clamp_state == "未夹紧") == s.positive("A11"), "C6")
    if k == "A11":
        require(s.appearance.markers == "夹口参考刻度", "I7")
        require(d.stretch_factor < 0.02 if s.variant == "pos" else d.stretch_factor >= 0.12, "A11")
    neck = k == "A01" or (k == "A13" and a.family == "金属")
    require((d.strain_distribution == "局部集中") == neck, "D3")
    require(0.6 <= d.neck_amplitude <= 3.5 if neck else d.neck_amplitude == 0, "D4")
    require(
        0.12 <= d.neck_sigma / (hi - lo) <= 0.35 and (not neck or abs(d.neck_center) + d.neck_sigma < half),
        "D5",
    )
    require(d.neck_center == e.site_coord and abs(e.site_coord) < half, "D6/E4")
    require(0 < d.stretch_factor <= 0.55, "D2")
    if e.mechanism in ("脆性断裂", "爆炸性断裂", "界面脱粘"):
        require(0.005 <= d.stretch_factor <= 0.03, "D2 brittle")
    if e.mechanism == "韧性断裂":
        require(d.stretch_factor >= 0.08, "D2 ductile")
    if k == "A03":
        require(d.stretch_factor >= 0.15, "A03")
    if k == "A12":
        require(d.stretch_factor >= 0.05, "A12")
    if k == "A08":
        require(d.stretch_factor < 0.015, "A08")
    if k == "A02":
        require(d.stretch_factor < 0.03, "A02")
    full = k not in ("A09", "A11", "A13")
    outcome = "完全断裂" if full else ("局部破坏但仍连接" if s.positive("A09") else "未呈现破坏")
    require(e.outcome == outcome, "E1")
    expected = {"A01": "韧性断裂", "A03": "半脆半韧断裂", "A07": "界面脱粘", "A12": "半脆半韧断裂"}
    explosive = s.positive("A10")
    mode = "爆炸性断裂" if explosive else expected.get(k, "脆性断裂" if full else "不适用")
    require(e.mechanism == mode, "E2")
    if full and mode in ("脆性断裂", "爆炸性断裂", "半脆半韧断裂"):
        require(e.progression_frames <= 2, "E8 fast separation")
    if full or s.positive("A09"):
        edge = (half - abs(e.site_coord)) / b.free_length
        valid = {
            "标距内": lo <= e.site_coord <= hi and edge >= 0.35,
            "标距外非根部": not lo <= e.site_coord <= hi and 0.10 <= edge <= 0.22,
            "夹口根部": not lo <= e.site_coord <= hi and edge <= 0.05,
        }
        require(valid.get(e.site_class, False), "E3/E4")
        require(e.crack_init_count == "多处" if explosive else e.crack_init_count in ("一处", "双侧"), "E5")
    else:
        require(e.site_class == e.crack_init_count == "不适用", "E3/E5")
    require(abs(e.crack_angle_deg) <= 8 or 20 <= e.crack_angle_deg <= 50, "E6")
    require((e.surface_morphology == "碎裂多面体") == explosive, "E7")
    if k == "A07":
        require(
            a.structure == "层合"
            and 0 < e.debond_length <= 2 * (half - abs(e.site_coord))
            and e.debond_opening > 0
            and e.event_order in ("同时开始", "分层先于断裂"),
            "A07",
        )
    else:
        require(
            e.debond_length == e.debond_opening == 0 and e.event_order in ("不适用", "开裂后断裂"),
            "E9/E10/E11",
        )
    low, high = (18, 28) if s.pool == "eval" else (15, 35)
    require(low <= f.free_shard_count <= high if explosive else f.free_shard_count == 0, "F2")
    require(
        (f.free_segment_motion == "刚体多向崩散") == explosive
        and (f.free_segment_motion == "残段脱夹滑落") == (k == "A12"),
        "F3",
    )
    require(0.4 <= f.motion_damping <= 1.0 if s.pool == "eval" else 0.3 <= f.motion_damping <= 1.8, "F4")


def validate_imaging(s):
    h, j = s.camera, s.imaging
    require(
        (h.azimuth_deg == 0 or 8 <= abs(h.azimuth_deg) <= 35)
        and (h.elevation_deg == 0 or 5 <= abs(h.elevation_deg) <= 18)
        and abs(h.roll_deg) in (0, 20, 45, 70),
        "H1-H3",
    )
    require(h.lens_mm is None if h.projection == "正交" else h.lens_mm is not None and h.lens_mm > 0, "H6")
    w, height = j.resolution
    band = "w_le_200" if w <= 200 else "w_200_400" if w <= 400 else "w_gt_400"
    require(
        band == j.aspect_and_band
        and w > 0
        and height > 0
        and w % 2 == height % 2 == 0
        and w * height <= 865000,
        "J1/J2",
    )
    require(j.substeps_per_frame in (1, 4, 5, 6, 7, 8), "J4")
    if s.archetype == "A10":
        require(j.substeps_per_frame >= 6 and 6 <= h.elevation_deg <= 14, "A10 J4/H2")
        if s.pool == "eval":
            require(h.framing == "完整机架" and j.motion_blur_shutter == 0.40, "eval A10 framing/shutter")
    if s.archetype == "A12" or j.motion_blur_shutter:
        require(j.substeps_per_frame >= 4, "J4 substeps")
    blur, focus = j.motion_blur_shutter, j.defocus_radius
    require(blur == 0 or 0.35 <= blur <= 0.50 or blur >= 0.9, "J5")
    require(focus == 0 or 1 <= focus <= 2 or focus >= 12, "J6")
    crf, noise = j.crf_and_noise
    require(16 <= crf <= (34 if s.positive("A14") else 26) and 0 <= noise <= 14, "J7")
    offset = max(map(abs, h.offset_xy))
    critical = j.occlusion.startswith("关键") or focus >= 12 or offset > 0.35
    require(critical == s.positive("A14"), "A14 H5/J6/J8")
    if not critical:
        require(offset <= 0.12 and blur < 0.9, "normal framing")
        if s.archetype == "A14":
            require(focus == 0, "A14 negative focus")
