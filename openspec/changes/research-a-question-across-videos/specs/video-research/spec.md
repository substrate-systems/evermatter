## ADDED Requirements

### Requirement: An Agent Can Find Videos For A Question

The service SHALL offer a read-only operation that takes a query, an optional platform and an optional limit, and returns candidate videos with title, channel, length, date, views and link. It SHALL save nothing. A platform whose provider row has no `search` part SHALL be refused with a reason that names the platforms this deployment can search.

#### Scenario: A search on a personal server

- **WHEN** an agent searches YouTube for a question on a personal server
- **THEN** the reply lists candidate videos with their details and links
- **AND** no page is written

#### Scenario: A platform without search

- **WHEN** an agent searches a platform whose provider row has no `search` part
- **THEN** the call is refused with a reason that names the platforms this deployment can search

### Requirement: A Personal Server Searches Inside The Contained Resolver

On a personal server, the search SHALL run in the resolver child with a checked query and limit, and SHALL use no login, cookie or token. A failure of the site's search SHALL be answered with its reason and the advice to paste a link.

#### Scenario: The site's search fails

- **WHEN** the resolver's search fails because the site changed
- **THEN** the reply names the failure and says that a pasted link still works

### Requirement: Each Cloud Step States Its Cost

On Cloud, the reply of a search and of a save with parts SHALL state the credits the step spent, the credits left in the month, and the estimated credits to save captions and default comments for the listed videos. The prices SHALL come from the supplier row in the provider pack. A search SHALL be reserved against the allowance before the supplier is called.

#### Scenario: A search on Cloud

- **WHEN** an agent searches YouTube on Cloud
- **THEN** the reply states one search's credits, the credits left, and the estimate for saving the listed videos' captions and comments

#### Scenario: A search over the cap

- **WHEN** the account's allowance cannot cover a search
- **THEN** no supplier call is made, and the reply says that the month's allowance is spent and when it resets
