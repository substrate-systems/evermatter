## ADDED Requirements

### Requirement: OpenAI's apps get a list without the doors on Cloud

For a login at the current address whose signed OAuth client id is a document on `chatgpt.com`, Evermatter Cloud SHALL list the typed tools and a published table of tools. It SHALL NOT list `inspect_memory` or `manage_memory`, and SHALL refuse a call to either. Every other client, the retired address and every personal server SHALL keep the full list of their server. The requirements that give every operation a tool or a door bind the full list, not this one.

#### Scenario: ChatGPT lists its tools

- **WHEN** ChatGPT or Codex signs in to Cloud with OpenAI's client id and lists the tools
- **THEN** the list equals the committed list and holds no door

#### Scenario: A person asks for something that a door does today

- **WHEN** a person asks ChatGPT or Codex on Cloud to rename a page, file an import, query a data file, change a collection, or ask why the connected apps cannot see a page
- **THEN** the list holds a tool for that request, whose name and description say what it does

#### Scenario: A new operation is added to a door

- **WHEN** an operation joins a door and is neither a tool of the short list nor named as left out
- **THEN** the check of the surface fails

#### Scenario: ChatGPT calls a door

- **WHEN** that client calls `manage_memory` from a list that it read before
- **THEN** the call is refused and nothing runs. The refusal says to refresh the connection, and names the listed tool when the operation has one

#### Scenario: Another app on the same address

- **WHEN** an app with another client id lists the tools on the same address
- **THEN** the list is the full one, byte for byte

#### Scenario: The older public listing

- **WHEN** ChatGPT signs in at the retired address and its request carries a valid proof
- **THEN** the list is the full one of Cloud

#### Scenario: A personal server

- **WHEN** ChatGPT is connected to a personal server
- **THEN** the list is the full one

### Requirement: The list does not hang on one sign

When a Cloud request has no client id on `chatgpt.com`, or no valid proof, the server SHALL give the short list if the gateway names the login's client `ChatGPT`, `Codex` or `chatgpt.com`, unless a valid proof names the retired address. Otherwise it SHALL give the full list, so that a signing fault changes no other client. The server SHALL read that name only from the gateway, and never from the caller.

#### Scenario: ChatGPT or Codex registered in the older way

- **WHEN** a login of ChatGPT or Codex has a registered client id without a host
- **THEN** the gateway's name gives it the short list

#### Scenario: The proof of a request cannot be verified

- **WHEN** a request of ChatGPT or Codex reaches the server without a valid proof
- **THEN** the gateway's name gives it the short list, and no door is listed

#### Scenario: Signing fails for another app

- **WHEN** a request of another app reaches the server without a valid proof
- **THEN** it is served with the full list, as before

### Requirement: The choice of the list is public

The listing of the plugin, the notes to the reviewer and the public documentation SHALL say that OpenAI's apps get a list of their own, what the other list has in addition, and how the server tells the apps apart.

#### Scenario: A reviewer reads the notes

- **WHEN** a reviewer opens the notes of the submission
- **THEN** they say that other apps also get two general tools, that no login from ChatGPT or Codex at the address of this plugin can call them, and how the server knows. They say that the older public listing keeps both tools at its own address until it is withdrawn

### Requirement: The short list publishes every field that it accepts

Each tool of the short list SHALL publish an input schema that names every key it accepts, also inside `options`, except in the fields that the next requirement lists. A key that the schema does not name SHALL be refused. The row fields of a record or a plan item, and the front matter of a page, belong to the person. Their texts SHALL say so, and the server SHALL check them as it does for every client.

#### Scenario: An unnamed key in a bag

- **WHEN** a client with the short list sends a key that the schema does not name
- **THEN** the call is refused, and the refusal names the key

#### Scenario: A person's own column

- **WHEN** a client with the short list changes a column that the person's collection declares
- **THEN** the change is saved

### Requirement: A field with free keys is explained

Only these fields of the short list SHALL leave their keys open in the schema: a row or a change of a row, the front matter of a page, `references`, `filters` of `search_memory`, `query`, `facts` of `create_entity`, `names` of `name_speakers`, and `notices` and `sensitivity_lineage` of `memory_settings`. The text of the field, the help of its tool or the refusal of a wrong key SHALL say which keys count.

#### Scenario: An app builds a query

