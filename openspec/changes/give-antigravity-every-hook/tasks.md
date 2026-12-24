## 1. Facts and messages

- [x] 1.1 Record payloads and log rows of the real client with invented content, as test data for every case in decision 9.
- [x] 1.2 `evermatter_antigravity.py`: the reply format, the root conversation, what is new for it (decisions 1 and 2), and a shortened conversation (decision 3). Tests first.
- [x] 1.3 Register the message hook in `_write_antigravity_hooks`, and start the hooks from compiled code. Correct the comments that say the client has no such event.

## 2. End of a turn

- [x] 2.1 The reader of the log, and lazy tools in the tool-result hook and its matcher (decision 4).
- [x] 2.2 The reminder after a landing and the length rule use it, on every root `Stop` that ends a turn. A message counts once, and so does a landing.
- [x] 2.3 The file check uses it (decision 5).

## 3. Self-hosted, update and pages

- [x] 3.1 The template, and `install-hook --client antigravity` with `--check` (decision 6). First show on the client that the local connection works from inside a plugin.
- [x] 3.2 The start text for the self-hosted plugin, at a start and after a shortening.
- [x] 3.3 The notice about an old plugin (decision 7).
- [x] 3.4 `README.md`, `docs/ai-assistant-guide.md`, `docs/cloud-plugin-distribution.md`, `plugins/cloud/definition.json` and the edition's readme: the one-line install and update, what the hooks do at each level, that the install line needs `git`, the gap of decision 3, scripted runs, and that the App is not proven. One user note.
- [x] 3.5 The hooks ask the service of this machine only while the plugin is connected to it, and each connection has a state of its own. They do nothing in a conversation that began with another connection (decision 1). The installer takes no address from a `.env` file (decision 6).

## 4. Proof and delivery

- [ ] 4.1 The client test passes on the built plugin, for Cloud and for self-hosted. Its result, with the client's version, stands in the pull request.
- [ ] 4.2 Strict gate, public-artifact gate, the changed test modules, and a blind review with a second pass for credentials.
- [ ] 4.3 After the release, install the published plugin with the documented line and run the client test on it.
- [ ] 4.4 The live run on the real model. Settle decision 1 by its result.
- [ ] 4.5 The App: a message, a start, the end of a turn. Then change what the pages say about it.
- [ ] 4.6 Before the plugin is listed: no notice for a plugin from the Marketplace (decision 7), in the code and in the requirement.
