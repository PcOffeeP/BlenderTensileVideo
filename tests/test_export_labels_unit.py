from __future__ import annotations

import json
from pathlib import Path

import pytest

import export_video_labels as evl
from conftest import DEFAULT_MEDIA, make_sample_metadata, make_six_group_labels


# ---------------------------------------------------------------------------
# 1. Six-group label parsing & checked_labels validation
# ---------------------------------------------------------------------------


class TestLabelValuesAndCheckedLabels:
    def test_label_values_accepts_flat_and_nested_formats(self):
        flat = make_six_group_labels(材料类别="高分子", 单一主要破坏类别="韧性断裂")
        assert evl.label_values(flat) == flat

        nested = {"labels": {k: {"value": v, "note": "checked"} for k, v in flat.items()}}
        assert evl.label_values(nested) == flat

    @pytest.mark.parametrize(
        "bad_input",
        [
            None,
            "not-a-dict",
            [],
            {},
            {"材料类别": "金属", "断裂结果": "完全断裂"},
        ],
    )
    def test_label_values_returns_none_for_invalid_or_incomplete_input(self, bad_input):
        assert evl.label_values(bad_input) is None

    @pytest.mark.parametrize(
        "meta_key",
        ["checked_labels", "checked_labels_six_groups", "verified_labels"],
    )
    def test_checked_labels_matches_each_supported_metadata_key(self, meta_key):
        labels = make_six_group_labels()
        item = {"id": "s1", "checked_labels": labels, "metadata_sha256": "abc123"}
        metadata = {meta_key: {"labels": {k: {"value": v} for k, v in labels.items()}}}

        resolved, found = evl.checked_labels(item, metadata)
        assert resolved == labels
        assert found == [meta_key]

    def test_checked_labels_allows_hash_bound_explicit_user_confirmation_override(self):
        old_labels = make_six_group_labels(单一主要破坏类别="无法确认")
        new_labels = make_six_group_labels(单一主要破坏类别="韧性断裂")
        meta_hash = "deadbeef" * 8
        item = {
            "id": "metal_flat_override",
            "checked_labels": new_labels,
            "metadata_sha256": meta_hash,
            "user_label_confirmation": {
                "source": "explicit_user_confirmation",
                "confirmed_on": "2026-11-10",
                "previous_labels": old_labels,
                "confirmed_labels": new_labels,
                "metadata_sha256": meta_hash,
            },
        }
        metadata = {"checked_labels": old_labels}

        resolved, found = evl.checked_labels(item, metadata)
        assert resolved == new_labels
        assert found == ["checked_labels"]

    def test_checked_labels_rejects_mismatch_without_confirmation(self):
        old_labels = make_six_group_labels(单一主要破坏类别="无法确认")
        new_labels = make_six_group_labels(单一主要破坏类别="韧性断裂")
        item = {"id": "s_unconfirmed", "checked_labels": new_labels, "metadata_sha256": "h1"}
        metadata = {"checked_labels": old_labels}

        with pytest.raises(ValueError, match="differs without a bound user confirmation"):
            evl.checked_labels(item, metadata)

    @pytest.mark.parametrize(
        "mutation",
        [
            {"metadata_sha256": "wrong-hash"},
            {"source": "model_guess"},
            {"confirmed_on": ""},
            {"previous_labels": make_six_group_labels(单一主要破坏类别="脆性断裂")},
            {"confirmed_labels": make_six_group_labels(单一主要破坏类别="半脆半韧断裂")},
        ],
    )
    def test_checked_labels_rejects_invalid_or_unbound_confirmation(self, mutation):
        old_labels = make_six_group_labels(单一主要破坏类别="无法确认")
        new_labels = make_six_group_labels(单一主要破坏类别="韧性断裂")
        confirmation = {
            "source": "explicit_user_confirmation",
            "confirmed_on": "2026-11-10",
            "previous_labels": old_labels,
            "confirmed_labels": new_labels,
            "metadata_sha256": "expected-hash",
        }
        confirmation.update(mutation)
        item = {
            "id": "s_bad_confirm",
            "checked_labels": new_labels,
            "metadata_sha256": "expected-hash",
            "user_label_confirmation": confirmation,
        }
        metadata = {"checked_labels": old_labels}

        with pytest.raises(ValueError, match="differs without a bound user confirmation"):
            evl.checked_labels(item, metadata)

    def test_checked_labels_rejects_incomplete_index_or_missing_metadata_labels(self):
        with pytest.raises(ValueError, match="index lacks complete checked labels"):
            evl.checked_labels({"id": "s_missing_idx", "checked_labels": {"材料类别": "金属"}}, {})

        item = {"id": "s_missing_meta", "checked_labels": make_six_group_labels()}
        with pytest.raises(ValueError, match="metadata lacks matching six-group labels"):
            evl.checked_labels(item, {"other_field": 1})


