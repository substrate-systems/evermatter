## MODIFIED Requirements

### Requirement: Pack Records guidance does not fork core
Guidance packs MAY suggest Records use, folders, fields, templates, query views, capture guidance, and review workflows for domains such as health, personal records, business, and creative work. A domain pack MAY carry manifests without rows, which become collections only through a confirmed `pack.install` or `pack.upgrade` that uses the create and guarded revise paths and their validator. Packs SHALL NOT introduce domain-specific storage engines, rigid taxonomies, or hidden migrations.

#### Scenario: Health pack guides without activating silently
- **WHEN** the health guidance pack is selected
- **THEN** bootstrap may explain training, symptom, measurement, protocol, or appointment Records but creates or migrates none without explicit user action

#### Scenario: Pack language stays advisory
- **WHEN** personal-records guidance discusses vehicle-maintenance fields
- **THEN** the adjacent collection manifest remains the binding schema and the generic collection validator remains the only enforcement path

#### Scenario: A domain pack's collections arrive only through a confirmed install
- **WHEN** an owner previews a domain pack that carries three collection manifests
- **THEN** no collection exists until `pack.install` runs with the preview's `plan_id`
- **AND** each created collection passes the same manifest validation as `records.create`
