"""Reproducible, in-memory plans. Never opens a render or writes a dataset."""

from dataclasses import dataclass
from random import Random

from pipeline.assets.eval_assets import palette as evaluation
from pipeline.assets.train_assets import palette as training

from .archetypes import FAMILIES
from .parameters import (
    SECTIONS,
    Appearance,
    Camera,
    Fixture,
    Fracture,
    Geometry,
    Imaging,
    Loading,
    Material,
    Post,
    Source,
    Timeline,
    separation_window,
)


@dataclass(frozen=True)
class Pair:
    positive: str
    negative: str
    head: str
    label: str
    end_frame: int

    @property
    def pair_id(self):
        return f"eval_v1_{self.positive.removeprefix('veval_v1_')}_vs_{self.negative.removeprefix('veval_v1_')}"


# Each row shares all nuisance variables. The CFRP snap participates in M1 and M3.
# The final number is the common observation time in seconds.
GROUPS = (
    (
        "复材",
        "cfrp",
        "平板",
        20,
        16,
        "exp_cfrp_pos:A10 cfrp_snap_base:A06 exp_cfrp_broom:A10- delam_cfrp_pos:A07",
    ),
    ("陶瓷", "glass", "圆棒", 20, 16, "exp_cer_pos:A10 cer_snap_base:A08 exp_cer_single:A10-"),
    ("高分子", "poly", "窄条", 90, 72, "slip_poly_pos:A11 slip_poly_neg:A11- degrip_poly_pos:A12"),
    ("金属", "metal", "平板", 20, 16, "slip_metal_pos:A11 slip_metal_neg:A11- degrip_metal_pos:A12"),
    ("复材", "gfrp", "平板", 24, 20, "delam_gfrp_pos:A07 gfrp_snap_neg:A06-"),
    ("陶瓷", "alumina", "圆棒", 12, 10, "cer_snap_rod:A08"),
    ("陶瓷", "cer", "窄条", 18, 15, "crack_cer_pos:A09 crack_cer_neg:A09-"),
    ("金属", "notched", "平板", 18, 15, "crack_metal_pos:A09 crack_metal_neg:A09-"),
    ("金属", "strip", "窄条", 20, 16, "site_metal_root:A05 site_metal_outside:A05 site_metal_gauge:A05-"),
    ("高分子", "film", "薄膜", 20, 16, "site_film_root:A05"),
    ("金属", "rod", "圆棒", 100, 84, "metal_brittle_pos:A02 metal_ductile_neg:A01-"),
    (
        "金属",
        "anomaly",
        "窄条",
        20,
        16,
        "anom_occl_key:A14 anom_defocus_key:A14 anom_clean:A14- anom_occl_nonkey:A14-",
    ),
    ("陶瓷", "roi_glass", "圆棒", 24, 20, "lowres_exp_pos:A10 lowres_exp_neg:A10-"),
    ("高分子", "roi_poly", "窄条", 60, 48, "lowres_slip_pos:A11 lowres_slip_neg:A11-"),
    ("陶瓷", "roi_cer", "窄条", 15, 12, "lowres_crack_pos:A09 lowres_crack_neg:A09-"),
)


def eval_pairs():
    pairs = []
    for _, _, _, _, end, members in GROUPS:
        names = ["veval_v1_" + item.split(":")[0] for item in members.split()]
        first = names[0]
        if "exp_" in first:
            pairs.extend(Pair(first, n, "爆炸性断裂", "是", end * 30) for n in names[1:3])
        if "slip_" in first:
            pairs.extend(Pair(first, n, "未夹紧", "是", end * 30) for n in names[1:])
        if "delam_" in members:
            pairs.append(
                Pair(next(n for n in names if "delam_" in n), names[1], "界面分离", "是", end * 30)
            )
        if "site_metal" in first:
            pairs.extend(
                Pair(n, names[2], "site", label, end * 30)
                for n, label in zip(names, ("夹持根部", "标距外非根部"))
            )
        if "metal_brittle" in first:
            pairs.append(Pair(first, names[1], "mode", "脆性断裂", end * 30))
        if "anom_" in first:
            pairs.extend(
                Pair(n, control, "视频异常", "是", end * 30) for n, control in zip(names, names[2:])
            )
    return pairs


def build_eval_plan():
    sources = []
    for group, (family, grade, profile, duration, _, members) in enumerate(GROUPS):
        for token in members.split():
            name, code = token.split(":")
            site = (
                "夹口根部"
                if name.endswith("root")
                else "标距外非根部"
                if name.endswith("outside")
                else "标距内"
            )
            effect = {"anom_occl_key": "key", "anom_defocus_key": "blur", "anom_occl_nonkey": "corner"}.get(
                name, "clean"
            )
            band = "w_200_400" if name.startswith("lowres") else "w_gt_400"
            sources.append(
                _source(
                    "veval_v1_" + name,
                    900000000 + len(sources),
                    code[:3],
                    "neg" if code.endswith("-") else "pos",
                    family,
                    grade,
                    profile,
                    duration,
                    30,
                    band,
                    group,
                    site,
                    effect,
                )
            )
    return sources


