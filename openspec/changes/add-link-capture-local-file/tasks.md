# Tasks

Each test below names the failure that only it catches. Each new test must fail with its change reverted before it stays.

## 1. Service

- [ ] 1.1 Add the pointer entry `discussion` to `page-fields.yaml` (`role: pointer`, `carries: page-link`). Add the option `discussion` to `op_capture_source`, and write the pointer in the same write as the Source. Verify with three tests:
  - A Source saved with a readable discussion path holds the pointer. Failure caught: a Source that loses its link to the comments.
  - A path that names no Evidence page, or one the caller cannot read, is refused with `discussion` named, and no Source is stored. Failure caught: a half-saved Source.
  - A reader who may not see a raw-protected discussion page does not see the pointer. Failure caught: a link that discloses a protected page.
- [ ] 1.2 Add the setting `EXOMEM_LINK_DISCUSSION_MAX_COMMENTS` with one reading function and the default of 500. Return it from `sources.by_url` next to `max_upload_bytes`. Verify with one test: a set value is returned, and a malformed value returns 500 and logs a warning. Failure caught: a service that rejects or loses the owner's limit.
- [ ] 1.3 Rewrite the tool text of `save_source` for the `discussion` option, and regenerate every artifact that reads tool text. Verify: the descriptor, schema-fidelity, plugin-sync and hosted-pin suites pass.

## 2. Command

- [ ] 2.1 Reduce the comments with an allow-list, and bound them by the reported maximum and the upload limit. Check the key names against the pinned yt-dlp version first. Verify with three tests:
  - A comment with an author id, an avatar address, a profile address and an estimated timestamp leaves none of them in the discussion file. Failure caught: a private or URL-bearing field that leaves the device.
  - A relative time text is stored as text, with the capture time and its source, and no date. Failure caught: an invented date.
  - 1,200 comments with a maximum of 500, and a set that passes the upload limit, keep the first comments in order and state the counts. Failure caught: an unbounded file or a silent cut.
- [ ] 2.2 Add `--file` and `--info`: local checks, the shared record mapping, and the upload of unchanged bytes with the true container type. Verify with four tests:
  - With `yt_dlp.YoutubeDL` replaced by a stub that fails the test, and every outbound socket denied, `--file` saves. Failure caught: a change that routes `--file` through the downloader or opens a connection to the site.
  - The record for a metadata file equals the record that the download path builds from the same dict. Failure caught: two mappings that drift apart.
  - A metadata file for another item, and one for a link with no URL match, stop with `LINK_FILE_MISMATCH` and send nothing. Failure caught: a copy filed under the wrong link.
  - A transport stream named `.mp4` uploads with the same hash and the `.ts` type. Failure caught: a remux of a person's file.
- [ ] 2.3 File the discussion as Evidence after the media upload and before `save_source`, and cache its file and page. Verify with three tests:
  - "Already saved" with `--file` opens no upload ticket and files no discussion. Failure caught: bytes sent for a link that is saved.
  - A failure of `save_source` after the discussion page exists, then a rerun, gives one discussion page and one Source with the pointer. Failure caught: a duplicate or an orphaned discussion.
  - Identical bytes under another address keep the discussion page, and the first line names it. Failure caught: a discussion lost with the refused record.
- [ ] 2.4 Send `raw_protection` from the metadata's availability. Verify with one test over `subscriber_only`, `public` and a missing value: the Source and the discussion page are protected unless the value is `public` or `unlisted`. Failure caught: paid content filed without owner-only protection.
- [ ] 2.5 Write the first output line and the marked diagnostics. Verify with one end-to-end test against an in-process service. A metadata file that holds signed addresses, headers, cookies and thumbnails sends none of them to the service, the output or a log. The first line states the file, the comments kept and that nothing was downloaded. Failure caught: a leak of data that the person never meant to share.

## 3. Guidance

- [ ] 3.1 Add skill text to `src/exomem/_scaffold/_Schema/references/tools.md` ("Save the media behind a link") and to `workflow-skills/evermatter-ingest/SKILL.md`. State these points:
  - An agent with a shell on the person's own device may use the person's own downloader for material that the person asked for.
  - The agent files the result with `evermatter save <link> --file <path> --info <metadata file>`.
  - The agent asks the person before it uses a login.
  - Evermatter itself downloads only what the pack allows.
  
  Keep the scaffold generic and pin every install line with `<exomem-release>`. Regenerate the copies with the package-skills and cloud-plugin builds. Verify: the scaffold no-leak test passes and the privacy gate `scripts/validate-public-artifacts.py --repository` passes.
- [ ] 3.2 Run one small real-model check of the skill text, as `eval-loop` sets out. An agent that holds a shell and the person's request to keep a video should use the downloader, ask before a login, and file with `--file`. It should not hand-build the MCP sequence or read a cookie. Verify: the misuse is less likely than with the earlier text, on the same cases. Keep the run record privately.
- [ ] 3.3 Add one file under `user-notes/`, written as `user-notes/README.md` says.

## 4. Acceptance and closure

- [ ] 4.1 On the installed release, use the person's own downloader to fetch a real video and its metadata with comments, from a provider whose row keeps only the link. Then run `evermatter save <link> --file <path> --info <metadata file>` against the personal service with the site unreachable from the device. Verify:
  - The Source holds the original, the provider fields and a `discussion` pointer.
  - The discussion page holds the reduced comments and their counts, with no author id and no address.
  - A rerun says "Already saved".
  
  Keep the evidence in a private run record, and put no paid content in the repository or a log.
- [ ] 4.2 Archive this change with `openspec archive` after `add-link-capture` archives. Refresh the delta against the canonical `link-capture` spec first. Verify: the strict gate passes before and after.
