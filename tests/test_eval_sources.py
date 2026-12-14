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
