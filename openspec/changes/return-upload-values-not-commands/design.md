## Context

An upload reply today tells the agent to run text. The text takes these forms.

- The save reply's `send.shell` fetches a sender script from `GET /upload/sessions/sender`, checks its SHA-256 and runs it. A Cloud cell without sessions returns an inline line instead.
- `upload_files` returns `shell` lines for its open, send and check steps, a batch `shell` and `cli`, and a `recipe` link.
- The Cloud download reply returns `next_step`, which also appears in the `read_instructions` goal at `commands.py` near line 2426 ("otherwise run its `next_step`"), and the image-view error names a command.
- The gateway's import view returns `cli_argv`, `argv_folder` and `argv_zip`.
- Refusal texts (`UPLOAD_LANE_UNAVAILABLE`, `INVALID_UPLOAD_HANDOFF`), the upload `instead` hints, the `read_instructions` goals and tool descriptions name commands.

Tool descriptions and the skill scaffold tell the agent to run that text "exactly as given". A directory refuses this pattern, because a server decides at run time what the agent executes.

The surface the fix keeps working is in place. A personal server and a Cloud cell serve tus 1.0.0 sessions (`upload_sessions.py`). A save-bound ticket opens a session and saves on arrival (`keep-a-sandbox-file-in-one-step`). The gateway relays sessions to a cell (`add-cloud-upload-sessions`). The wire constants sit in `infra/contracts/cloud-upload-sessions-v1.json`.

Closest existing tools. `evermatter attach` speaks the same protocol, but a sandbox does not have the package. A tus client library needs an install, which a directory refuses for the same reason. The gap is a client that needs only `sh` and `curl` and ships as plugin text. Its added upkeep is one block whose constants are generated.

## Governing rule

This is the project's own reading of what a directory allows, as of 14 Dec. No directory has confirmed it, so a submission can still prove it wrong. The rule is a mechanism: a command that the plugin's own text writes out is allowed where the server fills in only an address, a token or a saved name, each single-quoted. The plugin's text or the user names each file that is sent, and the plugin's text names the folder for downloads and skips a name with a slash.

Every decision below follows from it. The invariant is that no server value reaches a shell except as one single-quoted, shape-checked word.

## Scope of the cause

This change fixes the verified upload and download cause only.

- A directory may give more reasons than the commands in replies.
- D8 covers the listed Claude edition's `read_instructions` and `read_page` wording. That this wording caused a refusal is not proven.
- A connector-only agent with no skill gets no command. It sends a file on its disk in a request of its own where it can (`send-a-file-with-the-connector-alone`). Else, and for a file above the limit of one request, the person adds the file on their Home page on Cloud, until the page in parts ships (D7).

## Goals

- The first path is simple for the agent: one tool call, one block copied once, one run.
- The person's attention is not asked for steps. The agent's tool call shows the block's invocation, and the ticket appears in it. The ticket is single-use and lives 900 seconds. The block passes it to `curl` through a header file, so no `curl` argument holds it. The session secret never appears in a tool call.
- No reply, `reason`, `outcome`, tool description or goal on the upload, download and import paths contains a command for the agent to run.
- One client serves every file size and resumes after a cut.

## Decisions

### D1. Data-only replies and data-only server text

Every upload, download and import reply returns values and never a command or script text. This covers:

- `save_source` and `save_evidence` with `upload`;
- `upload_files` and its batch form;
- `transfer_artifact` with operation `upload`;
- the Cloud download reply's `next_step`, which the existing `link` replaces, and the image-view error;
- the gateway's import and status views, including `cli_argv`, `argv_folder` and `argv_zip`.

An upload returns `send = {url, ticket}`, plus `page` beside it where the lane has a send page. It carries no `path` and no `part_bytes`. The agent's text or the person names the file. Packaging fills the part size into the block from `upload_sessions.py`.

No `shell`, `cli`, `argv`, `run` or `recipe` field remains at any depth. On these paths no text value names a command either. That covers `reason` and `outcome` values, error messages, tool descriptions and the `read_instructions` goals that describe uploads, downloads and imports. The places are `upload_handoff.py` (the `instead` hints, `UPLOAD_LANE_UNAVAILABLE` and `INVALID_UPLOAD_HANDOFF`), `commands.py` (the `read_instructions` goals), `operation_entries.py` (the import entries) and the gateway views. The instruction text that `run` carried moves into the tool description and the skill, which the plugin ships and the review can read. A server may still name a fixed tool or call, such as `uploads.status`, because that is an MCP call and not a shell command. Other served commands are out of scope and stay as they are: the collection-store refusals at `collection_store/admission.py` lines 1151 and 1159, and the entry text at `operation_entries.py` line 952. They name owner commands outside the upload, download and import paths.

