## MODIFIED Requirements

### Requirement: Status reports an import and an export that fail independently

`observe_transfer` with `status` SHALL return `{success:true, action:"status", as_of, import, export}`. `import` SHALL be `null`, an import view or an error half. `export` SHALL be an export view, `{state:"unavailable", code:"EXPORTS_NOT_OFFERED"}` when exports are off, or an error half. A failure of one half SHALL NOT hide the other.

For an adoption import that is `done` and not discard-requested, the import view SHALL add `staged_folder` (`_Imports/<import_id>`) and `next` (`adoption_studio`, `action:"start"`, that path). For a `ready` export, the export view SHALL add `download` with the Home URL (fragment `#your-data`) and no argument list and no command.

`import_handoff` SHALL return `{success:true, action:"import_handoff", open_import, routes}`. Routes SHALL be ordered, with `cli` first for a client that identifies as a coding client and `browser` first otherwise. A route SHALL carry values and SHALL NOT carry an argument list or a command. A route's name SHALL be a value, never a field that holds text; the skill names the pinned command for the `cli` route. The `attachments` route SHALL take its file and byte bounds from the gateway's artifact-grant constants.

#### Scenario: The import half fails while the export half works

- **WHEN** the imports API fails and the exports API answers
- **THEN** `import` is an error half and `export` is the export view

#### Scenario: A finished adoption import

- **WHEN** an adoption import is `done`
- **THEN** the status names `_Imports/<import_id>` and the exact `adoption_studio` arguments to start on it

#### Scenario: The import handoff carries no argument list

- **WHEN** an agent reads `import_handoff`
- **THEN** no route carries `argv` or a command, and the skill, not the reply, names the pinned command for the `cli` route

### Requirement: No tool result carries bytes or links

A transfer tool result SHALL NOT contain a presigned part URL, an import recipient, an export download link, `urls_expire_at`, or any `ciphertext_*` field. Archive bytes SHALL NOT pass through a tool. A result SHALL give the owner's next step as a Home URL or a named route, and SHALL NOT give it as a command.

#### Scenario: A ready export

- **WHEN** an export is ready
- **THEN** the status gives the Home URL and no link that opens the archive, and it holds no command
