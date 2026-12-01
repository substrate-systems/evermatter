## Why

Only a managed upgrade on the service host refreshes hooks, so a machine that is only a client keeps the hooks of whatever package it last installed. Such a machine misses rules that the service already ships. `install-hook --check` passes there, because it compares the hooks with the installed package, which is stale too. Nothing tells the person (incident of 2026-11-30).

## What Changes

- `install-hook` writes a stamp beside the hook scripts. For each settings file the stamp records the release that copied the hooks, the service's `/health` URL, how to upgrade this install, and the `install-hook` arguments that refresh this profile.
- On a session's first prompt, the retrieve hook compares the stamp with the release that the service's `/health` reports. When the hooks are older, it adds one line that names this machine's exact refresh. The agent tells the person once.
- The hook asks `/health` at most once a day per hook home, with a one-second bound, and caches the answer or the failure. It sends no request unless it can first save that record. It runs after the retrieval ladder and only inside the ladder's budget. It stays silent when it cannot tell: no stamp entry, no URL, an unreachable service, or a plugin install.
- The refresh depends on the install route: a uv tool, pipx, a wheel in a venv that has pip, an editable checkout, a managed service host, or unknown. A managed host gets only the `install-hook` step, run as `evermatter install-hook`, because its service is already current and no stored interpreter path stays current there. An unknown route gets `install-hook` and the install docs.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `retrieve-inject-hook`: the installer stamps each profile, and the hook reports a stale stamp once per session.

## Impact

- `src/exomem/hook_stamp.py` (new), `install_hook.py`, `client_config.py` (a Codex registration reader beside the Claude one), `_hooks/exomem_retrieve_nudge.py` and `_hooks/exomem_local_credentials.py`, with the generated plugin and Cloud copies.
- Hooks installed before this release carry no check. They gain it on their next refresh, so a machine that is already stale stays unreported until someone refreshes it once by hand.
- A fresh session adds at most one second, once a day per hook home, when `/health` is slow. Every other prompt adds two small file reads at most. The line costs 159 bytes of template plus the command, and only when stale.
- No tool schema, stored data or service route changes. The Cloud hook archive gains no network import: the request lives in the self-hosted credential module.
