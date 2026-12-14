#!/usr/bin/env python3
"""Run the synthetic loose-file preflight through the real browser path."""
from browser_acceptance.runtime import ACTOR, arguments, scratch, serve, synthetic_app
from tests.selection_scenarios import UnavailableCountingScanner, loose_selection
import json
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.source_locations import SourceLocationRegistry
from browser_acceptance.selections import check
from browser_acceptance.image_index import review_image_indexes
from browser_acceptance.preview import check_folder_controls, check_response_safety, check_batches, check_keyboard_upload
from browser_acceptance.recovery import cancelled_retry, partial_retry, capacity_accounting, terminal_status, refresh_recovery

def main() -> int:
    args = arguments()
    for label, executable in (('Chrome', args.chrome_binary), ('ChromeDriver', args.chromedriver)):
        if not executable.is_file():
            raise SystemExit(f"{label} executable does not exist: {executable}")
    output = args.output

    scanner = UnavailableCountingScanner()
    report = dict(schema_version=1, acceptance="slice1a-loose-file-preflight", synthetic_only=True, passed=False, checks=[])
    with scratch() as temporary_root:
        files = loose_selection(temporary_root / "fixtures")
        policy = StoragePolicy(matter_quota_bytes=4096, upload_session_bytes=512,
                               media_file_bytes=256, document_file_bytes=128, reserve_bytes=0)
        app = synthetic_app(temporary_root / 'runtime', background_ingestion=True,
                  source_registry=SourceLocationRegistry(), storage_policy=policy, malware_scanner=scanner,
                  malware_scan_mode='extended')
        with serve(app, args, startup_timeout=15) as host:
            driver = host.browser(size='1536,1024', flags=('--force-prefers-reduced-motion', '--disable-gpu'),
                strategy="none", logs={'browser':'ALL', 'performance':'ALL'}, page_timeout=20, script_timeout=60)
            wait = driver.wait
            slug = driver.new_matter("Synthetic Slice 1A Browser Matter", "Generated selection preflight acceptance",
                                     page_load_timeout=20, readiness_timeout=20)
            bench = app.state.workbench
            matter = bench.matter(slug, ACTOR)
            check(bench.workspace.source_collections(matter.matter_id) == (),
                  'new matter unexpectedly has a collection')
            check(bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR) == (),
                  'new matter unexpectedly has an upload session')

            check_folder_controls(driver)
            check_response_safety(driver, scanner, files, temporary_root)
            check_batches(driver, scanner, bench, matter, files)
            cancelled_retry(driver, bench)
            partial_retry(driver, bench)
            capacity_accounting(driver, bench)
            session, upload_items = check_keyboard_upload(driver, scanner, bench, matter, files)
            terminal_status(driver, bench, files)
            refresh_recovery(driver, bench, files)
            report['image_index_intake'] = review_image_indexes(driver, wait, bench)
            javascript_errors = [
                entry
                for entry in driver.get_log("browser")
                if entry.get("level") == "SEVERE" and entry.get("source") == "javascript"
            ]
            check(not javascript_errors, f"browser JavaScript errors: {javascript_errors}")
            report["checks"] = [
                "real matter creation and setup route",
                "folder chooser is hidden without JavaScript and revealed when enhanced",
                "metadata-only API before bytes",
                "malformed or contradictory scanner projections fail the preview closed",
                "malformed matter-capacity projections fail the preview closed",
                "response-originated display paths never reach rendered output",
                "one scanner-availability snapshot across a logical multi-batch review",
                "server-attested safe folder labels distinguish eligible and blocked rows",
                "unsafe paths and missing path attestations never reach rendered output",
                "ten-thousand-row preview uses bounded requests and one consolidated ordered result",
                "cross-batch canonical duplicate accounting",
                "matter capacity bounds the ordered ready subset across batches",
                "blocked rows cannot claim the cross-batch duplicate winner",
                "oversized single descriptor fails locally without echo or request",
                "in-flight later batch aborts without exposing partial results",
                "all five synthetic rows and exact category totals",
                "truthful pending and not-run states",
                "one capability-status check and no content scan before initial confirmation",
                "selection change invalidates and replaces prior preview",
                "failed reselection clears stale rows and totals",
                "clearing an in-flight selection clears busy state",
                "keyboard confirmation uploads only the two eligible files",
                "retained upload path reports malformed PDF as partial",
                "exact-plan cross-refresh resume and fail-closed mismatch recovery",
                "completed stale checkpoint advances through matter-scoped status recovery",
                "partial, cancelled, and missing stale checkpoints recover from batch zero",
                "status transport and projection failures preserve recovery state and start no work",
                "failed stale-session cancellation preserves recovery state and starts no work",
                "changed plan cancels its live stale reservation before fresh batch-zero recovery",
                "collection-only checkpoint cannot skip batch zero or mutate a stale collection",
                "cancelled later-batch checkpoint retries once from a fresh collection",
                "exact partial checkpoint advances without duplicating its completed batch",
                "legacy later-batch checkpoint cannot silently change its frozen plan",
                "exact v4 resume excludes completed batches from capacity accounting",
                "v4 resume mismatch preserves its exact recovery checkpoint",
                "desktop and 390px mobile views have no horizontal overflow",
                "no severe browser JavaScript error",
                "LFP/DII and DAT/OPT controls through both actual selectors, preflight and confirmation",
                "image-index selection retains type, size, count, duplicate and real scanner refusals",
            ]
            report.update(matter_slug=slug, selected_count=5, eligible_count=2, upload_session_state=session.state,
                          upload_item_states=[item.state for item in upload_items], scanner_status_calls=scanner.status_calls,
                          content_scan_calls=scanner.scan_calls, passed=True)
    receipt = json.dumps(report, indent=2, sort_keys=True)
    (output / "result.json").write_text(receipt + "\n", encoding="utf-8")
    print(receipt)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
