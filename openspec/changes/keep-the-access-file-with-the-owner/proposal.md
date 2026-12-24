## Why

`_access.yaml` confines what a client can read and write. `release-gate` keeps the policy documents and the activation manifest out of a restricted writer's reach, and does not name the access file.

## What Changes

- No writable scope or inbox admits the access file as the target of a restricted writer. The same holds for a path below its name and for the file that a link in its place leads to.
- Creating a folder asks for the same admission as creating a file. A caller that may write only in some places creates folders only there.
- The access file is no page's original. A page that is named after it moves alone, and media storage never takes the file off the disk.
- The unrestricted owner changes the file as before, and so does every caller of a vault without a policy.

## Alternatives

- Ask the owner to leave the file out of each writable scope. Rejected: a scope over the whole managed folder is the ordinary one, and nothing would say that the file must be left out.

## Impact

- Code: `governance/connector_boundary.py`, `create_directory.py`, `access.py`, `move_file.py`, `originals.py`, `original_conversion.py`, `media_store.py`.
