import errno
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pipeline.dataset import virtual_dataset as vd

HASH = "1b8471a936ac689df1ef4807d2979495fb6865b024593178b77c9edc277b37e6"
PTS = [0.0, 0.25, 0.5]
IDS = {"train": ["aug"], "validation": ["vval_a", "vval_b"], "test": ["vtest_a", "vtest_b"], "curves": ["curve"]}
CSV = ("frame,time_s,crosshead_mm,load_N,extra,engineering_strain,engineering_stress_MPa\n"
       "0,0.000001,0,0,x,0,0\n1,0.25,1,2,x,3,4\n2,0.5,2,4,x,6,8\n")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root):
    return {p.relative_to(root): (sha(p), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


def test_contract(tmp_path):
    assert vd.EXPECTED_CONTRACT_HASH == vd.load_contract()["contract_hash"] == HASH
    assert vd.compute_pts_sha256(PTS) == hashlib.sha256(b"[0.0,0.25,0.5]").hexdigest()
    path = tmp_path / "contract.json"
    raw = vd.CONTRACT_PATH.read_text(encoding="utf-8")
    for bad in (raw.replace(HASH, "0" * 64), raw.replace("865000", "865001"),
                raw.replace("{", '{"x":1,"x":2,', 1),
                raw.replace("865000", "NaN"), raw.replace("865000", "Infinity")):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            vd.load_contract(path)


def test_sibling_contract():
    siblings = [vd.ROOT.parent / ("TensileAgent-Finetune" + suffix) / "config/contracts" / vd.CONTRACT_PATH.name
                for suffix in ("-virtual-contract-v2", "")]
    found = [path for path in siblings if path.exists()]
    if not found:
        pytest.skip("No local consumer contract")
    for path in found:
        assert vd.CONTRACT_PATH.read_bytes() == path.read_bytes()


def test_ignore():
    subprocess.run(["git", "check-ignore", "-q", "virtual-media/probe"], cwd=vd.ROOT, check=True)


def make_source(sid, split):
    broken = split != "curves"
    return dict(source_id=sid, material_type="复材", is_composite=True, fold_assignment={"fold_0": "train"},
                qa_status="pending", duration_sec=0.75, total_frames=3, source_state="发生断裂" if broken else "未断裂",
                authoritative_mode="韧性断裂", authoritative_site="标距内",
                has_delamination=False, has_unclamped=False, has_explosive_fracture=False,
                fracture_frame_pre=1 if broken else None, fracture_frame_post=2 if broken else None,
                t_frac_pre=0.25 if broken else None, t_frac_post=0.5 if broken else None,
                necking_status="has_necking" if broken else "pending", necking_site=None,
                t_necking_start=0.0 if broken else None, video_anomaly_spans=[[0.0, 0.25], [0.25, 0.75]],
                video_anomaly_unknown_spans=[], state_unjudgeable_spans=[[0.25, 0.75]],
                audit_flags=["simulated_fracture_boundary",
                    "synthetic_candidate_pending_visual_and_material_review", "synthetic_roi34_machine_candidates_only"])


@pytest.fixture(scope="module")
def legacy(tmp_path_factory):
    root = tmp_path_factory.mktemp("旧 包")
    colors = iter(["red", "green", "blue", "yellow", "white", "black"])
    for rig, (split, ids) in enumerate(IDS.items()):
        base = root / split
        (base / "videos").mkdir(parents=True)
        members, rows = [], []
        for sid in ids:
            video = base / f"videos/{sid}.mp4"
            if shutil.which("ffmpeg") and shutil.which("ffprobe"):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={next(colors)}:s=192x256:r=4",
                                "-frames:v", "3", "-c:v", "mpeg4", str(video)], check=True)
            else:
                video.write_bytes(sid.encode())
            row = dict(id=sid, timestamp_sec=PTS, time_base="1/16384", frame_ticks=4096, pts_sha256="legacy")
            rows.append(row)
            m = dict(id=sid, video=f"videos/{sid}.mp4", sha256=sha(video), bytes=video.stat().st_size,
                     width=192, height=256, frames=3, fps=4, rig=rig, physics=str(rig) * 64, pts_sha256="legacy",
                     prefix_count=3, replay_count=5, png_count=16, png_bytes=4096)
            if split == "curves":
                (base / "curves").mkdir()
                curve = base / f"curves/{sid}.csv"
                curve.write_text(CSV, encoding="utf-8-sig")
                m.update(curve=f"curves/{sid}.csv", curve_sha256=sha(curve))
                for extra in ("plots/图.png", "sync/同步.mp4"):
                    (base / extra).parent.mkdir()
                    (base / extra).write_bytes(b"extra")
            members.append(m)
        write(base / "timeline_v2.json", {"sources": [make_source(sid, split) for sid in ids]})
        (base / "labels.csv").write_text(
            "id,现象_颈缩\n" + "".join(f"{sid},{'是' if split != 'curves' else '否'}\n" for sid in ids),
            encoding="utf-8",
        )
        if split != "train":
            write(base / "manifest.json", dict(members=members, schema_version="tensile-jev-4head/2", heads={}, disabled_slots=[]))
            with gzip.open(base / "timestamps.jsonl.gz", "wt") as f:
                f.writelines(json.dumps(row) + "\n" for row in rows)
            for aux in ("metadata.jsonl", "events.csv", "streaming_timelines.jsonl"):
                (base / aux).write_bytes(b"aux")
        if len(ids) == 2:
            pair = dict(group_id="g1", criterion="局部开裂", positive=ids[0], control=ids[1], original_common_end_frames=[0, 2])
            if split == "validation":
                pair.update(replay_end_frames=[1])
                (base / "replay.jsonl").touch()
            write(base / "pairs.json", [pair])
    return root


