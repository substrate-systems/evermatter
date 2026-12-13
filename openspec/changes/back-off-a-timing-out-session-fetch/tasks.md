## 1. Hook

- [x] 1.1 Count consecutive session-context timeouts per session; after the second, pause the fetch for one minute, doubling per further timeout up to ten minutes; log `session=skipped`; clear the count on any answer inside the budget and on a lifecycle event.
- [x] 1.2 Regenerate the committed plugin and cloud copies of the hooks.

## 2. Footprint script

- [x] 2.1 Model native MCP mode in `scripts/context-footprint.py`, reading the activation text from the hook.

## 3. Proof

- [x] 3.1 Test the back-off with the hook and a scripted service: two timeouts then no request, one try after the first pause, a doubled pause after a further timeout, an answer between two timeouts keeping the fetch going, a real `PreCompact` through the checkpoint script ending the pause, and a future-dated record holding nothing.
- [x] 3.2 Run the pre-registered real-model comparison of a once-per-session activation text against the current text, judged blind. It did not show the cadence safe, so the cadence was taken out and the back-off ships alone.

## 4. Release

- [ ] 4.1 Independent review, merge and release.
- [ ] 4.2 Archive this change with `openspec archive` after the release.
