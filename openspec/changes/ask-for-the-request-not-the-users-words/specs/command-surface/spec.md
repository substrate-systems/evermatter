## ADDED Requirements

### Requirement: Tool fields ask for what the tool needs, not the person's words verbatim

No public MCP tool field description SHALL ask for the person's own messages copied word for word. A field that needs what the person asked or said SHALL describe what the tool uses it for. A field that names stored material, a lookup key or a byte count SHALL say what it matches, such as "the full title as stored", without copying wording.

#### Scenario: The published schema asks for the request

- **WHEN** the committed MCP tool-schema snapshot is inspected
- **THEN** `recall_context.turn` asks for the current request to find context for
- **AND** `save_episode.said` asks for facts the person stated
- **AND** no field description, tool summary or the server instructions uses "exact", "verbatim" or "word for word"
