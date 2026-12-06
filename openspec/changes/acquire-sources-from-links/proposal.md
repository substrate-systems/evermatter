# Proposal

## Why

An agent that finds an article, a PDF or a podcast episode for a person cannot hand Evermatter the link. `save_source` treats `url` as metadata and refuses a call without `content` or `files`. So the agent retypes the page, or asks the person to download the file and upload it, or saves the link alone. Each costs several calls, and a retyped page is not the original.

Agents run in hosted chat apps that have no shell and no file system, so the fetch must run inside Evermatter: on the personal server, and on Cloud through the broker that already fetches attachments.

## What Changes

- `save_source(title, url)` with no `content` and no `files` fetches the link. Today that call is refused, so no working call changes.
- The call answers within 10 seconds when it can. Otherwise it returns an acquisition ref, and `read_page(ref)` returns the final outcome. The outcome set is closed: `saved`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` and `unclassified`.
- Three routes ship: a web page (the HTML is kept, and its main text is filed as the supplied text), a document at a URL, and a podcast episode from a public RSS feed. Social video and audio are out of scope.
- The `link-providers` pack gains rows matched by host or content type, with a closed route attribute and a per-deployment state. The service reads the pack for these routes. `evermatter save` keeps its behaviour.
- Fetching is honest: a `User-Agent` that names Evermatter, one fetch per request, `robots.txt` honoured, and no bot check or paywall bypassed. On hosted deployments, a page whose site reserves text and data mining (TDMRep) is saved as a link only.
- Failures come from HTTP status codes and documented headers. Each failure names the next step.
- On Cloud, the gateway signs a new `acquire` grant, and the artifact broker gains a separate acquisition pool, larger size limits and pass-through of the origin's status and allow-listed headers.
- `source-kinds` gains an audio kind.

## Capabilities

### New Capabilities

- `link-acquisition`: the one-call fetch, its outcomes, routes, fetch rules, failure set, limits and the Cloud grant.

### Modified Capabilities

- `link-capture`: the service may now fetch a link for a caller through `link-acquisition`, and it reads the provider pack for the routes that change adds. The device command is unchanged.

## Impact

- Code: `public_tools.py`, `schema.py`, `commands.py`, a new acquisition module and job store, `client_artifacts.py` (status and headers on `SafeFetchError`, a `User-Agent`), `link_providers.py`, `artifact_broker.py`, `cloud_artifact_transport.py`, `server_runtime.py`, `extract`-adjacent page text extraction with trafilatura (Apache-2.0).
- Packs: `link-providers.yaml`, `source-kinds.yaml`.
- Cloud: cellctl renders the deployment column. The Substrate gateway signs `acquire` grants in its own pull request, which ships first.
- Tool text: the `save_source` description budget rises by about 130 bytes.
