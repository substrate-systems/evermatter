## MODIFIED Requirements

### Requirement: The client episode ask needs a landing since the last ask or record

Below `maximal`, a client hook SHALL ask for an episode record only when work
has landed (same detector as the capture nudge) since the last ask or the newer
last successful `episode_memory` record, besides its turn-count and cooldown
cadence. A landing seen early SHALL be remembered until the cadence is due. A
session that never lands work SHALL NOT be asked, and an unanswered ask SHALL
NOT repeat before a new landing. The Stop-hook self-disarm, the service re-base,
candidate-coverage asks, `off` and cadence overrides SHALL be unaffected.

#### Scenario: A session that never lands work is not asked

- **WHEN** a session at `balanced` completes many substantive turns whose commands never commit, push, merge, tag or create a pull request or release
- **THEN** the episode ask does not fire

#### Scenario: A landing makes a due ask fire

- **WHEN** the turn count and cooldown are satisfied and a turn then runs `git push` successfully, in a Claude or a Codex transcript
- **THEN** the episode ask fires on that Stop

#### Scenario: An unanswered ask waits for a new landing

- **WHEN** an episode ask fired at `balanced` and the agent made no record, and later turns satisfy the cooldown without a landing
- **THEN** the ask does not repeat until a turn lands work

#### Scenario: A record resets the pending landing

- **WHEN** a successful `episode_memory` record is made after a landing
- **THEN** the ask needs both a fresh landing and a fresh turn count

## ADDED Requirements

### Requirement: The episode ask at maximal needs no landing

At `maximal`, typed person turns not continued by a Stop hook, whose reply meets
the substantive length where the client exposes it, SHALL make the episode ask
due without a landing. A record seen in the transcript or in the
session state SHALL reset the count. A turn SHALL count only when its prompt is
text that a person typed, as far as the client shows it. Each ask answered without a record SHALL
double the turns needed before the next ask, up to 24 turns.

#### Scenario: A conversation at maximal is asked without a landing

- **WHEN** a session at `maximal` completes three typed person turns with substantive replies, none continued by a Stop hook and none landing work, and the cooldown is satisfied
- **THEN** the episode ask fires on that Stop

#### Scenario: Unanswered asks at maximal back off

- **WHEN** an episode ask at `maximal` was answered without a record twice in a row
- **THEN** the next ask needs twelve more typed person turns, and a successful record brings it back to three

#### Scenario: Harness messages do not count

- **WHEN** a session at `maximal` receives only machine envelopes and harness notifications as prompts
- **THEN** the episode ask does not become due

#### Scenario: A prompt that the client starts itself

- **WHEN** Grok Build at `maximal` starts prompts for a schedule, a finished task or a subagent, or Antigravity ends turns whose last user input is a machine envelope
- **THEN** the episode ask does not become due
