"""逐条审核 v2 虚拟拉伸视频，在独立目录实时生成已通过的子集。"""
import argparse
import csv
import gzip
import hashlib
import io
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import webbrowser
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import parse_qs, unquote, urlsplit

from . import virtual_dataset as vd

TIMELINE = "timeline_v2.json"
TOP = "dataset_manifest.json"
VOCAB = vd.load_contract()["vocabularies"]
COLUMNS = ("id video_path 断裂时间点 断裂模式 材料类型 清晰度 断裂位置 断裂帧数 视频时长 视频帧率 视频总帧数 "
           "has_fracture is_abnormal 标注状态 断裂帧_前 断裂帧_后 标注备注 断裂状态 异常_未夹紧 异常_视频异常 "
           "异常_爆炸性断裂 现象_伸长 现象_颈缩 现象_开裂 现象_界面分离 断裂时间范围_下界 断裂时间范围_上界 现象_断后脱夹").split()
CHOICES = dict(material_type="materials", source_state="source_states", authoritative_mode="fracture_modes",
               authoritative_site="fracture_sites", necking_status="necking_statuses", necking_site="fracture_sites")
BOOLS = ("has_unclamped", "has_delamination", "has_explosive_fracture")
FRAMES = ("fracture_frame_pre", "fracture_frame_post")
TIMES = ("fracture_range_lower_sec", "fracture_range_upper_sec", "t_necking_start",
         "unclamped_start_sec", "delamination_start_sec")
FIELDS = (*CHOICES, *BOOLS, *FRAMES, *TIMES, "video_anomaly_spans", "state_unjudgeable_spans")
MEDIA = {"video": "videos", "curve": "curves", "plot": "plots", "sync": "sync"}
FIELD_LABELS = {
    "material_type": "材料类型", "source_state": "断裂状态", "authoritative_mode": "断裂模式",
    "authoritative_site": "断裂位置", "fracture_frame_pre": "断裂前帧", "fracture_frame_post": "断裂后帧",
    "fracture_range_lower_sec": "断裂范围下界", "fracture_range_upper_sec": "断裂范围上界",
    "necking_status": "颈缩", "necking_site": "颈缩位置", "t_necking_start": "颈缩起点",
    "has_unclamped": "未夹紧", "unclamped_start_sec": "未夹紧起点", "has_delamination": "界面分离",
    "delamination_start_sec": "界面分离起点", "has_explosive_fracture": "爆炸性断裂",
    "video_anomaly_spans": "视频异常区间", "state_unjudgeable_spans": "异常不可判区间",
    "现象_断后脱夹": "断后脱夹",
}


def _fmt_value(key, val):
    if key == "necking_status":
        return {"has_necking": "有颈缩", "no_visible_necking": "无可见颈缩", "unjudgeable": "无法判断"}.get(val, str(val))
    if key in BOOLS:
        return {True: "是", False: "否", None: "无法判断"}[val]
    if val is None:
        return "无"
    if key in ("video_anomaly_spans", "state_unjudgeable_spans"):
        return "无" if not val else ",".join(f"[{a},{b})" for a, b in val)
    if key in TIMES:
        return f"{val}s"
    return str(val)


def format_review_note(label_diffs, user_note=""):
    parts = [f"{FIELD_LABELS[k]}（{_fmt_value(k, old)}→{_fmt_value(k, new)}）"
             for k, old, new in label_diffs if k in FIELD_LABELS]
    base = ("人工审查修改：" + "；".join(parts)) if parts else "人工审查通过"
    extra = user_note.strip()
    return f"{base}。{extra}" if extra else base


class ConflictError(ValueError):
    """条目版本与当前服务端状态冲突。"""


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n").encode()


