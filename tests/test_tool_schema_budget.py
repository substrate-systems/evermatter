"""The MCP tool surface stays under a committed byte budget.

Clients that resend every tool schema each turn pay for whatever prose a
description carries, so the complete wire surface has a total budget and a
per-tool ceiling (`openspec/changes/shrink-tool-descriptions`). Raise a ceiling
deliberately, in the diff that needs it, never as a side effect.

Sizes are the compact UTF-8 JSON bytes of each tool's wire object, measured by
`scripts/measure-tool-schema-bytes.py` so the script and this gate cannot
disagree.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path

import pytest
from fastmcp.server.dependencies import without_injected_parameters
from fastmcp.tools.function_parsing import get_cached_typeadapter  # noqa: F401
from test_mcp_schema_fidelity import _build_server

REPO_ROOT = Path(__file__).resolve().parents[1]

# Measure tool-object bytes with scripts/measure-tool-schema-bytes.py, excluding RPC framing.
# The surface is 24 typed tools and two doors, and every ceiling rounds up to 50 bytes. The complete local
# wire measures 29,115 B, so the budget is 29,150 B. `recall_context`'s `native_skills`, which a hook fills so the
# skills catalogue omits what the client already loads, took 162 B. The door operations `imports.file`, `review.held` and
# `maintenance.held_resolve` add 56 B to the two door enums. `cancel_uploads`, which frees a caller's own waiting
# uploads, added 581 B, and the passage knobs of `save_source` and `search_memory` 45 B. The wire measured 28,779 B
# before the one `review` string that carries a profile preview's proof on `create_note`, `edit_note` and
# `add_observation`; that string added 336 B, 112 B each. The door operation `maintenance.convert_originals`, the
# owner's conversion into shared original storage, added the last 64 B to the two door enums.
# `save_source.document_form`, the form of a Source as a record of a work, added 121 B (compact JSON). The door
# operation `media.replicate`, the owner's copy of every original to a declared store, added 18 B. Raise a
# ceiling deliberately, in the diff that needs it.
# `save_source.options.custody_only`, keep a handed file for safekeeping only, added 12 B on 2026-11-18
# (keep-handed-files-as-sources).
# The door operation `maintenance.capture_metadata`, the owner's metadata-only capture backfill, added 62 B to the two
# door enums on 2026-11-20 (index-capture-metadata).
# The Records routes that agents act on at the moment they choose a tool added 118 B on 2026-11-22
# (capture-structured-work-automatically): `create_note` names add_record for compared or tracked named items, and
# `add_record` says one row per item with the user's words, the agent's proposals and outside claims in separate
# fields. Real-model acceptance showed agents never loaded the skill that carried these rules.
# The same day, add_record's row-key rule became 'key rows by item and date when an item recurs' (+16 B): the
# vaguer 'per item and occasion' still produced item-only keys that overwrite a recurring item's earlier dated row.
# `edit_record.options`, the knob that carries `new_fields` as `add_record.options` already does (the server's additive
# field change under proactive_capture), added 68 B (compact JSON) on 2026-11-22. `add_record` grew none: `new_fields` rides
# its existing `options`, and the refusal that names the call teaches it.
# The per-file `diarize` speaker-label choice on the `save_source` and `save_evidence` file handles added 212 B on
# 2026-11-22 (add-media-processing-policy).
# The door operation `review.queued_write`, reading a save the service queued while it was busy, added 22 B to the
# `inspect_memory` door enum on 2026-11-23 (accept-busy-writes-durably).
# The door operation `curation.relocate`, which derives and seals the plan that moves or renames a set of pages,
# added 20 B to the write door's enum on 2026-11-22 (relocate-pages-in-one-curation-call).
# The read operation `inspect_name_drift`, which lists pages whose file name no longer follows
# their title,
# added 23 B to the read door's enum on 2026-11-23 (align-names-with-titles).
# `edit_note`'s claim-level family — `supersede_observation`, `assess_observation` and
# `link_observation` plus their `unit`, `span`, `verdict`, `check_by`, `kind` and `as_of` fields —
# added 1,067 B on 2026-11-24 (add-unit-level-supersession): one claim inside a note now supersedes,
# assesses and links at unit level instead of needing a whole new page. `supersede_note` gained a
# one-line pointer to it (+73 B).
# Proof files saved in one call added 166 B on 2026-11-24 (keep-proof-attachments-by-default): `upload_files` takes
# `scope`, `category` and `description` so an evidence send saves on arrival instead of needing a held-handle save,
# and `save_evidence` says to keep proof in the turn it arrives.
# `search_memory.file_types`, which lets an agent restrict a search to pictures and tells it to search both ways
# when unsure, added 203 B on 2026-11-24 (add-images-only-search).
# `add_observation`'s `verdict`, `as_of`, `until` and `check_by` say they need a rich `kind`, which a compact add
# refuses them without, added 77 B on 2026-11-25 (compact-add-metadata-refusal). Its `links` now says that a compact
# observation keeps only a source citation, such as a `derived_from` link to a saved Source or Evidence page, and every
# other relation needs a rich kind, which added 160 B the same day.
# The door operation `maintenance.path_variants`, the owner's preview and merge of folder splits that block an
# export, added 43 B to the two door enums on 2026-11-25 (merge-vault-folder-splits).
# The door operations `media.attach_speech` and `media.rename_speakers`, an owner's agent attaching a speech result it
# computed and naming the speakers after the fact, added 41 B to the write door's enum on 2026-11-25
# (keep-speech-results-in-cloud).
# Search by person added 205 B on 2026-11-27 (add-face-search): `search_memory.people` 165 B, and the owner's door
# operations `faces.status`, `faces.set` and `faces.name` 40 B to the two door enums. `faces.delete`, which erases
# the face store, added 15 B to the write door's enum the same day. The wire measures 31,963 B.
# `add_observation`'s `as_of` and `until` now say that a dated observation with no `kind` saves in a dated block, `edit_note`'s
# `as_of` says that dating a compact unit moves it to a dated block, and `unlinked_reason` says that only active pages of a
# compiled type take a link review, in `add_observation`, `create_note`, `edit_note` and `supersede_note`.
# Together they added 315 B on 2026-11-27 (default-dated-observations-to-a-rich-kind): the wire measures 32,278 B, and
# their four ceilings rise to 1,940 B, 1,900 B, 3,760 B and 1,410 B, and the total to 32,300 B.
# The optional `sensitivity` list on `create_note`, `save_source`, `save_evidence`, `save_episode` and `add_record`, through which the
# agent that reads the material names its classes, added 739 B on 2026-11-25 (classify-sensitive-material-at-capture).
# The door operation `files.classify`, which changes a kept page's classes later without touching its bytes, added
# 31 B to the tool surface the same day, 21 B of it in the two door enums (classify-sensitive-material-at-capture).
# With the dated-observation wording above, the wire measures 33,051 B, and the `create_note` ceiling rises to 2,060 B.
# The per-file `tracks` declaration of separate microphones on the `save_source` and `save_evidence` file handles added
# 328 B on 2026-11-27 (keep-speech-results-in-cloud): with the `sensitivity` list above, the wire measures 33,379 B,
# the two ceilings rise to 1,850 B and 1,650 B, and the total to 33,400 B. The handle names the shape that
# `media.process` publishes, in 164 B each.
# `response_detail` (compact|full) on recall_context added exactly 176 wire B on 2026-12-01
# (speak-plainly-to-agents) — the only growth the design's budget decision allows.
# Publishing the leaf's own save_episode contract (subject required, worked_on, decided, per-item
# length and count bounds) grew the wire to 33,867 B on 2026-11-30 (speak-plainly follow-ups);
# the total rounds the measurement up to 10.
# `memory_settings` (add-plain-settings-tool) added 1,009 wire B and the five moved door
# operation names left the door enums; the wire measures 34,783 B, the tool's ceiling is its
# measured size rounded up to 10, and the total rounds the measurement up to 10.
# `about`'s item bound on save_episode and the two envelope settings memory_settings gained
# (link_suggestions, structure_suggestions) grew the wire to 34,808 B (PR #3477 review
# follow-ups); each ceiling rounds the measurement up to 10, and so does the total.
# `upload_files.files`, the attached file handles the call routes through the save tools, and the read door's
# `uploads.status` operation joined on 2026-11-30 (route-attachments-on-upload).
# `effective_at` on `add_record` and `edit_record`, `corrects` in `edit_record.options` and
# `query_records.timeline` added 456 B (record-value-timeline). Merged with this file's own growth the
# wire measures 36,006 B and query_records 1,322 B; the total and that ceiling round up to 10.
# The door operation `maintenance.markdown_originals`, the owner's repair of Markdown originals stored as `.md.bin`, added
# 55 B to the two door enums (extract-legacy-markdown-originals); the wire measures 36,061 B, and the total and
# `inspect_memory` round up to 10.
# The read door's `sources.by_url` operation (add-link-capture) took the wire to 36,078 B and inspect_memory to
# 2,345 B; both round up to 10. With recall_context's later growth the total again rounds the wire up to 10.
# `upload_files` declares an Evidence file name with an exact size for allowance admission before the ticket
# is issued, adding 77 B; the wire measures 36,162 B and the total rounds it up to 10.
# The weak-relation preview wording also counts toward the wire budget.
# `query_records.options` names `detail`, and `more` tells callers to resend the same query.
# Each fragment reply explains how to reassemble the row.
# `add_record.held` names the full held id that resumes a held row (2026-12-05, save-path-answers).
# `recall_context.repository`, the key of the session's origin remote that a hook sends so a project's goals reach a
# session in its repository, added 78 B on 2026-12-05 (serve-goals-for-the-working-subject).
# The same change lets an agent bind a repository or a folder to its project without computing a hash: `repository`
# takes the remote URL as well as the key, `workspace` says that a registered project key serves that project's
# profiles, and the two doors list `schema.bind_project`, `schema.unbind_project` and `schema.preview_binding`.
# `upload_files.uploads`, up to eight files with their own name, size, digest and caption in one call, added 457 B on
# 2026-12-05 (keep-originals-until-the-disk-is-full) with no prose beyond the field's own line; the total rounds
# the merged wire up to 10.
# `save_source` says that a title and an https `url` alone fetch the link (2026-12-06, acquire-sources-from-links); the
# total and the save_source ceiling round the measured wire up to 10.
# The write door's `maintenance.collections` operation, the owner's import of a file collection into the store
# (make-vault-store-canonical D16), adds to manage_memory; the total rounds the merged wire up to 10.
# The door operations `maintenance.rewrite_identity` and `maintenance.rollback_identity`, the owner's rename of the
# stored note identity key and its reverse, add 63 B to each of the two door enums, 126 B in all
# (rename-stored-identifiers-to-evermatter); the total rounds the merged wire up to 10.
# save_episode's `about` names the page-ref shape and the refs it refuses, 26 B on 2026-12-09: agents had passed
# project anchors and map refs there. The total rounds the merged wire up to 10.
# `upload` on `save_source` and `save_evidence` keeps a disk file in one call, and the save descriptions name it
# so that agents stop hashing the file themselves (keep-a-sandbox-file-in-one-step); `upload_files` names itself
# for several files. The total rounds the merged wire up to 10.
# `decide_review_item` explains that a read-first save needs a new request after the agent reports the target.
# Its ceiling and the total round the resulting wire size up to 10.
# With the read-first wording of `decide_review_item` merged beside `upload`, the total rounds the merged wire up to 10.
# `create_note.content` and `add_observation.text` carry the one sentence that tells a client with no skill to wikilink
# each identity a text names and to create the Entity of the one it is about, 192 B each, counting the separating space (teach-linking-on-public-writes);
# the total and the `create_note` and `add_observation` ceilings round the measured wire up to 10.
# `save_source.options` names `link` (add-link-capture-local-file), so an agent that holds the person's own media
# file can attach its provider record; the total and the save_source ceiling round the merged wire up to 10.
# Each page-writing tool's description ends with the one sentence that says to confirm a save with read_page, upload_files
# included, and save_episode drops its per-line recap caps and takes the writer's `about` count (land-every-valid-save).
# The total and the `create_note`, `add_observation`, `save_source`, `save_evidence` and `upload_files` ceilings round
# the measured wire up to 10.
# `add_plan_item` and `edit_plan_item` name window_start and window_end for a day or period, so the recall agenda can
# list it (carry-dated-agenda-in-recall); the total and both ceilings round the measured wire up to 10.
# `memory_settings.more`, which pages the owner's list of removed items (derive-sensitivity-lineage), added 102 B.
# The `change` text dropped its repeat of the tool's "only when the person asks", and `context` says its limit in
# fewer words, so memory_settings grew 23 B and the total and its ceiling hold.
# Domain packs share the read and write tools; `media.attach_readings` joined the write door's enum on 2026-12-13
# (keep-originals-exact-to-the-agent), 18 B. The read door's `media.audio` operation, a recording's sound measured
# over a range with an excerpt link (serve-media-moments), adds 14 B.
# save_source says when to keep a file unasked on 2026-12-15, because clients that see only the MCP tools get no
# setup-written instruction (keep-shown-files-unasked), 200 B. The total and the save_source ceiling round it up to 10.
# save_source names the silent level on 2026-12-15, so an owner who set capture to advisory is not told to keep
# shown files unasked (capture-next-batch), 9 B.
# `observations.move` and `observations.embed` joined the read door's enum on 2026-12-15, so an MCP client can preview a
# move or an embed before it lands a line on a profile (relocation preview), 41 B. Round the total and the
# inspect_memory ceiling up to the next 10 bytes.
# `records.refresh_source` and `records.deliver_list` joined the write door's enum (add-connected-sources), 48 B,
# and the door's description names them in one sentence, 139 B: a real model asked to pull a person's listens found
# neither operation from the enum alone.
# On 2026-12-14 (skill-lifecycle) edit_note gained the `revert` action and its `revision` field, create_note names the
# skill type, and manage_memory names a skill's files; the merged wire was then 40,343 bytes.
# The seven tools that create an item carry rule 3 on 2026-12-18 (serving-vault-identity, "Each tool that creates an
# item carries the ask"), 924 B: an agent that loads no skill saved into the memory it read last, and on a real-model
# run it asked first only once the tool it called said so. The server instructions sit at their fixed cap. Each
# ceiling and the total round up to the next 10 bytes.
# `memory_settings.domain`, which resets one domain's saving value, and the `why` text that now covers a domain change
# added 90 B on 2026-12-17 (scope-capture-to-the-subject); the merged wire is 41,357 bytes.
# `recall_context.repositories`, the repositories a task works in so that each one's project serves its goals, added
# 156 B on 2026-12-17 (serve-the-profiles-of-the-work).
# `add_observation.category` and `edit_note.category` take one category or a list of them, primary first, and an
# edit that omits it keeps the unit's categories (type-units-with-several-categories D8). Round the total and the
# add_observation ceiling up to the next 10 bytes.
# `add_record` and `edit_record` say to keep each measured number in its own number field named with its unit
# and to list a missing field's name in new_fields (capture-structured-work-automatically), 158 B each on 2026-12-20:
# a number left in prose cannot be compared or summed later. Round the two ceilings and the total up to the next 10 bytes.
# `save_evidence` gained `title` and `domain`, and `create_note` gained `domain`, on 2026-12-21
# (capture-what-files-and-decisions-say): a photo's page was titled by its file name and a note's subject never
# reached its topics. `domain` carries a length bound, as `title` does, so a caller cannot send an unbounded key.
# The standing-decision instruction in `recall_context` adds about 125 bytes; widening it to the four decision
# points and the reserved classes adds 163 more.
# `add_record.new_collection.references` and `options.references` link a new collection or field to an existing one,
# the measured-number rule names `{value, unit}`, and `records.save_view` joins the write door (make-collections-
# relational, 2026-12-21): a link or a unit an agent cannot see in the schema is one it never declares. Round the
# three ceilings and the total up to the next 10 bytes.
# An upload reply carries `send` values and no command (return-upload-values-not-commands): `upload_files` says to send each
# file with the skill's upload block and that a skill expecting a command in the reply is out of date, about 110 B; the save
# tools' `upload` field and `download_files` changed by a few bytes. Rebased onto main of 2026-12-22, the merged wire is
# 43,254 bytes. Round the total and the upload_files ceiling up to the next 10 bytes.
# `add_observation.category` lists the shipped core categories from the registry, with the pack's `contrast` line
# where one exists, and says when to list two keys (name-near-categories-and-list-signals D8): an agent filed a
# statement that both states something and sets a limit under one key. `edit_note.category` points to it.
# `search_memory` names `list_categories` among its rare settings (D7). The merged wire is 43,704 bytes. Round the
# total and the add_observation ceiling up to the next 10 bytes.
# `search_memory` also names `widen_categories` among its rare settings (relate-signals-and-widen-search D6). The
# merged wire is 43,722 bytes, and the total is set to it.
# The pack's `fact` and `constraint` entries gain a `contrast` line that a stated fact with a limit drawn from it
# lists both keys, fact first (name-near-categories-and-list-signals task 1.2): a capture run filed such a line
# under one key. The merged wire is 43,884 bytes, and the total and the add_observation ceiling are set to it.
# Merged with main of 2026-12-24, whose tool wording grew by 6 bytes since the last merge: the merged wire is
# 43,890 bytes, and the total is set to it.
# The media link description in `save_source` (ingest-media-links) adds to that: the merged wire is 43,304 bytes
# and save_source 3,012. Round both up to the next 10 bytes.
# Merged with main of 2026-12-26, with that link description: the merged wire is 43,934 bytes, and the total is set
# to it.
# The plan tools name the shipped kinds and statuses (land-first-saves): an agent guesses `task` and `done` without
# them, and the help that the fields pointed at goes unread. With the reason of an unlinked note the merged wire is 43,458 B.
# Merged with that main: the merged wire is 44,088 bytes, and the total is set to it.
# The door operation `voice_prints.answer`, the owner's not-now, ignore or forget answer about a recurring unknown voice,
# added 22 B to the write door's enum (name-voices-and-terms-in-recordings). Round the total and the manage_memory
# ceiling up to the next 10 bytes.
# `supersede_note.by` names an existing note that replaces the older one (replace-a-note-by-an-existing-one), 86 B on
# 2026-12-26: without it, the only way to say that wrote a third note. Its description also carries what the schema no
# longer says, that title and content are needed without it. The merged wire is 43,544 bytes. Round the total and the
# supersede_note ceiling up to the next 10 bytes.
# `download_files` names `fetch`, its ticket and the skill's fetch command (fetch-cloud-originals-with-a-ticket):
# a client without the skill has no other text on it. Round its ceiling up to the next 10 bytes.
# `search_public_transcripts` finds what public videos say about a question and reads it without saving (2026-12-25,
# research-a-question-across-videos). It is one tool with seven short fields, under 970 B in all: an operation of the read door
# would mark that door as reaching outside, so a client could ask the person before every read of memory.
# With both, the merged wire is 44,461 bytes. Round the total up to the next 10 bytes.
# With the search result level as well, the merged wire of 2026-12-28 is 45,091 bytes, and the total is set to it.
# With the text of `download_files` as well it is 45,171 bytes.
# `create_note.fields` says which fields a skill takes, 78 B on 2026-12-28: agents sent a skill without its summary,
# then with fields that a skill refuses. The wire is 45,249 bytes.
# `save_source` says what to do with a voucher, a ticket, a password or a payment card (let-the-person-decide-on-codes), and
# `save_evidence` points to it: each kind of code has its own rule. It also says how to hide a code and
# what to do without a file. The wire is 45,951 bytes.
# `add_observation` corrects a line with `replaces` (a-correction-adds-a-line), and `edit_note` lists that action no more: a
# client that refuses marked tools stopped every correction. `replaces` also says when to
# leave it out: an agent named the nearest older line for something that memory did not hold. The wire is 46,138 bytes.
# The plan tools and `save_source` name the day to act by, the true last day in the title and what an extension changes
# (2026-12-28, warn-before-things-end): a chat app without the skill reads nothing else. The longer rule is in
# read_instructions, which costs no wire. The wire is 46,352 bytes.
# With `voice_prints.answer` as well it is 46,358 bytes.
# `save_source` names a pasted article beside a shown file, and `save_episode` says that a recap keeps no article or link:
# an app without the skill answered from the pasted text and kept only a recap. The wire is 46,460 bytes.
# `add_plan_item` asks for the owner of somebody else's promise, because the first list of a memory counts a plan
# without an owner as the person's own (start-every-memory-with-a-plan-list). The wire is 46,508 bytes.
# The plan tools name `window_end` for the day to act by and `last_day` for the last day (raise-what-ends-first): the
# `edit_plan_item` ceiling follows its size, and the total stays.
# The read door names `saves.on_day` for "what did you keep today?" and "did you save X last week?"
# (show-what-was-kept), because no opening rule of the connector does, 105 B. The wire is 46,613 bytes.
TOTAL_BUDGET = 46_613

#: Per-tool ceilings for the tools that discovery lists.
TOOL_CEILINGS: dict[str, int] = {
    "add_observation": 2970,
    "add_plan_item": 930,
    # Plain wording (speak-plainly-to-agents): ceilings follow measured size; the total stays fixed.
    # `held` names the full held id, 1,577 B (2026-12-05, save-path-answers).
    "add_record": 2200,
    "cancel_uploads": 600,
    "create_note": 2710,
    "decide_review_item": 1200,
    "download_files": 650,
    # Claim-level supersede/assess/link actions joined edit_note on 2026-11-24
    # (add-unit-level-supersession).
    "edit_note": 3760,
    "edit_plan_item": 880,
    "edit_record": 1300,
    # inspect_name_drift joined the read door on 2026-11-23 (align-names-with-titles); faces.status on 2026-11-27
    # (add-face-search) took it to 2,265 B. `files.classify` joined the read door's preview enum on 2026-11-25
    # (classify-sensitive-material-at-capture).
    # `pack.list` and `pack.preview` share the read door (add-domain-packs).
    "inspect_memory": 2660,
    "list_review_items": 800,
    # faces.set, faces.name and faces.delete joined the write door on 2026-11-27 (add-face-search): 2,679 B.
    # `files.classify` joined the write door on 2026-11-25 (classify-sensitive-material-at-capture).
    # `maintenance.collections` joined the write door (make-vault-store-canonical D16): 2,761 B.
    # `maintenance.rewrite_identity` and `maintenance.rollback_identity` joined it
    # (rename-stored-identifiers-to-evermatter): 2,824 B.
    # `pack.install`, `pack.upgrade`, `pack.disable`, `pack.enable` and `pack.export` joined the write door
    # (add-domain-packs): 2,897 B.
    # `media.attach_readings` joined it (keep-originals-exact-to-the-agent): 2,921 B.
    # `records.refresh_source` and `records.deliver_list` joined it, and its description names them
    # (add-connected-sources): 3,108 B.
    # Its description names a skill's files (skill-lifecycle): 3,148 B.
    # `voice_prints.answer` joined it (name-voices-and-terms-in-recordings): 3,190 B with the operations that joined before it.
    "manage_memory": 3190,
    "memory_settings": 1080,
    "query_plan_items": 1050,
    # `options` names `query`, the typed version-1 query that a derived collection also answers, added 32 B on
    # 2026-11-25 (legacy arguments on a derived collection).
    "query_records": 1380,
    "read_instructions": 780,
    "read_page": 800,
    # `repositories` took it to 3,206 B on 2026-12-17 (serve-the-profiles-of-the-work); the standing-decision
    # instruction to 3,329 B, and its four decision points and reserved classes to 3,492 B.
    "recall_context": 3500,
    # The writers release names a page as `evermatter://`, 4 B longer than `exomem://`, in one save_episode
    # description (rename-stored-identifiers-to-evermatter): 1,601 B. `about` naming the page-ref shape and the refs
    # it refuses took it to 1,627 B on 2026-12-09. The sentence that a recap keeps no article or link took it to 1,739 B.
    "save_episode": 1740,
    "save_evidence": 2790,
    # The one-call fetch sentence (acquire-sources-from-links), `options.link` (add-link-capture-local-file)
    # and `upload` (keep-a-sandbox-file-in-one-step), and when to keep a file unasked (keep-shown-files-unasked).
    "save_source": 3710,
    # `people`, the restriction to pictures of named people, took it to 1,401 B on 2026-11-27 (add-face-search).
    "search_memory": 1450,
    # A pointer to edit_note's supersede_observation joined 2026-11-24
    # (add-unit-level-supersession).
    "supersede_note": 1490,
    "upload_files": 2590,  # the declared Evidence `filename` (declared-upload-allowance); `uploads` (2026-12-05)
    "search_public_transcripts": 970,
}

#: A Cloud cell serves the local surface minus the tools it withholds plus the Cloud-only
#: control-plane tools, so its budget is the local one re-based on exactly those differences.
#: The only new numbers are the ceilings of the two tools that no other surface lists.
# Plain wording (speak-plainly-to-agents): ceilings follow measured size; the total stays fixed.
CLOUD_ONLY_CEILINGS: dict[str, int] = {
    "observe_transfer": 2160,
    "transfer_memory": 1650,
}


#: A server without a key for the outside service does not list this one, so it is in no total above.
KEYED_CEILINGS: dict[str, int] = {"read_public_page": 1280}


def _cloud_total_budget() -> int:
    from evermatter import commands
    from evermatter.public_surface import public_surface

    surface = public_surface()
    ordinary = set(surface.listed_names(commands.product_commands_for("mcp")))
    cloud = set(surface.listed_names(commands.product_commands_for("mcp", cloud=True)))
    withheld = sum(TOOL_CEILINGS[name] for name in ordinary - cloud)
    return TOTAL_BUDGET - withheld + sum(CLOUD_ONLY_CEILINGS.values())


def _measure_module():
    spec = importlib.util.spec_from_file_location(
        "measure_tool_schema_bytes", REPO_ROOT / "scripts" / "measure-tool-schema-bytes.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    return _build_server(monkeypatch, tmp_path)


def _wires(server) -> list[dict]:
    return [
        tool.to_mcp_tool().model_dump(mode="json", by_alias=True, exclude_none=True)
        for tool in asyncio.run(server.list_tools())
    ]


def test_total_wire_bytes_stay_under_budget(server) -> None:
    rows = _measure_module().measure(_wires(server))
    total = sum(row["total"] for row in rows)
    worst = ", ".join(f"{r['name']}={r['total']:,}" for r in rows[:5])
    assert total <= TOTAL_BUDGET, f"tool surface is {total:,} B, budget {TOTAL_BUDGET:,} B; largest: {worst}"


def test_every_tool_stays_under_its_ceiling(server) -> None:
    rows = _measure_module().measure(_wires(server))
    unbudgeted = sorted(row["name"] for row in rows if row["name"] not in TOOL_CEILINGS)
    assert not unbudgeted, f"tools without a ceiling: {unbudgeted}"
    over = [
        f"{row['name']}: {row['total']:,} > {TOOL_CEILINGS[row['name']]:,}"
        for row in rows
        if row["total"] > TOOL_CEILINGS[row["name"]]
    ]
    assert not over, "over ceiling: " + "; ".join(over)
    # The aggregate gate measures actual bytes; independent rounded ceilings include spare room.


def test_cloud_surface_stays_under_its_budget_and_ceilings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Cloud tool list is what a hosted client resends each turn; the local gates above
    never build it, so a Cloud-only tool could grow unmeasured."""
    rows = _measure_module().measure(_wires(_build_server(monkeypatch, tmp_path, cloud=True)))
    ceilings = {**TOOL_CEILINGS, **CLOUD_ONLY_CEILINGS}
    total = sum(row["total"] for row in rows)
    assert total <= _cloud_total_budget(), f"Cloud surface is {total:,} B, budget {_cloud_total_budget():,} B"
    unbudgeted = sorted(row["name"] for row in rows if row["name"] not in ceilings)
    assert not unbudgeted, f"Cloud tools without a ceiling: {unbudgeted}"
    over = [f"{r['name']}: {r['total']:,} > {ceilings[r['name']]:,}" for r in rows if r["total"] > ceilings[r["name"]]]
    assert not over, "over ceiling: " + "; ".join(over)


