## ADDED Requirements

### Requirement: A Cloud export gives shared originals their own file names

A Cloud export SHALL write each original that shared storage holds at the path that its page names, byte-identical, once for each live page that files it. The archive SHALL keep the format marker of shared storage.

#### Scenario: A person exports a memory with a stored PDF

- **WHEN** an owner exports a Cloud memory whose page names a PDF that shared storage holds
- **THEN** the archive contains the PDF at the path that the page names, and its SHA-256 equals the one on the page
- **AND** no member has the same bytes under a checksum name

#### Scenario: A page of another original refers to this one

- **WHEN** the page of a video's frame holds the checksum of the video, and only one live page files the video
- **THEN** the archive contains the video once, under its name

#### Scenario: Two pages file the same bytes

- **WHEN** two live pages file identical bytes under two names
- **THEN** the archive contains both names, each byte-identical

#### Scenario: The archive is restored

- **WHEN** an export with named originals is restored
- **THEN** every page opens its original, and a new file goes to shared storage

### Requirement: An export keeps every shared object that something else refers to

A Cloud export SHALL also keep an object at its storage path when any file in the archive holds its checksum, unless that file is a live page that got its name or that files another original. It SHALL keep an object at its storage path alone when its bytes do not match its checksum, when no page names it, or when no name fits the limits of the archive. When not every name fits, it SHALL write the names that fit and keep the object at its storage path. Names SHALL NOT make an export fail.

#### Scenario: One of two copies is in Trash

- **WHEN** a live page and a page in Trash file identical bytes
- **THEN** the archive contains the named file and the object at its storage path
- **AND** recovery from Trash after a restore gives the file back

#### Scenario: The owner deleted one of two copies

- **WHEN** a live page files an original, and the page of a deleted original still names the same bytes
- **THEN** the archive contains no file at the path of the deleted original

#### Scenario: Three pages file one large recording

- **WHEN** three live pages file one large recording, and the planned size holds only one more copy
- **THEN** the archive contains the recording under at least one of its names and at its storage path

#### Scenario: Second copies would pass the default limit of the restore

- **WHEN** an archive fits the default limit of the restore without second copies, and would pass it with them
- **THEN** the archive leaves with the copies that fit, and the restore in the guide accepts it

#### Scenario: A name cannot be placed

- **WHEN** a page names its original at a path that another file, a folder or the archive's path rules exclude
- **THEN** the archive contains the object at its storage path, and the export completes

### Requirement: The planned size of an export leaves room for names

The pause of a Cloud export SHALL report a planned size that holds a second copy of each shared object, up to the limit of an export.

#### Scenario: Two pages file the same large recording

- **WHEN** two live pages file one large recording, and the pack may write no more than the planned size
- **THEN** the archive contains the recording under both names

## MODIFIED Requirements

### Requirement: Export contains canonical owned vault data
A completed export SHALL preserve the exact bytes and vault-relative paths of canonical user-owned Markdown, sources, evidence and other durable vault files, including governed Markdown such as `Knowledge Base/log.md` and user-visible media sidecars. It SHALL exclude the runtime's own logs, query records, credentials, encryption keys, temporary or lock files, incomplete staging data, and rebuildable machine-local indexes such as embedding, lexical, graph, freshness, and CLIP databases.

#### Scenario: Canonical Markdown and media are exported
- **WHEN** a quiesced vault contains governed notes, sources, evidence, binary media, and user-visible Markdown sidecars
- **THEN** the export contains each canonical file at its original vault-relative path with byte-identical content

#### Scenario: Derived and secret material exists
- **WHEN** the cell also contains rebuildable SQLite indexes, caches, runtime logs, query records, credentials, keys, locks, and temporary files
- **THEN** none of those runtime or derived artifacts is included in the export
- **AND** their exclusion does not remove canonical Markdown or binary content

#### Scenario: A file of the owner has a name that the runtime also uses
- **WHEN** the owner keeps a page or file in a folder called `Models`, or a file such as `talk.key` or `yarn.lock` in a folder other than the log folders at the root
- **THEN** the export contains it, in every folder layout of the vault

#### Scenario: Knowledge Base activity history exists
- **WHEN** the canonical vault contains `Knowledge Base/log.md` or governed archive history under the vault
- **THEN** those vault-history files are included even though runtime service and query logs are excluded

#### Scenario: A vault whose root is the managed root is exported and restored
- **WHEN** a process that has resolved no vault exports such a vault, and another one restores the archive
- **THEN** the restore publishes every canonical file and the owner's review decisions
