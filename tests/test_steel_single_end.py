"""Negative controls for isolated metal slip previews."""

from dataclasses import replace

import numpy as np
import pytest

from scripts.steel_single_end import CASES, composition, deck, events
from pipeline.solvers.opencourant import _build_slip_deck


def test_shallow_insertion_keeps_full_die():
    c = CASES["bp"]
    spec = composition(c)
    assert _build_slip_deck(spec, "control") == _build_slip_deck(spec, "control", upper_depth_mm=16)
    with pytest.raises(ValueError):
        _build_slip_deck(spec, "bad", upper_depth_mm=17)
    st, _ = deck(c, "shallow")
    nodes = np.array(
        [line.split() for line in st.split("/NODE\n")[1].split("/BRICK/1")[0].splitlines()], float
    )
    tip = 15 * (25 + c.depth)
    assert nodes[:tip, 3].max() == 57
    assert nodes[tip:, 3].min() == 55 and nodes[tip:, 3].max() == 73
    assert "Seat_X" not in st and "Seat_X" in deck(CASES["cs"], "strip")[0]


def test_exit_requires_specimen_motion_and_no_remaining_traction():
    jaw = np.minimum(np.arange(100) * 0.04, 3.0)
    face = np.zeros((100, 15, 2))
    force = np.where(jaw <= 2.0, 0.12, 0.0)
    c = CASES["bp"]
    with pytest.raises(ValueError, match="jaw motion alone"):
        events(c, jaw, face, jaw - 2, force)
    face[51:, :, 1] = -0.05
    gap = jaw - 2 - face[:, :, 1].max(axis=1)
    assert events(c, jaw, face, gap, force)["exit_frame"] == 51
    with pytest.raises(ValueError, match="traction"):
        events(c, jaw, face, gap, force + 0.01)
    with pytest.raises(ValueError, match="lateral"):
        events(replace(c, offset=1.65), jaw, face, gap, force)
    gap[56] = -0.01
    with pytest.raises(ValueError, match="sustained"):
        events(c, jaw, face, gap, force)


def test_partial_slip_requires_reload_and_continued_insertion():
    jaw = np.arange(100) * 0.025
    force = np.where((jaw > 0.6) & (jaw < 1.95), 0.0, 0.4)
    face = np.zeros((100, 15, 2))
    c = CASES["az"]
    assert events(c, jaw, face, jaw - 16, force)["reload_frame"] == 78
    with pytest.raises(ValueError):
        events(c, jaw, face, jaw - 2, force)
    force[78:] = 0
    with pytest.raises(ValueError):
        events(c, jaw, face, jaw - 16, force)
