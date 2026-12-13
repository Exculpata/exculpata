"""Identical staged bytes, metadata and controlled scanner states for API and UI checks."""
import base64
from pathlib import Path

from case_intelligence.malware_scan import MalwareScanResult, MalwareScannerStatus


class UnavailableCountingScanner:
    def __init__(self) -> None:
        self.status_calls = 0
        self.scan_calls = 0
        self.scripted_statuses: list[str] = []

    def status(self, *, force: bool = False) -> MalwareScannerStatus:
        del force
        self.status_calls += 1
        state = self.scripted_statuses.pop(0) if self.scripted_statuses else 'unavailable'
        return MalwareScannerStatus(state, 'synthetic', message=f'Synthetic scanner is {state}.')

    def scan(self, _path: Path) -> MalwareScanResult:
        self.scan_calls += 1
        return MalwareScanResult("unavailable", "synthetic")


def loose_selection(root: Path) -> list[Path]:
    files = []
    for name, content in (
        ("ready/incident-notes.txt", b"Synthetic intake note.\n"),
        ("ready/damaged.pdf", b"not-a-valid-pdf!!!!"),
        ("attention/scan.png", base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")),
        ("unsupported/messages.zip", b"PK\x03\x04"),
        ("over-limit/oversize.txt", b"x" * 129),
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        files.append(path)
    if [path.stat().st_size for path in files] != [23, 19, 68, 4, 129]:
        raise AssertionError("fixture byte sizes changed")
    return files


class CountingScanner:
    """Supply explicit synthetic scanner outcomes without replacing admission."""

    def __init__(self, outcome="clean", ready=True):
        self.outcome = outcome
        self.ready = ready
        self.calls = []

    def status(self, *, force=False):
        return MalwareScannerStatus("ready" if self.ready else "unavailable", "synthetic")

    @property
    def scan_calls(self):
        return len(self.calls)

    def scan(self, path):
        if not path.is_file():
            raise AssertionError("Scan input was not a staged regular file")
        self.calls.append(path.read_bytes())
        return MalwareScanResult(self.outcome, "synthetic", message="Generated scan outcome")
