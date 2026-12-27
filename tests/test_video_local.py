"""Video understanding (inspect_video / extract_frames) and offline transcription.

Video: ffprobe metadata + ffmpeg keyframes → `_image_urls` sidecar → one vision
message with N image parts (engine lifting). Both fail closed with actionable
messages when ffmpeg/ffprobe are absent.

Offline transcription: a locally installed whisper backend (faster-whisper /
openai-whisper / whisper.cpp CLI) — no bytes leave the machine; fails closed with
instructions when none is installed.
"""

from __future__ import annotations

import json
import sys
import types

import pytest

from coworker.agents.subagent_roles import GENERAL_ROLES, ROLES
from coworker.catalog import CATALOG
from coworker.risk import RiskClass
from coworker.tools.media import media_tools
from coworker.tools.voice import voice_local_tools, voice_tools


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "ws"
    d.mkdir()
    return d


def _fake_video(ws):
    video = ws / "demo.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    return video


def _ffprobe_json(duration="12.5", width=1280, height=720, has_audio=True):
    streams = [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": width,
            "height": height,
            "avg_frame_rate": "30000/1001",
        }
    ]
    if has_audio:
        streams.append({"codec_type": "audio", "codec_name": "aac"})
    return json.dumps({"format": {"duration": duration}, "streams": streams})


def _fake_run(ws, *, probe_json: str, jpeg_bytes: bytes = b"\xff\xd8\xff\xd9"):
    """A subprocess.run stand-in: ffprobe → JSON; ffmpeg → write the output file."""

    class _Proc:
        def __init__(self, stdout="", returncode=0):
            self.stdout = stdout
            self.stderr = ""
            self.returncode = returncode

    def run(cmd, **kwargs):
        if cmd and str(cmd[0]).endswith("ffprobe") or "ffprobe" in str(cmd[0]):
            return _Proc(stdout=probe_json)
        # ffmpeg: the output path is the last argument
        out_path = cmd[-1]
        with open(out_path, "wb") as fh:
            fh.write(jpeg_bytes)
        return _Proc()

    return run


# ------------------------------------------------------------------ inspect_video


def test_media_capability_exposes_video_tools():
    names = [t.__name__ for t in media_tools("/tmp")]
    assert names == ["inspect_media", "view_image", "inspect_video", "extract_frames"]


def test_inspect_video_fails_closed_without_ffprobe(ws, monkeypatch):
    _fake_video(ws)
    monkeypatch.setattr("shutil.which", lambda name: None)
    result = {t.__name__: t for t in media_tools(str(ws))}["inspect_video"]("demo.mp4")
    assert "ffprobe is not available" in result["error"]


def test_inspect_video_rejects_non_video_suffix(ws):
    (ws / "notes.txt").write_text("text", encoding="utf-8")
    result = {t.__name__: t for t in media_tools(str(ws))}["inspect_video"]("notes.txt")
    assert "not a video container" in result["error"]


def test_inspect_video_parses_ffprobe_metadata(ws, monkeypatch):
    _fake_video(ws)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("subprocess.run", _fake_run(ws, probe_json=_ffprobe_json()))
    result = {t.__name__: t for t in media_tools(str(ws))}["inspect_video"]("demo.mp4")
    assert result["duration_s"] == 12.5
    assert result["width"] == 1280 and result["height"] == 720
    assert result["video_codec"] == "h264"
    assert result["fps"] == 29.97
    assert result["has_audio"] is True and result["audio_codec"] == "aac"


def test_inspect_video_reports_missing_audio_track(ws, monkeypatch):
    _fake_video(ws)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        "subprocess.run",
        _fake_run(ws, probe_json=_ffprobe_json(has_audio=False)),
    )
    result = {t.__name__: t for t in media_tools(str(ws))}["inspect_video"]("demo.mp4")
    assert result["has_audio"] is False and "audio_codec" not in result


# ----------------------------------------------------------------- extract_frames


def test_extract_frames_fails_closed_without_ffmpeg(ws, monkeypatch):
    _fake_video(ws)
    monkeypatch.setattr(
        "shutil.which", lambda name: None if name == "ffmpeg" else f"/usr/bin/{name}"
    )
    result = {t.__name__: t for t in media_tools(str(ws))}["extract_frames"]("demo.mp4")
    assert "ffmpeg is not on PATH" in result["error"]


