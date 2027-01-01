## ADDED Requirements

### Requirement: A Cloud export gives shared originals their own file names

A Cloud export SHALL write each original that shared storage holds at the path that its page names, byte-identical, once for each page outside Trash that files it. It SHALL then omit the object at its storage path. The archive SHALL keep the format marker of shared storage.

#### Scenario: A person exports a memory with a stored PDF

- **WHEN** an owner exports a Cloud memory whose page names a PDF that shared storage holds
- **THEN** the archive contains the PDF at the path that the page names, and its SHA-256 equals the one on the page
- **AND** no member carries the same bytes under a checksum name

#### Scenario: Two pages file the same bytes

- **WHEN** two pages outside Trash file identical bytes under two names
- **THEN** the archive contains both names, each byte-identical

#### Scenario: The archive is restored

- **WHEN** an export with named originals is restored
- **THEN** every page opens its original, and a new file goes to shared storage

### Requirement: An export keeps every shared object that it cannot name

An object SHALL stay in the archive at its storage path when no page files it, a page under Trash files it, its bytes differ from a filing's binding, or a filing's name cannot be placed without a collision. This SHALL hold for all filings of the object together. When repeated names alone would pass the archive's size limit, the export SHALL keep the storage paths instead of failing.

#### Scenario: An object cannot be named

- **WHEN** shared storage holds an object that only a page under Trash files
- **THEN** the archive contains that object at its storage path
