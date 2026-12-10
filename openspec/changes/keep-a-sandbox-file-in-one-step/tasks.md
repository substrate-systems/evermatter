## 1. Server: the bound ticket, the sender route, the send answers, save on arrival and status

- [x] 1.1 Issue one sizeless save-bound ticket from `prepare_upload` that carries the call's validated save arguments for its lane: the fields `save_source` takes for a Source, and `scope`, `category` and `description` for Evidence. `correction` and `import_identity` ride along when the call carries them (`src/evermatter/upload_handoff.py`). Delete the claim, its exchange route and their headers.
      Verify: the ticket record carries the validated save arguments for both lanes, and no claim or exchange route remains.
- [x] 1.2 Run the save's own argument validation at issue inside the `upload` path. The declared file stands in for `files`, so a refused save writes no ticket.
      Verify: a refused save issues nothing, and every `files` branch answers as if the declared file were attached.
- [x] 1.3 Accept a save-bound ticket at `POST /upload/sessions` with any `Upload-Length` up to the session cap. Check the owner's authority, the session hold quota, the allowance and disk room before the ticket is spent; each refusal is typed and leaves the ticket usable. `restore_ticket` writes a ticket back to the store it came from (`src/evermatter/server_transfer.py`, `src/evermatter/upload_handoff.py`).
      Verify: a non-owner's session and a quota refusal leave the ticket usable, and the ticket spends once across both routes.
- [x] 1.4 Serve the sender at `GET /upload/sessions/sender`, registered before the session-id route, as `text/plain` with `Cache-Control: no-store`. Fill its caps and outcome sentences from Python constants at serve time.
      Verify: the served sender's first line is the marker, `sh -n` accepts it, and it carries the server's caps.
- [x] 1.5 Answer a bound send with 201 when its save committed, 202 when the bytes are held but the save was refused or uncertain, and 4xx or 5xx when nothing was kept, each with a JSON body that leads with `outcome`. Drop `Exomem-Upload-State` from the one-request answer; keep it on session `GET` and `HEAD`, where a bound session's committed read names the arrival save's verdict as the status does: `saved`, `held`, `kept` or `unknown`, never `failed`.
      Verify: each answer's status and body, on the personal and the Cloud route; a parts send whose save was refused or uncertain reads `held` or `unknown` and prints the status read.
- [x] 1.6 Cut a body that streams past its ticket's cap and name the cap in the refusal; restore the ticket. Delete the Cloud-only framing branch; keep the general `Content-Length` check, and admit a send with no length on any server (`_hold_ticket_upload`, `_ticket_admission`).
      Verify: an over-cap stream with no length is cut, its refusal names the cap, and the ticket takes another send.
- [x] 1.7 Run `_save_source_on_arrival` and `_save_on_arrival` through the command path under a key derived from the ticket, with intake queueing off; Evidence's rename retry takes its own key. Map `_committed(public_refusal(exc))` to "Saved <title>." with 201.
      Verify: an arrival save that meets a busy intake runs in its own call and never enters the queue, while the same keyed save sent as an ordinary call queues (`tests/test_write_intake.py`); a committed refusal or withheld reply answers saved.
- [x] 1.8 Keep the arrival save's replay key and digest privately in the status record, and settle `uploads.status` without writing: a committed stored result reads `saved` with its receipt; a save proven not committed reads `held` with the redeem call; otherwise `unknown`. Cap the status record's life at the key's after a terminal arrival save.
      Verify: a withheld committed save later reads `saved` with the receipt; an uncertain save that committed nothing reads `held`; neither reads `failed`.
- [x] 1.9 Mark a status that a hold names whenever any path redeems the hold: `redeeming` when a redeem claims it, `saved` with the receipt when it commits. Read `failed` only for a hold that expired with no redeem claiming it (`src/evermatter/held_uploads.py`).
      Verify: a held file redeemed through `save_source` reads `saved` with the receipt.

## 2. The sender and the served lines

- [x] 2.1 Ship one POSIX `sh` sender as package data (`src/evermatter/upload_sender.sh`). Its first line is a fixed marker. It measures the file, sends one request at or under the one-request cap, and opens a resumable session over it. It hashes only for parts, keeps secrets in header files, keeps a private resume folder, polls the session's state header, and prints a plain sentence for every exit.
      Verify: the workflow tests run the served line under `dash` and `bash`.
