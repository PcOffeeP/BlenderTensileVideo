"""Phase 2, no image generation. Probe records below are explicitly synthetic."""

import itertools
from collections import Counter
from dataclasses import replace
from math import dist

import pytest

from pipeline.engines.blender_eval.specimens import markings, solids
from pipeline.engines.mechanics import Motion
from pipeline.engines.schedule import observation_frames, schedule
from pipeline.export.eval_source import assemble, decoded_pts, verify_downstream
from pipeline.export.streaming import sample_indices, target
from pipeline.run_batch import preflight
from pipeline.schema.samplers import build_eval_plan, eval_pairs

PLAN = {s.source_id: s for s in build_eval_plan()}


def source(suffix):
    return PLAN["veval_v1_" + suffix]


def probe(s):
    w, h = s.imaging.resolution
    fps = s.imaging.fps
    return {
        "streams": [
            {
                "width": w,
                "height": h,
                "codec_name": "h264",
                "duration": str(s.timeline.duration_s),
                "avg_frame_rate": f"{fps}/1",
            }
        ],
        "frames": [{"best_effort_timestamp_time": f"{i / fps:.6f}"} for i in range(s.total_frames)],
    }


def simulated(s):
    """Build test observations only. Never persisted, never a substitute for decode or inspection."""
    m = Motion(s)
    pts = decoded_pts(s, probe(s))
    roi = [(0, 0, 1)] * s.total_frames
    if s.positive("A14"):
        hit = (0, 14, 1) if s.imaging.defocus_radius else (0.8, 0, 1)
        roi[m.post - 18 : m.post + 121] = [hit] * 139
    evidence = {"first_disconnected_frame": m.post, "visible_frames": range(m.onset or 0, s.total_frames)}
    if s.archetype == "A07":
        evidence.update(min_layer_gap=0.014, opening_px=4, penetration=False)
    if s.archetype == "A09":
        evidence.update(
            connected=True,
            opening_px=5 if s.positive("A09") else 0,
            bridge_ratio=0.28 if s.positive("A09") else 1,
            scratch_visible=True,
        )
    if s.archetype == "A10":
        evidence.update(
            free_shard_count=s.post.free_shard_count,
            volume_error=0.002,
            visible_moving_fraction=0.8,
            suspended_count=0,
            snap_or_broom_visible=True,
        )
    if s.archetype == "A11":
        f = m.frame(m.stop)
        evidence.update(
            connected=True,
            slip=f.slip,
            pre_strain=f.strain,
            max_grip_slip=f.slip,
            local_neck_ratio=f.neck_ratio,
        )
    return pts, {"roi": roi, "evidence": evidence, "neck_ratios": [f.neck_ratio for f in m.frames()]}


@pytest.mark.parametrize("s", PLAN.values(), ids=PLAN.keys())
def test_qualitative_motion_and_export(s):
    summary = preflight(s)
    assert summary["max_endpoint_residual"] < 1e-10
    pts, kwargs = simulated(s)
    meta, row, entry, curves = assemble(s, pts, **kwargs)
    assert len(curves) == s.total_frames
    assert all(c["frame_idx"] == i and c["time_sec"] == pts[i] for i, c in enumerate(curves))
    assert meta["visual_review"] == meta["label_review"] == "pending"
    assert len(row) == 28 and all(f == "virtual_eval" for f in entry["fold_assignment"].values())
    assert entry["eval_sample_t_ends"] == [pts[i] for i in summary["cuts"]]
    if summary["post"] is not None:
        i = summary["post"]
        assert curves[i]["nominal_load_norm"] == 0 and curves[i - 1]["nominal_load_norm"] > 0
        assert curves[i]["time_sec"] == entry["t_frac_post"]
    assert entry["has_partial_crack"] == s.positive("A09")
    assert all(0 <= c["nominal_load_norm"] <= 1 for c in curves)


