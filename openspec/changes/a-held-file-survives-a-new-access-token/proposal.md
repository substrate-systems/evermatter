## Why

An app that signs in to a personal server renews its access token at least once an hour. Each renewal starts a new access session inside the same login. An uploaded file that could not be saved at once was held for the access session that asked for the upload. After the renewal the same app could no longer save the file, read its status or cancel it, although the file was still on the server and the login was still open.

The same rule refused a file that was sent after the access token had ended, even when the upload ticket was still valid.

An upload in parts already keeps its authority after its access token ended. This change lets every other upload outlive that end too.

## What Changes

- A ticket, its link, its status record, a held file, an upload session and the note of a kept file record the login beside the access session that they record today. The login is one value over the refresh family, client, issuer, audience, session generation and authorization session of the access token that verified the request for the ticket.
- A durable session without a refresh family is never renewed. It has no login value, so this release still writes records that name only the access session, and that session keeps them.
- Redeeming, reading a status, cancelling and counting accept the access session or the login. Another app, another login of the same app, another person and a closed login get the answers they get today.
- The quotas of held files, tickets and upload sessions count by login, so a renewal gives no second quota, and a file counts once.
- When the file of a ticket or a link arrives, the open login stands in for the end of the access token, as it does for an upload in parts. The other rules of an upload in parts, such as the owner's own login, do not extend to it. A closed login, a revoked session and a changed session generation still refuse. Download links keep their rule.
- A record that names no login keeps the earlier rule until it expires: it ends with its access session, and the ticket or the link then takes no file.
- A session store that cannot be read answers 503 with "try again" and leaves the ticket usable. Before, one failed read ended the ticket, and the answer called it used.
- A login that opens an upload in parts on a personal server ends its own older upload of the same file to the same place. A Cloud cell does this already.

## Capabilities

### Modified Capabilities

- `client-artifact-preservation` binds held files, upload statuses, tickets and links to the login instead of to one access token, and replaces an abandoned upload in parts.
- `attachment-source-ingestion` and `personal-original-eviction` name the login where they named the session.

## Impact

`held_uploads.py`, `upload_handoff.py`, `upload_sessions.py`, `server_transfer.py`, `auth_sessions.py`, `write_intake_pins.py`, `client_artifacts.py`, `memory_settings.py` and their tests.

A login has room for four uploads in parts at once, and a renewal no longer gives it four more. An abandoned upload keeps its slot until 24 hours after its last part, unless the same file is sent to the same place again. That wait is left in three cases: the file is not sent again, it is sent under another name or to another place, or it is a chat export for the import, whose uploads each name their own hold. The sender can end such an upload earlier, and so can its login, with `cancel_uploads` and the upload's status name.

The stored records get one more field, a digest. An earlier release ignores it and applies its own rule, with one visible difference: it shows that digest to the login that owns the upload, in the answer to a status call. Evermatter Cloud records no second value, because its login does not change with an access token.

## Order

Three other changes modify the same requirements. `return-upload-values-not-commands` and `rename-agent-surfaces-to-evermatter` both modify "The upload handoff has an import lane", and `replace-agent-tool-surface` modifies "MCP authorization admits an exact-byte upload handoff". All three name the login now. Of the changes that modify one requirement, the one that is archived last must carry the text of the others.