@pytest.fixture(scope="module", autouse=True)
def probe_fallback():
    with pytest.MonkeyPatch.context() as patch:
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            original = subprocess.check_output

            def probe(args, **kwargs):
                if args[0] != "ffprobe":
                    return original(args, **kwargs)
                return json.dumps(dict(streams=[dict(width=192, height=256, avg_frame_rate="4/1", time_base="1/16384")],
                                       frames=[dict(pts_time=str(t)) for t in PTS])).encode()
            patch.setattr(subprocess, "check_output", probe)
        yield


def migrate(src, dst):
    return vd.migrate_roi34_dataset(src, dst, dataset_version="fixture", upstream_git_commit="a" * 40,
                                    working_tree_dirty=False, workers=2)


@pytest.fixture(scope="module")
def package(legacy, tmp_path_factory):
    dst = tmp_path_factory.mktemp("输出") / "新 包"
    before = snapshot(legacy)
    assert migrate(legacy, dst) == vd.validate_dataset(dst) == {
        "dataset_version": "fixture", "sources": 6, "splits": {k: len(v) for k, v in IDS.items()}}
    assert before == snapshot(legacy)
    return dst


@pytest.fixture
def data(package, tmp_path):
    return shutil.copytree(package, tmp_path / "copy")


def test_migration(package, legacy):
    with pytest.raises(FileExistsError):
        migrate(legacy, package)
    with pytest.raises(ValueError):
        migrate(legacy, legacy / "sub")
    for rel in snapshot(legacy):
        if rel.name in ("streaming_timelines.jsonl", "replay.jsonl"):
            assert not (package / rel).exists()
        elif rel.suffix in (".mp4", ".csv", ".png", ".jsonl"):
            assert os.path.samefile(legacy / rel, package / rel)
    for split, role in zip(IDS, ("train", "val", "test", "paired_only")):
        manifest = read(package / split / "manifest.json")
        assert manifest["acceptance"] == vd.PREVIEW
        assert not {"heads", "schema_version", "disabled_slots"} & manifest.keys()
        member = manifest["members"][0]
        assert member["pts_sha256"] == vd.compute_pts_sha256(PTS)
        if split == "train":
            assert member["scene_family"] is member["physics"] is None
            assert (member["width"], member["height"], member["fps"]) == (192, 256, 4)
        else:
            assert "rig" not in member and member["scene_family"] == list(IDS).index(split)
        s = read(package / split / "timeline_v2.json")["sources"][0]
        assert s["fold_assignment"] == {"virtual": role} and s["qa_status"] == "machine_ready"
        assert s["audit_flags"] == ["simulated_fracture_boundary"]
        if split == "curves":
            assert s["necking_status"] == "no_visible_necking"
            assert s["authoritative_mode"] is s["authoritative_site"] is None
        else:
            assert s["necking_site"] == "标距内"
    assert "replay_end_frames" not in read(package / "validation/pairs.json")[0]
    assert len(read(package / "dataset_manifest.json")["non_train_guard"]["by_split"]["test"]["physics_signatures"]) == 1


