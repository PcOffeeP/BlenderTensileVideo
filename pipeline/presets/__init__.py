"""
Declarative JSON preset registry & decoupled Experiment + Production sample composer.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from pipeline.spec.definitions import PoolKind, SampleSpec, TrackKind
from pipeline.spec.validator import randomize_studio_for_sample, validate_sample

PRESETS_ROOT = Path(__file__).resolve().parent
EXPERIMENT_CATEGORIES = ("material_specimen", "apparatus_clamp", "failure_rule")
PRODUCTION_CATEGORIES = ("timeline", "studio", "solver")
ALL_CATEGORIES = (*EXPERIMENT_CATEGORIES, *PRODUCTION_CATEGORIES)


def list_presets() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for cat in (*ALL_CATEGORIES, "compositions"):
        folder = PRESETS_ROOT / cat
        out[cat] = sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []
    return out


def load_preset(category: str, preset_id: str) -> dict[str, Any]:
    if category not in ALL_CATEGORIES:
        raise KeyError(f"Unknown preset category {category!r}; expected one of {ALL_CATEGORIES}")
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
    failure_rule: str | dict[str, Any],
    timeline: str | dict[str, Any],
    studio: str | dict[str, Any],
    solver: str | dict[str, Any],
    variant: str = "pos",
    pair_group_id: str | None = None,
    overrides: dict[str, Any] | None = None,
    randomize_studio: bool = False,
    validate: bool = True,
) -> SampleSpec:
    """Assemble a decoupled SampleSpec from Experiment + Production presets and optional overrides."""
    pool: PoolKind = "val" if track == "1B" else "train"
    raw_exp = {
        "material_specimen": material_specimen,
        "apparatus_clamp": apparatus_clamp,
        "failure_rule": failure_rule,
    }
    raw_prod = {
        "timeline": timeline,
        "studio": studio,
        "solver": solver,
    }
    ov = overrides or {}
    exp_ov = ov.get("experiment") or {}
    prod_ov = ov.get("production") or {}

    exp_dict: dict[str, Any] = {}
    for cat, val in raw_exp.items():
        blk = load_preset(cat, val) if isinstance(val, str) else copy.deepcopy(val)
        if cat in exp_ov:
            blk = _deep_merge(blk, exp_ov[cat])
        if cat in ov and isinstance(ov[cat], dict):
            blk = _deep_merge(blk, ov[cat])
        exp_dict[cat] = blk

    prod_dict: dict[str, Any] = {}
    for cat, val in raw_prod.items():
        blk = load_preset(cat, val) if isinstance(val, str) else copy.deepcopy(val)
        if cat in prod_ov:
            blk = _deep_merge(blk, prod_ov[cat])
        if cat in ov and isinstance(ov[cat], dict):
            blk = _deep_merge(blk, ov[cat])
        prod_dict[cat] = blk

    assembled: dict[str, Any] = {
        "sample_id": sample_id,
        "title_zh": title_zh,
        "track": track,
        "pool": pool,
        "archetype": archetype,
        "variant": variant,
        "seed": seed,
        "pair_group_id": pair_group_id,
        "experiment": exp_dict,
        "production": prod_dict,
    }
    spec = SampleSpec.from_dict(assembled)
    if randomize_studio:
        spec = replace(
            spec,
            production=replace(
                spec.production,
                studio=randomize_studio_for_sample(spec.production.studio, seed=seed, pool=pool),
            ),
        )
    if validate:
        validate_sample(spec)
    return spec


def load_composition(composition_id: str, *, overrides: dict[str, Any] | None = None) -> SampleSpec:
    path = PRESETS_ROOT / "compositions" / f"{composition_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Composition not found: {path}")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    merged_overrides = _deep_merge(cfg.get("overrides") or {}, overrides or {})
    exp_cfg = cfg["experiment"]
    prod_cfg = cfg["production"]
    return compose_sample(
        sample_id=cfg["sample_id"],
        title_zh=cfg["title_zh"],
        track=cfg["track"],
        archetype=cfg["archetype"],
        variant=cfg.get("variant", "pos"),
        seed=int(cfg["seed"]),
        pair_group_id=cfg.get("pair_group_id"),
        material_specimen=exp_cfg["material_specimen"],
        apparatus_clamp=exp_cfg["apparatus_clamp"],
        failure_rule=exp_cfg["failure_rule"],
        timeline=prod_cfg["timeline"],
        studio=prod_cfg["studio"],
        solver=prod_cfg["solver"],
        overrides=merged_overrides,
        randomize_studio=bool(cfg.get("randomize_studio", False)),
        validate=True,
    )
