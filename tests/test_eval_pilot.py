"""Frame reuse and slow-span interpolation must never leak across release."""

import pytest

from pipeline.engines.mechanics import Motion
from pipeline.engines.schedule import schedule
from pipeline.export.pilot import frame_plan
from pipeline.schema.samplers import build_eval_plan


def capture(s):
    m = Motion(s)
    stop = m.post + 130 if m.post is not None else None
    ids = schedule(m, 400, settled_from=stop).indices
    keys = [i for i in ids if i == 0 or i > m.start]
    if s.timeline.duration_s >= 60:
        keys.insert(1, m.start)
    pose = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, -0.88], [0, 0, 0, 1]]
    poses = {str(i): pose for i in range(stop, s.total_frames)} if stop else {}
    return dict(id=s.source_id, render_indices=keys, static_start=stop, poses=poses)


@pytest.mark.parametrize("s", [s for s in build_eval_plan() if s.archetype in ("A11", "A12", "A14")])
def test_render_clock(s):
    m = Motion(s)
    info = capture(s)
    plan = list(frame_plan(s, info))
    assert len(plan) == s.total_frames
    assert all(factor == 0 for _, _, factor in plan[:m.start + 1])
    for i, (a, b, factor) in enumerate(plan):
        if factor:
            assert s.timeline.duration_s >= 60 and 0 < factor < 1 and b - a <= 10
            assert a + factor * (b - a) == pytest.approx(i)
        if i >= (m.onset or m.stop) - 3 * m.fps:
            assert a == min(i, info["static_start"] or i) and factor == 0


@pytest.mark.parametrize("fault", ["post", "wrong_id", "order", "tail"])
def test_refuse_corrupt_frame_lists(fault):
    s = next(x for x in build_eval_plan() if x.source_id.endswith("degrip_metal_pos"))
    info = capture(s)
    if fault == "post":
        info["render_indices"].remove(Motion(s).post)
    elif fault == "wrong_id":
        info["id"] = "other"
    elif fault == "order":
        info["render_indices"].append(0)
    else:
        info["render_indices"].pop()
    with pytest.raises(ValueError):
        list(frame_plan(s, info))


@pytest.mark.parametrize("suffix", ["degrip_metal_pos", "anom_defocus_key", "anom_occl_nonkey"])
def test_cannot_freeze_immediately_after_break(suffix):
    s = next(x for x in build_eval_plan() if x.source_id.endswith(suffix))
    info = capture(s)
    stop = Motion(s).post + 1
    info["static_start"] = stop
    info["render_indices"] = [i for i in info["render_indices"] if i <= stop]
    with pytest.raises(ValueError, match="release|anomaly"):
        list(frame_plan(s, info))


def test_cannot_skip_a_moving_or_unmeasured_remnant():
    s = next(x for x in build_eval_plan() if x.source_id.endswith("degrip_metal_pos"))
    info = capture(s)
    i = str(info["static_start"] + 1)
    info["poses"][i] = [[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, -0.88], [0, 0, 0, 1]]
    with pytest.raises(ValueError, match="moving tail"):
        list(frame_plan(s, info))
    del info["poses"][i]
    with pytest.raises(ValueError, match="moving tail"):
        list(frame_plan(s, info))


def test_metal_imaging_controls_share_gray_without_recoloring_other_pilots():
    plan = build_eval_plan()
    imaging = [s for s in plan if s.archetype == "A14"]
    assert len(imaging) == 4
    assert {s.appearance.specimen_hex for s in imaging} == {"#909091"}
    pilots = ("degrip_metal_pos", "slip_metal_pos", "lowres_slip_neg", "lowres_slip_pos")
    for suffix in pilots:
        source = next(s for s in plan if s.source_id == "veval_v1_" + suffix)
        assert source.appearance.specimen_hex == "#84A4FF"
