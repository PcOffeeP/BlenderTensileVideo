"""Read-only Phase 2 preparation. No render, encode or dataset writer is exposed."""

import argparse
import itertools
import json
from dataclasses import asdict

from pipeline.engines.mechanics import Motion
from pipeline.engines.schedule import observation_frames, schedule
from pipeline.export.packager import curve_rows
from pipeline.gates.anti_leakage import audit_plans
from pipeline.schema.parameters import require
from pipeline.schema.samplers import build_eval_plan, build_train_plan, eval_pairs


def preflight(source):
    """Evaluate every machine sample. Synthetic times here are only a test clock."""
    m = Motion(source)
    frames = list(m.frames())
    pts = [round(i / m.fps, 6) for i in range(len(frames))]
    samples = list(curve_rows(pts, [f.sample for f in frames]))
    require(
        all(a.high - a.low <= b.high - b.low + 1e-10 for a, b in itertools.pairwise(frames)),
        "stroke reversed",
    )
    errors = []
    for f in frames:
        low, _ = m.point(-m.half, f, -1)
        high, _ = m.point(m.half, f, 1)
        errors.extend([abs(low + m.half - f.low), abs(high - m.half - f.high + f.slip)])
    require(max(errors) < 1e-4, "clamped motion")
    if m.post is not None:
        require(
            samples[m.post - 1]["nominal_load_norm"] > 0 and samples[m.post]["nominal_load_norm"] == 0,
            "separation load",
        )
    if source.positive("A09"):
        require(samples[-1]["nominal_load_norm"] > 0, "bridge load")
    if source.positive("A11"):
        require(frames[-1].slip >= 0.35 * source.fixture.embed_length and frames[-1].strain < 0.02, "slip")
    pair_frames = [p.end_frame for p in eval_pairs() if source.source_id in (p.positive, p.negative)]
    return {
        "source_id": source.source_id,
        "frames": len(samples),
        "first_event": m.onset,
        "post": m.post,
        "neck": m.peak,
        "max_endpoint_residual": max(errors),
        "cuts": observation_frames(m, pair_frames),
        "dynamic_start": schedule(m, 400).dynamic_start,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "audit", "scene-check"))
    parser.add_argument("--source", help="exact Eval ID")
    args = parser.parse_args()
    plan = build_eval_plan()
    summary = audit_plans(plan, build_train_plan())
    selected = [s for s in plan if not args.source or s.source_id == args.source]
    if not selected:
        parser.error("unknown eval source")
    if args.command == "scene-check":
        from pipeline.engines.blender_eval.inspect_scene import inspect_source

        output = [inspect_source(s, plan) for s in selected]
    elif args.command == "audit":
        output = [preflight(s) for s in selected]
    else:
        output = [asdict(s) for s in selected]
    print(
        json.dumps(
            {"check": args.command, "summary": summary, "sources": output},
            ensure_ascii=False,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
