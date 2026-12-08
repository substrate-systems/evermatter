## Why

An agent can fail a multi-note question because it never reaches a decisive note: ranking misses the note and no other note links to it. Published work reports that agent-written, linked subject pages beside search beat search alone on multi-document questions. Arm `W` tests that claim on the suite's own frozen copy, against arm `S`, before anyone builds subject pages into the product.

## What Changes

- Add arm `W`: arm `S`'s surface and environment, served from a copy of the frozen vault plus subject pages. Arm `S`'s copy and the frozen vault are not touched.
- Build the pages once as a reusable frozen input, not inside a measurement run. The build lives under a digest of its golden copy; the configuration names that digest, and arm `W` refuses to prepare from anything else.
- The builder is blind to the cases and writes only through the server's read-only tools plus `create_note`, with no built-in tools. Its environment strips every outcome-suite variable.
- Subjects come from the vault's own signals: entity recurrence, the entity registry and the builder's judgement over listing and search. The page type is one the vault's note-type registry declares with the compiled role.
- Checks compare the finished copy with the prepared copy as it was before the builder started. A changed existing note refuses the build. A page may be at most as large as the existing notes it links; links to other subject pages neither count nor count as broken. The harness removes pages still over cap after the final converge, and removes the build's usefulness when more than a quarter of pages need removal.
- Runs stay single-arm. Afterwards, `compare` pairs finished runs as draws, and `mde` states the detectable effect for a planned number of cases and draws beside the pre-stated smallest worthwhile effect.
- The report states subject-page coverage per case: whether a page links a decisive reference and whether the case opened a subject page.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `epistemic-utility-regression`: names arm `W`, the reusable frozen subject-page input, its build checks and blindness, post-hoc paired comparison, detectable-effect calculation and report coverage.
