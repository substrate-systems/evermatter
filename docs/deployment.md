<!-- authority:non-specification -->

# Evermatter — remote deployment

This guide covers the **remote tier**: running Evermatter as an always-on HTTP service
behind a public HTTPS endpoint so you can reach your vault from **claude.ai** on
the web or mobile as a custom connector. The local-only path (Claude Code over
stdio, no cloud) is in [../QUICKSTART.md](../QUICKSTART.md); start there if you
don't need mobile access.

This personal remote profile is still one user and one vault. The managed hosted
service uses the same single-vault runtime as a private tenant cell behind a
separate shared control plane; it is not made multi-tenant by pointing several
accounts at the server configured below. Evermatter Cloud operators should also
read the Cloud runbooks in [runbooks/](runbooks/) and the
[Substrate control-plane contract](substrate-control-plane-contract.md).

Throughout, replace `<your-host>` / `example.com` with your own hostname.
For the guided ≤15-minute bring-up, start with
[remote-quickstart.md](remote-quickstart.md); this document is the reference.
For structured logs, metrics, and diagnosing a failure after the fact, see
[observability.md](observability.md).
For host-configured content ceilings between owner clients, see
[connector boundaries](connector-boundaries.md).

## Architecture

```
┌──────────────────┐   HTTPS    ┌──────────────────────────────┐
│   claude.ai      │ ─────────▶ │ public edge (CDN / tunnel)   │
│   (mobile/web    │   bearer   │ kb.example.com               │
│    backend)      │            │ TLS terminated at edge       │
│  160.79.104.0/21 │            └──────────────────────────────┘
└──────────────────┘                          │
                                              │ tunnel
                                              ▼
                            ┌────────────────────────────────────┐
                            │ host: Linux / Windows              │
                            │                                    │
                            │   FastMCP @ 127.0.0.1:8765         │
                            │   GitHub OAuth (single user)       │
                            │   ↓                                │
                            │   MCP tools (find, get, note, …)   │
                            │   ↓                                │
                            │   <vault>/Knowledge Base           │
                            └────────────────────────────────────┘
```

**Why a public endpoint, not a tailnet-internal one?** claude.ai's MCP client
fetches the connector URL *from Anthropic's cloud infrastructure* (egress range
`160.79.104.0/21`), not from your phone. A purely internal hostname is therefore
unreachable. The auth boundary is not network membership but **GitHub OAuth**,
locked down to a single GitHub login via a custom `SingleUserGitHubVerifier`
wrapping FastMCP's `OAuthProxy`. claude.ai discovers the OAuth endpoints at
`/.well-known/oauth-authorization-server`, registers itself via Dynamic Client
Registration at `/register`, and walks the standard authorize → token → use flow.

**Downtime.** A single-host deployment without an always-on box accepts downtime:
when the host is asleep, mobile writes fail with a connection error — fall back to
editing the vault directly (the local capture path). Run on a box that stays up
(or a cheap VPS) if you want reliable mobile access.

### Managed hosted topology

The managed service has a different ingress and ownership boundary:

```text
client
  -> Substrate public auth / gateway / Home
  -> authoritative account mapping + internal entitlement
  -> one private Evermatter cell
  -> one tenant vault + isolated state/log/secret roots
```

The public gateway derives the destination from the authenticated account. No
public body, URL, query, cookie, or header may select a tenant, cell, private
endpoint, credential, or vault path. Each cell accepts only its unique private
gateway/operator identity and exposes content-free readiness. Optional embedding
and media workers start only from provider-neutral cell policy and soft-fail to
durable capture and lexical recall.

Deployment supplies private networking, process/container isolation, encrypted
tenant volumes, secret injection, backup object storage, and KMS integration.
That is encryption at rest and owner-scoped access—not zero-knowledge or
end-to-end encryption. Search and indexing require plaintext in cell memory, so
operators must minimize and audit volume access and keep content, queries, paths,
and credentials out of operational logs.

The gateway and cell negotiate a versioned protocol and are tested as a pair.
Optional response fields may be added compatibly; command, parameter, or stable
error removal requires a coordinated rollout. Pin the cell release per tenant,
take a verified canonical snapshot before a file-format migration, and canary new
gateway/cell pairs. Rollback stops routing, drains the affected cell, and starts
the previous protocol-compatible image against the same vault. It never rolls
canonical Markdown/media backward; disposable sidecars can be rebuilt.

Paddle is not installed in, called by, or trusted by an Evermatter cell. Substrate
owns Paddle checkout, webhooks, portal, reconciliation, and the provider-neutral
entitlement projection consumed before routing and at cell startup. Paddle MCP
is an operator/development aid for that control-plane lane, not production
runtime infrastructure.

## 1. Install dependencies

```powershell
cd /path/to/evermatter

# Install Python deps (creates .venv automatically).
#   --extra embeddings pulls torch + sentence-transformers for HYBRID search.
#   --extra media pulls faster-whisper + Pillow + pypdfium2 + markitdown for
#   SERVER-SIDE media extraction (auto transcribe/OCR/parse uploaded binaries →
#   searchable). On Windows the [media] extra also pins the CUDA-12 runtime
#   (cublas/cudnn/cudart) that ctranslate2 needs alongside torch's cu132 build.
uv sync --extra embeddings --extra media
```

Media extraction needs two **system** tools (not pip-installable):

- **Tesseract OCR** (images): `winget install --id UB-Mannheim.TesseractOCR -e`.
  The installer doesn't add it to PATH; the server auto-discovers it at
  `%ProgramFiles%\Tesseract-OCR\`, or set `EVERMATTER_TESSERACT_CMD`.
- **ffmpeg** is bundled by PyAV (pulled via faster-whisper), so audio/video decode
  works without a separate install.

Verify the GPU media path: `uv run python scripts/verify-media-gpu.py`.

The `media` extra reads PDF, Word, Excel, PowerPoint, HTML, EPUB, OpenDocument
(text, spreadsheet, presentation) and RTF files. Plain text, email and calendar
files need no extra.

OCR detects each image's script with Tesseract's OSD model first. It then reads the
image with the installed script models for that script and the installed language
packs written in it. A page with too little text for detection reads with
`EVERMATTER_OCR_DEFAULT_LANGS` (for example `eng+jpn`), or with Tesseract's default
English when the variable is unset. Tesseract 4.x does not name its model
directory, so on it OCR skips script detection and reads each image once in
Tesseract's default language. To read Japanese, install the `jpn` and
`jpn_vert` packs and the Japanese script models (Debian: `tesseract-ocr-jpn`,
`tesseract-ocr-jpn-vert`, `tesseract-ocr-script-jpan`, `tesseract-ocr-script-jpan-vert`).

A personal install with Tesseract 5 can read every picture with one list of models instead:
set `EVERMATTER_OCR_ALWAYS_LANGS`, for example
`eng+Latin+Arabic+Cyrillic+Devanagari+HanS+Japanese+Thai`. OCR then reads each
picture once with the listed models that are installed, together, without script
detection. Use this when your pictures hold text in several alphabets, or are
photographed pages, which script detection often misreads. A name matches either
form a model is installed under, so `Latin` also matches `script/Latin`. Install
the script models first (Debian: `tesseract-ocr-script-latn`, `-arab`, `-cyrl`,
`-deva`, `-hans`, `-jpan`, `-thai`). Then run `evermatter doctor`: its
`ocr.always_langs` check names the models that read and any that are missing.
Installed models that the list leaves out stop reading pictures. Vertical
models never join the pass. Scanned PDF pages keep routing by script, which now finds the installed script models. Each
picture takes longer to read in the background, because every listed model reads it; video scene frames are read as pictures, so a video pays this once per frame.
Cloud cells ignore the setting. Pictures read before you set it keep their text
until you reprocess them.

Reading one picture has a limit: each OCR pass may use half an hour of processor time, and all passes of the
picture together one hour. When the pass with all listed models reaches it, OCR stops that pass and reads
the picture with the listed models whose name or letters match its detected script, and with the installed
vertical models that match beside them. When the list holds only such models, it does not read again. When
no installed model matches, as for Korean, and for Japanese without the Japanese script model, the first
listed model reads the picture. The page of a picture that was read this way opens its text with a line that
says it is incomplete, search results say so in the picture's label, and `extracted_by` ends in
`+incomplete`. From the third restart that cut its reading, a picture is also read by its detected script,
and a picture that a restart cut waits behind the others. An incomplete picture gets no second reader: that
reader's thresholds were set on whole readings. A search never finds a page by the words of the line.
`evermatter doctor` lists the incomplete texts of a vault in store mode.

To read an incomplete picture again, reprocess it. That one reading takes the full way with four times the limit.
When that was not enough either, list fewer models, or use a smaller or cut picture. A new reading replaces a
complete text only with another complete one. A picture that gave no text within its limits is blocked as
`reading_limit` until you retry it, and that retry has the same larger limit. Each scanned page of a
document has the limits of a picture: the document says at the start of its text and at the page which pages are
incomplete, and a document of which no page could be read within the limits is blocked. A shorter list makes
each picture faster to read.

A personal install that reads every picture with `EVERMATTER_OCR_ALWAYS_LANGS` can add a second
reader for Japanese and Cyrillic text in photos. Tesseract still reads first. When it kept only a small
share of a picture's words, RapidOCR reads the picture again. Its text replaces Tesseract's kept text
only when it is mostly Japanese or Cyrillic, passes the reader's guard, and Tesseract's own reading was
mostly in that script, in a script the reader may replace, or held no letter. Otherwise Tesseract's text
stays. When the second reader replaces the text, Tesseract's whole text moves to `## Low-confidence OCR`,
outside search, and `ocr_confidence` stays Tesseract's. The engine label then reads
`tesseract+rapidocr-<version>`, with `-kept` when Tesseract's text stayed and `-stopped` when the read
hit a limit.

1. Install the extra. A service that `install-service` or `upgrade` manages with the `media` profile
   has it, and every upgrade keeps it. An upgrade from a release before 0.228.0 leaves it out,
   because the older launcher chooses the extras. When `import rapidocr` fails in the serving
   release, run `bash scripts/upgrade.sh --refresh-launcher --profile media --package-version VERSION`
   from a checkout of the serving release. In a checkout, keep the extras the install already has:
   `uv sync --extra embeddings --extra media --extra ocr-second-reader`. Other managed profiles do not
   carry it: switch the service to the `media` profile, because a package added by hand to a managed
   release is gone after the next upgrade.
2. Set `EVERMATTER_OCR_SECOND_READER=on` for every script the install ships, or a comma list such as
   `cyrillic` for some of them. Unset or `off` keeps the reader off.
3. Restart the service.
4. Run `evermatter doctor`. Expected result: `ocr.second_reader` passes and names the scripts that read.
   Until the served Cyrillic model is fetched, the check warns that the artifact is not installed. The
   reader fetches it for the first picture that needs it; `evermatter warm`, run with the reader's
   setting, fetches it at once.

The `ocr.second_reader` check warns, and names the cause, for a missing extra, another RapidOCR version,
a missing Cyrillic artifact, a model file that differs from the pinned one, an always-read list that does
not apply, a Cloud cell and each script name the install does not ship. A picture keeps Tesseract's text
and the label `tesseract` while the reader cannot run. RapidOCR itself never downloads a model. The Cyrillic
model is a served artifact: the reader fetches it through the served-models path, or reads it from
`EVERMATTER_MODEL_ARTIFACT_DIR`.

The reader runs in one background process that keeps its models in memory while the media child runs,
and each gated picture takes more worker time. A read that runs past its timeout, or a reader process
that fails, stops that picture with Tesseract's text and starts a new process for the next one. Scanned
PDF pages, video scene frames and pictures that OCR routes by script never go to it. Cloud cells ignore
the setting, and the Cloud image does not install the extra. Pictures read before you turn it on keep
their text until you reprocess them.

OCR leaves each word with a confidence under `EVERMATTER_OCR_WORD_CONFIDENCE_FLOOR`
(default `70`, scale 0 to 100) out of search. The sidecar keeps those words in a
`## Low-confidence OCR` section. Set the variable to `0` to keep every word searchable in each image that OCR reads from then on.

`EVERMATTER_MEDIA_ENGINES` limits which engines run, for example `documents,ocr`.
Unset, a personal install runs every engine and a Cloud cell runs none. cellctl
renders the variable into a Cloud cell, for one cell or as the fleet default.
HEIC photos are read only with libheif 1.23.7 or newer. The `ml`, `cuda` and `cloud` images and the `image-codecs` extra hold it; with an older one the photos are kept and wait. See `docs/runbooks/cloud-media.md`.

Lean / CPU-only boxes can skip all of this — set
`EVERMATTER_DISABLE_MEDIA_EXTRACTION`; uploads still work, just without server-side
searchable-text extraction. CPU also works (no GPU needed), just slower — pick a
smaller Whisper model with `EVERMATTER_WHISPER_MODEL=base`. The CUDA-12 wheels above
are Windows + GPU only, unused on CPU.

To make **existing** Evidence/media files searchable (one-shot back-fill; new
uploads are handled automatically), run the command below. It refuses a vault in the
store: there, ask a connected chat to call `manage_memory` with operation
`media.process` and no path.

```powershell
uv run python -m evermatter backfill-media --dry-run   # preview (writes nothing)
uv run python -m evermatter backfill-media             # do it (CPU or GPU)
```

It writes a sidecar if missing, extracts text (OCR/ASR/PDF), and CLIP-embeds
images. Idempotent. Flags: `--no-ocr` (sidecar + CLIP only), `--no-clip`,
`--vault <root>`.

Media discovery, binary hashing, extraction compute, and the usual
sidecar/transcript/failure index fanout run outside the global vault mutation
boundary; only the revalidated per-artifact canonical commit is fenced. Lock
telemetry can still show short named `background_media_clip_commit` and
`background_media_scene_frame_commit` holders while CLIP vectors or persisted
scene frames commit. Those are the measured residual paths, not a stuck scan.

## 2. Set up a public HTTPS URL

You need a hostname for step 3. Pick **one**:

**Option A — Cloudflare Tunnel.** Needs a domain you own in Cloudflare; more
burst-tolerant under load. Prereq:
`winget install --id Cloudflare.cloudflared`.

```powershell
cloudflared tunnel login
pwsh -File scripts/setup-cloudflared.ps1 -Hostname kb.example.com -TunnelName evermatter-host
#   -> https://kb.example.com (script makes the tunnel + DNS + auto-start service).
```

In the Cloudflare dashboard for this hostname: Bot Fight Mode **OFF** + no WAF
managed ruleset (Security Level low); the edge caps requests at ~100s.

**Option B — ngrok.** No domain needed; every ngrok account gets one free static
dev domain. Claim it in the ngrok dashboard, then:

```powershell
ngrok config add-authtoken <your-authtoken>
ngrok http 8765 --url https://<you>.ngrok-free.dev
```

For an always-on Windows service instead of a foreground process, use
`pwsh -File scripts/setup-ngrok.ps1 -Domain <you>.ngrok-free.dev -Port 8765`.

Free-tier limits: 120 requests/min, ~20k requests/month, and a one-time browser
interstitial on first visit (click through once; it does not recur). Fine for
one person; upgrade or switch to Cloudflare if you outgrow the cap.

**Why not Tailscale Funnel?** Funnel is beta, has non-configurable bandwidth
caps, and its shared relay throttles claude.ai's connector request bursts —
producing a "looks disconnected" failure that has nothing to do with Evermatter
itself. It is no longer the recommended no-domain default (ngrok's static
domain is more burst-tolerant), but existing Funnel deployments keep working.
If you're already running it:

```powershell
tailscale funnel --bg --https=443 http://127.0.0.1:8765
tailscale funnel status        # note the URL, e.g. https://<device>.<tailnet>.ts.net
```

## 3. Create a GitHub OAuth App (one-time, ~3 min)

At <https://github.com/settings/developers> → **OAuth Apps** → **New OAuth App**:

| Field | Value |
|---|---|
| Application name | `Evermatter` |
| Homepage URL | `https://kb.example.com` |
| Authorization callback URL | `https://kb.example.com/auth/callback` |

Save the generated **Client ID** and **Client Secret**.

## 4. Populate `.env`

Create `.env` in the repo root:

```
EVERMATTER_BASE_URL=https://kb.example.com
EVERMATTER_GITHUB_USERNAME=<your-github-login>
EVERMATTER_GITHUB_USER_ID=<positive-numeric-id-from-GitHub>
GITHUB_CLIENT_ID=<from step 3>
GITHUB_CLIENT_SECRET=<from step 3>
# Required root for durable opaque sessions. Rotation revokes every session.
# Generate: python -c "import secrets;print(secrets.token_urlsafe(48))"
EVERMATTER_JWT_SIGNING_KEY=<long-random-string>
# Required: vault root — the folder that contains Knowledge Base/
EVERMATTER_VAULT_PATH=<your-Obsidian-vault-root>
```

`EVERMATTER_BASE_URL` must match your public hostname (from step 2) exactly — no
trailing slash, no `/mcp` suffix. `EVERMATTER_GITHUB_USERNAME` is case-insensitive but
must be the *login*, not the display name. `EVERMATTER_GITHUB_USER_ID` is the positive
numeric `id` returned by `GET https://api.github.com/users/<login>`; authorization
must match both values. `EVERMATTER_VAULT_PATH` is **required**:
claude.ai connects over HTTP and passes no environment, so the service resolves the
vault solely from this line in `.env` at startup.

### Whose `.env` is read

An HTTP server reads the `.env` in the folder it starts in, because you choose that
folder. A managed worker keeps the vault and state folder of its service manager, and a
cloud cell reads no `.env`. A command, and a server that an app starts with `--transport stdio`, run in
whatever folder their caller is in. For them a folder counts only when one of these
holds:

- the folder is the source checkout that the running package is loaded from;
- the folder is the working directory that the installed service records: in its
  systemd user unit on Linux, its launch agent on macOS, or its `AppDirectory`
  value on Windows. Only the service under the default name counts;
- the environment sets `EVERMATTER_FOLDER_ENV` to the full path of that folder. A
  relative path does not count, and neither does a line in any `.env`. Name only a
  folder of your own: every line of its file then counts.

What each one takes from the `.env` in a folder that counts:

| Process | Takes |
| --- | --- |
| Server on stdio | every line |
| `evermatter doctor` | every line but `FASTMCP_*` |
| `evermatter auth sessions`, `revoke`, `issue-local` | `EVERMATTER_*` lines (or their older names) |
| `evermatter setup --remote` | the answers it asks for, as defaults; its final check uses every line but `FASTMCP_*` |
| `evermatter setup` | `EVERMATTER_BASE_URL`, unless you pass `--mcp-url` or `--stdio` |
| `evermatter agenda` | nothing, unless `FASTMCP_ENV_FILE` in the environment names that file |
| the backup and media jobs of a cloud cell | nothing |
| every other command | its CPU thread and worker limits; its vault and state folder come from the environment, or from `--vault` where the command takes it |

A `FASTMCP_ENV_FILE` line and an `EVERMATTER_FOLDER_ENV` line have no effect in any `.env`.
The service does follow a `FASTMCP_ENV_FILE` line in its `service.env`. When `service.env` holds
that line and no `FASTMCP_HOME`, `auth` and `agenda` cannot tell which store the service uses:
export `FASTMCP_HOME` for them.

A stdio server, `doctor`, `auth` and `setup` also say when they leave a file out: when
it holds an Evermatter line that they would take, or for a stdio server a `FASTMCP_*` line,
stderr names it once and says how to ask for it. A command that stops prints only its reason,
`setup --remote` on stdout. A stdio server writes the same line into its log, and
`evermatter doctor`, run in that folder, shows it under `env.file`. The other commands
say nothing.

`evermatter setup --remote` stops with exit code 2 and writes nothing when the folder does
not count and its `.env` holds a setting of Evermatter, of fastmcp or of a GitHub OAuth App.
`evermatter doctor --remove-retained-replica` stops with exit code 2 when an unused file names
another `EVERMATTER_VAULT_PATH`, `EVERMATTER_STATE_ROOT` or `EVERMATTER_HOSTED_STATE_ROOT` than
the one in use, or when that line needs a `${NAME}` from the environment that is not a home
folder such as `${HOME}`, unless you pass `--vault`.

If a server that an app starts stops after an update with `EVERMATTER_VAULT_PATH is not
set`, add that setting to the app's entry for Evermatter. For Claude Code and Codex, this
command writes such an entry:

```bash
evermatter setup --vault PATH --stdio --replace-client-registration
```

A service from `install-service.sh --release` runs in its own folder, not in the checkout
that holds your `.env`. An `evermatter` that you installed separately, for example for
`evermatter auth`, reads the checkout's `.env` only when you name the checkout first:

```bash
export EVERMATTER_FOLDER_ENV="$PWD"
```

```powershell
$env:EVERMATTER_FOLDER_ENV = $PWD.Path
```

## 5. Sanity-test locally

```powershell
# Configuration profile check
uv run python -m evermatter doctor --profile remote

# stdio (no auth needed)
uv run python -m evermatter --transport stdio
# Ctrl-C to stop

# HTTP (OAuth required)
uv run python -m evermatter --transport streamable-http --host 127.0.0.1 --port 8765
# In another terminal:
#   curl.exe -i http://127.0.0.1:8765/mcp                      → expect 401
#   curl.exe -i http://127.0.0.1:8765/.well-known/oauth-authorization-server
#                                                              → expect JSON metadata
```

