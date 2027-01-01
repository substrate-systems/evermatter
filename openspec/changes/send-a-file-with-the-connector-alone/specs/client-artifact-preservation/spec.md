## ADDED Requirements

### Requirement: A client without the skill learns the upload request

`read_instructions` with topic `uploads.request` SHALL describe the request that a Source or Evidence ticket for one file in one request takes: its method, its authorization header, its form fields and the meaning of its answers. The send step of a reply that issues such a ticket SHALL name the topic for a client without the skill. A reply for an import, or for a file that goes in parts, SHALL NOT name it.

#### Scenario: A picture from a client without the skill

- **WHEN** a client without the skill asks `save_source` to upload a picture and sends it as the topic describes
- **THEN** the server saves the picture, and the answer's `outcome` says so

#### Scenario: A held file from a client without the skill

- **WHEN** a client without the skill sends the file of an `upload_files` ticket as the topic describes
- **THEN** the answer holds the `file` handle that the save takes

#### Scenario: A ticket that was already used

- **WHEN** a send saved its file, its answer was lost, and the client sends the ticket again
- **THEN** the answer's `outcome` says that the file may have been saved, and the topic sends the client to that sentence and to the status read

### Requirement: The two steps of an upload address different apps

Where a send step names a way to send for an app without the skill, the step right after it SHALL address only an app that can send the file neither with the skill nor with a request of its own.

#### Scenario: An app with a shell and no skill

- **WHEN** such an app reads the reply of an upload for one file in one request
- **THEN** the send step leads it to the description of the request
- **AND** the step after it does not say that this app cannot send the file

### Requirement: Several files have the same way without the skill

The send step of a batch SHALL tell an app that has no skill and a way to the web to open the upload of each file with a call of its own, whose reply names the topic. A batch with a file that goes in parts SHALL NOT say so.

#### Scenario: Two pictures from an app with a shell and no skill

- **WHEN** such an app opens an upload for two files in one call
- **THEN** the send step sends it to one call for each file
- **AND** no step says that this app cannot send the files

### Requirement: The description sends the person's words to the outcome

The description SHALL name `outcome` as the sentence for the person, for a saved and for a refused file. It SHALL say that no answer, a server error without `outcome` and an answer that is not JSON leave the result unknown until the status read, as does the refusal of a used ticket. For an upload that saves on arrival and has no status, it SHALL call the result unknown and never not saved. It SHALL say that the code `TOO_LARGE` also answers a form without its boundary.

#### Scenario: An Evidence upload with a place on Exomem Cloud

- **WHEN** the send of a ticket with `saves_to` and no status gets no answer
- **THEN** the topic tells the client to look for the file in the memory, and to say that the outcome is not known when it is not there

#### Scenario: No connection to the address

- **WHEN** the client's request opens no connection
- **THEN** the topic says that nothing was sent, and leads the client to the reply's next step for an app that cannot send

#### Scenario: A form without its boundary

- **WHEN** a client writes the form's header by hand and leaves out the boundary of a small file
- **THEN** the server refuses with `TOO_LARGE`, the ticket still works, and the topic tells the client to check the file's size

### Requirement: The upload request is described as an interface

The description of the upload request SHALL be the same for every caller but for the name of the status read, which SHALL be a tool that the caller's app has. It SHALL name no program or command, and SHALL hold no value of a ticket. It SHALL say that the skill's upload block is the way where the skill is installed.

#### Scenario: An assistant that has the skill reads the topic

- **WHEN** an assistant with the skill reads the topic
- **THEN** the text's first statement sends it to the skill's upload block

#### Scenario: An app whose tool list has no general read

- **WHEN** ChatGPT or Codex reads the topic on Evermatter Cloud
- **THEN** the text names `check_progress` for an upload whose answer was lost

#### Scenario: The client or the person refused the send

- **WHEN** the client or the person refused to send a file, and the assistant reads the topic
- **THEN** the text says that the file and its text go out in no other way, and that the assistant says at most how the person can add it

#### Scenario: A file too large for one request

- **WHEN** a client reads the topic for a file above the limit of one request
- **THEN** the text says that the file needs the skill's block, that some servers take no such file, and that the client takes the reply's next step instead
