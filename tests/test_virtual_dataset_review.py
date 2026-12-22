import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from pipeline.dataset import review as rv, virtual_dataset as vd
from test_virtual_dataset_v2 import (data, legacy, package, probe_fallback, read, refresh, sha, snapshot, write)


def session(root, split="train", **kwargs):
    return rv.Review(root, split, state_file=root.parent / "审核 进度.json", **kwargs)


def test_buckets():
    materials = ["金属", "复材", "高分子", "其他(无机非)"]
    sources = {}
    for i in range(120):
        k = i % 8
        sources[str(i)] = dict(material_type=materials[k % 4], source_state="未断裂" if k == 0 else "发生断裂",
                               necking_status="has_necking" if k == 1 else "no_visible_necking",
                               video_anomaly_spans=[[0, 1]] if k == 2 else [], has_unclamped=k == 3,
                               has_delamination=k == 5, has_explosive_fracture=k == 6,
                               audit_flags=["visibility_during_anomaly_pending"] if k == 7 else [])
    sample = rv.build_queue(sources, 8)
    assert sample == rv.build_queue(dict(reversed(list(sources.items()))), 8, 42)
    assert sample != rv.build_queue(sources, 8, 43)
    assert len({rv.bucket(sources[i]) for i in sample}) == len(sample) == 8
    assert len(set(rv.build_queue(sources, 3))) == 3
    assert len(set(rv.build_queue(sources, 40))) == 40
    assert rv.build_queue(sources, 130) == rv.build_queue(sources) == sorted(sources)
    with pytest.raises(ValueError):
        rv.build_queue(sources, 0)


@contextmanager
def serve(r):
    with rv.make_server(r, 0) as server:
        assert server.server_address[0] == "127.0.0.1"
        thread = threading.Thread(target=server.serve_forever, args=(.02,))
        thread.start()

        def request(path, body=None, **headers):
            payload = None if body is None else json.dumps(body).encode()
            req = Request(f"http://127.0.0.1:{server.server_port}" + path, data=payload,
                          headers={"Content-Type": "application/json", **headers})
            with urlopen(req, timeout=5) as res:
                content = res.read()
                assert len(content) == int(res.headers["Content-Length"])
                return res, json.loads(content) if path.startswith("/api/") else content

        try:
            yield request
        finally:
            server.shutdown()
            thread.join()


def test_http_resume_range_and_finalize(data):
    video = data / "validation/videos/vval_a.mp4"
    if video.stat().st_size < 100:  # fixture fallback without ffmpeg
        video.write_bytes(b"x" * 256)
        manifest_path = data / "validation/manifest.json"
        doc = read(manifest_path)
        for m in doc["members"]:
            if m["id"] == "vval_a":
                m["bytes"] = 256
                m["sha256"] = sha(video)
        write(manifest_path, doc)
        top_path = data / "dataset_manifest.json"
        top = read(top_path)
        top["non_train_guard"]["by_split"]["validation"] = vd._guard(doc["members"])
        write(top_path, top)
        refresh(data, "validation")
    raw = video.read_bytes()
    before = snapshot(data)
    url = "/media/video/vval_a"
    r = session(data, "validation", sample_size=1)
    with serve(r) as request:
        assert "同期标签" in request("/")[1].decode()
        state = request("/api/state")[1]
        token = state["session_token"]
        assert isinstance(token, str) and len(token) == 32
        assert state["counts"]["pending"] == 2
        assert state["queue"][0]["pairs"][0]["control"] == "vval_b"
        assert state["queue"][0]["pts"] == [0, .25, .5]
        res, content = request(url, Range="bytes=0-99")
        assert res.status == 206 and content == raw[:100]
        assert res.headers["Content-Range"] == f"bytes 0-99/{len(raw)}"
        assert res.headers["Accept-Ranges"] == "bytes"
        assert request(url, Range="bytes=-20")[1] == raw[-20:]
        assert request(url, Range="bytes=10-")[1] == raw[10:]
        assert request(url, Range="bytes=0-1,4-6")[0].headers["Content-Type"].startswith("multipart/byteranges")
        assert request(url)[1] == raw
        with pytest.raises(HTTPError) as err:
            request(url, Range=f"bytes={len(raw)}-")
        assert err.value.code == 416
        for path in ["/media/unknown/vval_a", "/media/video/vtest_a", "/media/video/..%2Fmanifest.json",
                     "/media/sync/vval_a", "/media/plot/vval_a"]:
            with pytest.raises(HTTPError) as err:
                request(path)
            assert err.value.code == 404
        for item in [dict(session_token=token, source_id="xxx", decision="pass"),
                     dict(session_token=token, source_id="vval_a", decision="maybe"),
                     dict(session_token=token, source_id="vval_a", decision="issue", tags="bad")]:
            with pytest.raises(HTTPError) as err:
                request("/api/decision", item)
            assert err.value.code == 400
        with pytest.raises(HTTPError) as err:
            request("/api/decision", dict(source_id="vval_a", decision="pass"))
        assert err.value.code == 409
        request("/api/decision", dict(session_token=token, source_id="vval_a", decision="issue", tags=["标签不符"], note="核对"))
        assert snapshot(data) == before
    with serve(session(data, "validation")) as request:
        state2 = request("/api/state")[1]
        token2 = state2["session_token"]
        assert token2 != token
        row = state2["queue"][0]
        assert (row["decision"], row["note"], row["tags"]) == ("issue", "核对", ["标签不符"])
        with pytest.raises(HTTPError) as err:
            request("/api/finalize", dict(session_token=token2, target_status=rv.HUMAN))
        assert err.value.code == 400 and "vval_a" in json.load(err.value)["error"]
        for sid in r.queue:
            request("/api/decision", dict(session_token=token2, source_id=sid, decision="pass"))
        result = request("/api/finalize", dict(session_token=token2, target_status=rv.HUMAN, notes="全审"))[1]
        assert result["acceptance"]["notes"] == "全审" and result["validation"]["sources"] == 6
        assert request("/api/state")[1]["queue"][0]["timeline"]["qa_status"] == "reviewed"
    assert session(data, "validation").state()["counts"]["pass"] == 2


