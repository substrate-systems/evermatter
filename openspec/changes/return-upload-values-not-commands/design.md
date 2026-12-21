## Context

An upload reply today tells the agent to run text. The text takes these forms.

- The save reply's `send.shell` fetches a sender script from `GET /upload/sessions/sender`, checks its SHA-256 and runs it. A Cloud cell without sessions returns an inline line instead.
- `upload_files` returns `shell` lines for its open, send and check steps, a batch `shell` and `cli`, and a `recipe` link.
- The Cloud download reply returns `next_step`, and the image-view error names a command.
- The gateway's import view returns `cli_argv`, `argv_folder` and `argv_zip`.
- Refusal texts (`UPLOAD_LANE_UNAVAILABLE`, `INVALID_UPLOAD_HANDOFF`), the upload `instead` hints, the `read_instructions` goals and tool descriptions name commands.

Tool descriptions and the skill scaffold tell the agent to run that text "exactly as given". Both directory reviews refused this pattern, because a server decides at run time what the agent executes.

The surface the fix keeps working is in place. A personal server and a Cloud cell serve tus 1.0.0 sessions (`upload_sessions.py`). A save-bound ticket opens a session and saves on arrival (`keep-a-sandbox-file-in-one-step`). The gateway relays sessions to a cell (`add-cloud-upload-sessions`). The wire constants sit in `infra/contracts/cloud-upload-sessions-v1.json`.

Closest existing tools. `evermatter attach` speaks the same protocol, but a sandbox does not have the package. A tus client library needs an install, which the directory reviews refuse for the same reason. The gap is a client that needs only `sh` and `curl` and ships as plugin text. Its added upkeep is one block whose constants are generated.

## Governing rule

The directory's feedback of 14 Dec states what its reviewers allow:

> "An upload or download command written out in the plugin's own text is allowed where the server fills in only an address, a token or the name a download is saved under, each in single quotes. Your text or the user names each file that is sent, and your text names the folder for downloads and skips a name with a slash."

Every decision below follows from it. The invariant is that no server value reaches a shell except as one single-quoted, shape-checked word.

## Scope of the cause

This change fixes the verified upload and download cause only.

- The connector review gave more reasons than the commands in replies.
- The plugin's probable blocker is the `read_instructions` and `read_page` wording. Each skill tells the agent to call `read_instructions` for its rules and to follow owner skills that it reads with `read_page`. The listing owner's batch handles that wording. It is not proven to be the blocker.
- D5's pinned `uvx` command is an open question for Claude's rule (open question 5). The OpenAI install lint admits the pinned spelling, and that is no evidence that Claude does.
- A connector-only agent with no skill gets no command and no route for a file on its disk on Cloud until the page in parts ships (D7).

## Goals

- The first path is simple for the agent: one tool call, one block copied once, one run.
- The person's attention is not asked for steps. The agent's tool call shows the block's invocation. It holds no secret, because the ticket goes through a file or the environment and never through argv.
- No reply, `reason`, `outcome`, tool description or goal contains a command for the agent to run.
- One client serves every file size and resumes after a cut.

## Decisions

### D1. Data-only replies and data-only server text

Every upload, download and import reply returns values and never a command or script text. This covers:

- `save_source` and `save_evidence` with `upload`;
- `upload_files` and its batch form;
- `transfer_artifact` with operation `upload`;
- the Cloud download reply's `next_step` and the image-view error;
- the gateway's import and status views, including `cli_argv`, `argv_folder` and `argv_zip`.

An upload returns `send = {url, ticket}`, plus `page` beside it where the lane has a send page. It carries no `path` and no `part_bytes`. The agent's text or the person names the file. Packaging fills the part size into the block from `upload_sessions.py`.

No `shell`, `cli`, `argv`, `run` or `recipe` field remains at any depth. No text value names a command either. That covers `reason` and `outcome` values, error messages, tool descriptions and the `read_instructions` goals. The places are `upload_handoff.py` (the `instead` hints, `UPLOAD_LANE_UNAVAILABLE` and `INVALID_UPLOAD_HANDOFF`), `commands.py` (the `read_instructions` goals), `operation_entries.py` (the import entries) and the gateway views. The instruction text that `run` carried moves into the tool description and the skill, which the plugin ships and the review can read. A server may still name a fixed tool or call, such as `uploads.status`, because that is an MCP call and not a shell command.

