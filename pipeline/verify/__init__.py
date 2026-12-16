"""Layer 4C: Physics conservation audit, ffprobe timestamp verification, and live-curve sync composer."""

from .audit import (
    build_downstream_timeline_entry,
    probe_mp4_stream,
    verify_rendered_sample,
    verify_trajectory_physics,
)
from .sync_composer import compose_sync_verification_video

__all__ = [
    "build_downstream_timeline_entry",
    "compose_sync_verification_video",
    "probe_mp4_stream",
    "verify_rendered_sample",
    "verify_trajectory_physics",
]
