"""本地快看与签收 v2 虚拟拉伸数据包。"""
import argparse
import hashlib
import json
import os
import random
import re
import secrets
import sys
import threading
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

from . import virtual_dataset as vd

SIZES = {"train": 40, "curves": 16}
SAMPLED, HUMAN = "sampled_accepted", "human_accepted"
TIMELINE = "timeline_v2.json"


def bucket(s):
    aux = (s["necking_status"], bool(s["video_anomaly_spans"]) or s.get("requires_anomaly_span") is True,
           s["has_unclamped"], s["has_delamination"], s["has_explosive_fracture"])
    return s["material_type"], s["source_state"], aux, "visibility_during_anomaly_pending" in s["audit_flags"]


def build_queue(sources, sample_size=None, seed=42):
    ids = sorted(sources)
    if sample_size is None or sample_size >= len(ids):
        return ids
    if sample_size <= 0:
        raise ValueError("抽检数量必须大于零")
    rng = random.Random(seed)
    groups = defaultdict(list)
    rng.shuffle(ids)
    for sid in ids:
        groups[bucket(sources[sid])].append(sid)
    # When slots are scarce, first cover distinct materials, states and positive risks.
    risks = {(m, state, aux, flag): {m, state, aux[0]} | {i for i, x in enumerate((*aux[1:], flag)) if x}
             for m, state, aux, flag in groups}
    queue, covered = [], set()
    while len(queue) < sample_size:
        remaining = list(groups)
        rng.shuffle(remaining)
        while remaining and len(queue) < sample_size:
            key = max(remaining, key=lambda k: len(risks[k] - covered))
            covered.update(risks[key])
            remaining.remove(key)
            queue.append(groups[key].pop())
            if not groups[key]:
                del groups[key]
    return queue


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()


def atomic(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def validate(root):
    return vd.validate_dataset(root, check_video_hashes=False, check_curves=False)


class Review:
    def __init__(self, root, split, *, sample_size=None, seed=42, full=False, state_file=None):
        self.root, self.split = Path(root).resolve(), split
        self.rule = vd.load_contract()["splits"][split]
        self.version = validate(self.root)["dataset_version"]
        self.top = self.root / "dataset_manifest.json"
        info = vd._read(self.top)["splits"][split]
        self.base = vd._path(self.root, info["path"])
        self.manifest = self.base / "manifest.json"
        self.doc = vd._read(self.manifest)
        self.members = vd._index(self.doc["members"], "id")
        self.sources = vd._index(vd._read(self.base / TIMELINE)["sources"], "source_id")
        self.times = vd._timestamps(self.base / "timestamps.jsonl.gz")
        self.pairs = defaultdict(list)
        if "pairs.json" in self.doc["files"]:
            for pair in vd._read(self.base / "pairs.json"):
                for side in ("positive", "control"):
                    self.pairs[pair[side]].append(pair)
        if state_file is None:
            if self.version in (".", "..") or Path(self.version).name != self.version:
                raise ValueError("版本号不是有效目录名，请指定 --state-file")
            state_file = vd.ROOT / "_work/v2-review" / self.version / f"{split}.json"
        self.path = Path(state_file).resolve()
        if self.path.is_relative_to(self.root):
            raise ValueError("进度文件必须位于数据包之外")
        state = vd._read(self.path) if self.path.exists() else None
        if state is not None and (state["dataset_version"] != self.version or state["split"] != split):
            raise ValueError("进度文件的 dataset_version 或 split 不匹配，请另选 --state-file")
        if seed is None:  # Headless commands default to the saved queue.
            seed = state["seed"] if state else 42
            if state and not full and sample_size is None:
                full, sample_size = state["mode"] == "all", state["sample_size"]
        size = None if full or split not in SIZES else (SIZES[split] if sample_size is None else sample_size)
        self.queue = build_queue(self.sources, size, seed)
        self.meta = dict(dataset_version=self.version, split=split, manifest_sha256=info["manifest_sha256"],
                         mode="all" if size is None else "stratified", seed=seed, sample_size=size)
        self.records, self.warning = {}, ""
        if state is not None:
            changes = [k for k in self.meta if state[k] != self.meta[k]]
            for sid, record in state["records"].items():
                if sid in self.members and record["fingerprint"] == self.fingerprint(sid):
                    self.records[sid] = record
            if changes:
                self.warning = f"{', '.join(changes)} 已变化，保留 {len(self.records)} 条匹配记录，内容变化的条目请重审。"

    def fingerprint(self, sid, sources=None):
        return hashlib.sha256(encode([self.members[sid], (sources or self.sources)[sid], self.pairs[sid]])).hexdigest()

    def state(self):
        rows = [dict(source_id=i, member=self.members[i], timeline=self.sources[i], pairs=self.pairs[i],
                     pts=self.times[i]["timestamp_sec"], **self.records.get(i, {"decision": "pending"}))
                for i in self.queue]
        counts = Counter(row["decision"] for row in rows)
        return dict(**self.meta, warning=self.warning, acceptance=self.doc["acceptance"], total=len(self.members),
                    queue=rows, counts={k: counts[k] for k in ("pass", "issue", "pending")})

    def decide(self, source_id, decision, tags=None, note=""):
        if source_id not in self.queue or decision not in ("pass", "issue", "pending"):
            raise ValueError("无效的队列 ID 或审核决定")
        tags = [] if tags is None else tags
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags) or not isinstance(note, str):
            raise ValueError("标签必须为字符串列表，备注必须为文本")
        record = dict(decision=decision, tags=tags, note=note, fingerprint=self.fingerprint(source_id))
        records = {**self.records, source_id: record}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic(self.path, encode(dict(**self.meta, records=records)))
        self.records = records
        return record