def test_cli(legacy, tmp_path):
    command = [sys.executable, "-m", "pipeline.dataset.virtual_dataset"]
    dst = tmp_path / "CLI 包"
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        out = subprocess.check_output(command + ["migrate", str(legacy), str(dst), "--dataset-version", "cli"])
        assert json.loads(out) == json.loads(subprocess.check_output(command + ["validate", str(dst)]))
    assert subprocess.run(command + ["validate", str(tmp_path)], capture_output=True).returncode != 0


def test_copy_fallback(legacy, tmp_path, monkeypatch):
    def cross_device(*args):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(os, "link", cross_device)
    dst = tmp_path / "copy"
    migrate(legacy, dst)
    assert not os.path.samefile(legacy / "train/videos/aug.mp4", dst / "train/videos/aug.mp4")


def refresh(data, split="train"):
    base = data / split
    doc = read(base / "manifest.json")
    top = read(data / "dataset_manifest.json")
    for file in doc["files"]:
        doc["files"][file] = sha(base / file)
    write(base / "manifest.json", doc)
    top["splits"][split].update(manifest_sha256=sha(base / "manifest.json"), acceptance_status=doc["acceptance"]["status"])
    write(data / "dataset_manifest.json", top)


@pytest.mark.parametrize("bad", ["contract_hash", "duplicate", "NaN", "manifest_sha256", "guard", "use", "sources", "dirty", "commit"])
def test_top(data, bad):
    path = data / "dataset_manifest.json"
    top = read(path)
    if bad in ("duplicate", "NaN"):
        extra = '"schema":"ignored",' if bad == "duplicate" else '"extra":NaN,'
        path.write_text("{" + extra + path.read_text()[1:])
    else:
        if bad == "contract_hash":
            top[bad] = "0" * 64
        elif bad == "guard":
            top["non_train_guard"]["by_split"]["test"]["scene_families"] = []
        elif bad == "dirty":
            top["upstream"]["working_tree_dirty"] = 1
        elif bad == "commit":
            top["upstream"]["git_commit"] = "xyz"
        else:
            top["splits"]["train"][bad] = 8 if bad == "sources" else "0" * 64
        write(path, top)
    with pytest.raises(ValueError):
        vd.validate_dataset(data)


@pytest.mark.parametrize("field,value", [
    ("video", "../train/videos/aug.mp4"), ("video", "/tmp/video.mp4"), ("bytes", 1), ("sha256", "0" * 64),
    ("width", 190), ("height", 255), ("frames", 1), ("fps", 0), ("scene_family", True), ("physics", "A" * 64),
    ("pts_sha256", "0" * 64), ("heads", {}), ("disabled_slots", []), ("model", "tensile-jev-4head/2")])
def test_member(data, field, value):
    path = data / "train/manifest.json"
    doc = read(path)
    doc["members"][0][field] = value
    write(path, doc)
    refresh(data)
    with pytest.raises(ValueError):
        vd.validate_dataset(data)


