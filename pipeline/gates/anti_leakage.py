"""Static plan gates and separate, mandatory evidence checks for encoded pairs."""

import argparse
import ast
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path

from pipeline.assets.colors import delta_e, legacy_colors
from pipeline.assets.eval_assets import palette as evaluation
from pipeline.assets.train_assets import palette as training
from pipeline.export.packager import decode_table, truth_at
from pipeline.gates.telemetry_audit import check_pair_pixels
from pipeline.schema.archetypes import FAMILIES
from pipeline.schema.parameters import require
from pipeline.schema.samplers import build_eval_plan, build_train_plan, eval_pairs

ROOT = Path(__file__).resolve().parents[1]
PENDING = {"未夹紧", "爆炸性断裂"}
ACTIVE = {"mode", "site", "视频异常", "界面分离", "state"}


def audit_code(root=ROOT):
    for pool in ("eval", "train"):
        other = "train" if pool == "eval" else "eval"
        banned = {other + "_assets", "blender_" + other, "generator", "review"}
        for path in (root / "assets" / (pool + "_assets"), root / "engines" / ("blender_" + pool)):
            for file in path.rglob("*.py"):
                tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        names = [alias.name for alias in node.names]
                        if isinstance(node, ast.ImportFrom):
                            names.append(node.module or "")
                        for name in names:
                            require(not banned.intersection(name.split(".")), f"{file}: {name}")
                    if isinstance(node, ast.Call):
                        require(
                            ast.unparse(node.func).split(".")[-1]
                            not in ("import_module", "__import__", "cell_fracture"),
                            f"{file}: dynamic import/operator",
                        )
                    if isinstance(node, ast.Attribute):
                        require(ast.unparse(node) != "scene.node_tree", f"{file}: compositor")
                    if pool == "train":
                        if isinstance(node, ast.Constant) and isinstance(node.value, str):
                            require(
                                not re.search(r"EEVEE|CYCLES|ShaderNode|BSDF|PBR", node.value, re.I),
                                f"{file}: forbidden engine/material",
                            )
                        if isinstance(node, ast.Attribute):
                            require(node.attr not in ("use_nodes", "node_tree"), f"{file}: material nodes")


def palette_distance():
    def all_colors(p):
        return set(p.SPECIMEN + p.FIXTURE + p.BACKGROUND)

    legacy = legacy_colors()
    require(len(legacy) == 34, "historical palette changed")
    for p in (training, evaluation):
        require(min(delta_e(a, b) for a in p.SPECIMEN for b in p.BACKGROUND) >= 12, "contrast")
    minimum = min(delta_e(a, b) for a in all_colors(evaluation) for b in legacy | all_colors(training))
    require(minimum >= 15, f"palette collision {minimum}")
    return minimum


def check_source(s, pool):
    s.validate()
    require(s.pool == pool, "wrong pool")
    h, a, c, j = s.camera, s.appearance, s.fixture, s.imaging
    if pool == "eval":
        palette = evaluation
        require(
            re.fullmatch(r"veval_v1_[a-z0-9_]+", s.source_id) and 900000000 <= s.seed < 1000000000,
            "eval namespace/seed",
        )
        require(s.render_engine == "BLENDER_EEVEE" and a.render_style == "blender_eevee_pbr", "EEVEE")
        require(
            h.projection == "透视"
            and 60 <= h.lens_mm <= 75
            and abs(h.azimuth_deg) <= 12
            and h.roll_deg == 0,
            "eval lens",
        )
        require(
            c.machine_type == "门式机架"
            and c.grip_type == "液压锯齿楔形"
            and a.background_type == "实验室光学台"
            and a.lighting_preset == "三点实验室光",
            "eval assets",
        )
        require(j.fps == 30 and j.crf_and_noise == (18, 0), "eval encoding")
        require(
            280 <= j.resolution[0] <= 360
            if s.source_id.startswith("veval_v1_lowres_")
            else j.aspect_and_band == "w_gt_400",
            "eval ROI band",
        )
    else:
        palette = training
        require(
            re.fullmatch(r"vtrain_v1_" + s.archetype + r"_\d{4}", s.source_id)
            and 100000000 <= s.seed < 500000000,
            "train namespace/seed",
        )
        require(
            s.render_engine == "BLENDER_WORKBENCH" and a.render_style == "blender_workbench", "WORKBENCH"
        )
        require(h.projection == "正交" or 35 <= h.lens_mm <= 45 or h.lens_mm == 100, "train lens")
        require(
            c.machine_type != "门式机架"
            and c.grip_type != "液压锯齿楔形"
            and a.background_type != "实验室光学台"
            and a.lighting_preset != "三点实验室光",
            "train assets",
        )
    require(
        a.specimen_hex in palette.SPECIMEN
        and a.fixture_hex in palette.FIXTURE
        and a.bg_hex in palette.BACKGROUND,
        "color whitelist",
    )