# ---------------------------------------------------------------------------
# 2. Simulation fracture event extraction & validation
# ---------------------------------------------------------------------------


class TestSimulationEvent:
    def test_multiple_consistent_measured_paths_succeed(self):
        metadata = {
            "engineering_check_gate": {"measured_events": {"final_loss_of_end_path": 361}},
            "technical_verification": {
                "actual_path_loss_frame": 361,
                "actual_path_loss_time_s": 12.0,
            },
            "time_mapping": {"simulation_complete_fracture_s": 12.0},
        }
        event = evl.simulation_event(metadata, fps=30.0)
        assert event["frame_1_based"] == 361
        assert event["time_s"] == pytest.approx(12.0)
        assert event["field_path"] == "engineering_check_gate.measured_events.final_loss_of_end_path"
        assert len(event["evidence"]["matching_actual_measurements"]) == 2
        assert len(event["evidence"]["original_time_fields"]) == 2

    def test_conflicting_measured_paths_raise(self):
        metadata = {
            "engineering_check_gate": {"measured_events": {"final_loss_of_end_path": 361}},
            "technical_verification": {
                "actual_path_loss_frame": 365,
                "actual_path_loss_time_s": 12.0,
            },
        }
        with pytest.raises(ValueError, match="Conflicting actual connectivity event records"):
            evl.simulation_event(metadata, fps=30.0)

    @pytest.mark.parametrize("bad_frame", [0, 1])
    def test_frame_le_1_is_rejected(self, bad_frame):
        metadata = {
            "technical_verification": {
                "actual_path_loss_frame": bad_frame,
                "actual_path_loss_time_s": 0.0,
            }
        }
        with pytest.raises(ValueError, match="Frame 1 is not a measured connected-to-fractured event"):
            evl.simulation_event(metadata, fps=30.0)

    def test_corroborating_time_mismatch_is_rejected(self):
        metadata = {
            "technical_verification": {
                "actual_path_loss_frame": 361,
                "actual_path_loss_time_s": 12.05,
            }
        }
        with pytest.raises(ValueError, match="Measured frame/time mismatch"):
            evl.simulation_event(metadata, fps=30.0)

    def test_missing_corroborating_time_is_rejected(self):
        metadata = {"technical_verification": {"actual_path_loss_frame": 361}}
        with pytest.raises(ValueError, match="lacks corroborating original frame/time mapping"):
            evl.simulation_event(metadata, fps=30.0)

    def test_simultaneous_debond_matching_passes_and_mismatch_raises(self):
        base = {
            "engineering_check_gate": {
                "measured_events": {
                    "final_loss_of_end_path": 451,
                    "first_interface_opening_above_tolerance": 451,
                }
            },
            "time_mapping": {"simulation_complete_fracture_s": 15.0},
        }
        event = evl.simulation_event(base, fps=30.0)
        assert event["evidence"]["simultaneous_debond_measurements"] == {
            "engineering_check_gate.measured_events.first_interface_opening_above_tolerance": 451
        }

        base["engineering_check_gate"]["measured_events"]["first_interface_opening_above_tolerance"] = 450
        with pytest.raises(ValueError, match="Interface debond event is not simultaneous"):
            evl.simulation_event(base, fps=30.0)

    def test_legacy_mesh_samples_adjacent_transition_succeeds(self):
        metadata = {
            "technical_checks": {
                "mesh": {
                    "measurement_note": "coincident-interface-welded edge graph",
                    "samples": [
                        {"frame": 420, "time_s": 419 / 30.0, "measured_geometric_components": 1},
                        {"frame": 421, "time_s": 420 / 30.0, "measured_geometric_components": 2},
                        {"frame": 422, "time_s": 421 / 30.0, "measured_geometric_components": 2},
                    ],
                }
            }
        }
        event = evl.simulation_event(metadata, fps=30.0)
        assert event["frame_1_based"] == 421
        assert event["time_s"] == pytest.approx(14.0)
        assert event["field_path"] == "technical_checks.mesh.samples[1].frame"
        assert len(event["evidence"]["adjacent_actual_samples"]) == 2

    def test_legacy_mesh_samples_rejects_non_adjacent_or_bad_pts_or_no_rupture(self):
        no_rupture = {
            "technical_checks": {
                "mesh": {
                    "samples": [{"frame": 100, "time_s": 99 / 30.0, "measured_geometric_components": 1}]
                }
            }
        }
        with pytest.raises(ValueError, match="No applicable measured final through-path loss"):
            evl.simulation_event(no_rupture, fps=30.0)

        gap_before_rupture = {
            "technical_checks": {
                "mesh": {
                    "samples": [
                        {"frame": 419, "time_s": 418 / 30.0, "measured_geometric_components": 1},
                        {"frame": 421, "time_s": 420 / 30.0, "measured_geometric_components": 2},
                    ]
                }
            }
        }
        with pytest.raises(ValueError, match="adjacent connected-to-disconnected transition"):
            evl.simulation_event(gap_before_rupture, fps=30.0)

        bad_pts = {
            "technical_checks": {
                "mesh": {
                    "samples": [
                        {"frame": 420, "time_s": 13.5, "measured_geometric_components": 1},
                        {"frame": 421, "time_s": 14.0, "measured_geometric_components": 2},
                    ]
                }
            }
        }
        with pytest.raises(ValueError, match="Legacy measured sample PTS mismatch"):
            evl.simulation_event(bad_pts, fps=30.0)

    def test_bool_and_float_values_are_not_treated_as_int_frames(self):
        metadata = {
            "technical_verification": {
                "actual_path_loss_frame": True,
                "actual_path_loss_time_s": 0.0,
            }
        }
        with pytest.raises(ValueError, match="No applicable measured final through-path loss"):
            evl.simulation_event(metadata, fps=30.0)