Reason: a reviewer can read text that ships in the package. It cannot read text that a server returns later.

### D2. One block with two branches, in plugin text

The skill package holds one upload block in a fenced code block of a reference `.md` that the plugin ships. On first use the skill tells the agent to copy the block from the plugin's own text into a private file, then run it with arguments. The block is POSIX `sh` and `curl`. It has no length cap. It has two branches:

1. A file within one request's limit goes in one request: a multipart `POST` to the ticket's upload URL. The block takes the file name that a plain ticket needs as an argument.
2. A larger file goes in tus 1.0.0 parts, as in steps 3 to 6 below.

Branch 2, in steps:

1. It hashes the file with `sha256sum` or `shasum`.
2. It reads a record kept in a private folder named from the SHA-256 of the ticket. The record holds the session location, the session secret, the file's size and its digest.
3. With no record, it creates a session with the ticket, the file's length and its digest. With a record, it checks that the file still has the recorded digest, then reads the session's offset.
4. It patches parts of the packaged part size from the server's offset until the last part lands.
5. It reads the session's state from the `Exomem-Upload-State` header.
6. It prints the server's final JSON body as it is.

The block keeps the protections of the sender it replaces:

- The ticket and the session secret go through a header file or the environment, never argv.
- The private folder has mode 700, belongs to the user and is not a symlink. The block checks all three before it writes a secret.
- One run at a time holds a lock folder that records its process id. A second run while the first lives says so and stops. A rerun after a dead run takes the lock over by renaming the stale lock first.

The block runs no JSON parser. The model is the parser: the agent reads `outcome` from the printed body. The block exits 0 when the state reads `saved`, or `committed` for a held or import lane. A refused part makes the block print the server's body and exit non-zero.

When `curl` cannot reach the host, the block exits with a distinct code and says "could not reach Evermatter". It says "Whether it was saved is not known yet." only after bytes moved. It never says "not known yet" when nothing was sent.

The block prints the JSON, which carries the `file` handle or the `receipt` that the next call needs for a held or import lane.

How each server value reaches the shell. The skill text writes each full command. A server value enters it as one single-quoted word. The block checks the shape of each value before use: `url` is `https`, or `http` to a loopback host, and `ticket` matches the ticket's closed format. A value that fails the check ends the run with a plain sentence and sends nothing.

The listed Claude edition admits only `.md`, `.txt`, `.json`, `.yaml` and image files (`cloud_plugins.py`). The block therefore lives in a Markdown file. Packaging fills the block's protocol constants from `upload_sessions.py`: the tus version, the header names, the metadata keys, the state header, the one-request limit and the part size. Each constant lives once. The one-request limit is a hint: a server refusal as too large that leaves the ticket usable sends the file in parts.

### D3. The sender stays for one release

The served sender script (`src/evermatter/upload_sender.sh`), its routes on the cell and the gateway, its digest pin and `sender` in `infra/contracts/cloud-upload-sessions-v1.json` stay in this change. No reply issued after the release points to them. A follow-up change removes them after the fleet runs this release.

Reason: a line that an older cell issued up to 900 seconds before it moved still fetches the sender. A cell, the gateway and the contract move on different days, and removing a route first would break a live line. The follow-up carries the removal for that rollout reason.

### D4. Cells with sessions off

A cell with sessions off takes a file within one request's limit, by the block's first branch, so no cell loses uploads. It refuses a larger file with an `outcome` that says the cell cannot take a file above one request yet. The refusal comes before any byte moves, and the ticket stays usable. There is no second client path.

### D5. Pinned commands

Cloud downloads and imports name a pinned `uvx evermatter@<exomem-release>` command in skill text. The server never returns it. Packaging fills `<exomem-release>` from `package_skills.release_version()`. For a download the skill's command uses `--out`, names the folder in its own text, and takes the file's name from the reply as one single-quoted word. The command skips a name that contains a slash. The download reply returns the file's `path` as a value. The image-view error says that images are not shown here and carries the `path`.

Reason: the directory allows a command in the plugin's own text where the server fills only a value. Whether Claude's rule admits a pinned `uvx` command is open question 5.

