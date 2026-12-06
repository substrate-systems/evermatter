# Tasks

Each test below names the failure that only it catches. Each new test must fail with its change reverted before it stays. Every metadata file, comment and address in a test is invented: the repository holds no real comment.

## 1. Service

- [x] 1.1 Add the pointer entry `discussion` to `page-fields.yaml` (`role: pointer`, `carries: page-link`). Add the option `discussion` to `op_capture_source`, and write the pointer in the same write as the Source. Verify with three tests:
  - A Source saved with a readable discussion path holds the pointer. Failure caught: a Source that loses its link to the comments.
  - A path that names no Evidence page, or one the caller cannot read, is refused with `discussion` named, and no Source is stored. Failure caught: a half-saved Source.
  - A reader who may not see a raw-protected discussion page does not see the pointer. Failure caught: a link that discloses a protected page.
- [x] 1.2 Extend `sources.by_url` with three things. Add a `keeps_original` boolean for each Source. Add an optional `sha256` argument that returns the unprotected Source keeping those bytes. Add the three discussion settings (`EXOMEM_LINK_DISCUSSION_MAX_COMMENTS`, `_SCOPE`, `_CATEGORY`) with one reading function and the defaults 500, `links` and `discussions`. Verify with three tests:
  - A link-only Source and a Source with an original at one address return `false` and `true`. Failure caught: a link-only note that blocks the person's copy.
  - A hash of kept public bytes returns that Source, and a hash of bytes that only a raw-protected Source keeps returns none. Failure caught: a hash match that discloses or reuses a protected page.
  - A set maximum is returned, and a malformed maximum and a scope that is not one path segment return their defaults and log a warning. Failure caught: a service that rejects or loses the owner's setting.
- [x] 1.3 Rewrite the tool text of `save_source` so that `options` names `link` and `discussion` as well as the existing settings. The text says that `discussion` takes the reduced discussion that `evermatter save` builds. Then regenerate every artifact that reads tool text. Cost: the text counts against the tool-schema budget (`tests/test_tool_schema_budget.py`), and a regenerated descriptor reaches the plugin copies and the hosted pins. Verify: the budget, descriptor, schema-fidelity, plugin-sync and hosted-pin suites pass.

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
  - A metadata file for another item, one with a foreign `webpage_url`, and one for a link with no URL match stop with `LINK_FILE_MISMATCH` and send nothing. Failure caught: a copy filed under the wrong link.
  - For an extractor with no id group, a metadata file whose canonical `webpage_url` equals the canonical link gives a record with the metadata's `id`. One whose `webpage_url` differs files under the link as given with no record, and the first line says so. Failure caught: a record that carries another item's id.
  - The kind comes from `--kind`, else from the matched row. With neither, the command stops with `KIND_REQUIRED` and sends nothing. Failure caught: a kind that the code invents.
  - A transport stream named `.mp4` uploads with the same hash and the `.ts` type. Failure caught: a remux of a person's file.
- [x] 2.3 Run the pre-check with the hash and stop on the right matches. File the discussion as Evidence before the media upload and before `save_source`, and cache its file and page. The order is a limit of the held store: a session may hold no more bytes than its largest single hold, so the small comments file cannot be held beside the media file. Verify with five tests:
  - A link-only Source at the address, then `--file`: the copy is filed as a new Source, and the first line says that the earlier note stays. Failure caught: a copy that is refused because of a note.
  - An original at the address: "Already saved" opens no upload ticket and files no discussion. Failure caught: bytes sent for a link that is saved.
  - The same public bytes under another address stop before the upload and file no discussion page. The same bytes raw-protected store their own copy. Failure caught: a discussion that no Source points to.
  - A failure of `save_source` after the discussion page exists, then a rerun, gives one discussion page and one Source with the pointer. Failure caught: a duplicate or an orphaned discussion.
  - A service reply with no discussion settings files the media file without a discussion and says so. Failure caught: a command that fails against an older service.
- [x] 2.4 Send `raw_protection` unless the metadata states `public`. Verify with one test over `public`, `unlisted`, `subscriber_only`, an unknown value and a missing value: only `public` sends no protection for the Source and the discussion page. Failure caught: unlisted or paid content filed without owner-only protection.
- [x] 2.5 Write the first output line and the marked diagnostics. Verify with one end-to-end test against an in-process service. A metadata file that holds signed addresses, headers, cookies and thumbnails sends none of them to the service, the output or a log. The first line states the file, the comments kept and that nothing was downloaded. The diagnostics name `dataset.query`. Failure caught: a leak of data that the person never meant to share.

## 3. Guidance

- [x] 3.1 Add skill text to `src/exomem/_scaffold/_Schema/references/tools.md` ("Save the media behind a link") and to `workflow-skills/evermatter-ingest/SKILL.md`. State these points:
  - An agent with a shell on the person's own device may use the person's own downloader for material that the person asked for.
  - The agent names no downloader and no downloader flags. It uses the metadata file of the person's own downloader, and that file must include the comments when the person wants the discussion kept.
  - The agent files the result with `evermatter save <link> --file <path> --info <metadata file> --kind <slug>`, and picks the kind from what the material is.
  - `--file` needs the `[link]` extra.
  - The agent asks the person before it uses a login.
  - The comments are found through their dataset card and read with `dataset.query`. Recall does not search them.
  - A client with no shell uses the upload page of the existing text, which files no link record or discussion.
  - Evermatter itself downloads only what the pack allows.
  
  Keep the scaffold generic: it names no downloader. Pin every install line with `<exomem-release>`. Regenerate the copies with the package-skills and cloud-plugin builds, which re-stamp the skill-contract files. Verify: the scaffold no-leak test passes and the privacy gate `scripts/validate-public-artifacts.py --repository` passes.
- [ ] 3.2 Run one small real-model check of the skill text, as `eval-loop` sets out. Cost: 6 invented cases, 2 arms (the earlier text and the new text) and 2 repeats make 24 short agent runs on the subscription, with no metered spend. An agent that holds a shell and a request to keep a video should use the downloader, ask before a login, pass `--kind`, and file with `--file`. It should not hand-build the MCP sequence or read a cookie. Verify: the misuse is less likely than with the earlier text, on the same cases. Keep the run record privately. The real-model check runs as the post-release dogfood, an agent filing a real video by the shipped skill, and its runs are recorded there.
- [x] 3.3 Add one file under `user-notes/`, written as `user-notes/README.md` says.

## 4. Acceptance and closure

- [ ] 4.1 On the installed release, fetch a real video and its metadata with comments, using the person's own downloader, from a provider whose row keeps only the link. Then run `evermatter save <link> --file <path> --info <metadata file> --kind <slug>` against the personal service with the site unreachable from the device. Verify:
  - The Source holds the original, the provider fields and a `discussion` pointer.
  - The discussion page holds the reduced comments and their counts, with no author id and no address, and `dataset.query` reads it.
  - A rerun says "Already saved".
  
  Keep the evidence in a private run record, and put no paid content in the repository or a log.
- [ ] 4.2 Wait for the archive of `add-link-capture`, then archive this change. The owner of `add-link-capture` is the Effortless ingestion programme. Its task 6.1, a real-video acceptance that stays open, blocks that archive; its owner is asked to move 6.1 out. This task is ready when `add-link-capture` is archived and the canonical `link-capture` spec exists. Keep the four modified requirements until then. Then refresh this change's delta, including its four modified requirements, against the canonical `link-capture` spec, and archive this change with `openspec archive`. Verify: the strict gate passes before and after each archive.
