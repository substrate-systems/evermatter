# Tasks

Each test below names the failure that only it catches. Each new test must fail with its change reverted before it stays. Every metadata file, comment and address in a test is invented: the repository holds no real comment.

## 1. Service

- [x] 1.1 Add the pointer entry `discussion` to `page-fields.yaml` (`role: pointer`, `carries: page-link`). Add the option `discussion` to `op_capture_source`, and write the pointer in the same write as the Source. Verify with three tests:
  - A Source saved with a readable discussion path holds the pointer. Failure caught: a Source that loses its link to the comments.
  - A path that names no Evidence page, or one the caller cannot read, is refused with `discussion` named, and no Source is stored. Failure caught: a half-saved Source.
  - A reader who may not see a raw-protected discussion page does not see the pointer. Failure caught: a link that discloses a protected page.
- [x] 1.2 Extend `sources.by_url` with three things. Add a `keeps_original` boolean for each Source. Add an optional `sha256` argument that returns the unprotected Source keeping those bytes. Add the three discussion settings (`EVERMATTER_LINK_DISCUSSION_MAX_COMMENTS`, `_SCOPE`, `_CATEGORY`) with one reading function and the defaults 500, `links` and `discussions`. Verify with three tests:
  - A link-only Source and a Source with an original at one address return `false` and `true`. Failure caught: a link-only note that blocks the person's copy.
  - A hash of kept public bytes returns that Source, and a hash of bytes that only a raw-protected Source keeps returns none. Failure caught: a hash match that discloses or reuses a protected page.
  - A set maximum is returned, and a malformed maximum and a scope that is not one path segment return their defaults and log a warning. Failure caught: a service that rejects or loses the owner's setting.
- [x] 1.3 Rewrite the tool text of `save_source` so that `options` names `link` as well as the existing settings. The text does not name `discussion`, whose page only `evermatter save` builds; the service still validates it. Then regenerate every artifact that reads tool text. Cost: the text counts against the tool-schema budget (`tests/test_tool_schema_budget.py`), and a regenerated descriptor reaches the plugin copies and the hosted pins. Verify: the budget, descriptor, schema-fidelity, plugin-sync and hosted-pin suites pass.

## 2. Command

- [x] 2.1 Reduce the comments with an allow-list, and bound them by the reported maximum. Verify with four tests:
  - A comment with an author id, an avatar address, a profile address and an estimated timestamp leaves none of them in the discussion file. Failure caught: a private or URL-bearing field that leaves the device.
  - A comment with relative text keeps the text and no date. A comment with no relative text keeps the date of its `timestamp`. Failure caught: an invented date, or a comment with no time.
  - A file records the metadata's `comment_count` next to the number kept, records unknown when the metadata has none, and lists an allow-listed key that no comment held. Failure caught: a renamed upstream key that loses data without a trace.
  - 1,200 comments with a maximum of 500 keep the first 500 in order and state the counts. Failure caught: an unbounded file or a silent cut.
- [x] 2.2 Add `--file`, `--info`, `--kind`, `--discussion-scope` and `--discussion-category`: local checks, the shared record mapping, the address and id rules, and the upload of unchanged bytes with the true container type. Verify with seven tests:
  - With `yt_dlp.YoutubeDL` replaced by a stub that fails the test, and every outbound socket denied, `--file` saves. Failure caught: a change that routes `--file` through the downloader or opens a connection to the site.
  - An invented processed metadata file (with `webpage_url`, `epoch`, `availability`, `comment_count` and `comments`) gives the expected seven-key record. Failure caught: a mapping tested only on the dict that the download path reads, and never on the file the person has.
  - A short link with a share token and a watch link, with the same `webpage_url`, file under one address, and no token is stored. Failure caught: two Sources for one item, or a stored share token.
  - A short share link whose own id is a token stops with `LINK_FILE_MISMATCH` and the message names the post's full address. Failure caught: a share link filed under a token that names no item, or a refusal that names no fix.
  - A metadata file for another item, one with a foreign `webpage_url`, and one for a link with no URL match stop with `LINK_FILE_MISMATCH` and send nothing. Failure caught: a copy filed under the wrong link.
  - For an extractor with no id group, a metadata file whose canonical `webpage_url` equals the canonical link gives a record with the metadata's `id`. One whose `webpage_url` differs files under the link as given with no record, and the first line says so. Failure caught: a record that carries another item's id.
  - The kind comes from `--kind`, else from the matched row. With neither, the command stops with `KIND_REQUIRED` and sends nothing. Failure caught: a kind that the code invents.
  - A transport stream named `.mp4` uploads with the same hash and the `.ts` type. Failure caught: a remux of a person's file.
- [x] 2.3 Run the pre-check with the hash and stop on the right matches. File the discussion as Evidence before the media upload and before `save_source`, and cache its file and page. The order is a limit of the held store: a session may hold no more bytes than its largest single hold, so the small comments file cannot be held beside the media file. Verify with five tests:
  - A link-only Source at the address, then `--file`: the copy is filed as a new Source, and the first line says that the earlier note stays. Failure caught: a copy that is refused because of a note.
  - An original at the address: "Already saved" opens no upload ticket and files no discussion. Failure caught: bytes sent for a link that is saved.
  - The same public bytes under another address stop before the upload and file no discussion page. The same bytes raw-protected store their own copy. Failure caught: a discussion that no Source points to.
  - A failure of `save_source` after the discussion page exists, then a rerun, gives one discussion page and one Source with the pointer. Failure caught: a duplicate or an orphaned discussion.
  - A service that refuses `sources.by_url` with an unexpected `sha256`, with the text that the shipped dispatcher gives, gets the pre-check again without it. The media file is filed without a discussion and the output names the lost byte check. Failure caught: a public save that fails against an older service, or loses the check without a word.
  - A pre-check refusal that is not that one stops with `SAVE_REFUSED` before any upload. Failure caught: a refusal read as "not saved yet", which files a second Source.
