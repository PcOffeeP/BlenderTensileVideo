from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def _find_blender_binary() -> str | None:
    env_bin = os.environ.get("BLENDER_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    on_path = shutil.which("blender")
    if on_path:
        return on_path
    mac_default = Path("/Applications/Blender.app/Contents/MacOS/Blender")
    if mac_default.is_file():
        return str(mac_default)
    return None


@pytest.mark.blender
def test_blender_headless_lowres_two_frame_workbench_smoke(tmp_path: Path):
    """Optional local smoke test verifying headless Blender CLI + Workbench PNG render."""
    blender = _find_blender_binary()
    if blender is None:
        pytest.skip("Blender CLI not installed in this environment")

    out_prefix = tmp_path / "smoke_"
    expr = (
        "import bpy; "
        "s = bpy.context.scene; "
        "s.render.engine = 'BLENDER_WORKBENCH'; "
        "s.render.resolution_x = 64; "
        "s.render.resolution_y = 64; "
        "s.render.resolution_percentage = 100; "
        "s.render.image_settings.file_format = 'PNG'; "
        "s.frame_start = 1; "
        "s.frame_end = 2; "
        f"s.render.filepath = {str(out_prefix)!r}; "
        "bpy.ops.render.render(animation=True)"
    )
    proc = subprocess.run(
        [blender, "--background", "--factory-startup", "--python-expr", expr],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"Blender smoke render failed:\n{proc.stderr}"
    for frame in (1, 2):
        png_path = tmp_path / f"smoke_{frame:04d}.png"
        assert png_path.is_file(), f"Missing rendered frame: {png_path}"
        data = png_path.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) > 64
