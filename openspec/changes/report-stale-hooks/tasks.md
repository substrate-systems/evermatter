## 1. Stamp and check

- [x] 1.1 Write the stamp from `install-hook`, one entry per settings path, with the route, the health URL and the refresh arguments. Evidence: `tests/test_hook_stamp.py`.
- [x] 1.2 Add the retrieve hook's once-per-session check: one cached `/health` request a day per hook home, saved before it is sent, run after the retrieval ladder inside its budget, the silent cases, and the pinned refresh line. Evidence: `tests/test_hook_stamp.py`, `tests/test_nudge_diet.py`.
- [x] 1.3 Keep the Cloud hook archive free of network imports, and regenerate the plugin and Cloud copies. Evidence: `tests/test_cloud_plugins.py`, `scripts/cloud-plugin.py check`.

## 2. Closure

- [x] 2.1 Archive the shipped `capture-what-the-person-says` change.
- [ ] 2.2 Independent review, merge and release.
- [ ] 2.3 Archive this change with `openspec archive` after the release.
