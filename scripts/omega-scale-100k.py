#!/usr/bin/env python3
"""Synthetic source-registry and posting crash drill with independently fenced readers."""

import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.omega_scale_drill import run_drill


def run(folder, count, supplement):
    report = run_drill(folder, count=count, delta=supplement)
    if not report["passed"]:
        raise RuntimeError("Operating target missed")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", default=100_000, type=int)
    parser.add_argument("--supplement", default=1000, type=int)
    parser.add_argument("--work-dir", type=Path, help="Preserve a new, private synthetic drill directory")
    args = parser.parse_args()
    if args.documents < 500 or args.supplement < 1:
        parser.error("Use at least 500 sources and one supplemental source")
    if not sys.platform.startswith("linux"):
        parser.error("SIGKILL and peak RAM receipts require Linux")
    if args.work_dir:
        args.work_dir.mkdir(mode=0o700)
        run(args.work_dir, args.documents, args.supplement)
    else:
        with TemporaryDirectory() as folder:
            run(Path(folder), args.documents, args.supplement)


if __name__ == "__main__":
    main()
