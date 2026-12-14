#!/usr/bin/env python3
"""Replay unique generated exact queries against isolated, synthetic data."""

import argparse
import json
import os
from pathlib import Path
import sys


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tests.exact_oracle import OracleRun

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", type=int, default=10_000)
    parser.add_argument("--updates", type=int, default=0, help="Time N single commits per delta type and engine")
    parser.add_argument("--postgres", action="store_true", help="Also require an isolated PostgreSQL test schema")
    args = parser.parse_args()
    dsn = os.getenv("CASE_REVIEW_POSTGRES_TEST_DSN") if args.postgres else None
    if args.postgres and not dsn:
        parser.error("--postgres needs CASE_REVIEW_POSTGRES_TEST_DSN")
    if not 1 <= args.queries <= 100_000:
        parser.error("Use 1 to 100,000 queries")
    if not 0 <= args.updates <= 10_000:
        parser.error("Use at most 10,000 updates per type")
    receipt = OracleRun(count=args.queries, dsn=dsn, updates=args.updates).run()
    print(json.dumps(receipt, sort_keys=True))
    if any(stats["p95"] >= 25 for engine in receipt["update_ms"].values() for stats in engine.values()):
        raise SystemExit("Incremental update operating target missed")


if __name__ == "__main__":
    main()