@pytest.mark.parametrize("mode", ["下定上动", "上定下动", "双向对拉"])
def test_field_volume_and_both_anchors(mode):
    s = source("metal_ductile_neg")
    m = Motion(replace(s, fixture=replace(s.fixture, motion_mode=mode)))
    f = m.frame(m.stop)
    assert 0.35 <= f.neck_ratio <= 0.78
    assert m.frame(m.peak).load == 1 and m.peak < m.post - 1
    assert m.frame(m.peak - 1).neck_ratio > 0.85 >= m.frame(m.peak).neck_ratio
    for side, shift in ((-1, f.low), (1, f.high)):
        z = side * (m.half + 0.01)
        assert m.point(z, f) == pytest.approx((z + shift, 1))
    # Integrate deformed volume per unit initial section over the same material interval.
    points = [m.point(i * m.step - m.half, f) for i in range(m.subdivisions + 1)]
    volume = sum((y - x) * 0.5 * (a * a + b * b) for (x, a), (y, b) in itertools.pairwise(points))
    assert volume == pytest.approx(2 * m.half, rel=1e-4)


@pytest.mark.parametrize(
    "suffix",
    [
        "crack_metal_pos",
        "crack_cer_pos",
        "metal_ductile_neg",
        "site_metal_root",
        "exp_cer_pos",
        "delam_cfrp_pos",
        "slip_poly_pos",
        "degrip_metal_pos",
    ],
)
def test_manifold_key_states(suffix):
    s = source(suffix)
    m = Motion(s)
    for i in {0, m.onset - 1, m.onset, m.post or m.stop, s.total_frames - 1}:
        f = m.frame(i)
        pieces = solids(m, f)
        layers = 6 if s.material.structure == "层合" else 1
        assert len(pieces) == layers * (2 if f.separated else 1)
        for part in pieces:
            edges = Counter((a, b) for face in part.faces for a, b in zip(face, face[1:] + face[:1]))
            assert all(edges[a, b] == edges[b, a] == 1 for a, b in edges)
            assert all(dist(part.vertices[a], part.vertices[b]) > 1e-8 for a, b in edges)
            assert len(part.vertices) - len(edges) // 2 + len(part.faces) == 2
        if f.separated and layers == 1:
            assert max(z for _, _, z in pieces[0].vertices) < min(z for _, _, z in pieces[1].vertices)


def test_locked_first_geometries():
    for pair in eval_pairs():
        a, b = [Motion(PLAN[key]) for key in (pair.positive, pair.negative)]
        assert solids(a, a.frame(0)) == solids(b, b.frame(0))


def test_slip_and_post_fracture_are_disjoint():
    slip = Motion(source("slip_poly_pos"))
    assert slip.post is None and slip.frame(slip.onset - 1).slip == 0
    assert slip.frame(slip.onset).slip > 0
    assert slip.frame(slip.stop).slip > slip.s.fixture.embed_length
    assert slip.frame(slip.stop).load == 0 and slip.frame(slip.stop).strain < 0.02
    drop = Motion(source("degrip_poly_pos"))
    assert drop.frame(drop.post - 1).strain >= 0.05
    assert drop.frame(drop.post + 4).degrip == 0 < drop.frame(drop.post + 5).degrip
    assert all(f.slip == 0 and (not f.degrip or f.load == 0) for f in drop.frames())


@pytest.mark.parametrize("suffix", ["degrip_poly_pos", "degrip_metal_pos"])
def test_degrip_paint_handoff(suffix):
    m = Motion(source(suffix))
    clamped = m.frame(m.post + 4)
    paint = markings(m, clamped, upper_only=True)
    assert len(paint) == 10 and all(mark.finish == "ink" for mark in paint)
    assert paint == markings(m, clamped)
    assert not markings(m, m.frame(m.post + 5))


def test_crack_and_scratch_curves():
    m = Motion(source("crack_cer_pos"))
    n = Motion(source("crack_cer_neg"))
    assert m.frame(m.onset - 1).load > m.frame(m.onset).load > 0
    assert m.frame(m.stop).load > 0 and not m.frame(m.stop).separated
    loads = [f.load for f in n.frames()]
    assert loads == sorted(loads)
    delam = Motion(source("delam_cfrp_pos"))
    assert 0.1 <= delam.frame(delam.onset - 1).load - delam.frame(delam.onset).load <= 0.25


def test_slow_load_and_dynamic_coverage():
    m = Motion(source("metal_ductile_neg"))
    stop = m.post + 100
    plan = schedule(m, 400, settled_from=stop)
    assert plan.indices[0] == 0 and plan.indices[-1] == stop
    assert max(b - a for a, b in zip(plan.indices, plan.indices[1:])) <= 10
    assert len(plan.indices) < stop
    assert set(range(m.peak - 3 * m.fps, stop + 1)) <= set(plan.indices)
    assert {m.peak, m.post - 1, m.post} <= set(observation_frames(m))
    with pytest.raises(ValueError):
        schedule(m, 400, settled_from=m.post - 2)