def test_extract_frames_returns_evenly_spaced_image_urls(ws, monkeypatch):
    _fake_video(ws)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("subprocess.run", _fake_run(ws, probe_json=_ffprobe_json()))
    result = {t.__name__: t for t in media_tools(str(ws))}["extract_frames"](
        "demo.mp4", frames=4
    )
    assert result["duration_s"] == 12.5
    assert len(result["frames"]) == 4
    assert len(result["_image_urls"]) == 4
    assert all(url.startswith("data:image/jpeg;base64,") for url in result["_image_urls"])
    # evenly spaced midpoints across the whole duration
    times = [f["t"] for f in result["frames"]]
    assert times == sorted(times)
    assert all(0 < t < 12.5 for t in times)
    assert "attached to this result as images" in result["note"]


def test_extract_frames_caps_the_frame_count_and_respects_range(ws, monkeypatch):
    _fake_video(ws)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("subprocess.run", _fake_run(ws, probe_json=_ffprobe_json()))
    tools = {t.__name__: t for t in media_tools(str(ws))}
    capped = tools["extract_frames"]("demo.mp4", frames=99)
    assert len(capped["frames"]) == 12  # _MAX_FRAMES

    ranged = tools["extract_frames"]("demo.mp4", frames=2, start_s=2, end_s=4)
    assert all(2 <= f["t"] <= 4 for f in ranged["frames"])

    bad = tools["extract_frames"]("demo.mp4", start_s=5, end_s=1)
    assert "end_s must be after start_s" in bad["error"]


def test_extract_frames_reports_when_ffmpeg_produces_nothing(ws, monkeypatch):
    _fake_video(ws)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")

    class _Proc:
        def __init__(self, returncode=1, stdout=""):
            self.stdout = stdout
            self.stderr = "boom"
            self.returncode = returncode

    def run(cmd, **kwargs):
        if "ffprobe" in str(cmd[0]):
            return _Proc(returncode=0, stdout=_ffprobe_json())
        return _Proc()

    monkeypatch.setattr("subprocess.run", run)
    result = {t.__name__: t for t in media_tools(str(ws))}["extract_frames"]("demo.mp4")
    assert "no frames" in result["error"]


# ------------------------------------------------------- engine: multiple images


def test_engine_lifts_multiple_images_into_one_vision_message(ws):
    from coworker.engine import TurnEngine
    from coworker.permissions import Mode, PermissionEngine
    from coworker.providers import ModelCapabilities, ProviderClient

    class _Noop(ProviderClient):
        def complete(self, **kwargs):
            raise NotImplementedError

        def capabilities(self, model):
            return ModelCapabilities()

    engine = TurnEngine(
        provider=_Noop(),
        registry=type("R", (), {"names": staticmethod(lambda: [])})(),
        permissions=PermissionEngine(workspace_root=ws, mode=Mode.INTERACTIVE),
        model="m",
    )
    call = type(
        "TC", (), {"id": "call_f", "name": "extract_frames", "arguments": {}}
    )()
    result = {
        "path": "demo.mp4",
        "frames": [{"t": 1.0}, {"t": 3.0}],
        "_image_urls": ["data:image/jpeg;base64,AAAA", "data:image/jpeg;base64,BBBB"],
    }
    engine._record_result(call, result, "ok")

    tool_msg = next(m for m in engine.messages if m.get("role") == "tool")
    assert "base64" not in tool_msg["content"]
    assert "frames" in tool_msg["content"]
    vision = [m for m in engine.messages if m.get("role") == "user"]
    assert len(vision) == 1
    parts = vision[0]["content"]
    image_parts = [p for p in parts if p["type"] == "image_url"]
    assert len(image_parts) == 2
    assert image_parts[0]["image_url"]["url"].endswith("AAAA")
    assert "2 images" in parts[-1]["text"]


# ----------------------------------------------------------- offline transcription


def test_voice_local_capability_is_read_only():
    cap = CATALOG["voice_local"]
    assert cap.risk == (RiskClass.READ,)
    assert [t.__name__ for t in voice_local_tools("/tmp")] == [
        "transcribe_audio_local"
    ]
    # the cloud capability still exposes its own tool
    assert [t.__name__ for t in voice_tools("/tmp")] == ["transcribe_audio"]


