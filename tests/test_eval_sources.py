"""Contracts for the additional thirty review sources. No Blender or video files."""

import json
from dataclasses import asdict
from math import ceil

import pytest

from pipeline.engines.blender_eval.specimens import section, solids
from pipeline.engines.mechanics import Motion
from pipeline.engines.schedule import schedule, slow_prefix
from pipeline.export.eval_review import review_frames
from pipeline.export.pilot import frame_plan
from pipeline.schema.samplers import build_eval_plan, eval_pairs

SOURCES = build_eval_plan()


@pytest.mark.parametrize("s", SOURCES, ids=[s.source_id for s in SOURCES])
def test_review_cut_and_protected_frames(s):
    cuts = [p.end_frame for p in eval_pairs() if s.source_id in (p.positive, p.negative)]
    slots = review_frames(s, cuts)
    assert slots == sorted(set(slots)) and len(slots) == 16
    assert slots[-1] == max(cuts, default=s.total_frames - 1)
    if s.archetype in ("A11", "A12", "A14"):
        return
    m = Motion(s)
    stop = None if m.post is None or s.positive("A10") else m.post + ceil(m.fps * s.post.motion_damping)
    plan = schedule(m, 400, settled_from=stop)
    indices = sorted({i for i in plan.indices if i == 0 or i > m.start} | ({m.start} if slow_prefix(m) else set()))
    capture = dict(id=s.source_id, render_indices=indices, static_start=stop, projected_scale=400,
                   configuration=json.loads(json.dumps(asdict(s))))
    decoded = list(frame_plan(s, capture))
    assert len(decoded) == s.total_frames
    for i in range(plan.dynamic_start, 1 + indices[-1]):
        assert decoded[i][0] == i and decoded[i][2] == 0
    if stop is not None:
        assert all(m.frame(i).release == m.frame(stop).release for i in range(stop, s.total_frames))
    capture["render_indices"].remove(plan.dynamic_start + 1)
    with pytest.raises(ValueError):
        list(frame_plan(s, capture))