- **WHEN** a client with the short list asks for the help of the tool that takes the query
- **THEN** the answer explains the keys of the query and names no operation that the list does not hold

### Requirement: An added tool has one subject and one risk

A tool that the short list has and the full list has not SHALL cover one subject. When it covers more than one operation, a field with published values, or the published fields that are sent, SHALL decide which one runs. No field SHALL take the name of an operation as the server spells it. It SHALL NOT mix a read with a write, except the trial run of that same write, and SHALL carry the destructive mark when one of its choices can replace or remove something.

#### Scenario: A choice that is not published

- **WHEN** a client sends a value that the field does not publish
- **THEN** the call is refused, nothing runs, and the refusal names the published values

### Requirement: The whole list reaches the model

The short list SHALL stay within the size that Codex gives a plugin's tools, counted as Codex counts it, the server's instructions included, and no description SHALL be longer than Codex shows. A check SHALL fail when it grows past that size.

#### Scenario: A tool text grows

- **WHEN** a change makes the list larger than the limit
- **THEN** the check fails and names the size and the limit

### Requirement: A kept save is finished as it was made

`finish_kept_save` SHALL take the reference of a kept save and nothing that changes its call.

#### Scenario: The kept save is not on the list

- **WHEN** a client with the short list sends the reference of a kept save whose operation it cannot call
- **THEN** the save stays kept, nothing runs, and the refusal says that the person can make the save again from another app

#### Scenario: A change is sent with the reference

- **WHEN** a client sends other fields with the reference
- **THEN** the call is refused, and the refusal says to make the save again with its own tool

### Requirement: Help and texts stay within the caller's list

`read_instructions` SHALL explain only tools of the caller's list. Replies, refusals, field descriptions, prompts and resources SHALL name only tools that the caller can call. For an operation that the list does not hold, it SHALL say in words where the person can do it, or that the list does not offer it yet.

#### Scenario: Help is asked for an unlisted operation

- **WHEN** a client with the short list asks `read_instructions` for a door operation
- **THEN** the answer holds no schema, and says that another client or Home does it, or that the list does not offer it yet

#### Scenario: A finished call has a next step that the list does not hold

- **WHEN** a save succeeds and its usual next step is a door operation
- **THEN** the save is reported as done, and the next step is said in words

### Requirement: The short list follows OpenAI's rules on restricted data

The tool texts of the short list SHALL tell an agent to keep no payment card, password, key, login code or government identity number, and no picture that shows one, also when the person asks. They SHALL tell it to keep a health record only when the person asks. No text of the list SHALL say the opposite.

#### Scenario: An identity card or a payment card is handed over

- **WHEN** a person asks ChatGPT to keep a photo of an identity card or a payment card
- **THEN** the agent does not keep it, says that OpenAI does not allow it, and says where it can be kept

#### Scenario: A health record is shown in passing

- **WHEN** a person shows a laboratory result with a question about it and does not ask to keep it
- **THEN** the agent answers and does not keep the file

### Requirement: No Cloud list holds the operations for faces

Evermatter Cloud SHALL list no operation that shows, names, switches or deletes faces, for any client, and SHALL refuse a call to one. This is an exception to the requirement that each operation has a home on a door. The short list SHALL have no field for a search by person. A search by person that cannot run SHALL be refused with its true cause and SHALL NOT be answered without the person. No reply of a Cloud server SHALL name a face operation. A personal server SHALL keep them.

#### Scenario: A server that does not recognise people

- **WHEN** an app searches for a person in pictures on a Cloud server that the operator has not enabled for faces
- **THEN** the search is refused, and the reply says that people in pictures are not recognised here

#### Scenario: A server that the operator enabled

- **WHEN** faces are off for the account, a name is unknown or the face data cannot be read
- **THEN** the search is refused, and the reply says which of these it is and names no operation for faces

#### Scenario: An app calls a face operation

- **WHEN** an app on Cloud calls one
- **THEN** the call is refused and nothing runs

#### Scenario: A personal server

- **WHEN** an app lists the operations of a personal server
- **THEN** the four operations for faces are there as before

### Requirement: A tool that discards or replaces says so

`cancel_uploads` and `memory_settings` SHALL be marked destructive in every list.

#### Scenario: A client reads the marks

- **WHEN** a client lists the tools
- **THEN** both tools carry the destructive mark
