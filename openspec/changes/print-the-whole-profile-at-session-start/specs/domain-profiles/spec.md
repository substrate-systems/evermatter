## ADDED Requirements

### Requirement: The session's product profile has its own path

The service SHALL answer `POST /api/session_profile` with only the profiles of the request's working subjects, compiled without a turn, a vector or a search. The path SHALL use the authentication, admission, request budget and terminal egress of the recall path. It SHALL be listed as no tool. With `EVERMATTER_ACTIVATION_PROFILES=off`, or with a profile budget of 0, it SHALL return no profile line.

#### Scenario: A bound product with a long profile
- **WHEN** a request names a repository whose product has a profile with 24 live lines within the ceiling
- **THEN** the reply has `product` `bound` and holds all 24 lines, with `live` 24 and `omitted` 0

#### Scenario: No product is bound
- **WHEN** no working subject of the request has a profile that this caller may see
- **THEN** the reply has `product` `unknown` and no profile, and it does not say why

#### Scenario: A profile page is still being read
- **WHEN** a page in the profile area that this caller sees has not been read yet
- **THEN** the reply has `pending` true

#### Scenario: A hidden page
- **WHEN** a page or a line is hidden from this caller
- **THEN** no field of the reply differs from a store without that page or line

#### Scenario: Existing replies
- **WHEN** a client calls `recall_context` over REST or the connector
- **THEN** its reply is the same, byte for byte, as before this path existed

### Requirement: A session profile is whole or says what is missing

The first bound product SHALL be served by whole lines up to 8,000 characters. A further bound product SHALL be served whole or named with its page. Each profile SHALL carry `live`, `omitted` and `unreadable`.

#### Scenario: A profile over the ceiling
- **WHEN** the first product's live lines exceed 8,000 characters
- **THEN** the reply holds the first lines that fit, and `omitted` counts the others

#### Scenario: A second product does not fit
- **WHEN** a second bound product does not fit whole in what is left
- **THEN** it is named with its label and page, and none of its lines is served

#### Scenario: An item that is no line
- **WHEN** a profile page holds a list item that the parser cannot read as a unit, and that is no relation, link list or task
- **THEN** `unreadable` counts it
- **AND** a caller without unrestricted source access gets null instead of the count
