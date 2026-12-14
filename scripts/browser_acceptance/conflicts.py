"""Two genuine independent Kerberos sessions over one synthetic source."""

from dataclasses import dataclass
import json
from pathlib import Path
from browser_case_exit import BrowserCaseExit
from browser_navigation import pin_evidence
from case_intelligence.identity import KerberosSettings, KERBEROS_SECRET_HEADER, KERBEROS_USER_HEADER
from .runtime import Browser, Loopback, arguments, downloads_in, scratch, serve, synthetic_app

OWNER = "owner@EXAMPLE.TEST"
ADMIN = "admin@EXAMPLE.TEST"
MEMBER = "member@EXAMPLE.TEST"
SECRET = "synthetic_browser_proxy_secret_" + "0" * 40
ORIGINAL = b"Synthetic source: the blue vehicle arrived at noon.\n"

@dataclass
class SharedReview:
    host: Loopback
    app: object
    downloads: Path
    original: Path

    def browser(self, identity):
        return self.host.browser(downloads=self.downloads, headers={
            KERBEROS_USER_HEADER: identity, KERBEROS_SECRET_HEADER: SECRET})

    def principal(self, subject):
        principal, = (p for p in self.app.state.workbench.workspace.active_principals()
                      if p.provider_subject == subject)
        return principal.principal_id

    def exit(self, owner, matter):
        return BrowserCaseExit(owner, self.host.base, self.app, matter, self.downloads)

    def enroll(self, reviewer: Browser, matter, owner_id):
        reviewer.go("/matters/new")
        member = self.principal(MEMBER)
        self.app.state.workbench.workspace.add_member(matter.matter_id, member, owner_id)
        return member

def run_review(scenario, title, collection, *, administrator=False, generator=None):
    args = arguments()
    with scratch() as root:
        downloads = downloads_in(root)
        original = root / "generated-source.txt"
        original.write_bytes(ORIGINAL)
        app = synthetic_app(root / 'runtime', generator=generator, auth_mode='kerberos',
                  secure_cookie=True, background_ingestion=True,
                  kerberos_settings=KerberosSettings(realm='EXAMPLE.TEST', proxy_secret=SECRET, allowed_groups=frozenset({'reviewers'}), administrator_groups=frozenset({'administrators'})),
                  kerberos_profile_resolver=lambda identity: (identity.split('@')[0].title(), identity.lower()),
                  kerberos_group_resolver=lambda identity: {'administrators'} if identity == ADMIN else {'reviewers'})
        with serve(app, args, shutdown_timeout=15) as host:
            shared = SharedReview(host, app, downloads, original)
            try:
                owner, reviewer = shared.browser(OWNER), shared.browser(ADMIN if administrator else MEMBER)
                slug = owner.new_matter(title)
                owner.go(f"/matters/{slug}/setup")
                owner.fill("[data-upload-collection-name]", collection)
                owner.by_id("source-files").send_keys(str(original))
                owner.wait.until(lambda d: d.css("[data-upload-preflight-confirm]").is_enabled())
                owner.click("[data-upload-preflight-confirm]")
                bench = app.state.workbench
                owner_id = shared.principal(OWNER)
                matter = bench.matter(slug, owner_id)
                document = owner.wait.until(lambda _: next(
                    (d for d in bench.source_store(matter).documents.values() if d.state == "ready"), None))
                token = bench._support_token(bench._candidate(matter, document, document.parsed_units()[0], 1))
                support = f"/matters/{slug}?support={token}#support-pane"
                owner.go(support)
                pin_evidence(owner, owner.wait, "the blue vehicle arrived at noon")
                checks = ["Browser upload, exact source passage, and saved case note"]
                scenario(shared, owner, reviewer, matter, support, checks)
                assert original.read_bytes() == ORIGINAL
                result = {"passed": True, "completed": len(checks), "checks": checks}
                (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
                print(json.dumps(result))
            except Exception:
                for index, driver in enumerate(host.drivers):
                    driver.screenshot(f"failure-{index}.png")
                raise