def test_symlink(data):
    path = data / "train/videos/aug.mp4"
    outside = path.rename(data.parent / "escaped.mp4")
    path.symlink_to(outside)
    with pytest.raises(ValueError):
        vd.validate_dataset(data, check_video_hashes=False)


@pytest.mark.parametrize("prefix", ["video_", "t1b_", "veval_", "vval_", "vtest_"])
def test_forbidden_prefix(data, prefix):
    base = data / "train"
    for file in ("manifest.json", "timeline_v2.json"):
        path = base / file
        path.write_text(path.read_text().replace('"aug"', f'"{prefix}aug"'))
    path = base / "timestamps.jsonl.gz"
    with gzip.open(path, "rt") as f:
        content = f.read()
    with gzip.open(path, "wt") as f:
        f.write(content.replace('"aug"', f'"{prefix}aug"'))
    refresh(data)
    with pytest.raises(ValueError, match="source_ids"):
        vd.validate_dataset(data)


@pytest.mark.parametrize("key,value", [("source_ids", ["aug", "vval_b"]), ("video_sha256s", None),
                                        ("scene_families", [2]), ("physics_signatures", ["2" * 64])])
def test_partial_guard_overlap(data, key, value):
    shutil.rmtree(data / "validation")
    assert vd.validate_dataset(data)["sources"] == 4
    path = data / "dataset_manifest.json"
    top = read(path)
    top["non_train_guard"]["by_split"]["validation"][key] = value or [sha(data / "train/videos/aug.mp4")]
    write(path, top)
    with pytest.raises(ValueError, match="overlap"):
        vd.validate_dataset(data)


@pytest.mark.parametrize("changes", [
    {"fold_0": "train"}, {"fold_assignment": {"virtual": "train", "fold_0": "val"}}, {"necking_status": "pending"},
    {"necking_site": None}, {"t_necking_start": None}, {"is_composite": False}, {"material_type": "木材"},
    {"qa_status": "pending"}, {"audit_flags": ["unknown"]}, {"t_frac_post": 0.50000001}, {"fracture_frame_pre": 0},
    {"fracture_range_upper_sec": 0.3}, {"unclamped_start_sec": 0.2}, {"delamination_start_sec": 0.55},
    {"video_anomaly_spans": [[0, 0.25], [0.5, 0.75]]}, {"state_unjudgeable_spans": [[0.1, 0.25]]},
    {"video_anomaly_spans": [[0, 0.76]]}, {"video_anomaly_spans": [[0, 0.55]]}, {"source_state": "未断裂"}])
def test_source(data, changes):
    path = data / "train/timeline_v2.json"
    doc = read(path)
    doc["sources"][0].update(changes)
    write(path, doc)
    refresh(data)
    with pytest.raises(ValueError):
        vd.validate_dataset(data)


@pytest.mark.parametrize("bad", ["zero", "dirty", "validation", "method", "date", "human", "delamination", "ok", "sample"])
def test_acceptance(data, bad):
    split = "validation" if bad == "validation" else "train"
    path = data / split / "manifest.json"
    doc = read(path)
    a = doc["acceptance"]
    a.update(status="sampled_accepted", method="stratified_sampling", sampled_n=1, reviewed_at="2026-12-21")
    if bad == "zero":
        a["sampled_n"] = 0
    if bad == "date":
        a["reviewed_at"] = ""
    if bad == "method":
        a["method"] = "none"
    if bad == "dirty":
        top = read(data / "dataset_manifest.json")
        top["upstream"]["working_tree_dirty"] = True
        write(data / "dataset_manifest.json", top)
    if bad in ("human", "delamination", "ok"):
        a.update(status="human_accepted", method="full_human_review")
        if bad != "human":
            timeline = read(path.parent / "timeline_v2.json")
            timeline["sources"][0].update(qa_status="reviewed", review_version=2, anomaly_reviewed=True,
                source_video_anomaly_unknown=False, source_video_anomaly_unlocalized=False,
                video_anomaly_unknown_spans=[], delamination_reviewed=bad == "ok")
            write(path.parent / "timeline_v2.json", timeline)
    write(path, doc)
    refresh(data, split)
    if bad in ("ok", "sample"):
        vd.validate_dataset(data)
    else:
        with pytest.raises(ValueError):
            vd.validate_dataset(data)