Once the tunnel is up (step 2) and `.env` is populated (step 4), one command runs the
equivalent checks above, plus the public OAuth-discovery and bare well-known endpoints
through the live tunnel. Run it in the folder that holds `.env`. An `evermatter` that you
installed, for example with `uv tool install`, reads the file only when you name that
folder first. Every line of the file then counts, so name only a folder of your own:

```bash
export EVERMATTER_FOLDER_ENV="$PWD"
```

```powershell
$env:EVERMATTER_FOLDER_ENV = $PWD.Path
```

```bash
evermatter doctor --profile remote --probe
```

## 6. Install as a service (auto-start on boot)

**Option 0 (container):** `docker compose --profile cloudflared up -d` (or
`--profile ngrok`) runs the lean server plus the tunnel as one supervised unit.
Use `docker compose -f compose.yaml -f compose.ml.yaml ...` for CPU hybrid search,
or `docker compose -f compose.yaml -f compose.cuda.yaml ...` for NVIDIA/Linux
CUDA capability. The CUDA image remains CPU-default at idle unless you explicitly
set performance mode. See [docker.md](docker.md). The native services below suit
Windows live vaults (Docker Desktop/WSL2 bind mounts miss live file-watch events)
and hosts where Docker isn't wanted. macOS is not a host Evermatter can serve: the
held-filesystem substrate every governed write acquires a reserved-path root
through has no darwin backend, so the server refuses there.

Pick your platform — both run the same `streamable-http` server and differ
only in the OS service manager. The release commands create or update a separate
PyPI-backed service venv, load the repository `.env` into the service manager,
doctor-gate the selected profile and remote configuration, start the service, and
verify that local `/mcp` returns the expected OAuth `401`.

The default `standard` profile is multimodal but not permanently model-resident.
Evidence work is durable and serialized through one disposable child; after
`EVERMATTER_MEDIA_IDLE_SECONDS` (default 300) without work, that child exits and returns
its RAM plus MPS/MLX/CUDA state. After the deadline, maintainers can verify the
persistent-core envelope with `python scripts/verify-resource-envelope.py` (targets:
one service, zero media children, <=512 MiB pre-cache RSS, and <1% idle CPU). GPU
acceptance is checked separately with `nvidia-smi` or Activity Monitor: the idle
core must not be a CUDA compute process and targets <200 MiB GPU delta.
On macOS the JSON also reports Activity Monitor's physical-footprint metric via
`proc_pid_rusage`; use `--max-memory-mb` for an optional physical-footprint
limit. That limit is evaluated only when every server PID has a native sample,
while `--max-rss-mb` keeps its existing RSS meaning.

### Linux service with a one-core quota

