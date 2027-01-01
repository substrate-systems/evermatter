## ADDED Requirements

### Requirement: The session's product profile has its own path

The service SHALL answer `POST /api/session_profile` with only the profiles of the request's working subjects and of their parent domains, compiled without a turn, a vector or a search. The path SHALL use the authentication, admission and request budget of the recall path, and it SHALL release its lines through an egress guard of its own. It SHALL be listed as no tool. Its `state` SHALL be `ready`, `none`, `unavailable` or `off`, and a failure SHALL never be `none`.

#### Scenario: A bound product with a long profile
- **WHEN** a request names a repository whose product has a profile with 24 live lines within the ceiling
- **THEN** the reply has `state` `ready` and holds all 24 lines, with `live` 24 and `omitted` 0

#### Scenario: No product is bound
- **WHEN** no working subject of the request has a profile that this caller may see
- **THEN** the reply has `state` `none` and no profile, and it does not say why

#### Scenario: Something could not be read
- **WHEN** the catalogue, the project registry or a page of the first bound product's profile cannot be read, or a release is lost before the answer leaves
- **THEN** the reply has `state` `unavailable` and no profile

#### Scenario: A session starts during a save
- **WHEN** the pages can be read, and the lookup for lines that another page replaced does not finish
- **THEN** the reply has `state` `ready` and serves the lines, and its header says that this was not checked

#### Scenario: Another product's page is being read
- **WHEN** the bound product's profile is readable and a visible page of another product's profile is still being read
- **THEN** the reply serves the bound product's profile as if that page were read

#### Scenario: Profiles are switched off
- **WHEN** `EVERMATTER_ACTIVATION_PROFILES` is `off`, or a profile budget of the vault is 0
- **THEN** the reply has `state` `off` and no profile

#### Scenario: A hidden page
- **WHEN** a page or a line is hidden from this caller
- **THEN** no field of the reply differs from a store without that page or line

#### Scenario: Existing replies
- **WHEN** a client calls `recall_context` over REST or the connector
- **THEN** its reply is the same, byte for byte, as before this path existed

### Requirement: The service log says why a session profile could not be read

When the session profile path answers `unavailable`, the service SHALL write one warning that says which kind of wait or failure stopped the read: a registry, the page index and its state, a page that waits to be indexed, a page that could not be read, a refused release, the used-up time or an error. The warning SHALL name no page, domain, project, folder or repository. The reply SHALL carry no reason, because a page hidden from the caller could be one.

#### Scenario: The page index is not ready

- **WHEN** a session start asks for its profile while the page index is being built
- **THEN** the reply is `unavailable` without a reason
- **AND** the service log holds one warning that names the state of the index

#### Scenario: The time runs out

- **WHEN** the read reaches its deadline
- **THEN** the service log says that the time ran out

### Requirement: A session profile is whole or says what is missing

The first bound product SHALL be served by whole lines in page order, up to 8,000 characters of printed lines without their references. A further bound product and a parent domain SHALL be served whole or named with their page. A line SHALL hold its sentence with the tags and the `(context)` at its end, and its release SHALL be decided on that whole text. Each profile SHALL carry `live`, `omitted` and `unreadable`.

#### Scenario: A profile over the ceiling
- **WHEN** the first product's live lines exceed 8,000 characters
- **THEN** the reply holds its lines up to the first that does not fit, and `omitted` counts the others

#### Scenario: A second product does not fit
- **WHEN** a second bound product does not fit whole in what is left
- **THEN** it is named with its label and page, and none of its lines is served

#### Scenario: A rule with an exception
- **WHEN** a profile line ends in tags or in a `(context)`, such as the exception of a rule
- **THEN** the served line holds them
- **AND** a page withheld from the caller that the context links withholds the line

#### Scenario: Text stands indented below a line

- **WHEN** a goal ends with "except:" and its exceptions stand in a nested list or an indented paragraph below it
- **THEN** `unreadable` counts the unit, and a nested line with its own category does not count

#### Scenario: A profile page has text and no line

- **WHEN** the page of the session's product holds only prose or plain bullets, and the caller has unrestricted source access
- **THEN** the reply names the page with `live` 0 and `unreadable` 1, and its state is not `none`

#### Scenario: A line that goes on in a second row
- **WHEN** a unit's sentence goes on in the next row of the page, which the grammar does not read
- **THEN** `unreadable` counts the unit

#### Scenario: A broken line
- **WHEN** a profile page holds a unit with a parser error and an ordinary bullet
- **THEN** `unreadable` counts the unit and not the bullet
- **AND** a caller without unrestricted source access gets null instead of the count
