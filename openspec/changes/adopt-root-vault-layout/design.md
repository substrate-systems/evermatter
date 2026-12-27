## Context

Exomem uses the physical vault path as the name that people and agents read, so every structural choice reaches every link, tool result and citation. Today every governed page lives under a wrapper folder, with up to seven folders below it, and filenames are kebab slugs of the title. Governed writes rewrite each resolvable link to the vault-rooted path (`normalize_body_wikilinks`). Obsidian shows link text as written, so a page reads `[[Knowledge Base/Notes/Insights/why-churn-rose-in-q3]]`. When `.obsidian` sits inside the wrapper, Exomem renders the path relative to the wrapper (`obsidian_uses_kb_root`): `[[Notes/Insights/why-churn-rose-in-q3]]`.

This change took over design D12 and task group 9 of `make-vault-store-canonical`. D12 holds in direction: short physical paths, title filenames and minimal link text. This design keeps D12's sound parts, including its flat layout below areas. It corrects four places where D12 was wrong: disclosure, undo, foreign content and crash safety outside the store. It also removes three places where D12 was heavier than needed: renames on retitle, the overlay rewrite and living inside the store change. The owner has decided the seven open choices (see "Owner choices").

**What D12 got right and this design keeps.**
- A relayout is a single store transaction.
- `store_pages.path` stays the store key, so no table changes key and the whole-table equivalence proof holds.
- Old paths keep resolving, through a durable record of each move and a single prior-path index (L8).
- In `root` vaults, links use the shortest trailing path that resolves to a single file, and `nested` vaults keep today's link form.
- Partition folders below an area flatten (O1).
- Derived names are unique across the vault, and a date prefix comes from a recorded date.
- Three naming corrections apply to every title-derived name, in `root` vaults and, for new pages (O2), in `nested` vaults.
- A requirement that says `Knowledge Base/<rest>` means `<managed root>/<rest>`. The canonical specs mention the wrapper 114 times in 29 files (plain text count, 2026-11-16), and none of them needs an edit.

**Closest existing tool.** Obsidian's own move with "update links" repoints only the wikilinks that Obsidian resolves. It runs no disclosure check, touches no pointer field (`evidence_file`, `parent_media`), applies no naming rule, and sees only files under its own root. In store mode the outside-edit importer would hold each edit it makes to an append-only page. It cannot do the relayout, so custom work is justified. Most parts of that work are existing code (see "Reuse, not rewrite").

**Measured facts.** The owner decided O1 to O7 on 2026-11-16 from `relayout --plan` on a disposable copy of a real vault. The plan's counts stay in the owner's private record, and the read-only plan reproduces them on any copy. The planner now places every page by full flattening (task 5.1b), and the rehearsal records its counts (task 5.7).

Facts checked against today's code:
- The sites that built or compared the wrapper through `kb_dirname()` or `kb_prefix()` (512 lines in 131 files) now call the managed-root helpers in `src/evermatter/kbdir.py`. Task 4.9 made the literal wrapper name in user-facing errors, docstrings, examples and the demo layout-neutral.
- A semgrep rule refuses a new `kb_dirname()` or `kb_prefix()` call outside that module.
- This change adds no table: the layout record and the relayout record are pages. Task 5.10 adds a name key (NFC-casefold) to the store's path keys, so the vault-wide name check is an indexed lookup.
- The typed writer reads the shipped registry and the vault overlay (tasks 4.1 and 4.2).
- The append-only areas come from the note-type roles `source` and `evidence` (`access.append_only_areas`).
- Governance scopes select by path globs and refs, and only `paths` and `refs` can select a non-Markdown item.

## Goals / Non-Goals

**Goals**
- A person sees short physical paths, title filenames and minimal link text in Obsidian, in tool results and in agent citations.
- The relayout preserves governance scopes, protected access tiers, and instance bindings. Every surviving pointer field follows its target.
- Every relayout can be undone.
- A crash during the relayout leaves a vault that refuses to start and resumes or reverts, never a vault that reads a missing policy as empty.
- New vaults start in `root`. The product puts no wrapper folder into a `root` vault.
- The owner decided each choice that changes what the vault looks like, with counts from the read-only plan.

**Non-Goals**
- D12 never gates the store-mode switch. The relayout of an existing vault runs in store mode.
- No file-mode relayout applier. The relayout runs in store mode, after the store-mode switch (O6).
- No rename on retitle for now (O5). See "Deferred".
- No removal of duplicate content and no retitle of recap pages. Separate dedup work owns both. Pages that share a title keep their titles and get distinct filenames.
- No short links in existing `nested` vaults. A later homonym makes a bare link ambiguous, file mode cannot repair it, and the vault relayouts anyway.
- No rewrite of governance YAML, `_access.yaml` or note-type overlay `folder` values.

## Decisions

### L1. The layout is an explicit record

A vault has a layout:
- `nested`: the managed root is a folder inside a larger vault. This is today's layout. It stays for vaults that also hold content Exomem does not manage, and for every existing vault until its relayout.
- `root`: the managed root is the vault root. New vaults and new Cloud cells start here.

The managed root is the folder that holds `_Schema/`. A record at `_Schema/vault-layout.yaml` in the managed root holds `layout` and, in `root`, `unmanaged`. The values `nested` and `root` form a closed set that the record's schema fixes. `init` and the relayout write the record, and `--revert` writes a `nested` record in the wrapper `_Schema/` and removes the root record in the same store change. In store mode it is a stored page, so it commits with the relayout and projects like any page.

Inference from a folder is unsound. `_is_vault` accepts `Knowledge Base/_Schema/SKILL.md`, `.exomem/schema/SKILL.md` or a stored sentinel, and the shipped schema now lives at `.exomem/schema/`. A nested vault could be misread as `root`. Every path would then lose its wrapper, and path selectors would stop matching. Resolution reads the record in the vault root's `_Schema/` first and then the record in the wrapper's `_Schema/`. In store mode it reads the stored page when the file is absent, as `_is_vault` does for its sentinel. The first record found decides. Resolution has five cases:
1. A record that says `root` gives `root`.
2. A record that says `nested` gives `nested`.
3. No record and `_Schema/` only in the wrapper, or nowhere, gives `nested`. This covers every existing vault.
4. No record and `_Schema/` at the root only refuses, and the error names the missing record.
5. No record and `_Schema/` in both places gives `nested` and lists the vault-root folder as a leftover.

Only case 4 refuses. Its remedy is a `root` record in that folder: reading such a vault as `nested` would hide every page and write a new wrapper. In case 5 a pending relayout has its own marker refusal (L9), and a `root` vault always has its record, so a missing record beside two schema folders means a stray folder beside a `nested` vault. Status and doctor report the leftover and name both ways out: remove the stray folder after checking that it holds nothing that the wrapper's `_Schema/` lacks, or write a `root` record when the vault root is the managed root. A record that names the wrong layout hides every page.

While a record exists, a leftover second `_Schema/` is reported and never refused. `layout.inspect` reports it, the plan carries it in its diagnostics, and status and doctor report it (task 4.6a). Both folders exist during the relayout's projection window, and a refusal would leave a crashed relayout unresolvable.

`EXOMEM_KB_DIRNAME` stays as a test override. An upgrade moves no file and changes no layout. The first delivery calls the resolution from the read-only plan only. Status and doctor then report its result without refusing (task 4.6a). Vault resolution and service start call it from the root layout step (task 4.6b), so no existing code path changes behaviour before then. Before that wiring reaches service start, doctor reports an unrelated vault-root `_Schema/`, so that no host meets the refusal first at service start. The report reads `layout.inspect` and turns each `LayoutError` into a finding with its code and remedy, so the remedy text lives once, in the error. A review of the report found four defects, which task 4.6b lists with the fix for each.

### L2. Managed-root helpers

The managed-root helpers and their repository gate have landed. Code reaches the managed root through the `managed_*` helpers in `kbdir.py`. `kb_dirname()` and `kb_prefix()` remain only inside that module, and the semgrep rule in the repository's quality configuration refuses a new call elsewhere. In `nested` the helpers return today's strings exactly. The helpers do not rewrite the literal `Knowledge Base` text that remains in user-facing errors, docstrings, examples and the demo (308 lines in 101 Python files, plain text count, 2026-11-16). Task 4.9 makes that text layout-neutral.

What remains is the layout argument (task 4.6b). `managed_join` and `managed_split` take an optional layout. The process default suits the service and the cells. The planner, Cloud import and tests pass a layout explicitly. A requirement or tool text that says `Knowledge Base/<rest>` means `<managed root>/<rest>`, except that in `root` the path `Knowledge Base/Notes/<Area>/<rest>` means `<Area>/<rest>` for a compiled area, because the `Notes/` level drops.

