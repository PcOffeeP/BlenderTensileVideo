import csv
import gzip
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


@contextmanager
def serve(r, port=0):
    with rv.make_server(r, port) as server:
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


def session(root, split="train", **kwargs):
    return rv.Review(root, split, state_dir=root.parent / "审核 台账", **kwargs)


def rows(path):
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture
def source(data):
    # Use real auxiliary formats in place of the migration fixture's opaque bytes.
    for split in ("train", "validation", "curves", "test"):
        base = data / split
        doc = read(base / "manifest.json")
        ids = [m["id"] for m in doc["members"]]
        if split == "curves":
            doc["members"][0].update(plot="plots/图.png", sync="sync/同步.mp4")
        if split == "train":
            doc["files"].pop("labels.csv")
            (base / "labels.csv").unlink()
        else:
            (base / "events.csv").write_bytes(rv.csv_bytes(["id", "事件"], [[i, "备注,1"] for i in ids]))
            (base / "metadata.jsonl").write_bytes(b"".join(rv.encode({"id": i}) for i in ids))
            header = rv.COLUMNS[::-1]
            entries = [dict(id=i, video_path="videos/"+i+".mp4", 标注备注="原备注",
                            现象_开裂="是" if idx == 0 else "否",
                            现象_伸长="否", 现象_断后脱夹="无法判断", 清晰度="保留原值")
                       for idx, i in enumerate(ids)]
            (base / "labels.csv").write_bytes(rv.csv_bytes(header, ([e.get(k, "") for k in header] for e in entries)))
        write(base / "manifest.json", doc)
        refresh(data, split)
    return data


def extend(root, split):
    base = root / split
    doc, tl = read(base / "manifest.json"), read(base / rv.TIMELINE)
    times = vd._timestamps(base / "timestamps.jsonl.gz")
    for m, s in list(zip(doc["members"], tl["sources"])):
        sid = m["id"] + "_new"
        file = f"videos/{sid}.mp4"
        (base / file).write_bytes((base / m["video"]).read_bytes() + b"extra")
        doc["members"].append(dict(m, id=sid, video=file, bytes=m["bytes"]+5, sha256=sha(base / file)))
        tl["sources"].append(dict(s, source_id=sid))
        times[sid] = dict(times[m["id"]], id=sid)
    with gzip.open(base / "timestamps.jsonl.gz", "wb") as f:
        f.writelines(rv.encode(t) for t in times.values())
    write(base / rv.TIMELINE, tl)
    top = read(root / rv.TOP)
    top["splits"][split]["sources"] = doc["sources"] = len(times)
    if split == "validation":
        top["non_train_guard"]["by_split"][split] = vd._guard(doc["members"])
        pairs = read(base / "pairs.json")
        pairs.append(dict(pairs[0], group_id="g2", positive="vval_a_new", control="vval_b_new"))
        write(base / "pairs.json", pairs)
        (base / "labels.csv").unlink()
        doc["files"].pop("labels.csv")
    write(root / rv.TOP, top)
    write(base / "manifest.json", doc)
    refresh(root, split)


def test_paths_and_full_queue(source, monkeypatch):
    root = source.rename(source.with_name("中文 包-v2"))
    monkeypatch.setattr(vd, "ROOT", root.parent)
    r = rv.Review(root, "validation")
    assert r.output_dir == root.with_name("中文 包-reviewed")
    assert r.state_dir == root.parent / "_work/v2-review/中文 包-reviewed"
    assert r.queue == ["vval_a", "vval_b"] and r.counts()["pending"] == 2
    for out in [root, root.parent, root / "inside"]:
        with pytest.raises(ValueError, match="互相包含"):
            session(root, output_dir=out)
    alias = root.with_name(root.name.upper())
    if alias.exists() and alias.samefile(root):
        with pytest.raises(ValueError, match="互相包含"):
            session(root, output_dir=alias / "临时")
    for path in [root, root / "ledger", r.output_dir / "ledger"]:
        with pytest.raises(ValueError, match="台账"):
            rv.Review(root, "train", state_dir=path)
    r.output_dir.mkdir()
    (r.output_dir / "validation").symlink_to(root / "validation")
    with pytest.raises(ValueError):
        r.decide("vval_a", "pass")
    assert not r.path.exists()


