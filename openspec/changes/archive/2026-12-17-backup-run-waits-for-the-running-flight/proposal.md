## Why

An owner who starts `exomem backup run` while the service's own backup flight runs gets "already running" and no backup. The running flight's snapshot may predate the request, so it does not stand in for a backup taken now.

## What Changes

- `exomem backup run` waits for a running flight to finish, within a bound, and then runs its own backup. The CLI says that it is waiting.
- A flight still running after the bound is reported as "already running".
- The service's scheduled cycle and the store-default migration keep the immediate refusal.

## Impact

- Specs: `personal-vault-backup`, the requirement that only one backup flight runs.
- Code: `vault_backup.run_cycle`, `vault_backup.run_now`, `vault_backup_cli`, `vault_store/default_migration`.
