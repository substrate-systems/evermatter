# Proposal

## Why

An agent that finds an article, a PDF or a podcast episode for a person cannot hand Evermatter the link. `save_source` treats `url` as metadata and refuses a call without `content` or `files`. So the agent retypes the page, or asks the person to download the file and upload it, or saves the link alone. Each costs several calls, and a retyped page is not the original.

Agents run in hosted chat apps that have no shell and no file system, so the fetch must run inside Evermatter: on the personal server, and on Cloud through the broker that already fetches attachments.

## What Changes

- A `save_source` call with `url`, no `content`, no `files` and no `options` fetches the link. Today that call is refused, so no working call changes. A call with non-empty `options` keeps today's behaviour.
- The call answers within 10 seconds when it can. Otherwise it returns an acquisition ref, and `read_page(ref)` returns the current outcome without waiting, which is final once the job ends. The outcome set is closed: `saved`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` and `unclassified`.
- `saved` means the original is stored. Every `saved` reply also reports `text`: `ready`, `pending` or `none`.
- Four routes ship: `direct-http` for documents and audio, `page-capture` for web pages, `feed-list` for RSS and Atom feeds, and `link-only`. A feed is never filed. The service answers with up to five episodes, and the agent saves one episode by its enclosure URL. Social video and audio are out of scope.
- The `link-providers` pack gains rows matched by host suffix or content type. Each row has a route, a size cap and a state for the `personal`, `hosted` and `business` columns. A deployment setting selects the column and can override a route or a host suffix without a release. `evermatter save` keeps its behaviour, except that its link-only saves file as `citation-record`, and its duplicate check now stops only on a Source that holds the content — an original file or a `full-text` form; a link-only Source, and a text Source saved with `content` and `url` but no form, no longer stop a download.
- Fetching is honest: a `User-Agent` that names Evermatter, one item per request, `robots.txt` honoured, and no bot check or paywall bypassed. A page that marks itself as paid in schema.org JSON-LD is saved as a link only. In the `hosted` and `business` columns, an item whose site reserves text and data mining (TDMRep) is saved as a link only.
- Failures come from HTTP status codes, documented headers and the fetcher's own errors. Each failure names the next step.
- Every link-only save files with the document form `citation-record`, so the duplicate check can tell it from a Source that holds the content. `sources.by_url` reports `holds_content`.
- On Cloud, the gateway signs a new `acquire` grant. The artifact broker accepts it, fetches `robots.txt` and `tdmrep.json` itself, runs small and large acquisition pools apart from attachment fetches, and returns the origin's status and allow-listed headers.
- `source-kinds` gains an `audio` kind.

## Capabilities

### New Capabilities

- `link-acquisition`: the one-call fetch, its outcomes, routes, fetch rules, failure set, limits and the Cloud grant.

### Modified Capabilities

- `link-capture`: the service may now fetch a link for a caller through `link-acquisition`, and it reads the provider pack for the routes that change adds. The device command keeps its behaviour, except that its link-only saves now file as `citation-record` and its duplicate check skips a Source that holds no content.

## Impact

- Code: `public_tools.py`, `commands.py`, the acquisition modules `link_acquisition.py`, `acquisition_fetch.py` and `acquisition_policy.py` with their job store, `acquisition_broker.py`, `client_artifacts.py` (status and headers on `SafeFetchError`, a `User-Agent`, the audio redirect allowance), `link_providers.py`, `link_save.py`, `sources_by_url.py`, `document_forms.py`, `artifact_broker.py`, `cloud_artifact_transport.py`, `server_runtime.py`, cellctl and the platform chart, and page text extraction with trafilatura (Apache-2.0).
- Packs: `link-providers.yaml`, `source-kinds.yaml`, `document-forms.yaml` (the closed `holds_work_text` attribute, declared in `document_forms.py`).
- Cloud: cellctl renders the deployment setting. The Substrate gateway signs `acquire` grants in its own pull request. The rollout order is the gateway, then the broker, then the cells.
- Tool text: the `save_source` description budget rises by 80 bytes, to 1,913 B against a 1,920 B ceiling (`tests/test_tool_schema_budget.py`).
