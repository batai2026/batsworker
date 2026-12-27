"""The voice/media catalog capabilities + the transcriber role.

- `media` (READ): inspect_media — pure-local metadata for audio/image files.
- `voice` (EGRESS): transcribe_audio — OpenAI-compatible transcription, fails
  closed without a key, refuses unsupported/oversized files.
- `transcriber` (GENERAL_ROLES): voice + files + media, writes transcripts back.
"""

from __future__ import annotations

import struct
import wave

import pytest

from coworker.agents.subagent_roles import GENERAL_ROLES, ROLES, build_role_tools
from coworker.catalog import CATALOG, expand
from coworker.providers.base import ProviderClient
from coworker.tools.media import media_tools
from coworker.tools.voice import voice_tools


def _text_turn(text):
    from coworker.providers import AssistantTurn

    return AssistantTurn(text=text, finish_reason="stop")


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0) if self._turns else _text_turn("(no scripted turn)")

    def capabilities(self, model):
        from coworker.providers import ModelCapabilities

        return ModelCapabilities()


# ------------------------------------------------------------------- fixtures


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "ws"
    d.mkdir()
    return d


def _write_wav(path, seconds=1.0, rate=8000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))


def _write_png(path, width=7, height=3):
    # Minimal valid PNG signature + IHDR (the metadata parse only needs the header).
    ihdr = struct.pack(">II5B", width, height, 8, 2, 0, 0, 0)
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + ihdr
        + struct.pack(">I", 0)  # zero CRC — header-only parse doesn't verify
    )
    path.write_bytes(payload)


def _roots(*paths):
    from coworker.roots import RootDir

    return [RootDir(path=path) for path in paths]


# ------------------------------------------------------------------- media


def test_media_capability_is_vetted_and_read_only():
    from coworker.risk import RiskClass

    cap = CATALOG["media"]
    assert cap.risk == (RiskClass.READ,)
    assert [t.__name__ for t in media_tools("/tmp")] == ["inspect_media"]


def test_inspect_media_wav_metadata(ws):
    wav = ws / "meeting.wav"
    _write_wav(wav, seconds=2.0)
    result = media_tools(str(ws))[0]("meeting.wav")
    assert result["kind"] == "audio" and result["format"] == "wav"
    assert result["sample_rate"] == 8000
    assert result["duration_s"] == 2.0


def test_inspect_media_png_dimensions(ws):
    img = ws / "chart.png"
    _write_png(img)
    result = media_tools(str(ws))[0]("chart.png")
    assert result["kind"] == "image" and result["width"] == 7 and result["height"] == 3


def test_inspect_media_unknown_format_degrades_honestly(ws):
    blob = ws / "song.flac"
    blob.write_bytes(b"fLaC" + b"\x00" * 32)
    result = media_tools(str(ws))[0]("song.flac")
    assert result["kind"] == "audio" and result["format"] == "flac"
    # known magic, but no cheap metadata parse — say so, don't guess fields
    assert "duration_s" not in result

    unknown = ws / "data.bin"
    unknown.write_bytes(b"\xde\xad\xbe\xef" * 8)
    result = media_tools(str(ws))[0]("data.bin")
    assert result["kind"] == "unknown"
    assert "unknown format" in result["note"]


def test_inspect_media_path_safety(ws, tmp_path):
    tools = media_tools(str(ws))
    outside = tmp_path / "outside.wav"
    _write_wav(outside)
    assert "error" in tools[0](str(outside))  # absolute outside → refused
    assert "error" in tools[0]("../outside.wav")
    # multi-root sessions reach their scratch by absolute path
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _write_wav(scratch / "note.wav")
    tools_roots = media_tools(str(ws), roots=_roots(scratch))
    result = tools_roots[0](str(scratch / "note.wav"))
    assert result["kind"] == "audio"


# ------------------------------------------------------------------- voice


def test_voice_capability_is_egress_classed():
    cap = CATALOG["voice"]
    from coworker.risk import RiskClass

    assert RiskClass.EGRESS in cap.risk  # the request carries audio off-machine
    assert [t.__name__ for t in voice_tools("/tmp")] == ["transcribe_audio"]


def test_transcribe_fails_closed_without_a_key(ws, monkeypatch):
    wav = ws / "clip.wav"
    _write_wav(wav)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        "coworker.tools.voice.SecretStore",
        lambda: type("S", (), {"get": staticmethod(lambda p: None)})(),
    )
    result = voice_tools(str(ws))[0]("clip.wav")
    assert "error" in result and "No OpenAI key" in result["error"]


