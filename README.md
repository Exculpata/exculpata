<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/wordmark-cyan-transparent-lighttext.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/wordmark-cyan-transparent-darktext.png">
    <img src="docs/assets/brand/wordmark-cyan-dark.png" width="560" alt="Exculpata">
  </picture>
</h1>

<p align="center">your discovery, cited.<br>local-first by default.</p>

<p align="center"><strong>A free, local-first discovery review workspace and AI case harness for defense teams.</strong></p>

Discovery arrives in folders, production loads, emails, spreadsheets, audio, and video. Understanding a case takes more than keyword search or a chat box that guesses.

Exculpata brings your discovery into one self-hosted workspace with a **Split-Pane Evidence Studio**, **one tool-using Case Assistant** that searches, reads originals, queries tables, runs exact math with receipts, cites every piece, and flags what is missing, plus **Brady/Giglio disclosure review** and **Air-Gapped Offline Courtroom Binder** exports.

Run it **100% offline on a laptop in 60 seconds**, connect **OpenAI or any operator-managed HTTPS model API** (cloud or local Ollama / vLLM / llama.cpp / LM Studio) when you want a full AI case team member, or deploy the **hardened multi-user Docker stack** for an office.

> **Community beta prerelease (`v0.1.0-beta.1` / `main`).** Evaluate and contribute using synthetic material only. This prerelease is not a production certification for confidential casework. See [release readiness](docs/RELEASE_READINESS.md), [pilot acceptance](docs/PILOT_ACCEPTANCE.md), and the [beta ethics kit](docs/ethics/DATA_HANDLING.md) ([vendor vetting](docs/ethics/VENDOR_VETTING_CHECKLIST.md), [client disclosure template](docs/ethics/CLIENT_DISCLOSURE_TEMPLATE.md)).

---

## Try Exculpata in 60 seconds (zero Docker)

Requirements: Python 3.12 and `git`.

<a id="try-the-demo"></a>

### 1. Explore the preloaded synthetic demo

```bash
git clone https://github.com/Exculpata/exculpata.git
cd exculpata
make bootstrap
make demo
```

`make demo` loads **Harbor Street** (40 synthetic records—reports, email, CSV, PDFs, and one deliberately damaged file) on `127.0.0.1`, prints a synthetic sign-in (**Taylor Morgan**, no password), and cleans up its temporary data on `Ctrl-C`. No model server or network connection is required.

### 2. Launch a persistent local Solo workspace

```bash
.venv/bin/exculpata up
# Equivalent installer flag:
./install --solo
```

Starts a persistent, loopback-only (`http://127.0.0.1:8786`) SQLite workspace under `~/.local/share/exculpata/solo` with zero Docker containers.

### 3. Connect OpenAI (or any HTTPS cloud / local LLM)

If you don't host local GPUs, connect your OpenAI API credits (or any OpenAI-compatible HTTPS API) in one command:

```bash
export OPENAI_API_KEY="sk-..."
.venv/bin/exculpata up \
  --external-generator openai \
  --external-generator-model gpt-4o \
  --confirm-remote-generator
```

Exculpata automatically spawns a **loopback-only CONNECT egress relay** scoped strictly to `api.openai.com` (the relay never sees your API key), keeps local-first as the default, and requires an explicit **per-matter model grant** in **Matter Setup** (`/matters/{slug}/setup#model-grants`) before any matter text is sent.

For self-hosted HTTPS Ollama, vLLM, llama.cpp, or LM Studio servers on your LAN, pass `--external-generator vllm|ollama|llamacpp|lmstudio`, `--external-generator-url`, `--external-generator-model`, and reviewed `--generator-egress-pins`. See [model configuration](docs/MODEL_CONFIGURATION.md).

---

## What you can do today

