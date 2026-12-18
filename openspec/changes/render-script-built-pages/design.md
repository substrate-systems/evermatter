# Design

## Context

The fetch works. Its verdict is wrong: any extracted text counts as the page. Three things are missing:

1. a sign that the HTML is not what a visitor sees;
2. a way to run the page's scripts without giving them the person's computer;
3. a label for a capture that is not the site's own file.

Load target: one person, a few such saves a day, one at a time, on the computer that also serves their memory.

## Approaches considered

- **Read the data blocks in the HTML.** `application/json` and `application/ld+json` blocks need no browser. They give data and not what a visitor sees, and nothing for a page that loads its content later. This can be added on its own.
- **Render on another machine.** This contains the page best, but it sends the person's links to another system. It is the likely shape for Cloud cells later.
- **Render locally in a kernel jail.** This is the choice. Containment comes from the environment and not from browser settings, because a setting does not bind an exploited process.

## Decisions

### D1. When a page is rendered

After the fetch has passed every existing rule, the service renders the page when its main text is absent or shorter than `render_below_chars` on the `web-page` row. The number decides whether to look. It never decides what the page means.

When the service decided, it files the rendering only if its visible text is longer than the main text that it already had. A short ordinary page therefore stays `saved` with its HTML.

The agent can also ask, with `options={"render": true}`. This is for a page whose HTML holds enough unrelated text, such as a consent notice, to pass the limit. The save reply and the skill teach it.

A page over the extraction budget has no measured text, so only the agent's request renders it.

### D2. What is kept

One Source holds a picture of the whole page as its file, up to a fixed height, and the text of `document.body.innerText` as supplied text. The text starts with lines that the service writes: the address, the final address, the time, the browser version, how many requests were refused, and that scripts ran without a sign-in. The Source's provenance names the renderer as the maker of the text.

The HTML is not kept, as for a page without main text today. The rendered document comes back to the service only to look for a paid mark or a reservation that a script inserted. Either one gives the outcome that it gives today.

### D3. The jail

The service starts one supervisor process with a minimal environment and no path to the vault. The supervisor runs the proxy and the watchdog, and starts bubblewrap. The page's browser and its driver run inside.

| Escape route | Mechanism | Holds alone |
|---|---|---|
| Loopback, home network and link-local addresses, by any protocol or by an exploited process | A network namespace with no interface but its own loopback. The one way out is a Unix socket to the proxy. | yes |
| A name or a redirect that leads to a private address, and DNS rebinding | The proxy accepts only `CONNECT host:443`, resolves the name once, requires every answer to be a public address, and connects to that address. | yes |
| Local files, browser profiles and cookies | A mount namespace with the system, the browser and the Python environment read-only, and one empty scratch folder. Home, vault and state are not mounted. | yes |
| A process or a file that stays | A process namespace that ends with its parent, and a scratch folder that is removed with the job. | yes |
| Service workers, downloads, other URL schemes and a move of the page to another site | Browser settings and the child's request handler. | no; the jail bounds a miss |
| An exploited renderer | Chromium's own sandbox, always on. The jail is the second layer. | no layer holds against a kernel defect |

The service never starts Chromium without its sandbox. If the sandbox or the jail cannot start, the page is not rendered.

The proxy runs in the supervisor and not in the service, so neither its load nor a defect in it reaches the process that holds the vault.

A page can send what it holds to any public address, as in any browser. It holds nothing of the person's: no cookie, no account and no file.

### D4. The browser behaves honestly

The User-Agent carries Evermatter's token, and nothing hides that the browser is automated. The child reads `robots.txt` of each origin through the proxy and does not send a request that it disallows. Such a request counts as refused and the reply says so when there was one. If the page stays empty for that reason, the save stays as it would be today.

The page may not move to another site. When it does, the rendering ends and the reply says so, because the rules of the new address were never checked.

### D5. Limits

- One rendering at a time on a server, in the existing lane for pages.
- 30 seconds for the whole rendering. The page counts as ready when it has loaded and has sent no request for one second. A page that never rests is captured at 20 seconds, and the text header says so.
- The supervisor ends the whole tree above 1.5 GiB of resident memory.
- The proxy carries at most 50 MiB, 300 connections and 30 hosts.
- The picture stays under the row's size limit and the text under 100,000 characters. A cut is stated.
- The child runs at low priority. The call still answers within 10 seconds with `still_working` and a reference.

### D6. Where it runs and how the browser arrives

Rendering works on Linux and WSL2 where bubblewrap can create namespaces. Native Windows has no equivalent that was verified, Docker's default profile refuses namespaces, and macOS has no write path in the product today.

The extra `render` holds Playwright. The `standard` and `media` profiles include it, and install and upgrade fetch the matching headless Chromium. A save never downloads anything. A failed browser download never fails the install or the upgrade: it is reported, and rendering stays unavailable with that reason.

bubblewrap is a system package. The service checks for it and does not install it. `doctor` reports the browser, its version and whether the jail starts.

The deployment setting gains `render: off`, which takes effect without a release. The column decides where rendering is offered: `on` for `personal`, off for `hosted` and `business`.

### D7. What the reply says

| Case | Reply |
|---|---|
| The HTML holds the text | `saved`, as today |
| Rendered | `saved_rendered`. It says that the Source holds a picture and the text as this server's browser showed them on that date, that the site's own file is not kept, and what was cut or refused. |
| A rendering was needed and not possible | Today's outcome, the reason (no browser, no jail, platform, switched off) and what to do |
| The rendering failed, or showed no more text | Today's outcome and the reason |

Today's answer for a short page that could not be rendered is `saved` with `text: ready`. That stays, and the reply adds that the page may show more in a browser.

### D8. A repeat save

A rendered Source answers `already_saved`. A link-only Source is fetched again under the existing rule and can now be rendered. A Source that holds a short HTML text answers `already_saved`, unless the call asks for a rendering. Then the service files the rendering as a new Source and the reply names both.

## Left out

Cloud and business deployments, native Windows, macOS and Docker. Scrolling, clicking and consent notices. A new rendering of a page that was already rendered. Reading the data blocks.

## Risks

- **Content that appears only while a visitor scrolls is missing.** The picture shows what was there. The reply does not claim the whole page when the page is taller than the limit.
- **robots.txt of a data address can empty a page.** This is the honest result. The proof measures how often it happens on real pages.
- **The browser is large.** It is in two profiles, and an owner can switch it off and delete it.
- **A stale browser is an exposed browser.** Its version follows each release, and the jail and the sandbox both stand when it lags.