### L3. A single layout translation for every path reader (disclosure)

The relayout moves paths, and path selectors decide disclosure. Governance scopes select by path globs and path refs. Only `paths` and `refs` can select a non-Markdown item, so Evidence binaries depend on them. `_access.yaml` tiers compare prefixes relative to the wrapper. Vocabulary instance bindings, topic carriers of `kind: folder`, homes and project-key folders bind to paths as well.

A selector that matches before the relayout and not after moves a page into the residual scope. An empty membership resolves to the widest disclosure, which releases the page. A concrete case: a scene frame inherits its video's scopes only when `parent_media` names the video and the frame sits in `<video>.frames/`. If the video and its frames move and `parent_media` keeps the wrapper path, the frame loses its video's narrower scopes. The same holds for `evidence_file`, `data_file`, `governance_companion.artifact_path` and `raw_protection.artifact_path`.

The decision:
1. `layout.translate_path(value, target, registry)` is the single function that reads path selectors. It reads note-type and home `folder` values, governance `paths`, `exclude_paths` and `refs`, `_access.yaml` tiers, instance bindings and folder topic carriers.
2. In `root`, `translate_path` drops a leading wrapper segment and reads `Notes/<Area>/...` as `<Area>/...` for a registered compiled area or home. A tool can add or remove a home, and what the scope of a folder withholds must not open with that:
   - A governance scope also takes in the place that this reading leaves out (`layout.other_places`). An item keeps the scopes that the reading gives it, the residual scope included, and can only get more. The strictest scope decides, so the addition can only close an item. It does not keep an item open: where the residual scope denies and the scope of the folder allows, the pages at the other place open when a home names the folder and close when that home goes.
   - The addition holds in every `root` vault from the first start with it, without a registry change. A folder that the owner keeps beside an area of the same name, an unmanaged one included, then joins the scope that names `Notes/<Area>/...`.
   - An `exclude` that names the other place too keeps the item out of the addition. So a scope that selects `Notes/Diary/**` and excludes `Notes/Diary/public/**` leaves both `public` folders open, whatever a registry names, and the addition closes no page of the managed folder that such an exclude lets out. For a page in the former folder, an `exclude` is read against the path of now alone, so the addition can keep such a page in the scope.
   - In every other respect an `exclude` keeps the one reading and moves with the registry, as it did before. That decides what it lets out of a scope that selects both folders by another value, such as `**` or a tag. When the owner saves, proposes or restores a registry with a tool, a notice names each `exclude` that moves. A domain pack, a save by a restricted caller and a registry file that changes on the disk give no notice.
   - A scope that serves a read view admits the items in it, so it gets no addition.
   - Rejected: read each whole scope once with the folder as an area and once without, and take the items of both. The registry would then decide nothing, and no notice would be needed. But a scope that selects `**` and excludes `Notes/Diary/public/**` would lose its exception, because each reading excludes only one of the two folders and the other reading selects it. A folder that is open today would close.
3. Governance YAML and `_access.yaml` are never rewritten. Selectors are read through the translation.
4. A path `ref` or a filename glob that names a page the relayout renames cannot be translated. `--plan` lists each of them, and the operator converts it to an id ref. Membership already matches `exomem_id`.
5. The check compares the members of each scope, tier and instance binding by file identity. It includes unmanaged files that the vault can serve. It uses the existing membership kernels to read container and companion bindings. If a binding cannot be proved, the plan reports the gap. `--apply` refuses on a gap or difference, and `--verify` reads the membership again from the completed layout.
6. Pointer fields get the move writer's transforms, and `parent_media` joins that set. The move writer repoints the other pointer fields today (`move_file._repoint_artifact` and its siblings, which include `governance_companion.artifact_path`) and does not repoint `parent_media` or the three path fields of a document container member's binding (`container_member.parent_path`, `parent_page` and `artifact_path`). The relayout repoints all four kinds, and the move writer's gap in the container fields stays old debt.
7. RAW and lifecycle protection also bind to the path. Placement keeps a RAW marker in the new path. Apply and revert refuse if path protection would change or if the move would invalidate a release that still matches its approved bytes. A collection field release binds to the canonical classification and the path used to remove it, even when the projected manifest is absent. The preview names the affected file and the approval when one exists. The offline move uses the store's existing admission rule for a governance catalog.

### L4. Areas come from registries, and the folder value is read, never rewritten

Registries name every area, and code never spells an area name:
- A compiled type's `folder` is its area name. The `Notes/` parent exists only in `nested`: the relayout moves a page directly in `Notes/` to the managed root. The relayout retires the generated Notes hub `Notes/index.md` and keeps its bytes and link edits for revert. When the vault uses sensitivity class scopes, or the hub holds a class, the hub keeps `Notes/index.md`. Two things still keep a `Notes/` folder, and the plan lists them: a navigation page in `Notes/`, such as a `Notes/log.md` or a hub that stays, and a `Notes/<X>` folder whose `<X>` names no registered area, until the owner registers that area or moves its pages into one before the move (L9).
- A `folder` value that starts with `Notes/` reads as the `nested` parent plus the area name. The same read-time rule covers homes. An existing overlay stays valid.
- The relayout does not rewrite overlay `folder` values. A rewrite would add a byte change to verify and to undo, and the note-type registry spec refuses a change of `folder` on an existing entry.
- Note types with role `source`, `evidence` and `entity` get a `folder` attribute, which changes no entry's meaning.
- `Records` and `Planning` come from the collection profiles.
- The machinery folders (`_Schema`, `_trash`, `_archive`, `_attachments`, `_compiled`) keep their names. They are a closed product set.
- `init` derives its folders from the registries, which also fixes the missing `Notes/Procedures` folder. The append-only areas derive from roles `source` and `evidence`.

The typed writer reads the shipped registry and the vault overlay, so an overlay-defined compiled area places its pages too (tasks 4.1 and 4.2).

### L5. Readable names and the naming corrections

`title` is the default filename style in both layouts, and the vault's style setting still overrides it (`vault-file-naming`, "Vault-Level Filename Style"). By the owner's answer (O2), new compiled notes and entities take title-derived names in `nested` vaults too. The naming-and-organisation work built that writer switch on the rule below, and writers in both layouts call it through `vault.resolve_filename_slug`. This change adds only the vault-wide uniqueness of a `root` vault (L6), and renames existing derived pages only at the relayout.

The name rule lives in a single place, `vault.py`: `corrected_title_name` is `sanitize_title_filename` with the corrections below, and `fit_filename` applies the byte cap with the date prefix and the collision suffix. Both layouts use it, and the plan reads it through `layout.place` and `layout.allocate`. The three corrections apply to every title-derived name:
- Remove the characters of `LINK_FILENAME_REFUSED`: `_LINK_TITLE_REFUSED`, which sits next to the wikilink parser, plus `^`. They are `/`, `#`, `|`, `[`, `]`, the backtick, CR, LF and `^`. The wikilink grammar gives them meaning. Each becomes a space and the spaces collapse, as the sanitiser does for the characters it already refuses. That set is derived once, so the parser's grammar is read once.
- Strip leading dots. A dot-named file is outside the store (ownership rule 2), and Obsidian hides it.
- Cap the whole name at 200 UTF-8 bytes (`MAX_FILENAME_BYTES`), as well as at the character cap, cutting at a code-point boundary. The date prefix, the collision suffix and the extension count toward the cap, and the title part shrinks first. ext4 and APFS allow at most 255 bytes per name.

A name is derived when the page's note type names its files from the page's frontmatter `title`, as a title stem with or without a date prefix. Every other name is fixed: an Evidence original, a Records or Planning recipe name, a generated navigation page (`index.md`, `log.md`, `hub.md`), a page named after the file it describes, and any page whose type has no title rule or that sits outside every registry area. `title` means that frontmatter value only. An H1 or a filename stem never stands in for it, and a page with no frontmatter title keeps its name. The relayout needs only this derived or fixed class. There is no pin: owner choice O5 defers renames on retitle, so nothing records a name that a caller chose, and the relayout treats every title-named page as derived.

A date prefix comes from the page's recorded date and never from the date of a write. For a `started` stem it is the `started` value. For a `dated` stem it is the frontmatter `created` value, falling back to the page's first store audit row. D12's derived-name rule covered compiled stems only. Source names are `YYYY-MM-DD-<slug>` (date of capture), and entity names have no declared stem. The pack declares a `stem` for source and entity before the relayout re-derives them. For any dated stem, the relayout keeps the date prefix of the current filename when it parses, so the relayout never moves a date.

