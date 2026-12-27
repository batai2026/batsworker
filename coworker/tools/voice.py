"""Speech-to-text — the egress half of the voice/media capability pair, plus the
offline sibling.

`transcribe_audio` sends an audio file to the configured OpenAI-compatible endpoint's
transcription API and returns the text. This is the ONE tool in the catalog whose
whole point is uploading user content off-machine, so:

- the capability is classed EGRESS (the request itself carries data off-machine),
- it fails closed without a configured OpenAI key (env `OPENAI_API_KEY` or the
  SecretStore `provider:openai` profile — the same resolution the chat provider uses),
- the endpoint inherits the provider's `base_url` when one is set (OpenAI-compatible
  gateways), and the HTTP client verifies against certifi ∪ OS trust stores.

`transcribe_audio_local` (capability `voice_local`, READ) is the OFFLINE sibling: it
runs a locally installed whisper backend — the faster-whisper Python package, the
openai-whisper Python package, or a whisper.cpp CLI (whisper-cli) — and no bytes
leave the machine. Fails closed with an actionable message when none is installed.

Separately, the desktop app's dictation records in the Tauri shell with local
whisper-rs and never uploads; these tools are for FILES the agent was given.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from ..providers.openai_provider import resolve_api_key
from ..secrets import SecretStore
from .media import resolve_within

# Formats the OpenAI transcription endpoint accepts; 25MB is its per-file cap.
AUDIO_SUFFIXES = {".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".wav", ".webm"}
MAX_AUDIO_BYTES = 25 * 1024 * 1024

_DEFAULT_TRANSCRIBE_MODEL = "whisper-1"
_DEFAULT_LOCAL_MODEL = "base"  # whisper model name (or a whisper.cpp model path)
_LOCAL_MODEL_ENV = "OPENWORKER_WHISPER_MODEL"


def _openai_client() -> Any:
    """Lazy OpenAI SDK client for transcription: env key first, then the
    SecretStore `provider:openai` profile (same order as the chat provider), with
    the profile's `base_url` honored for OpenAI-compatible gateways."""
    from openai import OpenAI

    from ..net_trust import trust_client

    key = resolve_api_key(None)  # env first
    base_url: Optional[str] = None
    if not key:
        profile = SecretStore().get("provider:openai") or {}
        key = str(profile.get("api_key") or "").strip() or None
        base_url = str(profile.get("base_url") or "").strip() or None
    if not key:
        raise RuntimeError(
            "No OpenAI key configured — set OPENAI_API_KEY in the environment or add"
            " the key in Manage → Settings (transcription uploads audio to that"
            " endpoint)."
        )
    kwargs: dict[str, Any] = {"api_key": key}
    if base_url:
        kwargs["base_url"] = base_url
    kwargs["http_client"] = trust_client()
    return OpenAI(**kwargs)


def _local_backend() -> Optional[str]:
    """Which offline whisper backend is installed on this machine, if any."""
    if importlib.util.find_spec("faster_whisper") is not None:
        return "faster-whisper"
    if importlib.util.find_spec("whisper") is not None:
        return "openai-whisper"
    if shutil.which("whisper-cli") or shutil.which("whisper.cpp"):
        return "whisper.cpp"
    return None


def _transcribe_local_file(
    target: Path, *, language: str, model: str
) -> dict[str, Any]:
    """Run the first available offline backend on `target`. Returns {engine, text};
    raises RuntimeError with actionable guidance when no backend can run."""
    model_name = (
        model or os.environ.get(_LOCAL_MODEL_ENV) or _DEFAULT_LOCAL_MODEL
    ).strip()
    backend = _local_backend()
    if backend == "faster-whisper":
        from faster_whisper import WhisperModel  # type: ignore

        engine = WhisperModel(model_name)
        segments, _info = engine.transcribe(
            str(target), language=language or None
        )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        return {"engine": "faster-whisper", "text": text}
    if backend == "openai-whisper":
        import whisper  # type: ignore

        engine = whisper.load_model(model_name)
        result = engine.transcribe(str(target), language=language or None)
        return {"engine": "openai-whisper", "text": str(result.get("text") or "").strip()}
    if backend == "whisper.cpp":
        exe = shutil.which("whisper-cli") or shutil.which("whisper.cpp") or ""
        model_path = Path(model_name).expanduser()
        if not model_path.is_file():
            raise RuntimeError(
                "whisper.cpp CLI found but no model file — set"
                f" {_LOCAL_MODEL_ENV} to a ggml model path (e.g. ggml-base.bin)"
            )
        cmd = [
            exe,
            "-m",
            str(model_path),
            "-f",
            str(target),
            "-nt",
        ]
        if language:
            cmd += ["-l", language]
        try:
            out = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=900,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"whisper.cpp failed: {exc}")
        if out.returncode != 0:
            raise RuntimeError(
                f"whisper.cpp failed: {(out.stderr or 'unknown error').strip()[:300]}"
            )
        return {"engine": "whisper.cpp", "text": out.stdout.strip()}
    raise RuntimeError(
        "no offline whisper backend is installed — install one of: `pip install"
        " faster-whisper` (Python package), `pip install openai-whisper`, or the"
        " whisper.cpp CLI (whisper-cli, with OPENWORKER_WHISPER_MODEL pointing at a"
        " ggml model file); or use the cloud `transcribe_audio` tool instead"
    )