@pytest.mark.parametrize("changes", [{"replay_end_frames": []}, {"criterion": "other"}, {"positive": "vval_b"},
                                     {"control": "aug"}, {"original_common_end_frames": [0, 0]},
                                     {"original_common_end_frames": [0, 3]}, {"original_common_end_frames": [False]}])
def test_invalid_pairs(data, changes):
    path = data / "validation/pairs.json"
    rows = read(path)
    rows[0].update(changes)
    write(path, rows)
    refresh(data, "validation")
    with pytest.raises(ValueError):
        vd.validate_dataset(data)


@pytest.mark.parametrize("change", [("load_N", "force"), ("extra", "load_N"), ("0.000001", "0.000002"),
                                    ("1,0.25", "2,0.25"), (",2,x", ",nan,x"), (",0,x", ",x"),
                                    ("2,0.5,2,4,x,6,8\n", "")])
def test_invalid_curve(data, change):
    path = data / "curves/curves/curve.csv"
    path.write_text(CSV.replace(*change))
    doc = read(data / "curves/manifest.json")
    doc["members"][0]["curve_sha256"] = sha(path)
    write(data / "curves/manifest.json", doc)
    refresh(data, "curves")
    with pytest.raises(ValueError):
        vd.validate_dataset(data)
    vd.validate_dataset(data, check_curves=False)


@pytest.mark.parametrize("changes", [{"audit_flags": ["new_flag"]}, {"authoritative_site": None},
                                      {"necking_status": "pending", "t_necking_start": 0.25}])
def test_migration_rejects_unknown(legacy, tmp_path, changes):
    src = shutil.copytree(legacy, tmp_path / "src")
    path = src / "train/timeline_v2.json"
    timeline = read(path)
    timeline["sources"][0].update(changes)
    write(path, timeline)
    with pytest.raises(ValueError):
        migrate(src, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


@pytest.mark.parametrize("bad", ["duplicate", "id", "hash", "frame_ticks", "time_base", "negative", "equal", "short", "boolean"])
def test_timestamps(data, bad):
    base = data / "train"
    path = base / "timestamps.jsonl.gz"
    with gzip.open(path, "rt") as f:
        row = json.load(f)
    if bad in ("frame_ticks", "time_base"):
        del row[bad]
    elif bad == "id":
        row["id"] = "unknown"
    elif bad == "hash":
        row["pts_sha256"] = "0" * 64
    elif bad != "duplicate":
        pts = {"negative": [-0.1, 0.25, 0.5], "equal": [0.0, 0.0, 0.5],
               "short": PTS[:2], "boolean": [False, 0.25, 0.5]}[bad]
        row.update(timestamp_sec=pts, pts_sha256=vd.compute_pts_sha256(pts))
        manifest = read(base / "manifest.json")
        manifest["members"][0]["pts_sha256"] = row["pts_sha256"]
        write(base / "manifest.json", manifest)
    with gzip.open(path, "wt") as f:
        f.write((json.dumps(row) + "\n") * (2 if bad == "duplicate" else 1))
    refresh(data)
    with pytest.raises(ValueError):
        vd.validate_dataset(data)


@pytest.mark.parametrize("key", ["video", "physics", "scene_family", "id"])
def test_local_overlap(data, key):
    base = data / "train"
    path = base / "manifest.json"
    doc = read(path)
    other = read(data / "validation/manifest.json")["members"][0]
    m = doc["members"][0]
    if key == "video":
        shutil.copyfile(data / "validation" / other["video"], base / m["video"])
        m.update(sha256=other["sha256"], bytes=other["bytes"])
    elif key == "id":
        tl = read(base / "timeline_v2.json")
        m["id"] = tl["sources"][0]["source_id"] = "curve"
        write(base / "timeline_v2.json", tl)
        ts = base / "timestamps.jsonl.gz"
        with gzip.open(ts, "rt") as f:
            row = json.load(f)
        with gzip.open(ts, "wt") as f:
            json.dump(dict(row, id="curve"), f)
    else:
        m[key] = other[key]
    write(path, doc)
    refresh(data)
    with pytest.raises(ValueError, match="overlap"):
        vd.validate_dataset(data)


@pytest.mark.parametrize("bad", ["../train", "/tmp", "not-present"])
def test_split_path(data, bad):
    path = data / "dataset_manifest.json"
    top = read(path)
    top["splits"]["train"]["path"] = bad
    write(path, top)
    with pytest.raises(ValueError):
        vd.validate_dataset(data)


def test_digests_and_optional_fields(data):
    path = data / "curves/manifest.json"
    doc = read(path)
    m = doc["members"][0]
    for key in ("strain_method", "curve_origin"):
        m[key] = doc.pop(key)
    write(path, doc)
    refresh(data, "curves")
    vd.validate_dataset(data)
    curve = path.parent / m["curve"]
    curve.write_bytes(curve.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="curve.csv"):
        vd.validate_dataset(data)
    vd.validate_dataset(data, check_curves=False)
    (data / "test/labels.csv").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="labels.csv"):
        vd.validate_dataset(data, check_curves=False)


