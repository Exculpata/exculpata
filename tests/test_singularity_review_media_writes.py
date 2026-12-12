"""Two-connection media regressions against 1b660160d161c7fa741995a84fe788ff49391f0a."""
from contextlib import closing, contextmanager

import pytest

from case_intelligence.workspace_store import WorkspaceProblem, WorkspaceStore
from tests.fixture_write import fixture_write
from tests.test_case_lifecycle import MEMBER, OWNER, setup as setup


@contextmanager
def _before_writer_lock(workspace, action):
    # SQLite traces BEGIN before taking the writer lock. A second connection
    # commits here, deterministically winning the race against the first.
    executed = []

    def trace(sql):
        if sql.strip().upper() == "BEGIN IMMEDIATE" and not executed:
            action()
            executed.append(sql)

    with fixture_write(workspace) as connection:
        connection.set_trace_callback(trace)
    try:
        yield
    finally:
        with fixture_write(workspace) as connection:
            connection.set_trace_callback(None)
        assert len(executed) == 1


@pytest.fixture
def recording(setup):
    workspace, matter, _ = setup
    keys = (matter.matter_id, "a" * 32, "b" * 32)
    segments = [dict(external_segment_id="synthetic", start_ms=0, end_ms=2000,
                     speaker_cluster="A", model_text="Initial statement.")]
    with fixture_write(workspace, media=True):
        job = workspace.queue_media_job(*keys, OWNER, source_sha256="c" * 64,
                                       byte_size=32000, media_type="audio/wav", duration_ms=2000)
        claimed = workspace.claim_media_job("synthetic-worker")
        assert claimed.media_job_id == job.media_job_id
        workspace.import_media_transcript(job.media_job_id, segments=segments, warnings=[], quality={}, provenance={})
        workspace.finish_media_job(job.media_job_id, degraded=False, message="")
    return workspace, keys, workspace.transcript_segments(*keys)[0]


def _edit(workspace, keys, segment, operation, actor, value):
    if operation == "segment":
        workspace.revise_transcript_segment(*keys, segment.segment_id, actor_id=actor,
                                            text=value, expected_revision=0)
    else:
        workspace.revise_speaker_mapping(*keys, segment.speaker_cluster, actor_id=actor,
                                         display_name=value, identity_state="confirmed", expected_revision=0)


@pytest.mark.parametrize("operation", ["segment", "speaker", "create", "delete"])
def test_media_write_denies_revocation_before_writer_lock(recording, operation):
    workspace, keys, segment = recording
    clip = workspace.create_media_clip(*keys, title="Existing", start_ms=0, end_ms=1500, actor_id=OWNER)
    summary = workspace.media_summary(*keys)
    with closing(WorkspaceStore(workspace.path)) as other:
        def revoke():
            other.revoke_member(keys[0], MEMBER, OWNER)

        with _before_writer_lock(workspace, revoke), pytest.raises(KeyError):
            if operation == "create":
                workspace.create_media_clip(*keys, title="Late", start_ms=0, end_ms=1100, actor_id=MEMBER)
            elif operation == "delete":
                workspace.delete_media_clip(keys[0], clip.clip_id, MEMBER)
            else:
                _edit(workspace, keys, segment, operation, MEMBER, "Late")
    assert workspace.transcript_segments(*keys) == (segment,)
    assert workspace.media_summary(*keys) == summary
    assert workspace.media_clips(*keys) == (clip,)


@pytest.mark.parametrize("operation", ["segment", "speaker"])
def test_media_edit_checks_revision_after_writer_lock(recording, operation):
    workspace, keys, segment = recording
    with closing(WorkspaceStore(workspace.path)) as other:
        def edit():
            _edit(other, keys, segment, operation, OWNER, "First")

        with _before_writer_lock(workspace, edit), pytest.raises(WorkspaceProblem, match="changed"):
            _edit(workspace, keys, segment, operation, MEMBER, "Stale")
    current, = workspace.transcript_segments(*keys)
    assert (current.current_text if operation == "segment" else current.speaker_display_name) == "First"


@pytest.mark.parametrize("reclaim", [False, True])
def test_import_cannot_publish_after_worker_attempt_ends(setup, reclaim, monkeypatch):
    workspace, matter, _ = setup
    keys = (matter.matter_id, "a" * 32, "b" * 32)
    with closing(WorkspaceStore(workspace.path)) as other:
        now = workspace._now

        def interrupt():
            with fixture_write(other, media=True):
                other.fail_media_job(job.media_job_id, "Interrupted")
                if reclaim:
                    other.retry_media_job(matter.matter_id, keys[1], MEMBER)
                    assert other.claim_media_job("replacement").attempts == 2
            return now()

        with fixture_write(workspace, media=True):
            job = workspace.queue_media_job(*keys, OWNER, source_sha256="c" * 64,
                                            byte_size=32000, media_type="audio/wav", duration_ms=2000)
            assert workspace.claim_media_job("original").attempts == 1
            monkeypatch.setattr(workspace, "_now", interrupt)
            with pytest.raises(WorkspaceProblem, match="job"):
                workspace.import_media_transcript(
                    job.media_job_id, segments=[dict(external_segment_id="first", start_ms=0,
                                                     end_ms=2000, model_text="Superseded")],
                    warnings=[], quality={}, provenance={},
                )
    assert workspace.media_transcript(*keys) is None
    assert workspace.media_summary(*keys) is None