Reason: a review can read text that ships in the package. It cannot read text that a server returns later.

### D2. One block with two branches, in plugin text

The skill package holds one upload block in a fenced code block of a reference `.md` that the plugin ships. On first use the skill tells the agent to copy the block from the plugin's own text into a private file, then run it with arguments. The block is POSIX `sh` and `curl`. It has no length cap. It has two branches:

1. One request: a multipart `POST` to the ticket's upload URL. The block takes the file name that a plain ticket needs, and the ticket's lane, as arguments.
2. Tus 1.0.0 parts, as in the steps below.

The ticket picks the branch, because the claim of a session refuses every ticket that is not save-bound. A ticket with the `exomem-upload-resumable:` prefix always goes in parts, whatever the file's size. A plain ticket with a lane (an `upload_files`, import or `transfer_artifact` ticket) goes in one request, whatever the file's size: the server sends a file too large for one request through the resumable prefix, so this ticket never opens a session. Its 413 exits 1 with the server's body, because a ticket issued with no size keeps the default limit, and the body names the remedy: ask `upload_files` again with `size_bytes`. A plain ticket with no lane is save-bound. A file within the packaged one-request limit goes in one request, and when the server answers 413, the ticket is usable and parts were not refused yet, the block sends the file in parts. A larger file goes in parts first. When the server refuses the create with 404 (the gateway with sessions off) or 403 (a login that is not the owner), the block sends one request with the same ticket, and the server's own limit decides. The invariant: the block opens a session only for a ticket whose claim may open one.

