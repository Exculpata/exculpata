"""Check test fixture sources without executing their import graphs."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import os
import sys
from pathlib import Path

from tests.fixture_write_policy import Violation, check_fixture_writes


# Each pin covers a reviewed fixed-input runtime harness, not a blanket file
# exemption: SQL, ownership and all other structural checks still apply.
REVIEWED_DYNAMIC_PROBES = {
    'tests/fixture_probe.py': '351e19742e54024b04505a3b856bcffc4ad055eb6b8aaa4618ea75ddf58fd1c7',
    'tests/runtime_probes.py': '4672391ca6988567018ae13fd4afd3c3289f32ea747dcd807db96160b1731f9d',
    'tests/test_sandbox_probe.py': '295015f538780aad251aa574f27687d59200f9da929e0e63148615de4f74dfa7',
}
DYNAMIC_RULE = 'dynamic execution is unsupported; use fixed-input reviewed probes or fixture_write()'


REVIEW_FILE = "tests/fixture_operations.csv"
PURPOSES = {"contention", "migration", "restore", "fault", "observer", "negative-control"}


@dataclass(frozen=True)
class Review:
    filename: str
    scope: str
    rule: str
    digest: str
    purpose: str

    @classmethod
    def from_violation(cls, item, purpose):
        if item.structural or not item.digest or not item.scope or purpose not in PURPOSES:
            raise ValueError(f"cannot authorize {item}")
        return cls(item.filename, item.scope, item.rule, item.digest, purpose)

    @property
    def key(self):
        return self.filename, self.scope, self.rule, self.digest


@lru_cache(maxsize=4)
def _read_reviews(contents):
    reviews = []
    for line, fields in enumerate(csv.reader(contents.splitlines(), strict=True), 1):
        if len(fields) != 5:
            raise ValueError(f"{REVIEW_FILE}:{line}: expected path, scope, rule, digest, purpose")
        reviews.append(Review(*fields))
    return tuple(reviews)


def _reviews(root):
    path = Path(root) / REVIEW_FILE
    return _read_reviews(path.read_text(encoding="utf-8")) if path.exists() else ()


def _apply_reviews(filename, violations, reviews):
    records = [record for record in reviews if record.filename == filename]
    remaining = list(violations)
    counts = Counter(record.key for record in records)
    for record in records:
        matches = [item for item in violations if not item.structural and item.digest and
                   (item.filename, item.scope, item.rule, item.digest) == record.key]
        if len(matches) == counts[record.key] == 1 and record.purpose in PURPOSES:
            remaining.remove(matches[0])
        else:
            remaining.append(Violation(filename, matches[0].line if matches else 1,
                f"invalid, duplicate or stale fixture review for {record.scope} in {REVIEW_FILE}", True))
    return remaining


def check_inventory_source(source, filename, *, reviews=None):
    violations = check_fixture_writes(source, filename)
    pinned = REVIEWED_DYNAMIC_PROBES.get(filename)
    if pinned is not None:
        if hashlib.sha256(source.encode()).hexdigest() != pinned:
            violations.append(Violation(filename, 1,
                'reviewed runtime probe changed; review fixed inputs and update its fixture inventory pin', True))
        else:
            violations = [item for item in violations if item.rule != DYNAMIC_RULE]
    if reviews is None:
        reviews = _reviews(Path(__file__).resolve().parents[1])
    return _apply_reviews(filename, violations, reviews)


def inventory_paths(root):
    """Include untracked fixtures, synthetic journeys and the corpus bridge."""
    root = Path(root)
    paths = set((root / 'tests').rglob('*.py'))
    paths.discard(root / 'tests/fixture_write.py')
    paths.update((root / 'scripts').glob('browser-accept-*.py'))
    paths.update((root / 'scripts/browser_acceptance').rglob('*.py'))
    bridge = root / 'scripts/corpus_product.py'
    if bridge.exists():
        paths.add(bridge)
    return sorted(path.relative_to(root) for path in paths)


def _check_file(task):
    root, path, reviews = task
    return check_inventory_source((root / path).read_text(encoding="utf-8"), path.as_posix(), reviews=reviews)


def orphan_reviews(root):
    inventory = {path.as_posix() for path in inventory_paths(root)}
    return [Violation(record.filename, 1, f"orphan review in {REVIEW_FILE}", True)
            for record in _reviews(root) if record.filename not in inventory]


def check_repository_fixtures(root, *, jobs=1):
    root = Path(root)
    reviews = _reviews(root)
    tasks = [(root, path, tuple(r for r in reviews if r.filename == path.as_posix()))
             for path in inventory_paths(root)]
    failures = orphan_reviews(root)
    if jobs > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            for result in pool.map(_check_file, tasks):
                failures.extend(result)
    else:
        for task in tasks:
            failures.extend(_check_file(task))
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    root = parser.parse_args().root
    if not (root / "tests").is_dir():
        parser.error("fixture root must contain tests/")
    failures = check_repository_fixtures(root, jobs=min(4, os.cpu_count() or 1))
    for failure in failures:
        print(failure, file=sys.stderr)
    if not failures:
        print(f"Fixture ownership verified for {len(inventory_paths(root))} sources.")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