def _sobol():
    """First six Sobol dimensions, 32-bit direction numbers and Gray code."""
    directions = [[1 << (31 - i) for i in range(32)]]
    for polynomial, initial in ((0, [1]), (1, [1, 3]), (1, [1, 3, 1]), (2, [1, 1, 1]), (1, [1, 1, 3, 3])):
        degree = len(initial)
        row = [m << (31 - i) for i, m in enumerate(initial)]
        for i in range(degree, 32):
            x = row[i - degree] ^ (row[i - degree] >> degree)
            for k in range(1, degree):
                if polynomial & (1 << (degree - k - 1)):
                    x ^= row[i - k]
            row.append(x)
        directions.append(row)
    point = [0] * len(directions)
    for n in range(1, 2**32):
        bit = (n & -n).bit_length() - 1
        for dim, row in enumerate(directions):
            point[dim] ^= row[bit]
        yield tuple(x / 2**32 for x in point)


def build_train_plan():
    rng = Random(20261212)
    points = _sobol()
    bands = ["w_gt_400"] * 540 + ["w_200_400"] * 324 + ["w_le_200"] * 216
    rates = [30] * 972 + [25] * 108
    rng.shuffle(bands)
    rng.shuffle(rates)
    plan = []
    for k, spec in FAMILIES.items():
        total = sum(spec.train)
        negatives = 35 if k == "A10" else total // 2 if k in ("A09", "A11", "A14") else 0
        variants = ["neg"] * negatives + ["pos"] * (total - negatives)
        rng.shuffle(variants)
        for tier, count in enumerate(spec.train):
            for _ in range(count):
                idx = total - len(variants) + 1
                variant = variants.pop()
                family = rng.choice(spec.materials)
                profile = {
                    "A01": rng.choice(("圆棒", "平板")),
                    "A02": "圆棒",
                    "A03": "狗骨",
                    "A04": "窄条",
                    "A05": "薄膜" if family == "高分子" else "窄条",
                    "A08": "圆棒",
                    "A10": "圆棒" if family == "陶瓷" else "平板",
                    "A11": "窄条",
                    "A12": "窄条",
                }.get(k, "平板")
                fps, u = rates.pop(), next(points)
                lo, hi = ((5, 20), (20, 60), (60, 220))[tier]
                duration = (lo * fps + int((hi - lo) * fps * u[0])) / fps
                site = "标距内"
                if k == "A05":
                    site = (
                        "夹口根部"
                        if profile == "薄膜"
                        else rng.choice(("标距内", "标距外非根部", "夹口根部"))
                    )
                effect = "clean"
                if k == "A14":
                    effect = rng.choice(
                        ("key", "blur", "outside") if variant == "pos" else ("clean", "corner", "shift")
                    )
                plan.append(
                    _source(
                        f"vtrain_v1_{k}_{idx:04d}",
                        100000000 + len(plan),
                        k,
                        variant,
                        family,
                        f"{family}_{profile}",
                        profile,
                        duration,
                        fps,
                        bands.pop(),
                        rng.randrange(100000),
                        site,
                        effect,
                        u,
                    )
                )
    return plan