### L6. Uniqueness uses a vault-wide check and a folder check

Two sets of names answer two questions:
- **Name uniqueness** counts owned Markdown pages outside the machinery folders, so a trashed page never holds a name.
- **Link uniqueness** counts every Markdown file that Obsidian sees, machinery folders included.

The writer's vault-wide check and the link check use the NFC-casefold key (`held_fs.vault_name_key`). The writer also checks filenames within the destination folder by NFKC and case folding (`vault.free_name_key`). That check prevents two spellings in one folder from making both files ambiguous to path readers. The relayout uses the free-name key for filenames. Its final path check compares parent paths under NFC and case folding.

Browsing keeps the requested folder's spelling. Reading or editing a Markdown file folds its filename to NFKC within that folder.

On a collision of a derived name in a `root` vault, a writer with full visibility appends ` (2)`, ` (3)` and so on, taking the lowest number that no page holds. Each derived name that a restricted writer chooses carries a suffix from the page's identity: in a create, a restore, a relocation and an import plan. An import plan mints the note's identity and records it beside the name, so the apply writes the note under the planned name. Apply refuses a stale plan when the name it computes for the caller differs from the planned name. A restricted relocation of a page with no identity keeps the page's name. A fixed name, such as a Source's or an artifact's, keeps the per-folder `-2` rule in every restricted create, an import included; widening the suffix to fixed names would be a separate spec change. A numbered suffix, or the plain title whenever it is free, would tell a restricted writer whether withheld pages hold that name. The cost falls on restricted writers, guests and connector-ceiling sessions: their pages keep a less readable name, which stays until renames on retitle exist (O5). The suffix counts toward the 200-byte cap, so the writer shortens the title part first. In store mode the check reads the store, never the projection. A slug name, and a `title` name in a `nested` vault, keep the `-2` contract of the `vault-file-naming` spec. A derived name yields to fixed names whatever the path order. The relayout resolves collisions among derived names in ascending order of the pages' current paths, so a second plan run gives the same names. Uniqueness is vault-wide, by the owner's answer (O3).

A restricted writer in a `root` vault writes the full vault-relative link to a released target. The same text reaches the page whether another visible or withheld page shares the basename.

### L7. Links, the Obsidian rule and the resolver order

`obsidian_links.link_form(target, index)` is a pure function in `src/evermatter/obsidian_links.py`, which `vault.py` can import. It returns the shortest trailing path of the target, cut at a folder boundary, that is unique among the Markdown files Obsidian sees, under the casefold key. When no trailing path is unique, it returns the target's full vault path, which resolves by the exact-path step of the rule. It takes no layout. A writer in `root` calls it, and a writer in `nested` keeps today's form. The `index` maps the basename key of each file to the paths that hold it. The planner builds that index once from the pages it reads.

A writer needs only the homonym group of the target's basename: an indexed lookup in store mode and the resolver's basename index in file mode, which the resolver keeps in step with its pages as it keeps its stem buckets. It never scans all paths. That lookup belongs to group 4 (task 4.4). `normalize_body_wikilinks`, `render_wikilinks_for_vault` and the f-string emitters of `[[...]]` route through `link_form`.

The path is `[[Name]]` when no other file Obsidian sees has that name. A grouped page needs a real path suffix. When `Scan` is not unique, `Evidence/alpha/receipts/Scan.md` gets `[[receipts/Scan]]` if that is unique, then `[[alpha/receipts/Scan]]`. It never gets `[[Evidence/Scan]]`, which is a suffix of no page. Graph rows keep the resolved vault path, so derived rows keep their meaning. A link repoint changes only the link's target text, and the link still resolves to the same page. A relayout writes `[[Name]]` or the full vault path, never a shorter path. A unique name and a full path need no resolution by position, so each reader of the link finds the page that the plan resolved.

`obsidian_links.IndexResolver` (and `resolve_link`) encode Obsidian's basename-or-path resolution rule. The rule resolves an exact vault path first. It then takes the strict union of the basename matches and the trailing-path matches, and resolves only when that union is a single file. A link text that two files satisfy is ambiguous, whichever file Obsidian would pick, so a writer never relies on Obsidian's choice. The writer and the planner use it. The rule is closed, because Obsidian's behaviour fixes it, and the module docstring states the rule and its source.

**What Obsidian does, from documentation.** A check of Obsidian's API typings and of a forum answer (not labelled as staff) on 2026-11-16 found three things:
- An exact vault-root path wins over a same-named file in a subfolder. Only the forum answer says so.
- The API typings imply that a link text matches the end of a file's path.
- Which homonym a bare link opens, whether matching ignores case, and how it treats Unicode normalisation are undocumented.

The rule leans on none of the undocumented parts. It compares under the NFC-casefold key and treats a shared text as ambiguous. Only its exact-path-first step rests on the forum answer. No test in the app has confirmed any of it. The in-app check on a fixture vault is an operator-run step of task 5.7, because Obsidian is a desktop app that no automation here can drive.

The resolver's order becomes:
1. exact path;
2. the path with the wrapper prefixed;
3. the prior path (the prior-path index of `add-curation-relocation-protocol`, L8);
4. a retired collection path;
5. stem, then title, for bare names;
6. Obsidian's strict rule over the link index: the case-insensitive basename and the trailing path (new).

Step 6 runs last, so only links that resolve nowhere today change. A retired collection path keeps precedence over it. A link text that two files satisfy stays unresolved at step 6. The link index leaves out the machinery folders, so a link into `_Schema/` stays unresolved in Exomem, although Obsidian resolves it. Writers still count the files in those folders when they pick a short form (L6).

The reference gate checks the literal path and its implied Markdown extension before it uses `IndexResolver`. A published census can miss a new page even when it knows a Unicode-equivalent name. When two spellings open the same file, the gate checks the current directory entries. A rename can change the stored spelling, and hard links keep their separate path permissions. A bare stem names Markdown pages, and a link that names an attachment by its extension can resolve to that attachment. The shared parser keeps punctuation and percent escapes in the page name. The prose scan reads the whole text and skips only matches inside a page target that the gate admitted. A withheld filename can span that target. The gate checks legacy aliases to redact unresolved wikilinks. It decodes the page name after separating the anchor and alias.

A restricted listing resolves bare and partial wikilinks from their literal page names. An explicit attachment name checks for the attachment before it tries a Markdown page. When Obsidian opens the managed folder itself, the listing resolves wikilinks inside that folder. Inline-code paths keep their exact lookup. The listing omits a wikilink when it finds more than one candidate. It keeps the Markdown extension when removing it would give the page the spelling of an attachment or another Markdown file. The rendered link must still name the released page. A rebuilt link uses the writer's delimiter rules, so one label cannot change another label on the same line. When a path needs a delimiter, the listing shows it as inline code if possible. It leaves out an entry it cannot represent safely.

The relayout repoints the links and pointer fields of append-only `Sources/` and `Evidence/` pages through the governed pointer write that `add-curation-relocation-protocol` builds, in file mode and store mode. A pointer is a link target, a registry-declared pointer field or a page's own folder. The write rests on a ruling: Sources and Evidence content stays immutable, while their pointers become correctable through a governed, previewed, audited, reversible write. This change builds no write of its own and carries no delta of `command-surface`.

Step 6 reaches existing `nested` vaults too, as the owner accepted (O7). The resolver work is mainly case-insensitive basename matching under the NFC-casefold key (`held_fs.vault_name_key`), plus the trailing-path step (task 4.4). A `nested` writer keeps today's link form.

### L8. Identity and prior paths

`store_pages.path` stays the key. Every derived table keeps its path key. A page-id key would still change the derived rows on every move and would break the equivalence proof. The move-safe identity already exists: `exomem_id` and the store's identities table, which every move updates.

Old paths keep resolving through the prior-path index that `add-curation-relocation-protocol` owns. That index is derived and sits beside the identities. It replaces `store_path_aliases`, and its resolver step sits in `vault._normalize_wikilink`. This change adds no store table. The index takes its rows from two sources:
- a moved page's `moved_from` frontmatter;
- the relayout record, which this change writes.

The relayout record is a vault-resident, durable record with a row for each moved file: its identity (or none, for a file without an `exomem_id`), its old path and its new path. It is `_Schema/relayout-record.yaml` under the managed root, in this format:

```yaml
schema_version: 1
relayouts:
  <relayout id>:
    reverted: false
    rows:
      - exomem_id: <id or null>
        old_path: <path before>
        new_path: <path after>
```

