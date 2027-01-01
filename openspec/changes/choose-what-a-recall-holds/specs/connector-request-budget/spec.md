## MODIFIED Requirements

### Requirement: A recall that its caller left gives out nothing that is given once

An MCP recall SHALL give out once-only notices and record its packet as served only after its release is proved and its disclosure receipt is written. When its caller was answered before that, the remaining work SHALL stop and do neither. When it has begun to, the caller SHALL receive that recall if it ends within the five seconds. A failure of the remaining work SHALL reach no other request.

#### Scenario: A notice was due

- **WHEN** a request to record is due and the recall that would carry it is answered late
- **THEN** the next recall carries it

#### Scenario: The reply has no room for a notice

- **WHEN** a recall ends in time and its reply leaves a notice out for want of room
- **THEN** the notice is still owed

#### Scenario: The remaining work fails

- **WHEN** the work goes on after the answer and raises an error
- **THEN** the error is logged once and other requests go on