def test_local_transcribe_fails_closed_without_a_backend(ws, monkeypatch):
    wav = ws / "clip.wav"
    wav.write_bytes(b"RIFF....WAVE")
    monkeypatch.setattr("coworker.tools.voice._local_backend", lambda: None)
    result = voice_local_tools(str(ws))[0]("clip.wav")
    assert "no offline whisper backend" in result["error"]
    assert "faster-whisper" in result["error"]


def test_local_transcribe_refuses_unsupported_suffix(ws):
    (ws / "notes.txt").write_text("x", encoding="utf-8")
    result = voice_local_tools(str(ws))[0]("notes.txt")
    assert "unsupported audio format" in result["error"]


def test_local_transcribe_uses_faster_whisper(ws, monkeypatch):
    wav = ws / "clip.wav"
    wav.write_bytes(b"RIFF....WAVE")
    seen: dict = {}

    class _Seg:
        def __init__(self, text):
            self.text = text

    class _Model:
        def __init__(self, name):
            seen["model"] = name

        def transcribe(self, path, language=None):
            seen["path"] = path
            seen["language"] = language
            return [_Seg("hello"), _Seg(" world")], None

    fake = types.SimpleNamespace(WhisperModel=_Model)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr("coworker.tools.voice._local_backend", lambda: "faster-whisper")

    result = voice_local_tools(str(ws))[0]("clip.wav", language="en")
    assert result["engine"] == "faster-whisper"
    assert result["text"] == "hello world"
    assert seen["language"] == "en"
    assert seen["model"] == "base"


def test_local_transcribe_uses_openai_whisper(ws, monkeypatch):
    wav = ws / "clip.wav"
    wav.write_bytes(b"RIFF....WAVE")
    seen: dict = {}

    class _Model:
        def transcribe(self, path, language=None):
            seen["path"] = path
            seen["language"] = language
            return {"text": " from openai-whisper "}

    fake = types.SimpleNamespace(load_model=lambda name: _Model())
    monkeypatch.setitem(sys.modules, "whisper", fake)
    monkeypatch.setattr("coworker.tools.voice._local_backend", lambda: "openai-whisper")

    result = voice_local_tools(str(ws))[0]("clip.wav")
    assert result["engine"] == "openai-whisper"
    assert result["text"] == "from openai-whisper"
    assert seen["language"] is None


def test_local_transcribe_uses_whisper_cpp_cli(ws, tmp_path, monkeypatch):
    wav = ws / "clip.wav"
    wav.write_bytes(b"RIFF....WAVE")
    model = tmp_path / "ggml-base.bin"
    model.write_bytes(b"model")
    monkeypatch.setenv("OPENWORKER_WHISPER_MODEL", str(model))
    monkeypatch.setattr("coworker.tools.voice._local_backend", lambda: "whisper.cpp")
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/whisper-cli" if name == "whisper-cli" else None
    )
    captured: dict = {}

    class _Proc:
        stdout = " hello from whisper.cpp "
        stderr = ""
        returncode = 0

    def run(cmd, **kwargs):
        captured["cmd"] = cmd
        return _Proc()

    monkeypatch.setattr("subprocess.run", run)
    result = voice_local_tools(str(ws))[0]("clip.wav", language="de")
    assert result["engine"] == "whisper.cpp"
    assert result["text"] == "hello from whisper.cpp"
    cmd = captured["cmd"]
    assert "-m" in cmd and str(model) in cmd
    assert "-nt" in cmd and "-l" in cmd and "de" in cmd


def test_local_transcribe_whisper_cpp_requires_a_model_file(ws, monkeypatch):
    wav = ws / "clip.wav"
    wav.write_bytes(b"RIFF....WAVE")
    monkeypatch.delenv("OPENWORKER_WHISPER_MODEL", raising=False)
    monkeypatch.setattr("coworker.tools.voice._local_backend", lambda: "whisper.cpp")
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/whisper-cli" if name == "whisper-cli" else None
    )
    result = voice_local_tools(str(ws))[0]("clip.wav")
    assert "OPENWORKER_WHISPER_MODEL" in result["error"]


def test_transcriber_role_includes_offline_voice_capability():
    role = ROLES["transcriber"]
    assert "voice_local" in role.capability_ids
    assert "transcriber" in GENERAL_ROLES
