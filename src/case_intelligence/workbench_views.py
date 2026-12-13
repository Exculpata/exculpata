"""Read models, media failure explanations and validated links for the application."""
from __future__ import annotations

from .app_context import query_url as _query_url
from case_intelligence.legacy_names import LEGACY_ENV_PREFIX, LEGACY_STEM
import json
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import parse_qs, urlencode, urlparse
from .compat_env import env
from .citation_highlight import has_readable_highlight, highlight_segments
from .pilot_records import PilotDocument, PilotUnit
from .store.constraints import MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS
from .store_records import (
    MediaClipRecord, MediaJobRecord, MediaSummaryRecord, MediaTranscriptRecord, SpeakerMappingRecord,
    TranscriptSegmentRecord,
)


def _backup_status_projection() -> dict[str, object]:
    """Read one administrator-safe backup receipt, never repository content."""

    configured = env(
        f"{LEGACY_ENV_PREFIX}BACKUP_STATUS_FILE",
        f"/srv/{LEGACY_STEM}/.local/state/{LEGACY_STEM}-backup/status.json",
    ).strip()
    path = Path(configured)
    fallback = {
        "state": "not_initialized",
        "tone": "attention",
        "headline": "Backup setup required",
        "message": "No encrypted Exculpata disaster-recovery receipt is available.",
        "completed_at": "",
        "duration_seconds": 0,
        "snapshot_id": "",
        "snapshot_short": "",
        "retention": "14d",
        "stale": True,
    }
    if not configured or not path.is_absolute() or path == Path("/"):
        return fallback
    try:
        metadata = path.stat(follow_symlinks=False)
        if (
            path.is_symlink()
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_size > 65_536
        ):
            return fallback
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return fallback
    if not isinstance(payload, dict):
        return fallback
    state = payload.get("state")
    if state not in {"initialized", "succeeded", "deferred", "failed"}:
        return fallback
    completed_at = payload.get("completed_at")
    if not isinstance(completed_at, str) or len(completed_at) > 40:
        completed_at = ""
    stale = state != "succeeded"
    if state == "succeeded" and completed_at:
        try:
            completed = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
            stale = (
                datetime.now(timezone.utc) - completed.astimezone(timezone.utc)
            ).total_seconds() > 36 * 3_600
        except ValueError:
            stale = True
    snapshot_id = payload.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not re.fullmatch(
        r"[0-9a-f]{0,64}", snapshot_id
    ):
        snapshot_id = ""
    retention = payload.get("retention")
    if not isinstance(retention, str) or not re.fullmatch(r"[0-9]{1,3}d", retention):
        retention = "14d"
    duration = payload.get("duration_seconds")
    if not isinstance(duration, int) or not 0 <= duration <= 7 * 86_400:
        duration = 0
    default_messages = {
        "initialized": "The encrypted repository is ready; its first snapshot has not completed.",
        "succeeded": "Encrypted NAS snapshot and repository verification completed.",
        "deferred": "The quiet-hour backup deferred because background work was active; it will retry.",
        "failed": "The most recent backup needs administrator attention.",
    }
    raw_message = payload.get("message")
    message = (
        " ".join(raw_message.split())[:320]
        if isinstance(raw_message, str) and raw_message.strip()
        else default_messages[state]
    )
    if state == "succeeded" and stale:
        message = (
            "The last successful backup is older than 36 hours. Review the "
            "backup timer and NAS mount."
        )
    return {
        "state": state,
        "tone": "ready" if state == "succeeded" and not stale else "attention",
        "headline": (
            "Protected and current"
            if state == "succeeded" and not stale
            else "Backup needs attention"
        ),
        "message": message,
        "completed_at": completed_at,
        "duration_seconds": duration,
        "snapshot_id": snapshot_id,
        "snapshot_short": snapshot_id[:12],
        "retention": retention,
        "stale": stale,
    }


