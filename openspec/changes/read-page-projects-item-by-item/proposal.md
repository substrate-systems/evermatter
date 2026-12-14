## Why

A page that lists its projects (`project: [travel]`, or an unquoted wikilink `project: [[travel]]`) gets an ownership question whose keep call cannot decide it.
The write path freezes frontmatter, so a YAML list arrives as a tuple. `find_corpus.all_projects` read only a `list` item by item and turned any other container into one string, such as `('travel',)`.
The finding built at write time then carried a different fingerprint from the one that the audit builds, so triage refused the keep call with STALE_ITEM, and the question came back after the person had answered it.

## What Changes

- `all_projects` reads a `project` or `projects` value item by item when it is a list, a tuple or a set, at any depth.
- A mapping names no project. A boolean names no project, because YAML reads `no` and `yes` as booleans. Other false values (null, 0, an empty string or container) name no project, as the earlier rule did for a single value. An alias cycle (`&p [*p]`) is skipped.
- Every other single value keeps its earlier reading.
- `page_admission.FACTS_VERSION` goes from 2 to 3, and `semantic_index.PARSER_VERSION` from 12 to 13, so every store derives its page-admission facts again with the new project subjects.

## Impact

The change covers the ownership review family, `find` project filters and governance project selectors, which all read projects through `all_projects`.
A dismissed ownership question on a page that lists one project is asked once more, because its signal changes. A page that lists two projects leaves the ownership family, which asks only single-project pages.
The parser version bump makes every store derive its semantic rows again on upgrade. Other readers of `project` keep their own rules; they are outside this change.