def test_media_and_symlink_escape(data):
    path = data / "curves/manifest.json"
    doc = read(path)
    doc["members"][0].update(plot="plots/图.png", sync="sync/同步.mp4")
    write(path, doc)
    refresh(data, "curves")
    with serve(session(data, "curves")) as request:
        assert request("/media/plot/curve")[1] == request("/media/sync/curve")[1] == b"extra"
        plot = data / "curves/plots/图.png"
        plot.rename(plot.with_suffix(".old"))
        plot.symlink_to(data / "dataset_manifest.json")
        with pytest.raises(HTTPError) as err:
            request("/media/plot/curve")
        assert err.value.code == 404


@pytest.mark.parametrize("split", ["train", "curves"])
def test_sampled(data, split):
    r = session(data, split)
    assert r.meta["sample_size"] == (40 if split == "train" else 16)
    with pytest.raises(ValueError, match="未审"):
        rv.finalize_acceptance(r, rv.SAMPLED)
    r.decide(r.queue[0], "issue")
    original = (r.base / rv.TIMELINE).read_bytes()
    a = rv.finalize_acceptance(r, rv.SAMPLED, "抽检")["acceptance"]
    assert a["status"] == rv.SAMPLED and a["method"] == "stratified_sampling"
    assert a["sampled_n"] == a["error_count"] == 1
    assert all(s in a["notes"] for s in ("抽检", "seed=42", "mode=stratified", r.queue[0]))
    assert a["reviewed_at"].endswith("+00:00") and (r.base / rv.TIMELINE).read_bytes() == original
    assert read(r.manifest)["acceptance"] == a
    assert read(r.top)["splits"][split]["manifest_sha256"] == sha(r.manifest)
    vd.validate_dataset(data)
    full = session(data, split, full=True)
    assert full.warning and full.meta["mode"] == "all"
    full.decide(full.queue[0], "pass")
    rv.finalize_acceptance(full, rv.HUMAN)
    vd.validate_dataset(data)
    with pytest.raises(ValueError, match="已完成"):
        rv.finalize_acceptance(full, rv.SAMPLED)


@pytest.mark.parametrize("split", ["validation", "test"])
def test_human_hardlinks(data, split):
    r = session(data, split)
    a, b = r.queue
    r.decide(a, "pass")
    with pytest.raises(ValueError, match=b):
        rv.finalize_acceptance(r, rv.HUMAN)
    r.decide(b, "issue")
    with pytest.raises(ValueError, match=b):
        rv.finalize_acceptance(r, rv.HUMAN)
    r.decide(b, "pass")
    with pytest.raises(ValueError, match="不支持"):
        rv.finalize_acceptance(r, rv.SAMPLED)
    timeline = r.base / rv.TIMELINE
    video = r.base / r.members[a]["video"]
    paths = [video, timeline, r.manifest, r.top]
    originals = {p: p.read_bytes() for p in paths}
    for p in paths:
        os.link(p, data.parent / p.name)
    acc = rv.finalize_acceptance(r, rv.HUMAN)["acceptance"]
    for p in paths:
        link = data.parent / p.name
        assert link.read_bytes() == originals[p]
        assert (os.stat(p).st_ino == os.stat(link).st_ino) == (p == video)
    assert acc["sampled_n"] == 2 and acc["error_count"] == 0 and acc["method"] == "full_human_review"
    assert read(r.top)["splits"][split]["manifest_sha256"] == sha(r.manifest)
    assert read(r.manifest)["files"][rv.TIMELINE] == sha(timeline)
    assert read(timeline)["qa_status"] == "reviewed"
    for s in read(timeline)["sources"]:
        assert s["qa_status"] == "reviewed" and s["review_version"] == 2
        assert s["anomaly_reviewed"] and s["boundary_reviewed"] and s["delamination_reviewed"]
        assert not s["source_video_anomaly_unknown"] and not s["source_video_anomaly_unlocalized"]
        assert s["video_anomaly_unknown_spans"] == []
    vd.validate_dataset(data)


