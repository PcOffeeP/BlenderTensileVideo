"""Layer 4B: Pure data-driven headless Blender 5.2.1 renderer (zero imports from pipeline.solvers)."""

from .mesh_ops import compute_post_fracture_gauge_z_mm, resolve_preserved_mp4_binding

__all__ = [
    "compute_post_fracture_gauge_z_mm",
    "resolve_preserved_mp4_binding",
]
