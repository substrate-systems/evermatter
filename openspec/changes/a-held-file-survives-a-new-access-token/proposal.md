## Why

An app that signs in to a personal server renews its access token at least once an hour. Each renewal starts a new access session inside the same login. An uploaded file that could not be saved at once was held for the access session that asked for the upload. After the renewal the same app could no longer save the file, read its status or cancel it, although the file was still on the server and the login was still open.

The same rule refused a file that was sent after the access token had ended, even when the upload ticket was still valid.

An upload in parts already keeps its authority across a renewal. This change gives every other upload the same promise.

## What Changes

- A ticket, its status record, a held file, an upload session and the note of a kept file record the login beside the access session that they record today. The login is the refresh family, client, issuer, audience and session generation of the access token that verified the request for the ticket.
- Redeeming, reading a status, cancelling and counting accept the access session or the login. Another app, another login of the same app, another person and a closed login get the answers they get today.
- The quotas of held files, tickets and upload sessions count by login, so a renewal gives no second quota, and a file counts once.
- The recheck of a ticket when its file arrives uses the rule of an upload in parts: the open login stands in for the end of the access token. A closed login, an ended session and a changed session generation still refuse. Download links keep their rule.
- A record of an earlier release names no login and keeps the earlier rule until it expires.

## Capabilities

### Modified Capabilities

- `client-artifact-preservation` binds held files, upload statuses and tickets to the login instead of to one access token.

## Impact

`held_uploads.py`, `upload_handoff.py`, `upload_sessions.py`, `server_transfer.py`, `auth_sessions.py`, `write_intake_pins.py`, `client_artifacts.py`, `memory_settings.py` and their tests.

The stored records get one more field, a digest. An earlier release ignores it and applies its own rule, with one visible difference: it shows that digest to the login that owns the upload, in the answer to a status call. Evermatter Cloud is unchanged, because its login does not change with an access token.
