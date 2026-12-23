## MODIFIED Requirements

### Requirement: Trash carries the part pages of a Source

Trashing a Source page SHALL move its hidden part pages to Trash beside it and remove their index rows. Recovering the page SHALL bring its part pages back beside it and index them again. Only emptying Trash and statement removal, as the `statement-removal` capability defines it, SHALL remove part pages. When a Source page is removed outside the service, reconcile SHALL report its part pages and leave them.

#### Scenario: A trashed Source comes back whole
- **WHEN** a Source page with part pages is trashed
- **THEN** a search finds no text of its part pages
- **AND** after its recovery, its part pages are beside it and a search finds text from its last part
