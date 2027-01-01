# Design

## Context

Substrate's Home already calls the cell's MCP endpoint through the gateway for levels and activity. The gateway already names the connected app in `x-exomem-app-id`, and the cell already relays a gateway notice as a tool-result field (`service_notice`). Primary source consulted: "Writing effective tools for agents" (pick-by-problem row "The model keeps misusing a tool/MCP surface"): a tool result should carry only the high-signal context the agent needs, in plain language.

## Decisions

### The cell is the one source of release notes

The notes ship inside the image that runs, so Home and the MCP line can never describe a release that the cell does not run. Substrate stores no notes and the release route gains no payload. Rejected: storing notes per release tag in Substrate. It adds a second copy, a contract on the deploy route, and a gap when the deploy collapses several releases into one.

### A note is a file, and its release comes from the tags

Each note is `user-notes/<name>.md`: YAML front matter between two `---` lines that holds a `title`, then one paragraph of at most 200 characters, written for a person who does not code. Home shows the title and opens the sentence from it. Front matter, not a first line, so a later field can join the title. The same front matter can name one of eight groups, and Home puts the changes that it does not show open behind one row for each group, over all the releases it shows. The eight are what a person looks for (finding, saving, lists, media, apps, privacy, speed, small fixes), not new or fixed, because nobody looks for a change by its kind. A note without a group still passes for now, so the pull requests that were open when groups arrived can merge; Home then shows it open or under "Other changes". PyYAML `safe_load` reads it: the pull-request check and the release job already install `markdown-it-py` by pip at the pin in `pyproject.toml`, and both now install `pyyaml` at the exact version in `uv.lock`, read with `tomllib`. The check requires a title of at most 48 characters on one line, plain text by the same CommonMark test as the sentence, with no trailing full stop, and names any other key. YAML reads some titles differently from what the author typed (`#` starts a comment, `Yes` is a boolean, a colon or a leading `@` is a syntax error), so the check also requires that an unquoted title reads back exactly as written, and otherwise says to put the title in double quotes. The generator reads a file without front matter as title null. The reason is a note merged without the check, since a published build runs the generator and the note tree from the same commit. A note belongs to the earliest version tag whose history contains the commit that added the file. A note that no tag contains yet belongs to the version being built. The generator writes `{"schema": 3, "releases": [{"version", "released_on", "notes": [{"title", "text", "group"}]}]}`, newest first, keeping the 20 newest releases that have notes. The tags decide membership. Each release's reconciliation writes the release's notes into a "What's new" section at the top of its changelog entry and deletes their files, so the folder holds only unreleased notes; the generator reads released notes from the release tags' trees, newest first, until the 20 newest releases with notes are complete. The check refuses a note added under a file name that an earlier note used, so a stale branch cannot bring a released note back. A released note then keeps the text it shipped with on Home for as long as its release is among the 20 newest with notes: a correction goes into the changelog only, and a note that skipped the check and breaks the shape rule is left out and its file deleted. A note is rarely corrected after merge, so a tidy folder is worth that. Renaming or moving a note file makes it a new file, which a later release announces again, so authors never rename one.

The format has one definition, `src/evermatter/release_notes_format.py`, which uses the standard library only. The cell imports it to read the file, and the generator loads it by file path, because the release build runs the generator without the package installed. The cell has one reader, which accepts schema 3 only, because writer and reader ship in the same image. The website's monthly email reads the released file itself, so it accepts schema 3 before this schema reaches main: a run on main also writes the missing file of an older release, in main's schema. The served `whats_new` payload stays additive: each release keeps `notes` as the list of sentences and gains `items`, the same notes as `{title, text, group}`, so any Home version keeps working and Home reads `items` when present. The generator checks the document it writes with that parser before it writes. The generator also applies the note shape rule: a note that breaks it is left out with a `::warning::`, and the build never fails for it, since the note may have skipped the pull-request check.

Closest maintained option: towncrier. It compiles fragments into a file and deletes them in a release commit, which conflicts with release-please owning the release pull request, so the release's reconciliation pull request takes that step instead. The gap is the version mapping, about one small script; the maintenance cost is that script and its test.

### The PR check asks for a decision, not a judgement

Whether a user would notice a change is a judgement, so no code decides it. The check only requires that a `feat`, `fix` or `perf` pull request either adds a note or states `User note: none`. A wrong firing costs one line in a PR body. The deciding types are the changelog types that `release-please-config.json` does not hide. The check reads them from that file in the trusted base checkout, so a type added there needs no second edit.

### One line per connected app after an upgrade

The cell keeps, per app id, the last version that app was told about. On a cloud cell with a canonical app id:

- An app with no row gets a row with the running version and no line. A new app hears nothing old.
- An app whose version is older than the running version gets the notes of every release after its version up to the running one. When there are any, the first JSON-object tool result carries `update_notice` = `{version, say}`. `say` begins "Tell the user once in this conversation: " and fits 400 characters. It names the product, gives the newest note's sentence (never its title), counts the others and points to What's new on Home. The row moves to the running version, also when there are no notes.
- The line is added only after the row write succeeds, so a failing store never repeats it on every call.
- The cell caches each app's version per process: one read per app per process and one write per app per upgrade.
- A call whose app is already at the running version takes no lock. The first call of an app after an upgrade takes a file lock for one small read and write, and a second concurrent call of the same app waits for it, finds the version recorded and carries no line. The lock covers only that write, never the reply.

### A missing notes file is unknown, not empty

The release workflow keeps `continue-on-error` on the generate step, because a notes failure must not block a release. The reconciliation's notes step fails open for the same reason: when it fails, that release's changelog entry gets no section, no note file is deleted, and the next reconciliation deletes them. An image then ships without the file. The cell treats a missing or unusable file as unknown: the section returns `releases: []` with `notes_available: false`, and `update_notice` does nothing, so no app's version moves past a release whose notes it never saw. The next image with the file tells every note since the app's version. A Cloud cell logs one cataloged warning when the file is missing or unusable; a development install has no file and logs nothing.

## Rollout

- The first reconciliation after the changelog step ships deletes every note that is already released. Only that release's entry gets a "What's new" section; older entries get none, and their release pages keep their notes.
- The note check runs the base revision's checker, which reads front matter as a second paragraph. So the change ships in two pull requests: the first adds the checker, the release build and the payload, and changes no note file; the second gives every existing note its title and runs the new checker.

## Risks

- A note written in internal language reaches users. Mitigation: the authoring rule in `AGENTS.md`, the PR template, and the blind review of each PR.
- An image built without history has no notes. Mitigation: the build job fetches tags; a missing file serves `notes_available: false` and never an error, and no app's version moves meanwhile.
