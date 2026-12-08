## Why

An agent can fail a multi-note question because it never reaches a decisive note: ranking misses the note and no other note links to it. Published work reports that agent-written, linked subject pages beside search beat search alone on multi-document questions. Arm `W` tests that claim on the suite's own frozen copy, against arm `S`, before anyone builds subject pages into the product.

## What Changes

- Add arm `W`: arm `S`'s surface and environment, served from a second frozen copy to which a builder agent has added subject pages before any case runs. Arm `S`'s copy is not touched.
- The builder is a Claude session on the suite's own session machinery, so the run's billing declaration and credential stripping apply unchanged. It writes only through the server's governed, non-destructive write tools, with no built-in tools, and never sees a case, a question, a key or the case files.
- Subjects come from the vault's own signals: the entity-recurrence findings, the entity registry and the builder's judgement over listing and search. The page type is one the vault's note-type registry declares with the compiled role.
- The build runs in passes: one that chooses the subjects, build passes over batches of subjects, and a final pass that checks links and size. The subject count, the batch size and the cap per pass are run settings with defaults, recorded in the run record.
- A page may be at most as large as the notes it links to. The final pass trims an oversized page; a page still over the cap refuses the build, and the build record names it.
- The build runs once per run and is reused on resume; a resumed run with other build settings refuses.
- The report states the minimum detectable effect for the run's paired cases and draws before any result, compares `W` with `S` case by case, and reads a null result as "not shown".

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `epistemic-utility-regression`: names arm `W` and adds the subject-page build, its blindness, its size cap and its reuse, and the minimum detectable effect in the report.