Under `CPUQuota=100%`, serving and media threads can use up the same period's
CPU budget in parallel when they run across several cores. Place the whole
service on one assigned logical CPU. The media child inherits the service's
affinity and runs at lower priority. It continues existing speech jobs as
foreground demand falls. [systemd scheduling options](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#CPUAffinity=)

1. Assign one logical CPU from the service's allowed CPU set. Use the host's CPU placement for other services.
2. Set `CPUAffinity=` to that CPU in the service's systemd drop-in, then apply it through the normal service deployment.
3. Verify the serving worker and media child share the CPU and cgroup. The media child has the higher nice value.

**macOS (launchd) — does not work today:**

Kept for the darwin held-filesystem backend that does not exist yet. The
service starts and every governed write refuses at the reserved-path root, so
this is a record of the intended shape rather than a route to follow.

```bash
bash scripts/install-service.sh --release
# Re-run after a package or .env change to update and restart the service.
# Developer checkout mode: bash scripts/install-service.sh --repo-dev --profile standard
# Uninstall (new installs): launchctl bootout gui/$(id -u)/com.evermatter && rm ~/Library/LaunchAgents/com.evermatter.plist
# On an install that has not moved, use com.exomem and com.exomem.plist instead.
```

**Linux (systemd --user):**

Add `--seamless` to a release install to preserve existing client connections
during later worker upgrades. First enablement requires one reconnect; see
[managed service upgrades](managed-service-upgrades.md) for setup and recovery.

```bash
bash scripts/install-service.sh --release
# The installer attempts to enable user linger so the service survives logout.
# Re-run after a package or .env change to update and restart the service.
# Developer checkout mode: bash scripts/install-service.sh --repo-dev --profile standard
# Uninstall (new installs): systemctl --user disable --now evermatter.service && rm ~/.config/systemd/user/evermatter.service
# On an install that has not moved, use exomem.service instead.
```

**Windows (NSSM):**

```powershell
# Prereq: NSSM must be installed and on PATH. Easiest:
#   winget install NSSM.NSSM
# or download from https://nssm.cc/download and add nssm.exe to PATH
# (or pass -NssmPath "C:\path\to\nssm.exe" to the script below).
# The script self-elevates; approve the UAC prompt.
pwsh -File scripts/install-service.ps1 -Release
# The installer creates/updates the PyPI service venv and verifies /mcp -> 401.
# It is idempotent: re-running against a registered service reconfigures it in
# place and reuses the venv the service is already installed against.
# Developer checkout mode is still available when .venv already exists:
#   pwsh -File scripts/install-service.ps1
# Uninstall (new installs):
#   nssm stop evermatter && nssm remove evermatter confirm
# On an install that has not moved, substitute exomem for evermatter.
# Restart (after .env edits): elevated shell required
#   Start-Process -Verb RunAs -Wait sc.exe -ArgumentList 'stop','evermatter'
#   Start-Process -Verb RunAs -Wait sc.exe -ArgumentList 'start','evermatter'
```

**Upgrading after a release — run this, not a bare `uv pip install`:**

```powershell
pwsh -File scripts/upgrade.ps1
# Explicit policy: -CliSync auto|always|never (default: auto)
```

Requires PowerShell 7+; Windows PowerShell 5.1 is refused up front rather than
allowed to fail obscurely partway.

The service runs a PyPI-backed venv that is **not** the repo checkout, so `git pull`
never touches it. `upgrade.ps1` locates that venv from the NSSM registry, prints the
`target:` version it resolved before touching anything, upgrades it, **fails if the
venv did not actually end up on that target** (a `uv` that exits 0 having applied
nothing is the failure this catches — #578), repairs the CUDA torch build, gates on
`doctor`, restarts, and then asserts the **live** `/health` version matches what it
just installed. It then records a
non-secret managed-install manifest and, in the default `auto` mode, aligns an
existing uv-managed `evermatter`, `exomem` or `kb` command to that exact verified release. `auto`
never installs a command that was absent; `always` may install it; `never` leaves
CLI management alone. `-SkipRestart` stages only the service venv and deliberately
defers CLI alignment until a later run verifies the live release. No elevation is
needed.

The CLI and service need release parity, not dependency parity. The uv-tool CLI
stays lean while a `standard` or `media` service keeps its embedding/media extras;
duplicating Torch and model dependencies into the command environment is wasteful.
Check the resolved command and its paired service identity without loading those
optional stacks:

```powershell
evermatter --version --json
kb --version
```

On Linux, `bash scripts/upgrade.sh` provides the same behavior with
`--cli-sync auto|always|never`.

A second service on the same machine (its own unit, port and vault, such as a
client cell beside a personal one) upgrades with `--unit-file <its unit>`. The
script reads that service's vault from the unit's own environment, never from the
checkout's `.env`, and refuses to continue when the unit names none: pass `--vault`
then. For a unit that is not the default one, `--cli-sync auto` leaves the uv-tool
CLI alone, and the managed-install manifest keeps naming the service it already
names. A CLI sync installs the CLI's entry points into
`${XDG_DATA_HOME:-~/.local/share}/evermatter/cli-bin` and links them into uv's bin
directory. It keeps an operator-owned launcher there (a regular file where uv would
put its symlink), so a later uv reinstall or uninstall never deletes that launcher.

### Windows upgrade: legacy idempotency runtime DACL

Evermatter 0.47.0 began requiring a protected, principal-private DACL on Windows
idempotency runtime state. An install upgraded from 0.46.0 or earlier can already
have a runtime directory whose inherited ACL does not meet that contract. Evermatter
does not silently rewrite it: the service and `evermatter doctor` fail closed and print
the exact offending path plus a one-line `icacls.exe` repair for the current runtime
identity.

Stop the process that owns the reported runtime, open an elevated PowerShell as
that intended owner, copy the complete command from the error, run it, then restart
the process. The command resets and protects only the named entry; it is not
recursive. Do not delete the idempotency database to bypass validation. A command
generated by a normal user is not a repair for a LocalSystem-owned path: run the
diagnostic under the identity that owns the runtime.

The trustee set is exact. LocalSystem state permits only LocalSystem and
Administrators; normal-user state permits that user's SID plus LocalSystem and
Administrators. One `EVERMATTER_WRITER_LEASE_STATE_DIR` therefore cannot serve both an
NSSM LocalSystem service and a direct user process. More importantly, that directory
also anchors the process-safe mutation lock. Do not point the two identities at
separate state roots and then mutate the same vault concurrently. Route ordinary
mutations through the service. Before direct CLI maintenance such as `evermatter index`,
stop the service, use a user-private state root, finish the command, and restart the
service. `evermatter mode` only updates machine configuration and does not enter the
vault mutation path.

Releases carrying semantic parser changes bump the parser generation used by the
lexical, vector, graph, pack, and count sidecars. Canonical Markdown is not
rewritten. After upgrading, quiesce vault mutations and explicitly run
`evermatter maintain --reconcile` on the host to
refresh stale derived rows; service restart alone does not promise this rebuild. Anonymous
unit references whose normalized content changed become explicitly stale rather
than resolving to a nearby unit; authored `^anchors` remain the stable reference
mechanism. A full `maintain_memory(mode="fix", rebuild_embeddings=true)` rebuild
is optional when exact vector regeneration is required.

Upgrading by hand is the trap this replaces: `uv pip install --upgrade evermatter[...]`
ignores `[tool.uv.sources]` (only `uv sync` reads it), so it silently pulls the PyPI
**CPU** torch wheel over the CUDA build and moves embeddings/media onto the CPU with
no other symptom. `doctor` now fails on that state when an NVIDIA driver is present
(set `EVERMATTER_ALLOW_CPU_TORCH=1` to accept CPU deliberately).

### Renaming an existing `kb-mcp` service

Boxes provisioned **before the `kb-mcp` → `exomem` rename** still run the Windows
service under the old name `kb-mcp`. The code is renamed, and `install-service.ps1` /
`restart.ps1` follow the machine's anchored install name, but the installed NSSM
service isn't — it must be re-registered once per box. `restart.ps1` falls back to
the legacy `kb-mcp` name automatically so it keeps working until you migrate; to
finish the rename, run these in an **elevated** PowerShell (the old service must be
removed first or it collides with the new one on port 8765):

```powershell
sc.exe stop kb-mcp
nssm remove kb-mcp confirm
pwsh -File scripts/install-service.ps1   # installs + starts the anchored service, re-grants no-UAC rights
```

The cloudflared tunnel/funnel targets the **port** (127.0.0.1:8765), not the
service name, so it keeps working across the rename. Verify the service the installer
reports with `sc.exe query <service>` (RUNNING), and `sc.exe query kb-mcp` (should not exist).
New installs use `evermatter`; an install that has not moved uses `exomem`.

## 7. Add to claude.ai

To install everything in one upload, open `https://kb.example.com/claude-plugin.zip`, upload the file as a plugin in Claude, then connect Evermatter from the plugin's **Connectors** tab. The plugin carries the connection, every skill and the hooks. To add only the connection:

1. claude.ai → Settings → Connectors → **Add custom connector**
2. **Name**: `Knowledge Base` (or whatever)
3. **Server URL**: `https://kb.example.com/mcp` (this host's public hostname)
4. Leave **OAuth Client ID** and **OAuth Client Secret** blank — claude.ai uses
   Dynamic Client Registration against your `/register` endpoint.
5. Save. claude.ai opens a GitHub login window → log in (only the user in
   `EVERMATTER_GITHUB_USERNAME` is allowed) → approve consent → redirects back to
   claude.ai. The tools appear in the palette.

## Machine-local state placement (and file-sync agents)

Machine-local derived state — the semantic/lexical/graph index stores, the graph
epoch and receipt records, the deferred-index queue, media-job and governance
sidecars, due/review projections, and their rebuild scratch files — lives
**outside the vault**, in a per-user, per-vault state root:

1. `EVERMATTER_STATE_ROOT` environment override (absolute path, used verbatim), else
2. `%LOCALAPPDATA%\evermatter\state` on Windows, else
3. `$XDG_STATE_HOME/evermatter/state` (default `~/.local/state/evermatter/state`) on POSIX,

with one subdirectory per vault, keyed by the vault's resolved path. A machine that
predates the rename keeps the `exomem` directory name until `evermatter move-state`
renames it. The machine decides its product name once, from the state directory: the
new name when `evermatter` is a real directory or `exomem` links to it, else the old
name when any `exomem` location exists, else the new name. The state root, the Linux
logs, the import journals and the POSIX mode config directory (`~/.exomem`) all follow
that one answer, so creating one folder never splits the others. `move-state` works on Linux, macOS and Windows. It renames
each location and leaves a link at its old path — a symbolic link on POSIX, a
junction on Windows — so an older release or a hook that still names the old path
reaches the same data through it, or fails closed on it rather than on an empty
store. It stops every installed service that uses the state before the move and
starts each one again afterwards, points each service's state root setting at the
new path, and refuses while another process or an unfinished service upgrade uses
the data. If the command itself is killed between a location's rename and the link it
leaves behind, that location ends up renamed with no link at its old path, and the services
it stopped stay stopped with their state root settings unchanged. `move-state` run again
reports nothing to move because the data already sits under the new name; `move-state --undo`
followed by `move-state` recreates the link and points the services at the new path — start the
stopped services only after both of those runs are done, because the first leaves the state back
at the old name while the second renames it again. `--undo` renames everything back and leaves a link at each new path;
`--dry-run` shows the moves and what happens to each service. The Windows
machine-wide folder (`%PROGRAMDATA%\evermatter` on a new or moved install,
`%PROGRAMDATA%\exomem` before the move, with the mode config, logs and
custody root) moves through the installer path below, not this command; on Windows only the
per-user state home and journals move here. The vault
itself carries only user content, so a file-sync agent watching it (Syncthing,
Dropbox, OneDrive, iCloud) has no index store, epoch file, lock, or rebuild
scratch to hash, hold, or replace — the failure class that has caused
whole-vault rebuild chains and warm-up stalls when live state synced between
machines.

### Moving an existing install to the new names

New installs use the Evermatter names: on Linux, `$XDG_CONFIG_HOME/evermatter`
(default `~/.config/evermatter`), `$XDG_DATA_HOME/evermatter/service` and the
systemd user unit `evermatter.service`; on macOS, `~/Library/Application Support/Evermatter`
and the launchd label `com.evermatter` (`~/Library/LaunchAgents/com.evermatter.plist`);
on Windows, the NSSM service `evermatter` and `%ProgramData%\evermatter`. An install
that has not moved keeps its `exomem` names. An ordinary install re-run or upgrade
(`scripts/upgrade.sh`, `scripts/upgrade.ps1`, or re-running `install-service`) keeps
an existing machine on its current names.

The CLI, doctor, upgrade and service scripts find an install under either name.
On Linux and macOS the decision is anchored on the installed unit file: the new
unit present means the new names; otherwise the old unit present means the old
names; otherwise an old `service.env` or the old default service root means the
old names; otherwise the new names. On Windows the machine-wide folder decision
is anchored on `%ProgramData%`: `%ProgramData%\evermatter` when it is a real folder
(or `%ProgramData%\exomem` is a link to it), else `%ProgramData%\exomem` when it
exists, else `evermatter`.

Move an install only on request. On Linux and macOS run:

```bash
bash scripts/install-service.sh --move-to-new-names
```

On Windows run this in an elevated PowerShell:

```powershell
pwsh -File scripts/install-service.ps1 -MoveToNewNames
```

Undo with `--undo-move-to-new-names` or `-UndoMoveToNewNames`. These flags cannot
be combined with other install options. The move stops the service, renames the
paths, installs the unit under the new name, removes the old unit and starts the
service again if it was running. If any step fails, it puts everything back and
the install keeps running under the old names. Each renamed old path remains as a
link to its new path (a junction on Windows), so an older release or hook that
still names it keeps working; the undo removes those links and moves the folders
back.

On Linux the service root moves only when it is the default
`$XDG_DATA_HOME/exomem/service`; a custom `--service-root` stays in place. On
macOS the import journal folders (`local-imports` and `cloud-imports`) stay under
the old Application Support folder; they belong to `evermatter move-state`. On
Windows the service must run as LocalSystem, and the move switches the
machine-wide folder, the service and the CLI together. A managed (`--seamless`)
Linux install moves the same way: the move also renames the unit name that the
supervisor checks and the stop drop-in, and rewrites the paths in its release
record. The move refuses while a failed install transition is waiting to resume,
and while the managed runtime holds an unfinished upgrade, stop or launcher
refresh; the refusal names the command that finishes it. An upgrade never moves
an install on its own, and after a move `upgrade.sh` and the unattended upgrade
use the new names. The state directory that `evermatter move-state` handles and the in-vault `.exomem`
directory are untouched by this move.

These names are boundary decisions and do not move:

- `%LOCALAPPDATA%\Exomem\managed-install.json`
- `~/Library/Logs/Exomem`
- `~/.cache/exomem`
- the temp-dir `exomem/logs` fallback
- the recall canary units `exomem-recall-canary.service` and `exomem-recall-canary.timer`

After a Windows move, update the configured service name in `cold-standby.ps1` to
`evermatter`.

The structured collection store checks this before it writes its live
database. Store custody stays unverified while the vault or the state directory
is inside a file-sync root. Custody recognizes a root from the evidence in the
`sync-providers` vocabulary registry: client metadata files, cloud document
paths, platform variables, Windows sync folder names and vault sync plugins.
The built-in sync plugin's enabled bit does not identify a connection or sync
root, so the shipped pack does not treat that bit as root evidence. The
single-host adapter still checks configured roots, root metadata, platform
paths, and separation between the vault and live state. An overlay that
explicitly declares core-plugin evidence retains its conservative refusal.

A vault that `evermatter init` put in the store without a configured coordinator
is different: a sync tool on its folder stops no save, because the store on that
computer is the only original. Its state directory must still not be synced.
No plugin toggle or declaration grants custody.
If your sync client is not in the shipped pack, add it with
`schema_memory(subject="sync-providers", operation="save")` or in
`_Schema/sync-providers.yaml`. You can also list sync roots as absolute paths
in `EVERMATTER_COLLECTION_STORE_SYNC_ROOTS`. A vault entry can only add evidence;
it cannot change or remove a shipped entry.

Ordinary service and stateful CLI startup is read-only at this boundary. It
never creates the state root, copies or removes a legacy file, resumes an
interrupted transition, or upgrades a manifest. Until an explicit offline
migration has completed, it refuses with
`STATE_MIGRATION_OFFLINE_REQUIRED`. A complete manifest plus even one
reintroduced legacy duplicate refuses the same way. `evermatter doctor` names the
local paths and conflict without exposing them in the public refusal.

Every desktop upgrade is one fail-closed transition:
**stop -> prove stopped/PID gone -> install target**, then
**offline migrate -> doctor -> start -> prove new PID/version**. The stop proof
checks both the SCM `Stopped` state and that the exact worker PID captured before
the stop no longer exists; checking the NSSM parent after stopping cannot detect
an orphan. Run the migration only from the target interpreter:

```powershell
pwsh -File scripts/upgrade.ps1 -Vault "C:\path\to\vault"
# Or, inside a manually proven stop window:
& $ServicePython -m evermatter maintain --vault "C:\path\to\vault" `
  --migrate-state --offline
```

The migration lock serializes two new migrators; it cannot exclude an older
Evermatter release that does not know the lock exists. That is why the proven stop
window is mandatory. `-SkipRestart` is unavailable for this transition. Any
failure leaves the service stopped, including migration, doctor, start,
new-worker, and live-version failures. Fix the failure and rerun the whole
transition; never start an old installed release against state already migrated
by the target. If doctor reports two authorities, repeat the explicit offline
command with `--adopt-state external` or `--adopt-state vault` only after
deciding which copy to keep.

Belt and braces for vaults that carried historical state or may run an older
Evermatter again: keep sync-agent ignore patterns for the state families, e.g. in
Syncthing's `.stignore`:

```text
.graph-sync*.json
.graph-commit-receipts
.graph-reset-*
.graph-rebuild-*
.graph-coordination
.authorization-projections
*.sqlite
*.sqlite-wal
*.sqlite-shm
*.sqlite-journal
.lexical.sqlite.rebuild-*
.deferred-index.json
.media-jobs.json
.idempotency.json
.idempotency.jsonl
.voice_profiles.json
.due-state.json
.review-state.json
.media-worker.lock
```

After migration these names no longer exist under the vault, so the patterns
are inert on current versions — they only protect against re-introduction.

The state root holds files that nothing rebuilds, such as review decisions and
the collection store. A copy of the vault alone does not carry them. The
[personal vault backup](personal-vault-backup.md) snapshots the vault and
exactly those files to a restic repository that you name.

## Deploying on a second machine

One machine owns each vault and runs its service. Other machines reach the vault
through that machine's connector. Evermatter does not coordinate writers across
machines: a service whose environment configures that refuses to start with
`WRITER_LEASE_MULTI_HOST_UNSUPPORTED`. Choose the operating model that fits the
downtime you accept:

| Model | Normal operation | What it gives you | Trade-off |
|---|---|---|---|
| Single host | One service and one public URL | Lowest operational overhead | The service is unavailable while that host is off or asleep. |
| [Manual cold standby](runbooks/cold-standby.md) | Desktop normally active; laptop is demand-start and promoted by an explicit guarded command | One stable connector URL and a recoverable copy without an always-on lease/edge control plane | Planned handoff has bounded downtime; ambiguous/partitioned evidence refuses; forced recovery can lose or fork unreplicated state. |

Choose single host when downtime is acceptable, and manual cold standby when you
want a recoverable copy that you promote deliberately.

### Independent second host with its own URL

If the second machine is an independent deployment rather than manual cold standby,
give it its own public hostname, OAuth app, `.env`, and connector.
A GitHub OAuth App accepts one callback URL, so create a separate app whose callback
is `https://<second-host>/auth/callback`; put that app's client ID and secret in the
second host's `.env`. Set its own `EVERMATTER_BASE_URL` and `EVERMATTER_VAULT_PATH`, and add
a second connector pointing at that host's `/mcp` URL.

Hybrid `find` also needs the embeddings stack on each host independently. Run
`uv sync --extra embeddings` there and verify the GPU path with
`uv run python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_arch_list())"`.
For an RTX 50-series GPU, expect `True`, `sm_120`, and the startup log line saying
the embedding model is ready on CUDA; otherwise `find` falls back to keyword/BM25.

### Single-host writer lease

A new vault on Linux needs none of this section. `evermatter init` and `evermatter setup` give it a
coordinator of its own. Each Evermatter process that opens the vault serves the database
`writer-leases.sqlite` in the vault's state directory on a random loopback port, and the processes pass
the lease to each other when a request needs it. A product backup carries that database with the store. A copy of
the vault folder does not. Set the variables below only for a service that you want to run under a coordinator
you manage. If the vault already has its own database, start your coordinator over that file and keep its vault
identifier: `evermatter lease status` prints both. Evermatter refuses with `VAULT_STORE_OTHER_COORDINATOR` if it
cannot verify both. Then set the variables for every process that opens the vault, each chat app's server too, and give
each process an `EVERMATTER_WRITER_LEASE_REPLICA_ID` of its own: two processes with one identifier would both count
as the holder. One of them saves at a time, and the others refuse saves until it ends. A process without the
variables asks for the lease in a way that a service under your coordinator does not answer.

With the vault's own coordinator, a save that meets another open chat waits for that chat's requests, usually for
about one second. After a chat or a command was killed, the next save waits until its lease lapses. A save waits at
most 15 seconds, and as long again when it first takes in a file that you edited by hand. It then says that another
process has the vault, and it can be sent again.

You can rename or move the vault's folder on the same computer. A copy of it is refused, and the refusal names the
command that makes it a vault of its own. When the folder that you used last is gone and you open an older copy,
Evermatter refuses it too, because its old files would replace newer pages. Bring the last folder back, and open that.
Do not put an older copy in the place of the last folder: Evermatter would take its pages as your own edits.

One managed service can use the included coordinator locally for collection
store admission. Set the explicit single-host topology in that service's
environment:

```dotenv
EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host
EVERMATTER_WRITER_LEASE_URL=http://127.0.0.1:8770
EVERMATTER_WRITER_LEASE_VAULT_ID=main
EVERMATTER_WRITER_LEASE_REPLICA_ID=local
EVERMATTER_WRITER_LEASE_TOKEN=<coordinator-writer-secret>
```

Under this topology the service keeps the writer lease while it is idle. Another
service that shares the coordinator, such as one on a second state root, takes the
lease when this one stops, so an idle release would only make the next request pay
a takeover. Set `EVERMATTER_WRITER_LEASE_IDLE_SECONDS` to a value of at least the TTL
to release an idle lease anyway. Owner offline steps still need the service
stopped first.

Run the coordinator under the service manager on the same host, bound to
`127.0.0.1`, with its database outside the vault. Give the coordinator the same
writer credential through `EVERMATTER_LEASE_COORDINATOR_TOKEN`. Keep its distinct
operator credential in `EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN` in the protected
coordinator environment and offline operator storage. Ordinary service requests
receive only the writer credential. A managed service that moves file collections
into the store at an upgrade reads the operator credential from `operator.env`
beside `service.env`, for its migrator and the check before it, as `docs/managed-service-upgrades.md`
describes. Keep the existing vault identifier,
replica identifier, signing key, and FastMCP home stable.

The source template is `scripts/exomem-lease-coordinator.service`. Render
`__VENV_PYTHON__` with the installed interpreter, `__COORDINATOR_ENV_FILE__` with
the protected coordinator environment file, and `__PORT__` with the loopback
port. Render `__COORDINATOR_STATE_DIRECTORY__` and `__COORDINATOR_DATABASE__` with
the persistent external directory and database path. Keep these private inputs
outside the repository. The environment file must allow only its owner to read
it; the unit's `UMask=0077` protects files the coordinator creates. Run systemd's
native unit verification on the rendered file before installing it as
`exomem-lease-coordinator.service` in the user manager. The template restarts a
failed coordinator and binds only to loopback. It does not install or enable
itself.

Single-host accepts only a credential-free literal loopback HTTP origin,
including IPv6 loopback. Paths, queries, fragments, and hostname aliases refuse.
Its coordinator requests bypass proxies and refuse redirects to another origin.
This restriction prevents a shared remote coordinator from silently using local
session identities. A false refusal delays setup for the deployment owner.

The service keeps its existing durable sessions and FastMCP OAuth storage when
`EVERMATTER_OAUTH_STORAGE_URL` is absent. Supplying that URL still selects shared
storage and requires its existing credentials and namespace. A coordinator URL
without the single-host topology, or the topology `multi-host`, stops the service
at start with `WRITER_LEASE_MULTI_HOST_UNSUPPORTED`. Before changing those settings,
follow [Move to one owning machine](#move-to-one-owning-machine).

`evermatter doctor --profile ha --probe` checks the local coordinator and lease
configuration. It checks
authenticated lease status and requires HTTP 401 for a credential-free status
request. Other results fail the diagnostic, including unavailable transport.
This detects missing bearer enforcement; a false refusal delays setup for the
deployment owner.

The store still requires its capability fence, head checks, mutation lock, verified custody,
and supported reader admission. This setup does not enable store creation or
migrate an existing collection.

The collection store requires this coordination. On an install without a
coordinator, configured or the vault's own, the migration preflight
reports the vault `blocked`. Every store step refuses with
`COLLECTION_STORE_COORDINATION_REQUIRED` and points to this section: migration,
enrolment, a summary collection create, serving a store and adopt-local.
File-mode Records and Planning collections are unaffected.

Writes fail closed with `WRITER_COORDINATOR_UNAVAILABLE` if the service cannot
confirm writer authority, but reads continue. After a crash, the restarted service
takes the lease over once its TTL expires. Check the vault's coordination with:

```powershell
uv run python -m evermatter coordination_status --json
```

That command probes the configured vault's local process-safe OS boundary, not
just the calling process's memory. A held boundary includes only bounded holder
diagnostics and `verified: true` when the runtime-state sidecar is bound to the
current lock generation. `verified: false` means an external holder is real but
its identity could not be safely attributed. Vault paths, content, credentials,
and tenant identifiers are never included. This local boundary coordinates
service and worker processes on one host.

REST callers should attach one stable `Idempotency-Key` to every mutation attempt;
CLI callers can set `EVERMATTER_IDEMPOTENCY_KEY`. Exact same-key/same-payload retries
return the stored canonical terminal, including its original request and receipt
identity; reusing a key with different input is rejected. Explicit completed and
recognized committed-failure receipts are retained locally for 24 hours. The
default successful product response is compact and decisive (`ok`,
`status="committed"`, `mutated`, path(s), request/receipt identity, and warning
count); `response_detail="full"` or `"legacy"` changes only presentation and is
excluded from mutation identity.

MCP does not expose the REST idempotency header through its tool schema. Evermatter
therefore derives a privacy-safe local replay identity from the verified
principal, hashed bearer, or MCP session plus the exact command and arguments.
Its completed-result window is 600 seconds (10 minutes). Each MCP call also gets
a UUIDv4 `request_id` generated locally unless a valid `x-exomem-request-id`
arrives; that ID is correlation, not a substitute for the replay key. Never
change the payload or create a fresh explicit identity to recover a pending or
committed-uncertain acknowledgement: retry only with the same identity as
directed, or reconcile.

A REST write without an `Idempotency-Key` carries no replay identity: two
identical requests are two writes, and a busy boundary refuses it with a retryable
`MUTATION_BUSY` after one bounded acquire wait, without waiting out contention. Send one `Idempotency-Key` per intended write to have
the server wait out ordinary contention and to let a resend attach to the first
attempt. The bundled Studio does this for every action.

Expected MCP operation refusals such as `MUTATION_WARMING` and `MUTATION_BUSY` are normal tool content:
inspect top-level `success: false` and the structured `error` object, then follow
its retry fields. They are not transport failures. A `receipt_id` is diagnostic,
not a caller-supplied cross-session replay key; effective retry identity remains
the explicit idempotency identity where supported or the same bounded
principal/bearer/session scope plus unchanged command payload.

Idempotency records and credentials stay in per-machine runtime state outside the
synced vault. Both the 24-hour explicit window and the 600-second inferred window
bound completed and recognized committed-failure receipts per replica. Pending or
committed-uncertain markers fail closed until local reconciliation rather than
silently expiring into another write. The lease prevents concurrent writers, but
neither cache supplies cross-replica exactly-once durability if a retry reaches
another replica after the original disappears.

On Windows this runtime state is also principal-private. A LocalSystem service and
a normal-user CLI cannot share one exact DACL or DPAPI receipt envelope. Keep direct
user maintenance quiescent with the service stopped; separate state directories are
an ownership boundary, not permission to create two concurrent mutation locks for
one vault.

### Move to one owning machine

An old writer can acknowledge a collection transaction before publishing its
replica. Even a clean service exit can leave the hand-back pending. File sync
alone cannot prove that the owning machine has every acknowledged write.

Use the previous release for the checks below. Keep writes closed during the
switch. An older service could still write under the shared coordinator and
fork the vault.

1. Pause incoming writes and disable automatic restarts on every machine.
2. Stop every writer, including the service on the intended owner.
3. Back up the coordinator database, service settings, OAuth configuration, tunnel settings and routing configuration for rollback.
4. If you use file sync, wait for the vault files to converge without conflicts.

**Collect evidence on every writer.** An empty coordinator can also mean
that someone reset its database. One missing writer can hide an acknowledged
transaction. The following checks apply even when the owner has only files.

1. List every writer and state root from the deployment history, including retired writers with unconfirmed hand-back.
2. Inspect each state root and vault for local stores, replicas, markers, pending creates, migrations, exports and retired stores.
3. Inspect the synced replica location independently, including any conflict copies.
4. Record each governance catalogue's enrolment and schema version and retain the last migration or recovery report.
5. Check the original coordinator's release and route definitions before interpreting missing routes.

Keep writes closed if a writer, root, replica or expected record is
unaccounted for. Resolve any pending transition under the previous release.
Preserve all local histories even when the coordinator lists no stores.

**Check the governance fence in both vault modes.** Use the operator
credential to read the original coordinator's
`GET /v1/vaults/{vault_id}/schema-fence`. Retain `governance_enrolled`,
`schema_version` and `generation`. Check the fence against the catalogues
and the last successful transition. A lower generation can indicate a reset.
A missing fence permits the switch only if the release and the independent
records establish that no fence applies. A missing route alone proves nothing.
Resolve any discrepancy before continuing. Otherwise an older writer could
acquire a lease against an incompatible catalogue.

**Identify the store.** Some early releases predate collection stores.
For those releases, continue at **Choose where OAuth state lives** only
when every source above confirms that there is no store history.

For all other deployments, read the original coordinator's authenticated
`GET /v1/vaults/{vault_id}/collection-store-fence` response. A missing
route or failed request leaves the store history unknown. Keep writes
closed until the previous deployment can establish the history.

No enrolment and generation zero permit the file-only path only when
every independent source also confirms no store history. Otherwise recover
the coordinator and reconcile the histories under the previous release.
An active store needs the history checks below. An unenrolled fence with a
positive generation can mean a completed reverse export. The lease response
alone cannot confirm retirement.

**Check a reverse export.**

1. Read the previous coordinator's authenticated `GET /v1/vaults/{vault_id}/collection-store-fence/retired` response.
2. Match its store ID and generation with the exported marker and the export's recorded fence.
3. Verify that `mode.json.exported-<time>` and the replica `collections.sqlite.exported-<time>` share the export timestamp.
4. Match the replica's `pending_collection_create` export intent to the same marker, timestamp and collection paths.
5. Verify the retired head in the replica's history using the sequence and hash checks below.
6. Check the exporter's retired local database for that same intent with `verified` set to true.
7. Check every exported collection against the verified files and account for any later file edits.
8. Confirm that no active marker or local store remains on any writer.

The exporter copies the replica before it verifies the files. Only its
local store records the verification. If that database is unavailable,
use the matching successful export report with its verified `collections`
results. Match the store ID, retirement generation and export timestamp.
A resumed report without those results cannot establish file verification.

Use the previous release's [reverse export procedure](#export-the-vault-to-files-before-a-downgrade)
to finish an incomplete export, including local retirement on other machines.
Only a verified completed export can continue with the files alone. Keep the
original coordinator's retired fence and the export evidence through the move.

**Collect the active store history.**

1. For each writer, run `evermatter collections backup --vault <vault> --to <snapshot>` with its state root.
2. Keep each snapshot separately outside the vault, together with the original state roots.
3. Preserve a separate copy of the synced replica at `_Collections/collections.sqlite` under the managed root.
4. Read the previous coordinator's authenticated `GET /v1/vaults/{vault_id}/lease` response.
5. Keep its `collection_store_head` with the snapshots.

**Check the committed history.** An unavailable coordinator or a missing
expected store, replica or head leaves the history unverified. Keep writes
closed until the previous deployment can account for each missing source.

1. Open the snapshots and the replica copy read-only in SQLite.
2. Compare their `store_id`, `commit_seq` and `store_head_hash` in `store_meta` with the coordinator's `store_id`, `commit_seq` and `head_hash`.
3. Require the same store identity for every source.
4. For each nonempty source, look up its last `commit_seq` in the owner's `txns` table.
5. Check that the row's `store_head_hash` matches that source's hash, including the coordinator's recorded hash.
6. For a source at sequence zero, verify that it has no head hash.

A higher sequence alone proves nothing. Even identical local snapshots can
lack a commit that the replica or the coordinator records. If publication
failed, choose the machine and state root that contain every head. Repeat
the checks there. If any identity or hash differs, or no store contains
every head, keep writes closed. Recover the missing history under the
previous deployment. A fresh coordinator and `adopt-local` cannot recover
a missing transaction.

For a store-mode vault, check the standing claim with `evermatter store-mode status`.
Route reads and writes only to the state root holding that claim. A file-mode
process can start while a replica is missing or unreadable. That start does
not prove the files are current.

An interrupted preservation can stay uncertain after an upgrade, restore
or restart. A synced intent alone cannot show whether publication began.
Automatic recovery needs the separate runtime marker from the same
attempt. Linux uses an independent per-user memory filesystem or the
Cloud pod's temporary volume. Other hosts can save normally. Check an
uncertain attempt before submitting a replacement.

**Choose where OAuth state lives.** The HA Worker can serve both the
connector and the shared state API. The direct service has no `/v1/state`
route. Once the stable hostname moves to the service, an
`EVERMATTER_OAUTH_STORAGE_URL` on that hostname stops working.

The coordinator can also serve `/v1/state`. A separate hostname can still
reach that process. Check which process and database serve each endpoint.
The bundled SQLite coordinator keeps shared sessions and leases in the
same database. Protect every backup and copy accordingly.

To keep existing sessions, preserve the service behind the state endpoint
or move the same state to a service that survives the switch. Keep one
active copy of that namespace. Set `EVERMATTER_OAUTH_STORAGE_URL` to the
surviving endpoint and verify access before retiring any dependency.
Set `EVERMATTER_OAUTH_STORAGE_TOKEN` to that endpoint's bearer. A separate
endpoint can have a different bearer from the loopback coordinator.
Keep `EVERMATTER_WRITER_LEASE_TOKEN` and `EVERMATTER_LEASE_COORDINATOR_TOKEN`
equal. If both services share one endpoint, use that bearer for both.
If the endpoint depends on the old coordinator, keep it running until its
replacement serves that namespace. Keep the old lease route closed to writers.

To use local storage instead, preserve the shared store for rollback and
remove `EVERMATTER_OAUTH_STORAGE_*` from the owner's service environment.
Local storage does not import the shared sessions. Each client must
authorise again through its existing connector after the switch.

**Switch the service and connector.**

1. On the verified owner, configure the [single-host writer lease](#single-host-writer-lease) with the existing state root.
2. Preserve the stable base URL, OAuth identity, signing key and FastMCP home.
3. If no service depends on the previous coordinator, stop it after collecting its evidence.
4. Follow the coordinator history checks below to select the loopback database.
5. Start the loopback coordinator and verify every fence before starting the service.
6. If you kept shared sessions, verify the owner's access to the same OAuth namespace again.
7. Start the owner's service.
8. If the vault has a collection store, read a known stored collection through the owner's direct endpoint.
9. If startup or that read reports `COLLECTION_STORE_ADOPTION_REQUIRED`, stop the service and follow the matching procedure below.
10. Verify that the owner serves the latest acknowledged changes.
11. If a legacy HA Worker owns the stable hostname, detach its route before pointing DNS at the owner's tunnel.
12. Verify OAuth discovery and reconnect through the existing connector on the stable hostname.
13. Verify an authenticated read and a governed write through that connector.
14. Reopen traffic only to the owner, leaving the other writers disabled.

**Verified file-only history.** A legacy deployment can use a Worker
and Durable Object with no compatible SQLite database. Only when the
independent checks above establish no governance fence and no collection
store history may the owner start a fresh loopback database. Preserve
the old deployment and its state for rollback. Keep the chosen OAuth
namespace available through the switch.

**Any fence or store history.** In both vault modes, keep the original
coordinator's database, including the governance schema fence, active or
retired store fence and head. For a stopped local SQLite coordinator,
reuse its path for `__COORDINATOR_DATABASE__`. Otherwise take a consistent
SQLite backup with lease writes paused and configure the copy on the owner.
If the original still serves OAuth, keep its namespace authoritative.
Do not route OAuth traffic to the copy.
Repeat the schema fence, store fence, retirement and lease reads on the
loopback coordinator as applicable. Compare the enrolments, versions,
generations, store identity and head with the original responses.
If the previous coordinator cannot supply a compatible database or a
check differs, keep traffic paused. Restore the original coordinator and
resolve the missing state on the previous release. Never substitute a
fresh database for missing history.

**Store-mode vaults.** Store mode refuses `collections adopt-local`.
If the service requires adoption, restore the original deployment and
resolve the claim and store history there. A vault with its own lease database
has no such deployment. For it, `maintenance.adopt_local` in a chat goes on with
the records of this computer. If the vault was moved to another computer, do it
there and never on the first one.

**Offline adoption for file-mode vaults with a collection store.**
Only use adoption for a verified local copy after preserving every fence.
Adoption cannot restore coordinator history.
With the service stopped, use the operator credential and preview
`evermatter collections adopt-local --vault <vault> --why "<reason>" --dry-run`.
Check that the local head matches the verified snapshot. Apply that preview
with `--preview-id <id>` in place of `--dry-run`. Preview again. If the next
step is `reconcile`, inspect and apply that preview to hold the preserved
foreign changes for review. Resolve skipped changes before reopening writes.
If the command refuses, keep the snapshots and resolve the refusal before
continuing. After adoption, restart the service and repeat the collection
read before you resume the switch.

If a connector check fails, keep traffic paused and preserve the owner's
latest state, including any test write. Restore the saved route only after
the previous deployment contains that history and its readiness checks pass.
[Staged personal cutover](runbooks/cold-standby.md#staged-personal-cutover-from-automatic-ha)
describes the tunnel checks and rollback for a legacy HA Worker.

### When files change before a migration finishes

`evermatter collections migrate --apply` publishes its store before it installs the
marker. Until the marker is installed, the files stay canonical. If an apply
stops in that window and a writer outside the writer lease, such as a sync
client or an editor, then changes an imported file, the next apply does not
admit the published store, because admitting it would lose that change:

- On a vault that no store served before, the apply imports the change into a
  new store and moves the coordinator's fence to it at the next generation. Its
  report names the replaced store under `superseded`, and the new store keeps
  that store's replica as `.foreign-*` evidence.
- On a vault whose store already served collections, the apply first restores
  that store, with its rows and its head, and then migrates again with the
  change. Its report describes the restore under `restored`. When the migrated
  store's replica or head already left this host, the restored store continues
  as a new tenure, as adopt-local continues one.

To finish the migration:

1. Keep the Evermatter service stopped on every host that serves the vault.
2. Run `EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN=<operator token> evermatter collections migrate --vault <vault> --apply`.
3. If the apply reports `status: restored`, wait until the writer lease expires, then run step 2 again.
4. If the apply reports `COLLECTION_STORE_SYNC_PENDING`, wait for the vault replica, start and stop the service once, then repeat step 2.
5. If the apply reports `COLLECTION_STORE_DIVERGED`, run `evermatter collections adopt-local --vault <vault> --why "<reason>" --dry-run`, apply that preview with `--preview-id`, then run step 2 again.
6. If the apply reports `COLLECTION_STORE_MIGRATION_STALE`, put back the files of each collection that it names, then run step 2 again.
7. Start the Evermatter services.

The apply reports `marker_admitted` when the migration is finished.

The apply never adopts a replica itself. The service adopts the vault replica when it starts, so step 4 starts it once on this host.

`status: restored` means that the restore finished but could not hand back its
lease. `COLLECTION_STORE_SYNC_PENDING` means that the coordinator's head or the
vault replica is neither the restored store nor the migrated store, usually
because a newer vault replica has not reached this host yet.
`COLLECTION_STORE_DIVERGED` means that the restored store records a divergence
that adopt-local must resolve first.

`COLLECTION_STORE_MIGRATION_STALE` means that the apply cannot prove that the
migrated store is the restored store plus only the migration's own imports, so
it restored nothing. The stores, the marker, the fence and the files stay as they
were. When the apply found the changed files, the refusal names the manifest of
each collection that holds them. Put back those files with the bytes that the
migration imported, for example from a backup or the vault's sync history.

An apply that stops during a restore, after the migrated store reached the vault
replica or the coordinator, leaves the restored store refused with
`COLLECTION_STORE_SYNC_PENDING` until the next apply finishes the restore. An
apply that finished its restore and then stopped, for example on a failed
round-trip proof, leaves the restored store serving. The services may run
meanwhile, and the next apply migrates that store with the writes it served.

### Summary collections

A summary collection is a NEW Records collection whose rows live in the
SQLite collection store outside the vault. It holds large preserved exports,
such as a health export, and answers daily count, sum and average queries
from rollups. Existing Records and Planning collections stay in their files;
a summary collection never migrates them. The store requires writer-lease
coordination (see "Single-host writer lease").

A summary collection whose derived rows are missing or were built under an
earlier layout rebuilds them from its import log at the service's next start.
The rebuild gives way to requests between batches.

The owner creates a vault's first summary collection offline, which enrols the
vault's store with the coordinator: stop the service, then run
`evermatter collections create --manifest-path <path> --manifest-file <file> --why "<reason>"`
with the service's lease environment and `EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN`
set. Later summary collections are created through `manage_memory` with `records.create` on the
running service.

To turn summary collections off for one vault, stop the service and run
`evermatter collections rollback --vault <vault>` with the same environment. The
rollback is one-way: it
keeps every row, history entry and preserved source, pauses import jobs and
refuses summary reads with `COLLECTION_STORE_DISABLED`. A later release does
not turn the vault's summary collections back on.

### Store mode for vault pages

On Linux a new vault starts in store mode without lease settings: `evermatter init`, `evermatter setup` and the
terminal UI give it a lease coordinator of its own. With lease settings, on Linux and macOS, they need the operator
credential and a loopback lease coordinator that answers. They say why a new vault starts in file mode.
A managed upgrade moves a file-mode vault to store mode after a
complete backup. That needs the operator credential in `operator.env` and a configured backup: without a
configured backup, the vault stays in files. It also stays in files when another check refuses, or when you pass
`--decline-store-migration` to `scripts/upgrade.sh`. To keep a vault in files for good, set
`EVERMATTER_KEEP_VAULT_IN_FILES=1` in `service.env`, and for `init` in its own environment. `init` also leaves a new
vault in files when its lease settings already serve another vault: give each vault its own
`EVERMATTER_WRITER_LEASE_VAULT_ID`. On Windows every vault stays in file mode. An owner can
also move a vault with `evermatter store-mode migrate`, or return with `evermatter store-mode rollback`.
Store mode uses SQLite as the source for vault pages and indexes. The service
projects the stored pages back to Markdown. Migration has been tested on
Linux. Windows migration awaits NTFS acceptance.

Use a loopback lease coordinator with
`EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host`. Upgrade every host that can open the
vault to a build that checks the vault's store-mode marker before migration.
Keep the service's vault, state root, and lease environment in your shell, and
`EVERMATTER_SOURCE_ERASURE_POLICY` if the service sets it.
Start the service once to build the indexes, then stop it and set
`EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN`.

1. Run `evermatter store-mode migrate --dry-run` to check the store, lease, and indexes.
2. Take a backup, because this command takes none: `evermatter backup run`
   (`docs/personal-vault-backup.md`), or a copy of the vault and its state root.
3. Run `evermatter store-mode migrate --apply --why 'Enable store mode'` to move the vault.
   When the vault has no collection store, this creates one and moves each collection it can before moving the pages.
   If a collection store already exists, `evermatter collections migrate --apply` moves the remaining eligible
   file collections before you move the pages.
4. Run `evermatter store-mode status` and check for `mode=store`.
5. Start the service on the same state root so it serves the stored pages.

CLI subcommands that read or write vault pages directly, such as
`collections adopt-local`, refuse with `VAULT_STORE_CLI_REFUSED`
in store mode. Use the service operation named in the refusal when available.

To return to files, stop the service. From a directory outside the vault, run
`evermatter store-mode rollback --apply --export-to ./store-mode-export --why 'Return to file mode'`.
Use a new or empty export directory. Add `--export-held` to keep unimported
edits in the export before the store's pages replace the Markdown projections.
A file that you save while the rollback runs is not lost. `export.json` names each such page: under
`changed_during_rollback` when your file is in the export's `changed` folder, and under `not_installed` when
your file stayed in the vault and the store's version is in the export's `not-installed` folder.
`pages_custody` names a file that a program was still writing, which stays under a dot name in its folder.

If the rollback was killed, `pages_custody` names a dot name for each page that it had to replace. Most of those
files do not exist. Where one does, it is the page's file as it was when the rollback moved it aside, and a save
that you made after the export can be in that file only. Before you run the rollback again:

1. If no file has the page's name, rename the file with the dot name back to the page's name.
2. If a file has the page's name, leave it there: it is newer, or it is the store's version. Compare the two files
   before you remove the one with the dot name.

Then run the rollback with a new export directory and `--export-held`, and keep the first export.

When the killed rollback had already left store mode, the same command finishes the steps that remained. Run it
before you start the service: until then the text of the dropped pages can still be in the store file, and a
release up to 0.164.1 refuses the vault. When nothing remains, the command refuses with
`VAULT_STORE_NOT_ACTIVE`: start the service.

When the result has a `clean_up` line, the vault is in file mode, but the text of the dropped pages can still be in
the store file. Do what the line says. A full disk is the usual cause: make room, then run the same command again.
The compaction needs free space of about the size of the store, and about twice that when the folder for temporary
files is on the same disk. The store records that this is still to do, so the command also finishes it after you have
used the vault. A store that an earlier release rolled back with a failed compaction has no such record, so for it the
command says that there is nothing to do.

Run the command before you run `evermatter collections export` or serve the vault from another host. The store file
can then get another name, and no command cleans it up there.

Do not delete the store file after a rollback: only the pages went back to files, and the store keeps the Records and
Planning collections that live in it.

Take a new backup after the rollback. Do not restore the state root from an older one: it holds the pages as they were
in store mode, and the next rollback would put them over your newer files. If the command says that the store file is
damaged, the pages in your files need no restore. Stop every program that uses the store and keep a copy of its files,
because they can hold the only current Records and Planning rows. Restore the state root only from a backup that you
made after the vault went back to files.

A page that you renamed while the service was stopped comes back under its old name with `--export-held`, and your
file stays under the new one. `held_deletes` in `export.json` names the old one. To keep one name, remove the file
that you do not want, or avoid the second file before you roll back: give the file its old name, or start the
service until it has taken the rename in, then stop it.

Check for `mode=file` before starting the service again.

To go back to release 0.267.0 or 0.268.0 with a vault that has its own lease coordinator, keep the vault in the store. That
release knows no such coordinator and refuses the vault with `COLLECTION_STORE_COORDINATION_REQUIRED` until you run
one for it:

1. Before the downgrade, run `evermatter lease status` with `EVERMATTER_VAULT_PATH` set. Note the database and the
   vault identifier.
2. Close every chat and command that uses the vault, then install the older release.
3. Run its coordinator, `python -m evermatter.lease_coordinator`, with `EVERMATTER_LEASE_COORDINATOR_DB` set to that
   database, and set the variables of "Single-host writer lease" above, with that vault identifier, for every process
   that opens the vault. Give each process a replica identifier of its own.

Pages, Records and Planning then work there through a running server, and a later release accepts the same settings.
That release saves from one server at a time, and its one-off commands do not save to a vault in the store. A rollback to files is no
way back to 0.267.0 or 0.268.0 for such a vault: its Records and Planning collections stay in the store.

Migration refuses with `VAULT_STORE_SOURCE_ERASURE_IN_USE` while
`EVERMATTER_SOURCE_ERASURE_POLICY` in its environment enables source erasure, or an
admitted erasure is unfinished, because store mode cannot erase a captured Source yet.

A rollback also stops later managed upgrades on the same state root from moving the vault. Your own
`store-mode migrate --apply` ends that. `docs/managed-service-upgrades.md` describes the managed move,
what it needs and how to decline it.

#### Restore the backup from before the move

A rollback keeps the changes made since the move, so prefer it. Restore the backup
only to discard those changes or when the store is lost while the vault is in store mode.
After a finished rollback the pages are in your files, and this backup would replace them
with older ones. The coordinator remembers
the moved store. The restored vault therefore needs a new state root and a new coordinator
database: with the old coordinator database every save refuses with `WRITER_LEASE_REQUIRED`,
and with the old state root the service still serves the store's newer pages and
refuses saves with `COLLECTION_STORE_DIVERGED`.

**Check first whether the backup's collections can be served again.** A new coordinator
database accepts a collection store of the first generation only. Restore the store's marker
from the snapshot and read it. If your vault keeps its notes in another folder than
`Knowledge Base`, use that name:
`evermatter backup restore --snapshot <id> --target <new-directory> --path "Knowledge Base/_Collections/mode.json"`.

- If the snapshot has no such file, the collections were in files. Leave out step 7.
- If `generation` under `collection_store_fence` is 1, follow every step.
- If it is 2 or more, no command can serve these collections with a new coordinator
  database. A store gets such a generation from a `collections export` followed by a new
  import, or from a first import whose files changed before it finished. The dry run in
  step 7 still works, but the apply refuses with `COLLECTION_STORE_MARKER_CONFLICT`, and
  saves to every collection of the restored vault refuse.

For generation 2 or more, use the rollback while the moved store still exists: it keeps the
collections. If that store is lost, the restored vault still holds the backup's notes, and
`collections.sqlite` beside the marker holds the collections' rows. Keep that file and the
snapshot for a release that can adopt them. Do not edit `mode.json`.

1. Stop the service and its lease coordinator. Keep the old vault, state root and coordinator
   database until the last step passes.
2. Find the snapshot id. The managed move reports it in the upgrade result, under
   `handoff.vault_store.migration.backup.backup.snapshot_id`. `restic snapshots` on the
   repository lists every snapshot with its time.
3. Restore the vault to a new directory:
   `evermatter backup restore --snapshot <id> --target <new-vault>`.
   With `include_originals` set to `false`, the backup holds no copy of the originals,
   so copy those from the old vault.
4. Create an empty state root and point `EVERMATTER_STATE_ROOT` at it. Point
   `EVERMATTER_VAULT_PATH` at the restored vault. The service rebuilds its indexes there.
   Do not copy the backup's machine-local state into it: that state belongs to the old
   vault path, and the service refuses it at another one.
5. Start the coordinator with a new, empty database path. Other vaults that use the old
   database need their own coordinator with it.
6. Prepare the new state root:
   `evermatter maintain --migrate-state --offline --vault <new-vault>`.
7. If the vault's collections were already in the store before the move, adopt the copy that
   the backup holds, with the operator credential set. Run
   `evermatter collections adopt-local --vault <new-vault> --why "<reason>" --dry-run`, then
   the same command with `--preview-id <id>` instead of `--dry-run`. Without this step those
   collections refuse with `COLLECTION_STORE_UNAVAILABLE`.
8. Start the service, save a test note, and check for `mode=file` in
   `evermatter store-mode status`.
9. Configure a backup for the restored vault. The backup settings belong to a vault path,
   so the restored vault has none until you add it.
10. To keep the restored vault in files, add `EVERMATTER_KEEP_VAULT_IN_FILES=1` to the service
    environment. The new state root holds no record of a rollback, so an upgrade can move the vault again.

If a former holder refuses with `VAULT_STORE_CLAIM_DISPLACED`, follow its
offline rollback instructions on that state root. If it reports
`VAULT_STORE_CLAIM_UNKNOWN`, use a build that can read the decision first.

### A release that changes the collection store's schema

A release can change the schema of the live collection store. 0.119.0 changed
it from 10 to 11, but 0.119.0 cannot migrate a store that an earlier release
wrote. From 0.120.0, the first service that holds the writer lease migrates the
store before it serves the store's collections. The migration keeps every row
and the store head, so the coordinator's recorded head still matches it.

Until a writer has migrated the store, the new release does not serve its
collections:

- In a handoff, the earlier release's worker keeps the lease and serves until it
  stops. The new worker refuses store reads and writes with
  `WRITER_LEASE_REQUIRED`, and it migrates the store once it acquires the lease.
- An offline owner command that only reads the store, such as
  `evermatter collections backup`, refuses with `COLLECTION_STORE_SCHEMA_PENDING`.
  Start the service once to migrate the store. `evermatter collections create` holds
  the writer lease itself, so it migrates the store before it creates.

File collections are not affected, and neither are knowledge writes in file mode.

In store mode the store also holds the vault's pages. The service still starts
when its writer has not migrated the store yet, and it serves page reads from
that store. This needs a store at schema 16 or later. Page writes go through the
writer, so they refuse until the writer holds the lease and has migrated the
store.

If the migration fails, it rolls back and leaves the store at its earlier
schema. The service status then reports the store as `schema_pending`, with the
error in its reason. The service refuses the store's collections with
`COLLECTION_STORE_SCHEMA_PENDING`. A shutdown or an idle release hands the writer
lease back at once, not at its expiry. The service tries the migration again on
the next use, at least 10 seconds later. A rollback to the earlier release is
safe in that state.

Releases 0.114.0 through 0.118.x read the store only up to schema 10, so they
cannot open a migrated store. 0.119.0 and later read schema 11, so they stay
valid rollback targets.

The managed supervisor refuses an upgrade target that cannot read the live
store when the vault's marker routes collections to the store, or the store
records a pending intent. It compares the
newest store schema that the target reads with the schema of the live store, and
it refuses before the serving worker stops. The serving worker keeps serving.

The supervisor runs this check, so the supervisor's release decides it, not the
worker's. A supervisor started on 0.120.0 or earlier does not have the check.
After a seamless upgrade replaces its worker, it still accepts 0.114.0 through
0.118.x as a target until the service unit restarts.

The check refuses nothing in these cases:

- Without a live store, as in a copy of the vault on a fresh state root, the
  supervisor has no schema to compare.
- After an export to files, no collection routes to the store. The exporting
  host sets its store aside, and every other host keeps its store until
  `evermatter collections export --retire-local`. An earlier release is then the way
  back.
- If the supervisor cannot read the store's schema, the target meets the store
  as any release would. A refusal would also block the release that repairs it.

Started by hand on a migrated store, a release from 0.114.0 through 0.118.x
cannot open the store. On a vault with a collection store fence, its writer gets
no lease, so every write on that host refuses with `WRITER_LEASE_REQUIRED`. Roll
forward to recover.

From schema 12 on, the service also records a state compatibility ID for each
store schema, such as `collections-store-schema-12`, in the vault's state
manifest before it migrates the store. A failed migration removes the ID again.
A release that does not support the ID then refuses at its own startup. Schema
11 has no ID, because every release since 0.114.0 treats an unknown ID the same
way, so an ID would also refuse 0.119.0 and later.

Schema 19 makes a Records row retractable. It renames the table that holds every
row to `item_rows`, adds a `retracted_txn` column, and puts a view named `items`
over the current rows. The migration keeps every row and every history entry. A
release before the one that introduced schema 19 cannot open the migrated store: it
refuses a store schema newer than it supports, as it does for any newer schema. Back
up the store with the release that you run now before you upgrade.

Schema 22 records when a Records value took effect. It adds two append-only
tables for stated effective times and past or corrected points, a nullable
`timeline_version` column on `txns`, and two derived tables for the span index.
It rewrites no existing row, so earlier history reads as taking effect when it
was written. The derived tables start empty. A replica copies them empty, so
each of its indexes builds again on first use, and a backup copies them with
the rows they index. Every earlier
release refuses a schema-22 store. Back up the store with the release that you
run now before you upgrade. To go back, restore that backup, which loses later
writes, or roll forward.

Schema 23 records, on each page that waits for its search and identity rows,
the id that the page claims. A read by a page's id then finds a page saved a
moment ago, however many pages wait. It adds a nullable `claim` column and an
index to the derivation queue, and the upgrade fills the claims of the pages
that wait at that moment. It changes no page. Every earlier release refuses a
schema-23 store. Back up the store with the release that you run now before
you upgrade. To go back, restore that backup, which loses later writes, or roll
forward.

Schema 24 adds the dated-row index that recall reads for the owner's agenda. It
adds two derived tables: one holds the start, finish and due value and the status
of each plan item and of each row in a collection that declares `dated`, and one
holds the build state of each collection. The upgrade seeds a warming state for
each collection that needs the index, and the serving store builds it in
batches. It rewrites no existing row. A replica copies the index empty, so it
builds again on first use. Every earlier release refuses a schema-24 store. Back
up the store with the release that you run now before you upgrade. To go back,
restore that backup, which loses later writes, or roll forward.

Schema 25 adds the commitment value, the owner value and the deferral of each
plan item to the dated-row index, so recall can list the owner's agreed items
that have no date. It adds four nullable columns to that index and no new
index. It rewrites no existing row. The upgrade resets the build state of every
plan to warming. Until the backfill finishes, the agenda shows none of a plan's
parts, today, waiting and overdue included, and names the plan as warming.
`backfill_derived` in `writer.py` builds each collection in batches of 128 rows.
Records collections keep their state. Every earlier release refuses a schema-25
store. Back up the store with the release that you run now before you upgrade.
To go back, restore that backup, which loses later writes, or roll forward.

If an earlier release refuses at startup with `STATE_MIGRATION_MANIFEST_INVALID`
or `STATE_COMPATIBILITY_UNSUPPORTED` after a rollback, the vault holds state
that the release cannot use. Roll forward to a release that supports it.

If you run 0.119.0 on a store that an earlier release wrote, 0.119.0 cannot back
it up: its backup refuses with `COLLECTION_STORE_SCHEMA_PENDING`. In step 1, back
up the store with the release that you ran before 0.119.0, then upgrade straight
to 0.120.0 or later.

To upgrade a vault with a collection store to a release that changes its schema:

1. With the release that you run now, back up the store: `evermatter collections backup --vault <vault> --to <file outside the vault>`.
2. Upgrade the service.
3. Read a store collection, for example with `query_records`.

The read answers with the collection.

The backup in step 1 is a copy at the earlier schema. It does not make a rollback
safe, because restoring it loses every store write after the upgrade.

### Export the vault to files before a downgrade

A release from before the collection store cannot open a vault whose collections
live in the store. Before a downgrade, the owner exports the vault: the export
turns every store collection back into its file layout and then retires the
store. Only the owner can export, with the service stopped on every host and the
operator credential, `EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN`, set.

1. Stop the Evermatter service on every host that serves the vault.
2. Preview the export: `evermatter collections export --vault <vault> --dry-run`
3. If the verdict is `blocked`, resolve each collection that the preview names, then preview again.
4. Note the `plan_id` value in the preview.
5. Apply it: `EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN=<operator token> evermatter collections export --vault <vault> --plan-id <plan_id> --why "<reason>"`
6. If the apply stops before it reports `exported`, run step 5 again with the same `plan_id`.
7. If the apply reports `COLLECTION_STORE_EXPORT_STALE`, start again at step 2.
8. If the apply reports `COLLECTION_STORE_COORDINATOR_UPGRADE_REQUIRED`, upgrade the coordinator, then start again at step 2.
9. If a rerun reports `COLLECTION_STORE_EXPORT_VIEW_EDITED`, `COLLECTION_STORE_EXPORT_UNVERIFIED` or `COLLECTION_STORE_SYNC_PENDING`, follow "When an export cannot finish" below.
10. On every other host, after the exported vault reaches it, run `evermatter collections export --vault <vault> --retire-local`.
11. Install the older release on every host, then start the Evermatter services.

The services then read every collection from its files. The `--retire-local`
step needs only the writer-lease credential, because it changes the host that
runs it and reads the coordinator's fence without moving it.

The preview blocks the whole vault while any one collection cannot leave the
store, and names the collection and the reason:

- The store created the collection, so file mode never held it. This rule
  stands until the owner decides whether rollback must cover such collections.
- The rendered files exceed a file-mode bound: 2,000 item files, 512 KB in one
  item, 8 MB in one collection or 2 MB in one log.
- A value or a held correction has no file form.
- A person changed a store view since the store published it. Restore the
  view's bytes, or wait for the release that classifies view edits.

A collection that the store never wrote keeps its files byte for byte. The
export renders a collection that the store wrote from its rows, and records one
content-free checkpoint in the activity log, `log.md`, that names the store
transitions it summarizes. Inspection then reports `acknowledged_gap` for that
collection.

After it verifies that file mode reads every collection as the store served it,
the export records that result in its intent. Then it retires the coordinator's
store fence through the operator-only
`POST /v1/vaults/<id>/collection-store-fence/retire`. Then it renames
`<knowledge base folder>/_Collections/mode.json` (`Knowledge Base` by default)
to `mode.json.exported-<utc>`, renames the replica and the live store to
`collections.sqlite.exported-<utc>`, and removes the store's state compatibility
descriptors. No host adopts the renamed files; they stay as evidence of the
export.

An apply that stops after the fence retire finishes these renames without
reading the files again, so a file-mode edit made after the retire does not
stop it. First it reads the coordinator's newest retired fence through
`GET /v1/vaults/<id>/collection-store-fence/retired` and checks that the
recorded head is this store's own. A retired fence alone never lets a rerun
retire the marker: after a fence retire made by hand, the rerun first writes and
verifies the files.

The retire and the lease revocation are one coordinator transaction. The lease
holder at that moment loses its fencing token, so a store writer that opened
against the fence cannot renew or write. A repeated retire returns the same
answer and does not revoke the lease again.

After the retire, the hosts behave as follows:

- A host whose vault copy routes no collection to the store acquires the lease
  as on a vault that was never enrolled.
- A host whose vault copy still has the store marker does not serve the store.
  This release refuses its store requests with `COLLECTION_STORE_RETIRED` until
  the exported vault reaches that host.
- A store-serving client from a release before the retire, such as 0.117, cannot
  read a retired fence. It fails closed with `WRITER_COORDINATOR_UNAVAILABLE` and
  does not serve the store. The cost is that the store collections stay
  unavailable on that host until its vault copy no longer routes to the store.

Do not roll the coordinator back to a release from before the retire once a
fence is retired. An older coordinator ignores the retired generations, so it
enrols the vault at generation 1 again, and a stale store marker could then bind
that enrolment.

The coordinator keeps every retired generation. The fence read reports
`enrolled: false` with the newest retired generation, or 0 for a vault that was
never enrolled. A later enrolment, such as the owner's first
`evermatter collections create` or `evermatter collections migrate --apply` on an
exported vault, takes the next generation with a new store identity. Run that
enrolment with a release that has the retire, because an older release cannot
read a retired fence. An enrolment request based on an older generation gets
HTTP 409.

A vault that was migrated again after an export has fence generation 2 or later
in its marker. Only the coordinator that holds that fence can serve it. A
replaced coordinator, or one restored from a backup older than that migration,
does not hold the fence. The hosts then refuse the store with
`COLLECTION_STORE_MARKER_CONFLICT`, because only a marker at generation 1 may
make the first fence cut on a new coordinator. Keep the coordinator database in
the backups, and restore a copy taken after the latest migration. A running
coordinator keeps recent grants and fences in its `-wal` file, so the database
file alone is not current. Back it up with SQLite's online backup API, for
example `sqlite3 writer-leases.sqlite ".backup copy.sqlite"`. A plain file copy is
complete only after a clean stop; after a crash, copy its `-wal` file with it.

#### When an export cannot finish

An apply that stops leaves its intent in the live store. Once the apply has
published the replica, the replica carries the intent too. The store then keeps
every row and refuses writes. The services refuse its collections with
`COLLECTION_STORE_EXPORT_PENDING` until the export finishes or the owner
abandons it, on this host and on every host that adopts the replica.

- `COLLECTION_STORE_EXPORT_VIEW_EDITED` names each view that changed after the
  export began. To export without the change, put back the bytes of each named
  file, for example from the vault's sync history, then run the apply again
  with the same `plan_id`. A rerun accepts a view that holds the bytes the
  store published or the bytes this export wrote. To keep the change for a
  later decision, abandon the export.
- `COLLECTION_STORE_EXPORT_UNVERIFIED` means that file mode does not read a
  collection as the store served it. A rerun repeats the same check, so it
  cannot finish. Abandon the export, then file a bug report with the refusal
  text.
- `COLLECTION_STORE_SYNC_PENDING` means that another host adopted the vault
  replica and wrote rows after the export began, and this host's store does not
  have them. Keep the services stopped. Keep both stores, `mode.json` and the
  coordinator's fence as they are, because the other host's store holds the
  newer rows. File a bug report with the refusal text.

To abandon an export:

1. Keep the Evermatter service stopped on every host that serves the vault.
2. Run `EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN=<operator token> evermatter collections export --vault <vault> --abandon --plan-id <plan_id> --why "<reason>"`.
3. Start the Evermatter services. The services serve every store collection again.

The command reports `abandoned`. The vault stays routed to the store, and the
store keeps every row that it served before the export. The abandon rewrites no
vault file. Each file that the export already wrote keeps the export's bytes,
and the store records those bytes as that file's view. A view that a person
edited keeps the edit, and the store adopts no part of it. Before a later
export, restore the bytes of each edited view, or wait for the release that
classifies view edits. Then start again at step 2 of the export steps.

The abandon refuses with `COLLECTION_STORE_RETIRED` when the coordinator's
fence is already retired, because the store cannot serve again without a new
enrolment. After a fence retire made by hand, run the apply again instead: it
writes the files from the store, verifies them and finishes the renames.

Do not retire the fence by hand. If the apply after a retire made by hand
refuses, no step continues the export or abandons it. Keep the services
stopped, keep `mode.json`, the live store and the fence as they are, and file a
bug report with the refusal text.

#### When the exporting host loses its live store after the fence retire

The export verified every file before it retired the fence, so only renames
remain. Do these steps only when the export itself retired the fence:

1. Keep the services stopped on every host.
2. Pick one time for both renames, in the form `YYYYMMDDTHHMMSSZ` (UTC).
3. Rename `<knowledge base folder>/_Collections/mode.json` to `mode.json.exported-<time>`.
4. Rename `<knowledge base folder>/_Collections/collections.sqlite` to `collections.sqlite.exported-<time>`.
5. Run `evermatter collections export --vault <vault> --retire-local`.

The command reports `retired` and removes the store's state compatibility
descriptors. Start the services, which then read every collection from its
files.

### Durable-session cutover and rollback

Treat the upgrade from FastMCP reference tokens as a coordinated HA cutover, not
a rolling mixed-provider deployment:

1. Back up `.env`, the coordinator database/shared OAuth state, and both service
   installations. Preserve the existing `EVERMATTER_JWT_SIGNING_KEY`; add the
   immutable GitHub ID and the credentials for each endpoint.
2. Quiesce connector traffic. Upgrade active and passive replicas together so no
   request can alternate between the legacy and durable token formats.
3. Run offline and probed doctor on both replicas, then bring up only the new
   provider. Keep the public connector URL and connector registrations unchanged.
4. Each existing client receives one expected `401` for its legacy reference JWT
   and completes one final GitHub authorization. It then holds an Evermatter-owned
   opaque session with no advertised expiry. Do not delete/recreate connectors.
5. Prove a session issued through one replica validates through the other. Run
   single-session and `--all` revocation checks. Run the Codex harness and the
   supported hosted-connector smoke test; block rollout if either client asks for
   another login or discards the response because `expires_in` is omitted.

The Codex gate uses an isolated persistent home, performs exactly one interactive
login, then starts several fresh ephemeral processes:

```bash
python scripts/codex_auth_session_harness.py \
  --url https://kb.example.com/mcp \
  --codex-home .rollout/codex-auth-gate \
  --codex-auth-source ~/.codex/auth.json \
  --runs 3 \
  --acknowledge-disposable-target
```

Run this only against a disposable staged KB. The harness refuses a non-empty
target `CODEX_HOME`, copies only the invoking Codex OpenAI `auth.json` into it
with owner-only permissions, and verifies `codex login status` before registering
Evermatter. It never copies `config.toml`, `.credentials.json`, or prior MCP state.
When `--codex-auth-source` is omitted, it resolves to `$CODEX_HOME/auth.json` for
the invoking process, or `~/.codex/auth.json` when `CODEX_HOME` is unset. The
acknowledgement is deliberately mandatory.

Keep legacy JTI/upstream-token collections untouched for a bounded rollback
window, but never dual-read them while the new provider is active. Rollback means
deploying the prior provider as another coordinated cutover; clients already on
durable sessions authorize once into the old format. Only after the window closes
should obsolete JTI/upstream GitHub-token records be removed. New durable-session
collections can remain inert during rollback.

For troubleshooting, a malformed, unknown, revoked, or legacy bearer returns the
normal `401 invalid_token` challenge. A coordinator/network failure or current
session-namespace decryption problem returns `503` with no OAuth challenge. Repair
the authority and retry a 503; logging in again cannot fix an availability outage.

The coordinator contract is:

- `POST /v1/vaults/{vault}/lease/acquire`
- `POST /v1/vaults/{vault}/lease/renew`
- `POST /v1/vaults/{vault}/lease/release`
- `GET /v1/vaults/{vault}/lease`
- `POST /v1/state/{namespace}/{get|ttl|put|put-if-absent|list-keys|delete|get-many|ttl-many|put-many|delete-many}`

Lease POST bodies carry `replica_id`, `ttl_seconds`, and, for renew/release,
`fencing_token`. Lease responses carry only `holder`, `expires_at`,
`fencing_token`, and `granted`; no vault content is sent.

State POST bodies carry `collection` plus the operation's `key`, `keys`, `value`,
`values`, and optional positive `ttl`. Every successful state response uses the
`{"result": ...}` envelope. `put-if-absent` is transactional: it returns `true`
only when it creates the key, never replaces a live value, and treats a
TTL-expired value as absent. `list-keys` returns sorted live key strings for the
requested collection, removes expired entries, and never returns encrypted
values. Networked coordinator deployments require `Authorization: Bearer
<token>` on every lease and state operation. Missing or rejected credentials
return `401 {"error":"unauthorized"}`, malformed bodies return `400
{"error":"invalid request"}`, and unknown operations return `404
{"error":"unknown operation"}`.

After editing `.env`, restart the service so it reloads the coordination settings.

## Recall model and re-embedding

A personal server and an Evermatter Cloud cell encode recall with `BAAI/bge-m3`,
served from a pinned int8 ONNX artefact on CPU, and activation shares that one
instance (about 0.65 GB resident). The first load fetches the published
artefact, or builds it from the pinned export: a 2.2 GB download and a
quantisation that peaks near 9 GB in a child process. The cloud image carries
the artefact, since a cell can fetch nothing. A hosted cell (the helm cell
chart) keeps `BAAI/bge-base-en-v1.5`. `EVERMATTER_RECALL_MODEL` names the model
explicitly.

Every recall sidecar records the model, fingerprint and width of the vectors it
holds, and nothing reads it with another encoder. When the recall model changes,
the installed sidecar keeps serving with the model that wrote it while the
service builds a sidecar for the new model beside it
(`.embeddings.<16 hex>.sqlite` in the vault's state directory). The build runs
in the background, one passage at a time, and resumes after a restart. Pages
written meanwhile are picked up. When it finishes, the service switches
`.embeddings.active` to the new sidecar in one atomic write and releases the old
model; the old sidecar is deleted by the next start. Until then both models are
resident.

- Progress: `evermatter doctor` (`embeddings.reembed`, read from disk) and
  `evermatter status --json` (`recall_reembed`: pages done, seconds per 1,000 chunks, ETA). A pass
  encodes as it walks and holds one batch of pages, so the page total and pending chunks are `null`
  until it has walked the whole vault, and the ETA until then comes from the share of files walked.
  Doctor counts pages from disk.
- `EVERMATTER_RECALL_REEMBED=off` builds nothing and keeps the old sidecar serving
  on a personal server.
- On a personal server both models are resident while the build runs, in every
  mode, quiet included: warm-up loads the old model before writes are admitted
  so a write never finds it cold. `EVERMATTER_RECALL_REEMBED=off` is the way to
  keep one model there.
- Rolling back to `BAAI/bge-base-en-v1.5` after a later start has retired the
  old sidecar re-embeds the whole vault into the English space, the same way.
- A cloud cell holds one model. It never loads the old one: the old sidecar is
  refused, the vector lane reports `vector_space_mismatch` and the lexical
  lanes answer until the cutover, and doctor warns that dense recall is off.
  Writes meanwhile are built by the job's catch-up. With
  `EVERMATTER_RECALL_REEMBED=off` a cell's dense recall stays off.
- `evermatter index` maintains whichever sidecar is serving, with its own model.
- The sidecar for bge-m3 is about a third larger: 1,024 dimensions against 768.

## The activation packet mode

`recall_context` serves one of two packet
modes. `maps` is the default: the packet carries a map, an index of what the
vault holds, and the client pulls the entries that bear on the turn by ref
before it answers. `anchors` is the earlier packet, which resolves the turn to
anchors. The default changed to `maps` by an operator decision, while the
evaluation of the two modes continues; it is not the result of a measured gain.

To go back to `anchors`, add one line to the service environment and restart
the service:

```bash
EVERMATTER_ACTIVATION_PACKET=anchors
```

1. If the install is managed (`--seamless`), add the line to `service.env`, usually `~/.config/exomem/service.env`, and run `bash scripts/upgrade.sh --package-version <the serving version>`. The next worker re-reads `service.env`. Without `--package-version`, the command also stages a newer release when one exists.
2. If the install is a release install that is not managed, add the line to the dotenv file that you gave to the installer, and run the same `bash scripts/install-service.sh --release` command again.
3. If the service runs from a source checkout, add the line to the checkout's `.env` and run `bash scripts/restart.sh`.
4. Call `recall_context` once. The packet has no `map` block.

To return to `maps`, change the line to `EVERMATTER_ACTIVATION_PACKET=maps` and
restart in the same way, then call `recall_context` once: the packet has a
`map` block. Do not only remove the line. A managed supervisor that started
while the line was present keeps the value in its own environment, and each
new worker inherits it.

A cloud cell reads no `.env` file. Set the same variable in the cell model
environment, the platform chart's `cellctl.modelEnvironment`, then roll the
cell.

A value other
than `anchors` or `maps` logs one warning, `invalid EVERMATTER_ACTIVATION_PACKET;
using maps`, and serves `maps`. The working-set kill switch disables both modes.

### The turn slice

The `maps` packet carries a `turn_slice` block beside the map. The map is the same
index on every turn. The slice lists the leads that the words of this turn and
its `conversation` reached: resolved and partial anchors, the senses of an
ambiguous turn, pages that the turn names by title, related pages and the carried
page. Each item names the match and the kinds of evidence behind it. A lead that
the conversation reached carries the evidence kind `conversation`. The slice is
not checked for relevance, so the client reads a ref before it relies on it.
The slice reads the `conversation` and the `trigger` of the request. It takes no
`continuity` refs, no `anchor` and no session, and it writes nothing.

The slice is on by default. The map compiles in a fixed share of the packet
budget on every turn, so the map is the same on a turn that resolves nothing.
Task context and the slice share the existing 25% reserve. The complete guarded
slice compiles in this reserve first. Task context uses the actual remaining
allowance and omits generic pointers only for routes that the slice retains.
A turn that reaches nothing gets `turn_slice.state` of
`empty`. A slice that cannot be built sets its `state` and leaves the map as it
is. The default changed to on by an operator decision, so that the `maps` packet
reaches pages that the map does not list; it is not the result of a measured gain.

To disable the turn slice, add one line to the service environment and restart
the service:

```bash
EVERMATTER_ACTIVATION_TURN_SLICE=off
```

1. If the install is managed (`--seamless`), add the line to `service.env`, usually `~/.config/exomem/service.env`, and run `bash scripts/upgrade.sh --package-version <the serving version>`. The next worker re-reads `service.env`. Without `--package-version`, the command also stages a newer release when one exists.
2. If the install is a release install that is not managed, add the line to the dotenv file that you gave to the installer, and run the same `bash scripts/install-service.sh --release` command again.
3. If the service runs from a source checkout, add the line to the checkout's `.env` and run `bash scripts/restart.sh`.
4. Call `recall_context` once. The packet has no `turn_slice` block; task context keeps its independent behavior.

To return to the slice, change the line to `EVERMATTER_ACTIVATION_TURN_SLICE=on` and
restart in the same way, then call `recall_context` once with a turn that names a
known page: the packet has a `turn_slice` block with `state` of `ready`. Do not
only remove the line. A managed supervisor that started while the line was
present keeps the value in its own environment, and each new worker inherits it.

A cloud cell reads no `.env` file. Set the same variable in the cell model
environment, the platform chart's `cellctl.modelEnvironment`, then roll the
cell.

Any value other than `off` serves the slice. A value other than `on` or `off`
also logs one warning, `invalid EVERMATTER_ACTIVATION_TURN_SLICE; using on`. The
setting has no effect in the `anchors` mode.

### Activation time limit

An MCP `recall_context` call (the `activate_context` command) runs until the MCP
request budget is one second from its end. Set `EVERMATTER_ACTIVATION_BUDGET_SECONDS`
to make it stop looking for more context sooner. When the limit arrives while
the call looks for task leads, the packet serves what the call already found:
the map, and any leads that the call reached. The `task_context` block is
`partial` with `budget` as the reason, and the packet has a `request_budget`
block that names what the call left out. If the limit arrives earlier, during
the turn slice (the heat ranking, resolution or the conversation carry), the
packet serves the map alone, without the turn slice or task leads. If it arrives
before the map is built, the call returns its budget abstention. On a host that
is short of CPU, a short limit can therefore cost many calls their slice and
leads, which is why the variable is unset by default. A call that finishes within the
limit returns the packet it always returned.

To change the limit, set the variable to a positive number of seconds in the
service environment and restart the service in the same way as for
`EVERMATTER_ACTIVATION_TURN_SLICE`. A value that is not a positive number logs one
warning and the call runs without its own limit. The setting has no effect in the
`anchors` mode, which still abstains when the request budget ends. It does not
change the REST and CLI doors, which keep their own shorter limit.

Each row of `logs/activations.jsonl` records `activation_result` (whether the
call abstained and whether a budget limited it) and `budget` (seconds, remaining
milliseconds, and the stages skipped or cut). `budget` is null when no budget
was bound to the call, and `activation_result` is null when the packet cannot be
observed.

### Task context and live methods

The `task_context` block supplies bounded leads from admitted catalogue carriers,
including notes, episodes, collections and governed methods outside anchor
neighborhoods. These leads require source reads before the client uses them as
facts or ongoing intentions. A lead for an unrestricted caller also lists up to
five outbound links (relation, the edge's origin, target ref and title), typed
relations first, with `links_omitted` counting the rest; the client chooses which
to read. `links_truncated: true` says the lead has more connections derived from
Entity names than the graph read, so `links_omitted` is a floor. The origin `name_mention` marks a connection derived from an Entity's
name, not one that a page wrote. The retrieve hook renders each lead's links on
one line under the lead, with titles quoted, and drops those lines before any lead
or method line when its cap is tight. An incomplete
discovery returns `partial` or `unavailable`; it does not establish that the
knowledge is absent.

A page becomes a method item in `task_context.methods` in three cases only: its
owner approved its method units, a routed collection declares it as its capture
method, or the optional method-fit judgment selects it. This holds in every
method-fit state. Any other page that retrieval finds, a skill page included, stays
a lead in `candidates`, and a skill lead says so with `kind` and `name`.

A method projection binds the whole source version, including scope and exclusions
outside a selected unit. Its `read_required` applicability requires the full source
read before use. Current user instructions can adapt a method for one task.
An authorized reusable revision uses the ordinary guarded writer.

Clients carry the activation continuity token across requests. Method invalidation
runs before task selection and does not depend on map freshness. A true
`task_context.methods.reset` discards the held method set before the client uses
new projections. Missing and withheld sources produce the same generic reset.
A client that omits method continuity must read a source again before reuse.

Task discovery has a fast path only when the caller has unrestricted content
access and the vault has no file release policy or bound writer. A vault whose
structured collections live in the collection store keeps the fast path for its
owner, and each page the store owns is still decided on its own. Otherwise
discovery must prepare the caller's complete released corpus on every request,
and that preparation does not yet meet the activation latency ceiling at scale.
This applies to a restricted caller, such as a shared or delegated audience. It
also applies to every caller on a vault with a file release policy. By default
such a request gets
`task_context.state` of `unavailable`, and `task_context.methods.reset` is true
when the client held methods.

To serve that discovery anyway, add this line to the service environment and
restart the service as described for the turn slice:

```bash
EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS=on
```

Then call `recall_context` once with a turn that names a known page:
`task_context.state` is `ready` or `partial`, not `unavailable`. Expect that call
to take longer on a large vault. To turn it off again, change the line to
`EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS=off` and restart in the same way. Do not
only remove the line, for the reason given for the turn slice. A value other than
`on` or `off` logs one warning,
`invalid EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS; using off`.

### Words inside Records rows

Recall reaches a Records collection by its title, an alias or a link. It can also find
rows by the words inside them, for the unrestricted owner of a vault whose Records are in
the collection store. This is off by default. To switch it on, add this line to the
service environment and restart the service as described for the turn slice:

```bash
EVERMATTER_RECALL_RECORD_WORDS=on
```

The service then builds a derived index of those words in its state directory and keeps it
in step with each write. An entry that words found has `reached_by` set to `words`. Any
value other than `on` leaves the lookup off. With it off, the service builds no index and
recall reads none.

The index is the file `.record-words.sqlite` in the vault's state directory. It is derived
from the stored rows, so you can delete it safely. To do that, set the lookup to `off`,
restart the service, and delete the file and its `-wal` and `-shm` companions. When
you switch the lookup on again, the service builds a new index. With the lookup off, an index
from an earlier period is not read, updated or deleted. It keeps the words that the rows
held then, also of rows that you changed or retracted since, until you delete it.

### Optional context-fit interpretation

Interpretation is disabled unless the process environment names an operator-owned
JSON file through `EVERMATTER_CONTEXT_FIT_CONFIG`. Keep that file outside the vault.
It selects exactly one placement and supplies these deployment values:

- `placement`: `local` or `api`.
- `runtime`: `ollama` for local placement, or `openai` for a compatible API.
- `endpoint`, `model`, `model_revision` and `runtime_version`: the measured deployment identity.
- `timeout_seconds`, `max_input_chars`, `max_output_tokens` and `resource_allowance_gib`: the deployment allowance.
- For an API, `provider_audience` and `disclosure_authorized: true`: explicit provider disclosure authority.
- Optionally, `credential_env`: the name of the environment variable that holds the API credential.

Local placement requires a loopback IP endpoint. The adapter verifies the installed
model digest and runtime version before it sends request data. Ollama receives the
output schema through its documented [structured-output interface](https://docs.ollama.com/capabilities/structured-outputs).
The API placement separately checks provider disclosure for every candidate source.
Full source input requires full disclosure for both the caller and the provider.
Excerpt-only admission retains baseline discovery and ordinary client reads.
Neither placement changes the caller's admission or silently selects another provider.

The adapter validates every returned identity, source version and fit label.
Valid labels only order the existing pool; omitted judgments remain uncertain.
Invalid output, missing capability, input overflow and timeout preserve baseline
discovery. Turn text, prompts and fit judgments remain request-local.
Reported resource allowance comes from configuration; it is not measured resource use.

Keep interpretation disabled until a paired real-model check establishes benefit
for that deployment. Remove `EVERMATTER_CONTEXT_FIT_CONFIG` from the process environment
to restore the agent-only path. This rollback leaves canonical methods intact.

### The map while the vault changes

A managed service that holds the owner's map does not rebuild it on the thread that serves the call.
When the vault changed since that build, the packet serves the earlier map with `map.stale` set to
`true`, `generation.index_stale` set to `true`, and `generation.index_generation` set to the index
generation the map was built from. One background pass rebuilds the map, and the next call serves
the new one. A restricted caller never gets the owner's map: its packet is built in the call.

The `budget` block has two sizes. `used_chars` is the prose the packet charges against `max_chars`.
`serialized_chars` is the length of the packet as the cell builds it, in compact JSON, without the
`serialized_chars` field itself. A Cloud cell adds its `service_notice` and `update_notice` fields to
the reply after that count, and every MCP reply adds its `store` block after it, so the count
excludes all three. A map item omits `topics` when it has none, and omits
`lifecycle_class` and `state` when they are unset.

The default MCP reply is then cut to `max_chars` as a whole, notices and escapes included. `omitted`
names each block that the reply holds in part or not at all. The saving policy shortens to its lead
sentence and never goes. When nothing that the recall found fits beside the status, the reply is the
refusal `RECALL_NEEDS_ROOM` with a retry. `response_detail="full"`, REST and the CLI return the whole
packet.

A client that holds the current map can send its `continuity` token back. When the map that the
call would serve has the generation in that token, the `map` block has `unchanged: true` and no
items. A token from the `anchors` mode, an older token and a malformed token get the whole map.

`generation.continuity` in a `maps` packet reports the token that the call received. It is `absent`
without a token. It is `applied` when the token carries a map generation and the service minted it
under the role registry and conventions that serve the call. A change of the map does not change
this report. It is `stale` for any other token, including one that the service minted before an edit
of the role registry or the conventions. `map.unchanged` alone decides whether the client keeps its
held map, and it can be `true` while `generation.continuity` is `stale`.

## Reranking and languages

The cross-encoder reranker reorders a query's top candidates. It runs on explicit
`rerank=True`, or automatically in performance mode on an accelerated device; CPU
services leave it off by default. `EVERMATTER_DISABLE_RANKING` turns it off entirely.

The default CrossEncoder backend is PyTorch. To use ONNX, install
`uv sync --extra embeddings --extra reranker-onnx` and set
`EVERMATTER_RERANKER_BACKEND=onnx` before starting the service. This uses the
model's published ONNX export; Evermatter does not export the model during a request.
The first load may download that export if it is not already in the model cache.
The ONNX provider follows Evermatter's device policy: CPU is the default, CUDA is
used only when that policy selects it, and MPS uses CPU. This setting changes
the scorer runtime, not candidate retrieval or the automatic reranking policy.
It does not establish a recall, latency, or memory improvement.

Each reranker declares what it can judge, and recall keeps the fused order outside
it, explicit `rerank=True` included (`retrieval_profile.rerank.reason` says why).
Governed projected recall applies the same gate.

| Reranker | Scripts | Across languages | Notes |
|---|---|---|---|
| `BAAI/bge-reranker-base` (default) | Latin, Han | no | Trained on English and Chinese. Skipped for a query written mostly in another script (`query_script_not_covered`). Also skipped when the best dense match shares no content word with the query and either the query's words matched pages in another script than that match (`cross_language_not_covered`) or matched nothing while the query itself is in another script than that match (`cross_script_lead_not_covered`). |
| `BAAI/bge-reranker-v2-m3` (opt-in) | all (assumed) | yes (assumed) | Select it with `EVERMATTER_RANKING_MODEL=BAAI/bge-reranker-v2-m3`. Its model card says only that it is multilingual. The all-scripts, cross-language declaration is an assumption that has not been measured here. Its cost is a design estimate, not a measurement: about 1.3-1.8 GB more memory and roughly 45 s per 30-pair rerank on 2 CPU cores. So it is meant for accelerated hosts. |

A reranker without a declaration is not gated: the owner configured it and is
trusted with it. The declaration is looked up by the exact model name, so a local
path or a mirror of `BAAI/bge-reranker-base` is undeclared and not gated either.

The gate works by script, not by language, because no language is detected.
Two consequences follow:

- A German or Estonian query whose answer is an English page is Latin on both
  sides, so nothing marks it as crossing and the default reranker runs. On the
  multilingual fixture this reranking can put a same-language look-alike above
  the English answer. This is an open gap.
- A Japanese query written mostly in kanji reads as Han and is reranked.

## Reading public pages

With a key of [ScrapeCreators](https://scrapecreators.com), an agent can read public posts, comments, videos and
profiles that a plain fetch does not get. Put the key in `EVERMATTER_SCRAPECREATORS_API_KEY` and restart the server.
Without a key the tool `read_public_page` is not listed.

- The service gets the address or the words of each read. It gets nothing from your vault.
- One read costs one credit of your key. Finding a read, opening a kept reply and repeating a read while its reply
  is kept cost nothing. Replies are kept for up to six hours. The oldest go first if the cache fills.
- A personal server makes at most 500 reads in a calendar month (UTC). To change that, set
  `EVERMATTER_PUBLIC_PAGE_READS_A_MONTH` to a whole number above 0 and restart the server.
- An agent can ask for only the passages of a long reply that hold some words. That is free while the reply is kept.
- To turn a site off, set its host to `off` in `EVERMATTER_LINK_ACQUISITION`, for example `{"hosts": {"reddit.com": "off"}}`.
- Agents see neither the key nor the balance. When the service refuses the key or its credits are used up, the tool
  says so, and names the setting.

## Words on pictures

A hybrid search that is restricted to pictures ranks them mostly by how they look. It can
also give the lead to a picture whose own text holds every word of the query. This is off
by default. To switch it on, add this line to the service environment and restart the
service:

```bash
EVERMATTER_SEARCH_PICTURE_WORDS=on
```

Pictures with the words and the other pictures then take turns, and equally similar
pictures rank by path. Any value other than `on` leaves the order as it is. The setting
stores nothing, so you can switch it at any restart.

## GPU notes (CUDA / Blackwell / Apple Silicon MPS)

Blackwell GPUs (RTX 50-series, compute capability 12.0 / `sm_120`) need CUDA
wheels. Default PyPI torch on Windows is **still CPU-only**, so `pyproject.toml`
pins an explicit CUDA index (`pytorch-cu132`, CUDA 13.2) whose wheel ships
`sm_120` — `torch.cuda.get_arch_list()` includes it, so any RTX 50-series GPU
works. The index is scoped to win32/linux via a platform marker; macOS falls back
to default PyPI — whose arm64 torch wheel **includes the MPS (Metal) backend**, so
Apple Silicon gets GPU acceleration for the torch models with **no extra wheels**
(see "Apple Silicon" below).

**Apple Silicon (MPS / Metal): written ahead, not usable today.** Evermatter does not
serve a vault on a Mac yet (section 6), so this passage and the next one describe code
that waits for that. Device selection is centralized in
`evermatter.accel.select_device` (priority CUDA → MPS → CPU). The torch models — bge
text embedder, bge reranker, and CLIP — auto-select the Metal GPU when no CUDA is
present, so interactive `find`, note-write embedding, and CLIP image search run on
the GPU on an M-series Mac. `PYTORCH_ENABLE_MPS_FALLBACK=1` is set automatically so
any op MPS lacks degrades to CPU instead of raising.

**ASR on the Metal GPU (`media-mlx` extra).** faster-whisper/ctranslate2 has no Metal
backend, but ASR runs behind a `TranscriptionBackend` seam (`extract.get_transcriber`)
with two implementations: `FasterWhisperBackend` (CUDA/CPU) and `MlxWhisperBackend`
(**mlx-whisper**, Metal GPU). Install the extra — `uv sync --extra media --extra
media-mlx` — and `get_transcriber()` **auto-selects MLX on Apple Silicon**, putting
transcription on the GPU too. `EVERMATTER_ASR_BACKEND=mlx|faster-whisper` forces the choice;
`EVERMATTER_MLX_WHISPER_MODEL` picks the HF repo (default `mlx-community/whisper-large-v3-mlx`;
use `mlx-community/whisper-large-v3-turbo` for a lighter, faster run on a fanless Air).
Without the extra, transcription falls back to CPU faster-whisper — pick a smaller
`EVERMATTER_WHISPER_MODEL` (e.g. `base`) there to cut cost. Audio is decoded via PyAV (the
shared 16 kHz whisper timebase) when the `media` extra is present, else mlx-whisper
decodes the file itself (needs `ffmpeg` on PATH).

On MPS, bge/CLIP also run in **fp16** by default (`EVERMATTER_MPS_FP16`, set `0` to keep
fp32) — roughly half the memory and faster encodes, which these retrieval models
tolerate well. Storage is unchanged (vectors are upcast to float32 before the sqlite
blob); existing fp32 vectors differ from new fp16 ones by ~1e-3, harmless for ranking,
and `audit_fix(rebuild_embeddings=True)` re-embeds for exact consistency if wanted.

Two more notes: **Voiceprints** (ECAPA) and **diarization** stay on CPU by default for
cross-machine numeric parity — opt in per model with `EVERMATTER_VOICE_DEVICE=mps` /
`EVERMATTER_DIARIZE_DEVICE=mps`. And you can force every torch model to a device with
`EVERMATTER_TORCH_DEVICE=cpu|mps|cuda` (handy to dodge thermal throttling on a fanless
MacBook Air during a large `backfill-media`).

The `media` extra adds a wrinkle: `faster-whisper` runs on **ctranslate2**, which
wants **CUDA-12** cuBLAS/cuDNN/cudart, while torch's `cu132` build ships cuBLAS
**13** (a different major). So on Windows the `media` extra additionally installs
`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`, and `nvidia-cuda-runtime-cu12`, and the
server prepends their `bin` directories to PATH before load (see
`extract._ensure_cuda_dll_path()` — `add_dll_directory` alone is not enough).
Verify with `uv run python scripts/verify-media-gpu.py`. On Linux, ctranslate2
resolves CUDA via the wheels' RPATH.

CLIP visual search runs CLIP on **CPU when ASR is active on CUDA** (whisper's cu12
cuDNN PATH-prepend otherwise shadows torch's cuDNN and breaks CLIP's Conv2d). This
clash is CUDA-only, so on Apple Silicon CLIP keeps the **MPS** GPU even with ASR
running. Override with `EVERMATTER_CLIP_DEVICE=cuda`/`mps`/`cpu` if needed.

New image extractions use OCR. Text from earlier captions and tags stays searchable.
You can remove the retired caption and image tag settings from your deployment.

**Video scene frames** (`EVERMATTER_VIDEO_SCENE_FRAMES`, default off) upgrade video
indexing from uniform-interval keyframes to visual-change scene detection, and
persist one representative JPEG per scene in a `<video>.frames/` directory next to
the video (each with a sidecar pointing back at the parent + timestamp). Frames
ride the normal image OCR path, so on-screen text (slides, stack traces) becomes
keyword-findable at its timestamp; `find` groups frame matches under the parent
video's hit and surfaces `scene_frame` + `scene_match_at`. Detection is a cheap
I-frame-only metrics pass (PyAV `skip_frame NONKEY`, 64×64 grayscale hash +
histogram) — no new dependency, and it soft-fails back to the uniform sampler.
The worker budget stays modest: decoding I-frames of an hour-long 1080p video
takes seconds, plus at most `EVERMATTER_MAX_VIDEO_KEYFRAMES` (40) full-res seeks.
Tune boundaries with `EVERMATTER_VIDEO_SCENE_THRESHOLD` (hash bits, 1 to 64, default 10),
`EVERMATTER_VIDEO_SCENE_HIST_THRESHOLD` (0 to 2, default 0.35) and
`EVERMATTER_VIDEO_SCENE_MIN_SECS` (default 4). Each can instead be a key in the mode
config file: `video_scene_threshold`, `video_scene_hist_threshold` and
`video_scene_min_secs`. The environment wins, and a change applies to videos processed
after it. To upgrade already-indexed videos,
run `evermatter backfill-media` with the flag set — idempotent, and it replaces the
old uniform CLIP rows with scene-aware ones.

**Semantic video segments** (`EVERMATTER_SEMANTIC_SEGMENTS`, default off) make the
moment the retrieval unit for audio/video. Transcripts render as one timed line
per ASR segment (`[51:20] …`, diarized `[51:20] [Alice]: …`), and the embedding
chunker segments them at fused topic boundaries — bge similarity valleys plus
scene-change, speaker-turn, and OCR-change events from the persisted scene
frames. A transcript match then surfaces `transcript_match_at` on the hit with
the nearest scene frame attached. Pure measurement, no LLM, no new dependency;
gate off is byte-identical. The service's writers and the store's vector drain
have a fixed memory budget: they score a long transcript in batches. One with too
many lines, or too much text in them, to fit even so is not found by meaning; its
words still find it. The worker re-embeds a video's sidecar once after its frame
OCRs so segments see all signals (bounded, off the request path).
Upgrade existing recordings with `evermatter backfill-media --retime` (opt-in —
re-runs ASR; combine with `--rediarize` to gain both markers in one pass).

**Install:** `uv sync --extra media --extra diarization`, then build the isolated
sidecar with `pwsh -File scripts/setup-diarizer.ps1 -Prewarm` on Windows or
`sh scripts/setup-diarizer.sh --prewarm` on Linux/macOS. On a managed service, run
`<active release python> -m evermatter.diarizer_sidecar --prewarm` once, with the
service's `EVERMATTER_STATE_ROOT` when its unit sets one. The sidecar
venv lives under the machine-local state root, keyed by the sidecar's lock, so a
release switch keeps it. `scripts/upgrade.sh` builds a new one after a switch to a
release that changes the lock, while `EVERMATTER_DIARIZE` is on.

Named-speaker diarization's ECAPA voice embedder (`diarization` extra) runs on
torch and follows the same precedent: it defaults to **CPU when ASR is active** (and
to CPU on Apple Silicon for cross-machine voiceprint parity), with a
`EVERMATTER_VOICE_DEVICE=cuda`/`mps`/`cpu` override. Enroll voices with
`evermatter enroll-speaker --name <name> [--self] <sample.wav>` (profiles live in a local
`.voice_profiles.json` beside the embedding sidecar; `list-speakers` / `remove-speaker`
manage them). To keep a voice from a recording that is already a Source, run
`evermatter enroll-speaker --name <name> --recording <vault path> --label "Speaker A"`: it shows
the label's lines, asks, and only then reads the audio; `--cloud --page-file <page>` reads the
original through the signed-in Cloud download and deletes the copy, and reads the part pages of a
long transcript from beside the saved page. The terminal Home does the
same from its `v` key. An extraction of merged turns has no times: process the recording again
with speaker labels first. With ≥1 profile enrolled and `EVERMATTER_DIARIZE` set, matched clusters render
as `[<name>]: …`; unknown voices stay anonymous. The ECAPA checkpoint
(`speechbrain/spkrec-ecapa-voxceleb`, override `EVERMATTER_VOICE_EMBED_MODEL`) is gated like
pyannote's — set `HUGGINGFACE_TOKEN`. Every attribution threshold lives in the speaker policy
(`speech.speaker_policy` in `media_models.json`), with its source line and the reason for each product
choice. `EVERMATTER_VOICE_MARGIN`, `EVERMATTER_VOICE_MERGE_THRESHOLD`, `EVERMATTER_VOICE_CONFIDENT_DELTA`
and `EVERMATTER_VOICE_REL_GAP` still override the policy's values. A profile's own threshold, set with
`enroll-speaker --threshold`, overrides the policy's floor for that profile only. Per-turn matching and
the multi-centroid join stay off until the policy holds calibrated values for them. The whole path is
default-off + soft-fail: with no profiles or the dep absent it degrades to today's anonymous
`[Speaker A]: …` output.

A transcribed line splits at the turn edges when another speaker holds at least the policy's
`min_split_seconds` of it. Each part takes the words timed inside it, or its audio decoded again alone. A
line whose part gives no text, or whose parts lack a word of it, stays whole. The sidecar counts both in `asr_lines_split` and
`asr_lines_left_whole`. Voice prints stay off until the owner runs `evermatter voice-prints on` at a terminal
and types its confirmation. While prints are on and the policy holds the join values, a recording keeps the
prints of the voices that no profile matched. A voice heard in the policy's `recurring_after` recordings
raises a `recurring_unknown_voice` review item. `evermatter enroll-speaker --name <name> --voice <voice id>`
keeps that voice as a profile and relabels its lines. `evermatter voice-prints off` deletes every print. A
Cloud or hosted deployment stores no print. The vault's `speech-terms` vocabulary lists the names that its
recordings use. A page read, a search and a video window carry them in `speech_terms`, so the reading agent spells each name
as listed.

## Revoke access

Pick the strongest option that fits the situation:

| Situation | Action |
|---|---|
| Suspect the GitHub OAuth grant is compromised | Revoke at <https://github.com/settings/applications> → find the app you named at setup (`Evermatter` by default; `exomem` if you created it earlier) → Revoke. claude.ai's token dies on the next call (the verifier hits `api.github.com/user` per request). |
| Suspect the GitHub OAuth App secret leaked | Rotate the secret at <https://github.com/settings/developers> → your OAuth App (`Evermatter` by default; `exomem` if you created it earlier) → "Generate a new client secret". Update `GITHUB_CLIENT_SECRET` in `.env`, restart the service. |
| Want to disconnect just claude.ai | Delete the connector in claude.ai → Settings → Connectors. |
| Want to take the endpoint offline entirely | `tailscale funnel --https=443 off` (or stop the Cloudflare tunnel). The endpoint becomes unreachable from the public internet. |
| Want to stop the service but leave the public URL configured | Stop the service (e.g. elevated `Start-Process -Verb RunAs -Wait sc.exe -ArgumentList 'stop','evermatter'`; `exomem` on an install that has not moved). The tunnel stays up but proxies to nothing. |
| Want a clean uninstall | Stop + remove service, turn off the tunnel/Funnel, delete the connector in claude.ai, delete the GitHub OAuth App. |

### The remote owner binding

`EVERMATTER_OWNER_OAUTH_SUBJECT=github:<numeric id>` in the service environment
makes remote sign-ins by that GitHub account act as the owner, labelled remote
(`principal_kind: owner-oauth` in the call ledger, with the remote caller hash).
Unset, the remote sign-in is a separate non-owner principal, as before. The
value must equal `EVERMATTER_GITHUB_USER_ID`: `github:` then ASCII digits, no
leading zero. Anything else is treated as unset, and
`evermatter doctor --profile remote` reports it as `malformed` or `mismatch`. It is
read only from the process environment (`service.env`, or the working
directory's `.env`), never from the vault, and a hosted cell clears it. The
service refuses to load a `.env` that is in, or resolves into, a vault and logs
`event=dotenv_refused` naming the file and the remedy: move the `.env` out of the
vault, or put the settings in `service.env`. If that file held required settings,
startup then stops on the missing one.

Enable it with one line and a restart. Before enabling, read doctor's
`governance.remote_owner_former_audience`: policy rules and grants that name the
remote connector's former `principal:` audience stop applying to it. Nothing is
migrated; removing the line and restarting restores the former audience and its
state.

On an HA pair, set the same line on every replica; otherwise the audience flips
with the replica that answers.

The `evermatter auth` commands below need the service's settings. If those are in a `.env`,
run the commands in its folder. An `evermatter` that you installed reads that file only when
you name the folder first. Every line of the file then counts, so name only a folder of
your own:

```bash
export EVERMATTER_FOLDER_ENV="$PWD"
```

```powershell
$env:EVERMATTER_FOLDER_ENV = $PWD.Path
```

| Situation | Action |
|---|---|
| A remote token may be stolen | `evermatter auth revoke -- SESSION_ID` for one session (`evermatter auth sessions` lists them, marking the owner-equivalent ones), or `evermatter auth revoke --all`. Put any options before `--`: an opaque session ID can begin with a hyphen. To drop owner power only, without signing anyone out, remove `EVERMATTER_OWNER_OAUTH_SUBJECT` and restart; this works even while an HA coordinator is down. |
| The GitHub account is taken over, or you move to another account | Set `EVERMATTER_GITHUB_USER_ID` and `EVERMATTER_GITHUB_USERNAME` to the new account, and set `EVERMATTER_OWNER_OAUTH_SUBJECT` to its id (or remove it), restart, and **always** run `evermatter auth revoke --all`. Changing the allowed account only suspends the former account's sessions: they would come back, with owner power if the binding names that account again, the moment it is re-allowed. `revoke --all` ends them for good; every client then signs in once more. |

### Same-machine clients: the local listener

On a managed Linux/WSL install, both Cloudflare tunnels deliver public traffic
to the public listener on `127.0.0.1:8765`, so a loopback address does not mean
a local caller. Same-machine clients get their own door instead: a second
listener, on `127.0.0.1` only, that accepts nothing but per-client local tokens.

It is off by default. Turn it on with one line in `service.env` and a restart of
the service unit (the supervisor itself, not just an upgrade handoff):

```bash
EVERMATTER_LOCAL_PORT=8764
```

`python -m evermatter.service_upgrade --runtime-dir <runtime dir> --status` then
reports `local_port`. A malformed value, the public
port, or a port already in use leaves the local listener closed with a logged
reason; the public listener is never affected. Both listeners share one ingress,
so an upgrade pauses and drains them together.

The local listener refuses, before anything reaches the worker, any request
that came through Cloudflare (`cf-ray` or `cf-connecting-ip`), any request with
an `Origin` header, any `Host` other than literal `127.0.0.1` or `[::1]` (not
`localhost`), and every path except `/mcp`, `/api/*`, `/upload`, `/upload/sessions*`
and `/health*`.
It accepts only local tokens: an OAuth session, the REST key and the upload
token are all refused there, and a local token is refused on the public path.

Issue one token per client, into a new file that only you can read:

```bash
evermatter auth issue-local --client home --output ~/.config/evermatter/home.token
```

The command needs the same environment as `evermatter auth sessions`
(`EVERMATTER_JWT_SIGNING_KEY`, `EVERMATTER_GITHUB_USER_ID` and `EVERMATTER_GITHUB_USERNAME`)
and prints only the session id. Every `evermatter auth` command finds the local
session store through `FASTMCP_HOME` in its environment (an empty one counts as unset) or in the file that
its `FASTMCP_ENV_FILE` names, else in `service.env`, and never through a `.env` in the folder it runs in. From such a `.env`, when it
[may read it](#whose-env-is-read), it takes only `EVERMATTER_*` settings (or their older names), and it ignores
`EVERMATTER_SERVICE_ENV` and `EVERMATTER_CLOUD_CELL` there. `issue-local` and `revoke` stop with exit code 2,
before they write anything, when:

- that `.env` sets a `FASTMCP_HOME` other than the store in force;
- that `.env` does not count, and it names another shared storage, or its line for
  either store needs a `${NAME}` from the environment that is not a home folder such as `${HOME}`;
- `service.env` cannot be read, or sets `FASTMCP_ENV_FILE` without `FASTMCP_HOME`, a `FASTMCP_HOME` that is
  not a full path, or shared storage, or sets either in a line that the service reads differently (one with `export`,
  a `${NAME}` or a note after the value), or `EVERMATTER_SERVICE_ENV` names a missing file, and
  the environment sets neither `FASTMCP_HOME` nor shared storage.

`sessions` prints a warning in these cases and goes on. Every one of the three
stops when that `.env` picks another shared storage (`EVERMATTER_OAUTH_STORAGE_URL` and its
namespace) than the environment does, for a signing key or a storage token that only the
environment sets. Set them all in one place.

Local tokens do not expire. `evermatter auth sessions` lists them with `ingress: local`; `evermatter auth revoke -- SESSION_ID`
ends one, and exits with code 1 when the store holds no such session.
`evermatter auth revoke --all` ends them with every other session, and names the
store it acted on. When that store holds no record of the signing key, no session
ends and the exit code is 1: check the key, and which store the service uses.
When that record is damaged, no session ends either, and the message names the
record to delete.
A request with a local token acts as the owner and is recorded as
`principal_kind: owner-local`; access log lines carry `ingress=local` and the
client label, never the token. Tokens give attribution and revocation, not
isolation: any process running as your user that can read the file can use it.
A token that nobody revokes stays valid until someone does. The command does
not check who runs it: any process that runs as your user and can read the
service configuration can issue, list and revoke local tokens.

An agent that needs a token, for `evermatter attach` or to redeem a held upload,
needs the same command. Issuing needs `EVERMATTER_JWT_SIGNING_KEY`, which can
forge any owner session, so give the agent a wrapper instead of the key. The
wrapper:

- keeps the signing key out of the agent's environment, so it never reaches the agent's context, transcript or child processes; the agent can still read the service configuration;
- passes a neutral task id as the client label, never a description that
  could name a person or client, because the label reaches every access log
  line;
- logs each session id;
- revokes the token with `evermatter auth revoke -- SESSION_ID` when the task
  ends.

A refusal that a wrapper makes, such as for a caller of another tenant or for
an output path inside a git work tree, guards against mistakes. It is not a
security boundary, because any process of your user can read the service
configuration and run the command directly. To keep an excluded tenant away
from this owner's memory, use a separate OS user or machine.
`evermatter auth revoke` does not check who issued a session. `--all` ends every
session of the store it names, remote ones included. Nothing enforces who runs it, so a wrapper for
agents should never offer `--all`; leave it to the operator.

A client then points at `http://127.0.0.1:8764/mcp` with
`Authorization: Bearer <token file contents>`. Three helpers use the token file:

- The retrieve hook's REST rung tries the local listener first when
  `EVERMATTER_LOCAL_TOKEN_FILE` names the file and `EVERMATTER_LOCAL_PORT` is set (in the
  hook's environment or `service.env`). For one release it still falls back to
  the key it lifts from `service.env` when the local request fails.
- `evermatter agenda` prints the owner's whole agenda as one JSON object, for
  a script: every open item by part, exact counts, and what the service could
  not check. It reads `EVERMATTER_LOCAL_PORT` from its environment or
  `service.env`. It opens no vault. `--deadline SECONDS` ends the call sooner;
  the default and the maximum is 18 seconds.
  - With `EVERMATTER_LOCAL_TOKEN_FILE` set, the command sends that token.
  - Without it, a script needs no token file. The command opens its own local
    session for the one call, labelled `agenda-read`, through the same
    authority as `evermatter auth issue-local`. The session expires 15 seconds
    after the call's deadline. The command ends it after the answer, and keeps
    its token in memory only.
  - The command reads the session settings (`EVERMATTER_JWT_SIGNING_KEY`,
    `EVERMATTER_GITHUB_USER_ID`, `EVERMATTER_GITHUB_USERNAME` and any shared
    session storage) from its environment, else from `service.env`. So it runs
    as the service's user: unless `service.env` names shared session storage,
    another user keeps its own session store, so the service refuses its
    session even when that user can read `service.env`.
  - The command reads no `.env` in the folder it runs in, unless `FASTMCP_ENV_FILE` in the
    environment names that file. If the service
    takes `FASTMCP_HOME` from such a file, export the same value for the command,
    or give the file's full path in an exported `FASTMCP_ENV_FILE`. A file inside a
    vault is not read.
  - The signing key can forge any owner session. Use the command's own
    session only for a script that runs as the service's user. Give a script
    under another user, or in a sandbox, a token file instead, never the key.
  - When the command cannot open its session, it answers
    `LOCAL_SESSION_UNAVAILABLE`, names what failed, and tells you to set a
    token file or run it as the service's user. When it
    cannot end the session, it keeps the answer and adds
    `diagnostics.local_session` with the session id; the session still
    expires by itself.
  - When the service refuses the command's own session, it answers
    `LOCAL_SERVICE_REFUSED` with cause `session_settings_differ`. Unset any
    session setting your environment exports, since it overrides
    `service.env`; restart the service if `service.env` changed after it
    started; or run the command as the service's user.
  - Each call revokes and deletes its session after the answer, and removes
    up to three ended sessions that killed runs left. So repeated calls
    leave no records behind.
  - The whole call, the session's setup and cleanup included, ends by the
    deadline while the session store answers. A session store that stops
    answering, such as one on a hung mount, holds the command, and nothing
    prints until it answers. Any unexpected failure prints one JSON error envelope with
    `AGENDA_READ_FAILED`, never a traceback.
- `evermatter attach <file> --scope <scope> --category <category>` sends a file's
  bytes to the local `/upload` and prints the handle the service returns. It
  reads `EVERMATTER_LOCAL_TOKEN_FILE` and `EVERMATTER_LOCAL_PORT`, or `--token-file` and
  `--port`. Without `--scope` and `--category` the service holds the bytes
  outside the vault and prints a `file` handle for `save_evidence` (or,
  with `--lane source`, `save_source`). A held handle is redeemable once,
  within an hour, and only by a request using the same local token, so point
  the client's MCP connection at the local listener with that token.
  `--raw-protection` keeps a directly preserved original owner-only until you
  release the whole artifact; a held file takes that choice when its command
  redeems it. A direct preserve on the local listener never crosses the proxy
  edge, so its cap is `EVERMATTER_LOCAL_UPLOAD_MAX_BYTES` (default 1 GiB, and at most
  `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`), not the
  public `EVERMATTER_UPLOAD_MAX_BYTES` (default 100 MB, Cloudflare's edge cap). A held
  file stays within what `save_evidence` can fetch, which on this server is
  the session maximum below. The held files of one local session together stay
  within that same cap, so one file of the largest size always fits. The
  listener refuses a hold that does not fit in free disk with
  `HELD_UPLOAD_NO_SPACE`.
- For direct audio or video preservation, `evermatter attach --diarize` requests
  speaker labels and `--no-diarize` skips them. The choice also applies to
  resumable uploads. Set `diarize` on the file handle when you redeem a held
  upload. Use `kb process-media --operation reprocess` with `--path` and
  the same flags to change an existing recording's choice. When labels are requested
  and the optional diarizer is unavailable, Evermatter keeps the timed transcript
  and reports that speaker labels are unavailable. Bulk backfill honors each
  saved choice and leaves explicitly queued work to the media worker.
- A remote client with a shell or a networked sandbox imports a folder by
  sending it as one plain or gzip tar or zip: `upload_files(lane="import")`
  returns a one-use upload, and `manage_memory` `imports.file` with its
  `upload` token unpacks it into `_Imports/<id>/` and files it. Evermatter Cloud
  refuses that lane. The unpack streams, refuses links, devices,
  absolute and `..` paths, encrypted entries and more than 65,536 entries, and
  leaves nothing behind when it refuses. `EVERMATTER_IMPORT_MAX_EXPANDED_BYTES`
  (default 512 MiB) caps the bytes that one archive may unpack to; the unpack
  runs inside one MCP request, so lower it on a slow volume, and
  `EVERMATTER_IMPORT_RESERVE_BYTES` (default 256 MiB) is the free space that an
  unpack keeps back. The archive is held for at most an hour and released once
  it is unpacked or refused.
- A file over 64 MiB, a file that the listener refuses as too large, or any
  file with `--resumable` goes through a resumable upload session. The
  listener's cap is in the service's environment, so `evermatter attach` does not
  read it; the listener's refusal tells it to use a session. `evermatter attach`
  keeps the session's address and secret in a private file under your state
  directory. If the upload stops, run the same command again: it continues from
  the last byte that the service holds. After a timed-out part, the command
  reads the accepted offset before sending more bytes and reduces its part size.
  If the service holds every byte but
  cannot preserve them yet, for example because the disk is full, the command
  says so and keeps the session. Run it again to retry the commit without
  sending the bytes again.
- `--archive members` keeps a zip as its members. The service stores each
  distinct member once per Evidence family, owner-only, and writes a manifest
  last, so a later export writes only the members that changed. An archive
  that the family already records answers `already_stored`.

Other clients can use the same sessions at `/upload/sessions` on either
listener through the tus 1.0 protocol, with one addition that a stock tus
client does not make. The client must capture the `Exomem-Upload-Secret`
header that creation returns and send it on every later request; the secret
never goes in a URL. Create a session with the credential that `/upload` takes
on that listener. The credential fixes the lane; metadata cannot change it.
Evidence requires `filename`, `sha256` (of the whole file), `scope` and
`category`. Source requires `filename` and `sha256`; its optional fields are
`title`, `source_kind`, `domain`, `url`, `content_type` and `raw_protection`.
Both lanes accept `diarize` as `true` or `false` for audio and video.
Source uses the canonical Source writer and stores its original beside the
Source page. It does not accept `archive=members`. Evidence also accepts
`raw_protection` and `archive`. One request carries at most 64 MiB, and one session holds at most
`EVERMATTER_UPLOAD_SESSION_MAX_BYTES` (default 10 GiB). A session expires 24 hours
after its last part.

For a large file on the personal HTTP listener, call `upload_files` with the
lane, the file's `expected_sha256`, its exact `size_bytes` and its `filename`.
This works on every lane: `source`, `evidence` with or without a destination,
and `import`. The reply carries `send` with the upload address and the ticket, and no command. The
skill's upload block sends the file, in one request or, above the single-request limit, in parts from a
POSIX shell, such as a chat client's sandbox. Run the block again after an interruption: it reads the
server's offset and goes on from there. When the server refuses a part, the block prints the server's answer
and exits with a non-zero code. For a `source` or `evidence` upload, you can instead save
that reply privately as a handoff file and run
`evermatter attach --handoff-file handoff.json original.bin`, which does the same.
A client that has only a native Windows shell uses `evermatter attach`.
`evermatter attach` refuses an `import` upload; on the server's own machine,
`evermatter import <folder>` copies a folder into the vault instead.
An Evidence or import session, a held Source session and a Source session with
an import identity end as a held file. Its lane's save, or `imports.file`,
redeems it as for a small file. That save copies and hashes the whole file, so
for a large file it can take a while. An Evidence session with a destination saves
the file on arrival, and its `status` step then reads `saved` with the stored
file's hash. While the save waits, for example for disk room, the step reads
`waiting` with the code, the reason and what retries the save. A Source session without a hold returns a Source receipt
after the full hash matches and the Source commits.
It can retrieve the same receipt for 24 hours after settlement. The account
must retain its owner binding and the issuing MCP login must remain active.
Refreshing the access token keeps that login active.
Each receipt read applies the current release policy to the Source and its
original. If the policy withholds either path, the upload keeps its receipt
and reports that it cannot release it.

If creation reports a spent handoff without returning a session, request a
new handoff. A refused creation that does not report `handoff_spent` leaves the
handoff usable. If a known session becomes unavailable, check Source custody
before starting another upload.

Requests within the single-request limit still produce a held file for `save_source`.
Cloud's gateway takes every file in one request, so it keeps its own limit. A
file above `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` is refused before any byte,
and the refusal names that setting.

Three settings bound uploads on a personal server. `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`
(default 10 GiB) is the largest file that one upload may hold, on every route
except an import archive (below). `EVERMATTER_UPLOAD_MAX_BYTES` (default 100 MB) is
the most that one `/upload` request carries; a larger file goes in parts. It never
exceeds the first setting. `EVERMATTER_UPLOAD_EDGE_MAX_BYTES` (default 100 MB,
Cloudflare's edge cap on one request body) is the most that an `upload_files`
ticket sends in one request; a ticket sends a larger file in parts even when the
second setting is higher. Raise the second and third settings only when no proxy
with a smaller body cap sits in front of the listener.

An import archive has a lower bound. `upload_files` with lane `import` refuses an
archive larger than `EVERMATTER_IMPORT_MAX_EXPANDED_BYTES` (default 512 MiB), the
most that one import unpacks, before any byte is sent. A zip member above 2 GiB
is refused when the archive is unpacked.

A Source capability does not grant read access to its destination. If governance
withholds the custody receipt, the session retains the bytes and reports
`SOURCE_OUTCOME_UNKNOWN`. The canonical commit may already exist.
A session opened with an upload token still answers the receipt from the commit
that stores the file; only a later repeat reports the unknown outcome.
Use an authorized reader to inspect custody and use the same command to check
the session's receipt.

The service preserves the file only when its SHA-256 matches. `GET` on the
session returns its state and, after the commit, the receipt. The state
`retryable` means that the service holds every byte but the commit failed for
a reason other than the bytes; the next request on the session retries it.
When the reason is a busy or still-warming vault (`MUTATION_BUSY`,
`COLLECTION_STORE_BUSY` or `MUTATION_WARMING`), the service also retries the
commit itself, after 2 seconds and then after twice the previous wait, up to
60 seconds, until the session expires.

A deployment behind Cloudflare Access must let `HEAD`, `PATCH`, `GET` and
`DELETE` requests to `/upload/sessions/*` through without an Access login.
These requests carry only the session secret. The requests that carry their own
upload credential — `POST /upload` and `POST /upload/sessions` — also pass
without an Access login. A line that an earlier release issued also needs
`GET /upload/sessions/sender` to pass without an Access login on a personal server: it fetches the sender
script from this route, which carries no secret. This release keeps the route and its digest pin for those
lines, and no reply points to them. A follow-up change removes them after every cell runs this release.

On Evermatter Cloud, the gateway serves both the sender route and every session route, and then the cells
move to replies that carry values only. A line issued before a cell moves still works. The upload block needs
curl 7.55.0 or later, for `-H @file`, which keeps the ticket and the session secret out of the command line.

The owner REST key and the static upload token keep working on the public path.
Their use on a Cloudflare-transited request is logged as
`event=owner_credential_transit`, so a later release can refuse them there once
no remote client uses them. It is kept out of `/metrics.json`, which is served
without authentication.

### Resumable uploads from a shell

`transfer_artifact(operation="upload", lane="evidence")` returns a `resumable`
object beside `upload_url`. A Source handoff advertises the same protocol: the
Source writer keeps every original opaque, in every storage authority mode.
Never change the storage authority mode or use Evidence to bypass a Source
refusal.

The handoff supplies `create_url`, `max_part_bytes`, `max_bytes` and the required
metadata keys. The minted token authorizes creation. Later requests carry the
session secret, so an existing upload can outlast that token. On Evermatter
Cloud the gateway relays the same routes for a cell that serves sessions, and
the session secret it returns is longer than a personal server's.

For local Evidence uploads, use the maintained client:

```sh
evermatter attach export.zip --scope Device --category Exports --resumable
```

The client reads its local token and port from the configuration above. It
keeps its session secret in a private file. Run the same command after an
interruption to resume accepted bytes or retry a pending commit. A held file
handle keeps its one-request contract. `--handoff-file` follows its handoff: one
request, or the session steps when the handoff is resumable.

For a remote or Source upload, use a tus client that retains the additional
session-secret header. Follow this sequence:

1. Mint a handoff for the intended lane; expect its supported `resumable` object.
2. Create one session with its token and required metadata; retain the returned address and secret privately.
3. Send bounded parts with the session secret; expect an advancing `Upload-Offset`.
4. After an uncertain part response, read `HEAD` before retrying; expect the service's accepted offset.
5. Resume from that offset with smaller parts; expect previously accepted bytes to remain stored.
6. Read the session until it commits; expect an exact-hash receipt or an explicit pending or failed state.

A lost creation response does not supply a session address. Reconcile that
creation before creating another session. An expired creation token needs a
new token; an existing session continues with its secret. An expired session
answers `UPLOAD_SESSION_EXPIRED` and needs a new session.

`retryable` means that the service still holds the bytes. Retry the same
session; do not create a new identity for an uncertain Source commit.
`SOURCE_OUTCOME_UNKNOWN` also retains the bytes when recovery proves a commit
without recovering its complete receipt. That state needs reconciliation and
does not authorize another Source publication.

Receipt reads use current release policy and a bounded comparison against the
validated lifecycle snapshot. When the marker namespace changes, the server
validates it in the background. The client keeps polling the same session while
the receipt check is pending. The server may withhold identifiers when current
metadata cannot establish release.

A Source receipt preserves the original and its Source page. Its
`semantic_compilation` field remains `unassessed` until an agent compiles the
content into governed knowledge. Media status reports recorded processing and
activity separately. `health_scope="reconciliation"` does not prove active
inference; an unobserved worker remains `activity.state="unknown"`.

## Shared original storage

In shared original storage, an archive keeps the bytes of each original once,
under `_Originals/` in its Knowledge Base. Each filing keeps its own path and
its page, so links, references and grants do not change. Filings with
identical bytes share one copy. Notes, datasets and Trash entries keep
ordinary files.

### Layout and copies

The file `_Originals/format.json` in the Knowledge Base marks an archive that
uses shared storage.
Each shared copy is a file named after the SHA-256 digest of its bytes:
`_Originals/sha256/<first two digest characters>/<digest>.blob`. A filing's
page records its path, digest and size, and the filing has no file at its own
path. Evermatter tools take the filing's path and read the shared copy, so a
preview, download, move or export works as before. A program that reads the
folder directly finds the page but not the original. An archive can hold
ordinary files and shared copies together, for example while a conversion
runs.

Three kinds of copy exist:

- The format marker and each `.blob` file are canonical copies. They are part
  of the archive. Back them up with it, and never edit or delete them by hand.
  A backup without `_Originals/` loses the bytes of every shared original.
- Evermatter writes a staging copy under `_Originals/` while it publishes or
  fetches a shared copy. A staging copy is not part of the archive, and
  exports leave it out.
- A backup copy is an export or another copy of the archive. A whole-archive
  export carries the canonical copies as they are. A compatibility export
  carries an ordinary file at each filing's path instead.

### Uploads and what they reveal

Shared storage does not change what an upload costs or what its answer says:

- Evermatter charges every upload in full. It stages and verifies all the bytes
  of a new filing before it looks for a shared copy, so the allowance and the
  upload session's limit count the whole file, also when an identical
  original is already stored.
- An upload tells a caller nothing about filings that the caller cannot see.
  The answer names no other filing and reports no saved bytes. It also does
  not say that a shared copy already existed. An upload of bytes that the
  caller can already see gets the same "already stored" answer as before.

This is not a promise that storage use reveals nothing. Shared storage saves
real space, so free space that you check later can be larger than the sum of
your filings. Cloud offload, which runs in the background, can also show
allowance results after it reuses a stored copy that another filing owns.
Both limits existed before shared storage, and this release does not change
them. An upload can also take a different time when an identical original is
already stored, because Evermatter then checks the stored copy's bytes instead of
writing a new one.

### New archives

A new archive starts in shared storage. `evermatter init`, the setup wizard, the
terminal interface and Cloud cell provisioning record this in the archive's
state when they create it. The first service start with launcher support for
the format then turns on shared storage, before the service serves a request.
A standalone server, including a Cloud cell, is its own launcher, so its first
start turns it on. A managed worker gets that support from its launcher.

A managed service whose launcher predates shared storage keeps a new archive
in ordinary storage and keeps the record for a later start. Its startup log
and the `original_storage` block of `/health/ready` name the fix: update the
launcher, as
[A supervisor older than the vault's state](managed-service-upgrades.md#a-supervisor-older-than-the-vaults-state)
describes, then restart the service. `evermatter init` and the setup wizard print
when shared storage starts. Once shared storage is on, `/health/ready` has no
`original_storage` block, and the file `_Originals/format.json` exists.

Originals filed before shared storage turns on keep their ordinary files, and
the archive holds both kinds. An existing archive never changes its storage
when you upgrade or start a release, and `evermatter init --force` on an existing
archive never changes its storage either.

Once shared storage is on, a release without shared storage refuses the new
archive, as it refuses a converted one. "Downgrade to a release without shared
storage" below gives the way back.

### Convert an existing archive

An existing archive keeps ordinary storage until its owner converts it.
Deployment, startup and upgrades never convert an archive. The conversion is
the `convert-originals` maintenance mode, and only the vault owner can run it.
It runs as a maintenance job on the running service.

Before you convert:

- The service needs launcher support. On a managed service whose launcher
  predates shared storage, the preview's job ends `failed` with the error
  code `ORIGINAL_POOL_LIFECYCLE_REQUIRED`. Update the launcher first, as
  [A supervisor older than the vault's state](managed-service-upgrades.md#a-supervisor-older-than-the-vaults-state)
  describes.
- Keep a backup from before the conversion if you may need an older release.
  An older release refuses a converted archive, and the conversion has no
  in-place undo. A compatibility export, described below, gives an older
  release an ordinary copy of the converted archive.
- Keep free space for the four largest originals together. The job converts
  four filings per batch, and it copies their bytes into shared storage before
  it removes their ordinary files.

Make these calls from an MCP client that the service signs in as the vault
owner. A local service without OAuth refuses an MCP request over HTTP that
carries no sign-in. On such a service, use a local stdio MCP client, or call
`POST /api/maintain_memory` with the REST key as the bearer token: `mode`
`convert-originals` previews and starts, and `mode` `maintenance-job` reads
the job.

To convert:

1. As the owner, call `inspect_memory` with `operation="maintenance.convert_originals"`.
2. Read the job with `inspect_memory(operation="maintenance.job")` and its `run_id` until the state is `completed`.
3. Check the receipt's `result`: `would_convert`, `already_shared`, `store_bound` and the `unreadable` list.
4. Call `manage_memory` with `operation="maintenance.convert_originals"`, `dry_run=false`, the `plan_id` from the receipt's `result` and a `why`.
5. Read the job until the state is `completed`, `failed`, `cancelled` or `interrupted`.
6. Check `converted`, `skipped_changed` and `kept_pinned` in the receipt's `result`. Expect each original to read the same bytes.

A preview while another maintenance job runs answers `MAINTENANCE_JOB_ACTIVE`.
Read that job until it ends, then preview again.

The job keeps each page byte for byte and keeps current Cloud references. It
starts no offload. An original whose only copy is a stored Cloud version counts
as `store_bound` and needs no move. An `unreadable` original stays as it was,
with the reason.

### Resume a conversion

A run that stops, fails or is cancelled leaves every original readable. Each
original then has an ordinary file, a shared copy, or both. The next run reads
what remains and continues from there.

`skipped_changed` lists originals whose bytes or page changed during the run.
`kept_pinned` lists originals that a reader or a media job held. Such an
original keeps both copies until a later run converts it. To finish them,
preview and start the conversion again. A start with an old `plan_id` starts a
job that ends `failed` with the error code `STALE_MAINTENANCE_PLAN` and moves
nothing. Read that job until it ends, then preview again.

### Export for a release without shared storage

A release without shared storage cannot read a shared copy. A compatibility
export writes a separate archive for such a release, with each original as an
ordinary file at its filing's path. The export reads the source archive and
changes nothing in it. Evermatter 0.182.0 is the declared release without shared
storage: its own restore reads a compatibility export byte for byte.

The export does these things:

- It checks each original against its page's digest and size, and each page
  against the bytes that Evermatter read for it.
- It fetches an original whose only copy is a stored Cloud version from the
  configured store.
- It leaves out `_Originals/`, so the export records no shared-storage
  requirement.
- It removes the retirement record from each Trash entry's metadata, because
  only the source archive can confirm it. Every page keeps its bytes.

The export folder needs free space for the full size of all originals. Filings
that share one copy in the archive each get their own file in the export.

To make a compatibility export:

1. Stop the Evermatter service on every host that serves the archive.
2. Choose an export folder outside the archive, on a volume with enough free space.
3. In the service's environment, run the script below with the Python interpreter of the Evermatter installation.
4. If the script prints a path, keep that archive. Its name is `exomem-compatible-export-<digest>.zip`.
5. If the script prints a code, fix the member that it names, then run step 3 again.

```python
from datetime import datetime, timezone

from evermatter import vault_portability

context = vault_portability.PortabilityContext(
    cell_id="local", vault_id="archive-1", operation_id="compatible-export-1",
    created_at=datetime.now(timezone.utc).isoformat(), operator_authorized=True,
    lifecycle_state="quiesced", routing_stopped=True, active_mutations=0,
    background_writers_stopped=True, reads_allowed=True)
try:
    result = vault_portability.export_compatible_vault(
        "/path/to/vault", "/path/to/export-folder", context=context)
except vault_portability.PortabilityError as error:
    raise SystemExit(f"{error.code} at {error.member or 'the archive'}: {error.reason}")
print(result.archive_path)
```

Replace both paths. `vault_id` names the archive inside the export, and the
restore must give the same value.

A failed export publishes no archive and leaves the source archive unchanged.
It names one of these codes:

- `DIGEST_MISMATCH`: an original differs from its page's digest or size. Do
  not edit a damaged shared copy. Evermatter's background check of stored
  originals restores it from a verified Cloud copy when the store holds one.
  Otherwise, restore `_Originals/` from a backup of the archive.
- `ORIGINAL_UNAVAILABLE`: Evermatter could not read or fetch an original.
- `ORIGINAL_RETIREMENT_UNCONFIRMED`: Evermatter cannot confirm a Trash entry's
  retirement. Empty or restore that Trash entry first.
- `SOURCE_CHANGED_DURING_EXPORT`: the archive changed during the export. Stop
  every writer, then export again.

An original that the configured store cannot return stops the export with a
media-store error, such as `MEDIA_ORIGINAL_UNVERIFIED`, instead of a code above.

### Restore a whole-archive export

A whole-archive export, such as one that
`vault_portability.export_quiesced_vault` writes, carries `_Originals/` as it
is. When the restore of this release or a later one publishes such an
export, it records the
shared-storage requirement in the restored archive's state first. An earlier
release then refuses the restored archive, so it never serves pages without
their originals.

To restore an export:

1. Stop the Evermatter service that will serve the restored archive.
2. Choose a new restore folder whose path does not exist yet.
3. In the service's environment, run the script below with the Python interpreter of the Evermatter installation.
4. If the script prints `published`, point the service at the restore folder, then start it.
5. If the script prints a code, run step 3 again with a new staging folder and a new restore folder.

```python
from datetime import datetime, timezone

from evermatter import vault_portability

context = vault_portability.PortabilityContext(
    cell_id="local", vault_id="archive-1", operation_id="restore-1",
    created_at=datetime.now(timezone.utc).isoformat(), operator_authorized=True,
    lifecycle_state="restore-staging", routing_stopped=True, active_mutations=0,
    background_writers_stopped=True, reads_allowed=True)
try:
    prepared = vault_portability.prepare_restore(
        "/path/to/export.zip", "/path/to/staging-folder", context=context)
    print(vault_portability.publish_prepared_restore(prepared, "/path/to/restore-folder").state)
except vault_portability.PortabilityError as error:
    raise SystemExit(f"{error.code} at {error.member or 'the archive'}: {error.reason}")
```

Replace the three paths, and give the `vault_id` that the export used. The
staging folder must not exist yet either. The restore never writes over an
existing folder.

A refused or failed attempt, such as one that stops with `PUBLICATION_FAILED`,
can leave files in its staging folder and state for its restore folder. A
rerun into either folder refuses, so each rerun needs two new folders.

A copy of the folder made in another way, such as a plain folder copy or a
Cloud import, does not record the requirement. This release records it at the
copy's first service start, before the service serves a request. A managed
service whose launcher predates shared storage refuses to start on such a copy
with `SHARED_ORIGINALS_LAUNCHER_UPDATE_REQUIRED`; update the launcher, then
restart the service. Do not start a release without shared storage on such a
copy, because that release serves the pages without their originals. Make a
compatibility export for that release.

### Downgrade to a release without shared storage

An earlier release refuses an archive that records shared storage, and the
conversion has no in-place undo. An archive or Cloud cell created on this
release or a later one records shared storage at its first service start with
launcher support, as "New archives" describes. This floor then applies to it
without a conversion. An archive or cell created earlier keeps ordinary
storage through every upgrade until its owner converts it.

The refusal of Evermatter 0.182.0 does not name shared storage. It prints
`the state migration manifest is unreadable or invalid; startup refuses to
guess`, and its `evermatter doctor` advises a repair of the state authority. Do
not follow that advice for an archive that records shared storage.

To recover from that refusal, roll forward to this release or a later one.
To move an archive to an earlier release instead:

1. With the current release, make a compatibility export.
2. With the earlier release, restore the export as "Restore a whole-archive export" describes.
3. Point the earlier release's service at the restored folder, then start it.
4. Download a few originals, and check that each one matches its source.

The earlier release serves every original from an ordinary file. Keep the
shared-storage archive until you no longer need it.

## Deploying a new version

For an opt-in managed Linux/WSL service, `bash scripts/upgrade.sh` stages a new
worker environment and replaces the worker while the public endpoint stays up.
The supervisor's interpreter stays fixed; the private managed status command
identifies the active worker release. Follow the
[managed upgrade procedure](managed-service-upgrades.md) for this mode.

**The service interpreter is the source of truth — not the checkout you are standing in.**
A service can run from a standalone venv while its `AppDirectory` points at a checkout, so
the checkout looks authoritative and is not. When that happens, `uv sync` in the checkout
changes nothing the service runs and `/health` keeps reporting the old version through any
number of clean restarts.

Ask the running server where it came from:

```bash
curl -s http://127.0.0.1:8765/health
```

```json
{"status": "ok", "service": "evermatter", "version": "0.25.5",
 "install_source": "wheel", "revision": null,
 "torch": "2.13.0", "accelerated": false, "extras": ["embeddings", "media"]}
```

`install_source` is the field that matters. `wheel` with a null `revision` means the server
is **not** running a local checkout — upgrade the venv directly. `editable` reports the git
`revision` it is serving. For local CLI/service release, profile, route, and
interpreter identity, run `evermatter --version --json` (or `evermatter install-info`);
`/health` withholds local paths because it is unauthenticated and publicly
reachable. A false `version_match` means the shell command and managed service
are split and should be reconciled before treating the upgrade as complete.

The scripted path resolves the interpreter from NSSM, gates on `doctor` and accelerator
capability, restarts, and verifies the running version:

```powershell
pwsh -File scripts/deploy.ps1 -Version 0.25.5
```

It fails rather than reporting success if the running server does not serve the requested
version after restart.

### The CUDA pin does not survive a PyPI upgrade

`[tool.uv.sources]` pins torch to the `pytorch-cu132` index, but that is **repo
configuration, not wheel metadata** — it does not travel with the published `evermatter` wheel.
Upgrading a PyPI-backed venv with `uv pip install` therefore resolves torch from default
PyPI, which on Windows is CPU-only, silently replacing `2.12.0+cu132` with a bare `2.13.0`.

`deploy.ps1` treats that as a hard failure. On a genuinely CPU-only host, pass
`-AllowCpuTorch`. To restore the pinned wheel:

```powershell
uv pip install --python <service venv python> --index-url https://download.pytorch.org/whl/cu132 --upgrade torch
```

Note the difference in meaning between the two signals: `/health` reports **which wheel is
installed** (a deploy property, read from metadata without importing torch), while `doctor`
reports **whether a GPU is usable right now**. Conflating them is what let this regression
hide as one advisory line among passing checks.

## Restarting the service

Remote Streamable HTTP runs statelessly: authenticated tool calls do not rely
on a process-local `Mcp-Session-Id`. A service restart or active/passive route
change therefore cannot strand a transport session on the old process. OAuth
is still enforced on every request; a genuinely expired, revoked, or invalid
credential still requires authorization, but a normal restart does not.

**Linux:** `bash scripts/restart.sh` runs `systemctl --user restart`. It truncates `logs/exomem.log` and tails it
(a repo-mode/dev install; a packaged install's `exomem.log` lives under its
resolved log directory instead — see § Logs below).

**Windows:** `install-service.ps1` grants your user account start/stop rights on
the service, so day-to-day restarts don't need UAC:

```powershell
sc.exe stop evermatter
sc.exe start evermatter
$logDir = ((evermatter doctor --json | ConvertFrom-Json).checks | Where-Object { $_.id -eq 'observability' }).details.log_dir
Get-Content "$logDir\exomem.log" -Tail 6
```

(On an install that has not moved, the service is named `exomem`: use that name in the `sc.exe` commands here.
`install-service.ps1` pins `EVERMATTER_LOG_DIR` — `%ProgramData%\exomem\logs` by
default — into the service's environment for a `-Release` install, so its
`exomem.log` is NOT under the repo checkout's `logs\` folder. `evermatter doctor`
reports the resolved path directly, which the command above reads rather than
hardcoding it, so it stays correct whether the box uses the default or an
operator-pinned override.)

If you skipped the grant (or installed from an older version of the script),
re-run the install script — it's idempotent and will only add the ACE if it's
missing.

On a box still running the pre-rename `kb-mcp` service, `scripts/restart.ps1`
auto-falls back to that name; use `sc.exe stop/start kb-mcp` for the manual form,
and see [Renaming an existing `kb-mcp` service](#renaming-an-existing-kb-mcp-service)
to migrate it to `evermatter`.

For a stuck restart (orphan python processes holding port 8765), force-clean:

```powershell
sc.exe stop evermatter
Get-Process python -ErrorAction SilentlyContinue | Stop-Process -Force
sc.exe start evermatter
```

## Logs

- `exomem.log` — application log (rotated in-process, 5 MB × 5 files; same on
  every platform), under the **resolved log directory**
  (`logging_config.resolve_log_dir()`, see `docs/observability.md`): the repo
  `logs/` folder for a repo-mode/dev checkout, or the pinned/per-platform
  location (`%ProgramData%\evermatter\logs` by default on a Windows
  `-Release`/service install, or `%ProgramData%\exomem\logs` on an install that has not moved) otherwise. `evermatter doctor --json` always reports
  the actual resolved path under the `observability` check's `log_dir` detail
  — read it from there rather than assuming `logs/exomem.log`.
- `logs/service.out.log`, `logs/service.err.log` — service stdout/stderr,
  always under the checkout's own `logs/` folder regardless of profile or
  `EVERMATTER_LOG_DIR` (NSSM's `AppStdout`/`AppStderr` redirect targets, set by
  `install-service.ps1` relative to the checkout it was run from — a separate
  concern from the app's own structured logging). On Windows NSSM writes and
  rotates these; launchd/systemd write them but do **not** rotate them (the
  app's own `exomem.log` is the durable, self-rotating record). On Linux,
  `journalctl --user -u evermatter` (`exomem` on an install that has not moved) is the primary stdout/stderr view.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| claude.ai "Couldn't reach the MCP server" during connector add | OAuth discovery failed | `curl.exe -i https://<your-host>/.well-known/oauth-authorization-server` should return JSON (or run `evermatter doctor --profile remote --probe`, which checks this plus the bare well-known path). If 404, the OAuthProxy isn't mounted — most likely `EVERMATTER_BASE_URL` has a trailing slash or includes `/mcp`. |
| GitHub redirects to "The redirect_uri MUST match…" error | OAuth App callback URL mismatch | At github.com/settings/developers → your OAuth App (`Evermatter` by default; `exomem` if created earlier), set the callback to exactly `https://<your-host>/auth/callback` (no trailing slash). |
| GitHub: "The redirect_uri is not associated with this application" on a *second* machine | Reused another host's OAuth App client ID/secret (the app's one callback points at the other host) | Create a per-host OAuth App with callback `https://<this-host>.example.com/auth/callback`, put its client ID/secret in this `.env`, restart the service. See § Deploying on a second machine. |
| claude.ai connector connects but every tool call returns 401 | Wrong GitHub user | `EVERMATTER_GITHUB_USERNAME` must equal the login of the GitHub account you authorized with. Check the Evermatter log for `rejecting token for github login=...`. |
| Existing client receives one `401 invalid_token` after the durable-session cutover | Legacy FastMCP reference JWT is intentionally not dual-read | Complete one final login without deleting or changing the connector URL. If a durable session later gets 401, inspect it with `evermatter auth sessions`. |
| Authenticated tools return `503` without `WWW-Authenticate` | Authoritative session storage is unavailable or corrupt | Repair the coordinator/network/storage path. Do not reauthorize: a fresh login uses the same unavailable authority. |
| claude.ai shows "connector failed" | service down (host asleep, service stopped, crash loop) | Check the service status; tail `logs/service.err.log` and `exomem.log` (see § Logs for its resolved path — not always under `logs/`). Multiple startup banners within seconds = orphan python processes — kill them and force-restart. |
| Edits to `.env` not picked up | service didn't restart | Restart the service (elevated on Windows). Confirm the python process restarted. |
| 404 / Funnel "no service" | Tunnel disabled or pointing at the wrong port | `tailscale funnel status` (or check `cloudflared`); re-run the tunnel command from step 2. |
| `KB vault not found` on startup | vault path moved or `EVERMATTER_VAULT_PATH` wrong | set `EVERMATTER_VAULT_PATH` to the absolute vault root in `.env`. |
| Schema parse error on startup | `_Schema/references/page-types.md` source section shape changed | diff against the version that was working; the parser is conservative on purpose. |
| Connector setup stalls mid-burst behind ngrok | Free-tier rate limit (120 req/min) | Check the ngrok agent console for `429`s. Wait and retry, or upgrade / switch to Cloudflare Tunnel. |
| OAuth redirect hangs the first time behind ngrok free | The one-time browser interstitial | Open the public URL once in a browser and click through the interstitial; it does not recur. |
| `add` fails with `INVALID_SOURCE` | missing required field (url for article/paper/video; non-empty content/title) | the error payload names the missing field; fix and retry. |

## Out of scope

The remote tier is intentionally minimal. Not included:

- Auth layers beyond single-user GitHub OAuth (no mTLS, IP allowlist, multi-user
  RBAC).
- Web UI.
- Highly available coordinator hosting (the bundled SQLite coordinator is a
  strongly consistent single-node reference).
- Compiled-note creation from mobile (`add` only captures raw sources;
  compilation stays a desk-side / Claude Code flow).