def csv_bytes(header, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        header, rows = reader.fieldnames or [], list(reader)
    if len(set(header)) != len(header) or any(None in r or None in r.values() for r in rows):
        raise ValueError(f"{path.name} 存在重复列或行列数不匹配")
    return header, rows


def _validate_spans(spans, pts, duration, label):
    if not isinstance(spans, list):
        raise ValueError(f"{label}必须为列表")
    for span in spans:
        if not isinstance(span, list) or len(span) != 2 or not all(map(vd._finite, span)):
            raise ValueError(f"{label}须由两个有限数值组成")
        a, b = span
        if not (0 <= a < b <= duration and a in pts and (b in pts or math.isclose(b, duration, abs_tol=1e-9))):
            raise ValueError(f"{label}起止须按帧对齐，起点早于终点，终点可取片尾")
    return sorted(spans)


def _spans_covered(inner, outer):
    for start, stop in inner:
        cur = start
        for left, right in sorted(outer):
            if left <= cur:
                cur = max(cur, right)
        if cur < stop:
            return False
    return True


def pair_matches_criterion(pair, passed):
    pos_s, pos_row, _ = passed[pair["positive"]]
    ctl_s, ctl_row, _ = passed[pair["control"]]
    cr = pair["criterion"]
    if cr == "爆炸性断裂":
        return pos_s["has_explosive_fracture"] is True and ctl_s["has_explosive_fracture"] is False
    if cr == "未夹紧":
        return pos_s["has_unclamped"] is True and ctl_s["has_unclamped"] is False
    if cr == "界面分离":
        return pos_s["has_delamination"] is True and ctl_s["has_delamination"] is False
    if cr == "视频异常":
        return bool(pos_s["video_anomaly_spans"]) and not ctl_s["video_anomaly_spans"]
    if cr == "局部开裂":
        pa, pb = pos_row.get("现象_开裂", ""), ctl_row.get("现象_开裂", "")
        if not pa and not pb:
            return True
        return pa == "是" and pb == "否"
    return False


def apply_label_edits(source_entry, csv_row, member, pts, edits):
    if not isinstance(edits, dict) or edits.keys() - {*FIELDS, "note"}:
        raise ValueError("修改内容必须为对象，且只能包含允许编辑的标签")
    user_note = edits.get("note", "")
    if not isinstance(user_note, str):
        raise ValueError("标注备注必须为文本")
    user_note = user_note.strip()
    s = {**source_entry, **{k: v for k, v in edits.items() if k != "note"}}
    for key, vocab in CHOICES.items():
        if s[key] is None and key in ("authoritative_mode", "authoritative_site", "necking_site"):
            continue
        if s[key] not in VOCAB[vocab]:
            raise ValueError(f"{key} 不在允许的词表内")
    for key in BOOLS:
        if s[key] is not None and type(s[key]) is not bool:
            raise ValueError(f"{key} 只能为是、否或无法判断")
    for key in TIMES:
        t = s.get(key)
        if t is not None and (not vd._finite(t) or t not in pts):
            raise ValueError(f"{key} 必须取自视频帧时间戳")
    pre, post = (s.get(k) for k in FRAMES)
    if any(i is not None and (type(i) is not int or not 0 <= i < len(pts)) for i in (pre, post)):
        raise ValueError("断裂帧必须为视频范围内的整数")
    low, high = (s.get(k) for k in TIMES[:2])
    state = s["source_state"]
    intact = state == "未断裂"
    if state == "发生断裂":
        if not s["authoritative_mode"] or not s["authoritative_site"]:
            raise ValueError("发生断裂时请选择断裂模式和位置")
        if pre is not None or post is not None:
            if pre is None or post is None or pre >= post:
                raise ValueError("断裂前帧必须早于后帧，且需同时填写")
            s.update(t_frac_pre=pts[pre], t_frac_post=pts[post])
            low = high = None
        elif low is None or high is None or low >= high:
            raise ValueError("请提供断裂前后帧或有效的断裂时间范围")
        else:
            s.update(t_frac_pre=None, t_frac_post=None)
    else:
        s.update(fracture_frame_pre=None, fracture_frame_post=None, t_frac_pre=None, t_frac_post=None)
        high = None
        if intact:
            if edits.get("has_explosive_fracture") is True:
                raise ValueError("未断裂不能标为爆炸性断裂")
            low = None
            s.update(authoritative_mode=None, authoritative_site=None, has_explosive_fracture=False)
    s.update(fracture_range_lower_sec=low, fracture_range_upper_sec=high)
    s["is_composite"] = s["material_type"] == "复材"
    if not s["is_composite"]:
        if edits.get("has_delamination", False) is not False:
            raise ValueError("仅复材可标为界面分离或无法判断")
        s["has_delamination"] = False
    if s["necking_status"] == "has_necking":
        limit = s["t_frac_pre"] if s["t_frac_pre"] is not None else low
        if not s["necking_site"] or s.get("t_necking_start") is None:
            raise ValueError("请填写颈缩位置和起点")
        if not intact and (limit is None or s["t_necking_start"] > limit):
            raise ValueError("颈缩起点不能晚于断裂前帧或范围下界，请核对边界")
    else:
        s.update(necking_site=None, t_necking_start=None)
    for flag, key, label in zip(BOOLS[:2], TIMES[3:], ("未夹紧", "界面分离")):
        if s[flag] is True and s.get(key) is None:
            raise ValueError(f"请填写{label}起点")
        if not s[flag]:
            s[key] = None
    duration = s["duration_sec"]
    spans = _validate_spans(s["video_anomaly_spans"], pts, duration, "视频异常区间")
    s["video_anomaly_spans"] = spans
    if "state_unjudgeable_spans" in edits:
        severe = _validate_spans(s["state_unjudgeable_spans"], pts, duration, "状态无法判断区间")
        if not _spans_covered(severe, spans):
            raise ValueError("状态无法判断区间必须被视频异常区间完全覆盖")
    elif spans == source_entry["video_anomaly_spans"]:
        severe = source_entry["state_unjudgeable_spans"]
    else:
        severe = sorted([max(a, c), min(b, d)] for a, b in s["state_unjudgeable_spans"]
                        for c, d in spans if max(a, c) < min(b, d))
    if any(s.get(k) is not None and a <= s[k] < b for a, b in severe for k in TIMES[2:]):
        raise ValueError("事件起点不能落入状态无法判断区间")
    s.update(state_unjudgeable_spans=severe, qa_status="reviewed", review_version=2,
             anomaly_reviewed=True, boundary_reviewed=True, delamination_reviewed=s["is_composite"],
             source_video_anomaly_unknown=False, source_video_anomaly_unlocalized=False,
             video_anomaly_unknown_spans=[], requires_anomaly_span=bool(spans))
    s["audit_flags"] = [f for f in s["audit_flags"] if not (
        f == "visibility_during_anomaly_pending" or
        (f == "delamination_unknown" and s["has_delamination"] is not None))]
    tri = {True: "是", False: "否", None: "无法判断"}
    neck = dict(has_necking="是", no_visible_necking="否", unjudgeable="无法判断")
    row = dict.fromkeys(COLUMNS, "")
    row.update(id=member["id"], video_path=member["video"], 清晰度=f"{member['width']}×{member['height']}",
               视频时长=duration, 视频帧率=member["fps"], 视频总帧数=member["frames"])
    row.update(csv_row)
    row.update(材料类型=s["material_type"], 断裂状态=state, 标注状态="已标注",
               断裂时间范围_下界=low, 断裂时间范围_上界=high, 现象_颈缩=neck[s["necking_status"]],
               异常_未夹紧=tri[s["has_unclamped"]], 异常_视频异常=tri[bool(spans)],
               异常_爆炸性断裂=tri[s["has_explosive_fracture"]], 现象_界面分离=tri[s["has_delamination"]])
    if intact and (row.get("现象_断后脱夹") == "是" or (
            source_entry["source_state"] != "未断裂" and row.get("现象_断后脱夹") not in ("", "否"))):
        row["现象_断后脱夹"] = "否"
    for col, key in zip(("断裂模式", "断裂位置", "断裂帧_前", "断裂帧_后", "断裂时间点"),
                        ("authoritative_mode", "authoritative_site", *FRAMES, "t_frac_post")):
        row[col] = "无" if intact else s.get(key)
    diff = [(k, source_entry.get(k), s.get(k)) for k in (*FIELDS, "is_composite", "t_frac_pre", "t_frac_post")
            if source_entry.get(k) != s.get(k)]
    if "现象_断后脱夹" in csv_row and row.get("现象_断后脱夹", "") != csv_row.get("现象_断后脱夹", ""):
        diff.append(("现象_断后脱夹", csv_row.get("现象_断后脱夹", ""), row["现象_断后脱夹"]))
    row["标注备注"] = format_review_note(diff, user_note)
    if user_note:
        diff.append(("note", "", user_note))
    return s, row, diff


def validate(root):
    return vd.validate_dataset(root, check_video_hashes=False, check_curves=False)


def target(base, rel):
    path = vd._path(base, str(rel))
    if path != base / rel:
        raise ValueError(f"输出路径不能经过符号链接，{rel}")
    return path


def inside(path, base):
    # macOS 上目录可能仅大小写不同，resolve() 不一定会统一拼写。
    return path.is_relative_to(base) or (base.exists() and any(
        p.exists() and p.samefile(base) for p in (path, *path.parents)))


@contextmanager
def transaction():
    """每个目标目录就地备份和替换，失败时逆序撤销，包括媒体增删。"""
    with ExitStack() as temps, ExitStack() as undo:
        backups = {}

        def change(path, data=None, *, link=None):
            if not path.parent.exists():
                missing = []
                parent = path.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for directory in reversed(missing):
                    directory.mkdir()
                    undo.callback(directory.rmdir)
            if link is not None:
                if path.exists():
                    if not os.path.samefile(path, link) and vd._sha(path) != vd._sha(link):
                        raise ValueError(f"输出媒体与源文件不一致，{path}")
                    return
                undo.callback(path.unlink, missing_ok=True)
                vd._link(link, path)
                return
            if path.exists():
                if path.parent not in backups:
                    backups[path.parent] = Path(temps.enter_context(TemporaryDirectory(dir=path.parent)))
                backup = backups[path.parent] / path.name
                vd._link(path, backup)
            else:
                backup = None
            if data is None:
                path.unlink()
            else:
                with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                    try:
                        tmp.write(data)
                        tmp.close()
                        os.replace(tmp.name, path)
                    finally:
                        Path(tmp.name).unlink(missing_ok=True)
            if backup:
                undo.callback(os.replace, backup, path)
            else:
                undo.callback(path.unlink, missing_ok=True)

        yield change
        undo.pop_all()


class Review:
    def __init__(self, root, split, *, output_dir=None, state_dir=None):
        self.root, self.split = Path(root).resolve(), split
        self.rule = vd.load_contract()["splits"][split]
        default = self.root.with_name(self.root.name.removesuffix("-v2") + "-reviewed")
        self.output_dir = Path(output_dir or default).resolve()
        self.state_dir = Path(state_dir or vd.ROOT / "_work/v2-review" / self.output_dir.name).resolve()
        if inside(self.root, self.output_dir) or inside(self.output_dir, self.root):
            raise ValueError("源包、输出包不能相同或互相包含")
        if any(inside(self.state_dir, p) for p in (self.root, self.output_dir)):
            raise ValueError("台账必须位于源包和输出包之外")
        self.dest = target(self.output_dir, split)
        self.path = target(self.state_dir, split + "_progress.json")
        self.version = validate(self.root)["dataset_version"]
        self.top = vd._read(self.root / TOP)
        self.base = vd._path(self.root, self.top["splits"][split]["path"])
        self.doc = vd._read(self.base / "manifest.json")
        self.members = vd._index(self.doc["members"], "id")
        self.queue = list(self.members)
        self.timeline = vd._read(self.base / TIMELINE)
        self.sources = vd._index(self.timeline["sources"], "source_id")
        self.times = vd._timestamps(self.base / "timestamps.jsonl.gz")
        self.header, self.csv = COLUMNS, {i: {} for i in self.queue}
        labels = vd._path(self.base, "labels.csv")
        if labels.exists():
            header, rows = read_csv(labels)
            self.csv = vd._index(rows, "id")
            if self.csv.keys() != self.members.keys() or not set(header) <= set(COLUMNS):
                raise ValueError("labels.csv 的列或视频 ID 与源包不符")
            if len(header) == len(COLUMNS):
                self.header = header
        self.pairs = defaultdict(list)
        pairs = vd._path(self.base, "pairs.json")
        self.groups = vd._read(pairs) if pairs.exists() else None
        for pair in self.groups or []:
            for side in ("positive", "control"):
                self.pairs[pair[side]].append(pair)
        self.records, self.passed, self.warning = {}, {}, ""
        self._legacy_notes = {}
        old = vd._read(self.path) if self.path.exists() else {}
        for sid, rec in old.items():
            if sid in self.members and rec["fingerprint"] == self.fingerprint(sid):
                updated = rec
                is_legacy = rec.get("note_mode") != "auto"
                if rec["decision"] == "pass":
                    edits = rec.get("edits", {})
                    if isinstance(edits, dict):
                        if is_legacy:
                            self._legacy_notes[sid] = edits["note"] if "note" in edits else self.csv[sid].get("标注备注", "")
                        clean_note = edits.get("note", "").strip()
                        clean_edits = {k: v for k, v in edits.items() if k != "note"}
                        if clean_note:
                            clean_edits["note"] = clean_note
                        if is_legacy or rec.get("note", "") != clean_note or edits != clean_edits:
                            updated = dict(rec, note=clean_note, edits=clean_edits, note_mode="auto")
                    self.passed[sid] = self.apply(sid, updated["edits"])
                elif rec["decision"] == "pending" and (is_legacy or rec.get("note", "") != ""):
                    updated = dict(rec, note="", note_mode="auto")
                self.records[sid] = updated
        stale = old.keys() - self.records.keys()
        if stale:
            self.warning = f"源条目已变化或移除，已撤销 {len(stale)} 条旧决定，请重新核查。"
            with transaction() as change:
                self.sync_media(change, self.passed, clean=True)
                self.save(change, self.records, self.passed)

    def fingerprint(self, sid):
        return hashlib.sha256(encode([self.members[sid], self.sources[sid], self.csv[sid],
                                      self.times[sid], self.pairs[sid]])).hexdigest()

    def apply(self, sid, edits):
        pts = self.times[sid]["timestamp_sec"]
        result = apply_label_edits(self.sources[sid], self.csv[sid], self.members[sid], pts, edits)
        vd._source(result[0], pts, self.rule["fold_role"], VOCAB, True)
        return result

    def item(self, sid):
        src, csv_row = self.sources[sid], self.csv[sid]
        timeline, row, diff = self.passed.get(sid, (src, csv_row, []))
        rec = self.records.get(sid, dict(decision="pending", drop_reason="", note="", revision=0))
        return dict(source_id=sid, member=self.members[sid], source_timeline=src, timeline=timeline,
                    source_csv=csv_row, csv=row, pts=self.times[sid]["timestamp_sec"], pairs=self.pairs[sid],
                    edited=bool(diff), final_note=row.get("标注备注", "") if sid in self.passed else "",
                    revision=rec.get("revision", 0), **{k: v for k, v in rec.items() if k != "revision"})

    def counts(self):
        c = Counter(rec["decision"] for rec in self.records.values())
        return {"pass": c["pass"], "drop": c["drop"], "pending": len(self.queue)-c["pass"]-c["drop"],
                "edited": sum(bool(value[2]) for value in self.passed.values())}

    def statuses(self):
        path = target(self.output_dir, TOP)
        splits = vd._read(path)["splits"] if path.exists() else {}
        result = {}
        for name in self.top["splits"]:
            base = target(self.output_dir, name)
            manifest = target(base, "manifest.json")
            status = "未封包"
            if manifest.is_file() and vd._sha(manifest) == splits.get(name, {}).get("manifest_sha256"):
                files = vd._read(manifest)["files"]
                if all(target(base, f).exists() and vd._sha(base / f) == files[f] for f in (TIMELINE, "labels.csv")):
                    status = splits[name]["acceptance_status"]
            result[name] = status
        return result

    def state(self):
        return dict(dataset_version=self.version, dataset_root=str(self.root), output_dir=str(self.output_dir),
                    split=self.split, warning=self.warning, vocab=VOCAB, splits=self.statuses(),
                    queue=[self.item(i) for i in self.queue], counts=self.counts(), total=len(self.queue))

    def sync_media(self, change, passed, *, sid=None, clean=False):
        keep = set()
        for i in passed:
            for kind in MEDIA:
                if kind in self.members[i]:
                    keep.add(self.members[i][kind])
        for rel in keep if clean else (self.members[sid][k] for k in MEDIA if k in self.members[sid]):
            dst = target(self.dest, rel)
            if rel in keep:
                change(dst, link=vd._path(self.base, rel))
            elif dst.exists():
                change(dst)
        if clean:
            for directory in MEDIA.values():
                for path in list(target(self.dest, directory).rglob("*")):
                    rel = path.relative_to(self.dest).as_posix()
                    if path.is_file() and rel not in keep:
                        change(target(self.dest, rel))

    def legacy_csv_bytes(self):
        if not self._legacy_notes:
            return None
        legacy_rows = []
        for i in self.queue:
            if i in self.passed:
                lrow = dict(self.passed[i][1])
                if i in self._legacy_notes:
                    lrow["标注备注"] = self._legacy_notes[i]
                legacy_rows.append([lrow[k] for k in self.header])
        return csv_bytes(self.header, legacy_rows)

    def live_files(self, passed):
        rows = [passed[i] for i in self.queue if i in passed]
        return {"labels.csv": csv_bytes(self.header, ([row[k] for k in self.header] for _, row, _ in rows)),
                TIMELINE: encode(dict(self.timeline, qa_status="reviewed", sources=[s for s, _, _ in rows]))}

    def save_ledger(self, change, records, passed):
        rejected, edits = [], []
        for i in self.queue:
            if i not in records:
                continue
            rec, s = records[i], self.sources[i]
            if rec["decision"] == "drop":
                rejected.append([i, self.members[i]["video"], s["material_type"], s["source_state"],
                                 rec["drop_reason"], rec["note"], rec["updated_at"]])
            elif i in passed:
                edits.extend([i, field, old, new, rec["updated_at"]] for field, old, new in passed[i][2])
        change(target(self.state_dir, self.split + "_rejected.csv"), csv_bytes(
            "id video_path material_type source_state drop_reason note updated_at".split(), rejected))
        change(target(self.state_dir, self.split + "_label_edits.csv"), csv_bytes(
            "id field old_value new_value updated_at".split(), edits))
        change(target(self.state_dir, self.path.name), encode(records))

    def save(self, change, records, passed):
        for name, data in self.live_files(passed).items():
            change(target(self.dest, name), data)
        self.save_ledger(change, records, passed)

    def decide(self, source_id, decision, edits=None, drop_reason="", note=None, expected_revision=None):
        sid = source_id
        if sid not in self.members or decision not in ("pass", "drop", "pending"):
            raise ValueError("无效的视频 ID 或审核决定")
        if not isinstance(drop_reason, str) or (note is not None and not isinstance(note, str)):
            raise ValueError("丢弃原因和备注必须为文本")
        current_rev = self.records.get(sid, {}).get("revision", 0)
        if expected_revision is not None:
            if type(expected_revision) is not int or expected_revision < 0:
                raise ValueError("expected_revision 必须为非负整数")
            if expected_revision != current_rev:
                raise ConflictError("该视频已在另一端更新，请先点「↻ 同步」查看最新结果后再提交")
        passed = self.passed.copy()
        passed.pop(sid, None)
        changes = {}
        if decision == "pass":
            changes = self.records.get(sid, {}).get("edits", {}) if edits is None else edits
            if not isinstance(changes, dict):
                raise ValueError("修改内容必须为对象")
            if note is not None:
                changes = dict(changes, note=note)
            raw_note = changes.get("note", "")
            if not isinstance(raw_note, str):
                raise ValueError("标注备注必须为文本")
            user_note = raw_note.strip()
            s, _, _ = self.apply(sid, changes)
            changes = {k: s.get(k) for k in FIELDS if s.get(k) != self.sources[sid].get(k)}
            if user_note:
                changes["note"] = user_note
            note = user_note
            # 浏览器会把 0.0 发成 0。落盘和续审使用同一份标准化差异，保证字节一致。
            passed[sid] = self.apply(sid, changes)
        elif decision == "pending":
            note = ""
        else:
            note = (note or "").strip()
        record = dict(decision=decision, edits=changes, note=note or "", note_mode="auto", updated_at=now(),
                      revision=current_rev + 1, drop_reason=drop_reason if decision == "drop" else "",
                      fingerprint=self.fingerprint(sid))
        records = {**self.records, sid: record}
        with transaction() as change:
            self.sync_media(change, passed, sid=sid)
            self.save(change, records, passed)
            statuses = self.statuses()
        self.records, self.passed = records, passed
        self._legacy_notes.clear()
        return dict(item=self.item(sid), counts=self.counts(), splits=statuses)


def auxiliary_files(base, ids):
    events = vd._path(base, "events.csv")
    if events.exists():
        header, rows = read_csv(events)
        key = "id" if "id" in header else "source_id"
        if key not in header:
            raise ValueError("events.csv 缺少视频 ID")
        yield "events.csv", csv_bytes(header, (row.values() for row in rows if row[key] in ids))
    metadata = vd._path(base, "metadata.jsonl")
    if metadata.exists():
        lines = []
        with metadata.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if not line.strip():
                    continue
                row = vd._loads(line)
                if (row["id"] if "id" in row else row["source_id"]) in ids:
                    lines.append(line.rstrip("\n") + "\n")
        yield "metadata.jsonl", "".join(lines).encode()


def finalize_package(r, notes=""):
    top = vd._read(r.root / TOP)
    if top["upstream"]["working_tree_dirty"] is not False:
        raise ValueError("源包导出时工作树不干净，无法正式封包")
    if top != r.top:
        raise ValueError("源包已刷新，请重启审核工具")
    if not isinstance(notes, str) or not r.passed:
        raise ValueError("封包备注必须为文本，且至少要通过一条视频")
    validate(r.root)
    ids = [i for i in r.queue if i in r.passed]
    kept, dropped, conflicting = [], [], []
    for pair in r.groups or []:
        if pair["positive"] not in r.passed or pair["control"] not in r.passed:
            dropped.append(pair["group_id"])
        elif not pair_matches_criterion(pair, r.passed):
            conflicting.append(pair["group_id"])
        else:
            kept.append(pair)
    all_dropped = dropped + conflicting
    if r.groups is not None and not kept:
        raise ValueError(f"配对残缺或判据冲突，至少需要一组有效正负配对（冲突 {conflicting}，未全通过 {dropped}）")
    files = r.live_files(r.passed)
    legacy_csv = r.legacy_csv_bytes()
    for name, data in files.items():
        path = target(r.dest, name)
        if path.exists():
            actual = path.read_bytes()
            if actual != data and not (name == "labels.csv" and legacy_csv is not None and actual == legacy_csv):
                raise ValueError(f"{name} 与审核记录不符，请核对输出文件和台账")
    files["timestamps.jsonl.gz"] = gzip.compress(b"".join(encode(r.times[i]) for i in ids), mtime=0)
    if r.groups is not None:
        files["pairs.json"] = encode(kept)
    files.update(auxiliary_files(r.base, r.passed))
    members = [dict(r.members[i], material_type=r.passed[i][0]["material_type"]) for i in ids]
    summary = "通过 {pass}，丢弃 {drop}，待审 {pending}，已改标签 {edited}".format(**r.counts())
    acceptance = dict(status="human_accepted", method="full_human_review", sampled_n=len(ids),
                      error_count=0, reviewed_at=now(), notes=(notes + "\n" + summary).strip())
    version = r.output_dir.name
    top_path = target(r.output_dir, TOP)
    if top_path.exists():
        previous = vd._read(top_path)
        if previous["upstream"]["git_commit"] != top["upstream"]["git_commit"]:
            raise ValueError("输出包与源包的上游提交不一致")
        for name, info in top["splits"].items():
            if name not in previous["splits"] or not target(r.output_dir, name).exists():
                previous["splits"][name] = info
                if name != "train":
                    previous["non_train_guard"]["by_split"][name] = top["non_train_guard"]["by_split"][name]
        top = previous
    top["dataset_version"] = version
    top["upstream"]["exported_at"] = now()
    if r.split != "train":
        top["non_train_guard"]["by_split"][r.split] = vd._guard(members)
    with transaction() as change:
        r.sync_media(change, r.passed, clean=True)
        for name, data in files.items():
            change(target(r.dest, name), data)
        if r._legacy_notes:
            r.save_ledger(change, r.records, r.passed)
        hashes = {name: vd._sha(r.dest / name) for name in files}
        doc = dict(r.doc, dataset_version=version, sources=len(ids), members=members, acceptance=acceptance, files=hashes)
        manifest = target(r.dest, "manifest.json")
        change(manifest, encode(doc))
        top["splits"][r.split] = dict(path=r.split, use=r.rule["use"], sources=len(ids),
                                      acceptance_status=acceptance["status"], manifest_sha256=vd._sha(manifest))
        change(top_path, encode(top))
        validation = vd.validate_dataset(r.output_dir)
    r._legacy_notes.clear()
    return dict(acceptance=acceptance, validation=validation, kept_pairs=len(kept),
                dropped_pairs=all_dropped, conflicting_pairs=conflicting)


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


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def local_ipv4s():
    found = []
    def add(ip):
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            return
        if not addr.is_loopback and not addr.is_link_local and ip not in found:
            found.append(ip)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            add(s.getsockname()[0])
    except OSError:
        pass
    for cmd in (["tailscale", "ip", "-4"], ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "ip", "-4"]):
        try:
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=2)
            for line in out.splitlines():
                add(line.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        out = subprocess.check_output(["ifconfig"], stderr=subprocess.DEVNULL, text=True, timeout=2)
        for match in re.findall(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", out):
            add(match)
    except (OSError, subprocess.SubprocessError):
        pass
    return found


def access_urls(host, port, access_key):
    suffix = f"/?key={access_key}" if access_key else "/"
    if is_loopback(host):
        return [f"http://{host}:{port}{suffix}"]
    if host != "0.0.0.0":
        return [f"http://{host}:{port}{suffix}"]
    urls = [f"http://127.0.0.1:{port}{suffix}"]
    for ip in local_ipv4s():
        urls.append(f"http://{ip}:{port}{suffix}")
    return urls


def make_server(review, port=8768, host="127.0.0.1", access_key=None):
    lock = threading.Lock()
    session_token = secrets.token_hex(16)
    if access_key is None and not is_loopback(host):
        access_key = secrets.token_urlsafe(18)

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

        def authorized(self):
            if not access_key:
                return True
            raw = self.headers.get("Cookie", "")
            if raw:
                jar = SimpleCookie()
                try:
                    jar.load(raw)
                except CookieError:
                    return False
                morsel = jar.get("review_key")
                if morsel and morsel.value.isascii() and secrets.compare_digest(morsel.value, access_key):
                    return True
            return False

        def do_GET(self):
            parts = urlsplit(self.path)
            path = parts.path
            if access_key and not self.authorized():
                keys = parse_qs(parts.query).get("key", [])
                if (self.command == "GET" and path == "/" and keys and keys[0].isascii()
                        and secrets.compare_digest(keys[0], access_key)):
                    self.send_response(302)
                    self.send_header("Location", "/")
                    self.send_header("Set-Cookie", f"review_key={access_key}; Path=/; HttpOnly; SameSite=Lax")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self.reply({"error": "需要有效访问口令，请使用终端中带 ?key= 的完整链接打开"}, 401)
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
            if access_key and not self.authorized():
                return self.reply({"error": "需要有效访问口令，请使用终端中带 ?key= 的完整链接打开"}, 401)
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
                if not isinstance(token, str) or not token.isascii() or not secrets.compare_digest(token, session_token):
                    return self.reply({"error": "页面会话已过期或服务已重启，请刷新页面后再操作"}, 409)
                with lock:
                    if path == "/api/decision":
                        if "expected_revision" not in body or body["expected_revision"] is None:
                            raise ConflictError("缺少条目版本号，请刷新页面后再操作")
                        result = review.decide(**body)
                    else:
                        result = finalize_package(review, **body)
            except ConflictError as exc:
                return self.reply({"error": str(exc)}, 409)
            except (ValueError, KeyError, TypeError, OSError, EOFError, csv.Error, OverflowError) as exc:
                return self.reply({"error": f"操作失败，{exc}"}, 400)
            self.reply(result)

    server = ThreadingHTTPServer((host, port), Handler)
    server.access_key = access_key
    return server


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("dataset_root")
    p.add_argument("--split", required=True, choices=vd.load_contract()["splits"])
    p.add_argument("--output-dir", type=Path)
    p.add_argument("--state-dir", type=Path)
    bind = p.add_mutually_exclusive_group()
    bind.add_argument("--host", default="127.0.0.1")
    bind.add_argument("--lan", action="store_true", help="监听 0.0.0.0 并自动生成访问口令，供手机/局域网或 Tailscale 访问")
    p.add_argument("--port", type=int, default=8768)
    p.add_argument("--no-browser", action="store_true")
    actions = p.add_mutually_exclusive_group()
    actions.add_argument("--show-status", action="store_true")
    actions.add_argument("--finalize", action="store_true")
    p.add_argument("--notes", default="")
    args = p.parse_args()
    try:
        r = Review(args.dataset_root, args.split, output_dir=args.output_dir, state_dir=args.state_dir)
        if r.warning:
            print(r.warning, file=sys.stderr)
        if args.finalize or args.show_status:
            result = finalize_package(r, args.notes) if args.finalize else dict(
                split=r.split, output_dir=str(r.output_dir), counts=r.counts(), splits=r.statuses())
            print(json.dumps(result, ensure_ascii=False))
            return
        host = "0.0.0.0" if args.lan else args.host
        with make_server(r, args.port, host=host) as server:
            urls = access_urls(host, server.server_port, server.access_key)
            for u in urls:
                print(u, flush=True)
            if server.access_key:
                print("提示：访问口令本次启动有效、重启后失效（电脑与手机可重复打开同一链接）；Mac 防休眠断联可在命令前加 caffeinate -i",
                      file=sys.stderr, flush=True)
            if not args.no_browser:
                webbrowser.open(urls[0])
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, csv.Error, OverflowError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
