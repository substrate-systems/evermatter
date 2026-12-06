# Tasks

## 1. Contract and routes

- [ ] 1.1 Let `save_source` accept `url` without `content` or `files` as a fetch request, refuse a non-`https` value with the search hint, and raise the tool text budget deliberately.
- [ ] 1.2 Add the acquisition job store, the acquisition ref, the closed outcome set and `read_page` on an acquisition ref.
- [ ] 1.3 Add host and content-type rows, `route`, `max_bytes` and `deployments` to `link-providers`; change `link_providers.parse` to accept them; keep `keeps()` on extractor rows; add the deployment setting.
- [ ] 1.4 Add the audio source kind.

## 2. Fetching

- [ ] 2.1 Give `SafeFetchError` the status and documented headers, and send the Evermatter `User-Agent`.
- [ ] 2.2 Add the page route (raw HTML original, trafilatura main text as supplied text), the document route (MIME and magic-byte check) and the RSS route (`defusedxml`, enclosure as audio, feed refusal with five episodes).
- [ ] 2.3 Honour `robots.txt` and TDMRep per deployment; map protocol signals to outcomes.
- [ ] 2.4 Run one acquisition thread per vault on the personal server; enforce the limits and retries.
- [ ] 2.5 Run the duplicate check that counts only Sources holding content, joins open jobs and returns an existing link-only Source.

## 3. Cloud

- [ ] 3.1 Add the `acquire` grant to the cell and the broker: URL, `robots.txt` and `tdmrep.json`; separate pool; status and allow-listed headers; 200 MiB limit; size-scaled deadline.
- [ ] 3.2 Render the deployment column through cellctl, per cell and fleet-wide.
- [ ] 3.3 Land the Substrate gateway change that signs `acquire` grants, before the Evermatter release reaches cells.

## 4. Guidance and proof

- [ ] 4.1 Add the one-call text to the shipped ingest skill and the `save_source` description; keep the `evermatter save --browser` text.
- [ ] 4.2 MCP-level tests against a local TLS server: saved page with text and link record; `already_saved`; link-only does not block; 403 with `cf-mitigated`; resume after restart; RSS episode as audio; hosted TDM header reservation; `robots.txt` disallow. Broker tests for the grant, the separate pool and header pass-through.
- [ ] 4.3 Real-model check on the subscription: agents call `save_source(url)` instead of retyping, follow `still_working` with one `read_page`, and relay `refused` and `saved_link_only` honestly. Evidence: a private run record, noted in the PR.
- [ ] 4.4 Live acceptance after release: a web article, a PDF and a podcast episode saved through a hosted chat app on a personal server, then on a canary cell. Evidence: a private run record, noted in the PR.
