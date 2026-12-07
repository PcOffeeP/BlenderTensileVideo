from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

import export_video_labels as evl
from conftest import build_synthetic_dataset, make_six_group_labels

REPO_ROOT = Path(__file__).resolve().parents[1]


def _default_specs():
    return [
        {
            "id": "ceramic_grip_confirmed",
            "labels": make_six_group_labels(
                材料类别="陶瓷",
                断裂结果="完全断裂",
                单一主要破坏类别="脆性断裂",
                断裂位置="夹口根部",
            ),
            "metadata_labels": make_six_group_labels(
                材料类别="陶瓷",
                断裂结果="完全断裂",
                单一主要破坏类别="无法确认",
                断裂位置="夹口根部",
            ),
            "bind_user_confirmation": True,
            "frame_1_based": 361,
            "annotation_observations": {
                "现象_开裂": {"value": "是", "metadata_field": "obs.crack_seen"}
            },
            "metadata_extra": {"obs": {"crack_seen": True}},
        },
        {
            "id": "composite_debond_case",
            "status": "checked_pending_user_acceptance",
            "labels": make_six_group_labels(
                材料类别="复材",
                断裂结果="完全断裂",
                单一主要破坏类别="界面脱粘",
                断裂位置="标距内",
            ),
            "frame_1_based": 451,
            "metadata_extra": {
                "engineering_check_gate": {
                    "measured_events": {
                        "final_loss_of_end_path": 451,
                        "first_interface_opening_above_tolerance": 451,
                    }
                }
            },
        },
        {
            "id": "polymer_local_damage",
            "labels": make_six_group_labels(
                材料类别="高分子",
                断裂结果="局部破坏但仍连接",
                单一主要破坏类别="不适用",
                断裂位置="不适用",
            ),
            "frame_1_based": None,
        },
    ]


# ---------------------------------------------------------------------------
# 1. Metamorphic & Idempotency Tests
# ---------------------------------------------------------------------------


class TestMetamorphicAndIdempotency:
    def test_export_rows_and_csv_are_strictly_idempotent(self, tmp_path: Path, monkeypatch):
        manifest_path, media_map = build_synthetic_dataset(tmp_path / "dataset", _default_specs())
        monkeypatch.setattr(evl, "media_info", lambda video_path, ffprobe: dict(media_map[str(video_path.resolve())]))

        first = evl.export_rows(manifest_path, "ffprobe")
        second = evl.export_rows(manifest_path, "ffprobe")
        assert first == second

        out1, out2 = tmp_path / "out1", tmp_path / "out2"
        for out_dir in (out1, out2):
            monkeypatch.setattr(
                sys,
                "argv",
                ["export_video_labels.py", "--manifest", str(manifest_path), "--output-dir", str(out_dir)],
            )
            evl.main()

        assert (out1 / "all_videos_tag.csv").read_bytes() == (out2 / "all_videos_tag.csv").read_bytes()

    def test_permuting_items_storage_order_preserves_export_contract(self, tmp_path: Path, monkeypatch):
        specs = _default_specs()
        member_order = [s["id"] for s in specs]

        manifest_a, media_a = build_synthetic_dataset(tmp_path / "ds_a", specs, member_ids=member_order)
        manifest_b, media_b = build_synthetic_dataset(tmp_path / "ds_b", list(reversed(specs)), member_ids=member_order)

        combined_media = {**media_a, **media_b}
        monkeypatch.setattr(evl, "media_info", lambda video_path, ffprobe: dict(combined_media[str(video_path.resolve())]))

        rows_a, _, checks_a, _ = evl.export_rows(manifest_a, "ffprobe")
        rows_b, _, checks_b, _ = evl.export_rows(manifest_b, "ffprobe")

        assert rows_a == rows_b
        assert checks_a == checks_b

    def test_reversing_member_ids_reverses_exported_rows_without_altering_row_set(self, tmp_path: Path, monkeypatch):
        specs = _default_specs()
        member_order = [s["id"] for s in specs]

        manifest_fwd, media_fwd = build_synthetic_dataset(tmp_path / "ds_fwd", specs, member_ids=member_order)
        manifest_rev, media_rev = build_synthetic_dataset(
            tmp_path / "ds_rev", specs, member_ids=list(reversed(member_order))
        )

        combined_media = {**media_fwd, **media_rev}
        monkeypatch.setattr(evl, "media_info", lambda video_path, ffprobe: dict(combined_media[str(video_path.resolve())]))

        rows_fwd, _, _, _ = evl.export_rows(manifest_fwd, "ffprobe")
        rows_rev, _, _, _ = evl.export_rows(manifest_rev, "ffprobe")

        assert rows_rev == list(reversed(rows_fwd))