def test_live_files_retract_resume_and_curves(source):
    before = snapshot(source)
    r = session(source, "curves")
    assert r.output_dir.name == "copy-reviewed"
    media = ["videos/curve.mp4", "curves/curve.csv", "plots/图.png", "sync/同步.mp4"]
    r.decide("curve", "pass")
    assert all(os.path.samefile(r.base / f, r.dest / f) for f in media)
    assert not r.item("curve")["edited"]
    assert read(r.dest / rv.TIMELINE)["sources"][0]["qa_status"] == "reviewed"
    row, = rows(r.dest / "labels.csv")
    assert list(row) == rv.COLUMNS[::-1] and len(row) == 28
    assert [row[k] for k in ("现象_开裂", "现象_伸长", "现象_断后脱夹", "清晰度", "标注备注")] == [
        "是", "否", "无法判断", "保留原值", "人工审查通过"]
    assert row["断裂帧_前"] == row["断裂时间点"] == row["断裂模式"] == "无"
    r.decide("curve", "drop", drop_reason="画面失真", note="重做")
    assert all(not (r.dest / f).exists() for f in media)
    assert not rows(r.dest / "labels.csv") and not read(r.dest / rv.TIMELINE)["sources"]
    rejected = r.state_dir / "curves_rejected.csv"
    assert rows(rejected)[0]["drop_reason"] == "画面失真"
    r = session(source, "curves")
    assert r.item("curve")["note"] == "重做"
    with serve(r) as request:
        assert request("/media/plot/curve")[1] == request("/media/sync/curve")[1] == b"extra"
        assert request("/media/video/curve")[1] == (r.base / media[0]).read_bytes()
    r.decide("curve", "pass")
    assert not rows(rejected)
    assert rv.finalize_package(r)["validation"]["splits"] == {"curves": 1}
    r.decide("curve", "pending")
    assert r.statuses()["curves"] == "未封包"
    assert all(not (r.dest / f).exists() for f in media)
    assert before == snapshot(source)


def test_edits_and_normalization(source):
    before = snapshot(source)
    r = session(source)
    edits = dict(authoritative_mode="脆性断裂", authoritative_site="夹持根部", fracture_frame_pre=0,
                 fracture_frame_post=1, necking_site="标距外非根部", t_necking_start=0,
                 has_unclamped=True, unclamped_start_sec=.25, has_delamination=True,
                 delamination_start_sec=.25, has_explosive_fracture=None, note="核对，完成",
                 video_anomaly_spans=[[.5, .75], [0, .25]])
    r.decide("aug", "pass", edits)
    r = session(source)
    assert r.counts() == {"pass": 1, "drop": 0, "pending": 0, "edited": 1}
    s, = read(r.dest / rv.TIMELINE)["sources"]
    assert (s["t_frac_pre"], s["t_frac_post"], s["delamination_reviewed"]) == (0, .25, True)
    assert s["state_unjudgeable_spans"] == [[.5, .75]] and s["video_anomaly_spans"] == [[0, .25], [.5, .75]]
    row, = rows(r.dest / "labels.csv")
    assert list(row) == rv.COLUMNS
    assert [row[k] for k in ("断裂帧_前", "断裂帧_后", "断裂时间点", "断裂模式", "断裂位置", "异常_未夹紧",
                              "现象_界面分离", "异常_爆炸性断裂", "现象_颈缩", "异常_视频异常", "标注状态")] == [
        "0", "1", "0.25", "脆性断裂", "夹持根部", "是", "是", "无法判断", "是", "是", "已标注"]
    assert row["标注备注"].startswith("人工审查修改：")
    assert all(part in row["标注备注"] for part in (
        "断裂模式（韧性断裂→脆性断裂）", "断裂位置（标距内→夹持根部）", "断裂前帧（1→0）", "断裂后帧（2→1）", "。核对，完成",
    ))
    diffs = {d["field"]: (d["old_value"], d["new_value"]) for d in rows(r.state_dir / "train_label_edits.csv")}
    assert diffs["note"] == ("", "核对，完成") and diffs["fracture_frame_pre"] == ("1", "0")
    r.decide("aug", "pass", dict(source_state="未断裂", material_type="金属", necking_status="unjudgeable",
                                 video_anomaly_spans=[]))
    s = r.item("aug")["timeline"]
    assert not s["is_composite"] and not s["delamination_reviewed"] and not s["has_explosive_fracture"]
    assert all(s.get(k) is None for k in (*rv.FRAMES, *rv.TIMES, "necking_site", "authoritative_site", "t_frac_post"))
    assert s["state_unjudgeable_spans"] == [] and not s["requires_anomaly_span"]
    assert rows(r.dest / "labels.csv")[0]["材料类型"] == "金属"
    rv.finalize_package(r)
    assert read(r.dest / "manifest.json")["members"][0]["material_type"] == "金属"
    r.decide("aug", "pass", dict(fracture_frame_pre=None, fracture_frame_post=None,
                                 fracture_range_lower_sec=.25, fracture_range_upper_sec=.5))
    assert rows(r.dest / "labels.csv")[0]["断裂时间点"] == ""
    r.decide("aug", "pass", dict(source_state="无法判断", fracture_range_lower_sec=.25))
    assert r.item("aug")["timeline"]["fracture_frame_pre"] is None
    assert snapshot(source) == before