- [x] 2.4 Send `raw_protection` unless the metadata states `public`. Verify with one test over `public`, `unlisted`, `subscriber_only`, an unknown value and a missing value: only `public` sends no protection for the Source and the discussion page. Failure caught: unlisted or paid content filed without owner-only protection.
- [x] 2.5 Write the first output line and the marked diagnostics. Verify with one end-to-end test against an in-process service. A metadata file that holds signed addresses, headers, cookies and thumbnails sends none of them to the service, the output or a log. The first line states the file, the comments kept and that nothing was downloaded. The diagnostics name `dataset.query`. Failure caught: a leak of data that the person never meant to share.

## 3. Guidance

- [x] 3.1 Add skill text to `src/evermatter/_scaffold/_Schema/references/tools.md` ("Save the media behind a link") and to `workflow-skills/evermatter-ingest/SKILL.md`. State these points:
  - The text covers a media file that the person already holds. The agent runs no downloader and downloads nothing.
  - The agent names no downloader and no downloader flags. It passes the downloader's metadata file with `--info` only when the person holds one, and it never writes one. That file includes the comments when the person had them fetched.
  - The agent files the result with `evermatter save <link> --file <path> --kind <slug>`, adding `--info <metadata file>`, and picks the kind from what the material is.
  - `--file` needs the `[link]` extra.
  - The metadata file must belong to the link: the agent passes the file written for this link, or the post's full address as the link.
  - The comments are found through their dataset card and read with `dataset.query`. Recall does not search them.
  - A client with no shell uses the upload page of the existing text, which files no link record or discussion.
  - Evermatter itself downloads only what the pack allows.
  
  Keep the scaffold generic: it names no downloader. Pin every install line with `<exomem-release>`. Regenerate the copies with the package-skills and cloud-plugin builds, which re-stamp the skill-contract files. Verify: the scaffold no-leak test passes and the privacy gate `scripts/validate-public-artifacts.py --repository` passes.
- [x] 3.2 Run one small real-model check of the skill text before merge, as `eval-loop` sets out. It runs on the subscription with `claude -p --model sonnet`, no API key and no metered spend. The two skill files are the system prompt, the agent has no tools, and it only states the commands it would run. Nothing executes and no service is touched. Cases, all invented: (a) the person holds a video and the metadata file that their downloader wrote for its link; (b) the person holds the video and no metadata file; (c) the person gives a link to a provider whose row keeps only the link and holds no file. Arms: the skill text at `origin/main` (7898fa8fc5) and the text at this change. Two repeats each make 12 runs. The author wrote the key from this spec before the runs and judged the answers; no second judge read them. Verify: the new arm is at least as good on every case and correct on (c). Result: the new text was at least as good as the earlier text on every case and correct on (c). The first (c) answers kept `--browser` from step 1 of "Save the media behind a link". This change now scopes that step to a row that keeps the original, and (c) ran again on the new arm: the answers then gave the plain `evermatter save <link>`. The outcome grade (O: the command files what the key names and nothing is downloaded) was written after one discarded smoke run showed that flag, so it is not blind to it. The per-case answers and counts are kept privately. The check shows the wiring of the text on one model with two repeats, not a rate. After review, the skill text stopped naming a downloader, so the check ran again on the final text: cases (a) and (c), plus (d), in which the person's earlier `--file` save was refused because the metadata did not tie to the link. New arm only, two repeats, six runs. The key was written from this spec before the runs, and Claude Opus, which wrote neither the key nor the answers, judged them blind. Result: every answer passed on outcome and exact command under the key's default reading; the judge noted two key phrases that a stricter reading would grade lower, and both readings are kept privately.
- [x] 3.3 Add one file under `user-notes/`, written as `user-notes/README.md` says.

## 4. Acceptance and closure

- [x] 4.1 Fetch a real video and its metadata with comments, using the person's own downloader, from a provider whose row keeps only the link. Then run the command with `--file`, `--info` and `--kind` against the full service surface, with every other address refused in the process. Verify:
  - The Source holds the original, the provider fields and a `discussion` pointer.
  - The discussion page holds the reduced comments and their counts, with no author id and no address, and `dataset.query` reads it.
  - A rerun says "Already saved".

  Keep the evidence in a private run record, and put no paid content in the repository or a log. The run used the service in process with a synthetic identity, as `tests/test_link_save_file.py` does. A personal service needs its owner's browser sign-in for a new command line, and a service with no sign-in refuses file uploads, so neither was part of this proof.
- [x] 4.2 Archive this change with `openspec archive` once task 4.1 is done. `add-link-capture` is archived (63dc73d27e), and this change's delta is already refreshed against the canonical `link-capture` spec, including its five modified requirements. Verify: the strict gate passes before and after the archive.