# ---------------------------------------------------------------------------
# 3. Upstream 6-group labels -> downstream 28 TAG_COLUMNS mapping
# ---------------------------------------------------------------------------


class TestAnnotationRow:
    def test_complete_fracture_ceramic_grip_root_mapping(self):
        labels = make_six_group_labels(
            材料类别="陶瓷",
            断裂结果="完全断裂",
            单一主要破坏类别="脆性断裂",
            断裂位置="夹口根部",
            夹持异常="未夹紧",
            拍摄异常="拍摄异常",
        )
        metadata = make_sample_metadata(
            labels=labels,
            extra={"observations": {"crack_visible": True}},
        )
        item = {
            "id": "ceramic_grip_01",
            "video_path": "videos/ceramic_grip_01.mp4",
            "annotation_observations": {
                "现象_开裂": {"value": "是", "metadata_field": "observations.crack_visible"}
            },
        }
        event = {"frame_1_based": 361, "time_s": 12.0}

        row = evl.annotation_row(item, metadata, labels, DEFAULT_MEDIA, event)

        assert tuple(row.keys()) == evl.TAG_COLUMNS
        assert len(row) == 28
        assert row["材料类型"] == "其他(无机非)"
        assert row["断裂位置"] == "夹持根部"
        assert row["断裂模式"] == "脆性断裂"
        assert row["清晰度"] == "1280×720"
        assert row["标注状态"] == "已标注·有断裂"
        assert row["断裂状态"] == "发生断裂"
        assert row["断裂时间点"] == 12.0
        assert row["断裂帧_前"] == 359
        assert row["断裂帧_后"] == 360
        assert row["异常_未夹紧"] == "是"
        assert row["异常_视频异常"] == "是"
        assert row["现象_开裂"] == "是"
        assert row["现象_颈缩"] == "无法判断"
        assert "项目确认材料为陶瓷。" in row["标注备注"]
        assert "模拟最终失去贯通连接" in row["标注备注"]

    @pytest.mark.parametrize(
        "result_label,expected_status,expected_state,expected_time,expected_mode,expected_site,note_substr",
        [
            ("未呈现破坏", "已标注·无断裂", "未断裂", "无", "无", "无", None),
            ("局部破坏但仍连接", "已标注·无断裂", "未断裂", "无", "无", "无", "记录到局部破坏，试样末态仍连接。"),
            ("无法确认", "无法判读", "无法判断", None, "无法判断", "无法判断", None),
        ],
    )
    def test_non_complete_fracture_result_mappings(
        self,
        result_label,
        expected_status,
        expected_state,
        expected_time,
        expected_mode,
        expected_site,
        note_substr,
    ):
        labels = make_six_group_labels(
            断裂结果=result_label,
            单一主要破坏类别="不适用" if expected_state == "未断裂" else "无法确认",
            断裂位置="不适用" if expected_state == "未断裂" else "无法确认",
        )
        item = {"id": f"case_{result_label}", "video_path": "videos/x.mp4"}
        row = evl.annotation_row(item, {}, labels, DEFAULT_MEDIA, event=None)

        assert row["标注状态"] == expected_status
        assert row["断裂状态"] == expected_state
        assert row["断裂时间点"] == expected_time
        assert row["断裂模式"] == expected_mode
        assert row["断裂位置"] == expected_site
        assert row["断裂帧_前"] == "无"
        assert row["断裂帧_后"] == "无"
        if note_substr is None:
            assert row["标注备注"] is None
        else:
            assert note_substr in row["标注备注"]

    @pytest.mark.parametrize(
        "special_mode,linked_column",
        [
            ("界面脱粘", "现象_界面分离"),
            ("爆炸性断裂", "异常_爆炸性断裂"),
        ],
    )
    def test_special_mode_links_observation_column_and_detects_conflict(self, special_mode, linked_column):
        labels = make_six_group_labels(材料类别="复材", 单一主要破坏类别=special_mode)
        event = {"frame_1_based": 301, "time_s": 10.0}

        row = evl.annotation_row(
            {"id": "sp_ok", "video_path": "videos/sp.mp4"},
            {},
            labels,
            DEFAULT_MEDIA,
            event,
        )
        assert row["断裂模式"] == "无法判断"
        assert row[linked_column] == "是"
        assert f"项目主模式为{special_mode}。" in row["标注备注"]

        conflict_item = {
            "id": "sp_conflict",
            "video_path": "videos/sp.mp4",
            "annotation_observations": {
                linked_column: {"value": "否", "metadata_field": "evidence.flag"}
            },
        }
        with pytest.raises(ValueError, match="conflicts with confirmed"):
            evl.annotation_row(
                conflict_item,
                {"evidence": {"flag": False}},
                labels,
                DEFAULT_MEDIA,
                event,
            )

    def test_observation_requires_valid_key_value_and_metadata_evidence(self):
        labels = make_six_group_labels()
        event = {"frame_1_based": 301, "time_s": 10.0}

        bad_key_item = {
            "id": "obs_bad_key",
            "video_path": "videos/a.mp4",
            "annotation_observations": {
                "不存在的列": {"value": "是", "metadata_field": "a.b"}
            },
        }
        with pytest.raises(ValueError, match="invalid observation"):
            evl.annotation_row(bad_key_item, {"a": {"b": 1}}, labels, DEFAULT_MEDIA, event)

        bad_val_item = {
            "id": "obs_bad_val",
            "video_path": "videos/a.mp4",
            "annotation_observations": {
                "现象_伸长": {"value": "maybe", "metadata_field": "a.b"}
            },
        }
        with pytest.raises(ValueError, match="invalid observation"):
            evl.annotation_row(bad_val_item, {"a": {"b": 1}}, labels, DEFAULT_MEDIA, event)

        missing_evidence_item = {
            "id": "obs_missing_evidence",
            "video_path": "videos/a.mp4",
            "annotation_observations": {
                "现象_伸长": {"value": "是", "metadata_field": "missing.path"}
            },
        }
        with pytest.raises(ValueError, match="missing observation evidence"):
            evl.annotation_row(missing_evidence_item, {}, labels, DEFAULT_MEDIA, event)