def _source(
    name, seed, k, variant, family, grade, profile, duration, fps, band, group, site, effect, point=None
):
    ev = point is None
    pool, palette = ("eval", evaluation) if ev else ("train", training)
    _, length, width, embed, phase, view = point or (0.5, 0.5, 0.5, 0.5, 0.5, 0.5)
    pos = variant == "pos"
    slip, explosive, partial = k == "A11" and pos, k == "A10" and pos, k == "A09" and pos
    full = k not in ("A09", "A11", "A13")
    neck = k == "A01" or (k == "A13" and family == "金属")
    comp = family == "复材"
    material = Material(
        family, pool + "_" + grade, "层合" if comp else "均质", "平行" if comp else "不适用"
    )
    free = 0.85 + 0.35 * length
    thickness = None if profile == "圆棒" else 0.003 if profile == "薄膜" else 0.025
    feature = "过渡肩" if profile == "狗骨" else "双侧缺口" if k == "A09" and family == "金属" else "无特征"
    geometry = Geometry(
        profile,
        SECTIONS.get(profile, "矩形"),
        free,
        0.13 if ev and k == "A05" else 0.1 * (0.75 + 0.55 * width),
        thickness,
        (-0.22 * free, 0.22 * free),
        feature,
    )
    grip = "开槽筒夹" if profile == "圆棒" else ("旧双楔", "螺栓压板", "气动平口", "灌封端套")[group % 4]
    fixture = Fixture(
        "门式机架" if ev else ("单柱装置", "仅夹具与传力杆")[group % 2],
        "液压锯齿楔形" if ev else grip,
        0.12 * (0.8 + 0.45 * embed),
        "竖直" if ev or k in ("A10", "A12") else ("竖直", "水平", "倾斜")[group % 3],
        "下定上动" if ev else ("下定上动", "上定下动", "双向对拉")[group % 3],
        "未夹紧" if slip else "正常",
    )
    center = {"标距内": 0, "夹口根部": 0.475, "标距外非根部": 0.34}[site] * free
    # The upper lip occludes the first few pixels at this camera elevation.
    if ev and site == "夹口根部":
        center = 0.455 * free
    strain = 0.029 if ev and k == "A05" else 0.006 + 0.008 * width
    if neck or k in ("A03", "A12", "A13", "A11"):
        strain = 0.01 if slip else 0.15 + 0.25 * length
    loading = Loading(
        "分段停载" if k == "A13" else "近似匀速" if ev or group % 2 else "缓起加速",
        strain,
        "局部集中" if neck else "均匀",
        1.2 + width if neck else 0,
        0.08 * free,
        center,
    )
    steps = (12 if k == "A01" else 1) if full else None
    mode = {"A01": "韧性断裂", "A03": "半脆半韧断裂", "A07": "界面脱粘", "A12": "半脆半韧断裂"}.get(
        k, "脆性断裂"
    )
    debond_length = 0.234 if ev else 0.18
    debond_opening = 0.020 if ev else 0.015
    fracture = Fracture(
        "完全断裂" if full else "局部破坏但仍连接" if partial else "未呈现破坏",
        "爆炸性断裂" if explosive else mode if full else "不适用",
        site if full or partial else "不适用",
        center,
        # Distinguish the bilateral ceramic snap from its single-origin hard negative.
        "多处" if explosive else "双侧" if partial or name == "veval_v1_cer_snap_base" else "一处" if full else "不适用",
        0,
        "碎裂多面体" if explosive else "参差纤维" if comp else "曲折锯齿" if neck else "较平直",
        steps,
        debond_length if k == "A07" else 0,
        debond_opening if k == "A07" else 0,
        ("分层先于断裂" if ev else "同时开始") if k == "A07" else "开裂后断裂" if full else "不适用",
    )
    post = Post(
        "延迟续行停止" if ev and full and profile == "圆棒" else "断后即停",
        (22 if ev else 15 + int(width * 21)) if explosive else 0,
        "刚体多向崩散"
        if explosive
        else "残段脱夹滑落"
        if k == "A12"
        else "弹性回缩摆动"
        if full
        else "静止",
        0.6,
    )
    lo, hi = separation_window(duration)
    anchor = round((lo + (hi - lo) * (0.1 + 0.8 * phase)) * fps)
    onset = (anchor - (steps or 0)) / fps if full or slip or partial else None
    timeline = Timeline(
        duration, 0.5, onset, anchor / fps if full else None, duration - anchor / fps if full else None
    )
    lens = 68 if ev else (None, 35 + 10 * view, 100)[group % 3]
    camera = Camera(
        (0 if grade == "cfrp" else 10) if ev else (8 + 27 * view) * (-1 if group % 2 else 1),
        8,
        0 if ev or group % 4 else (-70, -45, -20, 20, 45, 70)[group // 4 % 6],
        "完整机架" if k == "A10" or grade in ("cfrp", "glass") else "两端夹具与试样",
        ({"shift": 0.1, "outside": 0.55}.get(effect, 0), 0),
        "透视" if lens else "正交",
        lens,
    )
    # Keep the original group rotation stable when adding a dedicated metal finish.
    colors = evaluation.GROUP_SPECIMENS if ev else training.SPECIMEN
    specimen = colors[group % len(colors)]
    if ev and family == "金属" and k not in ("A11", "A12"):
        specimen = evaluation.GRAPHITE if k == "A05" else evaluation.METAL_GRAY
    if ev and grade == "cfrp":
        specimen = evaluation.GRAPHITE
    if ev and family == "陶瓷":
        specimen = evaluation.GRAPHITE if profile == "圆棒" else evaluation.METAL_GRAY
    appearance = Appearance(
        "blender_eevee_pbr" if ev else "blender_workbench",
        specimen,
        "粗糙磨砂",
        palette.FIXTURE[group % len(palette.FIXTURE)],
        "实验室光学台" if ev else ("纯色板", "渐变灰", "简化工业墙")[group % 3],
        palette.BACKGROUND[group % len(palette.BACKGROUND)],
        "三点实验室光" if ev else ("正面柔光", "侧逆轮廓光", "强顶光")[group % 3],
        "夹口参考刻度" if k in ("A11", "A12") else "标距横线",
    )
    high_speed = k == "A10" or grade in ("cfrp", "glass")
    imaging = Imaging(
        band,
        {"w_gt_400": (960, 720), "w_200_400": (320, 640), "w_le_200": (180, 540)}[band],
        fps,
        6 if high_speed or k == "A12" else 1,
        0.4 if high_speed else 0,
        14 if effect == "blur" else 0,
        (18, 0) if ev else (16 + group % 11, 6 * view),
        {"key": "关键断口遮挡", "corner": "非关键角落遮挡"}.get(effect, "无"),
    )
    return Source(
        name,
        pool,
        seed,
        k,
        variant,
        "BLENDER_EEVEE" if ev else "BLENDER_WORKBENCH",
        material,
        geometry,
        fixture,
        loading,
        fracture,
        post,
        timeline,
        camera,
        appearance,
        imaging,
    )
