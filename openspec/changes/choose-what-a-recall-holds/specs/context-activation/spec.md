## ADDED Requirements

### Requirement: Each part of a recall states why it is there
Each engine SHALL put a `because` object on every note lead, rule in force, position, profile, record row and
followed link that it sends. The object SHALL hold `reason`, one value of the closed set below, and `of` where the
table asks for it. The engine SHALL give the strongest reason that is true, in the order of the table, and SHALL NOT
give a reason that it did not establish.

| `reason` | True when | `of` |
| --- | --- | --- |
| `named` | The message holds the item's own title, alias, label or row label as whole words | The words of the message that name it |
| `close` | The item's text lies close to the message in meaning: at or above the floor stored with the encoder | Nothing |
| `belongs` | A link, a parent subject or a collection joins it to an item that is already in the reply with `named` or `close` | The reference of that item |
| `standing` | The owner declared it for every conversation, or for the act that the message asks for | The act, where it has one |
| `due` | Its date is today or past, or its plan asks that it is raised | The date |
| `words` | It shares words with the message, and no stronger reason is true | The shared words |
| `general` | It is part of a list of what exists | Nothing |

What each part SHALL send:
- **A note lead:** `named`, `close`, `belongs` or `words`. `match: named` stays as it is and SHALL NOT be read as the
  reason `named`, because it does not say that the message names the page.
- **A rule in force:** `named` where the message names the rule's page, `belongs` with the page that the rule stands
  on, `close` for the rule's own line, `standing` where it is declared for every conversation or for the act, else
  `words`. `shares_turn_terms` alone SHALL give `words`.
- **A position:** `named`, `close` for the position's own line, `belongs` with its page, else `words`.

Until an engine sends `because`, a reader SHALL treat the part as it does today and SHALL NOT guess a reason.

#### Scenario: A page that only shares a common word
- **WHEN** the message "how long does the blue glaze need to dry?" reaches a page on dry stone walls by the word "dry"
- **THEN** its lead says `words` with "dry", and not `named`

#### Scenario: A rule on a page that the message reached
- **WHEN** the message names the subject Pottery and a rule in force stands on a page that belongs to Pottery
- **THEN** the rule says `belongs` with the reference of Pottery

#### Scenario: Both engines give the same reason
- **WHEN** either engine answers the same message over the same vault
- **THEN** every part carries the same `because`
