# Delta for vault-skills

## ADDED Requirements

### Requirement: The catalogue is short on a turn that gives page lines

On a turn whose reply still holds `page_lines` after the terminal filter, the catalogue SHALL take the form of a reply without room for it: `turn_items` with the items that fit the turn, a count in `note` and the calls that list and find the rest. The reply SHALL NOT record the catalogue as delivered.

#### Scenario: One listed skill fits

- **WHEN** a turn gives lines and one of many listed skills shares its words
- **THEN** `turn_items` holds that skill with its ref, and `note` counts the others

#### Scenario: A later turn without lines

- **WHEN** a turn gave lines and the next one in the conversation names no page
- **THEN** that next reply lists the catalogue whole
