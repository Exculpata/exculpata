# Long-Form Walkthrough Demo Script (`meridian-ledger`)

This guide gives you a ready-to-run, wholly synthetic white-collar criminal-defense
matter (`demo_data/meridian-ledger/`) designed for a 10–15 minute walkthrough of
Exculpata connected to OpenAI (or any operator-managed HTTPS model API).

Everything in `demo_data/meridian-ledger/` is invented (`@example.test` emails,
synthetic Bates numbers `DEF-000001` through `DEF-000015`, fictional 2034–2035 dates).

## 1. Launch in one command (Solo + OpenAI)

```bash
export OPENAI_API_KEY="sk-..."
.venv/bin/exculpata up \
  --demo meridian-ledger \
  --external-generator openai \
  --external-generator-model gpt-4o \
  --confirm-remote-generator
```

What happens automatically:
- Starts an isolated, loopback-only CONNECT egress relay scoped strictly to `api.openai.com` (the relay never sees `OPENAI_API_KEY`).
- Boots the native SQLite Solo workspace on `http://127.0.0.1:8786`.
- Seeds the **Meridian Coastal Holdings** synthetic matter (if no matters exist yet in the Solo data directory) with **14 items** (13 case records plus 1 DAT production index): pleadings, board minutes, CSV ledgers, email threads, witness interviews, a Brady/Giglio forensic memo, a timestamped transcript, an intentional missing Bates gap (`DEF-000011`–`DEF-000012`), and one deliberately unreadable file (`DEF-000015`). The UI reports **12 searchable** sources because the damaged attachment and stored DAT index are excluded from text search.

> **Laptop disk-space note:** The default production storage reserve is 100 GiB. On a laptop with less than 100 GiB free, set the evaluation storage profile and an explicit reserve before launching:
> ```bash
> export CASE_INTELLIGENCE_STORAGE_PROFILE=evaluation
> export CASE_INTELLIGENCE_STORAGE_RESERVE_GIB=20
> ```

Sign in as **Taylor Morgan** (preview sign-in), open the **Meridian Coastal Holdings** matter, go to **Matter Setup** (`/matters/{slug}/setup#model-grants`, below **Case team**), and click **Approve for this matter** under **External model permissions** for `api.openai.com` and your model.

## 2. Walkthrough beats (recommended recording flow)

### Beat 1 — Landing Briefing & Source Accounting (~2 min)
- Open **Home** and **Sources** to show the Split-Pane Evidence Studio, folder tree (`01-pleadings` through `08-unreadable`), `Cmd+K` quick palette, and `j`/`k` triage.
- Point out `DEF-000015_damaged_attachment.txt`: Exculpata keeps unreadable files visible instead of silently dropping them.

### Beat 2 — The Vision Flagship Question: 10% Stock Ownership Over Time (~3 min)
Ask the **Case Assistant**:
> Did the client Dorian Vale or any other party ever own more than 10% of Meridian Coastal Holdings stock? Show ownership over time, verify the exact math, cite every source, and flag any gaps in the record.

Watch the expandable work trace:
- Calls `list_sources`, `read_source` (`DEF-000001`, `DEF-000002`), `query_table` (`DEF-000003_shareholder_ledger.csv`), and `calculate` with verifiable `CalculationReceipt`s.
- Proves Dorian Vale peaked at **9.60%** (`120,000 / 1,250,000` after the Feb 10, 2035 dilution, and `8.50%` before), whereas **Sable Crest Partners** crossed 10% both pre-dilution (**11.00%**) and post-dilution (**11.20%**).
- Notes that the 15,000 contingent performance options remained unvested/unexercised (`DEF-000002`, `DEF-000014`).

### Beat 3 — Witness Impeachment & Direct vs. Secondhand Accounts (~3 min)
Ask the **Case Assistant**:
> Compare every email, bank record, and witness statement about the March 14, 2035 $185,000 wire to Harborline Advisory LLC. Where do accounts contradict each other, what is direct observation versus secondhand, and what documents are missing?

Highlights:
- Cross-checks the 3-message email thread (`DEF-000006`–`DEF-000008`), bank terminal log (`DEF-000005`, Terminal `T-09` single-terminal override), and interviews (`DEF-000009`, `DEF-000010`).
- Surfaces direct impeachment in `competing_accounts`: Maren Holt's April 2 interview claim (`DEF-000009`) vs. her own contemporaneous March 14 16:48 UTC email (`DEF-000007`) and Talia Chen's direct observation (`DEF-000010`).
- Flags missing Bates **`DEF-000011`** (signed wire authorization form) and **`DEF-000012`** (Flight 418 manifest) plus unreadable **`DEF-000015`** in `gaps`.

### Beat 4 — Brady/Giglio Disclosure Review & Case Memory Proposals (~2 min)
Ask the **Case Assistant**:
> What potential exculpatory or impeachment (Brady/Giglio) material appears in this production, and what follow-up discovery requests should the defense team make?

- Surfaces `DEF-000013_forensic_accounting_memo.txt` (denominator error + Holt prior inconsistent statement) and proposes reviewer-gated case-memory / disclosure entries.
- Use the assistant's proposed case-memory controls directly on the conversation view to accept or dismiss a proposed disclosure/memory entry for the matter.

### Beat 5 — Air-Gapped Offline Courtroom Binder Export (~2 min)
- Save the key findings into a **Report**, then open **Case file** (or **Check export**) and click **Export Offline Courtroom Binder** (`/matters/{slug}/courtroom-binder`). Unlike the regular work-product bundle, the Offline Courtroom Binder packages verified retained originals alongside saved work product and an offline HTML index so counsel can review cited originals and receipts in a courtroom with zero network access.