def test_transcribe_refuses_unsupported_and_oversized(ws, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    tools = voice_tools(str(ws))
    (ws / "notes.txt").write_text("not audio", encoding="utf-8")
    assert "unsupported audio format" in tools[0]("notes.txt")["error"]
    big = ws / "big.wav"
    big.write_bytes(b"\x00" * (25 * 1024 * 1024 + 1))
    result = tools[0]("big.wav")
    assert "25MB" in result["error"]


def test_transcribe_happy_path_via_fake_client(ws, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    wav = ws / "interview.m4a"
    _write_wav(wav)  # suffix gates the format, not the bytes

    captured: dict = {}

    class _FakeTranscriptions:
        def create(self, **kwargs):
            captured.update(kwargs)
            file_tuple = kwargs["file"]
            assert file_tuple[0] == "interview.m4a"
            assert kwargs["model"] == "whisper-1"
            return type("R", (), {"text": "Hello from the recording."})()

    class _FakeAudio:
        transcriptions = _FakeTranscriptions()

    class _FakeClient:
        audio = _FakeAudio()

    monkeypatch.setattr(
        "coworker.tools.voice._openai_client", lambda: _FakeClient()
    )
    result = voice_tools(str(ws))[0]("interview.m4a")
    assert result["text"] == "Hello from the recording."
    assert result["path"] == "interview.m4a"
    assert captured["model"] == "whisper-1"


def test_transcribe_language_hint_rides_along(ws, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    wav = ws / "clip.wav"
    _write_wav(wav)
    captured: dict = {}

    class _FakeTranscriptions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return type("R", (), {"text": "hola"})()

    class _FakeAudio:
        transcriptions = _FakeTranscriptions()

    class _FakeClient:
        audio = _FakeAudio()

    monkeypatch.setattr("coworker.tools.voice._openai_client", lambda: _FakeClient())
    result = voice_tools(str(ws))[0]("clip.wav", language="es")
    assert result["text"] == "hola"
    assert captured["language"] == "es"


# ---------------------------------------------------------------- transcriber


def test_transcriber_role_declares_voice_media_files():
    from coworker.agents.subagent_roles import TRANSCRIBER_INSTRUCTIONS

    assert "transcriber" in GENERAL_ROLES and "transcriber" in ROLES
    role = ROLES["transcriber"]
    assert role.capability_ids == ("voice", "files", "media")
    assert role.can_write is True
    assert "UPDATES THE CLOUD" in TRANSCRIBER_INSTRUCTIONS  # the egress warning is in-prompt

    tools = build_role_tools("transcriber", workspace=".")
    names = {getattr(t, "__name__", "") for t in tools}
    assert {"transcribe_audio", "inspect_media", "read_file", "write_file"} <= names


def test_media_and_voice_expand_through_the_catalog(ws):
    # The same expand path personas and custom templates use picks both up.
    tools = expand(["media", "voice"], type("C", (), {"workspace": ws, "executor": None, "todo": None, "roots": None})())
    names = {getattr(t, "__name__", "") for t in tools}
    assert {"inspect_media", "transcribe_audio"} <= names


def test_manifest_accepts_transcriber_for_a_meeting_persona(tmp_path):
    """A meeting-notes persona declares the transcriber role — the manifest accepts
    it alongside the other general roles."""
    from coworker.personas.manifest import parse_manifest

    m = parse_manifest(
        "---\n"
        "id: scribe\n"
        "name: Scribe\n"
        "tools: [files, search]\n"
        "subagents: true\n"
        "subagent_roles: [transcriber, writer]\n"
        "---\n"
        "You turn meetings into notes.\n"
    )
    assert m.subagent_roles == ("transcriber", "writer")


def test_engine_spawns_transcriber_role(tmp_path):
    """End-to-end: an assistant persona's engine spawns `transcriber`; the role's
    toolset carries the egress-classed transcribe tool and the workspace write tools."""
    from coworker.agents.base import Agent
    from coworker.agent import build_engine

    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
    wav = tmp_path / "repo" / "standup.m4a"
    wav.write_bytes(b"\x00" * 64)
    provider = ScriptedProvider(
        [_text_turn("Transcribed standup.m4a into standup.md — see the file.")]
    )
    agent = Agent(
        name="scribe",
        title="Scribe",
        system_prompt="p",
        requires_folder=True,
        subagents=True,
        subagent_roles=("transcriber",),
    )
    engine = build_engine(agent=agent, workspace=tmp_path / "repo", provider=provider)
    try:
        host = engine.subagent_host
        assert set(host.allowed_roles) == {"transcriber"}
        role_tools = build_role_tools("transcriber", workspace=tmp_path / "repo")
        names = {getattr(t, "__name__", "") for t in role_tools}
        assert {"transcribe_audio", "inspect_media", "write_file"} <= names
        result = engine.registry.execute(
            "spawn_subagent",
            {"role": "transcriber", "task": "Transcribe standup.m4a"},
        )
        assert result["ok"] is True, result
        assert result["role"] == "transcriber"
    finally:
        engine.executor.close()