def test_incremental_and_pairs(source):
    for split in ["train", "validation"]:
        extend(source, split)
    before = snapshot(source)
    r = session(source)
    with pytest.raises(ValueError, match="至少"):
        rv.finalize_package(r)
    r.decide("aug_new", "pass")
    result = rv.finalize_package(r, "第一批")
    assert result["validation"] == vd.validate_dataset(r.output_dir)
    assert result["validation"]["splits"] == {"train": 1}
    assert "待审 1" in result["acceptance"]["notes"]
    assert read(r.output_dir / rv.TOP)["non_train_guard"] == r.top["non_train_guard"]
    r.decide("aug", "pass")
    assert [row["id"] for row in rows(r.dest / "labels.csv")] == r.queue
    rv.finalize_package(r)
    train = snapshot(r.dest)
    v = session(source, "validation")
    v.decide("vval_a_new", "pass")
    v.decide("vval_b_new", "drop")
    with pytest.raises(ValueError, match="配对残缺"):
        rv.finalize_package(v)
    v.decide("vval_a", "pass")
    v.decide("vval_b", "pass")
    extra = v.dest / "videos/stale.mp4"
    extra.write_bytes(b"stale")
    result = rv.finalize_package(v)
    assert not extra.exists() and result["kept_pairs"] == 1 and result["dropped_pairs"] == ["g2"]
    assert result["validation"]["splits"] == {"train": 2, "validation": 3}
    assert result["validation"] == vd.validate_dataset(v.output_dir)
    assert len(read(v.output_dir / rv.TOP)["splits"]) == 4
    assert set(vd._timestamps(v.dest / "timestamps.jsonl.gz")) == set(v.passed)
    assert snapshot(r.dest) == train and snapshot(source) == before
    assert session(source).statuses()["validation"] == "human_accepted"
def test_http_range_and_token(source):
    data = source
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
    r = session(data, "validation")
    with serve(r) as request:
        assert "核对与当场改标签" in request("/")[1].decode()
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
        addr = res.url.split("/media")[0]
        port = int(addr.rsplit(":", 1)[1])
        body = dict(source_id="vval_a", expected_revision=0, decision="pass")
        bad_edits = [dict(material_type="塑料"), dict(source_state=1), dict(necking_status="pending"),
                     dict(authoritative_mode=None), dict(authoritative_site="未知"), dict(necking_site=None),
                     dict(fracture_frame_pre=True), dict(fracture_frame_post=3), dict(fracture_frame_post=1),
                     dict(fracture_frame_pre=None), dict(t_necking_start=.5), dict(has_unclamped=True),
                     dict(has_delamination=1), dict(has_unclamped="否"), dict(has_explosive_fracture=0),
                     dict(has_delamination=True, delamination_start_sec=False),
                     dict(has_unclamped=True, unclamped_start_sec=.25),
                     dict(material_type="金属", has_delamination=None), dict(qa_status="reviewed"), dict(note=[]),
                     dict(source_state="未断裂", has_explosive_fracture=True),
                     dict(video_anomaly_spans=[[.1, .5]]), dict(video_anomaly_spans=[[0, .6]]),
                     dict(video_anomaly_spans=[[0, 1]]), dict(video_anomaly_spans=[[.5, .5]]),
                     dict(video_anomaly_spans=[[0, True]]), dict(video_anomaly_spans=[None])]
        for edits in bad_edits:
            with pytest.raises(HTTPError) as err:
                request("/api/decision", dict(body, session_token=token, edits=edits))
            assert err.value.code == 400 and "操作失败" in json.load(err.value)["error"]
        assert not r.path.exists() and not r.output_dir.exists()
        item = request("/api/decision", dict(body, session_token=token, note="已核对"))[1]["item"]
        assert item["edited"] and item["note"] == "已核对"
    with serve(session(data, "validation"), port) as request:
        new_token = request("/api/state")[1]["session_token"]
        assert new_token != token
        for path, payload in [("/api/decision", body), ("/api/finalize", {})]:
            for extra in ({}, {"session_token": token}):
                with pytest.raises(HTTPError) as err:
                    request(path, {**payload, **extra})
                assert err.value.code == 409
        request("/api/decision", dict(body, source_id="vval_b", session_token=new_token))
        result = request("/api/finalize", dict(session_token=new_token, notes="确认"))[1]
        assert result["validation"]["sources"] == 2 and result["kept_pairs"] == 1
    assert before == snapshot(data)


def test_fingerprint_changed_and_unchanged(source):
    r = session(source, "test")
    for i in r.queue:
        r.decide(i, "pass", note="已核对")
    p = r.base / "labels.csv"
    p.write_bytes(p.read_bytes().replace("原备注".encode(), "已变".encode(), 1))
    refresh(source, "test")
    new = session(source, "test")
    assert new.warning and new.item("vtest_a")["decision"] == "pending"
    assert new.item("vtest_b")["decision"] == "pass" and new.item("vtest_b")["note"] == "已核对"
    assert [row["id"] for row in rows(new.dest / "labels.csv")] == ["vtest_b"]
    assert not (new.dest / "videos/vtest_a.mp4").exists()
    assert not session(source, "test").warning