@pytest.mark.parametrize("s", [s for s in SOURCES if s.material.structure == "层合"])
def test_open_and_closed_plies_have_positive_width(s):
    motion = Motion(s)
    n = len(section(s))
    for i in (0, motion.onset, motion.post, s.total_frames - 1):
        frame = motion.frame(i)
        pieces = solids(motion, frame)
        for start in range(0, len(pieces), 6):
            plies = pieces[start:start + 6]
            for ring in range(0, len(plies[0].vertices), n):
                intervals = [(p.vertices[ring][0], p.vertices[ring + n // 2 - 1][0]) for p in plies]
                assert all(right > left for left, right in intervals)
                assert all(b <= c + 1e-8 for (_, b), (c, _) in zip(intervals, intervals[1:]))


@pytest.mark.parametrize("s", [s for s in SOURCES if s.archetype == "A07"])
def test_delamination_precedes_matched_crack_and_reloads(s):
    from pipeline.engines.schedule import observation_frames

    m = Motion(s)
    assert m.onset < m.crack_onset == m.post - s.fracture.progression_frames
    assert {m.onset - 1, m.onset, m.crack_onset, m.post} <= set(observation_frames(m))
    before, first, last = (m.frame(i) for i in (m.onset - 1, m.onset, m.post - 1))
    assert not before.delamination and first.delamination and not first.crack
    assert 0.1 <= before.load - first.load <= 0.25
    assert first.load < last.load and last.crack and not last.separated
    assert m.frame(m.post).load == 0


@pytest.mark.parametrize("s", [s for s in SOURCES if s.geometry.profile == "圆棒"])
def test_delayed_stop_is_unloaded_and_moves_the_upper_half_with_the_grip(s):
    from dataclasses import replace

    m = Motion(s)
    base = Motion(replace(s, post=replace(s.post, machine_stop_rule="断后即停")))
    assert m.frame(m.post - 1) == base.frame(m.post - 1)
    assert m.frame(m.post) == base.frame(m.post)
    final = m.frame(s.total_frames - 1)
    path = [m.frame(i).high for i in range(m.post, m.post + ceil(m.fps * s.post.motion_damping) + 1)]
    assert all(b > a for a, b in zip(path, path[1:]))
    assert path[-1] - path[0] == pytest.approx(0.029 * s.geometry.free_length)
    assert final.load == 0 and final.high > m.frame(m.post).high
    assert final.high == m.frame(m.post + ceil(m.fps * s.post.motion_damping)).high
    for i in (m.post + 1, m.post + 8, s.total_frames - 1):
        for side in (-1, 1):
            z = side * (m.half + 0.01)
            frame = m.frame(i)
            shift = frame.high if side > 0 else frame.low
            assert m.point(z, frame, side)[0] == pytest.approx(z + shift)
        assert frame.load == base.frame(i).load


def test_reject_insufficient_rod_gap():
    from pipeline.export.pilot import check_projected_gap

    for value in (None, 0, -0.5, 1.99, float("inf"), float("nan")):
        with pytest.raises(ValueError, match="projected gap"):
            check_projected_gap({"terminal_gap_px": value})
    assert check_projected_gap({"terminal_gap_px": 2.0}) == 2.0


def test_post_break_laminate_splay_broom_and_explosive_jagged_ends():
    by_id = {s.source_id: s for s in SOURCES}

    # 1. A07 delamination: post-break halves separate cleanly with staggered ply tips & wider splay
    for sid in ("veval_v1_delam_cfrp_pos", "veval_v1_delam_gfrp_pos"):
        s = by_id[sid]
        m = Motion(s)
        f_end = m.frame(s.total_frames - 1)
        pieces = solids(m, f_end)
        low_tips = [max(v[2] for v in p.vertices) for p in pieces[:6]]
        up_tips = [min(v[2] for v in p.vertices) for p in pieces[6:]]
        assert min(up_tips) - max(low_tips) >= 0.04
        assert max(low_tips) - min(low_tips) >= 0.02
        # Outer plies flare wider than original coupon width
        xs = [v[0] for p in pieces for v in p.vertices]
        assert max(xs) - min(xs) > s.geometry.width_or_diameter * 1.8

    # 2. A10 cfrp_broom: 6 plies separate into distinct staggered tufts with zero free shards
    broom = by_id["veval_v1_exp_cfrp_broom"]
    m_b = Motion(broom)
    pieces_b = solids(m_b, m_b.frame(broom.total_frames - 1))
    low_b = pieces_b[:6]
    up_b = pieces_b[6:]
    assert min(min(v[2] for v in p.vertices) for p in up_b) - max(max(v[2] for v in p.vertices) for p in low_b) >= 0.025
    n = len(section(broom))
    end_xs = [(min(v[0] for v in p.vertices[-n:]), max(v[0] for v in p.vertices[-n:])) for p in low_b]
    assert all(b_lo > a_hi + 0.005 for (_, a_hi), (b_lo, _) in zip(end_xs, end_xs[1:]))

    # 3. A10 explosive stubs: fracture ends are jagged/staggered rather than knife-flat planes
    for sid in ("veval_v1_exp_cfrp_pos", "veval_v1_exp_cer_pos", "veval_v1_lowres_exp_pos"):
        s = by_id[sid]
        m_e = Motion(s)
        pieces_e = solids(m_e, m_e.frame(s.total_frames - 1))
        n_e = len(section(s))
        low_end_zs = [v[2] for p in pieces_e[: len(pieces_e) // 2] for v in p.vertices[-n_e:]]
        assert max(low_end_zs) - min(low_end_zs) >= 0.004


@pytest.mark.parametrize(
    "sid",
    [
        "veval_v1_delam_cfrp_pos",
        "veval_v1_delam_gfrp_pos",
        "veval_v1_exp_cfrp_broom",
        "veval_v1_exp_cfrp_pos",
    ],
)
def test_laminate_markings_follow_plies_without_air_bridges(sid):
    from pipeline.engines.blender_eval.specimens import markings

    s = next(x for x in SOURCES if x.source_id == sid)
    m = Motion(s)
    n = len(section(s))
    for idx in (0, m.post, s.total_frames - 1):
        f = m.frame(idx)
        pieces = {p.name: p for p in solids(m, f)}
        marks = markings(m, f)
        assert len(marks) == 12  # 2 gauge lines x 6 independent plies
        for mark in marks:
            _, line_idx, ply_idx = mark.name.split(".")
            z_mid = sum(v[2] for v in mark.vertices) / len(mark.vertices)
            side = (1 if s.geometry.gauge_span[int(line_idx)] > s.fracture.site_coord else -1) if f.separated else 0
            ply = pieces[f"coupon.{side}.{ply_idx}"]
            # Interpolate ply X span at the exact mark Z plane
            rings = [ply.vertices[k : k + n] for k in range(0, len(ply.vertices), n)]
            ring_zs = [sum(v[2] for v in r) / n for r in rings]
            # Find bracketing rings around z_mid
            j = min(range(len(ring_zs) - 1), key=lambda k: abs(0.5 * (ring_zs[k] + ring_zs[k + 1]) - z_mid))
            z0, z1 = ring_zs[j], ring_zs[j + 1]
            t = 0.0 if abs(z1 - z0) < 1e-9 else max(0.0, min(1.0, (z_mid - z0) / (z1 - z0)))
            ply_x0 = (1 - t) * min(v[0] for v in rings[j]) + t * min(v[0] for v in rings[j + 1])
            ply_x1 = (1 - t) * max(v[0] for v in rings[j]) + t * max(v[0] for v in rings[j + 1])
            mark_x0 = min(v[0] for v in mark.vertices)
            mark_x1 = max(v[0] for v in mark.vertices)
            assert ply_x0 - 2e-4 <= mark_x0 < mark_x1 <= ply_x1 + 2e-4
