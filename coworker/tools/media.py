"""Media file inspection — the read-only half of the voice/media capability pair.

`inspect_media` reports what an audio/image/video file IS (kind, duration, dimensions)
without ever shipping its bytes anywhere. `view_image` is the VISION half: it loads a
workspace image into the model's context so a multimodal model can actually SEE it —
the bytes stay in-session (as message content), never uploaded by this tool itself.
Pure standard library: no new dependencies; the `voice` capability's
`transcribe_audio` is the separate (egress-classed) decision for audio content.

`inspect_video` / `extract_frames` extend the same surface to video: metadata via
ffprobe and keyframes via ffmpeg, both discovered on PATH (fail-closed with an
actionable message when absent). Frames ride the `_image_urls` sidecar the engine
lifts into one vision message — local only, nothing is uploaded by these tools.
"""

from __future__ import annotations

import base64
import json
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Optional

from ..secrets import state_dir

_DEFAULT_STATE_HINT = "unknown format — report the size and magic bytes only"
_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".mpeg", ".mpg"}
_MAX_FRAMES = 12
_MAX_TOTAL_FRAME_CHARS = 12_000_000  # data-URL chars across all frames (matches attachments cap)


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


def _ffprobe_meta(path: Path) -> Optional[dict[str, Any]]:
    """ffprobe JSON → the facts a video viewer needs (duration, dimensions, codecs).
    Returns None when ffprobe is not on PATH or the file cannot be probed."""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [
                exe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    try:
        data = json.loads(out.stdout or "{}")
    except ValueError:
        return None
    meta: dict[str, Any] = {}
    fmt = data.get("format") or {}
    raw_duration = fmt.get("duration")
    if raw_duration is not None:
        try:
            meta["duration_s"] = round(float(raw_duration), 2)
        except (TypeError, ValueError):
            pass
    for stream in data.get("streams") or []:
        kind = stream.get("codec_type")
        if kind == "video" and "width" not in meta:
            meta["width"] = stream.get("width")
            meta["height"] = stream.get("height")
            meta["video_codec"] = stream.get("codec_name") or ""
            fps = str(stream.get("avg_frame_rate") or "")
            if "/" in fps:
                num, den = fps.split("/", 1)
                try:
                    if float(den):
                        meta["fps"] = round(float(num) / float(den), 2)
                except ValueError:
                    pass
        elif kind == "audio" and "audio_codec" not in meta:
            meta["audio_codec"] = stream.get("codec_name") or ""
    meta["has_audio"] = "audio_codec" in meta
    return meta or None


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

    def _video_target(path: str) -> tuple[Optional[Path], Optional[Path], Optional[dict[str, Any]]]:
        try:
            target, home = resolve_within(workspace, roots, path)
        except ValueError as error:
            return None, None, {"error": str(error)}
        if not target.is_file():
            return None, None, {"error": f"not a file: {path}"}
        if _inside_state_dir(target):
            return None, None, {"error": "refusing to read OpenWorker's own state directory"}
        return target, home, None

    def inspect_video(path: str) -> dict[str, Any]:
        """Probe a video file: duration, resolution, fps, video/audio codecs, whether
        an audio track exists. Uses ffprobe (must be on PATH — fails closed with an
        actionable message otherwise). Read-only, fully local; to actually SEE the
        video use `extract_frames`, to read its speech use `transcribe_audio`."""
        target, home, error = _video_target(path)
        if error is not None or target is None or home is None:
            return error or {"error": f"not a file: {path}"}
        if target.suffix.lower() not in _VIDEO_SUFFIXES:
            return {
                "error": (
                    f"'{target.suffix}' is not a video container — supported:"
                    f" {', '.join(sorted(_VIDEO_SUFFIXES))}"
                )
            }
        meta = _ffprobe_meta(target)
        if meta is None:
            return {
                "error": (
                    "ffprobe is not available (install ffmpeg and put ffprobe on PATH)"
                    " or the file could not be probed"
                )
            }
        result: dict[str, Any] = {
            "path": str(target.relative_to(home))
            if home == Path(workspace).resolve()
            else str(target),
            "size_bytes": target.stat().st_size,
            **meta,
        }
        return result

    def extract_frames(
        path: str,
        frames: int = 6,
        start_s: float = 0.0,
        end_s: float = 0.0,
        max_width: int = 768,
    ) -> dict[str, Any]:
        """Extract up to 12 evenly spaced keyframes from a video and attach them to
        your vision context (JPEG, scaled to max_width). Use this to SEE what a video
        shows (scenes, slides, a UI walkthrough). The frames are returned as images
        on this tool result; describe what you see factually. For the speech in the
        video use `transcribe_audio` (cloud) or `transcribe_audio_local` (offline).
        Requires ffmpeg + ffprobe on PATH; fails closed otherwise."""
        target, home, error = _video_target(path)
        if error is not None or target is None or home is None:
            return error or {"error": f"not a file: {path}"}
        if target.suffix.lower() not in _VIDEO_SUFFIXES:
            return {
                "error": (
                    f"'{target.suffix}' is not a video container — supported:"
                    f" {', '.join(sorted(_VIDEO_SUFFIXES))}"
                )
            }
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return {
                "error": (
                    "ffmpeg is not on PATH — install ffmpeg to extract video frames"
                )
            }
        meta = _ffprobe_meta(target)
        duration = float(meta.get("duration_s") or 0.0) if meta else 0.0
        if duration <= 0:
            return {
                "error": (
                    "ffprobe is not available or the video has no duration — cannot"
                    " pick frame timestamps (install ffmpeg and put ffprobe on PATH)"
                )
            }
        count = max(1, min(int(frames) if isinstance(frames, int) else 6, _MAX_FRAMES))
        start = max(0.0, float(start_s or 0.0))
        if end_s:
            if float(end_s) <= start:
                return {"error": "end_s must be after start_s and within the video"}
            end = min(float(end_s), duration)
        else:
            end = duration
        if end <= start:
            return {"error": "end_s must be after start_s and within the video"}
        width = max(64, min(int(max_width) if isinstance(max_width, int) else 768, 1600))
        span = end - start
        timestamps = [round(start + (index + 0.5) * span / count, 2) for index in range(count)]

        image_urls: list[str] = []
        kept: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="ow-frames-") as tmp:
            for index, t in enumerate(timestamps):
                out_path = Path(tmp) / f"frame_{index:02d}.jpg"
                try:
                    proc = subprocess.run(
                        [
                            ffmpeg,
                            "-v",
                            "error",
                            "-ss",
                            f"{t:.2f}",
                            "-i",
                            str(target),
                            "-frames:v",
                            "1",
                            "-vf",
                            f"scale=min({width}\\,iw):-2",
                            "-q:v",
                            "4",
                            "-y",
                            str(out_path),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=60,
                        encoding="utf-8",
                        errors="replace",
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    return {"error": f"ffmpeg failed: {exc}"}
                if proc.returncode != 0 or not out_path.is_file():
                    continue
                data = out_path.read_bytes()
                if not data:
                    continue
                url = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
                image_urls.append(url)
                kept.append({"t": t})
        if not image_urls:
            return {"error": "ffmpeg produced no frames for the requested range"}
        if sum(len(url) for url in image_urls) > _MAX_TOTAL_FRAME_CHARS:
            return {
                "error": (
                    "extracted frames exceed the vision size cap — retry with fewer"
                    " frames or a smaller max_width"
                )
            }
        return {
            "path": str(target.relative_to(home))
            if home == Path(workspace).resolve()
            else str(target),
            "duration_s": round(duration, 2),
            "frames": kept,
            "max_width": width,
            "note": "frames are attached to this result as images — describe what you see",
            "_image_urls": image_urls,
        }

    return [inspect_media, view_image, inspect_video, extract_frames]
