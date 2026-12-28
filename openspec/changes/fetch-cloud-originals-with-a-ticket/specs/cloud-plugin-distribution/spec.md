## MODIFIED Requirements

### Requirement: The listed Claude edition ships no uploader

The listed Claude edition SHALL carry no upload block, no script, no shell command and no upload ticket or environment variable to use. The requirements on the upload block, its private copy and its digest do not cover this edition. Its `references/upload-block.md` SHALL keep that name, because server replies name it, and SHALL say how a file is kept instead. Its text on a stored original SHALL use only the reply's `link`, and SHALL tell the agent never to use or show the reply's `fetch` values.

#### Scenario: A reply carries upload values

- **WHEN** a server reply carries `send` values and names the upload-block reference
- **THEN** the reference says that nothing was kept, that the agent must not use the values, and which route keeps the file

#### Scenario: A reply carries download values

- **WHEN** a `download_files` reply carries `fetch` beside `link`
- **THEN** the edition's text tells the agent to give the person the `link` and never to use or show `fetch`
- **AND** the built edition holds no download command
