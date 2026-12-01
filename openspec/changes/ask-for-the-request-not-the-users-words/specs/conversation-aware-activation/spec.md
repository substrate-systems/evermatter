## MODIFIED Requirements

### Requirement: Remote agents are told how to pass the conversation

The `activate_context` tool description SHALL state, and the shipped skill scaffold SHALL echo: when to also pass `conversation` (`focus`, one line naming the subjects in play, attachment names included; `refs`, pages already read); the field bounds, all optional; that `turn` carries the current request, never the conversation; and that `focus` anchors are the agent's cues and activation reads no attachment.

The server instructions SHALL ask for the request as `turn`, point at the tool description, and stay within 900 characters, a bound that SHALL NOT be raised. No surface SHALL ask for the user's message verbatim as `turn`, a summary of the conversation in `turn`, or whole earlier turns.

#### Scenario: Instructions point at the tool and stay short

- **WHEN** a client reads the server instructions at `initialize`
- **THEN** they ask for the request as `turn` and point at `conversation`
- **AND** they do not ask for the user's message verbatim
- **AND** they are at most 900 characters

### Requirement: Attachment-derived cues travel in focus and never as authority

A client whose own vision or file layer read names or objects from the user's attachments (images, screenshots, documents) MAY put those cues into `focus`, within its bound. The server SHALL NOT distinguish them from any other `focus` text, so in `focus` they SHALL:

- resolve with the worded kinds of the `focus` segment only;
- be labelled `origin = "focus"`;
- never count as the request, as an `anchor` choice, or as evidence of anything beyond contact;
- be request-scoped under the same retention rules as all conversation content.

Activation SHALL NOT receive, fetch or decode an attachment. It SHALL NOT run OCR, CLIP, captioning or any other media model, and it SHALL add no media stage. The tool description and the skill scaffold SHALL tell the agent it may do this.

#### Scenario: Screenshots with near-empty text reach their subject through focus

- **WHEN** the user sends two screenshots with the text "thoughts on this?", and the client's vision layer read the invented names "Ottilie Marsh" and "Tidewater grant" from them and put both into `focus`
- **THEN** both anchors resolve through `focus` with `origin = "focus"`
- **AND** the same turn without `focus` abstains `unresolved`, exactly as it does today
- **AND** no media model or attachment read runs inside activation

#### Scenario: A misread cue reaches nothing

- **WHEN** `focus` carries attachment-derived words that name no anchor by any worded kind
- **THEN** the packet is the packet for the same turn without `focus`, apart from `generation.conversation`

## ADDED Requirements

### Requirement: The turn is the request as the agent states it

`turn` SHALL hold the current request as the agent states it; in the hook path, the person's prompt. Where this capability speaks of the user's words, it SHALL mean that request, and `origin = "turn"` SHALL mean the request reached the anchor. Any cue in `turn`, attachment names included, SHALL take the turn's authority; the carry SHALL apply only when `turn` leaves a referent unresolved.

#### Scenario: A follow-up that the agent resolves

- **WHEN** the person asks "is she the right person for that?" and the agent sends a `turn` that names the person and the task
- **THEN** activation resolves the named anchors from the turn segment, labelled `origin = "turn"`
- **AND** no conversation carry runs for that turn