@dataclass(frozen=True)
class SourceRow:
    document_id: str
    name: str
    relative_path: str
    kind: str
    state: str
    tone: str
    count_label: str
    action_token: str
    retryable: bool
    removable: bool = True
    review_state: str = "unreviewed"
    collection_id: str = ""
    collection_name: str = "Unfiled"
    added_at: str = ""
    byte_size: int = 0
    origin: str = "upload"
    byte_match_count: int = 0
    source_role: str = "unclassified"


@dataclass(frozen=True)
class SourceLibraryPage:
    items: tuple[SourceRow, ...]
    page: int
    page_size: int
    total: int
    total_pages: int
    first_item: int
    last_item: int
    stats: Mapping[str, int]
    type_counts: Mapping[str, int]
    review_counts: Mapping[str, int]
    view: str
    query: str
    status: str
    kind: str
    review: str
    collection_id: str
    source_set_id: str
    sort: str
    folder: str = ""
    same_content: str = ""
    matching_only: bool = False
    comparison_available: bool = True


@dataclass(frozen=True)
class SourceReviewView:
    row: SourceRow
    document: PilotDocument
    unit: PilotUnit | None
    unit_index: int
    unit_count: int
    position_label: str
    previous_href: str
    next_href: str
    embedded_content_href: str


@dataclass(frozen=True)
class MediaReviewView:
    row: SourceRow
    document: PilotDocument
    job: MediaJobRecord | None
    transcript: MediaTranscriptRecord | None
    summary: MediaSummaryRecord | None
    segments: tuple[TranscriptSegmentRecord, ...]
    speakers: tuple[SpeakerMappingRecord, ...]
    clips: tuple[MediaClipRecord, ...]
    playback_href: str
    playback_media_type: str
    playback_is_compatible_copy: bool
    player_kind: str
    start_ms: int
    focus_segment_id: str


@dataclass(frozen=True)
class MediaSummaryFailureView:
    category: str
    explanation: str
    attempt_label: str
    retry_status: str
    recovery: str


def _media_summary_failure_view(
    summary: MediaSummaryRecord | None,
) -> MediaSummaryFailureView | None:
    if summary is None or summary.state != "failed":
        return None
    message = summary.message.casefold()
    if "answering" in message and ("unavailable" in message or "offline" in message):
        category = "Local answering unavailable"
        explanation = (
            "The optional overview could not use the local answer service. "
            "Playback and the full transcript are still ready."
        )
        recovery = "Check local answering status, then try the overview again."
    elif "cited transcript support" in message or "supported points" in message:
        category = "Supported overview not available"
        explanation = (
            "The overview did not retain enough transcript support to show as "
            "reliable orientation. Playback and the full transcript are still ready."
        )
        recovery = "Review or correct the transcript, then try the overview again."
    elif "changed" in message:
        category = "Transcript changed during overview"
        explanation = (
            "The optional overview stopped because its transcript basis changed. "
            "The current transcript and playback remain ready."
        )
        recovery = "Review the current transcript, then try the overview again."
    elif "no passages" in message:
        category = "No transcript passages available"
        explanation = (
            "There was no supported transcript text for the optional overview. "
            "Playback remains available."
        )
        recovery = "Review the transcript state before trying again."
    else:
        category = "Overview generation error"
        explanation = (
            "The optional overview stopped after a local processing error. "
            "Playback and the full transcript are still ready."
        )
        recovery = (
            "Try the overview again; if it repeats, ask an administrator to check "
            "local answering."
        )

    attempts = max(int(summary.attempts), 0)
    limit = MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS
    if attempts >= limit:
        attempt_label = "Automatic recovery limit reached"
        retry_status = (
            f"{attempts} total attempts recorded. Automatic recovery stops after "
            f"attempt {limit}; a deliberate manual retry remains available."
        )
    else:
        remaining = limit - attempts
        attempt_label = f"Attempt {attempts} of {limit}"
        retry_status = (
            f"{remaining} automatic recovery attempt"
            f"{'s' if remaining != 1 else ''} remain."
        )
    return MediaSummaryFailureView(
        category=category,
        explanation=explanation,
        attempt_label=attempt_label,
        retry_status=retry_status,
        recovery=recovery,
    )