@pytest.mark.parametrize("tamper", ["video", "curve", "labels", "injected"])
def test_rollback_existing_output(source, tamper, monkeypatch):
    r = session(source, "curves")
    r.decide("curve", "pass")
    rv.finalize_package(r, "首次")
    r.decide("curve", "pass", note="再次")
    extra = r.dest / "videos/多余.mp4"
    extra.write_bytes(b"extra")
    if tamper == "injected":
        original = vd.validate_dataset

        def fail(root, **kwargs):
            if root == r.output_dir:
                assert not kwargs and not extra.exists()
                assert "重封" in read(r.dest / "manifest.json")["acceptance"]["notes"]
                raise ValueError("模拟最终检查失败")
            return original(root, **kwargs)
        monkeypatch.setattr(vd, "validate_dataset", fail)
    elif tamper == "labels":
        (r.dest / "labels.csv").write_bytes(b"wrong")
    else:
        file = r.base / r.members["curve"][tamper]
        file.write_bytes(file.read_bytes() + b"corrupt")
    before = snapshot(source.parent)
    with pytest.raises(ValueError):
        rv.finalize_package(r, "重封")
    assert snapshot(source.parent) == before


def test_io_failure_reverts_files_and_records(source, monkeypatch):
    r = session(source)
    r.decide("aug", "pass")
    before = snapshot(source.parent)
    replace = os.replace
    for target, action in [(r.path, lambda: r.decide("aug", "drop")),
                           (r.output_dir / rv.TOP, lambda: rv.finalize_package(r))]:
        def fail(src, dst):
            if dst == target:
                raise OSError("模拟写入失败")
            replace(src, dst)
        monkeypatch.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="模拟写入失败"):
            action()
        assert snapshot(source.parent) == before
        assert r.item("aug")["decision"] == "pass"


def test_dirty_and_cli(source):
    top = read(source / rv.TOP)
    top["upstream"]["working_tree_dirty"] = True
    write(source / rv.TOP, top)
    r = session(source)
    r.decide("aug", "pass")
    with pytest.raises(ValueError, match="工作树"):
        rv.finalize_package(r)
    cmd = [sys.executable, "-m", "pipeline.dataset.review", str(source), "--split", "train",
           "--state-dir", str(r.state_dir), "--output-dir", str(r.output_dir)]
    assert json.loads(subprocess.check_output(cmd + ["--show-status"]))["counts"]["pass"] == 1
    assert subprocess.run(cmd + ["--finalize"], capture_output=True).returncode != 0
    top["upstream"]["working_tree_dirty"] = False
    write(source / rv.TOP, top)
    result = json.loads(subprocess.check_output(cmd + ["--finalize", "--notes", "通过"]))
    assert result["acceptance"]["status"] == "human_accepted"


def test_media_escape_and_cross_device(source, monkeypatch):
    import errno
    r = session(source, "curves")
    def cross_device(*args):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(os, "link", cross_device)
    r.decide("curve", "pass")
    video = r.members["curve"]["video"]
    assert not os.path.samefile(r.base / video, r.dest / video)
    rv.finalize_package(r)
    plot = r.base / r.members["curve"]["plot"]
    plot.unlink()
    plot.symlink_to(source / rv.TOP)
    with serve(r) as request, pytest.raises(HTTPError) as err:
        request("/media/plot/curve")
    assert err.value.code == 404


def test_browser_numeric_roundtrip_and_audit_cleanup(source):
    path = source / "train" / rv.TIMELINE
    timeline = read(path)
    timeline["sources"][0]["audit_flags"] += ["delamination_unknown", "visibility_during_anomaly_pending"]
    write(path, timeline)
    refresh(source)
    r = session(source)
    # JS JSON.stringify serializes a zero PTS as 0 even if the original JSON used 0.0.
    edits = {k: r.sources["aug"].get(k) for k in rv.FIELDS}
    edits.update(t_necking_start=0, video_anomaly_spans=[[0, .25], [.25, .75]])
    assert not r.decide("aug", "pass", edits)["item"]["edited"]
    resumed = session(source)
    rv.finalize_package(resumed)
    assert resumed.item("aug")["timeline"]["audit_flags"] == ["simulated_fracture_boundary"]
    resumed.decide("aug", "pass", {"video_anomaly_spans": []})
    assert resumed.item("aug")["timeline"]["audit_flags"] == ["simulated_fracture_boundary"]
    rv.finalize_package(session(source))