def test_dirty_missing_and_rollback(data, monkeypatch):
    r = session(data)
    r.decide("aug", "pass")
    top = read(r.top)
    top["upstream"]["working_tree_dirty"] = True
    write(r.top, top)
    with pytest.raises(ValueError, match="干净主线"):
        rv.finalize_acceptance(r, rv.HUMAN)
    top["upstream"]["working_tree_dirty"] = False
    write(r.top, top)
    original = vd.validate_dataset
    before = {p: p.read_bytes() for p in (r.top, r.manifest, r.base / rv.TIMELINE, r.path)}

    def fail_after_write(root, **kwargs):
        if read(r.top)["splits"]["train"]["acceptance_status"] == rv.HUMAN:
            assert kwargs == {}
            raise ValueError("模拟校验失败")
        assert kwargs == dict(check_video_hashes=False, check_curves=False)
        return original(root, **kwargs)

    monkeypatch.setattr(vd, "validate_dataset", fail_after_write)
    with pytest.raises(ValueError, match="模拟校验失败"):
        rv.finalize_acceptance(r, rv.HUMAN)
    assert all(p.read_bytes() == old for p, old in before.items())
    assert r.state()["acceptance"] == vd.PREVIEW
    original(data)
    r.top.rename(data / "missing")
    with pytest.raises(FileNotFoundError):
        rv.finalize_acceptance(r, rv.HUMAN)


def test_resume_and_refresh(data):
    r = session(data)
    r.decide("aug", "pass")
    assert session(data, seed=7).warning
    with pytest.raises(ValueError, match="不匹配"):
        session(data, "test")
    with pytest.raises(ValueError, match="之外"):
        rv.Review(data, "train", state_file=data / "progress.json")
    path = r.base / rv.TIMELINE
    timeline = read(path)
    timeline["sources"][0].update(requires_anomaly_span=True, video_anomaly_spans=[], state_unjudgeable_spans=[])
    write(path, timeline)
    refresh(data)
    with pytest.raises(ValueError, match="刷新"):
        rv.finalize_acceptance(r, rv.HUMAN)
    new = session(data)
    assert new.warning and new.state()["counts"]["pending"] == 1
    new.decide("aug", "pass")
    before = snapshot(data)
    with pytest.raises(ValueError, match="缺少"):
        rv.finalize_acceptance(new, rv.HUMAN)
    assert before == snapshot(data)


def test_cli(data):
    r = session(data, full=True)
    cmd = [sys.executable, "-m", "pipeline.dataset.review", str(data), "--split", "train",
           "--state-file", str(r.path), "--all"]
    assert json.loads(subprocess.check_output(cmd + ["--show-queue"]))["mode"] == "all"
    assert subprocess.run(cmd + ["--finalize", rv.HUMAN], capture_output=True).returncode != 0
    r.decide("aug", "pass")
    result = json.loads(subprocess.check_output(cmd + ["--finalize", rv.HUMAN, "--notes", "测试"]))
    assert result["acceptance"]["notes"] == "测试"


def test_partial_replace_failure_rolls_back(data, monkeypatch):
    r = session(data)
    r.decide("aug", "pass")
    before = {p: p.read_bytes() for p in (r.top, r.manifest, r.base / rv.TIMELINE, r.path)}
    replace = os.replace

    def fail_top(src, dst):
        if dst == r.top:
            raise OSError("无法更新顶层清单")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_top)
    with pytest.raises(OSError, match="顶层清单"):
        rv.finalize_acceptance(r, rv.HUMAN)
    assert all(p.read_bytes() == old for p, old in before.items())
    vd.validate_dataset(data)