def _planned_truth(s, pair):
    if pair.head in ("未夹紧", "爆炸性断裂", "视频异常", "界面分离"):
        family = {"未夹紧": "A11", "爆炸性断裂": "A10", "视频异常": "A14", "界面分离": "A07"}[pair.head]
        if pair.head == "界面分离":
            require(s.material.family == "复材", "masked auxiliary")
        return "是" if s.positive(family) else "否"
    if pair.head == "site":
        return {"夹口根部": "夹持根部"}.get(s.fracture.site_class, s.fracture.site_class)
    if pair.head == "mode":
        return s.fracture.mechanism
    return "发生断裂" if s.timeline.final_separation_s is not None else "未断裂"


def _lock_conditions(a, b, head):
    """Whitelist the fields changed by each intervention, including pressure controls."""
    require(
        a.material == b.material
        and a.geometry == b.geometry
        and a.appearance == b.appearance
        and a.camera == b.camera,
        "material/geometry/appearance/camera",
    )
    require(a.fracture.crack_angle_deg == b.fracture.crack_angle_deg, "E6 mismatch")
    fixture, loading, imaging = a.fixture, a.loading, a.imaging
    fracture, post = a.fracture, a.post
    if head == "未夹紧":
        fixture = replace(fixture, clamp_state=b.fixture.clamp_state)
        loading = replace(loading, stretch_factor=b.loading.stretch_factor)
        if b.archetype == "A12":
            # A12 adds a full break, later release and rigid-body stepping.
            fracture = b.fracture
            post = replace(post, free_segment_motion=b.post.free_segment_motion)
            imaging = replace(imaging, substeps_per_frame=b.imaging.substeps_per_frame)
    elif head == "视频异常":
        imaging = replace(imaging, occlusion=b.imaging.occlusion, defocus_radius=b.imaging.defocus_radius)
    elif head == "site":
        loading = replace(loading, neck_center=b.loading.neck_center)
        fracture = replace(fracture, site_class=b.fracture.site_class, site_coord=b.fracture.site_coord)
    elif head == "mode":
        loading = replace(
            loading,
            strain_distribution=b.loading.strain_distribution,
            stretch_factor=b.loading.stretch_factor,
            neck_amplitude=b.loading.neck_amplitude,
            neck_sigma=b.loading.neck_sigma,
        )
        fracture = replace(
            fracture,
            mechanism=b.fracture.mechanism,
            progression_frames=b.fracture.progression_frames,
            surface_morphology=b.fracture.surface_morphology,
        )
    elif head == "爆炸性断裂":
        fracture = replace(
            fracture,
            mechanism=b.fracture.mechanism,
            crack_init_count=b.fracture.crack_init_count,
            surface_morphology=b.fracture.surface_morphology,
        )
        post = replace(
            post, free_shard_count=b.post.free_shard_count, free_segment_motion=b.post.free_segment_motion
        )
    elif head == "界面分离":
        fracture = replace(
            fracture,
            mechanism=b.fracture.mechanism,
            debond_length=b.fracture.debond_length,
            debond_opening=b.fracture.debond_opening,
            event_order=b.fracture.event_order,
        )
    elif head == "crack_not_yet_fractured_stress":
        fracture = replace(
            fracture,
            outcome=b.fracture.outcome,
            crack_init_count=b.fracture.crack_init_count,
            site_class=b.fracture.site_class,
        )
    require(
        (fixture, loading, imaging, fracture, post)
        == (b.fixture, b.loading, b.imaging, b.fracture, b.post),
        "non-target parameter changed",
    )
    x, y = a.timeline, b.timeline
    require((x.duration_s, x.load_start_s) == (y.duration_s, y.load_start_s), "G1/G2")
    if x.final_separation_s is not None and y.final_separation_s is not None:
        require(x.final_separation_s == y.final_separation_s, "G4 mismatch")
        if head != "mode":
            require(
                x.first_crack_s == y.first_crack_s
                and a.fracture.progression_frames == b.fracture.progression_frames,
                "G3/E8 mismatch",
            )


def _check_controls(sources):
    # These are parallel state diagnostics. Neither side has lost connectivity.
    for stem in ("crack_cer", "crack_metal", "lowres_crack"):
        pos, neg = (sources[f"veval_v1_{stem}_{v}"] for v in ("pos", "neg"))
        require(pos.positive("A09") and neg.archetype == "A09" and neg.variant == "neg", "A09 controls")
        _lock_conditions(pos, neg, "crack_not_yet_fractured_stress")
    # Keep both anomaly pairs in one common experimental scene.
    _lock_conditions(sources["veval_v1_anom_clean"], sources["veval_v1_anom_occl_nonkey"], "视频异常")


