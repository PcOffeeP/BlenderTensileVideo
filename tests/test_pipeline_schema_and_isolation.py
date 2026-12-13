"""Plan §8, Phase 1. No media or Blender. All pixels and PTS here are test fixtures."""

import json
from collections import Counter
from dataclasses import fields, replace
from pathlib import Path

import pytest

from pipeline.assets.colors import delta_e, legacy_colors
from pipeline.assets.eval_assets import palette
from pipeline.export.packager import curve_prefix, curve_rows, records
from pipeline.export.streaming import reserved_truth, sample_indices, target
from pipeline.gates.anti_leakage import (
    audit_code,
    audit_plans,
    check_pair,
    check_source,
    pair_record,
    palette_distance,
    scoreable,
)
from pipeline.gates.telemetry_audit import (
    anomaly_spans,
    check_pair_pixels,
    check_variant,
)
from pipeline.schema.parameters import Timeline, separation_window
from pipeline.schema.samplers import build_eval_plan, build_train_plan, eval_pairs

EVAL = {s.source_id: s for s in build_eval_plan()}
TRAIN = build_train_plan()


def ev(name):
    return EVAL["veval_v1_" + name]


def train(k, variant="pos"):
    return next(s for s in TRAIN if s.archetype == k and s.variant == variant)


def edit(s, group, **kw):
    return replace(s, **{group: replace(getattr(s, group), **kw)})


def table(n, fps):
    return [float(f"{i / fps:.6f}") for i in range(n)]


