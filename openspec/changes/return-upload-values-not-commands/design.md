## Context

An upload reply today tells the agent to run text. The text takes four forms.

- The save reply's `send.shell` fetches a sender script from `GET /upload/sessions/sender`, checks its SHA-256 and runs it. A Cloud cell without sessions returns an inline line instead.
- `upload_files` returns `shell` lines for its open, send and check steps, a batch `shell` and `cli`, and a `recipe` link.
- The Cloud download reply returns `next_step`, and the image-view error names a command.
- The gateway's import reply returns an unpinned `uvx` argument list.

Tool descriptions and the skill scaffold tell the agent to run that text "exactly as given". Both directory reviews refused this pattern, because a server decides at run time what the agent executes.

The surface the fix must keep working is already in place. A personal server and a Cloud cell serve tus 1.0.0 sessions (`upload_sessions.py`). A save-bound ticket opens a session and saves on arrival (`keep-a-sandbox-file-in-one-step`). The gateway relays sessions to a cell (`add-cloud-upload-sessions`). The wire constants sit in `infra/contracts/cloud-upload-sessions-v1.json`.

Closest existing tools. `evermatter attach` already speaks the same protocol, but a sandbox does not have the package and the listed Claude edition cannot ship a script file. A tus client library needs an install, which the directory reviews refuse for the same reason. The gap is a client that needs only `sh` and `curl` and ships as skill text. Its added upkeep is one block of about 1 KB whose constants are generated.

## Goals

- The first path is simple for the agent: one tool call, one fixed block, one printed outcome.
- The person sees only the outcome. Steps, tickets, hashes and offsets stay out of what the agent says.
- No reply from the server contains text that the agent runs.
- One client serves every file size and resumes after a cut.

## Decisions

### D1. Data-only replies

Every upload, download and import reply returns values and never a command or script text. This covers:

- `save_source` and `save_evidence` with `upload`;
- `upload_files` and its batch form;
- `transfer_artifact` with operation `upload`;
- the Cloud download reply's `next_step`;
- the image-view error;
- the gateway's import reply, and the export view's `download` argument list.

An upload returns `send = {url, ticket, path, part_bytes}`, plus `page` where the lane has a send page. `url` is the session creation URL. `path` is the absolute path the caller declared. `part_bytes` is the part size the server accepts.

No `shell`, `cli`, `argv`, `run` or `recipe` field remains at any depth. The instruction text that `run` carried moves into the tool description and the skill, which the plugin ships and the review can read. Reason: a reviewer can read text that ships in the package. It cannot read text that a server returns later.

The reply keeps its leading `outcome` sentence and its marked diagnostics part. A batch reply carries one `send` object for each item.

### D2. One client, inside the package

The skill package holds one fixed client. It is about 1 KB of POSIX `sh` and `curl`, within a budget of 1,200 characters. It takes the four `send` values as arguments. It does these steps:

1. It hashes the file with `sha256sum` or `shasum`.
2. It looks for a record in a private folder named from the SHA-256 of the ticket. The record holds the session location, the session secret, the file's size and its digest.
3. With no record, it creates a session. The create call carries the ticket, the file's length and its digest. With a record, it checks that the file still has the recorded digest, then reads the session's offset.
4. It patches parts of `part_bytes` from the server's offset until the last part lands.
5. It reads the session's state and prints the reply's `outcome`. It exits 0 only when the state says the file is saved.

One path serves every size. There is no one-request branch, no sender fetch and no digest pin. A rerun resumes. A session lives 24 hours (`upload_sessions.py`) and the ticket lives 900 seconds, so a rerun after the ticket expired needs no ticket: the record holds the session secret.

The listed Claude edition admits only `.md`, `.txt`, `.json`, `.yaml` and image files (`cloud_plugins.py`). The block therefore lives in skill text. A packaged script file would fit only the editions that already ship scripts, and would leave the listed edition with a second path.

Packaging fills the block's protocol constants from `upload_sessions.py`: the tus version, the header names, the metadata keys and the state header. Each constant lives once. Reason: a hand-kept copy drifts, and the top check in task 7.1 catches only the drift that breaks a send.

Reuse of the block's source: it lives in one scaffold reference file. Packaging copies it into every edition. The block is a closed protocol, not a vocabulary, so it adds no C4 or C6 debt.

### D3. Retire the sender

These are retired:

- `src/evermatter/upload_sender.sh`;
- the cell's route `GET /upload/sessions/sender` and the gateway's relay of it;
- the digest pin the served line carried;
- `sender` in `infra/contracts/cloud-upload-sessions-v1.json` and in the gateway's copy;
- the `upload-sender` proof purpose;
- `render_sender`, the line builders and the `shell` steps.

Reason: nothing fetches the sender once replies carry values. A route nobody calls is surface that a reviewer can still read as "serves a script".

### D4. Cells with sessions off

A Cloud cell with sessions off refuses `upload` when it issues the reply. The refusal carries an `outcome` that says the cell cannot take a file upload yet. It issues no ticket. There is no second client path.

Reason: the inline one-request line was a second client. Keeping it would keep the second text the agent runs. The cost is that a cell without sessions loses the one-step path for files that fit one request until sessions are on for it. The agent still keeps such a file through `files`. Task 8.1 reads which cells serve sessions before the release, so the release names the cells that lose the path.

