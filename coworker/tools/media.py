"""Media file inspection — the read-only half of the voice/media capability pair.

`inspect_media` reports what an audio/image/video file IS (kind, duration, dimensions)
without ever shipping its bytes anywhere. `view_image` is the VISION half: it loads a
workspace image into the model's context so a multimodal model can actually SEE it —
the bytes stay in-session (as message content), never uploaded by this tool itself.
Pure standard library: no new dependencies; the `voice` capability's
`transcribe_audio` is the separate (egress-classed) decision for audio content.
"""

from __future__ import annotations

import base64
import struct
import wave
from pathlib import Path
from typing import Any, Optional

from ..secrets import state_dir

_DEFAULT_STATE_HINT = "unknown format — report the size and magic bytes only"


def resolve_within(workspace: str, roots: Optional[list], path: str) -> tuple[Path, Path]:
    """Resolve `path` inside the workspace (or one of the session roots), the same
    contract read_file uses. Returns (resolved_path, anchor_root); raises ValueError
    when the path escapes every session directory."""
    root = Path(workspace).resolve()
    extra_roots = [Path(str(r.path)).resolve() for r in (roots or [])]
    target = (root / path).resolve()
    home = root
    try:
        target.relative_to(root)
        return target, home
    except ValueError:
        pass
    for r in extra_roots:
        try:
            target.relative_to(r)
            return target, r
        except ValueError:
            continue
    raise ValueError("path escapes the session's directories")


def _inside_state_dir(target: Path) -> bool:
    """True when target is OpenWorker's own state directory — same refusal read_file
    applies: state files must stay out of the model's context."""
    try:
        target.resolve().relative_to(state_dir().resolve())
        return True
    except (ValueError, OSError):
        return False


def _wav_meta(path: Path) -> Optional[dict[str, Any]]:
    try:
        with wave.open(str(path), "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
            return {
                "format": "wav",
                "channels": w.getnchannels(),
                "sample_rate": rate,
                "sample_width_bytes": w.getsampwidth(),
                "duration_s": round(frames / rate, 2) if rate else None,
            }
    except (wave.Error, OSError, EOFError):
        return None


def _png_meta(path: Path) -> Optional[dict[str, Any]]:
    try:
        head = path.open("rb").read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", head[16:24])
    return {"format": "png", "width": width, "height": height}


def _gif_meta(path: Path) -> Optional[dict[str, Any]]:
    try:
        head = path.open("rb").read(10)
    except OSError:
        return None
    if len(head) < 10 or head[:4] not in (b"GIF8",):
        return None
    width, height = struct.unpack("<HH", head[6:10])
    return {"format": "gif", "width": width, "height": height}


def _jpeg_meta(path: Path) -> Optional[dict[str, Any]]:
    """Walk JPEG segments to the first SOFn marker for the dimensions."""
    try:
        with path.open("rb") as fh:
            head = fh.read(2)
            if head != b"\xff\xd8":
                return None
            while True:
                b = fh.read(1)
                if not b:
                    return None
                if b != b"\xff":
                    continue
                marker = fh.read(1)
                if not marker:
                    return None
                m = marker[0]
                if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                    continue  # not a segment with a length
                size_bytes = fh.read(2)
                if len(size_bytes) < 2:
                    return None
                seg_len = struct.unpack(">H", size_bytes)[0]
                if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    payload = fh.read(seg_len - 2)
                    if len(payload) < 5:
                        return None
                    height, width = struct.unpack(">HH", payload[1:5])
                    return {"format": "jpeg", "width": width, "height": height}
                fh.seek(seg_len - 2, 1)
    except OSError:
        return None
    return None


_AUDIO_MAGIC = {
    b"ID3": "mp3",
    b"\xff\xfb": "mp3",
    b"\xff\xf3": "mp3",
    b"OggS": "ogg",
    b"fLaC": "flac",
    b"RIFF": "riff-container",  # WAV is parsed properly above; RIFF here = AVI/WebP
}
_VIDEO_MAGIC = {
    b"\x1a\x45\xdf\xa3": "matroska",  # mkv/webm
}


def _kind_by_magic(path: Path) -> Optional[str]:
    try:
        head = path.open("rb").read(12)
    except OSError:
        return None
    for magic, name in {**_AUDIO_MAGIC, **_VIDEO_MAGIC}.items():
        if head.startswith(magic):
            return name
    return None


def media_tools(workspace: str, roots: Optional[list] = None) -> list:
    """The `media` capability: read-only inspection of audio/image/video files, plus
    `view_image` — load a workspace image into the model's context (vision)."""

    def inspect_media(path: str) -> dict[str, Any]:
        """Report what a media file IS: kind (audio/image/other), size, and whatever
        metadata is cheaply parseable (WAV duration/rate, PNG/GIF/JPEG dimensions).
        Read-only and fully local — no bytes leave the machine. Content work on
        audio (transcription) is the separate `transcribe_audio` tool."""
        try:
            target, home = resolve_within(workspace, roots, path)
        except ValueError as error:
            return {"error": str(error)}
        if not target.is_file():
            return {"error": f"not a file: {path}"}
        result: dict[str, Any] = {
            "path": str(target.relative_to(home)) if home == Path(workspace).resolve() else str(target),
            "size_bytes": target.stat().st_size,
        }
        meta = _wav_meta(target)
        kind = "audio"
        if meta is None:
            meta = _png_meta(target)
            kind = "image"
        if meta is None:
            meta = _gif_meta(target)
        if meta is None:
            meta = _jpeg_meta(target)
        if meta is None:
            by_magic = _kind_by_magic(target)
            if by_magic in ("mp3", "ogg", "flac"):
                kind = "audio"
                meta = {"format": by_magic}
            elif by_magic in ("matroska", "riff-container"):
                kind = "video"
                meta = {"format": by_magic}
            else:
                kind = "unknown"
                meta = {"note": _DEFAULT_STATE_HINT}
        result["kind"] = kind
        result.update(meta)
        return result

    def view_image(path: str) -> dict[str, Any]:
        """Load an image (png/jpeg/gif/webp, ≤5MB) from the workspace INTO your vision
        context — use it when you need to actually SEE a screenshot, diagram, chart, or
        photo, not just know its dimensions. Returns the image attached to this tool
        result; describe what you see factually."""
        try:
            target, home = resolve_within(workspace, roots, path)
        except ValueError as error:
            return {"error": str(error)}
        if not target.is_file():
            return {"error": f"not a file: {path}"}
        if _inside_state_dir(target):
            return {"error": "refusing to read OpenWorker's own state directory"}
        mime = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
        }.get(target.suffix.lower())
        if mime is None:
            return {
                "error": (
                    f"'{target.suffix}' is not a viewable image — supported: png,"
                    " jpg, jpeg, gif, webp"
                )
            }
        data = target.read_bytes()
        if len(data) > 5 * 1024 * 1024:
            return {
                "error": (
                    f"image exceeds the 5MB vision cap ({len(data)} bytes) —"
                    " crop or compress it first"
                )
            }
        encoded = base64.b64encode(data).decode("ascii")
        return {
            "path": str(target.relative_to(home))
            if home == Path(workspace).resolve()
            else str(target),
            "format": mime.removeprefix("image/"),
            "size_bytes": len(data),
            # The engine lifts this sidecar into a vision message next to the tool
            # result (never into the tool result's text, never truncated away).
            "_image_url": f"data:{mime};base64,{encoded}",
        }

    return [inspect_media, view_image]