# ---------------------------------------------------------------------------
# 4. Manifest, review queue, and index_summary validation
# ---------------------------------------------------------------------------


class TestValidationReviewAndSummary:
    def test_validation_items_orders_by_member_ids_and_validates_invariants(self):
        index = {
            "validation_dataset": {"id": "v1", "video_count": 2, "member_ids": ["b", "a"]},
            "items": [{"id": "a"}, {"id": "b"}, {"id": "extra"}],
        }
        assert [item["id"] for item in evl.validation_items(index)] == ["b", "a"]

        # Duplicate item ID in items
        with pytest.raises(ValueError, match="Duplicate indexed video ID"):
            evl.validation_items({"items": [{"id": "a"}, {"id": "a"}]})

        # Duplicate member_ids
        with pytest.raises(ValueError, match="Invalid or duplicate validation dataset members"):
            evl.validation_items(
                {
                    "validation_dataset": {"video_count": 2, "member_ids": ["a", "a"]},
                    "items": [{"id": "a"}],
                }
            )

        # video_count mismatch
        with pytest.raises(ValueError, match="count differs from its member list"):
            evl.validation_items(
                {
                    "validation_dataset": {"video_count": 3, "member_ids": ["a", "b"]},
                    "items": [{"id": "a"}, {"id": "b"}],
                }
            )

        # Missing member ID
        with pytest.raises(ValueError, match="Unknown validation dataset members"):
            evl.validation_items(
                {
                    "validation_dataset": {"video_count": 2, "member_ids": ["a", "ghost"]},
                    "items": [{"id": "a"}],
                }
            )

    def test_review_items_validates_pairing_and_id_filename_match(self, tmp_path: Path):
        with pytest.raises(ValueError, match="Review directory not found"):
            list(evl.review_items(tmp_path / "nonexistent"))

        batch = tmp_path / "review" / "batch1"
        batch.mkdir(parents=True)
        (batch / "clip_01.mp4").write_bytes(b"mp4")
        (batch / "clip_01.json").write_text(
            json.dumps({"id": "clip_01", "status": "candidate_awaiting_user_review"}),
            encoding="utf-8",
        )
        items = list(evl.review_items(tmp_path / "review"))
        assert items == [{"id": "clip_01", "status": "candidate_awaiting_user_review"}]

        # Unpaired MP4
        (batch / "orphan.mp4").write_bytes(b"mp4")
        with pytest.raises(ValueError, match="Unpaired review files"):
            list(evl.review_items(tmp_path / "review"))
        (batch / "orphan.mp4").unlink()

        # Unpaired JSON
        (batch / "orphan.json").write_text(json.dumps({"id": "orphan"}), encoding="utf-8")
        with pytest.raises(ValueError, match="Unpaired review files"):
            list(evl.review_items(tmp_path / "review"))
        (batch / "orphan.json").unlink()

        # ID differs from filename
        (batch / "clip_02.mp4").write_bytes(b"mp4")
        (batch / "clip_02.json").write_text(
            json.dumps({"id": "wrong_id", "status": "candidate_awaiting_user_review"}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="Review ID differs from filename"):
            list(evl.review_items(tmp_path / "review"))

    def test_index_summary_counts_statuses_and_rejects_duplicate_ids_across_queues(self, tmp_path: Path):
        index = {
            "schema": "tensile-video-dataset/v1",
            "validation_dataset": {"id": "v1", "video_count": 2, "member_ids": ["v_1", "v_2"]},
            "items": [
                {"id": "v_1", "status": "user_accepted_video"},
                {"id": "v_2", "status": "checked_pending_user_acceptance"},
            ],
        }
        # Without review_dir, schema v1 returns member summary only
        plain = evl.index_summary(index)
        assert plain == {
            "dataset": "v1",
            "member_count": 2,
            "members_by_individual_review_status": {
                "user_accepted_video": 1,
                "checked_pending_user_acceptance": 1,
            },
        }

        # With review_dir
        review_dir = tmp_path / "review"
        batch = review_dir / "batch_a"
        batch.mkdir(parents=True)
        for cid, st in [
            ("cand_1", "candidate_awaiting_user_review"),
            ("cand_2", "visual_effect_accepted_labels_pending"),
            ("cand_3", "rejected_candidate"),
        ]:
            (batch / f"{cid}.mp4").write_bytes(b"mp4")
            (batch / f"{cid}.json").write_text(json.dumps({"id": cid, "status": st}), encoding="utf-8")

        with_queue = evl.index_summary(index, review_dir=review_dir)
        assert with_queue["supplement_pending_review"] == 2
        assert with_queue["supplement_by_status"]["rejected_candidate"] == 1

        # Duplicate ID colliding between validation set and review queue
        (batch / "v_1.mp4").write_bytes(b"mp4")
        (batch / "v_1.json").write_text(
            json.dumps({"id": "v_1", "status": "candidate_awaiting_user_review"}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="Duplicate validation or supplement ID: v_1"):
            evl.index_summary(index, review_dir=review_dir)

    def test_review_items_skips_marked_non_candidate_batch_but_guards_directory_marker(self, tmp_path: Path):
        review_dir = tmp_path / "review"
        standard = review_dir / "visual-space"
        standard.mkdir(parents=True)
        (standard / "clip_01.mp4").write_bytes(b"mp4")
        (standard / "clip_01.json").write_text(
            json.dumps({"id": "clip_01", "status": "candidate_awaiting_user_visual_and_label_review"}),
            encoding="utf-8",
        )

        # Non-candidate reference package with unpaired MP4s and aggregated audit_report.json
        ref_pkg = review_dir / "phase0-reference"
        ref_pkg.mkdir(parents=True)
        (ref_pkg / evl.NON_CANDIDATE_BATCH_MARKER).write_text("# reference only\n", encoding="utf-8")
        (ref_pkg / "pilot_pos.mp4").write_bytes(b"mp4")
        (ref_pkg / "overview.mp4").write_bytes(b"mp4")
        (ref_pkg / "audit_report.json").write_text(
            json.dumps({"schema_version": "phase0-pilot-audit/1", "all_gates_passed": True}),
            encoding="utf-8",
        )
        # Non-directory entry under review/ is ignored cleanly
        (review_dir / "README.md").write_text("# review\n", encoding="utf-8")

        items = list(evl.review_items(review_dir))
        assert items == [{"id": "clip_01", "status": "candidate_awaiting_user_visual_and_label_review"}]

        # A directory named .review-queue-ignore must NOT bypass pairing validation
        bad_pkg = review_dir / "fake-ignore"
        (bad_pkg / evl.NON_CANDIDATE_BATCH_MARKER).mkdir(parents=True)
        (bad_pkg / "orphan.json").write_text(json.dumps({"id": "orphan"}), encoding="utf-8")
        with pytest.raises(ValueError, match="Unpaired review files"):
            list(evl.review_items(review_dir))

    def test_summary_cli_runs_without_openpyxl_in_clean_subprocess(self, tmp_path: Path):
        import subprocess
        import sys

        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema": "tensile-video-dataset/v1",
                    "validation_dataset": {"id": "v1", "video_count": 1, "member_ids": ["v_1"]},
                    "items": [{"id": "v_1", "status": "user_accepted_video"}],
                }
            ),
            encoding="utf-8",
        )
        review_dir = tmp_path / "review"
        batch = review_dir / "batch1"
        batch.mkdir(parents=True)
        (batch / "c_1.mp4").write_bytes(b"mp4")
        (batch / "c_1.json").write_text(
            json.dumps({"id": "c_1", "status": "candidate_awaiting_user_visual_and_label_review"}),
            encoding="utf-8",
        )

        script_path = Path(evl.__file__).resolve()
        probe = (
            "import runpy, sys\n"
            "sys.modules['openpyxl'] = None\n"
            "sys.modules['openpyxl.styles'] = None\n"
            "sys.modules['openpyxl.utils'] = None\n"
            f"sys.argv = [{str(script_path)!r}, '--manifest', {str(manifest_path)!r}, "
            f"'--review-dir', {str(review_dir)!r}, '--summary']\n"
            f"runpy.run_path({str(script_path)!r}, run_name='__main__')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(proc.stdout)
        assert payload["member_count"] == 1
        assert payload["supplement_pending_review"] == 1
