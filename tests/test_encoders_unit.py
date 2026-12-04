from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import independent_batch_encode as batch_enc
import independent_fracture_encode as frac_enc


class TestIndependentBatchEncode:
    def test_refuses_to_overwrite_existing_output(self, tmp_path: Path, monkeypatch):
        out = tmp_path / "out.mp4"
        out.write_bytes(b"existing")
        monkeypatch.setattr(
            sys,
            "argv",
            ["independent_batch_encode.py", "--case", "demo", "--frames", str(tmp_path), "--output", str(out)],
        )
        with pytest.raises(SystemExit, match="Refusing to overwrite"):
            batch_enc.main()

    def test_rejects_missing_input_frame_without_calling_ffmpeg(self, tmp_path: Path, monkeypatch):
        frames = tmp_path / "frames"
        frames.mkdir()
        for i in range(599):
            (frames / f"demo_{i:04d}.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        out = tmp_path / "out.mp4"
        called = False

        def fail_if_called(*args, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("ffmpeg must not be invoked when input frames are missing")

        monkeypatch.setattr(batch_enc.subprocess, "run", fail_if_called)
        monkeypatch.setattr(
            sys,
            "argv",
            ["independent_batch_encode.py", "--case", "demo", "--frames", str(frames), "--output", str(out)],
        )
        with pytest.raises(SystemExit, match="demo_0599\\.png"):
            batch_enc.main()
        assert called is False

    def test_rejects_zero_byte_input_frame_without_calling_ffmpeg(self, tmp_path: Path, monkeypatch):
        frames = tmp_path / "frames"
        frames.mkdir()
        for i in range(599):
            (frames / f"demo_{i:04d}.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (frames / "demo_0599.png").write_bytes(b"")
        out = tmp_path / "out.mp4"
        called = False

        def fail_if_called(*args, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("ffmpeg must not be invoked when an input frame is 0 bytes")

        monkeypatch.setattr(batch_enc.subprocess, "run", fail_if_called)
        monkeypatch.setattr(
            sys,
            "argv",
            ["independent_batch_encode.py", "--case", "demo", "--frames", str(frames), "--output", str(out)],
        )
        with pytest.raises(SystemExit, match="demo_0599\\.png"):
            batch_enc.main()
        assert called is False

    def test_invokes_ffmpeg_when_all_600_nonempty_frames_exist(self, tmp_path: Path, monkeypatch):
        frames = tmp_path / "frames"
        frames.mkdir()
        for i in range(600):
            (frames / f"demo_{i:04d}.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        out = tmp_path / "nested" / "demo.mp4"

        recorded = {}

        def fake_run(cmd, check=False):
            recorded["cmd"] = cmd
            recorded["check"] = check
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(batch_enc.subprocess, "run", fake_run)
        monkeypatch.setattr(
            sys,
            "argv",
            ["independent_batch_encode.py", "--case", "demo", "--frames", str(frames), "--output", str(out)],
        )

        batch_enc.main()
        assert recorded["check"] is True
        assert recorded["cmd"][0] == "ffmpeg"
        assert "-frames:v" in recorded["cmd"]
        assert "600" in recorded["cmd"]
        assert str(out) == recorded["cmd"][-1]
        assert out.parent.is_dir()


class TestIndependentFractureEncode:
    def test_refuses_to_overwrite_existing_output(self, tmp_path: Path, monkeypatch):
        out = tmp_path / "out.mp4"
        out.write_bytes(b"existing")
        monkeypatch.setattr(
            sys,
            "argv",
            ["independent_fracture_encode.py", "--kind", "brittle", "--frames", str(tmp_path), "--output", str(out)],
        )
        with pytest.raises(SystemExit, match="Refusing to overwrite existing output"):
            frac_enc.main()

    def test_brittle_requires_frame_0_and_360_and_invokes_ffmpeg(self, tmp_path: Path, monkeypatch):
        frames = tmp_path / "frames"
        frames.mkdir()
        (frames / "brittle_0000.png").write_bytes(b"png")
        out = tmp_path / "brittle.mp4"

        monkeypatch.setattr(
            sys,
            "argv",
            ["independent_fracture_encode.py", "--kind", "brittle", "--frames", str(frames), "--output", str(out)],
        )
        with pytest.raises(SystemExit, match="Missing 1 input frames"):
            frac_enc.main()

        (frames / "brittle_0360.png").write_bytes(b"png")
        recorded = {}

        def fake_run(cmd, check=False):
            recorded["cmd"] = cmd
            recorded["check"] = check
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(frac_enc.subprocess, "run", fake_run)
        frac_enc.main()
        assert recorded["check"] is True
        assert recorded["cmd"][0] == "ffmpeg"
        assert str(frames / "brittle_0000.png") in recorded["cmd"]
        assert str(frames / "brittle_0360.png") in recorded["cmd"]
        assert str(out) == recorded["cmd"][-1]

    def test_ductile_requires_391_frames_and_invokes_ffmpeg(self, tmp_path: Path, monkeypatch):
        frames = tmp_path / "frames"
        frames.mkdir()
        for i in range(390):
            (frames / f"ductile_{i:04d}.png").write_bytes(b"png")
        out = tmp_path / "ductile.mp4"

        monkeypatch.setattr(
            sys,
            "argv",
            ["independent_fracture_encode.py", "--kind", "ductile", "--frames", str(frames), "--output", str(out)],
        )
        with pytest.raises(SystemExit, match="Missing 1 input frames"):
            frac_enc.main()

        (frames / "ductile_0390.png").write_bytes(b"png")
        recorded = {}

        def fake_run(cmd, check=False):
            recorded["cmd"] = cmd
            recorded["check"] = check
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(frac_enc.subprocess, "run", fake_run)
        frac_enc.main()
        assert recorded["check"] is True
        assert recorded["cmd"][0] == "ffmpeg"
        assert "trim=end_frame=391" in " ".join(recorded["cmd"])
        assert str(out) == recorded["cmd"][-1]
