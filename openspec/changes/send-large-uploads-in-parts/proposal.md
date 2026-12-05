## Why

An assistant cannot save a file larger than 100 MiB through `upload_files` on a personal server (incident of 2026-12-05). The ticket path refuses such a file outright. Only a Source without a hold gets a resumable session, and its next step runs the `evermatter` command, which a remote sandbox does not have. Three separate constants hold the largest file that one upload may carry, so raising one leaves the others in force.

## What changes

- One setting, `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` (`EXOMEM_` also accepted), bounds one file on every upload route of a standalone server. Its default rises from 2 GiB to 10 GiB. The fixed 100 MiB ticket constant and the duplicate preserve and transfer constants are removed.
- `EVERMATTER_UPLOAD_MAX_BYTES` stays the most that one request carries, 100 MiB by default because of the proxy edge. It never exceeds the per-file setting.
- `upload_files` routes by the declared `size_bytes`. Above the single-request limit, every lane gets a resumable session: Evidence, Source with or without a hold, an import identity, the import lane, and an Evidence ticket that saves on arrival. The reply gives ordered `open`, `send` and `check` steps as shell lines that need only `sh` and `curl`. The session ends as the one-request send ends: a held file, a save to the ticket's destination, or a published Source.
- A file above the per-file setting is refused with `TOO_LARGE`. The refusal names the file's size, the limit and the setting that raises it.
- `evermatter attach` follows a ticket session that saves on arrival and prints its saved receipt.
- Evermatter Cloud keeps its gateway's own cap and route.

## Capabilities

### Modified capabilities

- `client-artifact-preservation`: every personal upload lane sends a file larger than one request in parts, and one setting bounds a file on every route.
- `local-client-ingress`: a session that an upload ticket opens takes that ticket's lane, hold, destination and import identity.

## Impact

Clients that send a file within one request see no change. A client that sends a larger file now gets session steps instead of a refusal. A large ticket upload still requires the owner's unrestricted login, as a large Source did before. Disk admission is unchanged. The change needs no migration. Setting `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` back to 2147483648 restores the old ceiling.