The one-request limit is owner configuration (`EVERMATTER_UPLOAD_MAX_BYTES`, `EVERMATTER_UPLOAD_EDGE_MAX_BYTES` and the ticket's `max_bytes`). The packaged 100 MiB is only the first guess for a save-bound ticket. A 413 to a ticket with a lane exits 1 with the server's body. The block exits with the distinct code, and the skill says "this server cannot take a file this large yet", only when the server refused every route the ticket has: a resumable ticket whose create answers 413, and a save-bound ticket whose one-request 413 follows a create that 403 or 404 refused. The invariant: no file that the server can take in parts, or whose ticket the agent can ask for again with a size, ends in that sentence.

The parts branch, in steps:

1. It hashes the file with `sha256sum` or `shasum`.
2. It reads a record kept in a private folder named from the SHA-256 of the ticket. The record holds the session location, the session secret, the file's size and its digest.
3. With no record, it creates a session with the ticket, the file's length and its digest. With a record, it checks that the file still has the recorded digest, then reads the session's offset.
4. It patches parts of the packaged part size from the server's offset until the last part lands.
5. It reads the session's state from the `Exomem-Upload-State` header.
6. It prints the server's final JSON body as it is.

The block keeps the protections of the sender it replaces:

- The ticket and the session secret go to `curl` through a header file or the environment, never through `curl`'s arguments. The run command gives the block the ticket as an environment word (`T='<ticket>' sh -c ...`), and the block unsets it after it reads it, so no argument of the block's `sh` holds it. The agent's tool call still shows it.
- The private folder has mode 700, belongs to the user and is not a symlink. The block checks all three before it writes a secret.
- One run at a time holds a lock folder that records its process id. A second run while the first lives says so and stops. A rerun after a dead run takes the lock over by renaming the stale lock first.

The block runs no JSON parser. The model is the parser: the agent reads `outcome` from the printed body.

The exit rule. The one-request branch exits 0 on HTTP 201 or 202, and reads `Exomem-Upload-State` only where the server writes it. The exit status then says that the server took the request. The body's `outcome` says whether the file was kept, and the skill tells the agent to read it and never the exit status alone. The parts branch exits 0 when the state reads `saved`, and for a held or import lane when it reads `held` or `committed`. Any other state, and a refused part, make the block print the server's body and exit non-zero.

When `curl` cannot reach the host, the block exits with a distinct code and says "could not reach Evermatter". It says "Whether it was saved is not known yet." only after bytes moved. It never says "not known yet" when nothing was sent.

The block prints the JSON, which carries the `file` handle or the `receipt` that the next call needs for a held or import lane.

How each server value reaches the shell. The skill text writes each full command. A server value enters it as one single-quoted word. The block checks the shape of each value before use: `url` is `https`, or `http` to a loopback host, and `ticket` matches the ticket's closed format. Every request goes to that one address: the block expands no range in it, follows no redirect, reads no `curl` settings file, and uses no proxy for an `http` loopback host. Leaving the settings file out costs a person who keeps a proxy or a certificate only there: they set the environment variables instead. A value that fails the check ends the run with a plain sentence and sends nothing.

The block lives in a Markdown file, because the editions admit only `.md`, `.txt`, `.json`, `.yaml` and image files (`cloud_plugins.py`). The listed Claude edition ships no block: Claude's directory accepts a script only from a Verified organization, so its skills keep text in the call and an attached file through its handle, and send the person to their Home page for every other file. Packaging fills the block's SHA-256 into the skill's run command, and its first characters into the name of the private file that the agent writes. So the copy of an older version is never overwritten or run by mistake. The hashed form is the block with LF line endings and exactly one final newline. The run command strips carriage returns and all trailing newlines, adds exactly one, hashes the private file and runs it only on a match. After a plugin update that changes the block, the file has a new name, so the agent copies the block once more. After a second mismatch the agent stops and tells the person, in plain words, that it could not set up the uploader. The run command, not the block, prints the missing-hash-tool sentence, so no failure looks like a mismatch and no copy loops. Packaging fills the block's protocol constants from `upload_sessions.py`: the tus version, the header names, the metadata keys, the state header, the one-request limit and the part size. Each constant lives once. The packaged limit only picks the order of the two branches. The server's own limit still decides.

### D3. The sender stays for one release

The served sender script (`src/evermatter/upload_sender.sh`), its routes on the cell and the gateway, its digest pin and `sender` in `infra/contracts/cloud-upload-sessions-v1.json` stay in this change. No reply issued after the release points to them. A follow-up change removes them after the fleet runs this release.

`render_sender`, its template and every constant it fills stay unchanged. An old line pins the SHA-256 of the rendered bytes (`upload_handoff.py` near line 955), so any change to them breaks it. The cell's `_GATEWAY_ANSWERS` sentences stay with the sender for the same reason. The gateway gets a copy of them, with a comment that names the follow-up that deletes the copy.

Reason: a line that an older cell issued up to 900 seconds before it moved still fetches the sender. A cell, the gateway and the contract move on different days, and removing a route first would break a live line. The follow-up carries the removal for that rollout reason.

### D4. Cells with sessions off

A cell with sessions off takes a file within one request's limit by the block's first branch, so no cell loses uploads. For a larger file a save-bound ticket tries parts, gets 404 from the create, and sends one request, and a ticket with a lane sends one request at once. The Cloud gateway refuses a file over 101 MiB before the cell sees it, with the sentence of `_CLOUD_TOO_LARGE` and a 413. The ticket stays usable. After refused parts the block exits with the distinct code of D2; for a ticket with a lane it exits 1 with that body. There is no second client path.

### D5. Pinned import and download commands

The listed Claude edition names no import or download command (D8). It sends the person to their Home page for an import and gives them the reply's link for a download. In every other edition the skill text names pinned `uvx evermatter@<exomem-release>` commands: `cloud import` with the folder that the person names, and `cloud download`. The server returns neither. Packaging fills `<exomem-release>` from `package_skills.release_version()`.

A download reply drops `next_step` and keeps `link`, which a Cloud cell with uploads on already sets. An agent uses the download step when its shell has network and `uvx` and there is a browser on the same computer as that shell that the person can sign in to. It runs one command for the whole request, which the skill writes: `cloud download --out "$HOME/.evermatter/downloads" --link 'LINK'`, with `--link` repeated for each file, up to the eight that `download_files` returns. The command refuses more before it signs in. Every other agent gives the person the link. The `download_files` description names the skill's download step. An `outcome` does not: it stays a line that can be repeated to the person.

- **One sign-in.** The command signs in once and fetches the files in the order of the links. It prints one JSON result for each. A file that fails does not stop the next one. A sign-in that does not finish does, and so do a sign-in request that fails on the network and a 401 after the sign-in, because each further file would ask the person again. The command opens at most one browser sign-in in a run: the sign-in library would start another by itself on a later 401. The command exits 0 only when every file was kept.
- **Values from the reply.** Each `LINK` is a reply's `link` as one single-quoted word. The link is percent-encoded, so a saved name cannot break out of the word. The file name never enters the command, and the vault path enters it only percent-encoded inside the link. The client reads only `path` from a link and sends the request and the OAuth bearer to its configured gateway, so a link cannot choose where the sign-in goes. It accepts only an `https` link on the download route with exactly one `path`. The positional argument stays a vault path and is never read as a link.
- **No overwrite and no dead end.** A file that arrives by link is kept in a folder named by the first 12 characters of its SHA-256, which the response states before the bytes. So two originals of one name both land. The same bytes already there count as kept, and other bytes there are left as they are. A file is kept only when its size and SHA-256 match, and for any other the assistant gives the person the link.
- **Why an option.** A release from before this change has no `--link`, so its parser exits before any sign-in and the assistant hands over the link. It would have read a positional link as a vault path, and failed only after the sign-in.

A file has no link where a Cloud cell sets none (uploads off or no app origin) or where the output scrubber blanked it. The skill never passes the blanked value on. It tells the person that the file has no link and what works instead: on Cloud, "Export everything" under "Your data" on the Home page, where the account is offered an export, which packs every vault file and every original that the media store holds; on a personal server, the reply's `path` in the memory folder. A Cloud reply's `outcome` names the same export with the same condition. A personal server keeps its native MCP blob and HTTPS delivery unchanged, because neither carries a command. The image-view error says that images are not shown here and carries the `path` as data. The invariant: no server reply carries a command, and every value that reaches a command from the server is an address or a token.

This step has these limits:

- Each request asks the person to sign in, because the client keeps its tokens in memory, and it waits for that sign-in.
- An agent in a sandbox with no browser cannot use it and gives the person the link.
- The first run installs the client, so the shell call needs well over the sign-in wait.
- The output scrubber blanks the `link` of a path that looks like a credential, so nobody gets a link for that file and the `outcome` names the export. The scrubber also reads the `outcome` as prose and can cut an address that the `link` field keeps, as for a file named by its lowercase SHA-256. The `outcome` then leaves the address out and points to the field beside it. The scrubber is unchanged.

Reason: as this project reads it, a directory allows a command in the plugin's own text where the server fills only a value. Claude's published checklist holds even a pinned launcher for a reviewer, so the listed Claude edition carries none.

### D6. Rollout order

1. The gateway serves both routes: the sender route that older cells still use, and every session route.
2. Cells move to data-only replies. A line issued before the move still works, because the sender route stays.
3. A follow-up removes the sender from the cells, the gateway and the contract after every cell has moved (D3).

An older skill finds no `send.shell` in a new reply. The tool description, which the server serves, says to update the plugin. A new skill that meets an older cell finds a reply without `send.url`, and the skill tells the person that the server needs an update. No step needs both sides to move at once.

The download step runs the version pinned in the skill, not the release installed on the cell. A copy of the skill that tracks `main` pins the last published release until the next one is cut, and that release has no `--link`. It exits on the unknown option before any sign-in, and the assistant gives the person the link. The window ends when the skill copy pins the release that carries this change.

The hooks marketplace and the directory pickup track `main`. From the merge until the fleet deploys, the new skill meets servers that return no `send.url`, and it tells the person that the server needs an update. The window ends when the last cell runs this release.

### D7. Deferred: a page that sends in parts

A browser page that sends in parts serves clients with no shell. It is the next batch. It spans another repository and would miss the release date. Until it ships, a client with no shell keeps `files` and `page` as today. A connector-only agent on Cloud has no route for a disk file above the one-request limit. That gap is old, and this change does not widen it.

Also deferred is a direction for the follow-up to D5, not yet a design: the packaged block would fetch the file with `curl` and a short-lived ticket beside `link`, so that a download needs no install and no browser sign-in. These are open: who mints the ticket, how it is bound to one path and one login, whether the sandboxes that agents run in allow that egress, and whether a file whose `link` the output scrubber blanks today would get a value that it leaves alone. A change to what the gateway's download ticket admits needs its own two-pass credentials review and ships before the cells. Until that follow-up ships, every limit of D5 stays.

### D8. What the listed Claude edition may take from the server

The listed Claude edition is the shared skill with passages replaced at build time. Successive reviews each found one more passage that broke the edition's own claims, because each correction covered only the passages that somebody had named. So this section fixes what the edition promises, and which part of the promise the build can prove.

**The promise.** The edition never sends the agent to fetch a rule. It holds the rules on when to save and how to judge. It uses the server's replies for state: the person's settings, what the connection offers, an operation's fields, diagnostics, the next call and the fix for a refusal.

**What it does not promise.** The server's replies are not free of rules. One server answers every client, also those without a skill. The session call returns the full compact contract when the skill and the server are from different releases, which is the usual case for a listed plugin, and some rule text even when they match. That reply may say that it goes before the skill. No check on the edition's text can change this. So the edition says which text goes first: where a reply's rules differ from the skill, the agent follows the skill, within the person's settings. The server still checks every write, so an old skill cannot get past a newer rule on what may be written.

1. **Calls: a closed list.** The name `read_instructions` may stand in the edition only as one of three calls: `topic=` with one operation, `profile="session"` with the skill's release, or `profile="diagnostics"`. The build refuses every other mention, also the bare name and the call without arguments, which returns the compact contract.
2. **Rules that a reply also carries: copied from the code that serves them.** Goal timing, recorded positions, standing rules, open names and tables to keep. A rule that depends on the capture setting is copied for each setting, with the instruction to apply the one in force. A test compares the built files with the source.
3. **Prose that points into a reply.** The build refuses known phrasings only. The whole edition was read once for sentences that tell the agent to follow what a reply says; the five rules of point 2 came out of that read. A new phrasing in a later scaffold edit can pass the build. The review of such an edit has to catch it. If it does not, a directory version can be refused, which costs one submission round.
4. **Installs, and commands of a program that the edition lacks:** the build refuses the named launchers and every command that starts with the program's name.
5. **What the directory refuses in a file.** The build admits only a closed list of places, UTF-8 text and the PNG icon. It refuses text that shows a shell command, an environment variable or a credential to pass on. The patterns know the usual spellings only, so a new one can pass the build and cost a submission round.
6. **The readme** is tested against the files: no script, no hook, and saving without being asked.

Alternatives:

- **A server reply without rules for this edition.** This is the clean end state: state only, also across releases. It changes the reply contract, and the Cloud server has to run it before a plugin can depend on it, so it is a change of its own and the next step.
- **`memory_settings` in place of the session call.** It returns the level and the save settings with none of the rule blocks. It does not return what the connection offers, and it is a tool that can also change settings, so a client may ask the person before each call. Rejected for now.
- **A hand-written skill for this edition.** It needs no rewrites, but every rule would live twice and drift. Rejected.
- **The copied rules in the shared skill for every edition.** This removes some rewrites. It changes the text that every client loads, so it needs its own measurement first. Deferred.
- **The shared text as it is, with an explanation in the readme.** Rejected: the directory's policy bars a skill that directs the agent to pull behavioural instructions from an external source.

What this costs:

- A scaffold edit that moves a replaced passage, or brings in a refused form, stops the build with the file and the passage named. The person who edits the scaffold corrects `directory_edition.py`.
- The edition describes a method that the person saved as their own preferences, and no longer says that it wins over the workflow. An agent may follow a saved method less closely. In single runs the agent read the method each time under both wordings; the runs are too few to compare how closely it then followed it.
- A reply on a release mismatch says that it goes first, and it arrives after the skill was read. Whether a model then keeps to the skill is not measured.
- An old listed skill keeps its own rules against a newer server until the directory takes a new version.

## Rulings of this change

The maintainer can contest each ruling.

### R1. No change to who can open a session

Parts stay owner-only, as today. For a save-bound file above the packaged limit, a login that is not the owner's gets 403 at create, and the block tries one request. The server's own limit decides, so that login keeps files above the packaged limit on a server with a raised limit. This change touches no isolation rule.

### R2. The block takes a lock

The block takes the lock folder of the sender it replaces. Reason: the block is no longer held to a length cap, so the lock is affordable. It stops a second run from racing the first on a session's offset.

### R3. The gateway's own refusals carry `outcome`

The block prints the server's body as it is. The gateway's own refusals therefore carry a JSON body that leads with `outcome`. They are a refused ticket, a body too large, too many requests, a cell not ready, a timeout and an ended session.

### R4. The contract keeps version 1 and its `sender` entry

The contract file is unchanged in this change. The follow-up removes `sender`, on both sides together.

## Proof plan

The workflow this change alters is "an agent keeps a file from its disk". The one highest-level check is task 7.1. It extracts the block from the built package and runs it with a real `sh` and a real `curl` against a loopback server and a gateway double. It cuts the send, waits past the ticket's expiry and resumes. A file of 120 MiB in four parts of 32 MiB, each under the gateway's 101 MiB per request, is enough for this local proof, and each such check reads that a session was created. A reply-shape test (task 7.2) walks keys and text values. A real-model run on a personal server (task 7.3) covers the model-facing text, and the live Cloud proof of task 8.4 covers the Cloud path. The real-model run matters because the agent copies the block and a model can miscopy it.

The download step has its own highest-level check, which needs a real sign-in: after the release, one command on the first upgraded cell fetches two files, and their digests equal the replies' (task 8.6). The local tests stand a double in for the gateway and do not sign in.

## Field map for the installed end-to-end proof

The uploads owner keeps an installed end-to-end proof. These moves change what that proof reads.

| Surface | Before | After |
|---|---|---|
| Upload reply `send` | `shell`, `run`, `path` and `part_bytes` | `url` and `ticket`; `shell` and `run` are gone |
| `upload_files` steps, batch and docs | `shell` steps, batch `shell` and `cli`, `recipe` | one `send` per item; the three fields are gone |
| Cloud download reply | `next_step` command | `link` where one exists; no command |
| Image-view refusal | a command | text that carries `path` as data |
| Gateway import view | `cli_argv`, `argv_folder`, `argv_zip` | route names as values and the Home URL |
| Incidents runner witness | reads `send.shell` | reads `send.url` and `send.ticket` (task 7.5) |
| Resume record | the sender's record in its resume folder | the block's own record under the ticket's SHA-256, in its private folder; the block does not read the sender's record, and a send that an old line cut resumes only through an old line |

## Migration

- No stored data changes.
- A ticket that is live at release time works with the block.
- A line issued before a cell moved still fetches its sender, because the route stays (D3).
- Skill editions and the plugin copies are regenerated from the scaffold. Task 6.3 runs the build. Only a release writes the zips.
- Release order follows D6. The gateway release comes first.
- Archive order follows the proposal's "Depends on".

## Risks

- **A directory may still refuse the block.** The block is code inside the plugin that uses server data. Claude's published checklist refuses code that a plugin fetches at run time, holds even a pinned package for a reviewer, and admits text files. The listed Claude edition first shipped the block as a script file. The directory's automatic check refused that version, because it accepts scripts only from Verified organizations and it found a credential read. So the listed edition gave up the send route and keeps the rest, and the server's reply stays the same. Cost: an assistant with that edition cannot send a file for which it holds no handle, and the person adds such a file on their Home page. Rejected: the text form there. The agent would still run a command with the ticket in an environment variable, which is what the check names. Rejected too: a page of its own for one file, which needs work in another repository.
- **A model may miscopy the block.** The agent copies it once into a private file. The run command checks that file's SHA-256 against the digest that packaging filled in, and runs nothing on a mismatch. After a plugin update that changes the block, the file has a new name, so the agent copies the block again. Task 7.3 measures how often a copy fails.
- **Scale.** Absent in this change. A file within one request's limit makes no session and costs one request, as today. A larger file costs a create, parts and state reads, as today. The gateway's own pool and per-tenant limits already bound session traffic (`add-cloud-upload-sessions`, D7). Old debt, not changed here: every session create and every sweep scans the whole session store (`upload_sessions.py` near lines 877 to 890 and 516).
- **A shape check may refuse a valid value.** A ticket format that grows would fail the block's check. Packaging fills the format from the server's token module, so one change updates both.
- **The sender stays reachable.** The route is a served script. No reply points to it, and the follow-up removes it. Until then a review that reads the server code can still find it.
- **Packaging drift.** Fifty-one generated copies carry the old text. Task 6.3 regenerates them and task 6.2 refuses a stale copy. A release writes the zips.

## Open questions

Questions 1 and 2 are not decided.

1. Does the OpenAI submission admit scripts in skills?
2. Does claude.ai's default egress reach Cloud?
3. Answered: `files` and `page` are not enough for a bare MCP client with no skill. `send-a-file-with-the-connector-alone` describes the request for a client that can make it, and `name-a-way-on-without-the-skill` names the person's page for the rest.