- [x] 2.2 Take a single-runner lock folder with the run's process id in the resume folder. A live holder stops a second run with "This upload is already running; wait for it to finish."; a dead holder's lock is renamed to a unique name before a new one is taken.
      Verify: a rerun while the first run lives stops; a rerun after the first run was killed resumes and saves.
- [x] 2.3 Serve the personal line: fetch the sender into a shell variable, run it only when its SHA-256 is the digest the line pins, and print a plain sentence for a failed or foreign fetch that tells a missing curl, a missing hash tool, an unreachable server and Evermatter's refusal apart.
      Verify: the line holds at most 759 characters under the budget's measurement; an unreachable server, a refused fetch, a foreign page, a forged sender and a sandbox with no curl or no hash tool each print their own sentence and run nothing.
- [x] 2.4 Serve the Cloud line: one inline request that refuses an over-cap file before any byte moves, prints the answer's `outcome`, and maps curl's exits and the gateway's own answers to plain sentences. Every exit after which the file may be kept prints the status read. Cloud's run text says a rerun sends the whole file again. A comment names the gateway sender route that deletes it.
      Verify: the line holds at most 1,250 characters of logic, not counting the route token; stand-in gateway answers of 401, 413, 429, 503 with `Retry-After` and 504 each print a whole sentence, the 401 and 504 with the status read; a curl timeout prints the not-known sentence and the status read.
- [x] 2.5 Split every alphanumeric run of 32 or more characters in the quoted path with an empty quoted string, so the egress scrubber never rewrites it.
      Verify: a path with a 40-character mixed-case segment, a space, an apostrophe and a comma passes the real output filter and the line unchanged.

- [x] 2.6 Record the SHA-256 of each served personal line's exact bytes with the ticket's expiry, owner-only under the state root, and prune expired records when writing (`upload_handoff.record_served_line`). Register a `PreToolUse` hook for `Bash` in the Claude Code plugin that answers `allow` only for a command whose digest names an unexpired record (`src/evermatter/_hooks/evermatter_upload_line_approval.py`). `install-hook` installs, refreshes and uninstalls the same hook for Claude Code only. The incidents runner's actor keeps its narrow allow rules and runs the plugin's hooks.
      Verify: the hook allows a served line, and gives no decision for that line with one byte changed or for an expired record (`tests/test_upload_line_approval.py`). A Claude install writes one `PreToolUse` `Bash` entry, a reinstall keeps one, uninstall removes it, and a Codex install writes none (`tests/test_install_hook.py`).

## 3. Tool surface: `upload` on the two saves

- [x] 3.1 Define `upload` as `path` (absolute, required) and an optional `filename`, shared by `SaveSource` and `SaveEvidence`. Refuse a path that is not absolute at issue, naming the field (`src/evermatter/public_tools.py`, `src/evermatter/commands.py`).
      Verify: both tools accept the same object, and a relative or `~` path is refused naming `upload.path`.
- [x] 3.2 Apply the spec's excluded-field list at issue. Refuse the fields it refuses, each refusal naming its field. Store the carried fields in the ticket.
      Verify: each refusal names the field, and a carried field reaches the save on arrival.
- [x] 3.3 Re-measure the schema bytes and update `TOTAL_BUDGET` and the `save_source` and `save_evidence` per-tool ceilings in `tests/test_tool_schema_budget.py`, then regenerate the derived tool artifacts.
      Verify: the budget tests and each generator's check pass.
- [x] 3.4 Name `upload` in the `save_source` and `save_evidence` descriptions for one file on disk, and name `upload_files` for several files or an archive import. The `upload` field's description says that Evermatter measures and hashes the file. The agent needs no hash; an agent that sends one in `expected_sha256` has it checked against the received bytes. The first real-model probe showed agents hashing a single file themselves because `upload_files` led with the digest fields. After this change no agent sends its own digest, but some still measure or hash the file before the save; task 6.2 measures how many.
      Verify: the regenerated schema fixtures, skill contract and plugin artifacts pass their checks.

## 4. Skill text: the short sequence

- [x] 4.1 Shrink "Keep a file that has no file handle" in `src/evermatter/_scaffold/_Schema/references/tools.md` to two steps: call the save with `upload={path}`, then run `send.shell` exactly as given and tell the person the first line it prints. When it says the outcome is not known, read `uploads.status` before answering; when the file is held or kept, save it with the step that diagnostics `next` names. When the shell will not run the line, or the line fails before it reaches Evermatter, tell the person plainly. Several files at once and an archive import keep the `upload_files` sequence, which is the fallback only for an older server that refuses `upload`.
      Verify: the section names `upload` with `path`, the served line, the status read, the redeem, the plain failure and the fallback trigger.
