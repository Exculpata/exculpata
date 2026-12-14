"""Verify incremental PDF structure without trusting a repair or exposing old text."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from .local_tools import safe_subprocess_env


def revision_review(raw):
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("pdf_revision_helper.py"))],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=safe_subprocess_env(), timeout=35, check=True,
        )
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict(total_pages=None, revisions=[], findings=[], gaps=["pdf_xref_chain_unverified"])
