"""Geometry counterexamples for the standalone dual-release steel preview."""
import numpy as np
import pytest

from scripts.steel_drop_preview import FRAMES, STOP_MM, UNLOCK, audit


def test_guided_drop_moves_whole_strip_without_moving_jaws():
    # Synthetic poses for the geometry guard. These are not generated motion.
    z = np.zeros(FRAMES)
    drop = z.copy()
    drop[UNLOCK + 1:] = STOP_MM
    state = {"gap_mm": drop - 16, "drop_mm": drop, "jaw_mm": z}
    measured = np.column_stack((71-drop, -71-drop, -25-drop, 25-drop, z+55, z-55,
                                z+0.03, STOP_MM-drop, z+1.8))
    audit(measured, state)
    for column in (2, 3):
        stuck = measured.copy()
        stuck[:, column] = stuck[0, column]
        with pytest.raises(ValueError, match="both marks"):
            audit(stuck, state)
    # The same apparent upper gap can be made by lifting the jaw instead.
    raised = measured.copy()
    raised[:, 0] += drop
    raised[:, 4] += drop
    with pytest.raises(ValueError, match="Grip positions"):
        audit(raised, state)
    for column in (6, 7, 8):
        interference = measured.copy()
        interference[UNLOCK + 2, column] = -0.02
        with pytest.raises(ValueError, match="clearance"):
            audit(interference, state)