def test_probe_timestamp_fallback(tmp_path, monkeypatch):
    path = tmp_path / "sample.mp4"
    path.write_bytes(b"sample")
    frames = [{"best_effort_timestamp_time": "0.0", "pts_time": "0.1"},
              {"best_effort_timestamp_time": "N/A", "pts_time": "0.25"}, {"pts_time": "0.5"}]
    data = dict(streams=[dict(width=192, height=256, avg_frame_rate="4/1", time_base="1/1000")], frames=frames)
    monkeypatch.setattr(subprocess, "check_output", lambda args: json.dumps(data).encode())
    assert vd._probe(path)[1] == dict(id="sample", time_base="1/1000", frame_ticks=250, timestamp_sec=PTS)
    frames[-1]["pts_time"] = "0.6"
    assert vd._probe(path)[1]["frame_ticks"] is None


def test_review_fixes_fracture_mode_int_frame_and_legacy_keys(data):
    # 1. Fractured source without authoritative_mode must be rejected
    tl_path = data / "train/timeline_v2.json"
    tl = read(tl_path)
    orig = tl["sources"][0]["authoritative_mode"]
    tl["sources"][0]["authoritative_mode"] = None
    write(tl_path, tl)
    refresh(data, "train")
    with pytest.raises(ValueError, match="fractured mode/site"):
        vd.validate_dataset(data)
    tl["sources"][0]["authoritative_mode"] = orig
    write(tl_path, tl)
    refresh(data, "train")

    # 2. Curve float frame string "0.0" must be rejected as non-integer frame
    cpath = data / "curves/curves/curve.csv"
    orig_csv = cpath.read_text(encoding="utf-8")
    cpath.write_text(orig_csv.replace("\n0,", "\n0.0,", 1), encoding="utf-8")
    mpath = data / "curves/manifest.json"
    m = read(mpath)
    m["members"][0]["curve_sha256"] = vd._sha(cpath)
    write(mpath, m)
    refresh(data, "curves")
    with pytest.raises(ValueError):
        vd.validate_dataset(data)
    cpath.write_text(orig_csv, encoding="utf-8")
    m["members"][0]["curve_sha256"] = vd._sha(cpath)
    write(mpath, m)
    refresh(data, "curves")
    vd.validate_dataset(data)

    # 3. Migrated non-train members must not retain legacy prefix/replay/png counters
    for split in ("validation", "test", "curves"):
        for member in read(data / split / "manifest.json")["members"]:
            assert not (set(member) & {"prefix_count", "replay_count", "png_count", "png_bytes"})


