"""Console entry points with compatibility notices for historical commands."""

from case_intelligence.legacy_names import (
    LEGACY_STEM,
)

from pathlib import Path
import sys


_DEPRECATED = {
    f"{LEGACY_STEM}": "exculpata",
    f"{LEGACY_STEM}-workbench": "exculpata-workbench",
    "case-intelligence-workbench": "exculpata-workbench",
    f"{LEGACY_STEM}-retrieval-worker": "exculpata-retrieval-worker",
    "case-review-bench": "python -m case_intelligence.review_bench",
}


def _run(main):
    command = Path(sys.argv[0]).name
    # Windows console launchers include an executable suffix.
    if command.endswith(".exe"):
        command = command[:-4]
    replacement = _DEPRECATED.get(command)
    if replacement:
        print(f"Deprecation notice: {command} is deprecated; use {replacement}.",
              file=sys.stderr)
    return main()


def admin():
    from .admin_cli import main
    return _run(main)


def workbench():
    from .workbench import main
    return _run(main)


def retrieval_worker():
    from .retrieval_worker import main
    return _run(main)


def review_bench():
    from .review_bench import main
    return _run(main)