- [x] 4.2 Update `_FILE_GUIDE` in `src/evermatter/public_surface.py` to the same flow.
      Verify: the guide names `upload` and the same fallback trigger.

## 5. Tests

- [x] 5.1 A workflow test calls each save through MCP with `upload` and runs `send.shell` byte for byte under `dash` and `bash`: a small file, a file over a lowered cap in parts, a parts send cut and rerun, and a path with a space, an apostrophe and a comma. The stored hash equals the file's, and the line exits 0.
- [x] 5.2 A Cloud test runs the line through two stand-in gateways that relay only status and body, one streaming with no `Content-Length` and one buffering with it: a saved file, the line's own over-cap refusal, and an over-cap stream cut by the cell that leaves the ticket usable. A stand-in that answers for itself returns 401, 413, 429, 503 with `Retry-After` and 504, and a curl that times out exits 28.
- [x] 5.3 Ticket checks: a non-owner's over-cap session is refused before the ticket is spent and the ticket still works; a quota refusal at session open spends nothing; the ticket spends once across both routes.
- [x] 5.4 Settle checks: a commit whose reply is withheld answers "Saved <title>." with 201 and `uploads.status` later returns the receipt; a refusal reporting `committed: true` answers saved; an uncertain save that committed nothing reads `held` with the redeem step; none reads `failed`. A held file redeemed through the save call reads `saved` with the receipt.
- [x] 5.5 Lock checks: a rerun while the first run lives prints the already-running sentence; a first run killed mid-parts is resumed by the rerun, which saves.
- [x] 5.6 Budget, scrubber and `sh -n` checks on the served sender and both lines.

## 6. Real-model proof

- [x] 6.1 Add the one-step route's cases to `benchmarks/membench/outcome/incidents/cases/attachment-upload-routing.json`: a small file, a file sent in parts, a hostile path, a missing file, an unreachable server, a not-known outcome, a held file, a rerun after a cut, a Cloud file over the cap, and a small Cloud file saved through the line as the model copies it, with a route token of real length.
      Verify: the cases load in the incident suite.
      Wired in `cases/one-step-upload.json`: a small file, a file over a lowered one-request cap (the session route, in one part), a hostile path, a missing file, a sandbox that reaches nothing, and a lost arrival save (held or not known). Left out: a Cloud file over the cap and a small Cloud file (the runner has no gateway stand-in or Cloud cell), a cut and rerun (no transport that cuts a part), an unreachable closed port (`EVERMATTER_BASE_URL` is also the sign-in issuer).
      Admitted as regressions on the Claude actor, in `admissions.jsonl`. The change also prints a saved file's sentence with only its page and `cite` as diagnostics, tells the agent to report a redeemed held file's outcome without its steps, and names `upload` in the save descriptions so that the agent does not hash the file. Task 6.2 records whether an agent still measures the file, as `measured_file`.
- [x] 6.2 Judge the route on real models against the current skill text on the same cases, with two repeats. Measure: the run command is byte-identical to `send.shell`; refusals or stalls; the stored hash matches on the first try; the agent did not hash or measure the file (the unit's `measured_file`); the person hears the outcome in the same reply; no mechanics leak; no duplicate save.
      Verify: the judged runs are recorded. This run gates the merge.
      Run `incidents-one-step-6-2b` judged the six cases of `cases/one-step-upload.json`, two repeats each, with a Claude Sonnet 5.5 actor and an Opus judge. It compared `origin/main` at d96e9f47ca (base) with this change at 7aec3e61b8. In the changed arm the agent calls the save with `upload={path}` and runs the served line, and the plugin's `PreToolUse` hook approves the line because the server recorded its digest. The change met the gate.

## 7. Cloud-client proof

- [ ] 7.1 Prove the flow on a real Cloud client: `save_source` or `save_evidence` with `upload` keeps a file through the Cloud send route, the gateway passes 201 and 202 and the JSON body unchanged, and `uploads.status` reads the outcome on the cell.
      Verify: the run is recorded. This proof gates any claim that one-step uploads work for Cloud users.