def test_cli_saved_sampling_parameters(data):
    r = session(data, seed=123, sample_size=1)
    r.decide("aug", "pass")
    cmd = [sys.executable, "-m", "pipeline.dataset.review", str(data), "--split", "train",
           "--state-file", str(r.path)]
    assert json.loads(subprocess.check_output(cmd + ["--show-queue"]))["sample_size"] == 1
    result = json.loads(subprocess.check_output(cmd + ["--finalize", rv.SAMPLED]))
    assert "seed=123" in result["acceptance"]["notes"]


def test_state_atomic_reset_and_default_path(data, tmp_path, monkeypatch):
    monkeypatch.setattr(vd, "ROOT", tmp_path)
    r = rv.Review(data, "train")
    assert r.path == tmp_path.resolve() / "_work/v2-review/fixture/train.json"
    r.decide("aug", "pass")
    saved = r.path.read_bytes()
    with monkeypatch.context() as patch:
        def fail_save(*_):
            raise OSError("保存失败")
        patch.setattr(os, "replace", fail_save)
        with pytest.raises(OSError, match="保存失败"):
            r.decide("aug", "issue")
        assert r.path.read_bytes() == saved and r.records["aug"]["decision"] == "pass"
        assert list(r.path.parent.iterdir()) == [r.path]
    r.decide("aug", "pending")
    assert rv.Review(data, "train").state()["counts"]["pending"] == 1
    with pytest.raises(ValueError, match="未审"):
        rv.finalize_acceptance(r, rv.SAMPLED)
    state = read(r.path)
    state["dataset_version"] = "another"
    write(r.path, state)
    with pytest.raises(ValueError, match="不匹配"):
        rv.Review(data, "train")


@pytest.mark.parametrize("target", [rv.SAMPLED, rv.HUMAN])
@pytest.mark.parametrize("tamper", ["video_bytes", "curve_missing", "curve_value"])
def test_finalize_rejects_tampered_media_or_curve_and_rolls_back(data, target, tamper):
    r = session(data, "curves", full=(target == rv.HUMAN))
    r.decide("curve", "pass")
    video = data / "curves/videos/curve.mp4"
    curve = data / "curves/curves/curve.csv"
    if tamper == "video_bytes":
        raw = video.read_bytes()
        video.write_bytes(bytes([raw[0] ^ 0xFF]) + raw[1:])
    elif tamper == "curve_missing":
        curve.unlink()
    else:
        old_text = curve.read_text(encoding="utf-8")
        lines = old_text.splitlines()
        cells = lines[-1].split(",")
        cells[-1] = "999.0"
        lines[-1] = ",".join(cells)
        new_text = "\n".join(lines) + "\n"
        assert new_text != old_text
        curve.write_text(new_text, encoding="utf-8")
    before = {p: p.read_bytes() for p in (r.top, r.manifest, r.base / rv.TIMELINE, r.path)}
    with pytest.raises(ValueError):
        rv.finalize_acceptance(r, target)
    assert all(p.read_bytes() == old for p, old in before.items())
    assert r.state()["acceptance"] == vd.PREVIEW


def test_stale_session_rejected_after_restart(data):
    r1 = session(data, "train", full=True)
    with rv.make_server(r1, 0) as s1:
        port = s1.server_port
        t1 = threading.Thread(target=s1.serve_forever, args=(.02,))
        t1.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as res:
                old_token = json.loads(res.read())["session_token"]
        finally:
            s1.shutdown()
            t1.join()

    # Mutate timeline label and refresh manifests, then restart on the exact same port.
    tl_path = data / "train" / rv.TIMELINE
    tl = read(tl_path)
    tl["sources"][0].update(has_unclamped=True, unclamped_start_sec=0)
    write(tl_path, tl)
    refresh(data, "train")
    before = {p: p.read_bytes() for p in (data / "dataset_manifest.json", data / "train/manifest.json", tl_path)}

    r2 = session(data, "train", full=True)
    with rv.make_server(r2, port) as s2:
        t2 = threading.Thread(target=s2.serve_forever, args=(.02,))
        t2.start()
        try:
            for endpoint, payload in [
                ("/api/decision", dict(session_token=old_token, source_id="aug", decision="pass")),
                ("/api/decision", dict(source_id="aug", decision="pass")),
                ("/api/finalize", dict(session_token=old_token, target_status=rv.HUMAN)),
                ("/api/finalize", dict(target_status=rv.HUMAN)),
            ]:
                req = Request(
                    f"http://127.0.0.1:{port}{endpoint}",
                    data=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json"},
                )
                with pytest.raises(HTTPError) as err:
                    urlopen(req, timeout=5)
                assert err.value.code == 409
        finally:
            s2.shutdown()
            t2.join()

    assert not r2.path.exists()
    assert all(p.read_bytes() == old for p, old in before.items())
    assert r2.state()["counts"]["pending"] == 1
