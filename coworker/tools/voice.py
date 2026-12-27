"""Speech-to-text — the egress half of the voice/media capability pair.

`transcribe_audio` sends an audio file to the configured OpenAI-compatible endpoint's
transcription API and returns the text. This is the ONE tool in the catalog whose
whole point is uploading user content off-machine, so:

- the capability is classed EGRESS (the request itself carries data off-machine),
- it fails closed without a configured OpenAI key (env `OPENAI_API_KEY` or the
  SecretStore `provider:openai` profile — the same resolution the chat provider uses),
- the endpoint inherits the provider's `base_url` when one is set (OpenAI-compatible
  gateways), and the HTTP client verifies against certifi ∪ OS trust stores.

The desktop app's dictation is a different thing entirely: that records in the Tauri
shell with local whisper-rs and never uploads. This tool is for FILES the agent was
given (meeting recordings, voice notes) — a deliberate, auditable upload.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from ..providers.openai_provider import resolve_api_key
from ..secrets import SecretStore
from .media import resolve_within

# Formats the OpenAI transcription endpoint accepts; 25MB is its per-file cap.
AUDIO_SUFFIXES = {".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".wav", ".webm"}
MAX_AUDIO_BYTES = 25 * 1024 * 1024

_DEFAULT_TRANSCRIBE_MODEL = "whisper-1"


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
