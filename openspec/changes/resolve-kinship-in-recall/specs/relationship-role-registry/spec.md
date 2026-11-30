## ADDED Requirements

### Requirement: Relationship roles live in a vocabulary registry

Evermatter SHALL keep relationship roles in a `relationship-roles` vocabulary registry with a shipped core pack and a vault overlay. Each role SHALL list the forms that name it and MAY list forms that name the owner's holder without a marker. The core pack SHALL list no such bare form. An entity's `relationship` value SHALL map to a role only when the whole folded value equals the role's key or one of its forms.

#### Scenario: A whole value maps to a role

- **WHEN** an entity declares `relationship: Mother`
- **THEN** it holds the role `mother`

#### Scenario: A partial value maps to nothing

- **WHEN** an entity declares `relationship: mother-in-law` and no role lists that form
- **THEN** it holds no role and audit reports the value once as unmapped

#### Scenario: An overlay edit takes effect without a rebuild

- **WHEN** the vault overlay adds a form to a role
- **THEN** the next recall request matches the new form, and maps any value it now covers, without an index rebuild
