## MODIFIED Requirements

### Requirement: Links are fetched on the person's device

`evermatter save <link>` SHALL resolve and download the media on the machine that runs it. It SHALL read a browser login only through the resolver's own cookie option on that machine. No cookie, token for the link's site or signed media address SHALL reach the service. The service SHALL fetch a link for a caller only through `link-acquisition`. The command SHALL ship as the optional extra `evermatter[link]` and SHALL leave every other command unchanged when the extra is absent.

#### Scenario: A paid video post is saved with the person's login
- **WHEN** a person runs `evermatter save <link> --browser <name>` for a video that needs their login
- **THEN** the device downloads the video using that browser's login
- **AND** the service receives the file, the link record and the person's note, and no cookie

#### Scenario: The extra is not installed
- **WHEN** a person runs `evermatter save` without the `link` extra
- **THEN** the command names the extra to install and changes nothing

#### Scenario: The browser's cookie store is locked
- **WHEN** the browser's cookie store is locked or encrypted
- **THEN** the command stops with the closed code `COOKIES_UNREADABLE` and downloads nothing

#### Scenario: A link-only Source does not stop the download
- **WHEN** a Source at the link's canonical address keeps only the link, and a person runs `evermatter save <link>` for it
- **THEN** the command skips its duplicate stop, downloads the media and files the original

#### Scenario: An agent's link reaches the service
- **WHEN** an agent calls `save_source(title, url)` with no content, no files and no options
- **THEN** the service fetches the link through a `link-acquisition` route, without any login

### Requirement: The provider pack holds the policy and the command applies it

The shipped pack `link-providers` SHALL hold one row for each provider, with the closed attributes `extractor` and `keeps` (`original` or `link`), and MAY hold rows matched by `hosts` or `mime` with the attributes that `link-acquisition` defines. Exactly one row SHALL set `fallback: true`. The command SHALL read the extractor rows and branch on their attributes, never on a row key. The service SHALL take policy decisions from the pack only for the routes of `link-acquisition`.

#### Scenario: The pack has two fallback rows
- **WHEN** the registry loads a pack with two rows that set `fallback: true`
- **THEN** the registry refuses the pack

#### Scenario: A host row leaves the command unchanged
- **WHEN** the pack holds a host row and a person runs `evermatter save` for a link on that host
- **THEN** the command applies the extractor rows as before and ignores the host row

### Requirement: A link that keeps only the link saves a note

A row that keeps `link`, or a link with no row, SHALL save a text Source. The Source holds the given URL and the person's note. It needs no download and no network resolve. The Source SHALL carry the `document_form` `citation-record`. Such a Source SHALL NOT stop a later `evermatter save` for the same address: the command's duplicate stop applies only to a Source that `holds_content` — an original file or a `full-text` form — so a `content` save with `url` and no form does not stop it either.

#### Scenario: A link with no row uses the fallback
- **WHEN** the resolver's URL match names an extractor with no row
- **THEN** the command saves the link and the person's note only, and makes no network request to resolve it

#### Scenario: A link-only save is a citation record
- **WHEN** the command saves a link whose row keeps `link`
- **THEN** the saved Source has the `document_form` `citation-record`

### Requirement: A read-only operation finds a link that is already saved

`inspect_memory` SHALL offer one read-only operation, `sources.by_url`. It SHALL return the caller-visible Sources for a canonical URL, at most five, including the owner's raw-protected ones. It SHALL also return the largest file that the service accepts. It SHALL add no public tool. The command SHALL call it before any download, and only a Source that `holds_content` SHALL stop it with "already saved". Identical bytes SHALL dedupe by hash. A matching URL SHALL NOT make two Sources duplicates.

#### Scenario: A rerun finds the earlier save
- **WHEN** a person saves a link that an owner-only Source already holds under its canonical URL
- **THEN** the command says "already saved", names the Source and downloads nothing

#### Scenario: A caller may not read the earlier save
- **WHEN** a caller without access to raw-protected pages runs the operation
- **THEN** the owner-only match is not disclosed

#### Scenario: A link-only match does not stop the download
- **WHEN** a Source at the link's canonical URL keeps only the link, and a person saves that link
- **THEN** the command continues to the download