# ---------------------------------------------------------------------------
# 2. Offline Full-Chain Integration Tests (no bpy, no real MP4, no ffprobe)
# ---------------------------------------------------------------------------


class TestOfflineIntegrationPipeline:
    def test_cli_full_export_chain_produces_valid_28_column_csv_xlsx_and_report(
        self, tmp_path: Path, monkeypatch
    ):
        manifest_path, media_map = build_synthetic_dataset(tmp_path / "dataset", _default_specs())
        output_dir = tmp_path / "exported"
        monkeypatch.setattr(evl, "media_info", lambda video_path, ffprobe: dict(media_map[str(video_path.resolve())]))
        monkeypatch.setattr(
            sys,
            "argv",
            ["export_video_labels.py", "--manifest", str(manifest_path), "--output-dir", str(output_dir)],
        )

        evl.main()

        csv_path = output_dir / "all_videos_tag.csv"
        xlsx_path = output_dir / "all_videos_tag.xlsx"
        report_path = output_dir / "export_verification.json"
        assert csv_path.is_file()
        assert xlsx_path.is_file()
        assert report_path.is_file()

        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            assert tuple(reader.fieldnames or ()) == evl.TAG_COLUMNS
            assert len(reader.fieldnames or ()) == 28
            csv_rows = list(reader)

        assert len(csv_rows) == 3
        assert [r["id"] for r in csv_rows] == [
            "ceramic_grip_confirmed",
            "composite_debond_case",
            "polymer_local_damage",
        ]
        # Verify key mapped fields roundtripped into CSV
        assert csv_rows[0]["材料类型"] == "其他(无机非)"
        assert csv_rows[0]["断裂位置"] == "夹持根部"
        assert csv_rows[0]["现象_开裂"] == "是"
        assert csv_rows[1]["断裂模式"] == "无法判断"
        assert csv_rows[1]["现象_界面分离"] == "是"
        assert csv_rows[2]["断裂状态"] == "未断裂"
        assert csv_rows[2]["断裂时间点"] == "无"

        wb = load_workbook(xlsx_path, read_only=False, data_only=False)
        try:
            assert wb.sheetnames == ["Sheet1", "核验说明", "字段说明"]
            sheet1_values = list(wb["Sheet1"].values)
            assert sheet1_values[0] == evl.TAG_COLUMNS
            assert len(sheet1_values) == 4
        finally:
            wb.close()

        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["count"] == 3
        assert report["csv_xlsx_roundtrip"] == "passed"
        assert tuple(report["columns"]) == evl.TAG_COLUMNS
        assert report["simulation_event_time_count"] == 2

    def test_export_rows_detects_tampered_hash_out_of_range_event_and_status_mismatch(
        self, tmp_path: Path, monkeypatch
    ):
        # 1a. Video SHA256 mismatch
        bad_hash_manifest, bad_hash_media = build_synthetic_dataset(
            tmp_path / "bad_hash",
            [{"id": "v1", "indexed_sha256": "0" * 64}],
        )
        monkeypatch.setattr(evl, "media_info", lambda p, _: dict(bad_hash_media[str(p.resolve())]))
        with pytest.raises(ValueError, match="indexed SHA256 mismatch"):
            evl.export_rows(bad_hash_manifest, "ffprobe")

        # 1b. Metadata-only SHA256 mismatch
        bad_meta_hash_manifest, bad_meta_hash_media = build_synthetic_dataset(
            tmp_path / "bad_meta_hash",
            [{"id": "v1_meta", "indexed_metadata_sha256": "0" * 64}],
        )
        monkeypatch.setattr(evl, "media_info", lambda p, _: dict(bad_meta_hash_media[str(p.resolve())]))
        with pytest.raises(ValueError, match="indexed SHA256 mismatch"):
            evl.export_rows(bad_meta_hash_manifest, "ffprobe")

        # 2. Event frame outside encoded video frames
        oob_manifest, oob_media = build_synthetic_dataset(
            tmp_path / "oob_event",
            [{"id": "v2", "frame_1_based": 601, "media": {"frames": 600}}],
        )
        monkeypatch.setattr(evl, "media_info", lambda p, _: dict(oob_media[str(p.resolve())]))
        with pytest.raises(ValueError, match="measured event outside encoded video"):
            evl.export_rows(oob_manifest, "ffprobe")

        # 3. Acceptance flag/status mismatch
        bad_status_manifest, bad_status_media = build_synthetic_dataset(
            tmp_path / "bad_status",
            [{"id": "v3", "status": "user_accepted_video", "user_accepted": False}],
        )
        monkeypatch.setattr(evl, "media_info", lambda p, _: dict(bad_status_media[str(p.resolve())]))
        with pytest.raises(ValueError, match="acceptance flag/status mismatch"):
            evl.export_rows(bad_status_manifest, "ffprobe")


