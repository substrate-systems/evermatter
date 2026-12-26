# Proposal

## Why

A command runs in whatever folder its caller is in, and an app starts a stdio server in the folder of the project it has open. The `.env` there usually belongs to that project, not to the person who runs Evermatter. Such a file must not choose the vault, the state folder or any other setting.

## What Changes

- **BREAKING: a command and a stdio server read the working folder's `.env` only when the folder is the operator's.** That is the source checkout that the running package is loaded from, the working directory that the installed service records, or the folder that the caller names in the new setting `EVERMATTER_FOLDER_ENV`.
- **An HTTP server is unchanged**, managed or not: its operator picks the folder. Its file expands `${NAME}` from the environment, and so does every other file that counts.
- **A file that is not used is said once** on stderr, in a stdio server's log and in `doctor`, by `doctor`, `auth`, `setup` or a stdio server, when it holds a setting of this product that the process would take, or, for a stdio server, a setting of fastmcp. A command that stops prints only its reason.
- **`doctor --remove-retained-replica` stops with exit code 2** when that file names another vault or state folder than the one in use, or when it cannot tell which one the file means. Every other command that writes takes its vault from the environment or its command line, so the file changes nothing for it.
- **`setup --remote` stops with exit code 2** and writes nothing when the folder does not count and its `.env` holds a setting of this product, of fastmcp or of a GitHub OAuth App. After it writes a file into a folder that does not count, it prints the line that names the folder.
- **BREAKING: `auth` finds its session store without the folder's file**: through `FASTMCP_HOME` in the environment, else in `service.env`. From a `.env` that counts it takes only `EVERMATTER_*` lines. `auth revoke` and `auth issue-local` stop with exit code 2 when the folder's `.env` names another store, whether it counts or not, or when `service.env` cannot be read, or sets `FASTMCP_ENV_FILE` without `FASTMCP_HOME`.
- **BREAKING: `auth revoke` exits with code 1** when the store holds no such session, and `auth revoke --all` when the store holds no usable record of the signing key.
- Every entry point that loads fastmcp applies the rule first.

## Capabilities

### New Capabilities

- `folder-settings`: which process may read the `.env` of the folder it runs in, and what it says about one that it leaves out.

### Modified Capabilities

- `install-readiness`: local setup reads a service origin from the working folder's `.env` only when it may read that file.
- `local-client-ingress`: the session store that the `auth` commands act on, and their exit codes.

## Impact

- `src/evermatter/folder_settings.py` (new) holds the rule. `dotenv_guard.working_directory_dotenv`, which every loader calls, asks it after the vault guard.
- The service scripts set the new setting for the folder whose `.env` their `doctor` reads.
