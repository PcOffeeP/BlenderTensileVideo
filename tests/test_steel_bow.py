"""Counterexamples for cambered steel, independent of the external solver and Blender."""

from types import SimpleNamespace

import numpy as np
import pytest

from scripts.steel_bow import RUNS, build, audit_motion, studio_spec, solve, oc
from scripts.steel_single_end import run


@pytest.mark.parametrize("name", ["a3", "b3"])
def test_spring_deck(name):
    args = RUNS[name]
    st, en = build(name, *args)
    coords = np.array(
        [row.split() for row in st.split("/NODE\n")[1].split("/BRICK/1")[0].splitlines()], float
    )
    part = coords[: 15 * (25 + args[7]), 1:].reshape(-1, 15, 3)
    assert np.all(part[0, :, 2] == -55.0)
    assert part[12, 7, 1] == args[1]
    assert part[24, 7, 1] == 0.0
    assert part[-1, 7, 2] - 55 == pytest.approx(6.0 if name == "a3" else 0.96)
    assert "/INTER/TYPE7/" in st and "Bar_Bottom_Fixed" in st
    assert "/DT/AMS" not in en
    production = studio_spec(name).production
    tl = production.timeline
    assert 0 < tl.load_start_s < tl.first_event_s == 2 < tl.duration_s == 4
    mesh = production.solver.fea_mesh_resolution
    assert mesh == (4, 2, 24, len(part) - 25)
    assert np.prod(np.add(mesh[:2], 1)) == part.shape[1]
    pin = st.split("Pinch\n")[1].split("/FUNCT/2")[0].splitlines()
    assert (float(pin[-1].split()[-1]) > 0) == (name == "a3")


def test_failed_preflight_leaves_both_output_paths_free(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        return SimpleNamespace(ready=False, detail="offline")

    monkeypatch.setattr(oc, "check_opencourant_runtime", offline)
    with pytest.raises(RuntimeError, match="offline"):
        run(tmp_path, "cs")
    with pytest.raises(RuntimeError, match="offline"):
        solve(tmp_path / "b3")
    assert not list(tmp_path.iterdir())


def demo(regrip):
    i = np.arange(120)
    f = np.where((i > 15) & (i <= 60), 0.1, 0.0)
    jaw = np.minimum(i, 60) * 0.02
    mid = np.maximum(2.0, 6 - i / 15.0)
    mid[i > 60] = 6.0
    z = np.minimum(i, 60) * 0.015
    z[i > 60] = 0.0
    if regrip:
        f[i > 76] = 0.2
        jaw += np.maximum(0, i - 70) * 0.02
        mid -= np.maximum(0, i - 70) * 0.07
        z += np.maximum(0, i - 70) * 0.017
    tip = np.zeros((120, 15, 3))
    tip[:, :, 2] = z[:, None]
    sections = np.zeros((120, 25, 3, 3))
    sections[:, 12, 1, 1] = mid
    return dict(sections=sections, gap=jaw - (6 if regrip else 1) - z, force=f, jaw=jaw, tip=tip)


def test_load_alone_is_not_visible_regrip():
    state = demo(True)
    audit_motion(state, True)
    with pytest.raises(ValueError, match="reloading"):
        audit_motion(dict(state, force=np.where(np.arange(120) > 80, 0.0, state["force"])), True)
    state["sections"][69:, 12, 1, 1] = 6.0
    with pytest.raises(ValueError, match="reloading"):
        audit_motion(state, True)


def test_exit_needs_specimen_recoil_and_persistent_gap():
    state = demo(False)
    audit_motion(state, False)
    with pytest.raises(ValueError, match="specimen-driven"):
        audit_motion(dict(state, tip=np.zeros_like(state["tip"])), False)
    state["gap"][-1] = -0.01
    with pytest.raises(ValueError, match="sustained exit"):
        audit_motion(state, False)
