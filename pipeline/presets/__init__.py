"""
Atomic 5-block JSON preset registry & composable sample builder ('数据包 + 模块包合一').
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from pipeline.blocks.definitions import ComposedSampleSpec, PoolKind, TrackKind
from pipeline.blocks.validator import validate_sample

PRESETS_ROOT = Path(__file__).resolve().parent
BLOCK_CATEGORIES = (
    "material_specimen",
    "apparatus_clamp",
    "loading_timeline",
    "failure_post",
    "studio_camera_imaging",
)


def list_presets() -> dict[str, list[str]]:
    """List all available atomic block presets and pre-assembled compositions."""
    out: dict[str, list[str]] = {}
    for cat in (*BLOCK_CATEGORIES, "compositions"):
        folder = PRESETS_ROOT / cat
        out[cat] = sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []
    return out


def load_block_preset(category: str, preset_id: str) -> dict[str, Any]:
    """Load an atomic block JSON dictionary by category and preset_id."""
    if category not in BLOCK_CATEGORIES:
        raise KeyError(f"Unknown block category {category!r}; expected one of {BLOCK_CATEGORIES}")
    path = PRESETS_ROOT / category / f"{preset_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Preset not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("preset_id", preset_id)
    return data


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def compose_sample(
    *,
    sample_id: str,
    title_zh: str,
    track: TrackKind,
    archetype: str,
    seed: int,
    material_specimen: str | dict[str, Any],
    apparatus_clamp: str | dict[str, Any],
    loading_timeline: str | dict[str, Any],
    failure_post: str | dict[str, Any],
    studio_camera_imaging: str | dict[str, Any],
    variant: str = "pos",
    pair_group_id: str | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
    validate: bool = True,
) -> ComposedSampleSpec:
    """
    Assemble a ComposedSampleSpec from 5 orthogonal preset IDs (or inline dicts) + optional overrides,
    and run full cross-block physics & Train/Val isolation validation.
    """
    pool: PoolKind = "val" if track == "1B" else "train"
    raw_blocks = {
        "material_specimen": material_specimen,
        "apparatus_clamp": apparatus_clamp,
        "loading_timeline": loading_timeline,
        "failure_post": failure_post,
        "studio_camera_imaging": studio_camera_imaging,
    }
    assembled: dict[str, Any] = {
        "sample_id": sample_id,
        "title_zh": title_zh,
        "track": track,
        "pool": pool,
        "archetype": archetype,
        "variant": variant,
        "seed": seed,
        "pair_group_id": pair_group_id,
    }
    for cat, val in raw_blocks.items():
        blk = load_block_preset(cat, val) if isinstance(val, str) else copy.deepcopy(val)
        if overrides and cat in overrides:
            blk = _deep_merge(blk, overrides[cat])
        assembled[cat] = blk

    spec = ComposedSampleSpec.from_dict(assembled)
    if validate:
        validate_sample(spec)
    return spec


def load_composition(composition_id: str, *, overrides: dict[str, Any] | None = None) -> ComposedSampleSpec:
    """Load a declarative 5-block composition JSON from pipeline/presets/compositions/<id>.json."""
    path = PRESETS_ROOT / "compositions" / f"{composition_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Composition not found: {path}")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    block_overrides = _deep_merge(cfg.get("overrides") or {}, overrides or {})
    return compose_sample(
        sample_id=cfg["sample_id"],
        title_zh=cfg["title_zh"],
        track=cfg["track"],
        archetype=cfg["archetype"],
        variant=cfg.get("variant", "pos"),
        seed=int(cfg["seed"]),
        pair_group_id=cfg.get("pair_group_id"),
        material_specimen=cfg["blocks"]["material_specimen"],
        apparatus_clamp=cfg["blocks"]["apparatus_clamp"],
        loading_timeline=cfg["blocks"]["loading_timeline"],
        failure_post=cfg["blocks"]["failure_post"],
        studio_camera_imaging=cfg["blocks"]["studio_camera_imaging"],
        overrides=block_overrides,
        validate=True,
    )
