"""Bounded media metadata and browser playback decisions."""
from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from .local_tools import resolve_binary, safe_subprocess_env
from .media_formats import local_options, validate_movie
from .upload_contracts import UploadProblem


@dataclass(frozen=True)
class _MediaProbe:
    duration_ms: int
    has_video: bool
    browser_compatible: bool
    has_audio: bool = True
    audio_track_count: int = 1
    video_codec: str = ""
    audio_codec: str = ""
    pixel_format: str = ""

    @property
    def playback_method(self) -> str:
        if not self.has_video or self.browser_compatible:
            return "original"
        if self.video_codec == "h264" and self.pixel_format in {
            "yuv420p",
            "yuvj420p",
        }:
            if self.audio_codec in {"aac", "mp3", ""}:
                return "remux"
            return "audio_only"
        return "full_transcode"


def _queued_playback_message(probe: _MediaProbe) -> str:
    if not probe.has_video:
        return "The original recording is ready to play."
    if probe.playback_method == "original":
        return "The original video is ready without conversion."
    if probe.playback_method == "remux":
        return "Queued to prepare browser playback without re-encoding video."
    if probe.playback_method == "audio_only":
        return "Queued to convert only the audio track for browser playback."
    return "Queued to convert video for browser playback."


def _processing_playback_message(method: str) -> str:
    if method == "remux":
        return "Preparing browser playback without re-encoding video."
    if method == "audio_only":
        return "Converting only the audio track for browser playback."
    return "Converting video for browser playback."


def _ready_playback_message(method: str) -> str:
    if method == "remux":
        return "Browser playback is ready without re-encoding video."
    if method == "audio_only":
        return "Browser playback is ready; only the audio track was converted."
    return "Browser playback is ready after video conversion."


def _browser_playback_command(
    method: str,
    source: Path,
    destination: Path,
    maximum_output_bytes: int,
) -> list[str]:
    command = [
        resolve_binary("ffmpeg") or "/usr/bin/ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
    ]
    if method == "remux":
        command.extend(["-c:v", "copy", "-c:a", "copy"])
    elif method == "audio_only":
        command.extend(
            [
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-ac",
                "2",
            ]
        )
    elif method == "full_transcode":
        command.extend(
            [
                "-vf",
                (
                    "scale=w='min(1920,iw)':h='min(1080,ih)':"
                    "force_original_aspect_ratio=decrease:force_divisible_by=2"
                ),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "24",
                "-maxrate",
                "6000k",
                "-bufsize",
                "12000k",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-ac",
                "2",
            ]
        )
    else:
        raise ValueError("unsupported browser playback method")
    command.extend(
        [
            "-movflags",
            "+faststart",
            "-avoid_negative_ts",
            "make_zero",
            "-threads",
            "2",
            "-fs",
            str(max(int(maximum_output_bytes), 1)),
            "-f",
            "mp4",
            str(destination),
        ]
    )
    return command


def _probe_media(source: Path, media_type: str) -> _MediaProbe:
    """Return bounded technical media facts and a conservative browser decision."""

    environment = safe_subprocess_env()
    options = local_options(media_type)
    try:
        if "mov" in options:
            validate_movie(source)
        completed = subprocess.run(
            [
                resolve_binary("ffprobe") or "/usr/bin/ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type,codec_name,pix_fmt",
                "-of", "json", *options, "--",
                str(source),
            ],
            capture_output=True,
            check=False,
            timeout=30,
            env=environment,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise UploadProblem("That recording could not be inspected safely.") from exc
    if completed.returncode != 0 or len(completed.stdout) > 256 * 1024:
        raise UploadProblem("That file is not readable audio or video media.")
    try:
        payload = json.loads(completed.stdout.decode("utf-8"))
        streams = payload.get("streams") or []
        has_audio = any(item.get("codec_type") == "audio" for item in streams)
        has_video = any(item.get("codec_type") == "video" for item in streams)
        duration = float((payload.get("format") or {}).get("duration") or 0)
    except (AttributeError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UploadProblem("That file is not readable audio or video media.") from exc
    if not (has_audio or has_video) or not math.isfinite(duration) or duration <= 0:
        raise UploadProblem("Media must contain a readable audio track.")
    if duration > 12 * 60 * 60:
        raise UploadProblem("Recordings longer than 12 hours are not supported.", 413)
    browser_compatible = True
    if has_video:
        video_stream = next(
            (item for item in streams if item.get("codec_type") == "video"), {}
        )
        audio_stream = next(
            (item for item in streams if item.get("codec_type") == "audio"), {}
        )
        video_codec = str(video_stream.get("codec_name") or "").casefold()
        audio_codec = str(audio_stream.get("codec_name") or "").casefold()
        pixel_format = str(video_stream.get("pix_fmt") or "").casefold()
        if media_type == "video/mp4":
            browser_compatible = (
                video_codec == "h264"
                and (not has_audio or audio_codec in {"aac", "mp3"})
                and pixel_format in {"yuv420p", "yuvj420p"}
            )
        elif media_type == "video/webm":
            browser_compatible = video_codec in {"vp8", "vp9", "av1"} and (not has_audio or audio_codec in {
                "opus",
                "vorbis",
            })
        else:
            # MOV commonly contains HEVC, ProRes, PCM, or another combination
            # that Chromium cannot decode. Prepare a predictable MP4 rendition.
            browser_compatible = False
    return _MediaProbe(
        duration_ms=max(1, round(duration * 1000)),
        has_video=has_video,
        has_audio=has_audio,
        audio_track_count=sum(item.get("codec_type") == "audio" for item in streams),
        browser_compatible=browser_compatible,
        video_codec=video_codec if has_video else "",
        audio_codec=audio_codec if has_video else "",
        pixel_format=pixel_format if has_video else "",
    )
