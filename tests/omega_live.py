"""Fresh synthetic workbenches shared by state, durability and trace checks."""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from case_intelligence.case_lifecycle_authority import install_current_session_authority
from case_intelligence.external_model_grants import model_destination
from case_intelligence.generation import UnavailableGenerator
from case_intelligence.identity import IdentityService, PREVIEW_IDENTITIES
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.matter_authority import authorize_matter, require_scope
from case_intelligence.portable_restore import export_matter, restore_matter
from case_intelligence.source_roles import SourceRoleService
from case_intelligence.store_records import WorkspaceProblem
from case_intelligence.workbench import CaseIntelligenceWorkbench
from case_intelligence.workspace_store import WorkspaceStore
from tests.test_review_tools import CleanScanner

ORIGIN = "https://answers.example.test/isolated"
MODEL = "synthetic-reference"
DESTINATION = model_destination("generation", ORIGIN, MODEL)
PHRASE = "Synthetic transfer for independent verification"
MARKER = "Creekstone"


@contextmanager
def isolated():
    """Deny even attempted network or DNS access in the synthetic process."""
    if not __debug__:
        raise RuntimeError("The live invariants require Python assertions")
    if os.environ.get("CASE_INTELLIGENCE_MANAGED_STORAGE_ROOT"):
        raise RuntimeError("Select a disposable environment without managed storage")
    attempts = []

    def blocked(*args, **kwargs):
        attempts.append(1)
        raise AssertionError("An isolated local operation attempted network access")

    settings = {
        **{key: value for key, value in os.environ.items()
           if not key.startswith(("CASE_INTELLIGENCE_", "CASE_REVIEW_", "RECORDBENCH_"))},
        "CASE_INTELLIGENCE_STORAGE_RESERVE_GIB": "0",
        "CASE_INTELLIGENCE_GENERATOR_BACKEND": "openai",
        "CASE_INTELLIGENCE_GENERATOR_SERVER": "vllm",
        "CASE_INTELLIGENCE_GENERATOR_URL": ORIGIN,
        "CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS": "answers.example.test",
        "CASE_INTELLIGENCE_GENERATOR_MODEL": MODEL,
        "CASE_INTELLIGENCE_GENERATOR_SCHEMA_PROBE": "0",
        "CASE_INTELLIGENCE_AUTOMATIC_DISCOVERY": "0",
        "CASE_INTELLIGENCE_TEST_MODE": "1",
    }
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, settings, clear=True))
        for target in ("socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex",
                       "socket.socket.sendto"):
            stack.enter_context(patch(target, blocked))
        yield attempts
        assert not attempts


def open_bench(root: Path):
    """Use the production SQLite migrations, local registry and exact projection."""
    bench = CaseIntelligenceWorkbench(
        root, generator=UnavailableGenerator(), learned_retrieval=False,
        storage_policy=StoragePolicy(reserve_bytes=0), malware_scanner=CleanScanner(),
    )
    # These checks drive the production claim and recovery methods explicitly.
    bench.full_review.close()
    return bench


def login(bench):
    ws = bench.workspace
    identity = IdentityService(ws, bench.runtime_dir, auth_mode="preview", clock=ws.current_time)
    install_current_session_authority(identity)
    return identity


def record_bytes(sequence, credit, *, label=1):
    return (f"{MARKER} register. File {label}. Reading {sequence}. "
            f"Credit {credit}. Additional fee 3.").encode()


def admit(bench, matter, actor, name, raw, *, media="text/plain"):
    """Require the current actor at both sides of the real source registration."""
    ws = bench.workspace
    scope = authorize_matter(ws, matter.matter_id, actor)
    source = bench.source_store(matter)
    with source.mutation_guard():
        require_scope(scope, ws, matter.matter_id, actor)
        doc, _ = source.store_stream(name, media, BytesIO(raw))
        if doc.state != "ready" or doc.digest != sha256(raw).hexdigest():
            raise ValueError("Unexpected admission outcome")
        bench._ensure_source_organizations(matter, source)
        require_scope(scope, ws, matter.matter_id, actor)
    return doc


