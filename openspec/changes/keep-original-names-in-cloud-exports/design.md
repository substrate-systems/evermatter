## Context

The pause copies each present member into staging and writes a plan. The pack reads the plan and writes the ZIP. Shared objects are members at their pool path today. `export_compatible_vault` already writes originals at their logical paths, for a release that knows no shared storage, but the three-step Cloud export does not use it.

## Decisions

### The pause plans names, the pack writes them

The pause walks the filings once under the hold, as `bound_originals` finds them, and groups them by the pool object that holds their bytes. For an object whose filings all qualify, the plan carries `named`: a list of `[logical path, pool path]`. The object is copied into staging once, at its pool path. The pack writes one ZIP member per logical path from that copy and no member at the pool path.

Alternative: copy the bytes into staging once per name. Rejected, because staging would need room for every copy and the hold would last longer.

Alternative: use `export_compatible_vault`. Rejected, because it drops the format marker, rewrites Trash metadata and refuses an export when one original is missing. Today's Cloud export ships such a page and its state.

### When an object keeps its checksum name

An object stays a member at its pool path when:

- no page files it;
- a page under Trash files it, because a Trash entry's record is tied to the stored form;
- its size or SHA-256 differs from a filing's binding, or a filing cannot be read;
- a logical path is already a member, or collides with one in letter case;
- a filing is an access file, which an export does not place.

One object that several pages file is either named for all of them or kept for all of them. So the archive never holds fewer originals than today.

### Restore

The marker stays, so the restored archive uses shared storage for new files. It already supports ordinary files beside shared ones, which is the state of an archive in the middle of a conversion. An import of the same archive on Cloud reads ordinary files too.

### Limits

The size check before the copy counts each name, because the archive holds the bytes once per name. An export that would pass the size limit only because of repeated names keeps the checksum names instead of failing.

### Plan version

The plan is read by the pack of the same release, in the same export. `PLAN_VERSION` goes up by one, so a pack of another release refuses the plan rather than leaving out the names.

## Risks

- A page that changes between the walk and the copy: the hold stops writers, and the pack verifies the digest that the plan records.
- A wrong name on a file: the plan records the SHA-256 of each named original, and the pack fails the export when the bytes differ.
- More work under the hold: one read of each page. Measure it on a large invented archive before the merge.

## Undo

Revert the commit. Archives that were written stay valid, because they hold ordinary files and the marker.
