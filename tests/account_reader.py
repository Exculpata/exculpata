"""Fresh process with a live account reader, isolated from web fixtures."""
from pathlib import Path

from case_intelligence.identity import LocalAccountSettings


def _long_lived_reader(path, ready, changed, queue):
    settings = LocalAccountSettings(Path(path))
    ready.set()
    if not changed.wait(10):
        raise RuntimeError("synthetic reader timed out")
    queue.put(settings.account("alice.admin").display_name)
