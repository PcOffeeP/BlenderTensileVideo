"""Validate v2 virtual datasets and migrate read-only ROI 3:4 exports."""
import argparse
import csv
import errno
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = ROOT / "contracts/tensile_virtual_dataset_v2.json"
VERSION = "tensile-virtual-dataset/2"
EXPECTED_CONTRACT_HASH = "1b8471a936ac689df1ef4807d2979495fb6865b024593178b77c9edc277b37e6"
FIELDS = {"source_ids": "id", "video_sha256s": "sha256",
          "scene_families": "scene_family", "physics_signatures": "physics"}
PREVIEW = dict(status="preview", method="none", sampled_n=0, error_count=0, reviewed_at=None, notes="")


def _check(valid, context):
    if not valid:
        raise ValueError(f"Invalid virtual dataset: {context}")


def _object(pairs):
    obj = dict(pairs)
    _check(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def _loads(text, hook=_object):
    return json.loads(text, object_pairs_hook=hook, parse_constant=lambda x: _check(False, x))


def _read(path):
    return _loads(path.read_text(encoding="utf-8"))


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical_contract_bytes(contract):
    body = {k: v for k, v in contract.items() if k != "contract_hash"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def load_contract(path=CONTRACT_PATH):
    doc = _read(Path(path))
    _check(isinstance(doc, dict) and doc.get("contract_version") == VERSION, "contract_version")
    _check(hashlib.sha256(canonical_contract_bytes(doc)).hexdigest()
           == doc.get("contract_hash") == EXPECTED_CONTRACT_HASH, "contract_hash")
    return doc


def compute_pts_sha256(timestamp_sec):
    return hashlib.sha256(json.dumps(timestamp_sec, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _path(root, name):
    _check(_text(name) and "\\" not in name, name)
    p = Path(name)
    _check(not p.is_absolute() and ".." not in p.parts and p.parts, name)
    resolved = (root / p).resolve()
    _check(resolved.is_relative_to(root), name)
    return resolved


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _finite(x):
    return type(x) in (float, int) and math.isfinite(x)


def _index(rows, key):
    result = {}
    for row in rows:
        name = row[key]
        _check(_text(name) and name not in result, f"duplicate or empty {key}: {name}")
        result[name] = row
    _check(result, key)
    return result


def _timestamps(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return _index(map(_loads, stream), "id")


def _guard(members):
    return {key: sorted({m[field] for m in members if m.get(field) is not None}, key=str)
            for key, field in FIELDS.items()}


def _source(s, pts, role, vocab, human):
    name, qa, duration = s["source_id"], s["qa_status"], s["duration_sec"]
    _check(s["fold_assignment"] == {"virtual": role}, f"{name} fold_assignment")
    _check(s["material_type"] in vocab["materials"] and s["is_composite"] is (s["material_type"] == "复材"), name)
    _check(s["source_state"] in vocab["source_states"] and qa in vocab["qa_statuses"], name)
    _check(isinstance(s["audit_flags"], list) and set(s["audit_flags"]) <= set(vocab["audit_flags"]), f"{name} audit_flags")
    mode, site = s["authoritative_mode"], s["authoritative_site"]
    _check((mode is None or mode in vocab["fracture_modes"]) and (site is None or site in vocab["fracture_sites"]), name)
    precise = s.get("t_frac_pre") is not None
    _check(precise == (s.get("t_frac_post") is not None), f"{name} fracture bounds")
    _check(not (precise and any(s.get(k) is not None for k in ("fracture_range_lower_sec", "fracture_range_upper_sec"))), name)
    low = s.get("t_frac_pre") if precise else s.get("fracture_range_lower_sec")
    high = s.get("t_frac_post") if precise else s.get("fracture_range_upper_sec")
    if s["source_state"] == "发生断裂":
        _check(low is not None and high is not None and low < high, f"{name} fractured bounds")
        _check(mode in vocab["fracture_modes"] and site in vocab["fracture_sites"], f"{name} fractured mode/site")
        if qa == "reviewed" and not precise:
            _check(s.get("boundary_reviewed") is True, f"{name} boundary_reviewed")
    elif s["source_state"] == "未断裂":
        _check(low is high is None and mode is site is None and s.get("has_explosive_fracture") is not True, name)
    else:
        _check(high is None, f"{name} uncertain upper bound")
        if qa == "reviewed":
            _check(s.get("boundary_reviewed") is True, f"{name} boundary_reviewed")
    _check(s["necking_status"] in vocab["necking_statuses"], f"{name} necking_status")
    neck = s.get("t_necking_start")
    if s["necking_status"] == "has_necking":
        _check(neck is not None and s["necking_site"] in vocab["fracture_sites"], name)
        _check(s["source_state"] == "未断裂" or (low is not None and neck <= low), f"{name} necking_start")
    else:
        _check(neck is s["necking_site"] is None, name)
    _check("has_delamination" in s and "has_unclamped" in s and "has_explosive_fracture" in s, f"{name} explicit aux keys")
    has_delam, delam_onset = s["has_delamination"], s.get("delamination_start_sec")
    if not s["is_composite"]:
        _check(has_delam is False and delam_onset is None, f"{name} non-composite delamination")
    else:
        _check((has_delam is None or type(has_delam) is bool) and ((has_delam is True) == (delam_onset is not None)), f"{name} delamination")
    has_unclamped, unclamped_onset = s["has_unclamped"], s.get("unclamped_start_sec")
    _check((has_unclamped is None or type(has_unclamped) is bool)
           and ((has_unclamped is True) == (unclamped_onset is not None)), f"{name} unclamped")
    _check(s["has_explosive_fracture"] is None or type(s["has_explosive_fracture"]) is bool, f"{name} explosive")
    _check(_finite(duration) and duration > pts[-1] and s["total_frames"] == len(pts)
           and _finite(s["fps"]) and s["fps"] > 0, name)
    for key in ("t_frac_pre", "t_frac_post", "fracture_range_lower_sec", "fracture_range_upper_sec",
                "t_necking_start", "delamination_start_sec", "unclamped_start_sec"):
        t = s.get(key)
        _check(t is None or (_finite(t) and 0 <= t < duration and t in pts), f"{name} {key}")
    for side in ("pre", "post"):
        idx, t = s.get("fracture_frame_" + side), s.get("t_frac_" + side)
        if idx is not None or t is not None:
            _check(type(idx) is int and 0 <= idx < len(pts) and pts[idx] == t, f"{name} fracture_frame_{side}")
    anomalies, unknown = s["video_anomaly_spans"], s["state_unjudgeable_spans"]
    unknown_anom = s.get("video_anomaly_unknown_spans", [])
    _check(isinstance(anomalies, list) and isinstance(unknown, list) and isinstance(unknown_anom, list), f"{name} spans")
    for start, stop in anomalies + unknown + unknown_anom:
        _check(_finite(start) and _finite(stop) and 0 <= start < stop <= duration and start in pts
               and (stop in pts or math.isclose(stop, duration, abs_tol=1e-9)), f"{name} span")
    for start, stop in unknown:
        for left, right in sorted(anomalies):
            if left <= start:
                start = max(start, right)
        _check(start >= stop, f"{name} state_unjudgeable_spans")
    for t in (neck, delam_onset, unclamped_onset):
        _check(t is None or not any(a <= t < b for a, b in unknown), f"{name} onset in severe span")
    _check(not human or qa == "reviewed", f"{name} qa_status")
    if qa == "reviewed":
        _check(s["review_version"] == 2 and s["anomaly_reviewed"] is True
               and (s.get("requires_anomaly_span") is not True or bool(anomalies))
               and s["source_video_anomaly_unknown"] is False and s["source_video_anomaly_unlocalized"] is False
               and "video_anomaly_unknown_spans" in s and unknown_anom == []
               and (not s["is_composite"] or s["delamination_reviewed"] is True), name)


def _pairs(rows, members, contract):
    _check(isinstance(rows, list), "pairs.json")
    for group, row in _index(rows, "group_id").items():
        _check(row.keys() == set(contract["pairs"]["required_fields"]), group)
        a, b, ends = row["positive"], row["control"], row["original_common_end_frames"]
        _check(a != b and a in members and b in members and row["criterion"] in contract["vocabularies"]["pair_criteria"], group)
        limit = min(members[a]["frames"], members[b]["frames"])
        _check(isinstance(ends, list) and ends and all(type(i) is int and 0 <= i < limit for i in ends)
               and ends == sorted(set(ends)), group)


def _curve(path, m, manifest, pts, contract):
    for key in ("strain_method", "curve_origin"):
        _check(m.get(key, manifest.get(key)) in contract["vocabularies"][key + "s"], key)
    _check(_sha(path) == m["curve_sha256"], path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        header = next(rows, [])
        _check(len(set(header)) == len(header) and set(contract["curves"]["required_columns"]) <= set(header), path)
        cols = [header.index(k) for k in contract["curves"]["required_columns"]]
        count = 0
        for row in rows:
            _check(count < len(pts) and len(row) == len(header), path)
            _check(int(row[cols[0]]) == count, path)
            values = [float(row[i]) for i in cols[1:]]
            _check(all(map(math.isfinite, values))
                   and abs(values[0] - pts[count]) <= contract["curves"]["time_tolerance_sec"], path)
            count += 1
        _check(count == len(pts), path)


def _metadata(path):
    def clean(pairs):
        obj = _object(pairs)
        _check(not obj.keys() & {"heads", "disabled_slots", "schema_version", "schema_sha256"}, path)
        for k in obj:
            _check(k == "fold_assignment" or not k.startswith("fold_"), f"{path} {k}")
        return obj
    doc = _loads(path.read_text(encoding="utf-8"), clean)
    _check("tensile-jev-4head" not in json.dumps(doc, ensure_ascii=False), path)
    return doc


def _split(base, name, info, version, contract, videos, curves):
    rule = contract["splits"][name]
    path = _path(base, "manifest.json")
    _check(_sha(path) == info["manifest_sha256"], path)
    doc = _metadata(path)
    _check(doc["schema"] == VERSION and doc["contract_hash"] == EXPECTED_CONTRACT_HASH
           and doc["dataset_version"] == version and doc["split"] == name and doc["use"] == rule["use"], path)
    a = doc["acceptance"]
    _check(PREVIEW.keys() <= a.keys() and isinstance(a["notes"], str), f"{name} acceptance")
    status = a["status"]
    _check(status == info["acceptance_status"] and a["method"] in contract["acceptance"]["status_methods"][status]
           and all(type(a[k]) is int and a[k] >= 0 for k in ("sampled_n", "error_count"))
           and a["error_count"] <= a["sampled_n"] and (a["reviewed_at"] is None or _text(a["reviewed_at"])), f"{name} acceptance")
    if status != "preview":
        _check(_text(a["reviewed_at"]) and (status != "sampled_accepted" or a["sampled_n"] > 0), f"{name} acceptance")
    files = doc["files"]
    _check({"timeline_v2.json", "timestamps.jsonl.gz"} <= files.keys(), path)
    for file, digest in files.items():
        _check(_sha(_path(base, file)) == digest, file)
    timeline = _metadata(_path(base, "timeline_v2.json"))
    _check(timeline["schema"] == VERSION and timeline["version"] == 2
           and timeline["domain"] == "virtual" and timeline["split"] == name, f"{name} timeline")
    members = _index(doc["members"], "id")
    sources = _index(timeline["sources"], "source_id")
    times = _timestamps(_path(base, "timestamps.jsonl.gz"))
    _check(members.keys() == sources.keys() == times.keys() and len(members) == info["sources"]
           == doc.get("sources", len(members)), f"{name} sources")
    ratio = contract["aspect_ratio"]
    for sid, m in members.items():
        w, h, n = m["width"], m["height"], m["frames"]
        _check(all(type(i) is int for i in (w, h, n)) and not (w % 2 or h % 2)
               and w * ratio["width_multiplier"] == h * ratio["height_multiplier"]
               and min(w, h) >= ratio["min_short_edge_px"] and w * h <= ratio["max_pixels"]
               and n >= 2 and _finite(m["fps"]) and m["fps"] > 0, sid)
        _check(m["material_type"] == sources[sid]["material_type"], f"{sid} material_type")
        family = m.get("scene_family")
        _check(family is None or type(family) is int or _text(family), f"{sid} scene_family")
        _check(re.fullmatch("[0-9a-f]{64}", m["sha256"]), f"{sid} sha256")
        video = _path(base, m["video"])
        _check(video.is_file() and video.suffix.lower() == ".mp4" and type(m["bytes"]) is int and m["bytes"] > 0, sid)
        if videos:
            _check(video.stat().st_size == m["bytes"] and _sha(video) == m["sha256"], f"{sid} video")
        for key in ("curve", "plot", "sync"):
            if key in m:
                _path(base, m[key])
        row = times[sid]
        pts, ticks = row["timestamp_sec"], row["frame_ticks"]
        _check(set(contract["timestamps"]["required_fields"]) <= row.keys() and isinstance(pts, list)
               and _text(row["time_base"]) and (ticks is None or (type(ticks) is int and ticks > 0))
               and len(pts) == n and all(_finite(t) and t >= 0 for t in pts)
               and all(x < y for x, y in zip(pts, pts[1:]))
               and compute_pts_sha256(pts) == row["pts_sha256"] == m["pts_sha256"], f"{sid} timestamps")
        _source(sources[sid], pts, rule["fold_role"], contract["vocabularies"], status == "human_accepted")
        if rule["require_curves"] and curves:
            _curve(_path(base, m["curve"]), m, doc, pts, contract)
    if rule["require_pairs"] or "pairs.json" in files:
        _check("pairs.json" in files, "pairs.json")
        _pairs(_read(_path(base, "pairs.json")), members, contract)
    return _guard(members.values())


def validate_dataset(dataset_root, *, check_video_hashes=True, check_curves=True) -> dict:
    try:
        return _validate(Path(dataset_root).resolve(), load_contract(), check_video_hashes, check_curves)
    except (KeyError, TypeError, AttributeError, OSError, EOFError, csv.Error, OverflowError) as exc:
        raise ValueError(f"Malformed virtual dataset: {exc}") from exc


def _validate(root, contract, check_video_hashes, check_curves):
    top = _metadata(_path(root, "dataset_manifest.json"))
    version, upstream, splits = top["dataset_version"], top["upstream"], top["splits"]
    _check(top["schema"] == VERSION and top["contract_hash"] == EXPECTED_CONTRACT_HASH and _text(version), "dataset_manifest")
    _check(_text(upstream["repo"]) and re.fullmatch("[0-9a-f]{40}", upstream["git_commit"])
           and type(upstream["working_tree_dirty"]) is bool and _text(upstream["exported_at"]), "upstream")
    guards = top["non_train_guard"]["by_split"]
    _check(splits.keys() <= contract["splits"].keys() and guards.keys() == contract["splits"].keys() - {"train"}, "splits")
    seen, counts = {k: set() for k in FIELDS}, {}
    for name, rule in contract["splits"].items():
        base = _path(root, name)
        if name in splits:
            info = splits[name]
            declared = _path(root, info["path"])
            _check(not base.exists() or declared == base, f"{name} path")
            base = declared
            status = info["acceptance_status"]
            _check(info["use"] == rule["use"] and type(info["sources"]) is int and info["sources"] > 0
                   and re.fullmatch("[0-9a-f]{64}", info["manifest_sha256"]), name)
            _check(status == "preview" or (status in rule["formal_acceptance_statuses"]
                   and not upstream["working_tree_dirty"]), f"{name} acceptance_status / working_tree_dirty")
        actual = None
        if base.exists():
            _check(name in splits, f"undeclared {name}")
            actual = _split(base, name, splits[name], version, contract, check_video_hashes, check_curves)
            counts[name] = len(actual["source_ids"])
        if name == "train" and not actual:
            continue
        guard = actual if name == "train" else guards[name]
        for key in FIELDS:
            items = guard[key]
            _check(isinstance(items, list) and len(items) == len(set(items)), f"{name} {key}")
            if key == "source_ids":
                prefixes = contract["isolation"]["forbidden_virtual_id_prefixes"]
                if name == "train":
                    prefixes = prefixes + contract["isolation"]["forbidden_training_id_prefixes"]
                _check(all(_text(i) and not i.startswith(tuple(prefixes)) for i in items), f"{name} source_ids")
                _check(name not in splits or len(items) == splits[name]["sources"], name)
            elif key == "scene_families":
                _check(all(type(i) is int or _text(i) for i in items), key)
            else:
                _check(all(re.fullmatch("[0-9a-f]{64}", i) for i in items), key)
                if key == "video_sha256s" and name in splits:
                    _check(items, f"{name} video_sha256s")
            _check(actual is None or set(items) == set(actual[key]), f"{name} guard {key}")
            _check(seen[key].isdisjoint(items), f"{name} overlap {key}")
            seen[key].update(items)
    _check(counts, "no local splits")
    return {"dataset_version": version, "splits": counts, "sources": sum(counts.values())}


def _probe(path):
    data = _loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,avg_frame_rate,time_base:frame=best_effort_timestamp_time,pts_time",
        "-of", "json", str(path)]))
    stream = data["streams"][0]
    fps = Fraction(stream["avg_frame_rate"])
    pts = []
    for frame in data["frames"]:
        best = frame.get("best_effort_timestamp_time")
        pts.append(float(frame["pts_time"] if best in (None, "N/A") else best))
    time_base = stream["time_base"]
    tick_sec = float(Fraction(time_base))
    deltas = {round(b / tick_sec) - round(a / tick_sec) for a, b in zip(pts, pts[1:])}
    row = dict(id=path.stem, time_base=time_base, frame_ticks=deltas.pop() if len(deltas) == 1 else None, timestamp_sec=pts)
    member = dict(id=path.stem, video=f"videos/{path.name}", width=stream["width"], height=stream["height"],
                  frames=len(pts), fps=float(fps), time_base=time_base, sha256=_sha(path), bytes=path.stat().st_size,
                  scene_family=None, physics=None)
    return member, row


def _link(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copy2(src, dst)


def _migrate_split(src, dst, name, rule, common, workers):
    dst.mkdir()
    files = {}
    for pattern in ("videos/*.mp4", "labels.csv", "metadata.jsonl", "events.csv", "plots/*", "sync/*", "curves/*.csv"):
        for p in sorted(src.glob(pattern)):
            rel = p.relative_to(src).as_posix()
            original = _path(src, rel)
            _link(original, dst / rel)
            if len(Path(rel).parts) == 1:
                files[rel] = _sha(original)
    if name == "train":
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_probe, sorted((dst / "videos").glob("*.mp4"))))
        members = [m for m, row in results]
        times = _index((row for m, row in results), "id")
    else:
        old = _read(_path(src, "manifest.json"))
        members = old["members"]
        times = _timestamps(_path(src, "timestamps.jsonl.gz"))
        for m in members:
            m["scene_family"] = m.pop("rig", None)
            m.setdefault("physics", None)
            for legacy_key in ("prefix_count", "replay_count", "png_count", "png_bytes"):
                m.pop(legacy_key, None)
    sources = _read(_path(src, "timeline_v2.json"))["sources"]
    by_id = _index(sources, "source_id")
    _check(_index(members, "id").keys() == times.keys() == by_id.keys(), f"{name} source IDs")
    with gzip.open(dst / "timestamps.jsonl.gz", "wt", encoding="utf-8") as stream:
        for m in members:
            source = by_id[m["id"]]
            m.setdefault("material_type", source["material_type"])
            source.setdefault("fps", m["fps"])
            source.setdefault("total_frames", m["frames"])
            row = times[m["id"]]
            row["pts_sha256"] = m["pts_sha256"] = compute_pts_sha256(row["timestamp_sec"])
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    labels_necking = {}
    if any(s["necking_status"] == "pending" for s in sources):
        labels_csv = src / "labels.csv"
        if labels_csv.is_file():
            with labels_csv.open(encoding="utf-8-sig", newline="") as lf:
                for lrow in csv.DictReader(lf):
                    lid = (lrow.get("id") or "").strip()
                    if not lid:
                        continue
                    _check(lid not in labels_necking, f"{lid} duplicate id in labels.csv")
                    labels_necking[lid] = (lrow.get("现象_颈缩") or "").strip()
    for s in sources:
        if s["source_state"] == "未断裂":
            s["authoritative_mode"] = s["authoritative_site"] = None
        if s["necking_status"] == "has_necking" and s.get("necking_site") is None:
            if s["source_state"] == "发生断裂":
                _check(_text(s.get("authoritative_site")), f"{s['source_id']} necking_site")
                s["necking_site"] = s["authoritative_site"]
            else:
                s["necking_site"] = "无法判断"
        if s["necking_status"] == "pending":
            _check(s.get("t_necking_start") is None, f"{s['source_id']} pending necking with onset")
            ev = labels_necking.get(s["source_id"])
            if ev == "否":
                s["necking_status"] = "no_visible_necking"
            elif ev == "无法判断":
                s["necking_status"] = "unjudgeable"
            else:
                _check(False, f"{s['source_id']} missing labels.csv 现象_颈缩 evidence for pending necking_status")
        s.update(fold_assignment={"virtual": rule["fold_role"]}, qa_status="machine_ready")
        _check(isinstance(s["audit_flags"], list), f"{s['source_id']} audit_flags")
        s["audit_flags"] = [f for f in s["audit_flags"] if f not in (
            "synthetic_candidate_pending_visual_and_material_review", "synthetic_roi34_machine_candidates_only")]
    _write(dst / "timeline_v2.json", dict(schema=VERSION, version=2, domain="virtual", split=name,
                                         qa_status="machine_ready", sources=sources))
    if rule["require_pairs"]:
        pairs = _read(_path(src, "pairs.json"))
        for pair in pairs:
            pair.pop("replay_end_frames", None)
        _write(dst / "pairs.json", pairs)
        files["pairs.json"] = _sha(dst / "pairs.json")
    for file in ("timestamps.jsonl.gz", "timeline_v2.json"):
        files[file] = _sha(dst / file)
    doc = dict(common, split=name, use=rule["use"], sources=len(members), acceptance=PREVIEW, files=files, members=members)
    if rule["require_curves"]:
        doc.update(strain_method="simulation_gauge", curve_origin="kinematic_model")
    _write(dst / "manifest.json", doc)
    return dict(path=name, use=rule["use"], sources=len(members), acceptance_status="preview",
                manifest_sha256=_sha(dst / "manifest.json")), _guard(members)


def migrate_roi34_dataset(src_root, dst_root, *, dataset_version=None, upstream_git_commit=None,
                          working_tree_dirty=None, workers=4):
    src, dst = Path(src_root).resolve(), Path(dst_root)
    if dst.exists() or dst.is_symlink():
        raise FileExistsError(dst)
    dst = dst.resolve()
    _check(not dst.is_relative_to(src), "destination inside source")
    contract = load_contract()
    if upstream_git_commit is None:
        upstream_git_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if working_tree_dirty is None:
        working_tree_dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT))
    upstream = dict(repo="BlenderTensileVideo", git_commit=upstream_git_commit, working_tree_dirty=working_tree_dirty,
                    exported_at=datetime.now(timezone.utc).isoformat())
    common = dict(schema=VERSION, contract_hash=EXPECTED_CONTRACT_HASH,
                  dataset_version=dst.name if dataset_version is None else dataset_version)
    splits, guards = {}, {}
    dst.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dst.parent) as temp:
        package = Path(temp) / "package"
        package.mkdir()
        for name, rule in contract["splits"].items():
            splits[name], guard = _migrate_split(_path(src, name), package / name, name, rule, common, workers)
            if name != "train":
                guards[name] = guard
        _write(package / "dataset_manifest.json", dict(common, upstream=upstream, splits=splits,
                                                        non_train_guard={"by_split": guards}))
        summary = validate_dataset(package)
        package.rename(dst)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    migrate = commands.add_parser("migrate")
    migrate.add_argument("src_root")
    migrate.add_argument("dst_root")
    migrate.add_argument("--dataset-version")
    migrate.add_argument("--workers", type=int, default=4)
    commands.add_parser("validate").add_argument("dataset_root")
    args = vars(parser.parse_args())
    action = migrate_roi34_dataset if args.pop("command") == "migrate" else validate_dataset
    try:
        print(json.dumps(action(**args), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError, EOFError, csv.Error, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
