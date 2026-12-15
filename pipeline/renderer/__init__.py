"""Headless Blender 5.2.1 runner, live-curve sync video composer, and physical/media verifier."""

from .sync_composer import compose_sync_verification_video
from .verify import build_downstream_timeline_entry, verify_rendered_sample, verify_trajectory_physics

__all__ = [
    "build_downstream_timeline_entry",
    "compose_sync_verification_video",
    "verify_rendered_sample",
    "verify_trajectory_physics",
]