def test_pair_criterion_conflict_excluded_or_rejected(source):
    extend(source, "validation")
    pairs_path = source / "validation/pairs.json"
    pairs = read(pairs_path)
    pairs[0]["criterion"] = "爆炸性断裂"
    pairs[1]["criterion"] = "爆炸性断裂"
    write(pairs_path, pairs)
    tl_path = source / "validation" / rv.TIMELINE
    tl = read(tl_path)
    for s in tl["sources"]:
        s["has_explosive_fracture"] = s["source_id"] in ("vval_a", "vval_a_new")
    write(tl_path, tl)
    refresh(source, "validation")

    r = session(source, "validation")
    # Turn positive vval_a into negative; only pair g1 is passed -> conflict rejects finalize.
    r.decide("vval_a", "pass", {"has_explosive_fracture": False})
    r.decide("vval_b", "pass", {"has_explosive_fracture": False})
    with pytest.raises(ValueError, match="判据冲突"):
        rv.finalize_package(r)

    # Also pass valid pair g2 -> g2 kept, conflicting g1 excluded and reported.
    r.decide("vval_a_new", "pass")
    r.decide("vval_b_new", "pass")
    res = rv.finalize_package(r)
    assert res["kept_pairs"] == 1
    assert res["conflicting_pairs"] == ["g1"]
    assert res["dropped_pairs"] == ["g1"]
    assert [p["group_id"] for p in read(r.dest / "pairs.json")] == ["g2"]
    assert vd.validate_dataset(r.output_dir) == res["validation"]


def test_intact_edit_clears_post_fracture_slip_in_csv_and_audit(source):
    p = source / "test/labels.csv"
    header, csv_rows = rv.read_csv(p)
    for row in csv_rows:
        if row["id"] == "vtest_a":
            row["现象_断后脱夹"] = "是"
    p.write_bytes(rv.csv_bytes(header, ([row[k] for k in header] for row in csv_rows)))
    refresh(source, "test")

    r = session(source, "test")
    r.decide("vtest_a", "pass", {"source_state": "未断裂"})
    r.decide("vtest_b", "pass")
    out_rows = {row["id"]: row for row in rows(r.dest / "labels.csv")}
    assert out_rows["vtest_a"]["断裂状态"] == "未断裂"
    assert out_rows["vtest_a"]["现象_断后脱夹"] == "否"
    assert out_rows["vtest_a"]["标注状态"] == "已标注"
    diffs = {(d["id"], d["field"]): (d["old_value"], d["new_value"])
             for d in rows(r.state_dir / "test_label_edits.csv")}
    assert diffs[("vtest_a", "现象_断后脱夹")] == ("是", "否")

    resumed = session(source, "test")
    assert resumed.item("vtest_a")["csv"]["现象_断后脱夹"] == "否"
    res = rv.finalize_package(resumed)
    assert vd.validate_dataset(r.output_dir) == res["validation"]


def test_severe_unjudgeable_spans_add_from_empty_and_validate(source):
    tl_path = source / "test" / rv.TIMELINE
    tl = read(tl_path)
    for s in tl["sources"]:
        if s["source_id"] == "vtest_a":
            s["video_anomaly_spans"] = [[.25, .75]]
            s["state_unjudgeable_spans"] = []
            s["t_necking_start"] = None
            s["necking_status"] = "no_visible_necking"
            s["necking_site"] = None
            s["audit_flags"] = ["simulated_fracture_boundary", "visibility_during_anomaly_pending"]
    write(tl_path, tl)
    refresh(source, "test")

    r = session(source, "test")
    # Uncovered severe span rejected.
    with pytest.raises(ValueError, match="完全覆盖"):
        r.decide("vtest_a", "pass", {"state_unjudgeable_spans": [[0, .5]]})
    # Onset inside severe span rejected.
    with pytest.raises(ValueError, match="无法判断区间"):
        r.decide("vtest_a", "pass", {"state_unjudgeable_spans": [[.25, .75]], "has_unclamped": True, "unclamped_start_sec": .25})
    # Add valid severe span from empty -> clears pending flag, persists across resume, passes full validation.
    r.decide("vtest_a", "pass", {"state_unjudgeable_spans": [[.25, .75]]})
    r.decide("vtest_b", "pass")
    s_out = r.item("vtest_a")["timeline"]
    assert s_out["state_unjudgeable_spans"] == [[.25, .75]]
    assert "visibility_during_anomaly_pending" not in s_out["audit_flags"]
    resumed = session(source, "test")
    assert resumed.item("vtest_a")["timeline"]["state_unjudgeable_spans"] == [[.25, .75]]
    res = rv.finalize_package(resumed)
    assert vd.validate_dataset(r.output_dir) == res["validation"]


