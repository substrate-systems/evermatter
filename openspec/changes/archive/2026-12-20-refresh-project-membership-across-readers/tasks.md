## 1. Readers and derived data

- [x] 1.1 Route project membership readers through the shared rule. Verify padded, single, multiple and nested declarations across ownership, retrieval and governance.
- [x] 1.2 Refresh derived project values. Verify that an indexed project filter finds every matching page once the upgrade completes.
- [x] 1.3 Interrupt a refresh between matching pages. Check project-only search before resuming and after completion.
- [x] 1.4 Read a `page.project` filter operand by the page's trim rule. Check that a padded operand matches a page that names the project.
- [x] 1.5 Keep a page's `project` key as its home project beside a `projects` list. Check home and membership for padded, nested, blank and several-name declarations, and that ownership review still skips a page that names a second project.

## 2. Store refresh

- [x] 2.1 Track the admission generation on import and refresh. Check an admission-only change with an unchanged parser.
- [x] 2.2 Include admission in the cursor generation. Verify that an older cursor cannot skip pages.
- [x] 2.3 Advance the admission facts version. Verify that a restriction withholds a page with a padded project name and version-4 facts before refresh.
- [x] 2.4 Gate project filters on the admission generation only. Check that an admission change refuses a project-filtered search until the pass ends, that a parser-only change keeps it answering, and that store status reports the stored and required admission version.

## 3. Collection decisions

- [x] 3.1 Apply current manifest membership to collection subjects. Exercise grants and restrictions on earlier stored rows.
- [x] 3.2 Check held items and history under the same policy. Verify that prior versions keep their original bytes.
- [x] 3.3 Count manifest reads and parses per snapshot for held, batched and individual decisions. Check a changed declaration.
- [x] 3.4 Check the Records target and connector deadline under refresh. Report any gaps in the evidence.
  Outcome: the Records target at the 100,000-row size is unmeasured. The class-dense drill hit the same query timeout on main and on the candidate, so no p95 exists, and Records remediation belongs to the performance programme. The connector deadline held in the natural traffic sampled on the released build, with no call past the budget. That sample is sparse, covers only some of the public tools, and cannot show overlap with the refresh pass or late attribution, so it supports no complete-exposure or speed claim. Further evidence comes only from natural traffic.
- [x] 3.5 Memoise effective collection projects by manifest hash. Check that writes on one manifest parse it once, that a changed manifest parses once more, and that a read snapshot still reads the manifest text once.