def finalize_acceptance(r: Review, target_status, notes=""):
    top = vd._read(r.top)
    if top["upstream"]["working_tree_dirty"] is not False:
        raise ValueError("导出时工作树不干净，请先从干净主线重新导出")
    info = top["splits"][r.split]
    if target_status not in r.rule["formal_acceptance_statuses"] or not isinstance(notes, str):
        raise ValueError("此分区不支持该签收档位或备注无效")
    if info["acceptance_status"] == HUMAN:
        raise ValueError("该分区已完成人工签收")
    if (top["dataset_version"] != r.version or info["manifest_sha256"] != r.meta["manifest_sha256"]
            or vd._path(r.root, info["path"]) != r.base):
        raise ValueError("数据包已刷新，请重新启动审核")
    validate(r.root)
    human = target_status == HUMAN
    ids = list(r.members) if human else r.queue
    pending = [i for i in ids if r.records.get(i, {}).get("decision") not in ("pass", "issue")]
    issues = [i for i in ids if r.records.get(i, {}).get("decision") == "issue"]
    if not ids or pending or (human and issues):
        raise ValueError(f"无法签收，未审 {pending}，有问题 {issues}")
    if not human:
        notes += f"\nseed={r.meta['seed']} mode={r.meta['mode']} issue={json.dumps(issues, ensure_ascii=False)}"
    acceptance = dict(status=target_status, method="full_human_review" if human else "stratified_sampling",
                      sampled_n=len(ids), error_count=len(issues), reviewed_at=datetime.now(timezone.utc).isoformat(),
                      notes=notes.strip())
    doc = vd._read(r.manifest)
    doc["acceptance"] = acceptance
    timeline = vd._read(r.base / TIMELINE)
    if human:
        timeline["qa_status"] = "reviewed"
        for s in timeline["sources"]:
            if s.get("requires_anomaly_span") is True and not s["video_anomaly_spans"]:
                raise ValueError(f"{s['source_id']} 缺少必需的视频异常区间")
            s.update(qa_status="reviewed", review_version=2, anomaly_reviewed=True, boundary_reviewed=True,
                     source_video_anomaly_unknown=False, source_video_anomaly_unlocalized=False,
                     video_anomaly_unknown_spans=[])
            if s["is_composite"]:
                s["delamination_reviewed"] = True

    backups = {}
    def replace(path, value):
        original = path.read_bytes()
        atomic(path, encode(value))
        backups[path] = original

    try:
        if human:
            replace(r.base / TIMELINE, timeline)
            doc["files"][TIMELINE] = vd._sha(r.base / TIMELINE)
        replace(r.manifest, doc)
        info.update(acceptance_status=target_status, manifest_sha256=vd._sha(r.manifest))
        replace(r.top, top)
        result = vd.validate_dataset(r.root)
        meta = dict(r.meta, manifest_sha256=info["manifest_sha256"])
        sources = vd._index(timeline["sources"], "source_id")
        records = {i: dict(rec, fingerprint=r.fingerprint(i, sources))
                   for i, rec in r.records.items()}
        atomic(r.path, encode(dict(**meta, records=records)))
    except BaseException:
        for path, data in reversed(backups.items()):
            atomic(path, data)
        raise
    r.doc, r.sources, r.meta, r.records = doc, sources, meta, records
    return dict(acceptance=acceptance, validation=result)