The prior-path index reads it. `reverted` is true for an entry that a revert undid, and such an entry claims no prior path. The revert writes its own entry, whose rows run from the root-layout path back to the nested path. In store mode the record is a stored page, as the layout record is. The index rebuilds from both sources. A page that carries `moved_from` from an earlier governed move keeps it, and its relayout row adds the newer prior path. Resolution, visibility, reserved paths and the index's squatter guard apply to a relayout row exactly as to a `moved_from` row, so a prior path to a page that the caller may not see answers as a missing page. The relayout writes no `moved_from` into pages, so page bytes change only in link spans and pointer fields.

The Hosted gateway and its protected-tree guard retired in #1691. The shared command path follows the lineage rules from `add-curation-relocation-protocol`. Reads may follow the record through the same resolver as links. Ordinary write targets stay literal. Task 5.8 proves both behaviours. A store-mode rollback keeps the relayout record with the other pages (task 5.9).

### L9. The relayout command

`evermatter store-mode relayout` has four actions. The planner takes the target layout as a parameter, so `--plan` and `--revert` use the same code.

**`--plan [--target root|nested] [--full]`.** The root plan works in file or store mode. The nested plan requires a previous move recorded in the store. Both print JSON with the outcome first and write nothing. `--full` lists every entry in each listing. The plan reports:
- moves, renames, ` (2)` suffixes, truncations, link edits per page (append-only pages separately) and pointer-field edits;
- each unregistered `Notes/<X>` folder, the generated navigation pages that keep a `Notes/` folder, the unmanaged top-level entries and their links into the managed tree, top-level name collisions and pages it cannot map;
- every scope, tier or binding whose member set would change, with counts and sample ids, and path refs and globs that need id refs;
- where `.obsidian` sits;
- the remaining naming comparisons in the report's `alternatives`, such as the number of pages title names would rename.
- `preview_digest` when the move would repoint an append-only page. The digest covers the destinations and the exact before and after bytes.

**Placement.** The path map is a prefix rewrite, a flattening of partition folders and renames of derived basenames. It drops the wrapper, drops `Notes/` before a registered compiled area or home, and moves each page out of a partition folder below the group level into its group folder (O1), or into the area when the area has no group folder. It gives each derived basename the form of the resolved style (O2), unique across the vault (O3). A page in an exempt or unregistered folder keeps its path relative to the managed root, so only the wrapper segment drops. A `Notes/<X>` folder whose `<X>` names no registered area is unregistered, keeps its `Notes/` level, and `--plan` lists it. A page directly in `Notes/` moves to the managed root with its name, and `--plan` lists it under `moved_from_notes`; a page of a compiled type there keeps its fixed name, as any page outside its area does. When the vault has no sensitivity class scopes and the hub holds no class, the plan lists the hub under `retired_pages` and apply retires it if the disclosure check allows it. Otherwise the hub keeps `Notes/index.md` and the plan lists it under `kept_in_notes`. A retired hub would lack class evidence until a revert brought it back. A new name would lose the `index.md` basename by which search, recall and the working set treat a page as navigation. The relayout record identifies the kept page as the Notes listing, so restricted reads still rebuild it from released content. The plan lists other navigation pages under `kept_in_notes`. A retirement or restoration that changes a scope, protected access tier, binding, or path protection refuses before the marker. Fixed names keep their names. A page named after the file it describes keeps its name, so the pair stays bound: the page `<file name>.md` of any file, and the page `<stem>-notes.md` of an unprotected Markdown original. A Markdown original that carries its own type and title keeps its name together with its `.md.md` page. Two fixed names that would take a single path leave a page the plan cannot map.

**`--apply`.** It runs with the service stopped. It refuses and names itself on each failed precondition:
- Store mode is active, no item is held, and the projection and derivation queues are empty, so the backup's derived graph matches its pages.
- Each file of the vault is still the one that the store last wrote or took in, and each page derives. The table "Every refusal names its repair" gives the reason.
- The owner supplies `--why` and `--backup` from the current store revision. The backup sits outside the vault and store directory. The store volume has at least one store's worth of free space.
- no page is unmappable and the disclosure diff is zero;
- every path ref to a renamed page is converted to an id ref;
- the top-level namespace is free: no unmanaged top-level entry collides with an area, `index.md` or `log.md`. The owner renames or removes a clashing entry, and the apply then proceeds.

The managed upgrade migrator never runs a relayout.

The offline store-mode owner route holds the writer. `StoreChange` checks old paths against the source layout and new paths against the target layout. Apply uses the planned wikilink spans to preserve code, origin carriers, anchors, aliases, and other page bytes. The governed pointer proof checks each append-only page. A changed wikilink target must retain the same unique `exomem_id`. When the preview includes a digest, the owner passes it with `--preview-digest`. Apply checks it against the writes before it places the marker. Only planned path values may change in a container binding.

The store transaction cannot cover the disk-canonical files under the wrapper: `_Governance/`, `_access.yaml` and the collection replica that carries the store-mode decision. A start between the commit and the renames of those files would read a missing policy as an empty policy, which opens everything. A pre-layout build on another host would find no replica at the old path and start in file mode. The apply therefore runs this sequence:
1. Write the `relayout_pending` marker.
2. Commit the single store change: page moves, repointed pages, the relayout record and the layout record.
3. Run the offline projector drain that the store-mode rollback uses.
4. Move the disk-canonical files.
5. Recheck disclosure, derive every page's rows again, and compare sensitivity classes as described below.
6. Publish the replica, remove each folder that the move emptied, then clear the marker. A move out of `nested` removes every empty folder in the wrapper, apart from dot-named folders other than part folders, which belong to other tools such as an editor or git.

While the marker stands, the service start and every CLI read refuse with a code that names `--apply` (resume) and `--revert`. Governance root resolution refuses when the root-layout `_Governance/` is missing and the wrapper copy exists. A copy of the replica and of the collection marker stays at the old path, so a pre-layout build refuses with `VAULT_STORE_ELSEWHERE`. Doctor reports the copy. `evermatter doctor --remove-retained-replica` removes both once their bytes match the relayout's record, and with them each folder that their removal empties. A completed move back removes its own copy at the vault root in the same way. No build reads that copy beside a `nested` layout, and it would block the next move. If the copy cannot go, the result names the folder and what to do.

**The class comparison.** The store change records the classes that each page, file and record held before the move, the unknown marker included. A revert of a move that admitted no reader records the classes from before that forward move, not those that the unfinished move left. A resumed run reads the same record.
- A move to `root` stops while an item lacks one of those classes, and the refusal names `--revert`. A later `--apply` on the same build repeats the refusal.
- A move back gives an item its lost class again and reports it. A refusal there would leave no command that leads on. The item takes the class under the names that only it has, so later derivations and moves keep it. This has three costs. The item keeps a known class for good, also when the page that brought it loses its label. No owner operation removes the class again; only the unknown marker stays open to the owner's review. A page that is written at that path later takes the class too, because the path is one of those names.
- A move back still refuses if the store no longer holds the item. The way back is then the vault tree and the store from before the move, restored together. For an interrupted run, these are the copies from before the forward move, because the revert's own backup is taken after it.
- An added class withholds more, so it never refuses. The result gives the number of added classes and a sample.
- An owner can release a class after the move by assessing a removed item. The comparison then leaves out that class for every item, because the class had reached every item that cites the removed one, directly or through others. So after such an assessment `--verify` cannot show that the move itself lost this class. The run of the move compares before readers return, so it is not affected. `--verify` applies the same rules otherwise.

**Every state has one way on.** A marker without its commit has changed nothing, so it gives way at any store revision. A service start refuses with `RELAYOUT_PENDING` while any marker stands.

| Marker | `--apply` | `--revert` | Service start |
|---|---|---|---|
| None, layout `nested` | moves to `root` | refuses: nothing to do | starts |
| None, layout `root` | refuses: nothing to do | moves back | starts |
| Move to `root`, no commit | removes the marker and starts a new move | removes the marker; the vault keeps `nested` | refuses |
| Move to `root`, committed | finishes the move | finishes the move, then moves back; each run needs another unused `--backup` name | refuses |
| Move to `root`, refused for a lost class | repeats the refusal | moves back and gives the class again | refuses |
| Move back, no commit | removes the marker; the vault keeps `root` | removes the marker and starts a new move back | refuses |
| Move back over an unfinished move to `root`, no commit | restores that move's marker and finishes that move | restores that move's marker, then finishes that move and moves back; needs another unused `--backup` name | refuses |
| Move back over an unfinished move to `root`, refused for a digest | finishes the move to `root` | moves back with the `--preview-digest` that the refusal names | refuses |
| Move back, committed | finishes the move back | finishes the move back | refuses |

