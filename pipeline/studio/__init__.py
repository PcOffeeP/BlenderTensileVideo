"""Layer 4A: Mutually exclusive Train/Val studio, machine, grip, lighting, and natural PBR builders."""

from pipeline.spec.validator import randomize_studio_for_sample

from .builder import MM_TO_BU, StudioRig, add_box, add_cyl, build_isolated_studio, clear_blender_scene

__all__ = [
    "MM_TO_BU",
    "StudioRig",
    "add_box",
    "add_cyl",
    "build_isolated_studio",
    "clear_blender_scene",
    "randomize_studio_for_sample",
]
