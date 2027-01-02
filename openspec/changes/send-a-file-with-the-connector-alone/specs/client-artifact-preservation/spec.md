## ADDED Requirements

### Requirement: A client without the skill learns the upload request

`read_instructions` with topic `uploads.request` SHALL describe the request that a Source or Evidence ticket for one file in one request takes: its method, its authorization header, its form fields and the meaning of its answers. The send step of a reply that issues such a ticket SHALL name the topic for a client without the skill.

#### Scenario: A picture from a client without the skill

- **WHEN** a client without the skill asks `save_source` to upload a picture and sends it as the topic describes
- **THEN** the server saves the picture, and the answer's `outcome` says so

#### Scenario: A held file from a client without the skill

- **WHEN** a client without the skill sends the file of an `upload_files` ticket as the topic describes
- **THEN** the answer holds the `file` handle that the save takes

#### Scenario: A ticket that was already used

- **WHEN** a send saved its file, its answer was lost, and the client sends the ticket of an upload that has a status again
- **THEN** the answer's `outcome` says that the file may have been saved, and the topic sends the client to the status read

#### Scenario: A used ticket without a status

- **WHEN** the same happens with an Evidence ticket with a place on Exomem Cloud, whose refusal begins with "Not sent"
- **THEN** the topic tells the client to look for the file before it passes that sentence on

### Requirement: An upload that one request cannot take does not name the topic

A reply for an import, or for a file whose declared size needs parts, SHALL NOT name the topic. Where a call declares no size, the topic itself SHALL say what holds for a file above the limit of one request.

#### Scenario: A file that goes in parts

- **WHEN** a client declares a size above the limit of one request in `upload_files`
- **THEN** no step of the reply names the topic

### Requirement: The two steps of an upload address different apps

Where a send step names a way to send for an app without the skill, the step right after it SHALL address only an app that can send the file neither with the skill nor with a request of its own.

#### Scenario: An app with a shell and no skill

- **WHEN** such an app can send a file in a web request of its own, and reads the reply of an upload whose files go in one request each
- **THEN** the send step leads it to the description of the request
- **AND** the step after it does not say that this app cannot send the file

### Requirement: Several files have the same way without the skill

The send step of a reply for several files SHALL name the topic for a client without the skill, and the topic SHALL say that each file goes to the address and with the ticket of its own. Where one of the files goes in parts, that step SHALL NOT name it. The own steps of a ticket whose file fits one request then name it for that file alone.

#### Scenario: Two files from an app with a shell and no skill

- **WHEN** such an app opens an upload for two files in one call and sends each as the topic describes
- **THEN** the server takes both files
- **AND** no step says that this app cannot send the files

### Requirement: The description sends the person's words to the outcome

The description SHALL name `outcome` as the sentence for the person, for a saved and for a refused file, once the result is known. It SHALL say that no answer, a server error without `outcome` and an answer that is not JSON leave the result unknown until the status read, as does the refusal of a used ticket. For an upload that saves on arrival and has no status, it SHALL call the result unknown and never not saved. It SHALL say that the code `TOO_LARGE` also answers a form without its boundary.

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

The description of the upload request SHALL be the same for every caller but for the name of the status read, which SHALL be a tool that the caller's app has. It SHALL name no program or command, and SHALL hold no value of a ticket. It SHALL say first that a client with the skill does what the skill says of a file on a disk. It SHALL NOT tell a client whose skill has no upload block to send the file.

#### Scenario: An assistant that has the skill reads the topic

- **WHEN** an assistant with the skill reads the topic
- **THEN** the text's first statement sends it back to the skill, and to its upload block where it has one

#### Scenario: An app whose tool list has no general read

- **WHEN** ChatGPT or Codex reads the topic on Evermatter Cloud
- **THEN** the text names `check_progress` for an upload whose answer was lost

#### Scenario: The client or the person refused the send

- **WHEN** the client or the person refused to send a file, and the assistant reads the topic
- **THEN** the text says that the file and its text go out in no other way, and that the assistant says at most how the person can add it

#### Scenario: A file too large for one request

- **WHEN** a client reads the topic for a file above the limit of one request
- **THEN** the text says that the file needs the skill's block, that some servers take no such file, and that the client takes the reply's next step instead