### D5. Pinned commands

Cloud downloads and imports name a pinned `uvx evermatter@<exomem-release>` command in skill text. The server never returns it. Packaging fills `<exomem-release>` from `package_skills.release_version()`. The download reply returns the file's `path` as a value, and the image-view error says that images are not shown here and carries the `path`. The skill names the command that downloads a path.

Reason: a pinned version in a shipped file is a fixed command from the package. A floating `uvx evermatter` resolves a mutable source at run time. The existing install lint already admits the pinned spelling.

### D6. Rollout order

1. The gateway serves both routes: the sender route that older cells still use, and every session route.
2. Cells move to data-only replies. The cell's own sender route goes in the same release, because a line issued before the move lives 900 seconds at most. The person asks again, and the new reply works.
3. The gateway drops its sender relay after every cell has moved.

An older skill finds no `send.shell` in a new reply. The tool description, which the server serves, says to update the plugin. A new skill that meets an older cell finds `send` without a `ticket`, and the skill tells the person that the server needs an update. No step needs both sides to move at once.

### D7. Deferred: a page that sends in parts

A browser page that sends in parts serves clients with no shell. It is the next batch. It spans another repository and would miss the release date. Until it ships, a client with no shell keeps `files` and `page` as today. A Cloud client with no shell and no file handle has no route for a file above the one-request cap. That gap is old, and this change does not widen it.

## Rulings of this change

The maintainer can contest each ruling. Each follows from D1-D7.

### R1. Every ticket opens a session, also for a restricted login

A session opens today only for the owner's unrestricted login, because a commit that runs after its request needs that authority. With one path for every size, a login that is not the owner's would lose uploads that it makes today within one request. The session route therefore admits a restricted login's ticket when the declared length is within one request's cap, and it keeps the typed refusal above that cap. The authority of such a session comes from the request that sends its last part. Task 2.2 shows that a restricted login cannot reach a path or a size that it cannot reach today. This touches isolation, so the batch review is full.

### R2. No lock in the block

The block takes no lock. A second run at the same offset meets the session's own offset check: the server refuses a part at a stale offset, and the block reads the offset again. The lock folder and its stale-lock takeover cost most of the 1,200-character budget. Reason: the server already serializes a session.

### R3. The gateway's own refusals carry `outcome`

The block prints one sentence from every reply. The gateway's own refusals therefore carry a JSON body that leads with `outcome`. They are a refused ticket, a body too large, too many requests, a cell not ready and a timeout. The sentence table that the Cloud line held moves into the gateway's bodies. Reason: one place holds each sentence, and the block needs no table.

### R4. The contract keeps version 1

Removing `sender` from the contract file does not change a path or header that a client still uses. The gateway and the cell remove it in step 3 of D6, in the same change on both sides.

## Proof plan

The workflow this change alters is "an agent keeps a file from its disk". The one highest-level check is task 7.1. It extracts the block from the built package and runs it with a real `sh` and a real `curl` against a loopback server and a gateway double. It cuts the send, waits past the ticket's expiry and resumes. A reply-shape test (task 7.2) and a real-model run (task 7.3) cover the rest. The real-model run matters because the agent now transcribes the block, and a model can mistranscribe it. The block's sentences and the tool text are model-facing, so the run reuses `benchmarks/membench/outcome/incidents/cases/one-step-upload.json` on the real models.

## Migration

- No stored data changes.
- A ticket that is live at release time still opens a session, because a session accepts any ticket the upload tools issued. A served line issued before the move cannot fetch its sender after the move. It fails with a plain sentence, and a new `upload` call works.
- Skill editions, the zips and the plugin copies are regenerated from the scaffold. Task 6.3 runs the build.
- Release order follows D6. The gateway release comes first.
- Archive order follows the proposal's "Depends on".

## Risks

- **The reviewer may still refuse the block.** The block is code inside the plugin that uses server data, which the reviewer's rule admits (inference, not tested). If Anthropic admits a script file in the listed edition, the block moves to a packaged script and the reply stays the same.
- **A model may mistranscribe the block.** The block is copied from skill text. Task 7.3 measures it. Open question 1 asks whether the reviewer accepts running the block from the skill's `.md` by path, which avoids transcription.
- **Cells with sessions off lose the one-step path.** D4 names the cost. Task 8.1 reads the cell list before release.
- **Scale.** Every file now costs a create, one or more patches and a state read, where a small file cost one request. The gateway's own pool and per-tenant limits already bound session traffic (`add-cloud-upload-sessions`, D7). A small file leaves one session record that expires after 24 hours. No query or list grows with this change. Old debt: none found.
- **Restricted logins.** R1 widens who can open a session. Task 2.2 and a full review bound it.
- **Packaging drift.** Fifty-one generated copies and six zips carry the old text. Task 6.3 regenerates them and task 6.2 refuses a stale copy.

## Open questions

Nothing below is decided.

1. Will the Claude reviewer accept running the block from the skill's `.md` by path, which avoids transcription?
2. Does the OpenAI submission admit scripts in skills?
3. Does claude.ai's default egress reach Cloud?
4. A bare MCP client with no skill gets only `files` and `page`. Is that enough?
