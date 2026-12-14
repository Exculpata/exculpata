#!/usr/bin/env python3
"""Run the pinned synthetic defense workflow against the configured tool-capable generator."""
from case_intelligence.defense_v3_runner import main


if __name__ == "__main__":
    raise SystemExit(main(live=True))