def test_lan_access_key_cookie_auth_and_urls(source):
    r = session(source, "train")
    with rv.make_server(r, 0, host="127.0.0.1") as local_srv:
        assert local_srv.access_key is None
        assert rv.access_urls("127.0.0.1", local_srv.server_port, local_srv.access_key) == [
            f"http://127.0.0.1:{local_srv.server_port}/"
        ]

    with rv.make_server(r, 0, host="0.0.0.0") as lan_srv:
        key = lan_srv.access_key
        assert isinstance(key, str) and len(key) >= 16
        urls = rv.access_urls("0.0.0.0", lan_srv.server_port, key)
        assert urls[0] == f"http://127.0.0.1:{lan_srv.server_port}/?key={key}"
        assert all(f"/?key={key}" in u for u in urls)

        thread = threading.Thread(target=lan_srv.serve_forever, args=(.02,))
        thread.start()
        base = f"http://127.0.0.1:{lan_srv.server_port}"
        try:
            # Unauthenticated GET / POST / media must all return 401.
            for path, payload in [("/", None), ("/api/state", None), ("/media/video/aug", None),
                                  ("/?key=wrong", None), ("/api/decision", {"source_id": "aug", "decision": "pass"})]:
                req = Request(base + path,
                              data=None if payload is None else json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json"} if payload else {})
                with pytest.raises(HTTPError) as err:
                    urlopen(req, timeout=5)
                assert err.value.code == 401

            # Malformed or invalid Cookie headers must return 401, not 500.
            for bad_cookie in ("=broken", "review_key=wrong", "a b=c; review_key=wrong"):
                with pytest.raises(HTTPError) as err:
                    urlopen(Request(base + "/api/state", headers={"Cookie": bad_cookie}), timeout=5)
                assert err.value.code == 401

            # Valid GET /?key=<key> issues 302 redirect to / with HttpOnly SameSite=Lax cookie.
            import http.client
            conn = http.client.HTTPConnection("127.0.0.1", lan_srv.server_port, timeout=5)
            try:
                conn.request("GET", f"/?key={key}")
                resp = conn.getresponse()
                resp.read()
                assert resp.status == 302 and resp.getheader("Location") == "/"
                cookie_hdr = resp.getheader("Set-Cookie") or ""
                assert f"review_key={key}" in cookie_hdr and "HttpOnly" in cookie_hdr and "SameSite=Lax" in cookie_hdr
            finally:
                conn.close()

            # Requests with the issued cookie succeed across HTML, API, media Range and POST.
            cookie = f"review_key={key}"
            with urlopen(Request(base + "/", headers={"Cookie": cookie}), timeout=5) as res:
                assert "核对与当场改标签" in res.read().decode()
            with urlopen(Request(base + "/api/state", headers={"Cookie": cookie}), timeout=5) as res:
                st = json.loads(res.read())
            with urlopen(Request(base + "/media/video/aug", headers={"Cookie": cookie, "Range": "bytes=0-1"}), timeout=5) as res:
                assert res.status == 206 and len(res.read()) == 2
            post_req = Request(
                base + "/api/decision",
                data=json.dumps({"session_token": st["session_token"], "source_id": "aug", "expected_revision": 0, "decision": "pass"}).encode(),
                headers={"Content-Type": "application/json", "Cookie": cookie},
            )
            with urlopen(post_req, timeout=5) as res:
                assert json.loads(res.read())["counts"]["pass"] == 1
        finally:
            lan_srv.shutdown()
            thread.join()


def test_stale_client_revision_conflict_preserves_saved_edits(source):
    r = session(source, "train")
    with serve(r) as request:
        st_a = request("/api/state")[1]
        st_b = request("/api/state")[1]
        token = st_a["session_token"]
        rev0 = st_a["queue"][0]["revision"]
        assert rev0 == st_b["queue"][0]["revision"] == 0

        # Client A updates fracture frame and saves (revision 0 -> 1).
        res_a = request("/api/decision", dict(
            session_token=token, source_id="aug", expected_revision=rev0, decision="pass",
            edits=dict(fracture_frame_pre=0, fracture_frame_post=1), note="电脑端改帧",
        ))[1]
        assert res_a["item"]["revision"] == 1
        assert res_a["item"]["timeline"]["fracture_frame_post"] == 1

        before = snapshot(source.parent)
        # Client B submits with stale revision 0, omits expected_revision, or passes null -> 409, nothing overwritten.
        for bad_payload in [
            dict(session_token=token, source_id="aug", expected_revision=rev0, decision="pass",
                 edits=dict(fracture_frame_pre=1, fracture_frame_post=2), note="手机旧页备注"),
            dict(session_token=token, source_id="aug", decision="pass", note="缺少版本"),
            dict(session_token=token, source_id="aug", expected_revision=None, decision="pending"),
        ]:
            with pytest.raises(HTTPError) as err:
                request("/api/decision", bad_payload)
            assert err.value.code == 409

        assert snapshot(source.parent) == before
        assert read(r.dest / rv.TIMELINE)["sources"][0]["fracture_frame_post"] == 1
        assert rows(r.dest / "labels.csv")[0]["断裂帧_后"] == "1"
        assert rows(r.dest / "labels.csv")[0]["标注备注"].endswith("。电脑端改帧")


def test_auto_note_replaces_machine_note_and_never_duplicates(source):
    r = session(source, "validation")
    # 1. Pass without edits -> clears source auto note, writes "人工审查通过", edited remains False.
    r.decide("vval_a", "pass")
    assert r.item("vval_a")["edited"] is False
    assert r.item("vval_a")["note"] == ""
    assert r.item("vval_a")["final_note"] == "人工审查通过"
    assert rows(r.dest / "labels.csv")[0]["标注备注"] == "人工审查通过"

    # 2. Edit fracture mode -> auto generates Chinese summary, re-saving never duplicates prefix.
    r.decide("vval_a", "pass", {"authoritative_mode": "脆性断裂"})
    expected = "人工审查修改：断裂模式（韧性断裂→脆性断裂）"
    assert r.item("vval_a")["edited"] is True
    assert r.item("vval_a")["note"] == ""
    assert r.item("vval_a")["final_note"] == expected
    assert rows(r.dest / "labels.csv")[0]["标注备注"] == expected
    r.decide("vval_a", "pass", {"authoritative_mode": "脆性断裂"}, note="")
    assert rows(r.dest / "labels.csv")[0]["标注备注"] == expected

    # 3. Add optional user note -> appended after auto summary; reverting edits restores clean pass note.
    r.decide("vval_a", "pass", {"authoritative_mode": "脆性断裂"}, note="夹具微晃")
    assert rows(r.dest / "labels.csv")[0]["标注备注"] == expected + "。夹具微晃"
    r.decide("vval_a", "pass", {}, note="")
    assert r.item("vval_a")["edited"] is False
    assert rows(r.dest / "labels.csv")[0]["标注备注"] == "人工审查通过"


def test_legacy_progress_migration_preserves_edits_and_tamper_guard(source):
    # Case 1: Legacy sealed split -> read-only --show-status must NOT invalidate it, other splits can finalize,
    # and re-finalizing migrates labels.csv + progress + manifest atomically.
    r = session(source, "curves")
    r.decide("curve", "pass")
    rv.finalize_package(r)
    prog = read(r.path)
    prog["curve"].pop("note_mode", None)
    prog["curve"]["note"] = "原备注"
    prog["curve"]["edits"] = {}
    write(r.path, prog)
    legacy_rows = rows(r.dest / "labels.csv")
    legacy_rows[0]["标注备注"] = "原备注"
    (r.dest / "labels.csv").write_bytes(rv.csv_bytes(r.header, ([row[k] for k in r.header] for row in legacy_rows)))
    # Re-seal manifest with legacy labels.csv digest to mirror a real 211ba97 sealed package.
    mdoc = read(r.dest / "manifest.json")
    mdoc["files"]["labels.csv"] = sha(r.dest / "labels.csv")
    write(r.dest / "manifest.json", mdoc)
    top = read(r.output_dir / rv.TOP)
    top["splits"]["curves"]["manifest_sha256"] = sha(r.dest / "manifest.json")
    write(r.output_dir / rv.TOP, top)
    vd.validate_dataset(r.output_dir)
    before_sealed = snapshot(r.output_dir)

    # Read-only status query must not mutate the sealed package or invalidate validation.
    cmd = [sys.executable, "-m", "pipeline.dataset.review", str(source), "--split", "curves",
           "--state-dir", str(r.state_dir), "--output-dir", str(r.output_dir), "--show-status"]
    st = json.loads(subprocess.check_output(cmd))
    assert st["splits"]["curves"] == "human_accepted"
    assert snapshot(r.output_dir) == before_sealed
    vd.validate_dataset(r.output_dir)

    # Another split (validation) can still be reviewed and finalized cleanly alongside the legacy sealed curves split.
    rv_val = session(source, "validation")
    rv_val.decide("vval_a", "pass", {"authoritative_mode": "脆性断裂"}, note="手写说明")
    rv_val.decide("vval_b", "pass")
    assert rv.finalize_package(rv_val)["validation"]["splits"] == {"validation": 2, "curves": 1}

    # Reopen legacy curves split: in-memory note is clean "", direct finalize upgrades CSV + manifest + progress cleanly.
    reopened = session(source, "curves")
    assert reopened.item("curve")["note"] == ""
    assert reopened.item("curve")["edited"] is False
    assert reopened.item("curve")["final_note"] == "人工审查通过"
    res = rv.finalize_package(reopened)
    assert res["validation"]["splits"] == {"validation": 2, "curves": 1}
    assert rows(reopened.dest / "labels.csv")[0]["标注备注"] == "人工审查通过"
    assert read(reopened.path)["curve"]["note"] == ""
    # Re-pressing A with UI note value ("") does not append source machine note.
    reopened.decide("curve", "pass", note=reopened.item("curve")["note"])
    assert reopened.item("curve")["edited"] is False
    assert rows(reopened.dest / "labels.csv")[0]["标注备注"] == "人工审查通过"
    assert not rows(reopened.state_dir / "curves_label_edits.csv")
    assert session(source, "curves").item("curve")["note"] == ""

    # Case 2: Real legacy pass (without note_mode) WITH manual note & label edit -> keeps both across migration and restart.
    r2 = session(source, "train")
    r2.decide("aug", "pass", {"authoritative_mode": "脆性断裂"}, note="手写说明")
    prog2 = read(r2.path)
    prog2["aug"].pop("note_mode", None)
    write(r2.path, prog2)
    lrows2 = rows(r2.dest / "labels.csv")
    lrows2[0]["标注备注"] = "手写说明"
    (r2.dest / "labels.csv").write_bytes(rv.csv_bytes(r2.header, ([row[k] for k in r2.header] for row in lrows2)))
    reopened2 = session(source, "train")
    assert reopened2.item("aug")["note"] == "手写说明"
    rv.finalize_package(reopened2)
    assert rows(reopened2.dest / "labels.csv")[0]["标注备注"] == "人工审查修改：断裂模式（韧性断裂→脆性断裂）。手写说明"
    assert read(reopened2.path)["aug"]["note_mode"] == "auto"
    assert session(source, "train").item("aug")["note"] == "手写说明"

    # Case 2b: After new-format save/migration, reverting CSV note back to source note or empty MUST fail finalize without overwrite.
    for split_name, sid, revert_note in [("curves", "curve", "原备注"), ("train", "aug", "")]:
        dest_csv = r.output_dir / split_name / "labels.csv"
        cur_rows = rows(dest_csv)
        cur_rows[0]["标注备注"] = revert_note
        reverted_bytes = rv.csv_bytes(session(source, split_name).header, ([row[k] for k in session(source, split_name).header] for row in cur_rows))
        dest_csv.write_bytes(reverted_bytes)
        reopened_new = session(source, split_name)
        assert not reopened_new._legacy_notes
        with pytest.raises(ValueError, match="labels.csv 与审核记录不符"):
            rv.finalize_package(reopened_new)
        assert dest_csv.read_bytes() == reverted_bytes
        # Restore valid CSV so subsequent splits validate cleanly.
        reopened_new.decide(sid, "pass")
        rv.finalize_package(reopened_new)

    # Case 3: Externally tampered timeline_v2.json OR labels.csv must NOT be overwritten on resume and still fails finalize.
    r3 = session(source, "test")
    r3.decide("vtest_a", "pass")
    r3.decide("vtest_b", "pass")
    prog3 = read(r3.path)
    for sid in ("vtest_a", "vtest_b"):
        prog3[sid].pop("note_mode", None)
        prog3[sid]["note"] = "原备注"
        prog3[sid]["edits"] = {}
    write(r3.path, prog3)
    lrows3 = rows(r3.dest / "labels.csv")
    for row in lrows3:
        row["标注备注"] = "原备注"
    (r3.dest / "labels.csv").write_bytes(rv.csv_bytes(r3.header, ([row[k] for k in r3.header] for row in lrows3)))
    tl_path = r3.dest / rv.TIMELINE
    tampered_tl = read(tl_path)
    tampered_tl["sources"][0].update(has_unclamped=True, unclamped_start_sec=0.0)
    write(tl_path, tampered_tl)
    tampered_tl_bytes = tl_path.read_bytes()

    reopened3 = session(source, "test")
    assert tl_path.read_bytes() == tampered_tl_bytes
    with pytest.raises(ValueError, match="timeline_v2.json 与审核记录不符"):
        rv.finalize_package(reopened3)
    assert tl_path.read_bytes() == tampered_tl_bytes

    # Also verify tampered labels.csv is rejected without overwrite.
    (r3.dest / "labels.csv").write_bytes(b"externally tampered")
    reopened4 = session(source, "test")
    assert (reopened4.dest / "labels.csv").read_bytes() == b"externally tampered"
    with pytest.raises(ValueError, match="labels.csv 与审核记录不符"):
        rv.finalize_package(reopened4)






def test_auxiliary_subset_and_real_edit_of_onset(source):
    r = session(source, "validation")
    for i in r.queue:
        r.decide(i, "pass", {"t_necking_start": .25, "video_anomaly_spans": []})
    assert rows(r.state_dir / "validation_label_edits.csv")[0]["id"] == r.queue[0]
    rv.finalize_package(r)
    assert [row["id"] for row in rows(r.dest / "events.csv")] == r.queue
    assert [json.loads(line)["id"] for line in (r.dest / "metadata.jsonl").read_text().splitlines()] == r.queue
    subset = dict(rv.auxiliary_files(r.base, {r.queue[1]}))
    assert r.queue[0].encode() not in subset["events.csv"] and r.queue[0].encode() not in subset["metadata.jsonl"]
    assert json.loads(subset["metadata.jsonl"])["id"] == r.queue[1]
