# Design

## Context

Both engines compile a packet, and the connector's last step fits it to the size asked.

## Decisions

- **The size grows in the last step, not in the engines.** One change then serves both engines. The packet is compiled for 6,000 characters, or up to 8,000 when the caller asks for them. A larger number for the engines would fill the reply with leads that share one word with the turn.
- **The bounds of rows and rules rise only where the reply is fitted afterwards.** The prompt hook, the command line and the API give their packet to the reader uncut, so their bounds stay.
- **A reply that holds no answer grows.** Doubling reaches the ceiling in a few steps. A status longer than the ceiling still answers.

## Risks

- Longer replies cost more tokens. A caller can name a smaller `max_chars`. At a small size the reply can then show fewer leads than before this change and `page-recall-lists`, because rows and skills stay longer; `more` reads the rest.