def test_pr12_review_regressions_pending_evidence_unfractured_necking_and_boundary_reviewed(legacy, data, tmp_path):
    # BLOCK #1: pending necking without labels.csv 现象_颈缩='否'/'无法判断' evidence must fail-closed
    for target_split in ("train", "curves"):
        src_copy = shutil.copytree(legacy, tmp_path / f"no_ev_{target_split}")
        tl_p = src_copy / target_split / "timeline_v2.json"
        tl = read(tl_p)
        tl["sources"][0]["necking_status"] = "pending"
        tl["sources"][0]["t_necking_start"] = None
        tl["sources"][0]["necking_site"] = None
        write(tl_p, tl)
        (src_copy / target_split / "labels.csv").write_text("id,现象_颈缩\n", encoding="utf-8")
        with pytest.raises(ValueError, match="missing labels.csv"):
            migrate(src_copy, tmp_path / f"out_no_ev_{target_split}")

    # BLOCK #2: unfractured has_necking must NOT copy authoritative_site; explicit distinct necking_site preserved
    src_b2 = shutil.copytree(legacy, tmp_path / "src_b2")
    ctl_p = src_b2 / "curves/timeline_v2.json"
    ctl = read(ctl_p)
    ctl["sources"][0].update(
        source_state="未断裂",
        authoritative_site="标距内",
        necking_status="has_necking",
        t_necking_start=0.0,
        necking_site=None,
    )
    write(ctl_p, ctl)
    ttl_p = src_b2 / "train/timeline_v2.json"
    ttl = read(ttl_p)
    ttl["sources"][0]["necking_site"] = "夹持根部"
    write(ttl_p, ttl)
    out_b2 = tmp_path / "out_b2"
    migrate(src_b2, out_b2)
    migrated_curve = read(out_b2 / "curves/timeline_v2.json")["sources"][0]
    assert migrated_curve["authoritative_site"] is None
    assert migrated_curve["necking_site"] == "无法判断"
    assert read(out_b2 / "train/timeline_v2.json")["sources"][0]["necking_site"] == "夹持根部"

    # BLOCK #3: reviewed range-fracture & uncertain sources require boundary_reviewed is True (6 cases)
    for case in ("range_fracture", "uncertain"):
        for boundary_val in ("missing", False, True):
            d = shutil.copytree(data, tmp_path / f"b3_{case}_{boundary_val}")
            vtl_p = d / "validation/timeline_v2.json"
            vtl = read(vtl_p)
            for s in vtl["sources"]:
                s.update(
                    qa_status="reviewed",
                    review_version=2,
                    anomaly_reviewed=True,
                    delamination_reviewed=True,
                    source_video_anomaly_unknown=False,
                    source_video_anomaly_unlocalized=False,
                    video_anomaly_unknown_spans=[],
                    boundary_reviewed=True,
                )
            s0 = vtl["sources"][0]
            if case == "range_fracture":
                s0.update(
                    source_state="发生断裂",
                    t_frac_pre=None,
                    t_frac_post=None,
                    fracture_frame_pre=None,
                    fracture_frame_post=None,
                    fracture_range_lower_sec=0.25,
                    fracture_range_upper_sec=0.5,
                )
            else:
                s0.update(
                    source_state="无法判断",
                    t_frac_pre=None,
                    t_frac_post=None,
                    fracture_frame_pre=None,
                    fracture_frame_post=None,
                    fracture_range_lower_sec=0.25,
                    fracture_range_upper_sec=None,
                    authoritative_mode=None,
                    authoritative_site=None,
                )
            if boundary_val == "missing":
                s0.pop("boundary_reviewed", None)
            else:
                s0["boundary_reviewed"] = boundary_val
            write(vtl_p, vtl)
            vm_p = d / "validation/manifest.json"
            vm = read(vm_p)
            vm["acceptance"] = dict(
                status="human_accepted",
                method="full_human_review",
                sampled_n=2,
                error_count=0,
                reviewed_at="2026-12-21T15:00:00Z",
                notes="ok",
            )
            write(vm_p, vm)
            refresh(d, "validation")
            if boundary_val is True:
                vd.validate_dataset(d)
            else:
                with pytest.raises(ValueError, match="boundary_reviewed"):
                    vd.validate_dataset(d)


