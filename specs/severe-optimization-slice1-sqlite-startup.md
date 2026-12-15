# Severe Optimization — Slice 1: SQLite Migration Consolidation, Schema-Version Fast Path, and Lazy OIDC Imports

## Kickoff

- **Goal (restated in our own words):** Cut Exculpata's cold startup, fresh `WorkspaceStore` creation, and warm database reopen latencies by an order of magnitude (targeting >20x–50x faster `WorkspaceStore` open/create and >25% faster module import) while preserving every single schema invariant, upgrade path, trigger guard, backup/restore guarantee, and network/OIDC security boundary in `docs/IDEAL.md` (A1–A3, L1–L3, E1–E4). User-visible outcome: launching the workbench, opening matters, running CLI commands, and executing local verification workflows feel near-instant instead of stalling for multiple seconds on repeated SQLite DDL and unused OIDC imports.
- **Expected files to touch:**
  - `src/case_intelligence/sqlite_store.py`
  - `src/case_intelligence/workspace_store.py`
  - `src/case_intelligence/case_lifecycle_guards.py`
  - `src/case_intelligence/case_lifecycle_migration.py`
  - `src/case_intelligence/appearance.py`
  - `src/case_intelligence/source_roles.py`
  - `src/case_intelligence/full_text_review_budget.py`
  - `src/case_intelligence/oidc_network_policy.py`
  - `tests/test_workspace_store_startup_optimization.py`
- **Acceptance check:**
  - Fresh `WorkspaceStore` creation drops from ~2,475 ms by >= 5x; warm reopen drops from ~81 ms by >= 8x; cold `import case_intelligence.workbench` avoids eager `_idna` zip compilation (~100 ms saved).
  - `identity.py` network imports remain untouched to preserve `config/egress-allowlist.toml` line-SHA anchors without weakening egress review receipts.
  - Synthetic regression tests prove: warm fast-path matches full migration schema, content-derived epoch invalidates whenever migration/guard SQL changes, external DDL mutation (`ALTER TABLE ... DROP COLUMN`, `DROP TRIGGER`) automatically invalidates the fast path via SQLite's `PRAGMA schema_version` and restores missing columns/triggers, legacy active runs without `source_basis_digest` still fail durably on reopen, unsupported `policy_version` fails closed on fast-path reopen, and non-ASCII IDNA / OIDC error handling remain intact.
  - `make fixture-check`, `make network-contract`, `test_migration_inventory.py`, `test_source_size_ratchet.py`, and workspace/migration/lifecycle/OIDC/import-boundary/transaction-boundary/db-ratchet suites all pass.
- **Issue link:** User-directed multi-slice optimization campaign (branch `opt/severe-optimization-campaign`, aligned with `docs/PRODUCT_NORTH_STAR.md` and `docs/IDEAL.md`).

## Problem

Baseline measurements on `main` (commit `b6121ba`):
- `WorkspaceStore` fresh creation: **2,475 ms** (median of 5)
- `WorkspaceStore` warm reopen: **81.2 ms** (median of 10)
- `import case_intelligence.workbench`: **1,844 ms** (median of 3)

## Root Cause

1. `WorkspaceStore.__init__` re-reads 48+ SQL migration files from disk via `importlib.resources` and invokes `connection.executescript()` 45 times on every database open. Under `PRAGMA journal_mode = WAL` and `PRAGMA synchronous = FULL`, each `executescript()` executes outside an explicit outer transaction, causing hundreds of individual WAL frame syncs on fresh creation and ~80 ms of redundant DDL/pragma/trigger inspection on every warm reopen.
2. `install_content_guards` inspects every `workbench_*` table and re-executes ~150+ `CREATE TRIGGER IF NOT EXISTS` statements unconditionally even when triggers already exist.
3. `WorkspaceStore` leaves SQLite at default `cache_size` and `temp_store`.
4. `oidc_network_policy.py` eagerly imports `case_intelligence._idna` (~100 ms zip+compile) even when only ASCII hostnames or no URLs are validated. (`identity.py` network imports are intentionally kept top-level to preserve `config/egress-allowlist.toml` line-SHA anchors.)

## Approach

1. **In-memory cached literal SQL statement splitting (`sqlite_store.py`, `source_roles.py`, `case_lifecycle_migration.py`, `appearance.py`):** Cache parsed SQL statements via `@functools.cache` using literal `resources.files('case_intelligence').joinpath(...)` declarations that satisfy `tests/test_migration_inventory.py` and keep `workspace_store.py` well under its 424-line composition-root ratchet.
2. **Single-transaction migration execution:** On fresh or unmigrated databases, apply all SQLite migrations, additive columns, and `install_content_guards` inside one `BEGIN IMMEDIATE ... COMMIT` transaction (re-checking the stamp inside the write lock, preserving `0040_case_lifecycle.sql`'s `legacy_alter_table` toggle, and guarding `0047_discovery_identifier_case_uniqueness.sql`'s diagnostic `SELECT`).
3. **Content-derived, tamper-detecting `PRAGMA user_version` + `PRAGMA schema_version` fast path:** Derive a deterministic epoch (`1..20,000`) from the SHA-256 digest of all migration SQL statements, inline migration logic, and `install_content_guards`, and encode `epoch * 100_000 + (schema_version % 100_000)` into `PRAGMA user_version` (zero new tables). Any new migration, guard edit, or external DDL automatically misses the fast path and runs full idempotent migrations. On a fast-path hit, still run the O(1) read-only data checks (`policy_version`, unbudgeted legacy full-text ledgers, and legacy active review runs).
4. **Safe SQLite performance pragmas:** Set `PRAGMA temp_store = MEMORY` and `PRAGMA cache_size = -32768` (omitting `mmap_size` to avoid `SIGBUS` crash surface) while keeping `journal_mode = WAL`, `synchronous = FULL`, `foreign_keys = ON`, and `busy_timeout = 5000` untouched.
5. **Lazy IDNA import & hoisted network constants:** Load `case_intelligence._idna` inside `ascii_hostname` only when `not host.isascii()` and hoist IPv6/private-network CIDR tuples to module constants in `oidc_network_policy.py`.

## What It Could Break

- **Schema upgrade or restore drills:** A legacy DB (`user_version == 0`) or a DB whose column/trigger was dropped offline must still trigger full migration. Protected by binding `user_version` to both a content-derived migration/guard digest and SQLite's auto-incremented `schema_version`, plus explicit regression tests.
- **Case lifecycle writer guards & data checks:** A DB with tampered `policy_version` or a queued review run missing `source_basis_digest` must still fail closed on reopen even without DDL changes. Protected by keeping those O(1) read checks active on every open.
- **Import boundaries (`test_import_boundaries.py`), migration inventory (`test_migration_inventory.py`), source-size ratchet (`test_source_size_ratchet.py`), and network contract (`scripts/network-contract.py`):** Verified by keeping exact package edges and running all checks.
- **OIDC / IDNA verification tests:** `_idna/__init__.py` itself is untouched; all existing OIDC and IDNA tests remain green.

## Proof / Test

- Synthetic regression test `tests/test_workspace_store_startup_optimization.py` verifies fast-path parity, automatic recovery after offline `DROP COLUMN` and `DROP TRIGGER`, content-derived epoch sensitivity, `policy_version` rejection, legacy `source_basis_digest` failure on fast-path reopen, and lazy non-ASCII IDNA resolution.
- Before/after benchmark comparison using the synthetic baseline harness on fresh create, warm reopen, and cold import.