@dataclass(frozen=True)
class WorkbenchCitation:
    source_name: str
    location: str
    excerpt: str
    href: str
    support_token: str
    matter_id: str
    document_id: str
    source_version_id: str
    excerpt_digest: str
    chunk_id: str
    unit_number: int
    line_start: int | None
    line_end: int | None
    evidence_kind: str
    bates_label: str = ""

    def staff_payload(self) -> dict[str, str]:
        payload = {
            "source_name": self.source_name,
            "location": self.location,
            "href": self.href,
            "support_token": self.support_token,
            "evidence_kind": self.evidence_kind,
        }
        if self.bates_label:
            payload["bates_label"] = self.bates_label
        return payload


@dataclass(frozen=True)
class SupportView:
    source_name: str
    kind: str
    location: str
    position_label: str
    lines: tuple[str, ...]
    previous_href: str
    next_href: str
    support_token: str
    evidence_kind: str
    source_review_href: str
    playback_href: str
    playback_media_type: str
    player_kind: str
    start_ms: int
    end_ms: int
    autoplay: bool

    @property
    def highlighted_lines(self) -> tuple[tuple[tuple[str, bool], ...], ...]:
        # Mark readable cited text only; OCR symbol noise stays visible unmarked.
        return highlight_segments(self.lines)

    @property
    def has_readable_highlight(self) -> bool:
        return has_readable_highlight(self.highlighted_lines)


_READER_STATE_KEYS = frozenset(
    {"unit", "start_ms", "segment", "q", "speaker", "speaker_review", "flag", "page"})


def _source_browse_href(href: str, browse: str) -> str:
    if not href:
        return href
    parsed = urlparse(href)
    query = parse_qs(parsed.query, keep_blank_values=True)
    query["browse"] = [browse]
    return parsed._replace(query=urlencode(query, doseq=True)).geturl()


def _source_find_href(href: str, find_query: str = "") -> str:
    """Keep find-in-this-file active across section navigation."""
    if not href or not find_query:
        return href
    parsed = urlparse(href)
    query = parse_qs(parsed.query, keep_blank_values=True)
    query["q"] = [find_query]
    return parsed._replace(query=urlencode(query, doseq=True)).geturl()


def _entity_context_href(href: str, origin: str = "") -> str:
    """Carry source-review origin through existing document/section links."""
    if not origin:
        return href
    parsed = urlparse(href)
    query = parse_qs(parsed.query, keep_blank_values=True)
    query["entity_return_to"] = [origin]
    return parsed._replace(query=urlencode(query, doseq=True)).geturl()


def _source_review_return_href(slug: str, origin: str = "") -> str:
    """Expose a direct return only to this matter's local review context."""
    from .review_navigation import matter_return_path
    return matter_return_path(slug, origin)


def _workspace_citation_href(
    citation: object, matter_slug: str, conversation_id: str = "", *, entity_return_to: str = ""
) -> str:
    """Normalize current and historical citations into the in-workspace evidence pane."""

    def citation_value(name: str) -> str:
        if isinstance(citation, Mapping):
            return str(citation.get(name) or "")
        return str(getattr(citation, name, "") or "")

    token = citation_value("support_token")
    raw_href = citation_value("href")
    if not re.fullmatch(r"[0-9a-f]{40}", token):
        try:
            parsed = urlparse(raw_href)
            token = (parse_qs(parsed.query).get("support") or [""])[0]
        except (TypeError, ValueError):
            token = ""
    if re.fullmatch(r"[0-9a-f]{40}", token):
        return _query_url(
            f"/matters/{matter_slug}",
            support=token,
            conversation=conversation_id,
            play="1" if citation_value("evidence_kind") == "transcript" else "",
            entity_return_to=entity_return_to,
        ) + "#support-pane"
    if raw_href.startswith(f"/matters/{matter_slug}"):
        return raw_href
    return _query_url(f"/matters/{matter_slug}", conversation=conversation_id)
