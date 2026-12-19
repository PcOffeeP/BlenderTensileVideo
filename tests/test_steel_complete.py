"""Guards on the extended films. No Blender, solver, video codec or fonts required."""

import numpy as np
import pytest

from scripts import steel_complete as take
from scripts import steel_complete_review as review


def flat_run(key):
    unit = np.zeros((25, 15, 3))
    flex = np.array([110 / 10300, 1 / 24, 1 / 120])
    unit[:, :, 2] = np.linspace(0, flex[0], 25)[:, None]
    return take.axial(key.lower(), unit, flex)


@pytest.mark.parametrize("key", ["A", "B"])
def test_full_duration_and_relative_motion(key):
    h, event = flat_run(key)
    s = take.validate(key, h)
    i = take.EVENT
    assert len(s) == 12 * take.FPS and i == 8 * take.FPS
    assert np.ptp(s[: take.START + 1]) == np.ptp(s[take.STOP :]) == 0
    assert event["slipped_frame"] == i and event["loaded_frame"] == i - 1
    assert np.argmax(np.diff(s)) == i - 1
    assert np.allclose(s, h["jaw"] - h["bar"])
    assert np.diff(h["drive"])[i - 1] < 1.0e-6
    assert h["bar"][i - 1] - h["bar"][i] > 0.05
    if key == "A":
        assert s[i - 1] == 0 and 0.46 < s[i] < 0.47 and np.ptp(s[i:]) < 1.0e-9
        assert h["force"][-1] == pytest.approx(9.2)
        assert np.all(h["gap"] < 0)
    else:
        assert s[i - 1] == pytest.approx(1.76)
        assert np.all(h["gap"][i:] > 0) and np.allclose(h["force"][i:], 0)
        assert event["frozen_lip_gap_mm"] < 0


def test_rejects_jaw_jump_unfixed_base_and_bending():
    h, _ = flat_run("A")
    h["edges"][10, 0, 0, 0] = 0.1
    with pytest.raises(ValueError, match="lower"):
        take.validate("A", h)
    h["edges"][10, 0, 0, 0] = 0
    h["edges"][:, 12, :, 0] = 0.2
    with pytest.raises(ValueError, match="lateral"):
        take.validate("A", h)
    h["edges"][:, 12, :, 0] = 0
    for name in ("jaw", "gap"):
        h[name][take.EVENT :] += 0.5
    with pytest.raises(ValueError, match="Excessive"):
        take.validate("A", h)


def test_lateral_preserves_all_original_release_samples():
    old = np.interp(np.arange(120), [6, 107], [480, 2591]).round().astype(int)
    step = take.spring_steps(old)
    assert np.array_equal(step[236:252], old[73:89])
    assert np.all(step[: take.START + 1] == old[0]) and np.all(step[take.STOP :] == old[-1])
    delta = np.diff(step[take.START : take.STOP + 1])
    assert delta.min() > 0 and abs(np.diff(delta)).max() <= 4
    old[81] = old[80] - 1
    with pytest.raises(ValueError, match="reversed"):
        take.spring_steps(old)


@pytest.mark.parametrize("key", list(take.NAMES))
def test_visible_relative_motion_and_recoil(key):
    i = take.EVENT
    track = np.zeros((take.COUNT, 5))
    if key == "C":
        track[:i, 4] = 160
        track[i + 5, 4] = -10
        assert review.image_report(key, track)["stripe_lateral_range_px"] == 170
        track[i + 5, 4] = 0
        with pytest.raises(ValueError, match="lateral"):
            review.image_report(key, track)
        return
    if key == "B":
        track[:, 3] = np.interp(np.arange(take.COUNT), [take.START, i - 1], [190, 0])
    track[i:, 2] = 8
    track[i:, 3] = -48 if key == "A" else -28
    if key == "A":
        track[take.STOP :, 2:4] -= 7
    else:
        track[take.STOP :, 3] -= 100
    assert review.image_report(key, track)["ink_step_down_px"] == 8
    # Moving only the grip by the same relative amount must not pass.
    track[i:, 2:4] -= 8
    with pytest.raises(ValueError, match="recoil"):
        review.image_report(key, track)
    track[i:, 2:4] += 8
    track[take.STOP :, 3] += 20
    with pytest.raises(ValueError, match="regrip|clearance"):
        review.image_report(key, track)


def test_source_binding(tmp_path):
    import json

    sample = tmp_path / "motion"
    sample.write_text("confirmed")
    report = tmp_path / "source.json"
    report.write_text(json.dumps({"sha256": {"motion": take.sha256_file(sample)}}))
    assert "sha256" in take.source(report)
    sample.write_text("different")
    with pytest.raises(ValueError, match="Source mismatch"):
        take.source(report)


def test_locked_is_not_an_event_and_stop_is_a_hold():
    h, _ = flat_run("A")
    h["force"][-1] += 0.15
    with pytest.raises(ValueError, match="hold"):
        take.validate("A", h)
    h, _ = flat_run("B")
    h["jaw"][:] = h["bar"]
    h["gap"][:] = -2.0
    h["slip"][:] = 0.0
    with pytest.raises(ValueError):
        take.validate("B", h)


def test_release_labels_follow_physical_sequence():
    assert review.phase("A", 20, 240) == "初始夹持"
    assert review.phase("A", 239, 240) == "稳定加载"
    assert review.phase("A", 240, 240) == "瞬间打滑"
    assert review.phase("A", 300, 240) == "重新受力"
    assert review.phase("B", 60, 58) == "逐渐滑移"
    assert review.phase("B", 240, 58) == "完全脱出"
    assert review.phase("C", 239, 30) == "侧向回弹"
    assert review.phase("C", 359, 30) == "停机观察"