def test_bad_streams_and_corrupted_physics():
    s = source("site_metal_gauge")
    for key, value in (
        ("width", 1280),
        ("avg_frame_rate", "25/1"),
        ("duration", "21"),
        ("codec_name", "hevc"),
    ):
        data = probe(s)
        data["streams"][0][key] = value
        with pytest.raises(ValueError):
            decoded_pts(s, data)
    data = probe(s)
    data["frames"][42] = data["frames"][41]
    with pytest.raises(ValueError):
        decoded_pts(s, data)
    data = probe(s)
    data["frames"].pop()
    with pytest.raises(ValueError):
        decoded_pts(s, data)
    pts, kwargs = simulated(s)
    kwargs["evidence"]["first_disconnected_frame"] += 1
    with pytest.raises(ValueError):
        assemble(s, pts, **kwargs)


def test_downstream_boundary_refuses_drift():
    s = source("metal_ductile_neg")
    pts, kwargs = simulated(s)
    entry = assemble(s, pts, **kwargs)[2]

    def sampler(i, fps, **config):
        return sample_indices(i, fps)

    assert verify_downstream(entry, pts, sampler, target) == len(entry["eval_sample_t_ends"])
    with pytest.raises(ValueError):
        verify_downstream(entry, pts, lambda *a, **kw: [0], target)
    with pytest.raises(ValueError):
        verify_downstream(entry, pts, sampler, lambda *a: {})
    kwargs["neck_ratios"][0] = 0.8
    with pytest.raises(ValueError):
        assemble(s, pts, **kwargs)


def test_ceramic_controls_share_initial_shape_but_not_crack_origins():
    controls = [Motion(source(name)) for name in ("cer_snap_base", "exp_cer_single", "exp_cer_pos")]
    assert len({m.s.fracture.crack_init_count for m in controls}) == 3
    assert len({repr(solids(m, m.frame(m.onset))) for m in controls}) == 3


def test_pullout_loses_load_path():
    for s in PLAN.values():
        if not s.positive("A11"):
            continue
        m = Motion(s)
        before = m.frame(m.pullout - 1)
        assert before.slip < s.fixture.embed_length <= m.frame(m.pullout).slip
        assert before.load > 0
        for i in range(m.pullout, s.total_frames):
            f = m.frame(i)
            assert f.load == 0 and f.strain == before.strain
            assert f.high > before.high


def test_reject_inconsistent_connectivity_and_delamination():
    s = source("crack_metal_pos")
    pts, kwargs = simulated(s)
    kwargs["evidence"]["first_disconnected_frame"] = 9
    with pytest.raises(ValueError, match="connectivity"):
        assemble(s, pts, **kwargs)
    s = source("delam_cfrp_pos")
    for key, bad in (("min_layer_gap", 0), ("penetration", True), ("opening_px", 2.99)):
        pts, kwargs = simulated(s)
        kwargs["evidence"][key] = bad
        with pytest.raises(ValueError, match="layer"):
            assemble(s, pts, **kwargs)


@pytest.mark.parametrize("name", ["site_metal_root", "delam_gfrp_pos", "anom_defocus_key"])
def test_review_rejects_drift_even_when_downstream_functions_agree(name):
    import json

    from pipeline.export.eval_review import check_semantics

    s = source(name)
    m = Motion(s)
    pts, kwargs = simulated(s)
    meta, _, timeline, _ = assemble(s, pts, **kwargs)
    meta["observations"].update(kwargs["evidence"])
    timeline = json.loads(json.dumps(timeline))
    check_semantics(m, pts, meta, timeline)
    wrong = dict(meta, expected_labels={**meta["expected_labels"], "材料类别": "错误"})
    with pytest.raises(ValueError, match="metadata drift"):
        check_semantics(m, pts, wrong, timeline)
    for key, value in (("authoritative_site", "错误"), ("eval_sample_t_ends", []),
                       ("delamination_start_sec", 0.1)):
        with pytest.raises(ValueError, match="timeline drift"):
            check_semantics(m, pts, meta, {**timeline, key: value})