def fixture(s, **options):
    n = s.total_frames
    pts = table(n, s.imaging.fps)
    roi = [(0, 0, 1)] * n
    ratios = [1] * n
    if s.positive("A14"):
        hit = (0, 14, 1) if s.imaging.defocus_radius else (0.65, 0, 1)
        roi[n // 2 :] = [hit] * (n - n // 2)
    if s.archetype == "A01":
        ratios[n // 2 :] = [0.7] * (n - n // 2)
    return records(s, pts, roi=roi, neck_ratios=ratios, cuts=[0, n // 2, n - 1], **options)


def test_all_plans_and_schema():
    groups = "material geometry fixture loading fracture post timeline camera appearance imaging".split()
    counts = [len(fields(getattr(TRAIN[0], g))) for g in groups]
    # H6 includes lens_mm, I5 includes bg_hex.
    assert counts == [4, 7, 6, 6, 11, 4, 5, 7, 8, 8] and sum(counts) - 2 == 64
    report = audit_plans(list(EVAL.values()), TRAIN)
    assert (report["eval"], report["train"], report["active"], report["pending_activation"]) == (
        36,
        1080,
        7,
        10,
    )
    assert TRAIN == build_train_plan()
    assert Counter(sum(s.timeline.duration_s >= v for v in (20, 60)) for s in TRAIN) == {
        0: 270,
        1: 324,
        2: 486,
    }
    assert Counter(s.imaging.fps for s in TRAIN) == {25: 108, 30: 972}
    assert Counter(s.variant for s in TRAIN if s.archetype == "A10") == {"pos": 65, "neg": 35}
    assert len(legacy_colors()) == 34 and palette_distance() >= 15
    assert delta_e("#000000", "#FFFFFF") == pytest.approx(100, abs=0.001)


def test_palette_regression(monkeypatch):
    monkeypatch.setattr(palette, "FIXTURE", ("#429D96",))
    with pytest.raises(ValueError, match="palette collision"):
        palette_distance()


@pytest.mark.parametrize(
    "folder,code",
    [
        ("assets/eval_assets", "import pipeline.assets.train_assets as p"),
        ("engines/blender_eval", "from pipeline.engines import blender_train as t"),
        ("engines/blender_eval", "from ... import generator"),
        ("assets/eval_assets", "import review.replay"),
        ("assets/train_assets", "import pipeline.assets.eval_assets"),
        ("engines/blender_train", "engine='BLENDER_EEVEE'"),
        ("engines/blender_train", "mat.node_tree.nodes.new('ShaderNodeBsdfPrincipled')"),
        ("engines/blender_train", "engine='CYCLES'"),
        ("engines/blender_eval", "importlib.import_module('review')"),
    ],
)
def test_ast_isolation(tmp_path, folder, code):
    path = tmp_path / folder / "child"
    path.mkdir(parents=True)
    (path / "bad.py").write_text(code, encoding="utf-8")
    with pytest.raises(ValueError):
        audit_code(tmp_path)


@pytest.mark.parametrize(
    "change",
    [
        lambda s: replace(s, seed=499999999),
        lambda s: replace(s, source_id="vtrain_v1_A10_0001"),
        lambda s: replace(s, render_engine="CYCLES"),
        lambda s: replace(s, reference_source_id="real"),
        lambda s: replace(s, real_source_ids=("real",)),
        lambda s: edit(s, "camera", lens_mm=45),
        lambda s: edit(s, "fixture", grip_type="旧双楔"),
        lambda s: edit(s, "appearance", bg_hex="#FFFFFF"),
        lambda s: edit(s, "imaging", resolution=(1280, 720)),
        lambda s: edit(s, "imaging", resolution=(321, 640)),
        lambda s: edit(s, "imaging", fps=30.0),
        lambda s: edit(s, "fracture", crack_init_count="一处"),
        lambda s: edit(s, "fracture", progression_frames=True),
        lambda s: edit(s, "post", free_shard_count=0),
        lambda s: edit(s, "loading", stretch_factor=float("nan")),
        lambda s: edit(s, "geometry", gauge_span=(-1, 1)),
        lambda s: edit(s, "fracture", site_class="夹口根部"),
        lambda s: edit(s, "loading", neck_amplitude=1),
    ],
)
def test_reject_corrupt_source(change):
    with pytest.raises(ValueError):
        check_source(change(ev("exp_cer_pos")), "eval")


@pytest.mark.parametrize("duration", [5.0, 7.9, 8.0, 60.0, 220.0])
@pytest.mark.parametrize("k", ["A09", "A11", "A02"])
def test_duration_endpoints(duration, k):
    lo, hi = separation_window(duration)
    assert hi > lo
    if duration in (5, 8):
        assert hi - lo == pytest.approx(0.75 if duration == 5 else 1.2)
    s = train(k)
    for end in (lo, hi):
        full = k == "A02"
        timeline = Timeline(
            duration,
            1,
            end - 1 / s.imaging.fps if full else end,
            end if full else None,
            duration - end if full else None,
        )
        source = replace(s, timeline=timeline)
        source.validate()
        with pytest.raises(ValueError):
            edit(source, "timeline", load_start_s=1.1 if duration < 8 else 0.1).validate()
        with pytest.raises(ValueError):
            edit(source, "timeline", first_crack_s=duration - 1).validate()
        with pytest.raises(ValueError):
            edit(source, "fracture", progression_frames=2).validate()
        with pytest.raises(ValueError):
            edit(source, "timeline", post_observe_s=1).validate()


@pytest.mark.parametrize("family", ["metal", "poly"])
def test_m2_cross_outcomes(family):
    slip = ev(f"slip_{family}_pos")
    drop = ev(f"degrip_{family}_pos")
    assert slip.timeline.final_separation_s is slip.fracture.progression_frames is None
    pair = next(p for p in eval_pairs() if p.positive == slip.source_id and p.negative == drop.source_id)
    assert check_pair(pair, EVAL) == "pending_activation"
    with pytest.raises(ValueError, match="G3"):
        check_pair(pair, {**EVAL, drop.source_id: edit(drop, "timeline", first_crack_s=None)})
    assert fixture(drop)[2]["unclamped_start_sec"] is None
    assert fixture(slip)[2]["unclamped_start_sec"] is not None


def test_locked_fields_and_contradictions():
    pair = next(p for p in eval_pairs() if p.label == "夹持根部")
    bad = [
        replace(pair, negative=ev("site_film_root").source_id),
        replace(pair, label="标距内"),
        replace(pair, head="开裂"),
        replace(pair, end_frame=1),
    ]
    for p in bad:
        with pytest.raises(ValueError):
            check_pair(p, EVAL)
    for group, changes in [
        ("timeline", {"load_start_s": 0.8}),
        ("camera", {"lens_mm": 71}),
        ("geometry", {"width_or_diameter": 0.099}),
        ("appearance", {"markers": "无"}),
    ]:
        with pytest.raises(ValueError):
            check_pair(pair, {**EVAL, pair.negative: edit(EVAL[pair.negative], group, **changes)})


def test_pair_records_and_activation():
    timelines = {key: fixture(s)[2] for key, s in EVAL.items()}
    tables = {key: table(s.total_frames, 30) for key, s in EVAL.items()}
    pixels = {"first_ssim": 0.99, "roi_peak_ssim": 0.985, "changed_pixels_ge40": 800}
    pairs = [pair_record(p, EVAL, timelines, tables, pixels) for p in eval_pairs()]
    assert sum(map(scoreable, pairs)) == 7
    assert all(scoreable(p, {"未夹紧", "爆炸性断裂"}) for p in pairs)
    with pytest.raises(ValueError):
        scoreable({**pairs[0], "slot_status": "active"})
    assert not any("crack" in rec["pair_id"] for rec in pairs)
    timelines[eval_pairs()[0].positive]["explosive_start_sec"] = None
    with pytest.raises(ValueError):
        pair_record(eval_pairs()[0], EVAL, timelines, tables, pixels)
    for bad in ((0.989, 0.985, 800), (0.99, 0.986, 800), (0.99, 0.985, 799)):
        with pytest.raises(ValueError):
            check_pair_pixels(*bad)


@pytest.mark.parametrize(
    "suffix,label", [("root", "夹持根部"), ("outside", "标距外非根部"), ("gauge", "标距内")]
)
def test_site(suffix, label):
    meta, row, e = fixture(ev("site_metal_" + suffix))
    assert len(row) == 28 and e["authoritative_site"] == row["断裂位置"] == label
    assert target(e, e["t_frac_post"], [e["t_frac_post"]])["head_site"] == label
    if suffix == "root":
        assert meta["expected_labels"]["断裂位置"] == "夹口根部"


@pytest.mark.parametrize("fps,index", [(24, 145), (24, 146), (30, 1801), (30, 1802)])
def test_decoded_event_boundary(fps, index):
    # Read the actual §7.2 contract example. 24 fps only exercises the downstream reader.
    doc = (Path(__file__).parents[1] / "docs/dual-batch-virtual-video-plan.md").read_text(encoding="utf-8")
    example = json.loads(doc.split("### 7.2")[1].split("```json")[1].split("```")[0])
    pts = table(example["total_frames"], fps)
    if index == 1801:
        assert example["t_frac_post"] == pts[index] == example["explosive_start_sec"]
    example.update(
        fps=fps,
        fracture_frame_pre=index - 1,
        fracture_frame_post=index,
        t_frac_pre=pts[index - 1],
        t_frac_post=pts[index],
        explosive_start_sec=pts[index],
    )
    for i, expected in [(index - 1, "未断裂"), (index, "发生断裂")]:
        times = [pts[j] for j in sample_indices(i, fps)]
        assert target(example, pts[i], times)["head_state"] == expected
        assert reserved_truth(example, pts[i])["爆炸性断裂"] == int(i == index)
    with pytest.raises(ValueError):
        target(example, pts[index - 1], times)


@pytest.mark.parametrize("index", [1801, 1802])
def test_export_uses_decoded_times(index):
    s = replace(ev("exp_cer_pos"), timeline=Timeline(80, 1, (index - 1) / 30, index / 30, 80 - index / 30))
    _, row, e = fixture(s)
    assert row["材料类型"] == e["material_type"] == "其他(无机非)"
    assert e["t_frac_post"] == e["explosive_start_sec"] == row["断裂时间点"] == round(index / 30, 6)
    assert e["t_frac_post"] != index / 30


def test_uniform_vs_local():
    s = train("A03")
    meta, _, e = fixture(s)
    assert meta["expected_labels"]["单一主要破坏类别"] == "半脆半韧断裂"
    assert e["authoritative_mode"] == "无法判断" and e["t_necking_start"] is None
    assert not target(e, e["t_frac_pre"], [0])["is_pre_fracture_warning"]
    assert fixture(s, dual_region_evidence=True)[2]["authoritative_mode"] == "半脆半韧断裂"
    entry = fixture(ev("metal_ductile_neg"))[2]
    neck = entry["t_necking_start"]
    assert target(entry, neck, [neck])["is_pre_fracture_warning"]
    assert not target(entry, neck - 0.1, [0])["is_pre_fracture_warning"]


def test_curve_prefix():
    rows = list(
        curve_rows([0, 0.033333, 0.066667], [(0, 0, 0, "idle"), (0.2, 0.2, 1, "peak"), (0.2, 0, 0, "drop")])
    )
    before = curve_prefix(rows, 0.033333)
    rows[0]["curve_regime"] = "fracture"
    rows[-1]["nominal_load_norm"] = "unreadable"
    assert before == curve_prefix(rows, 0.033333) == [(0, 0, 0, 0), (0.033333, 0.2, 0.2, 1)]
    with pytest.raises(ValueError):
        list(curve_rows([0, 0.033333], [(0, 0, 0, "idle")]))


def test_offset_only_and_half_open_spans():
    pos = next(s for s in TRAIN if s.positive("A14") and s.camera.offset_xy[0] > 0.35)
    neg = next(
        s for s in TRAIN if s.archetype == "A14" and s.variant == "neg" and s.camera.offset_xy[0] > 0.05
    )
    for s in (pos, neg):
        assert s.imaging.occlusion == "无" and s.imaging.defocus_radius == 0
        pts = table(s.total_frames, s.imaging.fps)
        roi = [(0, 0, 1)] * len(pts)
        if s is pos:
            with pytest.raises(ValueError):
                anomaly_spans(s, pts, roi)
            roi[4:6] = [(0, 0, 0.35)] * 2
            assert anomaly_spans(s, pts, roi) == [(pts[4], pts[6])]
        else:
            assert anomaly_spans(s, pts, roi) == []
            roi[-1] = (0, 0, 0.99)
            with pytest.raises(ValueError):
                anomaly_spans(s, pts, roi)


def test_negative_controls_no_dynamic_hits():
    single = ev("exp_cer_single")
    assert single.fracture.crack_init_count == "一处"
    check_source(single, "eval")
    with pytest.raises(ValueError):
        edit(single, "fracture", crack_init_count="多处").validate()
    check_variant(single, {"free_shard_count": 0, "snap_or_broom_visible": True}, [])
    check_variant(
        ev("crack_cer_neg"),
        {"connected": True, "opening_px": 0, "bridge_ratio": 1, "scratch_visible": True},
        [],
    )
    check_variant(
        ev("slip_poly_neg"),
        {"connected": True, "max_grip_slip": 0, "pre_strain": 0.2, "local_neck_ratio": 1},
        [],
    )
    evidence = {"connected": True, "opening_px": 3, "bridge_ratio": 0.3, "visible_frames": [99]}
    check_variant(ev("crack_cer_pos"), evidence, sample_indices(99, 30))
    with pytest.raises(ValueError):
        check_variant(ev("crack_cer_pos"), evidence, sample_indices(98, 30))


@pytest.mark.parametrize("negative", ["crack_metal_neg", "crack_cer_neg", "lowres_crack_neg"])
def test_pressure_controls_locked_outside_denominator(negative):
    source = ev(negative)
    for bad in (
        edit(source, "material", family="金属", grade_name="different_metal"),
        edit(source, "camera", lens_mm=72),
    ):
        with pytest.raises(ValueError):
            audit_plans(list({**EVAL, source.source_id: bad}.values()), TRAIN)


@pytest.mark.parametrize(
    "group,change",
    [
        ("fracture", {"crack_angle_deg": 45}),
        ("loading", {"stretch_factor": 0.03}),
        ("post", {"free_segment_motion": "静止"}),
    ],
)
def test_site_intervention_only(group, change):
    s = ev("site_metal_gauge")
    pair = next(p for p in eval_pairs() if p.negative == s.source_id)
    with pytest.raises(ValueError):
        check_pair(pair, {**EVAL, s.source_id: edit(s, group, **change)})


def test_half_frame_ties_preserve_progression_length():
    s = replace(ev("exp_cer_single"), timeline=Timeline(20, 1, 374.5 / 30, 375.5 / 30, 20 - 375.5 / 30))
    meta, _, entry = fixture(s)
    assert entry["fracture_frame_post"] - meta["first_event_frame"] == s.fracture.progression_frames == 1
    assert meta["first_event_sec"] == table(600, 30)[375]


def test_anomaly_cannot_substitute_wrong_effect():
    s = ev("anom_defocus_key")
    with pytest.raises(ValueError):
        anomaly_spans(s, table(s.total_frames, 30), [(0, 0, 0.2)] * s.total_frames)