def voice_local_tools(workspace: str, roots: Optional[list] = None) -> list:
    """The `voice_local` capability: offline speech-to-text for workspace audio."""

    def transcribe_audio_local(
        path: str, language: str = "", model: str = ""
    ) -> dict[str, Any]:
        """Transcribe an audio file ENTIRELY OFFLINE with a locally installed whisper
        backend (faster-whisper / openai-whisper / whisper.cpp CLI) — no bytes leave
        the machine. Use this when audio must stay local or no cloud key is set; it
        fails closed with instructions when no backend is installed. `language` is an
        optional ISO-639-1 hint; `model` overrides the backend model (default from
        OPENWORKER_WHISPER_MODEL or 'base')."""
        try:
            target, home = resolve_within(workspace, roots, path)
        except ValueError as error:
            return {"error": str(error)}
        if not target.is_file():
            return {"error": f"not a file: {path}"}
        if target.suffix.lower() not in AUDIO_SUFFIXES:
            return {
                "error": (
                    f"unsupported audio format '{target.suffix}' — supported:"
                    f" {', '.join(sorted(AUDIO_SUFFIXES))}"
                )
            }
        try:
            result = _transcribe_local_file(
                target, language=language.strip(), model=model.strip()
            )
        except RuntimeError as error:
            return {"error": str(error)}
        except Exception as exc:  # boundary: backend errors become tool errors
            return {"error": f"local transcription failed: {exc}"}
        return {
            "path": str(target.relative_to(home))
            if home == Path(workspace).resolve()
            else str(target),
            "engine": result["engine"],
            "text": result["text"],
        }

    return [transcribe_audio_local]


def voice_tools(workspace: str, roots: Optional[list] = None) -> list:
    """The `voice` capability: speech-to-text for audio files in the workspace."""

    def transcribe_audio(
        path: str, language: str = "", model: str = _DEFAULT_TRANSCRIBE_MODEL
    ) -> dict[str, Any]:
        """Transcribe an audio file (mp3/mp4/mpeg/mpga/m4a/wav/webm, ≤25MB) with the
        configured OpenAI-compatible endpoint and return the text. AUDIO IS UPLOADED
        to that endpoint — this tool is egress by design; do not point it at material
        that must stay on the machine. `language` is an optional ISO-639-1 hint."""
        try:
            target, home = resolve_within(workspace, roots, path)
        except ValueError as error:
            return {"error": str(error)}
        if not target.is_file():
            return {"error": f"not a file: {path}"}
        if target.suffix.lower() not in AUDIO_SUFFIXES:
            return {
                "error": (
                    f"unsupported audio format '{target.suffix}' — supported:"
                    f" {', '.join(sorted(AUDIO_SUFFIXES))}"
                )
            }
        size = target.stat().st_size
        if size > MAX_AUDIO_BYTES:
            return {
                "error": (
                    f"audio file exceeds the 25MB transcription cap"
                    f" ({size} bytes) — split or compress it first"
                )
            }
        try:
            client = _openai_client()
        except RuntimeError as error:
            return {"error": str(error)}
        try:
            with target.open("rb") as fh:
                kwargs: dict[str, Any] = {
                    "model": model or _DEFAULT_TRANSCRIBE_MODEL,
                    "file": (target.name, fh),
                    "response_format": "json",
                }
                if language.strip():
                    kwargs["language"] = language.strip()
                response = client.audio.transcriptions.create(**kwargs)
        except Exception as exc:  # boundary: provider errors become tool errors
            return {"error": f"transcription failed: {exc}"}
        text = getattr(response, "text", None)
        if text is None and isinstance(response, dict):
            text = response.get("text")
        return {
            "path": str(target.relative_to(home))
            if home == Path(workspace).resolve()
            else str(target),
            "model": model or _DEFAULT_TRANSCRIBE_MODEL,
            "text": str(text or ""),
        }

    return [transcribe_audio]