# ---------------------------------------------------------------------------
# 3. Read-Only Static Contract Check on Committed datasets/video-V1 Assets
# ---------------------------------------------------------------------------


class TestCommittedVideoV1StaticContract:
    def test_v1_manifest_labels_csv_and_metadata_static_contract(self):
        v1_dir = REPO_ROOT / "datasets" / "video-V1"
        manifest_path = v1_dir / "manifest.json"
        labels_csv_path = v1_dir / "labels.csv"

        assert manifest_path.is_file()
        assert labels_csv_path.is_file()

        manifest = json.loads(manifest_path.read_bytes())
        members = evl.validation_items(manifest)
        member_ids = manifest["validation_dataset"]["member_ids"]

        with labels_csv_path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            header = tuple(reader.fieldnames or ())
            csv_rows = list(reader)

        # Header, row count, CSV SHA-256, ID alignment, and uniqueness
        labels_meta = manifest["validation_dataset"]["labels"]
        assert evl.sha256(labels_csv_path) == labels_meta["sha256"]
        assert tuple(labels_meta["columns"]) == evl.TAG_COLUMNS
        assert header == evl.TAG_COLUMNS
        assert len(header) == 28
        assert len(csv_rows) == labels_meta["row_count"] == manifest["validation_dataset"]["video_count"] == len(members)
        csv_ids = [row["id"] for row in csv_rows]
        assert len(set(csv_ids)) == len(csv_ids)
        assert csv_ids == member_ids

        # Every tracked metadata JSON matches manifest SHA-256, checked_labels, and simulation_event
        for item, csv_row in zip(members, csv_rows):
            meta_path = v1_dir / item["metadata_path"]
            assert meta_path.is_file(), f"Missing tracked metadata file: {meta_path}"
            assert evl.sha256(meta_path) == item["metadata_sha256"], f"SHA mismatch for {item['id']}"

            metadata = json.loads(meta_path.read_bytes())
            labels, found_keys = evl.checked_labels(item, metadata)
            assert found_keys
            assert csv_row["video_path"] == item["video_path"]

            if labels["断裂结果"] == "完全断裂":
                event = evl.simulation_event(metadata, float(item["fps"]))
                expected_after = event["frame_1_based"] - 1
                assert float(csv_row["断裂时间点"]) == pytest.approx(round(event["time_s"], 9), abs=1e-9)
                assert int(csv_row["断裂帧_前"]) == expected_after - 1
                assert int(csv_row["断裂帧_后"]) == expected_after
