"""Score the entire pinned synthetic v3 suite or a named subset with the Case Assistant."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
from time import perf_counter

from .case_assistant_tools import AssistantAccessError
from .defense_eval_v3 import COMPACTION_CHARS, FINGERPRINT, TOPICS, _verified_copy, evaluate_scenario, load_scenarios
from .defense_v3_backend import digest
from .evaluation_generation import _reviewed_endpoint_scope
from .external_model_grants import configured_model_destination, model_destination
from .generation import generator_from_environment
from .generation_errors import GenerationApprovalRequired, GenerationUnavailable
from .workbench_assistant import assistant_client_from_generator


def _aggregate(rows):
    totals = {k: sum(row.get(k, 0) for row in rows)
              for k in ("steps", "calls", "inspected", "citations", "fabricated_citations",
                        "near_miss", "omitted", "receipts", "gaps", "compacted", "working_state_sent", "passed")}
    checks = sorted({k for row in rows for k in row.get("checks", {})})
    totals["passed_by_check"] = {k: sum(row.get("checks", {}).get(k, False) for row in rows) for k in checks}
    totals.update(total=len(rows), errors=sum("error" in row for row in rows))
    totals["failed"] = totals["total"] - totals["passed"] - totals["errors"]
    return totals


def _card(rows, *, client, full, elapsed):
    breakdown = {topic: _aggregate([r for r in rows if r["topic"] == topic]) for topic in TOPICS
                 if any(r["topic"] == topic for r in rows)}
    return dict(suite="defense-workflow", version=3, fingerprint=FINGERPRINT,
                synthetic=True, full_suite=full, policy="live" if client else "reference",
                adapter=type(client).__name__ if client else "ReferencePolicy",
                model_sha256=digest(client.model) if client else None,
                compaction_chars=COMPACTION_CHARS, elapsed_seconds=round(elapsed, 3),
                aggregates=_aggregate(rows), by_topic=breakdown, rows=rows)


def _markdown(card):
    counts = card["aggregates"]
    lines = ["# Defense workflow v3", "",
             f"Synthetic {'full suite' if card['full_suite'] else 'subset'} with the {card['policy']} policy.",
             "", f"Suite SHA-256 `{card['fingerprint']}`", "",
             f"Adapter `{card['adapter']}` with a {COMPACTION_CHARS:,}-character compaction threshold.",
             (f"Configured model name SHA-256 `{card['model_sha256']}`" if card["model_sha256"] else
              "This scripted run exercises tools and verification. It measures no model quality."),
             "", f"**{counts['passed']}/{counts['total']} passed** in {card['elapsed_seconds']} seconds. "
             f"{counts['failed']} failed scoring and {counts['errors']} had execution errors.", "",
             f"Working state reached the client in {counts['working_state_sent']} investigations. "
             f"Earlier tool responses were compacted in {counts['compacted']}.", "",
             "| Topic | Passed | Errors | Turns | Calls | Cited locations | Invalid references | Receipts | Gaps |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for topic, stats in [*card["by_topic"].items(), ("Total", counts)]:
        lines.append(f"| {topic} | {stats['passed']}/{stats['total']} | {stats['errors']} | "
                     f"{stats['steps']} | {stats['calls']} | {stats['citations']} | "
                     f"{stats['fabricated_citations']} | {stats['receipts']} | {stats['gaps']} |")
    lines.extend(["", "Counts exclude unavailable observations on execution errors.", "",
                  "| Scenario | Result or failed checks | Turns | Milliseconds |", "| --- | --- | ---: | ---: |"])
    for row in card["rows"]:
        failures = [key for key, outcome in row.get("checks", {}).items() if not outcome]
        outcome = row.get("error") or ", ".join(failures) or "pass"
        lines.append(f"| {row['id']} | {outcome} | {row.get('steps', '—')} | {row['latency_ms']} |")
    return "\n".join(lines) + "\n"


def _write(folder, card):
    # Never copy a raw response, prompt, URL, provider diagnostic or API key.
    encoded = json.dumps(card, sort_keys=True, indent=2, allow_nan=False) + "\n"
    for path, content in [(folder / "scorecard.json", encoded), (folder / "scorecard.md", _markdown(card))]:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)


def _attempt(case, client, style):
    started = perf_counter()
    try:
        checked = _verified_copy(case)
        with _reviewed_endpoint_scope(client) if client else nullcontext():
            return evaluate_scenario(checked, client=client, style=style)
    except (GenerationApprovalRequired, AssistantAccessError, PermissionError):
        error = "access_denied"
    except GenerationUnavailable:
        error = "generation_unavailable"
    except Exception:
        # Include every attempted question in the denominator. Exception text
        # could contain a provider payload, a host, or a local path.
        error = "investigation_error"
    return dict(id=case["id"], topic=case["topic"], passed=False, error=error,
                latency_ms=round((perf_counter() - started) * 1000, 2))


def _run(args, live):
    cases = load_scenarios()
    chosen = [row for row in cases if (not args.topic or row["topic"] == args.topic)
              and (args.scenario is None or row["id"] == args.scenario)]
    if not chosen:
        raise ValueError("Unknown scenario")
    verified = [_verified_copy(row) for row in chosen]
    destination = configured_model_destination("generation") if live else None
    if destination is not None and not args.confirm_remote:
        print("HTTPS requires --confirm-remote before the schema probe or any synthetic question.", file=sys.stderr)
        return 2
    args.output_dir.mkdir(mode=0o700)
    client, style = None, "openai"
    if live:
        generator = generator_from_environment()
        if getattr(generator, "schema_mode", "") == "refused":
            raise GenerationUnavailable("Schema check failed")
        client, style = assistant_client_from_generator(generator)
        if client.endpoint.startswith("https://"):
            if model_destination("generation", client.endpoint, client.model) != destination:
                raise ValueError("Generator changed")
        elif destination is not None:
            raise ValueError("Generator changed")
    started = perf_counter()
    rows = [_attempt(row, client, style) for row in verified]
    card = _card(rows, client=client, full=len(rows) == len(cases), elapsed=perf_counter() - started)
    _write(args.output_dir, card)
    counts = card["aggregates"]
    print(f"{card['policy']} synthetic v3 {'suite' if card['full_suite'] else 'subset'} "
          f"{counts['passed']}/{counts['total']} passed, {counts['errors']} errors")
    return 2 if counts["errors"] else int(counts["passed"] != counts["total"])


def main(argv=None, *, live=False):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output-dir", required=True, type=Path, help="New private directory in an existing parent")
    choose = parser.add_mutually_exclusive_group()
    choose.add_argument("--topic", choices=TOPICS)
    choose.add_argument("--scenario", help="Run one exact scenario ID")
    if live:
        parser.add_argument("--confirm-remote", action="store_true",
                            help="Permit sending the pinned synthetic workflow to the configured HTTPS generator")
    args = parser.parse_args(argv)
    try:
        return _run(args, live)
    except FileExistsError:
        print("Choose a new output directory. Existing files are preserved.", file=sys.stderr)
    except (GenerationUnavailable, OSError, ValueError):
        print("Check the v3 fingerprint, scenario, output directory and generator configuration.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