def test_a_key_for_public_pages_adds_one_tool_under_its_ceiling(server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = {wire["name"] for wire in _wires(server)}
    monkeypatch.setenv("EVERMATTER_SCRAPECREATORS_API_KEY", "k-12345")
    added = [wire for wire in _wires(_build_server(monkeypatch, tmp_path / "keyed")) if wire["name"] not in before]

    assert {row["name"]: row["total"] <= KEYED_CEILINGS[row["name"]] for row in _measure_module().measure(added)} == {
        "read_public_page": True}


@pytest.mark.parametrize("cloud", [False, True], ids=["local", "cloud"])
def test_served_door_admits_the_undo_and_revert_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cloud: bool
) -> None:
    """A byte ceiling pushes toward trimming a schema; a trimmed enum would refuse the undo."""
    wires = {wire["name"]: wire for wire in _wires(_build_server(monkeypatch, tmp_path, cloud=cloud))}

    operations = wires["manage_memory"]["inputSchema"]["properties"]["operation"]["enum"]
    assert {"curation.revert", "governance.undo", "files.revert_reclassification"} <= set(operations)


def test_published_schemas_do_not_advertise_optional_null(server) -> None:
    def walk(node, path):
        if isinstance(node, dict):
            for name, prop in node.get("properties", {}).items():
                if name in node.get("required", []):
                    continue
                assert prop.get("default", 0) is not None, f"default null at {path}/{name}"
                assert {"type": "null"} not in prop.get("anyOf", []), (
                    f"optional null arm at {path}/{name}"
                )
            for key, value in node.items():
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    for wire in _wires(server):
        walk(wire["inputSchema"], wire["name"])