### D6. Rollout order

1. The gateway serves both routes: the sender route that older cells still use, and every session route.
2. Cells move to data-only replies. A line issued before the move still works, because the sender route stays.
3. A follow-up removes the sender from the cells, the gateway and the contract after every cell has moved (D3).

An older skill finds no `send.shell` in a new reply. The tool description, which the server serves, says to update the plugin. A new skill that meets an older cell finds a reply without `send.ticket`, and the skill tells the person that the server needs an update. No step needs both sides to move at once.

### D7. Deferred: a page that sends in parts

A browser page that sends in parts serves clients with no shell. It is the next batch. It spans another repository and would miss the release date. Until it ships, a client with no shell keeps `files` and `page` as today. A connector-only agent on Cloud has no route for a disk file above the one-request limit. That gap is old, and this change does not widen it.

## Rulings of this change

The maintainer can contest each ruling.

### R1. No change to who can open a session

Parts stay owner-only, as today. A login that is not the owner's keeps the one-request path it has, through the block's first branch. This change touches no isolation rule.

### R2. The block takes a lock

The block takes the lock folder of the sender it replaces. Reason: the block is no longer held to a length cap, so the lock is affordable. It stops a second run from racing the first on a session's offset.

### R3. The gateway's own refusals carry `outcome`

The block prints the server's body as it is. The gateway's own refusals therefore carry a JSON body that leads with `outcome`. They are a refused ticket, a body too large, too many requests, a cell not ready, a timeout and an ended session. The gateway's relay of `Exomem-Upload-Outcome` is not needed, because the block reads no outcome header.

### R4. The contract keeps version 1 and its `sender` entry

The contract file is unchanged in this change. The follow-up removes `sender`, on both sides together.

## Proof plan

The workflow this change alters is "an agent keeps a file from its disk". The one highest-level check is task 7.1. It extracts the block from the built package and runs it with a real `sh` and a real `curl` against a loopback server and a gateway double. It cuts the send, waits past the ticket's expiry and resumes. A file of about 100 MiB in four parts is enough for this local proof. A reply-shape test (task 7.2) walks keys and text values. A real-model run (task 7.3) covers the model-facing text. The real-model run matters because the agent copies the block and a model can miscopy it.

## Migration

- No stored data changes.
- A ticket that is live at release time works with the block.
- A line issued before a cell moved still fetches its sender, because the route stays (D3).
- Skill editions, the zips and the plugin copies are regenerated from the scaffold. Task 6.3 runs the build.
- Release order follows D6. The gateway release comes first.
- Archive order follows the proposal's "Depends on".

## Risks

- **The reviewer may still refuse the block.** The block is code inside the plugin that uses server data, which the directory's rule admits (inference, not tested). If Anthropic admits a script file in the listed edition, the block moves to a packaged script and the reply stays the same.
- **A model may miscopy the block.** The agent copies it once into a private file. Task 7.3 measures it. A miscopy fails closed: the shape checks refuse a bad value, and a broken file keeps nothing.
- **Scale.** Absent in this change. A file within one request's limit makes no session and costs one request, as today. A larger file costs a create, parts and state reads, as today. The gateway's own pool and per-tenant limits already bound session traffic (`add-cloud-upload-sessions`, D7). Old debt: none found.
- **A shape check may refuse a valid value.** A ticket format that grows would fail the block's check. Packaging fills the format from the server's token module, so one change updates both.
- **The sender stays reachable.** The route is a served script. No reply points to it, and the follow-up removes it. Until then a reviewer who reads the server code can still find it.
- **Packaging drift.** Fifty-one generated copies and six zips carry the old text. Task 6.3 regenerates them and task 6.2 refuses a stale copy.

## Open questions

Nothing below is decided.

1. Will the Claude reviewer accept running the block from the skill's `.md` by path, which avoids transcription?
2. Does the OpenAI submission admit scripts in skills?
3. Does claude.ai's default egress reach Cloud?
4. A bare MCP client with no skill gets only `files` and `page`. Is that enough?
5. Does Claude's rule admit a pinned `uvx evermatter@<release>` command in skill text? The OpenAI lint is not evidence for it.
