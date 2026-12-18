# Proposal

## Why

Some pages hold almost no text in their HTML. A script fetches and shows the content after the page opens. A yearly report page of a game platform is one example.

Today `save_source(title, url)` handles such a page badly in two ways. When the HTML has no main text, only the link is kept. When the HTML holds a short placeholder, the service files that placeholder and answers that the text is ready. In both cases the person must describe the page to the agent or upload a screenshot.

## What Changes

- When a fetched page holds too little text, a personal server opens it in a browser that has no access to the person's files, accounts or network. It files a picture of the page and the text that a visitor sees.
- The agent can ask for this on any page with `options={"render": true}`.
- A new outcome `saved_rendered` says that the Source holds this server's rendering, and not the site's own file.
- When the server cannot render, the reply keeps today's outcome and names the reason and what to do.
- The managed install profiles `standard` and `media` install the browser. A setting switches rendering off without a release.

## What stays the same

- The rules for robots.txt, reservations, paid pages, redirects and refused addresses apply before a page is rendered. Rendering never gets past a sign-in, a paywall, a bot check or a rate limit.
- Cloud cells, business deployments, native Windows, macOS and Docker do not render. They answer as today.
- A page whose HTML holds its text is saved as today, without a browser.

## Reuse

Chromium and Playwright render the page, and bubblewrap isolates it. The address check, the robots reader, the filing path and the child-process pattern already exist.

The custom part is a small proxy that connects only to public addresses, the isolated child and its supervisor. The packaged proxies that were considered do not resolve a name once, check every answer and connect to the checked address. The added upkeep is the browser version, which follows each release.

## Capabilities

### New Capabilities

- `page-rendering`: when a personal server renders a page, how the browser is contained, what is kept and what the reply says.

### Modified Capabilities

- `link-acquisition`: the outcome `saved_rendered` joins the closed set.

## Impact

- Code: `link_acquisition.py`, `link_providers.py`, the `web-page` row, `service_upgrade.py`, the install scripts, `doctor`, and new modules for the supervisor, the proxy and the isolated child.
- Dependency: Playwright as a new optional extra. Chromium is downloaded at install and upgrade, about 320 MB with the driver.
- Order: `acquire-sources-from-links` and `ingest-media-links` archive first, because this change extends the outcome set that they define.