| Capability | What it does |
| --- | --- |
| **Split-Pane Evidence Studio** | Fast keyboard-first review (`Cmd+K` command palette, `j`/`k` triage), folder navigation, DAT/OPT/LFP/DII production load-file intake with durable selection receipts, companion native/text/image viewing, exact-byte copy comparison, and media playback/clips. See [discovery review](docs/DISCOVERY_REVIEW.md) and [load files](docs/LOAD_FILES.md). |
| **Case Assistant (one assistant, no modes)** | Ask in plain words. One matter-scoped, tool-using assistant calls `list_sources`, `search_discovery`, `read_source` (including direct Bates numbers and ranges), `get_case_knowledge`, `query_table` (deterministic `group_by`, `avg`, `sort_by`), `calculate` (exact `Decimal`/date math with verifiable receipts), `read_email_thread`, and `read_transcript_window`. Every run shows its expandable work trace, cites each source, surfaces record gaps and competing accounts, and proposes reviewer-gated case-memory entries. |
| **Disclosure review (Brady/Giglio)** | Flag candidate disclosure issues across discovery, record human review decisions, and export structured review summaries. |
| **Check every source & synthesis** | Apply one criterion across a frozen source population with coverage tracking, human validation, and [full-text synthesis](docs/FULL_TEXT_SYNTHESIS.md). |
| **People, timelines & shared work** | [People & things workspace](docs/ENTITY_WORKSPACE.md), [manual events & assertions](docs/EVIDENCE_ASSERTIONS.md), collaborative conflict-safe [case notes](docs/CASE_NOTE_EDITING.md) and [Reports](docs/REPORT_EDITING.md), and [email attachment coverage](docs/EMAIL_ATTACHMENT_COVERAGE.md). |
| **Offline Courtroom Binder & exports** | Export self-contained Air-Gapped Offline Courtroom Binders, editable Reports, transcripts, clips, notebooks, and complete matter bundles (Word, Markdown, JSON) with [export readiness checks](docs/EXPORT_READINESS.md). |

---

## How it works

1. **Intake:** Previews loose files and DAT/OPT/LFP/DII production metadata without copying bytes, records a durable [selection receipt](docs/INTAKE_RECEIPTS.md) (preserving separate [upload occurrences](docs/UPLOAD_OCCURRENCES.md)), stages uploads, and applies malware scanning (ClamAV in Docker deployments).
2. **Processing:** Extracts text, runs local CPU OCR (Tesseract + Poppler) for scanned PDFs and images, and checks media via [recording preflight](docs/MEDIA_PREFLIGHT.md) before optional operator-managed speech APIs (or legacy bundled WhisperX queues).
3. **Indexing & multi-stage retrieval:** Splits extracted text into traceable passages for exact search, semantic vector search (pgvector in Docker), and reranking.
4. **Case Assistant reasoning:** Combines multi-stage retrieval with read-only matter tools, exact calculation receipts, and local premise/derivation verification. Automated checks do not establish that generated claims are correct; always [review each claim against the originals](docs/GENERATED_ANSWER_REVIEW.md).
5. **Human work product:** Reviewers inspect originals, accept or dismiss proposed case-memory entries, edit Reports, and export portable binders and bundles.

A failed or unreadable source remains visible and excluded from search until repaired; it never blocks the rest of the matter.

---

## Team / Office Docker deployment

When you are ready for multi-user authentication (**Local accounts**, **OIDC**, or **Kerberos**), PostgreSQL + pgvector, ClamAV upload scanning, nginx HTTPS, and encrypted `restic` backups, deploy the full stack with `./install`:

```bash
# Evaluation node (13 GiB free disk target, synthetic data)
./install --models none --storage-profile evaluation

# Evaluation node wired to OpenAI API
printf '%s\n' "$OPENAI_API_KEY" | ./install \
  --models none --storage-profile evaluation \
  --external-generator openai \
  --external-generator-url https://api.openai.com \
  --external-generator-model gpt-4o \
  --confirm-remote-generator \
  --external-generator-api-key-stdin
```

Operations and recovery commands:

```bash
./install doctor --root /srv/exculpata
./install backup --root /srv/exculpata --repository /mnt/backup/exculpata \
  --recovery-key-output /mnt/recovery/exculpata-password
./install restore --root /srv/exculpata --restore-target /srv/exculpata-restore-test
./install update --root /srv/exculpata
```

See the [installation playbook](docs/INSTALL.md) for solo vs. Docker hardware targets, Ubuntu 24.04 setup, and legacy `v0.1.0-beta.1` migration (`--retire-bundled-models`), plus [storage and backup](docs/STORAGE_AND_BACKUP.md) and [pilot acceptance](docs/PILOT_ACCEPTANCE.md).

---

