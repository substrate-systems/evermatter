## ADDED Requirements

### Requirement: OpenAI's listed plugin gets a list without the doors

On the address of OpenAI's listed plugin, Evermatter Cloud SHALL list the typed tools and one tool for each operation of the published table, and SHALL NOT list `inspect_memory` or `manage_memory`. It SHALL refuse a call to either. Every other known address SHALL keep the full list.

#### Scenario: The listed plugin lists its tools

- **WHEN** a client signs in at the address of the listed plugin and lists the tools
- **THEN** the list equals the committed list and holds no door

#### Scenario: The listed plugin calls a door

- **WHEN** that client calls `manage_memory`
- **THEN** the call is refused, nothing runs, and the refusal names no other operation

#### Scenario: A connection made by hand

- **WHEN** a person connects ChatGPT by hand to the general address
- **THEN** the list is the full one

### Requirement: Only the plugin's address gets the short list

The server SHALL give the short list to a request with valid proof of the plugin's address, or with the gateway's marker for its host. Every other request SHALL get the full list, so that a signing fault changes no other client. On the plugin's host the gateway SHALL refuse a request that it cannot sign, a call to a door, and a server that does not report the short list.

#### Scenario: Signing fails for a general address

- **WHEN** a request for a general address reaches the server without a valid proof
- **THEN** it is served with the full list, as before

#### Scenario: Signing fails on the plugin's host

- **WHEN** the gateway cannot sign a request on the plugin's host
- **THEN** the gateway refuses it

#### Scenario: The server cannot verify a signed request

- **WHEN** a request on the plugin's host is signed and the server cannot verify the proof
- **THEN** the marker gives it the short list, and no door is listed

#### Scenario: Another client sends the marker

- **WHEN** a client of a general address sends the marker itself
- **THEN** the gateway removes it, and the client keeps the full list

#### Scenario: A server is rolled back

- **WHEN** a server runs a release that does not know the short list
- **THEN** the gateway refuses the plugin's requests to it and shows no door

### Requirement: A token opens only the host that it was made for

A token for the plugin's address SHALL open no general address, and a token for a general address SHALL NOT open the plugin's host.

#### Scenario: A plugin token is sent to the general address

- **WHEN** a caller sends a token of the plugin's address to a general address
- **THEN** the call is refused

### Requirement: The short list publishes every field that it accepts

Each tool of the short list SHALL publish an input schema that names every key it accepts, also inside `options`. A key that the schema does not name SHALL be refused. The row fields of a record or a plan item, and the front matter of a page, belong to the person. Their texts SHALL say so, and the server SHALL check them as it does for every client.

#### Scenario: An unnamed key in a bag

- **WHEN** a client of the listed plugin sends a key that the schema does not name
- **THEN** the call is refused, and the refusal names the key

#### Scenario: A person's own column

- **WHEN** a client of the listed plugin changes a column that the person's collection declares
- **THEN** the change is saved

### Requirement: A kept save is finished as it was made

`finish_kept_save` SHALL take the reference of a kept save and nothing that changes its call.

#### Scenario: A change is sent with the reference

- **WHEN** a client sends other fields with the reference
- **THEN** the call is refused, and the refusal says to make the save again with its own tool

### Requirement: Help and texts stay within the caller's list

`read_instructions` SHALL explain only tools of the caller's list. Replies, refusals, field descriptions, prompts and resources SHALL name only tools that the caller can call. For an operation that the list does not hold, it SHALL say in words where the person can do it.

#### Scenario: Help is asked for an unlisted operation

- **WHEN** a client of the listed plugin asks `read_instructions` for a door operation
- **THEN** the answer holds no schema, and says that another client or Home does it

#### Scenario: A finished call has a next step that the list does not hold

- **WHEN** a save succeeds and its usual next step is a door operation
- **THEN** the save is reported as done, and the next step is said in words

### Requirement: The short list follows OpenAI's rules on restricted data

The tool texts of the short list SHALL tell an agent to keep no payment card, password, key, login code or government identity number, and no picture that shows one, also when the person asks. They SHALL tell it to keep a health record only when the person asks. No text of the list SHALL say the opposite.

#### Scenario: An identity card or a payment card is handed over

- **WHEN** a person asks the listed plugin to keep a photo of an identity card or a payment card
- **THEN** the agent does not keep it, says that OpenAI does not allow it, and says where it can be kept

#### Scenario: A health record is shown in passing

- **WHEN** a person shows a laboratory result with a question about it and does not ask to keep it
- **THEN** the agent answers and does not keep the file