The apply settles owed derivation only when no marker stands, so a stop during that work leaves a readable vault. Before a command removes a marker, it checks that each disk entry in the marker is still at its old place and that no layout record stands at the new place. If either check fails, the store is older than the vault tree, and the command asks for both from the same time. A vault without policy files and collection folders has only the layout record to show this. The record is written with the pages, so the check misses one case: the move stopped before it wrote that page, and somebody then restored the store alone. The steps below forbid a restore of the store alone.

**Every refusal names its repair.** The repair of a page needs the running service, and a marker keeps the service out. So a command makes each check that only the service can repair before it writes a marker. Behind a marker, a refusal names a repair that needs no service, or the full restore.

A page does not leave the store with its file. When the owner moves the file of a stored page out of the vault, the running service holds the deletion and keeps the page. The owner lists the held item with `inspect_memory` operation `review.held` and answers it with `manage_memory` operation `maintenance.held_resolve`. The choice `keep-mine` removes the page, and `keep-store` writes the file back. In this table, "move out and answer" means both steps with `keep-mine`. A binary, and a file that the store does not hold, need no answer. Each refusal that asks for these steps ends with the same sentences (`held_operation.REMOVE_THE_PAGE_TOO`).

| Finding | No marker stands | Behind a marker |
|---|---|---|
| Another program changed or removed the file of a page or its relations file | refuses: start the service, answer the held deletion of each page whose file is gone, stop, back up again, run again | the move holds a file that it did not write yet: move that file out of the vault, and the same command writes the stored version. A later change does not stop `--apply`, and the service takes it in; `--revert` asks for that file to be moved out too |
| An item is held | refuses and names the item: start the service, answer the item, stop, back up again, run again. For a page whose file is gone, the error says what each answer does | is no reason to refuse: the first row says how the move ends the holds that it made |
| Another program changed or removed a binary | refuses in the same way when the file is gone or has another size | does not stop the move; `--verify` compares every digest |
| Another program changed a collection view | refuses in the same way | refuses only before it would write that view: move the file out of the vault |
| Another program replaced or changed what only the disk holds: `_access.yaml`, a policy file in `_Governance/`, a collection folder, a declaration that no store owns, or an extraction part | takes it as it is, and the move records it | goes on when the content is the recorded one; else the error names the file, which goes back from the tree copy of step 3 |
| The managed folder holds a page or a binary that the store does not hold | refuses and names each file: start the service so that it takes the file in, or move the file out of the vault | the move leaves the file where it is, ends and reports it; the service takes it in later |
| A file stands again where the move took it from | refuses as for every file that the store does not hold | refuses and names the file: move it out of the vault. The store holds no bytes of a binary, so its file can be the only good copy when its new place does not hold the recorded bytes. The refusal then says not to delete it and to move it to its new place |
| The managed folder has the name of a folder that the vault root needs after the move, and `--apply` runs | refuses and names the folder. Repair: add the new path of the folder inside the managed folder to each access rule that names its old path, start the service, rename the folder, stop, back up again, run again. When the product itself uses the name, the vault stays in its layout: a new name for the managed folder would end the path selectors of the access rules, and the collection store would keep the old one | cannot happen |
| Another program adds or removes a file outside the managed folder | takes the vault as it is | does not stop the move, which reports the file |
| Another program changes a file outside the managed folder, and the file joins or leaves a scope | takes the vault as it is | refuses and names the file: move it out of the vault until the service runs |
| The service took in a page that an offline device brought back to its old place, and `--revert` runs | keeps the page there, or refuses and names it when another page goes to that place: start the service, give the named page another place or move it out and answer, stop, back up again, run again | cannot happen, because no service runs |
| A page was deleted after the move, a device brought it back to its old place, and `--revert` runs | refuses and names each such file: start the service, move the file out and answer, stop, back up again, run again. The copy in the trash then needs the repair of the next row | cannot happen, because no service runs |
| The product deleted a page that some caller may not read, its copy lies in `_trash`, and `--apply` or `--revert` runs | refuses and names each such copy, because the removal marker names the copy's place now and not its place after the move: start the service, recover the page or move the copy out and answer, stop, back up again, run again. An interrupted deletion or recovery gives the same refusal for the page at its own place. There the error says to run `manage_memory` operation `maintenance.reconcile`, which ends the marker | cannot happen, because no service runs |
| A device brought a page back to its old place, the owner deleted that copy with Evermatter, and `--revert` runs while the page stands at its new place | refuses and names both places, because the removal marker of the copy closes the old one: start the service, recover the copy from the trash, run `manage_memory` operation `maintenance.reconcile`, which ends the marker, move the recovered copy out and answer, stop, back up again, run again. A recovery refuses while another page has the same identity: then move that page out and answer first, and put the same file back to the same path last. When the copy is no longer in the trash, nothing ends its marker, and only the full restore leads back | cannot happen, because no service runs |
| Two pages outside `_trash` have the identity of one page that moved, neither is at the place that the move gave it, and `--revert` runs | refuses with `RELAYOUT_ID_AMBIGUOUS` and names them: start the service, move the one that you do not want out and answer, stop, back up again, run again | cannot happen, because no service runs |
| The projector cannot write a file | refuses and names the file: start the service until it has written the file, stop, back up again, run again | refuses and names the file: free disk space, make the file and its folder writable, close each program that has the file open, run again |
| A page does not derive | refuses: start the service, repair the page, stop, back up again, run again | in a move to `root`: `--revert` passes over it. In a move back: the full restore |
| A scope names `Notes/<X>/...`, no registry names `<X>`, and a folder `<X>/` stands beside the managed folder, so its files would join the scope with the move | `--apply` refuses, and the report names the files: give the folder another name, or exclude it from the scope | happens only when an earlier release committed the move. The same command, or `--verify` after the move, names such a file: move it out of the vault, run the command again, and bring the file back when the service runs |
| Scope, tier or binding members differ, and no single file explains it | refuses | the full restore |
| The store no longer holds an item that lost a class, or the store, the audit or the marker is damaged | refuses | the full restore |

The full restore is the vault tree and the store from before the move, together. It loses every change that came after those copies, so a refusal names it only when it can name no file to repair. One more state needs it: somebody changed a file that only the disk holds after step 3 and before the command, and then again behind the marker. The tree copy then lacks the recorded content.

- An edit or a new file that somebody makes after step 2 and before a command is the common case, because step 10 opens the vault in an editor. `--apply` and `--revert` both refuse it before they write a marker. An offline device can bring a file later, so the marker cannot rely on that check.
- The plan records each file outside the managed folder and its scopes, because no store row can prove such a file later. Behind the marker, a file that the plan did not read is in neither state. The comparison leaves it out, and the move never writes over it and never removes it. The former wrapper stays in the comparison, so a file that stands again at its old place is named.
- A hold ends when its file is gone or when the projector would no longer hold it. The service offers a person more choices, but it cannot run here. The changed file stays outside the vault, and the person brings the change back later.
- An entry is compared by kind, and a file also by its size and digest. A program that saves by rename gives a file a new inode, and no repair could restore the old one. The content of a folder has its own proof: the recorded digests for collection declarations and extraction parts, and the disclosure basis for `_Governance/`. The basis covers the policy files, the removal markers and the connector requirement. It does not cover `_Governance/events/`, `archives/` and `curation/`. They hold records of past work and no policy, and a change there during a move stays unseen.
- `--revert` may pass over a page that does not derive, because no reader sees the vault between the two moves. The revert compares with the classes from before the unfinished move, so no class can get lost that way. The pages derive again at their old places. A move that a release before this comparison committed recorded no classes. There `--revert` needs every page to derive, and otherwise only the full restore helps.
- Every page derived just before a move back, so a failure after it is not expected. The same command tries again first.

**`--verify --backup <source-backup>`.** It compares the completed move with its source backup. The checks use one store revision and collection head. It proves:
- every continuing owned page maps to a single path with its identity unchanged. The retired or restored hub's bytes match the audit, including any identity it held.
- the member set of every scope, tier and binding is equal by identity. Class scopes are left out, because they select by class and not by path; the class comparison covers them.
- each proved wikilink between continuing pages keeps its target and planned text. Links to the retired hub become their displayed text. The plan reports unresolved and outside links separately.
- page bytes equal the old bytes with the planned link and pointer-field edits applied, and binaries keep their hashes;
- every page, file and record has proven lineage and holds each class that it held before the move;
- rows that no page states equal the backup's rows under the new paths: what a file derives from, the reviews of detached links, and the earlier references to units. The origin, format, revision and size in a custody row are not compared, because the page commit writes them;
- a fresh derivation equals the stored rows. It reads every page on the disk, so `--verify` names each page that came after the move and that the service did not read yet. The owner moves it out, runs `--verify` again and brings it back when the service runs. Graph edges are equal by identity after excluding edges incident to the hub on the side where it exists. A revert that passed over a page that does not derive has a backup with an incomplete graph. `--verify` then reports the comparison of edges as not made, and the fresh derivation alone proves the graph.

