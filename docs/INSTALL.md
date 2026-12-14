# Installation playbook

Choose the path that matches what you need:

| Goal | Recommended path | Requirements |
| --- | --- | --- |
| **Try Exculpata in 60 seconds (synthetic demo)** | `make bootstrap && make demo` | Python 3.12, `git` |
| **Solo local workspace (persistent, zero Docker)** | `.venv/bin/exculpata up` or `./install --solo` | Python 3.12, `git`, loopback `127.0.0.1` |
| **Solo workspace + OpenAI / HTTPS model API** | `exculpata up --external-generator openai --external-generator-model gpt-4o --confirm-remote-generator` | Above + API key (or LAN HTTPS endpoint) |
| **Team / office multi-user node (Docker)** | [CPU node quick start (Ubuntu 24.04)](#cpu-node-quick-start-ubuntu-2404) | Ubuntu 24.04 x86-64, Docker Engine 28+, 13 GiB evaluation / 150 GiB production |
| **Contribute code / run tests** | [Contributor setup](../CONTRIBUTING.md#set-up-a-development-checkout) | `make bootstrap` + `make check-fast` |

## Solo quick start (60 seconds, zero Docker)

Solo mode runs the native Python FastAPI workbench backed by SQLite, bound strictly to `127.0.0.1`, with persistent owner-only storage (`~/.local/share/exculpata/solo` by default):

```bash
git clone https://github.com/Exculpata/exculpata.git
cd exculpata
make bootstrap
.venv/bin/exculpata up
```

Open `http://127.0.0.1:8786` in your browser. (`./install --solo` invokes the same runtime; pass `--data-dir` / `--root` or `--port` to customize.)

### Connect OpenAI or another HTTPS model API in Solo mode

To use the full tool-using Case Assistant with hosted OpenAI credits (or another OpenAI-compatible cloud API):

```bash
export OPENAI_API_KEY="sk-..."
.venv/bin/exculpata up \
  --external-generator openai \
  --external-generator-model gpt-4o \
  --confirm-remote-generator
```

- When `--external-generator openai` is given without `--external-generator-url`, Exculpata defaults to `https://api.openai.com`.
- Exculpata automatically starts a **loopback-only CONNECT egress relay** (`127.0.0.1:<ephemeral_port>`) scoped strictly to that HTTPS origin. The relay subprocess never receives your API key.
- Before the Case Assistant sends any matter excerpts, approve the **per-matter external model grant** in **Matter Setup** (`/matters/{slug}/setup#model-grants`, button **Approve for this matter**).
- For a self-hosted LAN HTTPS server (`vllm`, `ollama`, `llamacpp`, `lmstudio`), supply `--external-generator-url` and reviewed `--generator-egress-pins` instead of `--confirm-remote-generator`.
- Solo mode stays strictly SQLite-only and loopback-only (`--postgres`, `--clamav`, `--transcription`, and `--multi-user` require the Docker Compose stack below).

For a full Docker team deployment, review the [reference egress model](NETWORK_EGRESS.md) before configuring OIDC, then follow the CPU node quick start below and [sign in and create a practice matter](FIRST_RUN.md#cpu-practice-matter). For existing `recordbench`-generation nodes, see [legacy naming compatibility](#legacy-naming-compatibility) at the end of this guide.

For a new local-account Docker node, `./install --auth local --enable-account-management`
enables the **People** account editor and first-administrator setup checklist.
The [browser account playbook](LOCAL_ACCOUNT_BROWSER.md) covers its narrow
writable account mount, existing-node relocation, backup and rollback. Without
the explicit option, local sign-in retains the operator-managed account layout.

## CPU node quick start (Ubuntu 24.04)

This path is for trying the product or doing UI work on a **fresh dedicated
Ubuntu 24.04 x86-64 host**. Use synthetic material. Two operating-system
accounts are involved. The host administrator is an ordinary sudo-capable
account: that account installs packages, starts Docker, and creates the
service account. The `exculpata` service account then runs every `./install`
command and the Compose stop and start commands. It does not use sudo. The
browser administrator created during install is a third identity, inside the
application, and is not an operating-system account.

Start with internet access, 8 CPU cores, 16 GiB RAM and at least 150 GiB free
SSD space when you keep the default production storage profile. That profile
blocks unless more than 100 GiB is free. Keep more than that reserve free
after image builds; 220 GiB of disk was allocated for the acceptance VM.
Docker image storage needs headroom too. These are evaluation targets, not a
supported-release or collection-capacity claim. Ubuntu 24.04 is the accepted
host. Arch Linux package names are listed in the capability map below; that
path has not been accepted as a working node.

To try the same CPU path on a smaller disk, add `--storage-profile evaluation`
to the preflight and install commands. Evaluation is for synthetic or sample
data. The workbench shows **Evaluation node, not for real case data**. The
default reserve is 10 GiB. Override it with `--evaluation-reserve-gib` or
`EXCULPATA_EVALUATION_RESERVE_GIB` as a whole number of GiB from 1 through 100.
The installer still requires free space strictly above the selected reserve,
and it scales the transcription free-disk minimum to that same byte count.
At runtime a positive reserve under 100 GiB refuses to start unless
`CASE_INTELLIGENCE_STORAGE_PROFILE` is `evaluation`, and an evaluation reserve
outside 1 through 100 whole GiB also refuses to start. A zero reserve starts
only with `CASE_INTELLIGENCE_TEST_MODE=1`, and the workbench then shows
**Test node: no storage reserve, not for real case data**.

Measured on 2026-10-15 from the images a fresh `./install --models none`
build tagged, the four CPU runtime images (application, gateway, PostgreSQL,
and ClamAV) have a combined Docker image-list virtual size of 2,223,313,193
bytes (2.071 GiB). Those images do not share layers with each other. The
advisory capacity target adds that footprint, rounded up to the next GiB, to
the 10 GiB reserve: **13 GiB free before matter data**. The same measurement
left 1,353,810,012 bytes of image-build cache and 160,779,531 bytes of
PostgreSQL and ClamAV volumes. The cache can be reclaimed. Malware signature
updates and matter data need space beyond those figures. Keep free space
strictly above the reserve after the build. Review, transcription, and combined profiles add the pinned model bytes
from `config/models.json`. Their retrieval, vLLM, and transcription image
sizes are not in the 2026-10-15 CPU measurement, so those advisory targets
cover the CPU images plus the pinned models only. Switching an existing
production node to evaluation requires `--allow-evaluation-downgrade`.
Switching evaluation back to production rechecks the 100 GiB reserve before
it writes.

1. As the host administrator, install the host packages and start Docker:

   ```console
   sudo apt-get update
   sudo apt-get install --yes git ca-certificates python3 openssl docker.io docker-compose-v2
   sudo systemctl enable --now docker
   ```

2. As the host administrator, create the dedicated non-root service account,
   its real owner-only HOME, and an empty node root. Run these once on the
   fresh host:

   ```console
   sudo groupadd --system exculpata
   sudo useradd --system --gid exculpata --groups docker \
     --home-dir /var/lib/exculpata-home --shell /bin/bash exculpata
   sudo install -d -m 0700 -o exculpata -g exculpata \
     /var/lib/exculpata-home /srv/exculpata
   sudo -iu exculpata
   ```

   Docker-group membership grants privileged engine access. Keep the socket's
   normal permissions. This operating-system account owns the node; it is
   separate from the administrator you will create for browser sign-in.

3. In that new service-account session, check Docker and clone the source.
   The remaining quick-start commands run as `exculpata`, not as the
   administrator:

   ```console
   docker info --format '{{.ServerVersion}}'
   docker compose version
   umask 077
   git clone --branch v0.1.0-beta.1 --depth 1 \
     https://github.com/Exculpata/exculpata.git exculpata
   cd exculpata
   ```

4. Check exactly the CPU/local-account choices, then install:

   ```console
   ./install preflight --root /srv/exculpata --models none --auth local \
     --enable-account-management --server-name localhost --bind-address 127.0.0.1 \
     --storage-profile evaluation
   COMPOSE_PARALLEL_LIMIT=1 ./install --root /srv/exculpata --models none --auth local \
     --enable-account-management --server-name localhost --bind-address 127.0.0.1 \
     --storage-profile evaluation
   ```

   Resolve any `BLOCK` before installing. Accept the proposed administrator
   username or choose your own. The installer states the password rules before
   the hidden prompt: 14 to 1,024 Unicode code points, counted with Python
   `len()` (spaces count; combining marks count separately), with no NUL
   character. A passphrase of several words can meet the length. A too-short
   password or a mismatched confirmation is explained and asked again, up to
   three attempts. Those attempts do not discard the username, hostname, or
   other answers already given, and they do not write node files. A
   non-interactive run still fails on the first invalid password and names the
   rule without printing the password. Piping standard output, for example
   through `tee`, still prompts when standard input is a terminal or `/dev/tty`
   can be opened. `--plain` and `--no-color` print the rules without color.
   Input that is not a terminal and has no controlling terminal fails fast and
   names the rule. Accept the default matter-storage path.
   Retain that username and password for the browser. The installer builds the
   application, creates its first administrator, obtains malware signatures and
   starts the private companion services. No model weights are selected.
   Keep passwords out of shell arguments, history and receipts.
   The Compose limit serializes shared-image builds; see the reproduced
   [image-build remedy](#shared-image-build-collision).

5. As `exculpata`, verify the running node from the same checkout:

   ```console
   ./install doctor --root /srv/exculpata
   ```

   Expect exit status 0, **Node diagnostic complete**, and complete running,
   login-reachable, basic-review and selected-capability states. An unselected
   AI capability can remain unavailable with `--models none`. Browser sign-in
   is still unverified. A healthy node then prints `NODE ONLINE` with the URL,
   the administrator username, and the next step. The password is not printed.
   For an interrupted install, follow the printed resume command; for startup
   failures, use [startup troubleshooting](#startup-troubleshooting).
   Stop, start, upgrade, uninstall, and reinstall are in
   [Node lifecycle](#node-lifecycle).

6. Follow [CPU practice matter](FIRST_RUN.md#cpu-practice-matter) to trust the
   loopback certificate, sign in at `https://localhost:8443`, create one matter
   and add a synthetic source. Record the result and elapsed time.

No DNS, LAN listener, organization identity provider, GPU or model setup is
needed for this journey. Staff access and recovery planning belong to the
operator sections below; this isolated practice node is not adoption acceptance.

### Portable package and capability map

Package names below describe the Ubuntu path. Arch Linux names are the
official packages that provide the same host capabilities. They are not a
second accepted install path.

| Where | Ubuntu 24.04 packages | Arch Linux package names | Purpose |
| --- | --- | --- | --- |
| Node host | `git`, `ca-certificates` | `git`, `ca-certificates` | Obtain the public source and verify HTTPS downloads |
| Node host | `python3` (Ubuntu 24.04 supplies 3.12), `openssl` | `python` (provides the `python3` command), `openssl` | Run the existing stdlib installer and prepare loopback TLS |
| Node host | `docker.io`, `docker-compose-v2` | `docker`, `docker-compose`, `docker-buildx` | Docker Engine, Compose v2, and Buildx |
| Node host | Dedicated account, writable mode-0700 HOME and storage; working clock/DNS/HTTPS egress | Same account, HOME, storage, clock, DNS, and HTTPS egress | Own state, build images and refresh malware signatures |
| Containers, supplied by `./install` | Application Python dependencies, document/media tools, English/Spanish OCR, PostgreSQL/pgvector, ClamAV, HTTPS gateway | Supplied by `./install`, not by the host packages | CPU intake, extraction, word search, source review and exports |
| Browser computer | Current browser, trusted loopback certificate; SSH client for a remote node | Same browser, certificate, and SSH client | Sign in and use the UI through loopback HTTPS |

On Arch, the host administrator installs those packages with the host package
manager and starts Docker with the same `sudo systemctl enable --now docker`
command as the Ubuntu step. The `groupadd`, `useradd`, and `install -d`
commands later in this playbook use the same flags. Before preflight, the
service account runs `python3 --version` and `docker compose version`. Arch's
`python` package can be newer than Ubuntu 24.04's Python 3.12; the installer
uses whatever `python3` is on `PATH`. This playbook has been run on Ubuntu
24.04. It has not been accepted on Arch.

Host OCR/media tools and a Python development environment are for the separate
[code contribution path](../CONTRIBUTING.md#set-up-a-development-checkout);
they are not prerequisites for this containerized node. NVIDIA, learned search,
generated answers and transcription are outside this CPU path.

## Node lifecycle

Use this section, together with the quick start, to install a CPU practice
node, check it, stop and start it, upgrade it, remove it while keeping data,
remove it completely, and install it again. Commands are grouped by the
account that runs them.

- **Host administrator.** The sudo-capable account from quick-start steps 1
  and 2. It installs packages, starts Docker, creates `/srv/exculpata` and
  the `exculpata` account, removes an empty node directory when the service
  account cannot unlink it, and deletes that account when no node still uses
  it.
- **Service account `exculpata`.** The account from quick-start step 3. It
  runs `./install`, `docker info`, `docker compose`, and the stop and start
  commands below. It does not use sudo.
- **Application administrator.** The username chosen during install, by
  default `exculpata.admin`. This identity exists only for browser sign-in.
  It does not run these commands, and its password is never printed here.

### Install the practice node

The host administrator completes quick-start steps 1 and 2. In the service
account session, from the clone:

```console
./install preflight --root /srv/exculpata --models none --auth local \
  --enable-account-management --server-name localhost --bind-address 127.0.0.1 \
  --storage-profile evaluation
COMPOSE_PARALLEL_LIMIT=1 ./install --root /srv/exculpata --models none --auth local \
  --enable-account-management --server-name localhost --bind-address 127.0.0.1 \
  --storage-profile evaluation
```

Accept the default matter-storage path, the default administrator username,
and the default display name, or type replacements. The password rules are
stated before the hidden prompt. A healthy install prints `NODE ONLINE` and
does not print the password.

### Check health

As `exculpata`, from the same checkout:

```console
./install doctor --root /srv/exculpata
```

Exit status 0, **Node diagnostic complete**, and `NODE ONLINE` mean the
selected services and the sign-in endpoint passed. With `--models none`, an
unselected AI capability can remain unavailable. The password is not printed.

### Stop and start

As `exculpata`. These commands stop and start this node's containers. They
do not remove containers, volumes, images, or the node root. The release
path comes from the installation record. The files below are the CPU
local-account node from the quick start: the base Compose file, the
local-account overlay, and the `tools` profile.

```console
release_path=$(python3 -c 'import json; print(json.load(open("/srv/exculpata/installation.json"))["release_path"])')
docker compose --env-file /srv/exculpata/compose.env \
  -f "$release_path/compose.yaml" \
  -f "$release_path/compose.local-accounts.yaml" \
  --profile tools \
  stop
docker compose --env-file /srv/exculpata/compose.env \
  -f "$release_path/compose.yaml" \
  -f "$release_path/compose.local-accounts.yaml" \
  --profile tools \
  start
./install doctor --root /srv/exculpata
```

`stop` leaves the containers in place and exits. `start` runs those
containers again. Compose v2 reports each container and waits until the
dependencies in this file are healthy. Doctor is the health check after
they are back.

### Upgrade the practice node

As `exculpata`, from the checkout that should become the running release.
Update that clone first. This practice node has no bundled backup, so the
command records that choice with `--no-backup`. If `config/backup.json`
exists, omit `--no-backup`; the update then requires a new successful
backup, as described in [Upgrade](#upgrade).

```console
./install update --root /srv/exculpata --no-backup
```

When the checkout matches the installed capsule, the command says the node
already runs that capsule and checks health. When the checkout differs, it
stages a new capsule, builds it without deleting the previous images, starts
it, and prints the handoff. A failed replacement is rolled back to the
previous release. Old images are kept until you remove the node with
`--delete-data`.

### Uninstall that keeps data

As `exculpata`. This removes this node's containers and networks. It keeps
volumes, images, the node root, matter storage, and the service account.

```console
./install uninstall --root /srv/exculpata
```

The command prints the plan, then waits. Type `/srv/exculpata` and press
Enter. A different line removes nothing. When stdin is not a terminal, the
same keep-data removal is:

```console
./install uninstall --root /srv/exculpata --yes
```

`--dry-run` prints the plan and removes nothing. The deletion boundary is
[Teardown / uninstall](#teardown--uninstall).

### Full removal

As `exculpata`. This removes the containers, networks, labeled volumes,
namespace images, and node contents. It still does not remove the service
account.

```console
./install uninstall --root /srv/exculpata --delete-data --yes
```

If the service account cannot unlink `/srv/exculpata` from its parent, the
command removes the contents, leaves the empty directory, and exits 0. The
host administrator then removes that empty directory:

```console
sudo rmdir /srv/exculpata
```

When no other node uses the account, the host administrator removes it.
`getent passwd exculpata` prints the home path. Confirm that path is
`/var/lib/exculpata-home` and that nothing else you need is stored there.
`userdel` removes the user. On Ubuntu it also removes a private primary
group of the same name when that group has no other members. The group
line removes `exculpata` only when it is still present. If that line exits
because the group is already gone, continue with the home removal:

```console
getent passwd exculpata
sudo userdel exculpata
getent group exculpata && sudo groupdel exculpata
sudo rm -rf /var/lib/exculpata-home
```

Do not delete a group that another account still uses.

### Clean reinstall

The host administrator repeats quick-start step 2 on the empty host: create
the `exculpata` group and account, the mode-0700 home, and an empty
`/srv/exculpata`, then open a service-account session. As `exculpata`,
repeat the preflight and install commands in
[Install the practice node](#install-the-practice-node). Then run
[Check health](#check-health). The new install creates a new application
administrator password; the previous password is not reused from a removed
node.

## Terminal output and private build logs

The interactive boot console uses the Exculpata palette and brief typed banner
and phase titles. Typing has a shared 0.45-second delay budget for the entire
run; progress indicators wait for real work and do not slow it down. Use
`--no-animation` to keep color without typing or redraws. Use `--plain` for
screen readers or line-oriented logs: no color, typing, or carriage returns.
`--no-color`, any `NO_COLOR` value, any `CI` value, `TERM=dumb`, or non-TTY stdout also select
plain output. Quiet mode suppresses routine events, but Docker failure warnings,
log tails, and paths remain visible. `--json`, dry runs, and prompts retain their contracts.
Truecolor terminals use the brand hex colors; other color terminals use their
nearest fixed xterm-256 colors (indices 16–255), without changing the terminal
background. Narrow terminals use a single-line wordmark; spinner frames stay
within the current terminal width, including after a resize.

The install stages include `PREPARE RUNTIME`, `CONFIGURE SERVICES`, and
`START SERVICES`. While application health or sign-in readiness is pending,
the console reports elapsed seconds at most once every 30 seconds. Transient
probe errors are held for the final timeout diagnostic; the health checks and
15-minute timeout are unchanged. `NODE ONLINE` still requires successful
readiness checks. Installer administration uses the `exculpata` command.
Explicit legacy CLI aliases retain their deprecation notice; see
[Branding](BRANDING.md).

Docker builds and Compose service start, stop, and up output stay out of the
terminal. The installer reads the private log while the command runs and prints
only what that output actually reports: images built out of the services named
on the command, a BuildKit step such as `3 of 7` when the line contains that
fraction, the current instruction, pull-layer state, or the container action.
Elapsed time is included. When Docker has not reported a total, the line says
`waiting for Docker output` (or the latest real action) and an animated
terminal shows a moving marker. The installer does not invent a percentage.
Plain mode, `--no-color`, any `NO_COLOR` value, any `CI` value, `TERM=dumb`,
and non-TTY stdout print when the image-built count or the BuildKit build-step
fraction changes. That line includes the latest counts. Layer, instruction, and
container updates print at most about one additional line every five seconds.
Those lines have no color, carriage return, or cursor control. Narrow terminals
clip that progress row so it does not wrap. Each command prints its unique log
path under
`<node-root>/state/installer-<action>-<UTC timestamp>-<random suffix>.log`.
The state directory must be owner-only mode 0700, outside the source checkout;
logs are new files with mode 0600. On failure, the terminal shows the last 40
lines (at most 64 KiB) with terminal controls removed, then repeats the full log
path. The original failure still stops installation. Logs remain local for the
operator to inspect; do not publish them without a separate review. There is no
automatic rotation or expiry. After a command has finished and its diagnostic
output is no longer needed, the node operator may remove that command’s exact
`installer-*.log` file. Do not remove active logs or other state files.

If a private log cannot be created (for example, an older state directory has
different permissions or ownership, or the filesystem is full), a NOTE explains
that output is streaming directly without a retained log. The command runs once
using the existing output streams, including recovery start/up commands. The
installer never relaxes permissions, follows log symlinks, writes a fallback log
in the checkout, or retries a command already launched. Child failure status is
preserved even when reading its log tail fails.
No log is created by dry runs or read-only preflight. Credential-input commands,
model license plans, and diagnostic queries retain their existing output path;
passwords and staging tokens are never passed to the build logger.

## Hardware and capability profiles

Exculpata targets a modern x86-64 Linux host with Docker Compose v2 and maintained
Docker Engine 28.0.0 or newer for isolated internal bridges. Preflight blocks
older, prerelease, unknown or unavailable versions. Existing nodes must
[recreate the restricted networks](NETWORK_EGRESS.md#host-gateway-isolation)
with the new driver options. Preserve volumes and take a verified backup
before scheduling the maintenance window.
Independently, startup, update acceptance and doctor require the
[container-local behavioral DNS check](NETWORK_EGRESS.md#dns-boundary-and-supported-runtime).
Install completion, update acceptance and live doctor also verify the non-root
app identity, effective read-only container root, and root-owned, read-only
installed application package. Declared Compose
settings alone do not satisfy this check. Group/world write bits on the package,
its ancestors or entries are rejected even on a read-only mount. An app-writable
package or unverified runtime state fails clearly; a failed update check triggers
the existing rollback path. Prepare-only and dry-run operations do not establish
live package protection. These checks change no permissions or ownership. See the
[installed package trust boundary](NETWORK_EGRESS.md), including the explicit
parent-package bytecode limitation.
The CPU row describes a fresh endpoint-based workspace. The GPU rows describe
earlier bundled reference nodes. These figures are planning estimates:

| Intended use | CPU | RAM | NVIDIA GPU | Free SSD before matter data |
| --- | ---: | ---: | --- | ---: |
| CPU evaluation | 8 cores | 16 GB | none | 150 GB |
| Local document review | 12 cores | 32 GB | 1 GPU with 16 GB VRAM | 200 GB |
| Every-source checks and media | 16 cores | 64 GB | 1 GPU with 24 GB VRAM | 300 GB |

These targets assume the default production storage profile and its 100 GiB
reserve. `--storage-profile evaluation` uses a 10 GiB reserve by default. For
CPU `--models none`, the measured image footprint makes the advisory target
13 GiB free before matter data, as described in the CPU quick start. These
targets do not guarantee collection size, speed, or concurrency. More
sources, longer recordings, and more simultaneous users need more capacity.
Consult [release readiness](RELEASE_READINESS.md) before treating a
configuration as supported. Free-space targets cover application images,
models, temporary processing, and the configured safety reserve; matter
contents require additional local or NAS capacity.

A fresh installation starts with no bundled models. The interactive installer
offers to connect an answer server. Declining it leaves intake, local OCR, exact
search, and review available. Endpoint-based nodes skip hardware tier selection
and model staging. Operators can configure [model APIs](MODEL_CONFIGURATION.md)
independently of the node's GPU.

Fresh installations accept `--models none` or no `--models` option.
The former `review`, `transcription`, and `all` bundles can be resumed or
updated from a saved installation. The installer keeps that node's GPU placement,
model cache, and private service configuration. To reproduce the historical GPU
beta, use the tagged release in the [beta reference guide](BETA_REFERENCE_INSTALL.md).

The installer never opens a public port by default. Its initial listener is
`127.0.0.1:8443`; a LAN bind requires an explicit address and an existing
organization-trusted certificate.

## Before installation

1. Choose a dedicated node state root. Do not use `/`, a home directory, or the
   root of a shared NAS export.
2. Choose matter storage. A host-mounted NAS path is supported when it is stable,
   writable by the Exculpata UID, and dedicated to this installation.
3. Decide between local accounts, OIDC, or Kerberos/Windows Integrated
   Authentication.
4. Obtain DNS and a trusted TLS certificate for staff access.
5. Decide which model APIs to configure. Each external destination that handles
   case content requires authorization for the specific matter and model.
6. Decide where the encrypted restic repository and independent recovery key
   will live.

## Inspect prerequisites without installing

Run this first as the dedicated non-root service account on the intended Linux
host. It does not prompt, create directories, write probe files, download models,
start containers, or change permissions:

```bash
./install preflight --root /srv/exculpata --models none --no-color
./install preflight --root /srv/exculpata --resume --json
```

Supply the same `--storage-root`, `--server-name`, `--bind-address`, and TLS options you intend to use for installation. Quote paths
containing spaces.
Omitted options select `/srv/exculpata`, storage beneath it, CPU evaluation,
and loopback HTTPS. Interactive installation collects the hostname before running
these checks, so invalid answers also stop before creating node state. `none`
enables intake, extraction, OCR, word search, direct source review and exports.
Use `preflight --resume` to check an existing node against its recorded bundle.

Each checklist row reports what was observed, which task it enables, whether it
blocks installation, and a next action. Resolve every `BLOCK` and rerun the same
command. `NOTE` rows are capacity planning advice. Exit status is 0 when no
blocking prerequisite fails, 1 otherwise. An unsupported OS/architecture stops
before any runtime or storage probe. The Linux launcher currently targets x86-64;
this is its deployment contract, independent of the contributor's computer.

`--json` emits only one versioned document with `schema_version`, `ready`, and
`checks`. Every check has `name`, `state` (`pass`, `fail`, or `unknown`),
`observed`, `required_capability`, `blocking`, and `remedy`. An unknown blocking
check also prevents readiness. Consumers should use these fields, tolerate new
check names, and reject unsupported schema versions. JSON output excludes paths,
account names, device names and raw Docker/driver output.

For missing prerequisites:

- Install [Docker Engine](https://docs.docker.com/engine/install/) and the
  [Compose plugin](https://docs.docker.com/compose/install/linux/) for the host
  distribution. Arrange approved service-account engine access; Docker access is
  privileged. Never make its socket world-writable to pass a check.
- Prepare a real owner-only service-account HOME as described below before forge.
  Have an administrator create only the dedicated node and matter-storage paths
  and assign them to the non-root service account. The account's primary group
  must also be non-root. Do not use a home directory, symlink, or shared export
  root. Existing selected directories must belong to that account. A first-install
  node root must be empty. `--resume` permits a nonempty root only when it has a
  valid Exculpata installation record and available release capsule; it does
  not claim unrelated directories. A missing or empty root still follows fresh
  installation prerequisites when `--resume` is supplied.
  Both preflight and installation require absolute storage paths without control
  characters; invalid paths are rejected before creating state. Matter storage
  cannot equal or contain the node root, or occupy its configuration, secrets,
  runtime, transcription, state, model, TLS, account or release paths. This also
  excludes `compose.env` and `installation.json`, including their descendants.
  The default nested `matter-storage` and custom children outside those reserved
  paths remain supported, as do separate dedicated storage directories.
- For unattended local installation, supply `--password-stdin`. Preflight checks
  the input choice and administrator username/display-name syntax without reading
  a password. Display names use the same NFC normalization and Unicode control
  and formatting-character rejection as account creation.
  Unattended OIDC and Kerberos installation require readable regular credential
  source files without symbolic links, limited to 1 MiB. OIDC preflight performs
  a bounded read, decodes UTF-8, strips trailing CR/LF, and requires 16–4,096
  characters with no embedded CR/LF or NUL, matching the runtime. A newline after
  a valid 4,096-character secret is accepted; line endings cannot pad a short
  secret into a valid one. Secret values and source paths are not reported.
  Kerberos preflight checks nonempty file metadata without reading its contents.
  Kerberos also requires the host SSSD and Kerberos paths.
  Non-secret OIDC settings require an HTTPS issuer, non-loopback external server
  name, and a nonempty client ID of at most 512 characters. OIDC group names can
  contain at most 256 characters. For a private issuer, supply `--oidc-egress-pins`
  with one-line JSON containing the exact full `issuer` URL and an `addresses`
  list of reviewed individual IPs. The shared relay parser validates it before
  writes; private literal issuers without matching pins, malformed/mismatched
  JSON and unsafe addresses fail preflight. No DNS lookup or automatic pinning
  occurs. The installer saves the validated value in the selected application
  environment, and resume/update preserve it. See [issuer destination policy](NETWORK_EGRESS.md)
  for safe-address exclusions and private hostname deployment validation.
  Kerberos requires a dotted realm, valid group
  names (letters, digits, spaces, dots, underscores, dashes, @ or backslashes,
  starting with a letter or digit, at most 255 characters), and at least one
  allowed or administrator group. Both modes allow up to 100 allowed groups and
  50 administrator groups, reject NUL, carriage returns and newlines in configuration fields,
  and validate the same non-secret settings accepted by the runtime.
  These checks do not verify credentials or a working identity-provider exchange.
- Leave more than the installer's 100 GiB storage safety reserve free on the
  selected filesystems when the storage profile is production, the default.
  `--storage-profile evaluation` lowers that blocking reserve to 10 GiB unless
  `--evaluation-reserve-gib` selects another whole number from 1 through 100.
  The larger profile targets above are advisory alpha planning figures, not
  validated minimums. Container-engine image storage may be on a different
  filesystem and needs separate capacity planning.
- Retain loopback HTTPS for evaluation, or supply a readable certificate/key
  pair trusted by the organization for explicit LAN access. Preflight checks the
  choice, IP bind-address syntax, server-name syntax and file access. The bind
  address must be an IPv4 or unbracketed, unscoped IPv6 literal; specify the port
  separately with `--https-port`. Supplied certificate and key paths must not
  contain control characters. Relative TLS paths are made absolute from the
  launch directory before checking and saving them, so the staged release uses
  the same files; symbolic-link inputs remain rejected. Preflight does not
  certify the pair's matching keys, identity,
  expiry or trust chain. Verify those before staff access.
- For an existing node with a saved GPU bundle, install the NVIDIA driver and
  [Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
  The checklist checks registered Docker runtime support and the selected model
  plan against currently reported GPU capability and free memory. It also
  validates supported transcription languages and the diarization/profile combination.
  Unattended diarization staging also requires both `--accept-model-terms` and
  `--hf-token-stdin` before any installation writes. Preflight checks those
  choices without reading, validating or printing the token. It neither
  pulls a test image nor proves container/device or offline model readiness.

Directory writability is a metadata/access check with no write attempt; NAS
ACLs, quotas, read-only mounts and later capacity changes can still prevent
installation. A passing preflight is permission to attempt installation, not a
successful install or confidential-workload acceptance. The `doctor` and
synthetic acceptance steps below remain necessary.

## Service account HOME

Compose/build tools need a writable HOME even when application data lives under
`/srv`. A system account created with `/nonexistent` can pass storage checks and
then fail forge with `mkdir /nonexistent: permission denied`. Preflight now blocks
an unset, relative, missing, non-directory, symlink, foreign-owned, non-0700 or
inaccessible HOME without writing client state. Parents must also be accessible,
root/service-owned, free of symlinks and protected from replacement (the existing
trusted sticky-directory exception applies). This checks the launch environment;
set the account database home too so future login sessions retain the correction.

For a new account, an administrator can run this Debian-style example (adapt
account creation to the distribution; do not recreate an existing account):

```bash
sudo groupadd --system exculpata
sudo useradd --system --gid exculpata --home-dir /var/lib/exculpata-home \
  --shell /bin/bash exculpata
sudo install -d -m 0700 -o exculpata -g exculpata /var/lib/exculpata-home
sudo install -d -m 0700 -o exculpata -g exculpata /srv/exculpata
```

For an existing system account, retain its account name and home; repair only
the ownership and permissions of that existing home when needed.
Use a usable shell for the operator-driven installation session. Keep HOME
separate from node/matter storage. Arrange approved Docker access, then start a
fresh login session (for example `sudo -iu exculpata`) so HOME and supplementary
groups take effect. Run `docker info` and `docker compose version` as that account
before preflight. Membership in `docker`, where used, grants privileged engine
access; never loosen socket permissions. HOME preflight checks metadata/access,
not quotas or a successful client write.

## Atypical Docker hosts

A dedicated Linux host with its distribution-supported Docker service is the
normal starting point. Containerized evaluation hosts may need administrator
setup before Exculpata preflight:

- **No systemd PID 1:** `systemctl` cannot start Docker. Follow Docker's
  [manual daemon instructions](https://docs.docker.com/engine/daemon/start/)
  (`sudo dockerd` in a supervised administrator session). The host administrator
  owns daemon supervision and restart persistence. A failed `docker-access` BLOCK
  now points here; absence of systemd alone does not block a usable engine.
- **Nested overlay fails:** inspect `docker info` and daemon logs. Prefer
  `fuse-overlayfs` over `vfs` where the outer host, FUSE access and installed
  engine support it. The administrator must install/configure the compatible
  driver before building. Preflight emits a nonblocking storage-driver NOTE for
  `vfs` or an unavailable driver probe. Docker's
  [VFS documentation](https://docs.docker.com/engine/storage/drivers/vfs-driver/)
  explains its full layer copies and extra disk consumption. Driver changes need
  planned downtime and preservation of existing images/volumes; do not switch a
  shared daemon or delete its data directory as an install retry.
- **Bridge connectivity fails:** if gateway cannot reach `app:8786`, ask the host
  administrator to inspect forwarding and bridge/firewall policy in the relevant
  network namespace. Some nested hosts need `net.ipv4.ip_forward=1` and
  `net.bridge.bridge-nf-call-iptables=0` (and, when applicable,
  `net.bridge.bridge-nf-call-ip6tables=0`). These are host-specific remedies, not
  universal defaults: disabling bridge netfilter changes firewall processing.
  The administrator must reconcile them with the outer host policy, verify
  inter-container connectivity, and persist only the approved settings.

Exculpata does not install Docker, change drivers/sysctls, or certify nested
host networking. Successful engine access is not a container-connectivity test.
Keep the gateway on loopback HTTPS and companion services private.

## Startup troubleshooting

### Shared-image build collision

On the fresh Ubuntu 24.04 Docker/Compose path, parallel builds of `app` and
`account-admin` reproduced `failed to solve: image ... already exists`. They
publish the same application image. Use `COMPOSE_PARALLEL_LIMIT=1` for the
installation command, as shown in the quick start. If already interrupted,
retain the node and run from the same checkout and service-account session:

```console
COMPOSE_PARALLEL_LIMIT=1 ./install install --root /srv/exculpata --resume
./install doctor --root /srv/exculpata
```

Resume asks for the initial password again if the account was not yet created.
This remedy does not require image deletion, a new installer or node reset.

### Runtime readiness

The clean-host B-lite run also reproduced an unstyled workspace with an inert
upload control: absolute static URLs used the gateway's internal HTTP origin
and omitted port 8443. The shared workspace now emits static asset paths so
the browser retains its HTTPS origin and port. Use this corrected revision;
do not allow mixed content or broaden trusted proxy headers to work around it.

A passing preflight is a point-in-time check. A completed CPU clean-host receipt
on `ccba441` passed install/resume, doctor, synthetic team setup and encrypted
backup/isolated restore after operator host corrections. It exposed these setup
frictions; it does not establish GPU, transcription, supported-release or full
browser-suite acceptance.

Use the installed node's Compose coordinates, not an unrelated checkout's default
project. The release path is recorded in `installation.json`; for diagnostics:

```bash
release_path=$(python3 -c 'import json; print(json.load(open("/srv/exculpata/installation.json"))["release_path"])')
docker compose --env-file /srv/exculpata/compose.env \
  -f "$release_path/compose.yaml" ps -a
docker compose --env-file /srv/exculpata/compose.env \
  -f "$release_path/compose.yaml" logs --tail 100 clamav-updater clamav app gateway
```

Keep logs private; report only content-free symptoms. Use the node's additional
Compose overlays/profiles when changing service state. The diagnostic commands
above only read the base services.

**ClamAV signatures:** the updater healthcheck requires a `daily.*` file larger than one byte
in its shared `/var/lib/clamav` volume modified within 4,320 minutes (72 hours).
Missing/stale daily signatures block scanner startup and can block app/gateway
before the HTTP health loop is reachable. Startup-command failures and health
timeouts now point to these checks. Inspect updater logs for DNS, TLS, timeouts,
403/429, permissions and signature validation errors; also confirm clamd loads
its databases. Do not touch file timestamps or disable scanning to pass health.

FreshClam sends its ClamAV User-Agent. A generic curl/wget download is not an
equivalent test; changing only the UA does not establish a supported updater.
Datacenter/shared egress may encounter CDN blocks or rate limits. Follow the
[FreshClam error guidance](https://docs.clamav.net/faq/faq-freshclam.html): check
engine support, DNS/TLS and proxy behavior, honor cooldowns, and avoid tight retry
loops. For managed mirroring use the upstream
[FreshClam/CVDUpdate mirror procedure](https://docs.clamav.net/appendix/CvdPrivateMirror.html).
Proxy/mirror configuration and persistent updater access remain operator work
outside the portable tree; keep scanner/model networks private. Confirm a real
signature refresh and healthy scanner before retrying acceptance.

**Build erodes reserve:** 112 GiB free can pass the 100 GiB production check but fall below
reserve during image construction, especially with `vfs`. The same thing happens
on an evaluation node: free space must stay strictly above the selected reserve
after the build. The CPU 150 GiB production target, and the 13 GiB evaluation
target for `--models none`, are advisory, not a guarantee. Budget peak image
layers/build cache in addition to models, data and the protected reserve on both
the engine and node/matter filesystems. Check `df -h /srv/exculpata` and the selected matter path after
build; inspect `docker system df` and the engine host's Docker Root Dir filesystem.
A remote engine's disk is not measured by local `df`. Runtime
`storage.reserve_satisfied=false` means restore capacity above the configured
reserve; repeated rebuilds can worsen it. Add capacity or have the administrator
remove only identified disposable data/cache, preserving rollback images and
volumes. Do not lower the reserve or run indiscriminate prune commands to pass.

After correcting the cause, run `./install doctor --root /srv/exculpata` if
services are already running, or the printed `./install install --root
/srv/exculpata --resume` command for interrupted startup, then doctor and the
synthetic acceptance steps. Health diagnoses do not repair host configuration.

## Interactive installation

The launcher collects the selected identity mode, local administrator names or
provider configuration, and any required Kerberos keytab path before preflight.
It validates those exact choices and reuses them during configuration without
asking again. These initial questions collect no passwords or tokens. A supplied
OIDC file is validated during preflight; password and token entry remain in the
later provisioning steps. Standalone
`preflight` remains non-prompting and checks the options supplied on its command line.
For a new browser-managed local-account node, include both `--auth local` and
`--enable-account-management` in that preflight command. With `--resume`, preflight
restores the existing node's saved authentication mode, account mount, storage,
model selection and offline staging status before checking prerequisites. This
includes relocated managed-account directories; an old account file in `secrets`
does not replace the canonical managed account file. Supplied flags do not change
the saved account mode or paths. Invalid saved coordinates are reported as a
blocking checklist item, including with `--json`.
For local resume, the canonical account store is checked before Compose builds
or service changes: safe no-follow directory traversal, service ownership, mode 0600,
bounded valid account JSON and password-hash structure, and an enabled
administrator. Browser management additionally requires its dedicated mode-0700
directory and a version-2 store; migrate a version-1 store explicitly with a
backup before enabling it. An unsafe or malformed existing store is a blocking
saved-node check. An absent account file during interrupted setup still requires
the initial administrator and password input; missing saved mount directories
remain blocked. These checks do not modify accounts, read a password, or report
account contents.

OIDC and Kerberos resume likewise validate the retained provider choices before
Compose builds or service changes, including in a dry run. New provider flags do
not override the saved application environment (`config/exculpata.env` on a
fresh node, or `config/recordbench.env` on a legacy node) or replace canonical credentials.
OIDC checks the saved issuer, client, groups, scopes, claim names, token method,
matching external origin and canonical secret reference, then validates the
owned mode-0600 `secrets/oidc-client-secret` using the same UTF-8 rules as a fresh
installation. Kerberos checks the saved realm, admission groups/principals,
matching HTTP service identity, canonical proxy-secret reference, a nonempty
owned mode-0600 keytab for that generation (see
[brand compatibility](BRANDING.md)), and the owned mode-0600 proxy secret's
32–256-character ASCII syntax. Both refuse symbolic-link credential files and
keep their contents out of output. Missing SSSD or Kerberos configuration paths
block resume; these presence checks do not establish a working domain exchange.
The proxy still checks that the keytab contains its configured HTTP principal
when it starts.

```bash
./install
```

Run the installer as a dedicated, non-root service account. If `/srv` or a NAS
mount requires administrative setup, create the narrow node and storage paths,
assign them to that account, then run `./install` as the account. The installer
refuses to silently record UID/GID 0 for application containers.

The phases are deliberately explicit:

1. host preflight, including GPU checks when resuming a saved bundle;
2. state/storage boundary creation;
3. allowlisted release-capsule hashing and staging;
4. authentication and TLS configuration;
5. versioned container build;
6. storage and administrator initialization;
7. verification and staging for an existing bundled profile, skipped on new nodes;
8. launch and health acceptance.

Health and sign-in acceptance connect to the configured HTTPS bind address while
retaining the configured hostname in the HTTP `Host` header. IPv4 and IPv6
wildcard binds use `127.0.0.1` and `::1` respectively for these local probes;
concrete IPv4/IPv6 bindings use their selected address. These checks do not prove
remote browser reachability, certificate trust, or a completed user sign-in.

Use `--prepare-only` to build and configure without starting services. Use
`--dry-run --no-color` to inspect the exact command sequence without writes.
Dry-run prerequisite discovery is real and read-only: it rejects unsupported
hosts, missing runtime access, unsafe storage/TLS choices, and missing,
incompatible, undersized or currently occupied selected GPU hardware. Use
`preflight` to inspect prerequisites without going through configuration prompts.

## Unattended local-account example

Supply a fresh node’s local administrator password through controlled standard input.
A saved gated bundle may also require a read-only Hugging Face token when
resuming an interrupted installation. Supply these credentials separately. The interactive
installer is recommended for the initial release. Automation should invoke the
same commands from a secret manager and inspect exit codes.

## Model staging

This section applies to existing bundled installations. Fresh nodes use operator-managed APIs.

The model vault uses exact revisions from `config/models.json`. It downloads to
the selected model root, hashes the transcription artifacts, writes the
offline approval manifest, and discards the token variable. Runtime AI
containers use offline flags and networks without external egress.

If a gated download fails, confirm the operator account accepted the model’s
terms, create a read-only Hugging Face token, and rerun preparation. Never put a
hub token in `.env`, Compose YAML, service environment, logs, or Git.

The saved transcription profile selects its ASR model, alignment languages and
optional speaker clustering backend. Nemotron can be staged without a token.
A saved Community-1 selection requires accepted upstream terms and a one-time
read-only token. Resume verifies the recorded backend before staging. Whisper translation uses the staged ASR artifact
and does not add a separate model download. A deployment that omits diarization
still produces transcripts and timestamps, with speaker separation explicitly
reported as unavailable.

## Acceptance

Run:

```bash
./install doctor --root /srv/exculpata
```

Doctor compares the installation's expected authentication mode with the saved
configuration and the running app's protected diagnostic. Missing diagnostics
or disagreement cannot pass health acceptance; see
[installed authentication diagnostics](AUTHENTICATION_DIAGNOSTICS.md).

Then use only synthetic fixtures to verify login, matter creation, document
OCR, search, cited answers, video playback, transcription/diarization, exports,
matter closure, and cleanup. Validate GPU memory and concurrent workloads
outside Exculpata before allowing confidential material.

## Kerberos installations

Join the Linux host to the organization domain with SSSD first. Create an HTTP
service principal and keytab for the final Exculpata hostname, then supply the
keytab to the installer. The Kerberos Compose overlay mounts only the host NSS
socket and `nsswitch.conf` into the app so group lookup behaves like the joined
host; the authentication proxy receives the keytab and strips the browser’s
Negotiate token before forwarding an authenticated principal plus a shared
secret. Follow [Authentication](AUTHENTICATION.md) exactly.

## Upgrade

The installer keeps the saved application env file on upgrade. An explicit
`EXCULPATA_APP_ENV_FILE` in `compose.env` wins (the previous-prefix alias is
also accepted). Otherwise it selects `exculpata.env` if present in the saved
config root, then `recordbench.env`. The missing new-name file does not require
renaming or copying an existing configuration. Validation, diagnostics, updates
and rollback use that same selected file; custom selections must be filenames
inside the config root. Keeping both filenames does not migrate the node’s
saved naming generation; conflicting storage markers or installation metadata
still block the operation. Fresh installs still write
`exculpata.env`. Direct `docker compose` cannot detect filenames: set
`EXCULPATA_APP_ENV_FILE` to the intended filename when both files exist or when
using a new-name file; its unset default remains `recordbench.env`.

The installer stages an immutable, content-addressed release capsule under the
node root and gives every locally built image a release-specific tag. It does
not fetch or merge source code: review and update the clone first, then run:

```bash
./install update --root /srv/exculpata
```

The capsule hash and copied files use the same generated-file exclusions:
`__pycache__`, `*.pyc`, `.pytest_cache`, `*.egg-info` and `build`. Running
contributor tests or building Python packages must not change release identity; changes to included source files do. The source hash
identifies capsule content, not the installed image or runtime dependencies.

### Move an existing bundled node to model APIs

After qualifying the replacement APIs, finish or cancel pending private
transcription jobs. Verify the replacement embedding index or complete its
approved rebuild while the original worker is still available. Check the model
destinations and each matter's grants. The migration also supports operating
with zero APIs.

Run `./install update --root /srv/exculpata --retire-bundled-models` using the
existing node's account and state root. The normal update backup policy applies.
Use `--dry-run` to inspect the plan. The command also works when the node
already runs the current release capsule and reuses its installed images in this case.

The installer stops the old node and checks both media queues before updating
its saved selection to `none`. The replacement uses the same accounts, matter
mounts and workbench database. Generation stops using the bundled server.
Previously configured operator endpoints and grants remain available. For an
existing media node a CPU-only private API can still read, cancel, or delete its
old jobs. Its upload and retry routes are disabled. New case recordings require
the authorized transcription API. Resume and future updates keep this layout.
The original model cache stays on disk.

If startup or acceptance fails, the installer restores the saved configuration
and installation progress, then restarts the prior services. After a process interruption, rerun the same
update command so it can recover the interrupted configuration. Run
`./install doctor --root /srv/exculpata` and repeat a review, a timestamped
playback citation, and exact search against the same source on the migrated node.

An update requires a newly successful bundled encrypted backup unless no
bundled backup is configured and the operator supplies `--no-backup`. Operators
using their own backup method can use that flag after verifying their external
recovery copy against the [backup consistency requirements](STORAGE_AND_BACKUP.md).
It skips the bundled requirement; it does not validate an external backup or
ignore a configured bundled backup's failed/deferred receipt.
Resume and update validate the saved model profile, selected GPU devices,
generator precision, memory reservation and transcription free-memory threshold.
They do not substitute an automatically chosen GPU or a smaller model to pass
these checks. Resume requires sufficient current free memory before provisioning.
After a prior boot reached its provisioning seal but failed during startup or
health checks, its model services may still hold GPU memory. A normal resume of
that prepared GPU node first checks physical capacity and saved compatibility,
then observes this node's enabled running services. If a selected GPU model
service is running, resume stops only that observed service set with a 120-second
grace period and checks actual free memory before continuing. If no model service
is running, actual free memory must still pass before provisioning. A service
probe failure blocks the resume. A failure after a stop attempt restarts only
the previously observed services and explicitly leaves health unconfirmed; no
volumes are deleted. Fresh installs, resumes before the provisioning seal, and
`--prepare-only` resumes retain strict initial free-memory admission. A prepared
GPU resume dry run reports the deferred actual-free check without probing service
state, stopping services, or running Compose mutations.
Update first checks compatibility and physical total capacity before backup or
release commands; its running models may still occupy their existing allocation. Saved `bfloat16` precision requires compute capability 8.0 or newer on
every selected generator GPU, even when a new automatic plan could use `half`.
A completed offline resume or update does not require a new diarization
token; an unfinished resume that must stage models still checks its staging
options before continuing.

The new capsule is built without overwriting the prior image set while the old
runtime remains available. After a successful build and Compose configuration
validation, GPU updates stop only this node's Compose project, allow up to 120
seconds for graceful shutdown, and check actual free GPU memory again before
starting replacement services. This maintenance interruption releases the node's
own model allocation without treating other workloads' memory as available.
Competing allocations, an unavailable GPU probe, or a failed stop prevent the
replacement from starting and invoke the existing rollback. No volumes are deleted.
An update dry run previews this sequence using physical capacity; it never stops
the node and explicitly defers the actual free-memory check.

If replacement admission or startup acceptance fails, configuration is returned
to the previous release and its images are relaunched. A rollback that cannot
restore health is reported separately for operator recovery. Old releases and
images are retained for deliberate operator cleanup; the updater never prunes them.
If the restored capsule predates the egress contract, rollback checks its prior
application/authentication/storage health and explicitly reports DNS egress
isolation as unverified. Egress-contract capsules still require behavioral DNS
proof after rollback. This exception does not apply to normal install, update
or doctor acceptance; see [network egress](NETWORK_EGRESS.md).


Before fresh managed-storage initialization, the reserved names `matters`,
`.matter-purging`, and `ingestion-staging` must be absent, including broken links.
Existing initialized storage must retain its valid Exculpata marker and three
writable directories on the same filesystem. Preflight inspects that metadata
without writing or probing hardlinks; it does not delete or rename collisions.
Choose another dedicated storage root when unrelated data already uses those names.

Storage preflight requires the nearest existing creation directory to belong to
the service account and deny group/other writes. Every parent must belong to
root or that service account and prevent replacement of its child. The service
account also needs read and search access to the existing creation directory and
every ancestor, matching the portable descriptor walk used during preparation.
Execute-only ancestors are rejected by preflight; select an accessible dedicated
path or arrange the required service-account access before retrying. A trusted
sticky system directory may contain an existing private service-owned directory;
it is never accepted as the creation directory itself. Root-owned protected
parents such as `/srv` are supported when the operator first creates the
service-owned directory beneath them. Non-sticky shared writable ancestors and
parents owned by another non-root account are refused before installation.
Installation creates each missing directory component with mode `0700`, even
when the caller's umask removes owner permissions. Directory creation runs in a
short-lived isolated child that inherits only the held parent directory
descriptor and sets its own umask; the installer never changes the calling
process's umask. It rechecks ownership and replacement protection
while walking held directory descriptors, refuses symbolic links, and applies
owner-only permissions to the selected node and storage directories without
changing existing ancestor modes. If those paths change after preflight,
preparation stops before following an unsafe replacement. Only newly created
protected directories may remain after such a failure; inspect them before
resuming.

Synthetic regression tests cover invalid server names stopping before state
creation, nested node and separate matter-storage paths under umasks `000`,
`0700` and `0777` as a non-root account, and
concurrent symlink, writable-directory and foreign-owner replacements. The
backup suite also round-trips synthetic control and managed SQLite stores from
these prepared nested directories into a clean restore target. That regression
uses simulated service/backup commands; an operator still needs the real encrypted
backup and isolated recovery acceptance in [Storage and backup](STORAGE_AND_BACKUP.md).

Retained OIDC CA configuration must point to a readable valid certificate in the
canonical read-only secrets mount. Resume checks that file before provisioning;
restore a missing or invalid CA rather than replacing the saved provider options.
For a local installation that still needs its first account, installation reads
and validates password input after read-only preflight and before any node writes
or provisioning commands. Interactive entry states the 14 to 1,024 Unicode
code-point rule first, then allows three attempts. A too-short password or a
confirmation mismatch is explained and asked again; the first mistake does not
exit, and earlier answers in that run are kept. Exhausting the three attempts
exits without writing node files and without changing a saved node. Resume
still uses the saved non-secret choices, so a later run does not ask for them
again. Piping standard output, for example through `tee`, still prompts when
standard input is a terminal or `/dev/tty` can be opened. `--plain` and
`--no-color` print the rules without color. Non-interactive input, and input
that is not a terminal and has no controlling terminal, fails on the first
invalid value and names the rule and the administrator-password field. The
password itself is not printed, logged, or included in the error. Standalone
preflight and dry runs do not consume it. The one-use input is cleared at
account initialization and on error.

A successful doctor check recovers prepared-phase progress from a matching
provisioning seal even if the current progress receipt is absent or from an older
release. A successful update records preparation under its new seal and prints
the same handoff. A healthy, sealed node is not directed to rebuild with resume
merely because its progress receipt predates the current release. Browser sign-in
remains a separate unverified step.

Resume never initializes a replacement account store when a provisioning seal exists, including a seal from an older release or a damaged seal. Restore the canonical account backup first. Retained application account-file and management-root settings must exactly match the selected managed or read-only account layout before any Compose command runs.

## Teardown / uninstall

The account and the command sequence are in [Node lifecycle](#node-lifecycle).
This section is the deletion boundary.

`./install uninstall --root <node-root>` removes only that node's Compose
containers and networks. It keeps volumes, images, the node root, and matter
storage unless you also pass `--delete-data`. It does not change the service
account or group, and it does not prune Docker or touch another project.

The command prints the Compose project, the container and network ids it found,
and whether volumes, namespace images, and the node root will be removed or
kept. It removes nothing until you type the installation root exactly.
Non-interactive use requires `--yes`. `--dry-run` prints the same plan and
removes nothing. A wrong confirmation, a missing terminal without `--yes`, a
symbolic-link root, or a Compose project name that does not match this root
exits without removing anything.

Before Docker is asked to list or remove anything, `--delete-data` refuses a
node root or an external matter-storage path that is the account home, the
checkout, `/`, a path with fewer than three parts, or a path reached through a
symbolic link. A refusal at that point removes nothing. Keeping data does not
apply that deletion refusal: containers and networks for this project can still
be removed when the node root itself stays.

Resources are removed only after Docker inspect shows the Compose project
label for this root. Volume names must also start with that project name.
Images are removed only when every tag is in this node's image namespace
(`<saved-namespace>-<hash>/...` for this node's image namespace). That check happens
before any container, volume, or image is removed. An image with any tag
outside the namespace is left in place and named in the plan. `--delete-data` also
deletes the node root and, when it is outside that root, the recorded matter
storage directory if it contains this node's storage marker. If this account
cannot unlink that directory from its parent, the command removes the contents
and leaves the empty directory in place. An administrator who created
`/srv/exculpata` can then remove the empty directory.

Exit status is 0 when the plan is applied or a dry run finishes, and 1 when
uninstall refuses or a removal fails. Leaving an empty node directory because
its parent is not writable is still exit 0; the plan says so. A failure after
removal has started leaves the node root in place when that is still true.
This command does not add an installation phase.

The operating-system account is outside the node. After the node data you
asked to delete is gone, an administrator who created the dedicated account
can remove it when no other node uses it:

```bash
sudo userdel exculpata
sudo groupdel exculpata
sudo rm -rf /var/lib/exculpata-home
```

Run the directory removal only after confirming that path is the account's
HOME and that nothing else you need is stored there. Do not delete a shared
group that another service still uses.

The same boundaries, without the installer, are:

```bash
# From the node root, after reading compose.env for the project name.
docker ps -a --filter label=com.docker.compose.project=<project>
docker rm -f <container-id-for-this-project>
docker network rm <network-id-for-this-project>
# Only when deleting data:
docker volume rm <project>_<volume>
docker image rm <namespace>/<name>:<tag>
# Then remove the node root and any recorded external matter storage.
```

Confirm each id with `docker inspect` before deleting it. Do not run
`docker system prune`.

## Dependency reproducibility

See [runtime dependency locks](DEPENDENCIES.md) for the pinned Python environments,
verified tokenizer staging, and remaining whole-image qualification requirements.
These preparations do not change the community-beta prerelease support status.

When combining `--password-stdin` and `--external-generator-api-key-stdin` in
non-interactive installs, supply the initial administrator password on line 1
of standard input and the external generator API key on line 2.

## Legacy naming compatibility

Fresh Docker nodes use an `exculpata` service account and default to `/srv/exculpata`,
`config/exculpata.env`, an `exculpata-<hash>` Compose project/image namespace,
and `.exculpata-managed-storage.json`. Fresh local accounts default to
`exculpata.admin` / `Exculpata Administrator`. Legacy nodes keep the
administrator identity they already saved. Explicit choices are unchanged. See
[brand compatibility](BRANDING.md).

Existing nodes keep their names. A retained configuration file, storage marker,
or service account from the previous generation selects that generation. Use the
node's original `--root` for every command, especially with a custom root or
multiple nodes. `EXCULPATA_*` environment aliases do not identify a renamed
node. Resume/update retain saved paths, project/image namespace and environment
key spelling; an unchanged configuration remains byte-identical. PostgreSQL's
user and database, applied SQL function names, and container volume paths stay
on their existing names in both generations. There is no naming migration. A
fresh Compose file defaults an unset image namespace to `exculpata` and an unset project name to
`recordbench`, so an environment file without a project variable keeps the
existing volumes. The installer writes the fresh project name into `compose.env`.
The file uses `/tmp/exculpata-home` as the container home, and serves the
portable review model as `exculpata-qwen35-4b`. An existing node keeps the
project, namespace, and served-model id already saved in its environment.
Application health reports `Exculpata`. Install and backup checks also accept a
node that still reports the previous product name.

`./install doctor --root <node-root>` reports the naming generation. The
[checked rename contract](BRANDING.md#rename-contract) records aliases,
generation-specific coordinates, and retained container/database identifiers.
`--names exculpata` explicitly selects the new generation on a fresh node; on a
detected legacy node it refuses before changing state. This installer does not
migrate or rename a node. Do not create a new service account, move state, or
copy fresh-node paths onto an existing installation.

The Python distributions are `exculpata` and `exculpata-transcription-v2`.
After `make bootstrap`, check the installed commands from the repository root:

```console
.venv/bin/exculpata --help
.venv/bin/exculpata-workbench --help
.venv/bin/exculpata-retrieval-worker --help
.venv/bin/transcription-v2 --help
```

The previous product's command names (`case-intelligence-workbench`,
`case-review-bench`) remain available and print a one-line deprecation notice to
stderr. Both the review alias and `python -m case_intelligence.review_bench`
now launch the standard workbench with its authentication and storage checks.
The alias keeps port 8765 and accepts only the IPv4 loopback address.
Use `exculpata-workbench` for new installations. The alias never imports
a historical pilot directory automatically. Preserve any such directory
separately before migrating original files through authorized intake.
`transcription-v2` keeps its name.
