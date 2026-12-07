from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

DEFAULT_MEDIA = {
    "duration_s": 20.0,
    "fps": 30.0,
    "frames": 600,
    "width": 1280,
    "height": 720,
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_six_group_labels(**overrides: str) -> dict[str, str]:
    labels = {
        "材料类别": "金属",
        "断裂结果": "完全断裂",
        "单一主要破坏类别": "脆性断裂",
        "断裂位置": "标距内",
        "夹持异常": "无",
        "拍摄异常": "无",
    }
    labels.update(overrides)
    return labels


def make_sample_metadata(
    *,
    labels: dict[str, str] | None = None,
    label_key: str = "checked_labels",
    nested_labels: bool = False,
    frame_1_based: int | None = 361,
    fps: float = 30.0,
    user_accepted: bool = True,
    training_released: bool = False,
    video_sha256: str | None = None,
    media: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    effective_labels = labels if labels is not None else make_six_group_labels()
    if nested_labels:
        stored_labels: Any = {
            "labels": {k: {"value": v, "basis": "synthetic"} for k, v in effective_labels.items()}
        }
    else:
        stored_labels = dict(effective_labels)

    effective_media = dict(DEFAULT_MEDIA)
    if media:
        effective_media.update(media)

    video_block: dict[str, Any] = {
        "duration_s": effective_media["duration_s"],
        "fps": effective_media["fps"],
        "frames": effective_media["frames"],
        "resolution": [effective_media["width"], effective_media["height"]],
    }
    if video_sha256 is not None:
        video_block["sha256"] = video_sha256

    metadata: dict[str, Any] = {
        "user_accepted": user_accepted,
        "training_released": training_released,
        label_key: stored_labels,
        "video": video_block,
        "unknowns": ["first_visual_separation_unverified"],
    }
    if frame_1_based is not None:
        metadata["technical_verification"] = {
            "actual_path_loss_frame": frame_1_based,
            "actual_path_loss_time_s": (frame_1_based - 1) / fps,
        }
    if extra:
        metadata.update(extra)
    return metadata


def build_synthetic_dataset(
    root: Path,
    sample_specs: list[dict[str, Any]],
    *,
    member_ids: list[str] | None = None,
    schema: str = "tensile-video-dataset/v1",
) -> tuple[Path, dict[str, dict[str, Any]]]:
    """Write a minimal manifest + metadata/*.json + dummy *.mp4 files under root.

    Returns (manifest_path, media_by_video_path_str) so tests can monkeypatch
    export_video_labels.media_info without invoking ffprobe.
    """
    videos_dir = root / "videos"
    metadata_dir = root / "metadata"
    videos_dir.mkdir(parents=True, exist_ok=True)
    metadata_dir.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, Any]] = []
    media_map: dict[str, dict[str, Any]] = {}

    for spec in sample_specs:
        sample_id = spec["id"]
        media = dict(DEFAULT_MEDIA)
        media.update(spec.get("media", {}))

        video_rel = f"videos/{sample_id}.mp4"
        meta_rel = f"metadata/{sample_id}.json"
        video_path = root / video_rel
        meta_path = root / meta_rel

        video_bytes = spec.get("video_bytes", f"synthetic-mp4-{sample_id}".encode("utf-8"))
        video_path.write_bytes(video_bytes)
        v_hash = sha256_bytes(video_bytes)

        meta_labels = spec.get("metadata_labels", spec.get("labels", make_six_group_labels()))
        index_labels = spec.get("labels", meta_labels)
        status = spec.get("status", "user_accepted_video")
        accepted = spec.get("user_accepted", status == "user_accepted_video")
        training_released = spec.get("training_released", False)

        metadata = make_sample_metadata(
            labels=meta_labels,
            label_key=spec.get("label_key", "checked_labels"),
            nested_labels=spec.get("nested_labels", False),
            frame_1_based=spec.get("frame_1_based", 361 if index_labels["断裂结果"] == "完全断裂" else None),
            fps=media["fps"],
            user_accepted=spec.get("metadata_user_accepted", accepted),
            training_released=spec.get("metadata_training_released", training_released),
            video_sha256=v_hash,
            media=media,
            extra=spec.get("metadata_extra"),
        )
        meta_bytes = (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        meta_path.write_bytes(meta_bytes)
        m_hash = sha256_bytes(meta_bytes)

        item: dict[str, Any] = {
            "id": sample_id,
            "title": spec.get("title", f"Sample {sample_id}"),
            "status": status,
            "user_accepted": accepted,
            "training_released": training_released,
            "video_path": video_rel,
            "metadata_path": meta_rel,
            "sha256": spec.get("indexed_sha256", v_hash),
            "metadata_sha256": spec.get("indexed_metadata_sha256", m_hash),
            "duration_s": media["duration_s"],
            "fps": media["fps"],
            "frames": media["frames"],
            "checked_labels": dict(index_labels),
        }
        if "annotation_observations" in spec:
            item["annotation_observations"] = spec["annotation_observations"]
        if spec.get("bind_user_confirmation"):
            item["user_label_confirmation"] = {
                "source": "explicit_user_confirmation",
                "confirmed_on": "2026-11-10",
                "previous_labels": dict(meta_labels),
                "confirmed_labels": dict(index_labels),
                "metadata_sha256": m_hash,
            }
        elif "user_label_confirmation" in spec:
            item["user_label_confirmation"] = spec["user_label_confirmation"]
        items.append(item)
        media_map[str(video_path.resolve())] = media

    ids = member_ids if member_ids is not None else [spec["id"] for spec in sample_specs]
    manifest = {
        "schema": schema,
        "validation_dataset": {
            "id": "synthetic-V1",
            "video_count": len(ids),
            "member_ids": ids,
        },
        "items": items,
    }
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest_path, media_map
