## ADDED Requirements

### Requirement: A first source kind brings its sensitivity default

When a reclassification gives a source with an open kind its first chosen kind, and the page declares no sensitivity, the page SHALL take the sensitivity default of that kind, as a capture of that kind would. The result SHALL name the classes. A page that declares a class SHALL keep it unchanged.

#### Scenario: The default follows the kind

- **WHEN** a vault kind has the default `health`, and an unlabelled source with an open kind is reclassified to it
- **THEN** the page declares `health` and the result says so