The rehearsal adds two checks that `--verify` does not run. It compares the recall canary case by case with 95% intervals. Exact equality is not the claim, because link text and filename-derived titles change search tokens. It also runs the revert and the rollback drills on the relaid-out vault.

**`--revert`.** The relayout record holds each page's old path, and the relayout's audit holds each link span's old text. The revert plans back to `nested`:
- each continuing page returns to its recorded path. A retired hub returns from its audited bytes when membership is proven. A class scope added after retirement makes that membership unknown until the hub is present, so the plan refuses the restoration.
- each audited span that the plan can prove is unchanged gets its old text back, also a link by title that still finds the same page. When the old text would find another page now, the link gets a new text for its page. A link whose page was removed since the move stays as it is. A span that cannot be located unambiguously blocks the revert.
- a page created after the relayout takes nested placement by rule and today's link form. So does a page that is in `_trash` now and was not at the move, or the reverse. A move back then neither undoes a deletion nor puts a recovered page into `_trash` again;
- a `nested` layout record in the wrapper `_Schema/` replaces the root record in the same store change;
- a relayout record of the revert's own moves is written in that change, so root-layout paths keep resolving.

Revert runs offline under the same marker sequence. To revert a completed move, supply `--why`, the current root-layout `--backup`, and `--preview-digest` if the reverse preview reports one. The table above says what it does with a marker. If an interrupted forward transaction committed, supply an unused `--backup` path, and another one for each further run. Revert finishes the forward move first, without its class comparison and without the pages that do not derive. It compares its own result with the classes from before the forward move. If the reverse move needs pointer approval, the refusal names the digest to pass with `--preview-digest`. The marker stays until the revert's own marker replaces it, so readers wait throughout. After revert, verify against the pre-revert backup. The revert of an interrupted move can leave relations files of that move at the vault root, and any other file there that no move owns stays too. Such a file keeps its area folder, and the next `--apply` refuses with "Move the existing <Area>". The result of the revert names each folder that will block. Run revert before a store-mode rollback to return to `nested`.

**Outside content stays unmanaged.** D12 made vault-root Markdown outside the old wrapper owned. That would give Exomem write authority over content it never managed: store custody, held outside edits and governed writes. `_access.yaml` read-only trees and excluded sibling trees sit outside the wrapper today. D12 also did not handle name collisions at the root, such as a foreign `Sources/`, `index.md` or `log.md` beside an area of the same name. By the owner's answer (O4), the layout record lists, as `unmanaged`, the top-level entries that sat outside the old wrapper at relayout time. They keep today's meaning: indexed for search where they are today, never written. `--plan` lists them and their links into the managed tree, which the relayout cannot repoint. A top-level entry whose name clashes with an area, `index.md` or `log.md` refuses `--apply` until the owner renames or removes it. Ownership treats the vault root as the managed root, minus dot names, `_Imports` and the unmanaged list.

**Cost of a move.** In file mode, a move renames a file, rewrites each linking page with its own guard and fan-out, and refuses when an append-only page links the target, so a file-mode relayout of a large vault is not practical. In store mode the relayout is a single transaction, then a derivation of every page, at about the cost of a cold build. Projection follows. The queue's move intent (operation `move` with the old path, store schema 16) lets the projector rename a page file instead of deleting and rewriting it, which needs the optional addition of store task 4.1. Without it, a move projects as a delete plus a write, which takes several times longer. The rehearsal measures the time on a real vault (task 5.7).

**Rollback keeps the layout.** A store-mode rollback keeps `root`, and file mode serves it, because both modes share the layout code. The rollback also keeps the relayout record in the vault, because the record is a page. The rollback's precondition of an empty projection queue means no leftover wrapper `_Schema/` exists when it runs. To get `nested` back, run `--revert` first.

**Guarantees to the tool surface.**
- Each continuing owned page keeps its `exomem://memory/<uuid>` reference across moves, retitles, and the relayout. The retired Notes hub regains its reference on revert when it held one.
- The product puts no wrapper folder into a `root` vault. A folder with the wrapper's name can still stand there in two ways. In a vault that never moved, the owner made it. In a vault that moved, the wrapper can have the name of a folder that the product also uses at the root, such as `Sources/`. An earlier release accepted such a name, which `--apply` now refuses. An owner can also register a home or a note type with that name after the move.
- After a move, a device that was offline or the trash can bring a file back under the former wrapper. No selector names its scopes there, so nothing proves them, and only the unrestricted owner reads the file. A caller with any restriction gets no read, search hit, title or count from it. Without a governance policy, the text of another page is served as written, with its links to such a file. Restoring the scopes of its new place would need a translation that a page renamed after the move defeats.
  - The rule holds in a `root` vault that has a relayout record. A record that cannot be read counts as one. A vault without a record counts as never moved, and a folder with the wrapper's name there is a folder like any other. After a finished `--revert` the vault is `nested`, so the rule is off although the record remains. The next `--apply` turns it on again.
  - The wrapper's name is compared as the store compares names: case and Unicode form do not count.
  - Status and doctor count these files and give the first ones a repair each: move the file to its new place, compare it with the file that is there, or decide about a page that was deleted or moved again after the relayout. They also say to leave a file where it is when the owner made its folder. A copy that the owner does not want goes out of the vault, and the owner answers its held deletion with `keep-mine`. A deletion with Evermatter can leave a removal marker there, which blocks a move back.
  - A move back leaves such a file where it is, which is its place in `nested`. The comparison of scopes takes nothing from it, because it had none that anything proved. The comparison of tiers covers it like any other file.
  - A move back refuses while such a file is a page with a removal marker. The marker names the page's place at the root and its identity. In `nested` it would name nothing, and every reader of the folder would get the page.
  - An `_access.yaml` tier can only restrict, so it needs no proof. Such a file has the strictest tier of its own path and of the same path without the wrapper, as a selector reads it. An excluded folder thus stays out of the index and away from the owner's own AI clients.
- Limits of that rule:
  - Where the wrapper has the name of a folder that the product uses at the root, or of a home or note type registered later, one path can be an old place and a new one. The rule is off there, and status says so. A home with that name thus opens the pages in the folder that no scope names. A scope that holds the old place of a page still holds the page.
  - In a vault that moved back to `nested`, a file that comes back at its place from `root` lies outside the wrapper. It keeps the membership of any file outside the wrapper, the residual scope included.
  - In file mode the record is an ordinary file. When it is lost, the vault counts as never moved and the rule is off.
  - In a vault that moved, a folder that the owner makes with the wrapper's name is withheld too, because nothing tells it from the old one.
  - A page renamed after the move can have a stricter tier at its new place than its old path shows. The old path then decides.
  - A page deleted in `root` that a device brings back only after a finished `--revert` lies at an ordinary place in `nested`, which no removal marker names. Every reader of that folder then gets the page.
  - Only a deletion with Evermatter under a policy that restricts the page leaves a removal marker. A page deleted in an editor has none. A binary has no identity, so one that was renamed before its deletion is not recognised. A move back keeps such a file at its old place, and every reader of that folder then gets it.
  - The rule knows the wrapper by its name, so keep `EVERMATTER_KB_DIRNAME` after the move. When the name changes, the rule ends for the old folder, and status warns and names the old name.
- A derived name identifies a single page in a `root` vault. Where names collide (fixed names, outside-edit imports), the shortest trailing path identifies the page. A title does not identify a page, so a tool that shows titles must disambiguate them.
- An old path still resolves through the prior-path index, for a caller who may see the page.

