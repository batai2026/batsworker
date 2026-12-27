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
    assert [t.__name__ for t in media_tools("/tmp")] == [
        "inspect_media",
        "view_image",
        "inspect_video",
        "extract_frames",
    ]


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


# ----------------------------------------------------------------- view_image


def test_view_image_returns_the_data_url_sidecar(ws):
    img = ws / "shot.png"
    _write_png(img)
    result = media_tools(str(ws))[0]("shot.png")  # inspect_media stays metadata-only
    assert "_image_url" not in result

    tools = {t.__name__: t for t in media_tools(str(ws))}
    viewed = tools["view_image"]("shot.png")
    assert viewed["format"] == "png"
    assert viewed["_image_url"].startswith("data:image/png;base64,")
    assert viewed["size_bytes"] > 0


def test_view_image_refuses_non_images_escapes_and_state_dir(ws, tmp_path, monkeypatch):
    tools = {t.__name__: t for t in media_tools(str(ws))}
    (ws / "doc.txt").write_text("text", encoding="utf-8")
    assert "not a viewable image" in tools["view_image"]("doc.txt")["error"]
    assert "error" in tools["view_image"]("../outside.png")

    # Real overlap shape: the session workspace LIVES under the state dir (the
    # manager's default workspace does), so a workspace-relative path can reach
    # state files — the state-dir refusal must fire before anything is read.
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    from coworker.secrets import state_dir as _sd

    state_ws = _sd() / "workspaces" / "w1"
    state_ws.mkdir(parents=True, exist_ok=True)
    state_img = state_ws / "sneaky.png"
    _write_png(state_img)
    state_tools = {t.__name__: t for t in media_tools(str(state_ws))}
    assert "state directory" in state_tools["view_image"]("sneaky.png")["error"]


def test_record_result_lifts_the_image_into_a_vision_message(ws):
    """The engine turns a tool result's `_image_url` sidecar into a user vision
    message right after the tool result — and the base64 never lands in the tool
    message's text (where it would be truncated and unreadable)."""
    from coworker.engine import TurnEngine
    from coworker.permissions import PermissionEngine, Mode
    from coworker.providers import ProviderClient, ModelCapabilities
    from coworker.tools.media import media_tools

    class _Noop(ProviderClient):
        def complete(self, **kwargs):
            raise NotImplementedError

        def capabilities(self, model):
            return ModelCapabilities()

    img = ws / "shot.png"
    _write_png(img)
    engine = TurnEngine(
        provider=_Noop(),
        registry=type("R", (), {"names": staticmethod(lambda: [])})(),
        permissions=PermissionEngine(workspace_root=ws, mode=Mode.INTERACTIVE),
        model="m",
    )
    tools = {t.__name__: t for t in media_tools(str(ws))}
    result = tools["view_image"]("shot.png")
    call = type("TC", (), {"id": "call_v", "name": "view_image", "arguments": {"path": "shot.png"}})()
    engine._record_result(call, result, "ok")

    tool_msg = next(m for m in engine.messages if m.get("role") == "tool")
    assert "base64" not in tool_msg["content"]  # the payload never rides the text
    vision = next(m for m in engine.messages if m.get("role") == "user")
    parts = vision["content"]
    assert parts[0]["type"] == "image_url"
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_anthropic_folds_the_vision_message_next_to_the_tool_result():
    """Provider parity: the tool-result user message and the vision message fold into
    ONE user message whose content starts with the tool_result blocks (Anthropic's
    ordering rule) and carries the image block after them."""
    from coworker.providers.anthropic_provider import convert_messages

    messages = [
        {"role": "user", "content": "look at the screenshot"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_v", "type": "function", "function": {"name": "view_image", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call_v", "content": "image loaded"},
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                {"type": "text", "text": "(the image above is the result of tool 'view_image')"},
            ],
        },
    ]
    _system, converted = convert_messages(messages)
    folded = [m for m in converted if m["role"] == "user" and any(
        b.get("type") == "tool_result" for b in m["content"]
    )]
    assert len(folded) == 1
    content = folded[0]["content"]
    assert content[0]["type"] == "tool_result"  # tool_result blocks come first
    image_blocks = [b for b in content if b.get("type") == "image"]
    assert len(image_blocks) == 1
    assert image_blocks[0]["source"]["data"] == "AAAA"


# ---------------------------------------------------------------- transcriber


def test_transcriber_role_declares_voice_media_files():
    from coworker.agents.subagent_roles import TRANSCRIBER_INSTRUCTIONS

    assert "transcriber" in GENERAL_ROLES and "transcriber" in ROLES
    role = ROLES["transcriber"]
    assert role.capability_ids == ("voice_local", "voice", "files", "media")
    assert role.can_write is True
    assert "UPLOADS" in TRANSCRIBER_INSTRUCTIONS  # the egress warning is in-prompt

    tools = build_role_tools("transcriber", workspace=".")
    names = {getattr(t, "__name__", "") for t in tools}
    assert {
        "transcribe_audio",
        "transcribe_audio_local",
        "inspect_media",
        "inspect_video",
        "extract_frames",
        "read_file",
        "write_file",
    } <= names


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