def test_compaction_preserves_required_and_array_item_nullability() -> None:
    from jsonschema import validate

    from evermatter.command_surface import compact_input_schema

    nullable = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}
    schema = {
        "type": "object",
        "required": ["selected"],
        "properties": {
            "selected": nullable,
            "values": {"type": "array", "items": nullable},
            "optional": nullable,
        },
    }
    compact = compact_input_schema(schema)
    validate({"selected": None, "values": [None, "value"]}, compact)
    assert compact["properties"]["selected"] == nullable
    assert compact["properties"]["values"]["items"] == nullable
    assert compact["properties"]["optional"] == {"type": "string"}


def test_every_nullable_optional_parameter_still_accepts_an_explicit_null(server) -> None:
    """Dropping the null arm from the published schema must not narrow the server."""
    checked = 0
    for tool in asyncio.run(server.list_tools()):
        adapter = get_cached_typeadapter(without_injected_parameters(tool.fn))
        declared = adapter.json_schema()
        for name, prop in declared.get("properties", {}).items():
            arms = prop.get("anyOf") or []
            if {"type": "null"} not in arms or name in declared.get("required", []):
                continue
            try:
                adapter.validate_python({name: None})
            except Exception as exc:  # noqa: BLE001 - inspect pydantic's error locations
                locations = [error["loc"][:1] for error in getattr(exc, "errors", lambda: [])()]
                assert (name,) not in [tuple(loc) for loc in locations], (
                    f"{tool.name}.{name} rejects an explicit null: {exc}"
                )
            checked += 1
    assert checked > 0, "the check must reach at least one nullable parameter"