def check_pair(pair, sources):
    require(pair.head in ACTIVE | PENDING, "unknown head")
    a, b = sources[pair.positive], sources[pair.negative]
    for s in (a, b):
        check_source(s, "eval")
        require(s.archetype != "A09" and s.source_id in (pair.positive, pair.negative), "pressure only")
        require(type(pair.end_frame) is int and 0 <= pair.end_frame < s.total_frames, "cut")
        anchor = s.timeline.final_separation_s or s.timeline.first_crack_s
        require(anchor is None or pair.end_frame >= round(anchor * s.imaging.fps), "premature cut")
    require(a.source_id == pair.positive and b.source_id == pair.negative, "pair ID")
    _lock_conditions(a, b, pair.head)
    require(_planned_truth(a, pair) == pair.label != _planned_truth(b, pair), "pair truth")
    return "pending_activation" if pair.head in PENDING else "active"


def pair_record(pair, sources, timelines, tables, pixel_metrics):
    status = check_pair(pair, sources)
    check_pair_pixels(**pixel_metrics)
    values, ends = [], []
    for key in (pair.positive, pair.negative):
        entry = timelines[key]
        pts = decode_table(sources[key], tables[key])
        require(entry["source_id"] == key and entry["fps"] == sources[key].imaging.fps, "timeline ID/fps")
        ends.append(pts[pair.end_frame])
        values.append(truth_at(entry, pts, pair.end_frame, pair.head))
    require(
        ends[0] == ends[1] and values[0] == pair.label != values[1] and "无法判断" not in values,
        "decoded pair truth",
    )
    source = sources[pair.positive]
    return {
        "pair_id": pair.pair_id,
        "target_head": pair.head,
        "target_label": pair.label,
        "positive_source_id": pair.positive,
        "negative_source_id": pair.negative,
        "slot_status": status,
        "eval_t_end_frame": pair.end_frame,
        "eval_t_end_sec": ends[0],
        "shared_material_and_profile": source.material.grade_name + "_" + source.geometry.profile,
    }


def scoreable(record, activated=()):
    head = record["target_head"]
    require(head in ACTIVE | PENDING and set(activated) <= PENDING, "unregistered head")
    require(record["slot_status"] == ("active" if head in ACTIVE else "pending_activation"), "slot status")
    return head in ACTIVE or head in activated


def audit_plans(evals, trains):
    audit_code()
    minimum = palette_distance()
    for pool, items in (("eval", evals), ("train", trains)):
        for s in items:
            check_source(s, pool)
        require(
            len(items) == len({s.source_id for s in items}) == len({s.seed for s in items}), "duplicate"
        )
    require(
        not {s.material.grade_name for s in evals}.intersection(s.material.grade_name for s in trains),
        "shared grade",
    )
    main = Counter(s.archetype for s in evals if s.imaging.aspect_and_band == "w_gt_400")
    require(
        len(evals) == 36 and all(main[k] == spec.main_eval for k, spec in FAMILIES.items()), "eval quotas"
    )
    require(
        Counter((s.archetype, s.variant) for s in evals if s.imaging.aspect_and_band == "w_200_400")
        == Counter((k, v) for k in ("A09", "A10", "A11") for v in ("pos", "neg")),
        "ROI quotas",
    )
    counts = Counter(
        (s.archetype, 0 if s.timeline.duration_s < 20 else 1 if s.timeline.duration_s < 60 else 2)
        for s in trains
    )
    for k, spec in FAMILIES.items():
        require(tuple(counts[k, i] for i in range(3)) == spec.train, k + " quotas")
    require(
        Counter(s.variant for s in trains if s.archetype == "A10") == {"pos": 65, "neg": 35}, "A10 quota"
    )
    require(
        Counter(s.imaging.aspect_and_band for s in trains)
        == {"w_gt_400": 540, "w_200_400": 324, "w_le_200": 216},
        "band quotas",
    )
    sources = {s.source_id: s for s in evals}
    expected = {
        s.source_id: (s.archetype, s.variant, s.material.family, s.geometry.profile)
        for s in build_eval_plan()
    }
    require(
        {k: (s.archetype, s.variant, s.material.family, s.geometry.profile) for k, s in sources.items()}
        == expected,
        "eval roster",
    )
    _check_controls(sources)
    pairs = eval_pairs()
    require(len({p.pair_id for p in pairs}) == len(pairs) == 17, "pair count")
    slots = Counter(check_pair(p, sources) for p in pairs)
    require(slots == {"active": 7, "pending_activation": 10}, "head quotas")
    return {"eval": len(evals), "train": len(trains), "min_delta_e": minimum, **slots}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-plans", action="store_true", required=True)
    parser.parse_args()
    print(audit_plans(build_eval_plan(), build_train_plan()))
