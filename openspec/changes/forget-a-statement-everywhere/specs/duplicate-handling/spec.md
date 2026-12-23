## MODIFIED Requirements

### Requirement: A fold retires one copy and keeps everything it carried

A fold SHALL retire one copy in favour of one canonical page whose payload is identical, and SHALL run only through the `fold-duplicate` curation step. At proposal, preview and apply the system SHALL re-verify that both pages are live, are in the same lane and protection class, and hold payloads that re-hash identical, and that the canonical payload is readable. A fold across lanes, across protection classes, or between pages whose bytes differ SHALL be refused.

The fold SHALL:

1. Merge into the canonical page's frontmatter the copy's evidence families, import mappings and `ingested_into` back-references.
2. Rewrite each inbound reference to the copy in other live pages so that it names the canonical page.
3. Mark the copy's page `status: superseded` with `duplicate_of` and `superseded_by` naming the canonical page, through the writer that marks recap revisions superseded.
4. Move the copy's original bytes to the vault trash. A text Source has no separate bytes, so its marked page stays as the whole copy.

No other change SHALL occur. The canonical page's payload and original bytes stay byte-identical. The choice of canonical page is the agent's judgement, shown in the preview. The work item SHALL suggest the canonical page that the audit requirement above defines (the oldest filing, by recorded capture date and then path, unless a citer pins another member), and the system SHALL NOT choose.

The fold is the only way to retire a Source or Evidence page in favour of another. Only the erasure of a captured Source, as the `captured-source-erasure` capability defines it, and statement removal, as the `statement-removal` capability defines it, delete one. `edit_note`, `replace`, `supersede`, `move` and `delete` SHALL keep refusing Sources and Evidence.

#### Scenario: A copy folds into the oldest filing

- **WHEN** a plan folds an Evidence copy into its canonical page
- **THEN** the canonical page lists both families and both import mappings
- **AND** pages that linked to the copy now link to the canonical page
- **AND** the copy's page is marked superseded with `duplicate_of`, and its bytes are in trash
- **AND** the canonical page's original bytes are unchanged

#### Scenario: Bytes differ at apply

- **WHEN** either page changed between preview and apply so that the payloads no longer match
- **THEN** the step is refused as stale and writes nothing

#### Scenario: Other tools still refuse Sources and Evidence

- **WHEN** an agent calls `delete` or `supersede` on a Source or Evidence page
- **THEN** the call is refused exactly as before this capability
