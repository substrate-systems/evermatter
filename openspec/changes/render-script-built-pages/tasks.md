# Tasks

## 1. Containment

- [ ] 1.1 Add the supervisor with its minimal environment, watchdog and limits.
- [ ] 1.2 Add the proxy that accepts only `CONNECT host:443` and connects only to the public address that it checked, with the address rules of the existing fetch.
- [ ] 1.3 Add the isolated child: browser settings, robots check for each origin, page picture, visible text and rendered document.
- [ ] 1.4 Probe for the browser, bubblewrap and the jail, and name each missing part.

## 2. Saving

- [ ] 2.1 Add `render_below_chars` and the column switch to the `web-page` row, and `render: off` to the deployment setting.
- [ ] 2.2 Render in the page branch, check the rendered document for a paid mark or a reservation, and file the picture with its text.
- [ ] 2.3 Add `saved_rendered` and the replies of D7, also for a later read of the reference.
- [ ] 2.4 Add `options={"render": true}` and the repeat save of D8.

## 3. Install and documentation

- [ ] 3.1 Add the `render` extra to the `standard` and `media` profiles and fetch the browser at install and upgrade.
- [ ] 3.2 Add the `doctor` check.
- [ ] 3.3 Update the shipped skill and the reference page, regenerate, and add the user note.

## 4. Proof

- [ ] 4.1 Serve a hostile page that tries loopback, the host's network address, a link-local address, a name that changes its answer, a redirect, WebSocket, WebRTC, a service worker, `file:` and a download. Each listener on the host records nothing. The same page outside the jail reaches each listener that a page can reach.
- [ ] 4.2 Repeat 4.1 inside the jail without the browser's proxy settings. The listeners still record nothing.
- [ ] 4.3 Show that each renderer process runs with a seccomp filter.
- [ ] 4.4 Remove the browser, then bubblewrap, then switch rendering off. Each reply names its reason and keeps today's outcome.
- [ ] 4.5 Serve a page that uses memory without bound and one that never rests. The first is ended with its reason, and a recall made at the same time is not slower than usual. The second is captured.
- [ ] 4.6 Serve a page whose data address is disallowed by robots.txt. That address gets no request.
- [ ] 4.7 On the released service, from a real agent, save the reported page, two other script-built pages and two ordinary articles. The agent answers questions about the rendered pages, and the articles stay `saved`.
- [ ] 4.8 Get an independent review that covers the containment.
