"""Synthetic regression tests for the hashed publication wording gate (#302)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "publication_wording_check", ROOT / "scripts" / "publication_wording_check.py"
)
assert SPEC is not None and SPEC.loader is not None
WORDING = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = WORDING
SPEC.loader.exec_module(WORDING)


def _write_synthetic_list(path: Path, entries: list[dict[str, object]], *, cutoff: str | None = None) -> None:
    payload: dict[str, object] = {"schema_version": 1, "entries": entries}
    if cutoff is not None:
        payload["history_cutoff_commit"] = cutoff
    # fixture-write: synthetic hashed wording list in temporary test directory.
    path.write_text(json.dumps(payload), encoding="utf-8")


def _entry(phrase: str, replacement: str) -> dict[str, object]:
    tokens = WORDING.WORD_RE.findall(phrase.lower())
    return {
        "sha256": hashlib.sha256(" ".join(tokens).encode("utf-8")).hexdigest(),
        "token_count": len(tokens),
        "replacement": replacement,
    }


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def test_wording_check_flags_text_files_and_suggests_neutral_replacement_without_echo(tmp_path: Path) -> None:
    rules_path = tmp_path / "wording.json"
    marker = "synthetic-restricted-phrase"
    _write_synthetic_list(rules_path, [_entry(marker, "criminal defense")])
    rules = WORDING.load_wording_rules(rules_path)

    repo = tmp_path / "repo"
    repo.mkdir()
    # fixture-write: synthetic text input in temporary directory.
    (repo / "notes.md").write_text(f"This mentions {marker.upper()} in prose.\n", encoding="utf-8")
    # fixture-write: synthetic binary media file containing the same bytes should be ignored.
    (repo / "preview.gif").write_bytes(b"GIF89a" + marker.encode("ascii"))
    # fixture-write: synthetic binary blob containing NUL bytes should be ignored.
    (repo / "blob.bin").write_bytes(b"\x00\x01" + marker.encode("ascii"))

    findings = WORDING.scan_tree(repo, rules=rules)
    assert findings == [WORDING.WordingFinding("notes.md", "restricted-wording (use 'criminal defense')")]
    assert marker not in repr(findings)


def test_wording_check_scans_pushed_and_post_cutoff_commit_messages_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Synthetic Author")
    _git(repo, "config", "user.email", "author@example.test")

    marker = "synthetic restricted wording"
    # Historical commit before cutoff (simulates pre-#294 history).
    # fixture-write: synthetic file in temporary git repository.
    (repo / "doc.md").write_text("Clean neutral criminal defense text.\n", encoding="utf-8")
    _git(repo, "add", "doc.md")
    _git(repo, "commit", "-q", "-m", f"Legacy commit with {marker}")
    cutoff = _git(repo, "rev-parse", "HEAD")

    # Clean commit after cutoff.
    # fixture-write: synthetic file update in temporary git repository.
    (repo / "doc.md").write_text("Updated neutral criminal defense text.\n", encoding="utf-8")
    _git(repo, "add", "doc.md")
    _git(repo, "commit", "-q", "-m", "Clean post-cutoff commit")

    rules_path = tmp_path / "wording.json"
    _write_synthetic_list(rules_path, [_entry(marker, "criminal defense")], cutoff=cutoff)
    rules = WORDING.load_wording_rules(rules_path)
    assert WORDING.scan_commit_messages(repo, rules=rules) == []

    # Post-cutoff commit containing restricted wording must fail and name the replacement.
    # fixture-write: synthetic file update in temporary git repository.
    (repo / "doc.md").write_text("Another neutral update.\n", encoding="utf-8")
    _git(repo, "add", "doc.md")
    _git(repo, "commit", "-q", "-m", f"Introduce {marker} in commit message")
    bad_sha = _git(repo, "rev-parse", "HEAD")

    findings = WORDING.scan_commit_messages(repo, rules=rules)
    assert findings == [
        WORDING.WordingFinding(
            f"git:{bad_sha[:12]}:commit-message",
            "restricted-wording (use 'criminal defense')",
        )
    ]

    # Running publication-check.py CLI with --wording-list blocks and prints the neutral replacement.
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "publication-check.py"),
            "--root", str(repo),
            "--wording-list", str(rules_path),
            "--wording-commit-range", f"{cutoff}..{bad_sha}",
            "--skip-history",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "restricted-wording (use 'criminal defense')" in result.stderr
    assert marker not in result.stderr


def test_bundled_wording_list_is_valid_hashed_only_and_clean_on_tree() -> None:
    bundled = ROOT / "scripts" / WORDING.WORDING_LIST_FILENAME
    rules = WORDING.load_wording_rules(bundled)
    assert rules.by_token_count
    assert rules.history_cutoff_commit == "72a9ad744917183eb985e15b917b07db2de3ca20"
    assert WORDING.scan_tree(ROOT, rules=rules) == []


def test_wording_list_loader_fails_closed_on_invalid_or_symlink_inputs(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    # fixture-write: synthetic malformed wording list in temporary directory.
    bad.write_text(json.dumps({"schema_version": 1, "entries": [{"sha256": "not-hex", "token_count": 1, "replacement": "x"}]}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="sha256"):
        WORDING.load_wording_rules(bad)

    link = tmp_path / "link.json"
    link.symlink_to(bad)
    with pytest.raises(RuntimeError, match="unsafe"):
        WORDING.load_wording_rules(link)


def test_wording_findings_preserve_denied_path_redaction(tmp_path: Path) -> None:
    deny_dir_token = "synthetic-private-org-dir"
    marker = "synthetic-restricted-phrase"
    repo = tmp_path / "repo"
    (repo / deny_dir_token).mkdir(parents=True)
    # fixture-write: synthetic file inside an operator-denied directory.
    (repo / deny_dir_token / "notes.md").write_text(f"Text containing {marker}.\n", encoding="utf-8")

    deny_file = tmp_path / "deny.txt"
    # fixture-write: synthetic operator deny file in temporary directory.
    deny_file.write_text(deny_dir_token + "\n", encoding="utf-8")
    deny_file.chmod(0o600)

    rules_path = tmp_path / "wording.json"
    _write_synthetic_list(rules_path, [_entry(marker, "criminal defense")])

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "publication-check.py"),
            "--root", str(repo),
            "--deny-file", str(deny_file),
            "--wording-list", str(rules_path),
            "--skip-history",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "restricted-wording (use 'criminal defense'): tree-entry[1]" in result.stderr
    assert deny_dir_token not in result.stderr
    assert deny_dir_token not in result.stdout
    assert marker not in result.stderr


def test_missing_wording_checker_or_wording_list_fails_closed(tmp_path: Path) -> None:
    import shutil

    clean_repo = tmp_path / "clean-repo"
    clean_repo.mkdir()
    # fixture-write: clean synthetic file in temporary directory.
    (clean_repo / "README.md").write_text("Clean criminal defense documentation.\n", encoding="utf-8")

    valid_list = tmp_path / "valid-wording.json"
    _write_synthetic_list(valid_list, [_entry("synthetic-restricted-phrase", "criminal defense")])

    # 1. Missing publication_wording_check.py must block (even when --wording-list is passed).
    no_checker_dir = tmp_path / "no-checker"
    no_checker_dir.mkdir()
    shutil.copy2(ROOT / "scripts" / "publication-check.py", no_checker_dir / "publication-check.py")
    for extra in ([], ["--wording-list", str(valid_list)]):
        res = subprocess.run(
            [
                sys.executable,
                str(no_checker_dir / "publication-check.py"),
                "--root", str(clean_repo),
                "--skip-history",
                *extra,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 1
        assert "wording-gate-unavailable" in res.stderr

    # 2. Missing bundled publication_wording_list.json must block on default invocation.
    no_list_dir = tmp_path / "no-list"
    no_list_dir.mkdir()
    shutil.copy2(ROOT / "scripts" / "publication-check.py", no_list_dir / "publication-check.py")
    shutil.copy2(ROOT / "scripts" / "publication_wording_check.py", no_list_dir / "publication_wording_check.py")
    res_missing = subprocess.run(
        [
            sys.executable,
            str(no_list_dir / "publication-check.py"),
            "--root", str(clean_repo),
            "--skip-history",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_missing.returncode == 1
    assert "wording-gate-unavailable" in res_missing.stderr

    # 3. Dangling symlink at publication_wording_list.json must also block.
    (no_list_dir / WORDING.WORDING_LIST_FILENAME).symlink_to(tmp_path / "does-not-exist.json")
    res_dangling = subprocess.run(
        [
            sys.executable,
            str(no_list_dir / "publication-check.py"),
            "--root", str(clean_repo),
            "--skip-history",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_dangling.returncode == 1
    assert "wording-gate-unavailable" in res_dangling.stderr