## Model APIs, egress & data boundaries

* **Zero bundled model downloads on fresh installs:** Fresh nodes start with `--models none` and connect up to seven independent operator-managed HTTPS model APIs (`GENERATOR`, `EMBEDDING`, `RERANK`, `ASR`, `ALIGNMENT`, `TRANSLATION`, `DIARIZATION`).
* **Generator dialects (`CASE_INTELLIGENCE_GENERATOR_BACKEND`):**
  * `openai` — supports standard OpenAI (`https://api.openai.com`) and OpenAI-compatible servers (`vllm`, `llamacpp`, `lmstudio`) via `/v1/models` and `/v1/chat/completions`. There is no Open WebUI adapter or test; another product works only if it implements this exact contract.
  * `ollama` — native `/api/tags` and `/api/chat`.
* **Fail-closed egress & per-matter consent:** All external HTTPS model traffic routes through the bounded CONNECT egress relay. Private LAN destinations require explicit reviewed `*_EGRESS_PINS`; remote cloud APIs require `--confirm-remote-generator` (`*_REMOTE_CONFIRMED=1`); and every matter requires an owner/admin per-matter grant before any excerpts leave the node. See [model configuration](docs/MODEL_CONFIGURATION.md) and [network egress](docs/NETWORK_EGRESS.md).
* **Explicit matter lifecycle (no surprise deletion):** A stored date or elapsed check-in does not remove a workspace. Dates never authorize deletion. Existing stored dates are preserved for review and automatic purge is disabled. Owner/admin **Close matter** freezes changes, builds a verified full preservation archive, and requires a fresh confirmation after a minimum seven-day cancellation window. See [matter lifecycle and recovery](docs/CASE_LIFECYCLE.md).
* **What Exculpata is not:** It is not an authoritative evidence warehouse, legal-hold system, filing system, validated redaction platform, or substitute for a lawyer, investigator, or human reviewer.
* **Repository boundary:** No case data, organization secrets, internal accounts, private deployment coordinates, certificates, or credentials belong in this repository.

---

## Help build Exculpata

Contributions use synthetic examples only (code, issues, screenshots, and logs).

* Read [VISION.md](VISION.md) and [CONTRIBUTING.md](CONTRIBUTING.md) (`make bootstrap`, then `make check-fast` / `make check`).
* Browse open [GitHub issues](https://github.com/Exculpata/exculpata/issues) and the [contributor backlog](docs/CONTRIBUTOR_BACKLOG.md).
* Report security issues privately per [SECURITY.md](SECURITY.md).

## Documentation

- [Installation playbook (Solo & Docker)](docs/INSTALL.md)
- [First run and practice matter](docs/FIRST_RUN.md)
- [Model configuration (OpenAI, Ollama, vLLM & per-matter grants)](docs/MODEL_CONFIGURATION.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Configuration](docs/CONFIGURATION.md)
- [Authentication: Local accounts, OIDC, and Kerberos](docs/AUTHENTICATION.md)
- [Network egress and CONNECT relay](docs/NETWORK_EGRESS.md)
- [Discovery review list and viewer](docs/DISCOVERY_REVIEW.md)
- [Load files (DAT, OPT, LFP, DII)](docs/LOAD_FILES.md)
- [OCR and media](docs/OCR_AND_MEDIA.md)
- [Matter lifecycle and recovery](docs/CASE_LIFECYCLE.md)
- [Storage, backup, and restore](docs/STORAGE_AND_BACKUP.md)
- [Security model](docs/SECURITY_MODEL.md)
- [Pilot acceptance](docs/PILOT_ACCEPTANCE.md)
- [Release readiness](docs/RELEASE_READINESS.md)
- [Product north star](docs/PRODUCT_NORTH_STAR.md)
- [Brand assets and visual identity](docs/BRAND.md)

## License

Exculpata is licensed under [Apache-2.0](LICENSE). Dependencies, containers, and models retain their respective licenses; see [publication checklist](docs/PUBLICATION_CHECKLIST.md) and [media rights](docs/assets/MEDIA_RIGHTS.md). Outside contributors sign the [CLA](CLA.md) once via CLA Assistant. The Exculpata name and logo are not licensed under Apache-2.0; see [TRADEMARKS.md](TRADEMARKS.md).