class LiveMatter:
    """No synthetic SQL inserts. Use actual users, two connections and two matters."""

    def __init__(self, root: Path, *, live=None):
        self._stack = ExitStack()
        try:
            self.attempts = self._stack.enter_context(isolated())
            if live is None:
                private = self._stack.enter_context(TemporaryDirectory(dir=root))
                self.bench = self._stack.enter_context(closing(open_bench(Path(private))))
                self.identity = login(self.bench)
            else:
                self.bench, self.identity = live
                assert self.bench.runtime_dir == root and not self.bench.workspace.all_matters()
            self.ws = self.bench.workspace
            self.signed, self.cookie = self.identity.login_preview(PREVIEW_IDENTITIES[0].subject)
            self.visitor, self.guest_cookie = self.identity.login_preview(PREVIEW_IDENTITIES[1].subject)
            self.owner, self.guest = self.signed.principal_id, self.visitor.principal_id
            self.peer = self._stack.enter_context(closing(WorkspaceStore(self.ws.path)))
            self.matter = self.bench.create_matter("Creekstone review", "", self.owner)
            self.key = self.matter.matter_id
            self.other = self.bench.create_matter("Separate review", "", self.guest)
            self.store = self.bench.source_store(self.matter)
            self.roles = SourceRoleService(self.ws)
            self.other_scope = authorize_matter(self.ws, self.other.matter_id, self.guest)
            self.owner_scope = authorize_matter(self.ws, self.key, self.owner)
            self.note, _ = self.ws.create_notebook_item(
                self.key, self.owner, item_type="note", title="Review", status="needs_review",
                body="Original human note", references=())
        except BaseException:
            self.close()
            raise

    def close(self):
        self._stack.close()

    def upload(self, number, amount, *, label=1):
        return admit(self.bench, self.matter, self.owner, f"register-{number}.txt",
                     record_bytes(number, amount, label=label))

    def search(self, query=MARKER, *, actor=None):
        actor = self.owner if actor is None else actor
        scope = authorize_matter(self.peer, self.key, actor)

        def allowed():
            return require_scope(scope, self.peer, self.key, actor).matter_id == self.key

        return self.bench.exact_search(self.matter, query, authorize=allowed, page_size=100)

    def edit(self, workspace, note, body, *, actor=None):
        return workspace.update_notebook_item(
            self.key, self.owner if actor is None else actor, note.item_id, item_type=note.item_type,
            status=note.status, title=note.title, body=body, date_label=note.date_label,
            pinned=bool(note.is_pinned), expected_updated_at=note.updated_at)

    def transfer(self):
        """Restore in the same disposable application under a distinct owner-only ID."""
        with closing(export_matter(self.bench, self.key, self.owner, PHRASE, streaming=True)) as stream:
            restored = restore_matter(self.bench, self.owner, stream, PHRASE)
        assert restored.matter_id not in {self.key, self.other.matter_id}
        assert self.peer.get_matter_by_id(restored.matter_id, self.owner) == restored
        before = sorted(d.digest for d in self.store.documents.values())
        destination = self.bench.source_store(restored)
        after = sorted(sha256(destination.source_path(d.document_id, verify_digest=True).read_bytes()).hexdigest()
                       for d in destination.documents.values())
        assert before == after
        assert not self.ws.model_grants(restored.matter_id)
        try:
            authorize_matter(self.peer, restored.matter_id, self.guest)
        except PermissionError:
            return restored
        raise AssertionError("Transfer inherited the source matter's grants")

    def begin_exit(self):
        first = dict(mode="delete_without_export", session_id=self.signed.session.session_id)
        lifecycle = self.ws.case_lifecycle
        current = lifecycle.begin_exit(self.matter.slug, self.owner, **first)
        try:
            lifecycle.issue_confirmation(self.matter.slug, self.owner, **first)
        except WorkspaceProblem as error:
            assert "seven-day" in str(error)
        else:
            raise AssertionError("Early purge was authorized")
        # Advance only the disposable application clock and obtain a new signed session.
        eligible = datetime.fromisoformat(current.eligible_after.replace("Z", "+00:00"))
        self.ws._clock = lambda: eligible
        self.signed, self.cookie = self.identity.login_preview(PREVIEW_IDENTITIES[0].subject)
        self.visitor, self.guest_cookie = self.identity.login_preview(PREVIEW_IDENTITIES[1].subject)
        return current

    def confirm_exit(self):
        request = dict(mode="delete_without_export", session_id=self.signed.session.session_id)
        nonce = self.ws.case_lifecycle.issue_confirmation(self.matter.slug, self.owner, **request)
        _, ticket = self.bench.begin_matter_purge(
            self.matter.slug, self.owner, self.matter.display_name, token=nonce.token,
            no_backup_acknowledged=True, **request)
        return ticket

    def purge(self):
        assert self.begin_exit().state == "closing"
        ticket = self.confirm_exit()
        assert ticket.state == "purging"
        result = self.bench.execute_matter_purge(self.matter, ticket)
        assert result.state == "deleted"
        assert not (self.bench.storage.matters / self.key).exists()
        assert not (self.bench.storage.purging / ticket.purge_id).exists()
        return result
