"""Orthogonal 5-block configuration schema & physics/anti-leakage validator covering A1-J8 (64 items)."""

from .definitions import (
    PARAMETER_64_MAP,
    ApparatusClampBlock,
    ComposedSampleSpec,
    DelamStage,
    FailurePostBlock,
    LoadingTimelineBlock,
    MaterialSpecimenBlock,
    MeasuredDeformation,
    StudioCameraImagingBlock,
)
from .validator import ValidationError, audit_isolation_pool_disjointness, validate_sample

__all__ = [
    "PARAMETER_64_MAP",
    "ApparatusClampBlock",
    "ComposedSampleSpec",
    "DelamStage",
    "FailurePostBlock",
    "LoadingTimelineBlock",
    "MaterialSpecimenBlock",
    "MeasuredDeformation",
    "StudioCameraImagingBlock",
    "ValidationError",
    "audit_isolation_pool_disjointness",
    "validate_sample",
]
