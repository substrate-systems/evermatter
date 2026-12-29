## ADDED Requirements

### Requirement: A page that keeps a text on request has an empty body

`get` SHALL answer such a page with an empty `body` and a note, except in the one read that `client-artifact-preservation` names. With `include_raw=true` it SHALL answer `SECRET_BLOCKED` without `content`, whatever the secret parser finds. This is the one exception to the rules on the default response and on `include_raw`.

#### Scenario: The raw text holds only a short code

- **WHEN** a caller asks for the raw content of a marked page whose text has no registered secret
- **THEN** the reply is `SECRET_BLOCKED` and holds no text of the page
