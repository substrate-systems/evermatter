## Why

Some clients, such as claude.ai, show the agent only the shipped skill's description. The agent decides from that text alone whether to consult memory. The description asks for recall before the agent recommends, asks for a fact or writes about the user's own life or work, but not before it writes text as the user.

When the user asks for a message in their name, even a one-line text, their voice and the people involved live in memory. Without recall the agent writes in a generic voice.

Replays in the repo's claude.ai stand-in showed the outcome: with the new sentence, the agent consults memory before drafting a message in the user's name, and still makes no memory call on a general question or on drafting that is not in the user's voice. On a very short request the agent can still answer without opening the user's voice skill after it recalls; this change does not address that step.

## What Changes

- The shipped skill's description asks the agent to recall before it drafts anything the user will send as themselves, even one line, because their voice and the people involved live in memory.
- The description keeps "formerly Exomem". It drops one example phrase and shortens other sentences to stay within 1024 characters. Every recall rule it carried stays in it: the engagement level, the general-question exemption and the matter under way.
- The agent decides what counts as text in the user's name. No word list or detector decides it.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `agent-prominence-control`: the shipped skill's description asks for recall before drafting text the user will send as themselves.

## Impact

- Code: the skill scaffold's description, and the generated copies of the skill in the Claude Code plugin and the cloud plugin renders, with their skill-contract stamps.
- Behaviour: in a client that shows only skill descriptions, the agent makes a memory call on a drafting turn in the user's name. It makes none on a general question or on text that is not the user's. The sentence also ships to every other client, where its effect was not measured.
- Proof used one model family on one client stand-in. The effect on other models is unproven.
- Undo: revert the change. No stored data changes.