def test_pr12_round2_regressions_duplicate_labels_gbk_and_missing_unknown_spans(legacy, data, tmp_path):
    # 1. Duplicate/conflicting ID rows in labels.csv must be rejected in BOTH row orders
    for order_name, rows in (("yes_then_no", "curve,是\ncurve,否\n"), ("no_then_yes", "curve,否\ncurve,是\n")):
        src_dup = shutil.copytree(legacy, tmp_path / f"dup_{order_name}")
        (src_dup / "curves/labels.csv").write_text("id,现象_颈缩\n" + rows, encoding="utf-8")
        with pytest.raises(ValueError, match="duplicate id in labels.csv"):
            migrate(src_dup, tmp_path / f"out_dup_{order_name}")

    # 2. Non-UTF8 (GBK) labels.csv passes & preserves exact bytes when no pending sources exist,
    #    but fails cleanly when a pending source requires parsing labels.csv
    gbk_bytes = "id,现象_颈缩\ncurve,是\n".encode("gbk")
    src_gbk_ok = shutil.copytree(legacy, tmp_path / "gbk_no_pending")
    ctl_p = src_gbk_ok / "curves/timeline_v2.json"
    ctl = read(ctl_p)
    ctl["sources"][0].update(necking_status="has_necking", t_necking_start=0.0, necking_site="标距内")
    write(ctl_p, ctl)
    (src_gbk_ok / "curves/labels.csv").write_bytes(gbk_bytes)
    out_gbk_ok = tmp_path / "out_gbk_no_pending"
    migrate(src_gbk_ok, out_gbk_ok)
    assert (out_gbk_ok / "curves/labels.csv").read_bytes() == gbk_bytes

    src_gbk_bad = shutil.copytree(legacy, tmp_path / "gbk_with_pending")
    (src_gbk_bad / "curves/labels.csv").write_bytes(gbk_bytes)
    with pytest.raises(UnicodeDecodeError):
        migrate(src_gbk_bad, tmp_path / "out_gbk_with_pending")

    # 3. Nit: reviewed record missing video_anomaly_unknown_spans key must be rejected
    d_miss = shutil.copytree(data, tmp_path / "miss_unknown_spans")
    vtl_p = d_miss / "validation/timeline_v2.json"
    vtl = read(vtl_p)
    for s in vtl["sources"]:
        s.update(
            qa_status="reviewed", review_version=2, anomaly_reviewed=True, delamination_reviewed=True,
            source_video_anomaly_unknown=False, source_video_anomaly_unlocalized=False,
            video_anomaly_unknown_spans=[], boundary_reviewed=True,
        )
    vtl["sources"][0].pop("video_anomaly_unknown_spans")
    write(vtl_p, vtl)
    vm_p = d_miss / "validation/manifest.json"
    vm = read(vm_p)
    vm["acceptance"] = dict(
        status="human_accepted", method="full_human_review", sampled_n=2, error_count=0,
        reviewed_at="2026-12-21T15:00:00Z", notes="ok",
    )
    write(vm_p, vm)
    refresh(d_miss, "validation")
    with pytest.raises(ValueError):
        vd.validate_dataset(d_miss)