**How an existing vault moves.** The store-mode switch is a separate decision, and the relayout runs after it, in its own maintenance window (O6). It waits for two releases: the relayout, and the change of `derive-sensitivity-lineage` that lets an item answer to every trailing path of its path. Without that change, a page that cites a classed page by a trailing path holds no class before the move, so the comparison cannot miss it. After both ship:
1. Upgrade every host to a build that has both and that knows the layout record. Start the service once, and wait until its sensitivity lineage is settled.
2. Pause file sync and stop services on all hosts. Close every editor that has the vault open.
3. Keep a recoverable copy of the complete vault tree at the source layout.
4. Run `evermatter collections backup --to <source-backup>` to keep the matching store snapshot outside the vault.
5. Run `evermatter store-mode relayout --plan --full` to check paths, disclosure, and pointer edits.
6. Resolve each reported refusal and repeat the plan. If it reports a digest, review the listed edits. If it lists an unregistered `Notes/<X>` folder, register `<X>` as an area or move its pages into a registered area, then repeat the plan; otherwise that folder keeps its `Notes/` level.
7. Run `evermatter store-mode relayout --apply --backup <source-backup> --why <reason>` with the reviewed `--preview-digest` when required. Expect `relayout_complete`.
8. Run `evermatter store-mode relayout --verify --backup <source-backup>`. Expect `verified`.
9. If the plan reports `.obsidian` inside the wrapper, move it to the vault root.
10. Open the root in Obsidian and check ordinary Markdown links that use moved paths. The relayout leaves their destinations as written. The service takes an edit in when it starts. If you run a relayout command before that, it refuses and names the edited file.
11. Start the service and resume sync after the editor check passes. Keep `EVERMATTER_KB_DIRNAME` as it was before the move. A device that was offline can then bring a page back at its old place. The service takes the page in there, and only the unrestricted owner reads it. Status and doctor name it and say what to do with it. When you move the page out of the vault, answer its held deletion with `keep-mine`.
12. After every host runs a build that knows the layout record, run `evermatter doctor --vault <vault> --remove-retained-replica`. Expect `removed`. The old wrapper folder goes too, unless it holds a file that the relayout did not move or a dot-named folder of another tool.
13. Never delete `Notes/index.md` when `kept_in_notes` names it. A vault with sensitivity class scopes, or whose hub holds a class, keeps its Notes hub there on purpose, so the plan counts it as expected, and restricted reads rebuild it from released content. That hub, its link in the top index and the `Notes/` folder stay. For every other page that `kept_in_notes` lists, such as a log, delete it with `evermatter delete` once you no longer need its text. The command moves it to the trash. When some caller may not read that page, its copy there stops a later relayout until you move the copy out, as the table above says. Then remove the top index's link to it with `edit_memory`, and remove the `Notes/` folder if it is now empty. In a vault without class scopes whose hub holds no class, the relayout retires the hub itself.

Before a revert of a completed move, repeat steps 2 to 4 at the root layout, so that a matching vault tree and store backup from before the revert exist. A revert of an interrupted move needs no new copy: the copies of steps 3 and 4 stay the way back.

Keep the vault offline if either move cannot finish. A full restore uses the complete source vault tree and its matching store backup together. Use the existing owner restore procedure so the restored store, collection authority, and vault tree agree before service start.

### L10. Registry mechanisms and reuse

**Mechanisms that this change adds or keeps, each with a single-line reason in the code.**
- The layout values `nested` and `root`: a closed set that the record's schema fixes.
- Obsidian's forbidden characters, `_LINK_TITLE_REFUSED` plus `^`: a closed set that the wikilink grammar fixes.
- The Obsidian resolution rule: a closed rule that Obsidian's behaviour fixes.
- The machinery folders: a closed product set. Today two sets must agree (`VAULT_SCAN_SKIP_DIRS` and `find_corpus.EXCLUDED_DIR_NAMES`), and they should be a single list. This is reported as old debt.
- The move writer's pointer fields: a closed set of page-format fields.

No area or folder name enters code. Areas come from the note-type `folder` attribute and the collection profiles. Task 4.1 replaced the old instances `_APPEND_ONLY` and `init._FOLDERS`; hard-coded `Records` constants are replaced as later work reaches them.

**Reuse, not rewrite.** `semantic_writes.rewrite_wikilinks_for_move`, `move_file._repoint_artifact`, `_repoint_back_references` and `_repoint_parts`, `unique_path`, `sanitize_title_filename`, `WikilinkResolver`, the governance membership kernels, `vault_store.verify`, the multi-move machinery of `vault_store.directory`, and the offline projector entry of the store-mode rollback. The applier builds a single store change on that machinery. The apply moves two groups of rows by a list:
- The facts, which no page states: pages and their identities and prior paths, unit ids and stored relationships, unit aliases, link reviews, custody rows, admission, the queues, and the names and classes of the sensitivity lineage.
- The rows that the derivation reads or updates in place: catalogue, unit, inbound-link, scope-set and block-name rows.

It then derives the rows of every page again from the stored bytes, behind the marker. That pass replaces the rows of each stored page, so an old path in those rows does not survive it. The pass does not visit a row that belongs to no stored page. The list must therefore be complete for the facts and for such rows, and `--verify` checks that. It compares pages, stored relationships, aliases, reviews, custody rows and classes with the backup or the audit, and each derived table with a fresh derivation. It does not compare prior paths. The fresh derivation copies the unit ids from the store under test, because no page states them. So `--verify` does not compare the unit ids themselves with the backup. It compares the relationships, aliases and earlier references that name them. The batches resume after a crash, and unchanged page text needs no new vector.

**Load target.** The product's load target is recorded in the design of `make-vault-store-canonical`: 20,000 pages, about 100,000 units and 120,000 edges, with a hub of 10,000 links. In `root` a writer checks each candidate filename and looks up the basename group of each emitted link. The relayout runs offline. The plan over a generated 20,000-page vault must finish within twice a cold lexical build on the same host, with bounded memory. The drill `tests/test_relayout_drill.py` checks both on a generated vault: the plan takes at most twice a cold lexical build, and its allocation peak stays below the size of the page bodies. It runs only when `EVERMATTER_RELAYOUT_DRILL_PAGES` is set, so CI does not run it; it passed when task 2.10 was delivered.

### L11. Delivery order

Evidence comes first. Each step names what it waits on. The sizes are judgments, not measurements.

