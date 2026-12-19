# Design

## Decision

The value is the release. `package_skills.release_version()` fills the stamp and gives the server its side of the comparison, so the two cannot differ within one release.

## Rejected

- **A digest that only packaging or a release writes.** The committed plugin folders would carry a stale digest between releases, and an evaluation that loads the plugin from a checkout would get the compact reply instead of the one that users get.
- **Plugin folders that only a release writes.** Evaluations and tests that read them would run on old skill text.
- **A merge driver.** The host of the pull requests does not run one.
- **One digest for each skill.** The handshake covers the whole set, and a client presents one value.
- **Marketplaces pinned to a release.** It would remove the second cost in the proposal. It needs a branch that each release moves, and one edit in the marketplace repository. That is a separate change, and nobody has tried it yet.

## Proof

- A test edits one skill, runs both packagers and asserts that only that skill's copies change.
- The served self-hosted plugin holds the same hooks and skills as the hooked edition.
- Two branches that edit different skills merge cleanly.
