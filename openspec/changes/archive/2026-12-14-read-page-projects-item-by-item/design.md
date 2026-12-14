## Invariants

1. `all_projects` changes only how containers are read. Every single value keeps the reading it had before this change, with two exceptions: a boolean and a mapping name no project.
   - Containers: a list, a tuple, a set and a frozenset are read item by item, at any depth. `str()` of a container is never a project key.
   - A mapping names no project.
   - A boolean names no project. YAML 1.1 reads `no`, `yes`, `on`, `off`, `false` and `true` as booleans, so a page author who wrote `project: no` names no project, and never a project called `False` or `True`.
   - Other false values (null, 0, an empty string, an empty container) name no project, the rule that the code before this change applied to a single value.
   - An alias cycle (`&p [*p]`) is skipped by an identity guard instead of recursing without end. Freezing such frontmatter on the write path still recurses, before and after this change; that is outside it.
2. A release decision never uses a page-admission row whose project subject the current `all_projects` would not produce. Old rows exist until the rederive pass rewrites them; every release-decision reader filters on the facts version.
   - `page_admission.FACTS_VERSION` goes from 2 to 3. A row at an older facts version is never used for a release decision.
   - A facts-version bump alone rebuilds nothing: the store's rederive pass starts only on an owner-schema, parser-version or overlay-revision change. `semantic_index.PARSER_VERSION` therefore goes from 12 to 13 in the same change, and a comment at `FACTS_VERSION` says so. Recording the facts version in the store's own metadata, so that a facts bump starts its own pass, is a later change.
3. The keep call that an ownership question hands out decides it, whether the due-state projection is current, missing or behind, and it closes only the ownership row.

## Verification

- A base-versus-head comparison runs `all_projects` over parsed frontmatter shapes: plain names, `'0'`, `0`, `no`, `yes`, an empty string, a missing value, a number, flat lists, lists with false items, nested lists, a set, an alias cycle and a mapping. Only container shapes, booleans and the mapping may differ from base.
- Before pushing, the author runs CI's exact Ruff gate (`Full Ruff gate for new memory contracts`: its file list with `--select E,F,I,B,UP,BLE`), the OpenSpec strict gate before and after the archive, and `scripts/check_openspec_archive_discipline.py`.
- Tests: a page created with a projects list hands out a keep call that decides it (projection current, missing, behind); a page whose project is an unquoted wikilink does the same; `no`, `yes` and `0` name no project, and `[no, travel]` names only `travel`; the facts version pins at 3.

## Out of scope

- The other readers of `project` and `projects` (`semantic_index.page_projects`, `semantic_contract._page_projects`, `observe_memory._page_projects`, `memory_schema._page_projects`, `activation._page_project`, `epistemic_graph._page_project`, `find_types`, `page_fields.carried_keys`) keep their own rules. Moving them onto one reader is old debt for a later change.
- The field names `project` and `projects` stay in `all_projects`; reading them from the page-field registry's `carries: project-key` declaration is old debt.
- `working_set_index` and `context_catalogue` keep project keys built by the old rule until each page changes.
- `find` project filters read `structured_filters.page_view` and the lexical eligibility rows, which still read a list value as one item.
- Collection governance stores manifest projects in append-only rows; they keep the old reading until a manifest revision.