| Step | Outcome | Waits on | Size |
|---|---|---|---|
| Managed-root helpers | No code outside `kbdir.py` calls `kb_dirname()` or `kb_prefix()`. Done. | nothing | done |
| Read-only plan and layout model | Layout record resolution (called by the plan only), `translate_path`, `link_form`, the Obsidian rule and `store-mode relayout --plan`. No behaviour change. | nothing | done (this change's PR A) |
| Owner choices | O1 to O7 decided from the plan's counts on a disposable real-vault copy, 2026-11-16. | the plan | done |
| Root layout for new vaults | `exomem init` creates a `root` vault, and file mode and store mode serve it. | the plan's layout model and link rule; `add-note-type-registry` task 2.4 for overlay-defined areas | done |
| Relayout apply, verify and revert | A store-mode `nested` vault moves to `root` and can move back. | the plan, the root layout and the decided owner choices; the prior-path index and the governed pointer write of `add-curation-relocation-protocol`; the trailing-path names of `derive-sensitivity-lineage`, which merge first; the offline projector entry and per-effect writer authority that #2805 and #2818 delivered | this change's PR D |
| Cloud | Cloud import maps `nested` trees to `root` through the planner, and export emits the cell's own layout. | the relayout and Cloud task 6.2 of `make-vault-store-canonical` | 4 to 6 days |

The read-only plan ships no behaviour change. Only the plan calls the layout resolution, `translate_path`, `link_form` and the naming corrections, and the plan computes the trailing-path resolution. Group 4 wires the layout resolution into vault resolution and service start, and wires link form and naming corrections into `root` vaults. Group 4 also adds the resolver's new last step to both layouts (O7). New title-derived names in `nested` vaults follow the naming-and-organisation work. No link or name that exists today changes before then, apart from links that resolve nowhere today.

Cuts considered. Task order after the writer PRs would delay the owner's evidence to the end and would land the largest refactor while store PRs were open. Root for new vaults first would decide O1 to O4 without counts from a real vault. The chosen order front-loads the disclosure finding and the owner's decisions, proves `root` serving before any vault moves, and does not wait on the store change.

## Owner choices (decided 2026-11-16)

The owner decided all seven choices from `relayout --plan` on a disposable real-vault copy. Each entry gives the answer first, then the option that the owner did not take and the requirements that follow. Examples use an invented insight "Why churn rose in Q3", a research note "Churn drivers" in project "Alpha", and a source article "Pricing basics" of domain "Economics". "Today" means a nested vault whose Obsidian opens the outer vault.

**O1. Partition folders below an area: flatten.** The tree is `Research/Churn drivers.md` and `Sources/Articles/2026-05-02-Pricing basics.md`. The group folders stay: `Sources/<Kind>/`, `Entities/<Type>/`, `Records/<collection>/`, `Planning/<collection>/` and `Evidence/<scope>/<category>/`. Every other role, compiled included, has no group folder, and the typed writer adds no project, domain or medium folder. A domain-only reclassification moves no file.
- A vault whose path scope names a partition folder fails the disclosure diff. The plan then refuses until the operator converts that scope to a `projects:` selector.
- Not taken: keep the partitions (`Research/Alpha/Churn drivers.md`).
- Follows: the requirements "Pages sit flat inside areas" and "Relayout places every page by rule", and the `adoption-studio` delta (flat `Sources/<Kind>/`).

**O2. Filenames: title names, and existing derived pages rename at the relayout.** The page is `Insights/Why churn rose in Q3.md`, linked `[[Why churn rose in Q3]]`. Obsidian's tree, tabs, search and graph show readable names.
- New pages take title names, in `nested` vaults too, with the three naming corrections. A writer switch that the naming-and-organisation work (`add-curation-relocation-protocol`) builds delivers it, on the single rule in `vault.py` (`corrected_title_name`, `fit_filename`). This change builds none of that switch.
- Cost: bookmarks, outside notes and scripts that use old names break. The prior-path index covers only Exomem calls.
- Not taken: slug names (`Insights/why-churn-rose-in-q3.md`).
- Follows: the requirements "Derived names are unique across the vault" and "Relayout places every page by rule".

**O3. Name uniqueness: vault-wide.** A second "Budget" becomes `Patterns/Budget (2).md`, with links `[[Budget]]` and `[[Budget (2)]]`. A person who types `[[Budget]]` in Obsidian gets a single page. A restricted writer's create takes an identity suffix instead (L6).
- Not taken: unique per folder (`Insights/Budget.md` and `Patterns/Budget.md`, linked by path). A typed `[[Budget]]` would be ambiguous: Obsidian picks a page and Exomem leaves it unresolved.
- Follows: the requirements "Derived names are unique across the vault" and "Links use the shortest trailing path that resolves to a single file".

**O4. Content outside today's wrapper: stays unmanaged.** Exomem indexes it for search where it does today and never writes it. The plan lists each unmanaged top-level entry with its links into the managed tree. Those links break in Obsidian after the relayout, because the relayout cannot repoint them. A top-level name that clashes with an area, `index.md` or `log.md` refuses `--apply` until the owner renames or removes the clashing entry.
- Not taken: adopt the content. Exomem would store, govern and repoint it, and hold a person's concurrent edits for review, at the cost of wider authority and a bigger store.
- Follows: the requirement "Relayout places every page by rule" and decision L9.

**O5. Filenames follow retitles: not now.** After a retitle the file keeps its name, as in every vault today. The relayout needs only the derived or fixed class and treats every title-named page as derived.
- The requirements "A name that a caller chooses is pinned" and "A governed write in a root vault renames a derived name to match the title" leave the spec delta, with the pin clauses of two other requirements. See "Deferred".
- Not taken: build it now. A title edit would rename the file and repoint its inbound links in the same write, at a cost that has no bound on hubs.
- Follows: the requirements "A page name is derived or fixed" and "Derived names are unique across the vault", which carry no pin clause.

**O6. Timing: after the store-mode switch, in its own maintenance window.** A single change at a time means a regression points at a single cause, and a store-mode rollback stays simple.
- Not taken: the same window as the switch, which gives a single outage that is harder to attribute. Not taken either: a file-mode offline relayout before the switch, which needs a second applier with its own crash journal and a file-mode exception for link-only repoints in append-only pages, about a week more.
- Follows: no requirement text and no task group.

**O7. Links resolve the way Obsidian does, in both layouts: accepted.** Exomem resolves a partial-path link such as `[[receipts/Scan]]` and a bare name that differs only in letter case, as Obsidian does. Only links that resolve nowhere today change. A `nested` writer keeps today's link form.
- The resolver work is mainly case-insensitive basename matching (NFC-casefold, as `held_fs.vault_name_key`) plus the trailing-path step (task 4.4).
- The three naming corrections (the characters of `LINK_FILENAME_REFUSED`, leading dots and the 200-byte cap) apply to new title-derived names in `nested` vaults, as under O2.
- Not taken: gate the trailing-path step to `root`.
- Follows: the requirement "Links use the shortest trailing path that resolves to a single file".

**What would reopen a decision.**
- If the rehearsal shows the single transaction exceeding the disk or time budget at 20,000 pages, split `--apply` into phases under the marker.
- If Obsidian does not resolve trailing paths or homonyms as assumed, fall back to paths relative to the vault root inside grouped areas.
- If the store-mode switch slips by months and the owner wants the layout sooner, build the file-mode applier (O6).

## Deferred

Renames that follow retitles (O5) are not built. The spec delta holds no pin requirement and no rename-on-write requirement, and tasks.md lists the former task group 7 as a plain list. A later change that builds them needs three things:
- A pin record, as a store column or an audit entry, for a name that a caller chose at create, move or rename time. An editor rename that the outside-edit import reads as a governed move counts as a chosen name. A pinned name is never renamed, and a `root` vault refuses a chosen name that another page holds.
- A rename rule. In a `root` vault in store mode with the `title` style, a governed write renames a derived name that does not match its page's frontmatter title, in the same transaction, repoints every inbound link and keeps the old path as a prior path. A name matches when it equals the naming rule's output under the `title` or the `slug` style. The date prefix comes from the page's recorded date, never from the write date. An outside-edit import, a `nested` vault and a change of filename style rename nothing.
- A bound on inbound repoints for hubs. At the load target's hub of 10,000 links, a single title edit would rewrite 10,000 pages on an interactive write, which is close to a cold build. The bound can defer the repoints to a background governed job above a set count of linking pages.

## Risks / Trade-offs

- **Disclosure.** The central risk is that a relayout moves a page out of a narrower scope. The disclosure diff refuses it in the plan, the apply and the verify. A path ref or glob that names a renamed page needs the operator's conversion to an id ref before the apply.
- **Crash outside the store.** The store transaction does not cover `_Governance/`, `_access.yaml` or the replica. The marker sequence, the refusal while it stands and the governance root refusal contain it.
- **Data move on a real vault.** The relayout moves every page of a real vault in a single pass. Backup, plan, verify, revert and a rehearsal on a disposable copy contain it, and the rehearsal repeats on native Windows.
- **Test corpus.** A plain text count on 2026-11-16 finds 11,023 `Knowledge Base` occurrences on 10,892 lines in 906 of 1,497 test files, and 27 `EXOMEM_KB_DIRNAME` overrides. These stay on `nested`, so `root` needs its own test lane at the boundaries: ownership, resolver, recall scopes, write gate, governance, migrate and relayout.
- **Process-wide managed root.** The managed root assumes a single vault per process, which matches the service and the cells.
- **Collection store.** The `Records` and `Planning` views belong to the collection store, which must re-root its projected views during the relayout. Coordinate with that store's owner.
- **Later homonyms.** A later fixed name or outside-edit import can add a second file with a name that an existing bare `[[Name]]` already uses, and the link becomes ambiguous. This is accepted debt, and this change adds no repoint rule for it.
- **Obsidian homonyms.** A bare `[[Name]]` may resolve in Obsidian to a homonym in `_trash` or `_archive`. Writers count every Obsidian-visible file when they choose the short form.
- **Old builds.** An older build pointed at a `root` vault could create a fresh wrapper folder. The vault-side marker of the store change's rollback design refuses a build that carries the check. A build from before it ignores the marker, so each host must upgrade before the relayout. The replica copy at the old path covers builds that predate the layout record. This build reads a receipt head in the spelling of either layout; an older build refuses restricted reads after a move until a reconcile on that build.
- **Append-only repoint.** The relayout repoints links in append-only pages through the governed pointer write that `add-curation-relocation-protocol` delivered (task 5.6). This change builds no such write.
- **Prior-path index.** The prior-path index of `add-curation-relocation-protocol` reads the relayout record, whose name and format task 5.1 fixed.
- **Scale.** Each candidate filename uses an indexed lookup in store mode. A run of occupied suffixes can require multiple lookups before allocation. The relayout rewrites pages offline. Rename on retitle is deferred (O5).

**Not verified.**
- Obsidian's behaviour for partial paths, homonyms, case-insensitive matching and Unicode normalisation comes from its API typings and a forum answer, not from a test in the app (L7). Task 5.7 holds the operator-run check.
- The plan's counts of 2026-11-16. They come from a private copy, so the repository holds no copy to repeat them on.
- Where a given vault's `.obsidian` sits.
- The relayout's transaction time, projection time and re-embedding time at the load target.
- The time of the derivations at the load target. A move derives every page once and `--verify` once more. The revert of an interrupted move derives every page twice.
- The sizes in the delivery table.
