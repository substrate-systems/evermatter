## MODIFIED Requirements

### Requirement: Every exit of stored text names where it is decided

Each HTTP route, MCP resource, prompt and extension method SHALL stand in the list of this requirement's first scenario with the place that decides a restricted caller's text. A check SHALL fail when one is registered that the list does not name. The check sees registrations only, not code that adds stored text after the dispatcher.

#### Scenario: The list of exits

- **WHEN** a restricted caller gets text through an exit
- **THEN** the place that this list names decides the text

| Exit | What it gives | Where it is decided |
| --- | --- | --- |
| MCP tools, `/mcp`, `/api/{exposed_name}` | A command's answer or error. A plugin hook's packet, a saved result, a job's state, a held save and an upload's state are fetched through these. | The dispatcher (`writer_lease.invoke_command`), by the caller's view |
| Page titles that an MCP reply gets after the dispatcher | Titles read from the stored page | `page_names.read_identity` and its link renderer, by the caller's view |
| `collections.sql_queries` | Values of an expression over stored text | `query_engine/sql_copy.py`, before a statement runs; then the dispatcher |
| `/download`, `evermatter://original/{grant}` | A file's exact bytes | `egress.release_allows_download`, when the link is minted and when it is served: the file's level, then each reference in its text |
| `/download` with a picture box, a frame or an audio range | Pixels or sound of one original | `egress.release_allows_download` and `release_allows_frames`: the file's level. A picture's words are not read. |
| `skill://{name}/{path*}`, `skills/list`, `skills/get` | A vault skill's files | `skills_extension._offered`: a restricted caller gets none |
| `evermatter://adoption/runs`, `evermatter://adoption/run/{run_id}`, `continue_adoption` | The state of an adoption run | `egress.owner_only_aggregate`: a restricted caller gets none; another caller's text passes the dispatcher's filter |
| `/upload`, `/upload/sessions`, `/upload/sessions/{session_id}` | A receipt of the caller's own file | The route: a receipt names only what this caller sent |
| `/upload/send/status` | One state of the page's own upload, with a sentence of the page contract | The route: it reads the page token's upload alone, and names no title, path or digest |
| `/review/confirm` | A page that settles a held save | The route: only the signed-in owner |
| `/upload/send`, `/upload/sessions/sender`, `/studio`, `/studio/`, `/studio/assets/{asset_path:path}`, `/claude-plugin.zip`, `/favicon.ico`, `/favicon.svg`, `/api/openapi.json` | Files that the package ships | No stored text |
| `/health`, `/health/ready`, `/metrics.json`, `/control/promote`, `/import-recipient`, `/.well-known/exomem-cell`, `/.well-known/evermatter-cell`, `/.well-known/openid-configuration`, `/.well-known/oauth-protected-resource` | State, counters, keys and identity of the server | No stored text |
| `/v1/vaults/{vault_id:str}/lease`, `/v1/vaults/{vault_id:str}/lease/{operation:str}`, `/v1/vaults/{vault_id:str}/collection-store-fence`, `/v1/vaults/{vault_id:str}/collection-store-fence/retire`, `/v1/vaults/{vault_id:str}/collection-store-fence/retired`, `/v1/vaults/{vault_id:str}/schema-fence`, `/v1/vaults/{vault_id:str}/schema-fence/admit`, `/v1/state/{namespace:str}/{operation:str}` | The lease and state records of writers | The coordinator's own token: a service of the operator, no caller of the vault |
| The command line on the vault's machine | Any stored text | None: it runs as the owner, whose account can read the files |
| `/internal/v1/restore/permission`, `/internal/v1/export/{step}`, `/internal/v1/import-recipient/register`, `/healthz` | Steps of a hosted export, import or restore | The service's own token: a service of the operator, no caller of the vault |

#### Scenario: A new route

- **WHEN** a change registers a route, a resource, a prompt or an extension method that the list does not name
- **THEN** the check fails and names the registration

#### Scenario: A title that is added after the dispatcher

- **WHEN** a restricted caller's MCP reply names a page whose title holds a reference that no visible page answers
- **THEN** the title carries `[unavailable]` in its place
