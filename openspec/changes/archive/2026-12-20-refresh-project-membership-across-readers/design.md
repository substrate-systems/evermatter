# Project membership and stored evidence

## Context

The ownership reader already collects individual project names. Some search and routing readers still treat an entire list as one name.
Stored page facts carry a rule version, but the store only schedules a full refresh for a change it tracks.
A collection's stored metadata records what the manifest reader understood when it wrote the version.

## Goals and limits

Keep one reading for each declaration. Respect the existing visibility rules, grant checks, history and page identities. Keep refresh work off request threads.

## Decisions

- Use the existing `all_projects` reader. It is the membership: the union of `project` and `projects`.
  Move ownership review's trimming to that reader. Drop blank names before counting distinct keys. Keep internal spaces and the existing case rules.
  Read every value that is compared with membership through the same trim rule: a policy scope, a filter operand and a memory contract scope.
  Ownership review asks only about a page whose whole membership is one name.
  Graph nodes, activation, entity and relation scoping need one project, the home project (`single_project`): a non-blank `project` key,
  whatever `projects` also lists, else the one name in `projects`. A `project` key that names several projects, or a page that names several only through `projects`, has none.
  Filter projection keeps field presence separate from its set of values. The lexical catalogue derives the same values through the page view.
- Record the page admission version with the existing store generations, including the cursor for an unfinished pass.
  A missing or different version requires a refresh. Advance the stamp only when the pass finishes or a complete import derives the store.
  Advance `page_admission.FACTS_VERSION` for this change. Version 4 preserved surrounding spaces, so it cannot prove the new membership.
  Each access decision still checks the individual row. The store stamp alone cannot certify the row.
- Refresh the semantic parser, lexical catalogue, context catalogue and working set index through their schema or parser generations.
  Use the existing batched pass, including its restart check.
  The admission generation gates project filters: a project-filtered search on a store-mode vault refuses as warming only while the stored admission version differs from the current one, and checks that before it can return a cached miss.
  A parser change leaves stored membership valid, so a project-filtered search answers through a parser pass with the existing `parser_pass` caveat.
  During refresh, return a current answer or the existing incomplete or warming outcome. Keep unrelated filters available.
  Store status reports the stored and required admission version beside the parser versions, so a pass that only the admission generation requires explains itself.
  A future change to admission alone needs no parser change. A second refresh worker would contend for the same writer.
- Compute effective collection projects from the exact current declaration once per distinct manifest hash in the process.
  A small bounded memo inside the one function that derives them is keyed by the hash. The text behind a hash never changes, and the function checks the stored text against the hash before it uses an entry.
  Every call site benefits, whatever its transaction: a read snapshot, a write and a history read. A changed manifest has a new hash and needs fresh evidence.
  A read snapshot still shares the resulting contract across held items, history, batches and individual row checks.
  Check stored row metadata against the stored declaration as before. Use the current reading for the access decision, including for held items and history.
  Rewriting append-only metadata would change the historical evidence. A caller that cannot establish the declaration cannot rely on its old project names.

## Risks and verification

An earlier grant or restriction can produce a different decision. Exercise both directions with existing records and verify that the history stays intact.
Exercise a version change during a partial pass, then check completion and a subsequent idle pass.
Test direct and indexed filters with a nested declaration and an empty field.
Use a padded key in ownership, search and access tests. Check a project-only query on both sides of an interrupted pass before and after completion.

The Records load target in `openspec/specs/records/spec.md` covers a personal service with up to 100,000 rows.
A filtered query of at most 100 results has a p95 bound of one second at that size.
Keep one manifest parse per distinct manifest hash and the existing catalogue limits. Count reads and parses on held, batched, individual and write checks.
The Records target and the connector deadline during refresh are unverified until task 3.4. Report a missed target or an unavailable measurement explicitly.
A refresh uses the existing batch size. A request never waits for a complete pass to decide one page.

## Migration and rollback

1. Deploy the changed readers and generation checks together.
2. Let the existing background pass refresh stored page data.
3. Check that the store reports current generations after completion.

A rollback to a reader that ignores a project restriction could release material incorrectly.
Keep the corrected access checks in place and fix forward if an index refresh fails.