def test_cli_help_and_rest_point_to_the_contract_but_the_mcp_wire_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI and REST are not agent context: one pointer line, never on the MCP wire."""
    from starlette.testclient import TestClient

    from evermatter import semantic_authoring
    from evermatter.__main__ import main

    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "synthetic-test-key")
    server = _build_server(monkeypatch, tmp_path)
    pointer = semantic_authoring.CLI_REST_POINTER
    assert 'bootstrap(profile="full")' in pointer and "evermatter bootstrap --profile full" in pointer
    assert all(pointer not in str(wire) for wire in _wires(server))

    openapi = (
        TestClient(server.http_app())
        .get("/api/openapi.json", headers={"Authorization": "Bearer synthetic-test-key"})
        .json()
    )
    grouped_tools = {"create_note", "supersede_note", "edit_note", "observe_memory", "manage_memory_file"}
    for name in grouped_tools:
        assert openapi["paths"][f"/api/{name}"]["post"]["description"] == pointer
    assert "description" not in openapi["paths"]["/api/search_memory"]["post"]

    for name in sorted(grouped_tools):
        with pytest.raises(SystemExit):
            main([name, "--help"])
        assert " ".join(capsys.readouterr().out.split()).count(" ".join(pointer.split())) == 1, name
    with pytest.raises(SystemExit):
        main(["search_memory", "--help"])
    assert "Semantic authoring rules" not in capsys.readouterr().out


def test_a_schema_capture_leaves_the_callers_state_root_alone() -> None:
    """Run from an operator shell, the inherited state root is the live
    service's, and every capture left a `schema_vault-<digest>` directory in it."""
    caller_root = Path(os.environ["EVERMATTER_STATE_ROOT"])

    def entries() -> list[str]:
        return sorted(path.name for path in caller_root.iterdir()) if caller_root.exists() else []

    before = entries()
    assert _measure_module().wire_tools()
    assert entries() == before
