"""Frame/grip compliance and release checks without external tools."""

import numpy as np
import pytest

from scripts.steel_flat import AT, DEPTH, DRAG, GRIP_K, LAST, audit, deck, history, studio

FLEX = np.array([110 / 10300, 1 / GRIP_K, 1 / 120])


def test_serial_springs_and_flat_steel():
    text = deck(GRIP_K)
    assert text.count("TYPE=SPRINGA") == 2
    assert "193,368,376" in text and "194,376,377" in text
    assert "BASE,1,3" in text
    assert "24000." in text and "120000." in text
    points = np.array(
        [row.split(",") for row in text.split("*NODE\n")[1].split("*ELEMENT")[0].splitlines()], float
    )
    sections = points[:375, 1:].reshape(25, 15, 3)
    assert np.allclose(sections[:, :, :2], sections[0, :, :2])
    assert np.allclose(sections[:, :, 2], np.linspace(0, 110, 25)[:, None])


@pytest.mark.parametrize("key", list(DEPTH))
def test_release_requires_compliance(key):
    h = history(key, FLEX)
    report = audit(key, h, FLEX)
    assert report["slip_step_mm"] == pytest.approx(report["tip_recoil_mm"] + report["lip_step_mm"])
    assert report["other_dissipation_J"] >= 0
    assert studio(key).production.timeline.first_event_s == AT / 30
    locked = history(key, FLEX, locked=True)
    assert np.allclose(locked["jaw"], locked["bar"])
    with pytest.raises(ValueError):
        audit(key, locked, FLEX)
    with pytest.raises(ValueError, match="budget"):
        audit(key, dict(h, grip=h["grip"] * 0), FLEX)


def test_regrip_with_renewed_tension():
    h = history("a", FLEX)
    assert np.ptp(h["slip"][AT + 1 :]) == 0
    assert h["force"][-1] > h["force"][AT + 1] > 0
    assert h["gap"].max() < 0
    with pytest.raises(ValueError, match="regrip"):
        audit("a", {n: x[np.minimum(np.arange(len(x)), AT + 1)] for n, x in h.items()}, FLEX)


def test_last_bite_stability_changes_with_grip():
    hard = FLEX.copy()
    hard[1] /= 4
    h = history("b", FLEX)
    slow = history("b", hard)
    assert hard.sum() * DRAG < LAST < FLEX.sum() * DRAG
    assert h["gap"][AT] < 0 < min(h["gap"][AT + 1 :])
    assert np.allclose(h["force"][AT + 1 :], 0)
    assert slow["gap"][AT + 1] < 0 < slow["gap"][-1]
    assert np.diff(slow["slip"]).max() < np.diff(h["slip"]).max() / 3