def byte_ranges(header, size):
    if not header:
        return [(0, size - 1)]
    ranges = []
    if header.lower().startswith("bytes="):
        for part in header[6:].split(","):
            match = re.fullmatch(r"(\d*)-(\d*)", part.strip())
            if not match or not any(match.groups()):
                return []
            a, b = match.groups()
            start = int(a) if a else max(0, size - int(b))
            end = min(size - 1, int(b)) if a and b else size - 1
            if start <= end:
                ranges.append((start, end))
    return ranges


def make_server(review, port=8768):
    lock = threading.Lock()
    session_token = secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, obj, status=200):
            html = isinstance(obj, bytes)
            body = obj if html else json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                return self.reply(Path(__file__).with_name("review_ui.html").read_bytes())
            if path == "/api/state":
                with lock:
                    state = review.state()
                return self.reply(dict(state, session_token=session_token))
            match = re.fullmatch("/media/(video|sync|plot)/([^/]+)", path)
            if match:
                kind, sid = match.groups()
                try:
                    path = vd._path(review.base, review.members[unquote(sid)][kind])
                    if path.is_file():
                        return self.media(path, "image/png" if kind == "plot" else "video/mp4")
                except (KeyError, ValueError, FileNotFoundError):
                    pass
                except (BrokenPipeError, ConnectionResetError):
                    return
            self.send_error(404)

        do_HEAD = do_GET

        def media(self, path, mime):
            size = path.stat().st_size
            header = self.headers.get("Range")
            ranges = byte_ranges(header, size)
            self.send_response(416 if not ranges else 206 if header else 200)
            self.send_header("Accept-Ranges", "bytes")
            parts, tail = [], b""
            if not ranges:
                self.send_header("Content-Range", f"bytes */{size}")
            for start, end in ranges:
                cr = f"bytes {start}-{end}/{size}"
                prefix = b""
                if len(ranges) > 1:
                    prefix = f"--review\r\nContent-Type: {mime}\r\nContent-Range: {cr}\r\n\r\n".encode()
                    tail = b"\r\n--review--\r\n"
                    if parts:
                        prefix = b"\r\n" + prefix
                elif header:
                    self.send_header("Content-Range", cr)
                parts.append((prefix, start, end - start + 1))
            self.send_header("Content-Type", "multipart/byteranges; boundary=review" if tail else mime)
            self.send_header("Content-Length", str(sum(len(p) + n for p, _, n in parts) + len(tail)))
            self.end_headers()
            if self.command == "HEAD":
                return
            with path.open("rb") as stream:
                for prefix, start, n in parts:
                    self.wfile.write(prefix)
                    if n:
                        self.connection.sendfile(stream, offset=start, count=n)
                self.wfile.write(tail)

        def do_POST(self):
            path = urlsplit(self.path).path
            if path not in ("/api/decision", "/api/finalize"):
                return self.send_error(404)
            try:
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("请发送 JSON")
                length = int(self.headers.get("Content-Length", 0))
                body = vd._loads(self.rfile.read(max(0, length)))
                if not isinstance(body, dict):
                    raise ValueError("请求体必须为 JSON 对象")
                token = body.pop("session_token", None)
                if not isinstance(token, str) or not secrets.compare_digest(token, session_token):
                    return self.reply({"error": "页面会话已过期或服务已重启，请刷新页面后再操作"}, 409)
                with lock:
                    result = (review.decide(**body) if path == "/api/decision"
                              else finalize_acceptance(review, **body))
            except (ValueError, KeyError, TypeError, OSError, EOFError) as exc:
                return self.reply({"error": f"操作失败，{exc}"}, 400)
            self.reply(result)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("dataset_root")
    p.add_argument("--split", required=True, choices=vd.load_contract()["splits"])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--sample-size", type=int)
    mode.add_argument("--all", action="store_true")
    p.add_argument("--seed", type=int)
    p.add_argument("--state-file", type=Path)
    p.add_argument("--port", type=int, default=8768)
    p.add_argument("--no-browser", action="store_true")
    actions = p.add_mutually_exclusive_group()
    actions.add_argument("--show-queue", action="store_true")
    actions.add_argument("--finalize", choices=[SAMPLED, HUMAN])
    p.add_argument("--notes", default="")
    args = p.parse_args()
    try:
        if args.seed is None and not (args.finalize or args.show_queue):
            args.seed = 42
        r = Review(args.dataset_root, args.split, sample_size=args.sample_size, seed=args.seed,
                   full=args.all, state_file=args.state_file)
        if r.warning:
            print(r.warning, file=sys.stderr)
        if args.finalize or args.show_queue:
            result = finalize_acceptance(r, args.finalize, args.notes) if args.finalize else r.state()
            print(json.dumps(result, ensure_ascii=False))
            return
        with make_server(r, args.port) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(url, flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, OverflowError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
