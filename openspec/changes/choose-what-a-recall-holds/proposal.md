# Proposal

## Why

A recall answers one message. Today it also carries every list that the vault has: all skills, all collections, the
whole agenda, old notices about saves. Where the reply is then too long, a fixed order of blocks decides what goes, so
a list can outlive the one line that the message needed.

## What Changes

- **Choosing comes first.** One function looks at the released packet and the message, and decides for each part
  whether it comes whole, becomes one line, or stays out. It runs after the access decision and before delivery is
  recorded, for the compact and the full form and for both engines.
- **General lists leave.** What remains is the skills that fit, the map lines that hold a found row, the reminders in
  the first reply, and one line that names the rest with the call that opens it. The first reply of a conversation still
  names every skill.
- **Save notices come once** beside an answer. A notice on a save found wrong always comes.
- **The ceiling folds the weakest reason.** No fixed order of blocks is left.
- **Each part states its reason.** The notes, rules and positions carry no true reason yet. This change fixes the
  names of the reasons, so that both engines can send them next.
- **Proposals on upkeep leave the recall.** The explicit request for upkeep still lists them.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `context-activation`
- `connector-request-budget`
- `profile-curation`

## Impact

- `src/evermatter/recall_choice.py` (new), `src/evermatter/recall_fit.py`, `src/evermatter/command_surface.py`,
  `src/evermatter/server_rest.py` and `src/evermatter/write_intake_recall.py`.
- The next step, in both engines: send `because` as "Each part of a recall states why it is there" says.
