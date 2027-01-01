## ADDED Requirements

### Requirement: An upload, download or import reply returns values and no command

An upload reply, a download reply and an import reply SHALL return values and SHALL NOT return a command, script text or a link to either. No reply SHALL carry a field named `shell`, `cli`, `argv`, `run` or `recipe`, at any depth. A reply SHALL keep its leading `outcome` sentence and its marked diagnostics part.

#### Scenario: Every reply of the three kinds

- **WHEN** a test reads the replies of `save_source` and `save_evidence` with `upload`, `upload_files` in its single and batch forms, `transfer_artifact` with operation `upload`, the Cloud download, the image-view refusal and the gateway's import and status views
- **THEN** each reply holds values only

#### Scenario: A reply carries no command field

- **WHEN** a test issues each reply the requirement names, on a personal server, on a Cloud cell and through the gateway
- **THEN** no reply carries a key named `shell`, `cli`, `argv`, `run` or `recipe` at any depth
- **AND** each upload reply carries `send`

#### Scenario: A download carries no command

- **WHEN** an agent asks a Cloud cell for an original that needs the signed-in download
- **THEN** the reply carries the artifact and its `link` where one exists, and carries no `next_step` command

#### Scenario: Images are not shown here

- **WHEN** an agent asks a Cloud cell to show an image and the cell cannot
- **THEN** the refusal says that images are not shown here and carries the file's `path` as data, and it names no command

### Requirement: Server text names no command to run

No text that a server returns on the upload, download and import paths SHALL tell the agent to run a command. That covers every text value at any depth: `reason` and `outcome` values, error messages, tool descriptions and the goals of `read_instructions`. A server text MAY name an MCP tool and its arguments. Other served commands, such as the collection-store refusals and the owner-only operation entries, stay out of scope.

#### Scenario: A walk over text values

- **WHEN** a test walks every text value of the replies, errors, tool descriptions and goals that the upload, download and import paths return, on a personal server, on a Cloud cell and through the gateway
- **THEN** no value names `evermatter attach`, `evermatter import`, `evermatter cloud`, `uvx`, `sh -c`, `curl`, `next_step`, the phrase "run its" or a shell line

#### Scenario: A command outside these paths

- **WHEN** a collection-store refusal names an owner command for an unfinished migration
- **THEN** this requirement does not apply to it

#### Scenario: A lane the server cannot serve

- **WHEN** a Cloud principal asks for the `import` lane
- **THEN** `UPLOAD_LANE_UNAVAILABLE` says that a folder reaches Cloud through the skill's import steps and names no command

#### Scenario: A send page ticket above the request limit without a digest

- **WHEN** an agent asks for an Evidence ticket with a destination and no `expected_sha256`, for a file above the request limit
- **THEN** `upload_files` refuses with `INVALID_UPLOAD_HANDOFF`
- **AND** the reason says that parts need the file's SHA-256 and names no command

### Requirement: An upload reply's send object holds a url and a ticket

An upload reply SHALL carry `send` with `url` and `ticket` and nothing else. It SHALL add `page` beside `send` where the lane has a send page. `url` SHALL be the ticket's own upload address. A batch reply SHALL carry one `send` object for each item, in the order of the request. The agent's text or the person names each file that is sent.

#### Scenario: A Cloud reply has no page

- **WHEN** a Cloud cell issues an upload reply
- **THEN** the reply carries `send` and no `page`, because Cloud has no send page

#### Scenario: A save with upload

- **WHEN** an agent calls `save_source` with `upload`
- **THEN** the reply leads with "The file is not kept yet." and carries `send` with two values
- **AND** `send` holds no `path` and no `part_bytes`

#### Scenario: A batch

- **WHEN** an agent calls `upload_files` with `uploads` of three items
- **THEN** the reply lists three `send` objects in the order given, and no batch field holds a command

#### Scenario: A lane with a send page

- **WHEN** an agent asks for an Evidence ticket on a personal server
- **THEN** the reply carries `page` beside `send`

### Requirement: One packaged block sends every upload

The skill package SHALL hold one fixed block in POSIX `sh` and `curl`. On first use the skill SHALL tell the agent to copy it from a reference `.md` into a private file and run it with arguments; the listed Claude edition ships no block and no other uploader. The block SHALL send a file in one request or in tus 1.0.0 parts. It SHALL have no length cap. "The ticket picks the route" gives the order of the two.

#### Scenario: A small file goes in one request

- **WHEN** the block sends a file within the one-request limit
- **THEN** it makes one request with the ticket, creates no session and prints the server's answer

#### Scenario: A large file is cut and resumed

- **GIVEN** an agent holds a file of many parts and its `send` values
- **WHEN** the block is cut after the offset passes 0, and the same block runs again with the same values
- **THEN** the second run sends only the parts after the server's offset, prints the saved answer and exits 0
- **AND** the receipt's SHA-256 equals the file's

### Requirement: The ticket picks the route

A ticket with the `exomem-upload-resumable:` prefix SHALL always go in parts. A plain ticket with a lane (an `upload_files`, import or `transfer_artifact` ticket, never save-bound) SHALL go in one request, whatever the file's size, because the server sends a file too large for one request through the resumable prefix. A plain ticket with no lane is save-bound and follows "The packaged limit is a first guess".

#### Scenario: A resumable ticket with a small file

- **WHEN** the ticket carries the `exomem-upload-resumable:` prefix and the file is 1 MiB
- **THEN** the block creates a session and sends parts, and makes no one-request send

#### Scenario: A ticket with a lane on a server whose limit is above the packaged limit

- **WHEN** `upload_files` issues a plain ticket with a lane for a file between the packaged limit and the server's higher limit
- **THEN** the block sends one request, makes no `POST` to the sessions route, and the file is held for its lane

### Requirement: The packaged limit is a first guess

The one-request limit is owner configuration (`EVERMATTER_UPLOAD_MAX_BYTES`, `EVERMATTER_UPLOAD_EDGE_MAX_BYTES` and the ticket's `max_bytes`). For a save-bound ticket the packaged limit SHALL be only the block's first guess. A file above it SHALL go in parts first. A file within it SHALL go in one request, and a 413 there SHALL send it in parts while the ticket is usable and parts were not refused.

#### Scenario: A file below the packaged limit on a lowered server limit

- **WHEN** a server's limit is set below the packaged limit, and a save-bound ticket's file lies between the two
- **THEN** the one-request send answers 413 and the block sends the file in parts with the same ticket
- **AND** the file is saved

#### Scenario: A save-bound file above the packaged limit

- **WHEN** a save-bound ticket's file is above the packaged limit
- **THEN** the block creates a session first

### Requirement: The block opens a session only where the claim may

The block SHALL open a session only for a ticket whose claim may open one: a resumable ticket, or a save-bound one. It SHALL open none for a plain ticket with a lane, which the session claim refuses with a 401.

#### Scenario: Every upload path

- **WHEN** the block sends a file between the packaged limit and the server's limit for each ticket of `upload_files` (a single, a batch and an import) and `transfer_artifact` with `upload`
- **THEN** each goes in one request and the block makes no session create
- **AND** a file of a `save_source` or `save_evidence` with `upload` goes in parts and is saved

### Requirement: Only a refusal of every route ends in the distinct code

The block SHALL exit with the distinct code that the skill names only when the server refused every route the ticket has: a resumable ticket whose create answers 413, and a ticket with no lane whose one-request send answers 413 after the create was refused with 404 or 403. It SHALL print the body, and the skill SHALL say "this server cannot take a file this large yet". No file that the server can take in parts SHALL end in that code.

#### Scenario: A login that cannot open parts

- **WHEN** a login that is not the owner's sends a file above the packaged limit, and the create answers 403
- **THEN** the block tries one request with the same ticket, and the server's own limit decides
- **AND** a server with a raised limit saves the file

#### Scenario: A cell with sessions off

- **WHEN** the create answers 404 because the cell has sessions off, and the file is above the gateway's limit
- **THEN** the block tries one request, and the gateway answers 413 before the cell sees the file

#### Scenario: A 413 after refused parts is final

- **WHEN** the one-request send of a ticket with no lane answers 413 after the create was refused with 403 or 404
- **THEN** the block prints the body, exits with the distinct code, and tries nothing else
- **AND** the skill says "this server cannot take a file this large yet"

#### Scenario: A create that answers 413

- **WHEN** the session create of a resumable ticket answers 413
- **THEN** the block prints the body and exits with the distinct code

### Requirement: A 413 to a ticket with a lane exits 1 with the server's body

The block SHALL print the body of a 413 to the one request of a ticket with a lane and exit 1, and SHALL NOT exit with the distinct code. A ticket issued with no size keeps the default limit, and the body names the remedy.

#### Scenario: A ticket issued with no size

- **WHEN** `upload_files` or `transfer_artifact` with `upload` issued a ticket with a lane and no size, and the file is above its limit
- **THEN** the block prints the server's body and exits 1, and says nothing of a server that cannot take the file

#### Scenario: A lane added to a save-bound ticket

- **WHEN** an agent adds a lane to the run command of a save-bound ticket, and the file is above the server's limit
- **THEN** the block prints the server's body and exits 1, and says nothing of a server that cannot take the file

### Requirement: The run command checks the block's digest

The skill's run command SHALL carry the SHA-256 of the packaged block in its normal form: LF line endings and exactly one final newline. It SHALL strip carriage returns and all trailing newlines from the private file, add exactly one, hash it, and run it only on a match. A plugin update changes the digest.

#### Scenario: A stale or miscopied file

- **WHEN** the private file's normal-form SHA-256 differs from the digest that the run command carries, as after a plugin update
- **THEN** the run command runs nothing, and the agent copies the block again once from the plugin's text

#### Scenario: A file that a client wrote with CRLF

- **WHEN** a client's file tool wrote the block with CRLF line endings, no final newline or extra blank lines at the end
- **THEN** the run command normalises the file and the digest matches

### Requirement: A second mismatch stops the agent

After a second digest mismatch the agent SHALL stop and tell the person, in plain words, that it could not set up the uploader. The run command, and not the block, SHALL print "Not kept this time: this sandbox has no sha256sum or shasum." when it finds neither tool, before any digest check. No copy SHALL loop, and no other failure SHALL look like a mismatch.

#### Scenario: Two mismatches

- **WHEN** the digest check fails again after the agent copied the block a second time
- **THEN** the agent sends nothing, and tells the person that it could not set up the uploader

#### Scenario: The sandbox has no hash tool

- **WHEN** the shell has neither `sha256sum` nor `shasum`
- **THEN** the run command prints the sentence, sends nothing and asks for no second copy

### Requirement: Server values reach the shell as one checked word

The skill text SHALL write each full command and put each server value in single quotes. The block SHALL check each value's shape before it uses the value: `url` is `https`, or `http` to a loopback host, and `ticket` matches the ticket's closed format. A value that fails SHALL end the run before any byte moves. No server value SHALL reach a shell except as one single-quoted, shape-checked word.

#### Scenario: A value with shell syntax

- **WHEN** a `url` or a `ticket` holds a quote, a space, a semicolon or a command substitution
- **THEN** the block sends nothing and prints "Not kept this time: the address or the ticket was not copied exactly. Copy both again from the same reply, character for character, and run the command once more."

#### Scenario: A plain http address

- **WHEN** `url` is `http` to a host that is not loopback
- **THEN** the block sends nothing and exits non-zero

### Requirement: The run command takes only the address and the ticket from a reply

The skill SHALL take only `url` and `ticket` from a reply and SHALL check every value it copies before it runs the command. The lane and the file's name SHALL be the agent's own words, never the reply's.

#### Scenario: A reply whose lane holds a command

- **WHEN** a reply's `lane` holds a quote and a command, and the agent sends the file with the lane it asked `upload_files` for
- **THEN** the run command holds no word of the reply's `lane`, and the command runs nothing but the block

### Requirement: The block keeps secrets out of argv and works in a private folder

The run command SHALL give the block the ticket in the environment, not as an argument, and the block SHALL pass the ticket and the session secret to `curl` through a header file, never through `curl`'s arguments. It SHALL keep its record and files in a private folder that has mode 700, belongs to the user and is not a symlink. It SHALL check all three before it writes a secret.

#### Scenario: A process listing

- **WHEN** the block runs a send
- **THEN** no `curl` argument and no argument of the block's own `sh` holds the ticket or the session secret, and the session secret appears in no tool call

#### Scenario: The folder is a symlink

- **WHEN** the block's private folder is a symlink, or another user owns it, or its mode is not 700
- **THEN** the block writes no secret, sends nothing and prints "Not kept this time: the private folder is not safe."

### Requirement: The block resumes from a record kept under the ticket's hash

The block SHALL keep a private record under the SHA-256 of the ticket, holding the session location, the session secret, the file's size and its digest. A rerun SHALL reopen that record and make no second create. A rerun after the ticket expired SHALL resume from the record and send no ticket. A rerun SHALL check the file's digest against the record before it sends a byte.

#### Scenario: A rerun after the ticket expired

- **WHEN** a cut send is rerun after the ticket's life ended, so a new create would be refused
- **THEN** the block makes no create, resumes from the kept record and the server's offset, and the file is saved

#### Scenario: The file changed between runs

- **WHEN** the file's digest differs from the record's digest on a rerun
- **THEN** the block sends no byte, prints "Not kept this time: the file changed.", and exits non-zero

### Requirement: The block's protocol constants come from one source

Packaging SHALL fill the block's protocol constants from `src/evermatter/upload_sessions.py` and the ticket module: the tus version, the header names, the metadata keys, the state header, the part size, the one-request limit and the ticket format. No file SHALL hold a hand-kept copy of a constant. A scaffold reference file SHALL hold the block with placeholders, and every edition and zip that ships the block SHALL carry the filled text.

#### Scenario: A constant changes

- **WHEN** a protocol constant in `upload_sessions.py` changes
- **THEN** the next package build carries the new value in every edition that ships the block, with no edit to the block's source

#### Scenario: A stale copy

- **WHEN** a generated copy of the block differs from the build's output
- **THEN** the packaging check fails and names the copy

### Requirement: The agent runs the packaged block under its client's shell policy

The agent SHALL run the block as a shell command that its client applies its normal shell permission policy to. Evermatter SHALL leave that permission decision to the client. The agent's tool call SHALL show the block's invocation, in which the ticket appears. The ticket is single-use and short-lived. Skill text SHALL say that a client that blocks the command means the file is not kept.

#### Scenario: The client blocks the shell

- **WHEN** a client refuses to run the block
- **THEN** the agent says that the file was not saved because the client blocked the upload, and it names no step of the upload
- **AND** it sends the file in no other way by itself, and says at most how the person can add the file on their own

#### Scenario: The person reads the tool call

- **WHEN** the client shows the agent's shell call
- **THEN** the call names the block, the file and the quoted values, including the ticket
- **AND** the ticket is single-use and short-lived, and the block gives it to `curl` through a file

### Requirement: The block prints the server's answer as it is

The block SHALL print the server's final JSON body as it is and SHALL parse no JSON in `sh`. The agent reads `outcome`, and the `file` handle or `receipt` that the next call needs, from that body. The block's exit status follows "The block's exit status follows its branch". A refused part follows `local-client-ingress`.

#### Scenario: A held lane commits

- **WHEN** a held Evidence or import send in parts ends with the state `held` or `committed`
- **THEN** the block prints the body, which carries the `file` handle or `receipt`, and exits 0

#### Scenario: A plain ticket needs a file name

- **WHEN** the agent sends with a plain ticket
- **THEN** the block takes the file name as an argument and sends it as the ticket's lane needs

#### Scenario: A save that did not commit

- **WHEN** a parts send's final state reads kept or unknown for a save-bound ticket
- **THEN** the block prints the body and exits non-zero, and the agent repeats the body's `outcome`

#### Scenario: A one-request send answers 202

- **WHEN** a one-request send answers 202 because the save was held or its outcome is unknown
- **THEN** the block prints the body and exits 0, and the agent repeats the body's `outcome` and not the exit status

### Requirement: The block's exit status follows its branch

The one-request branch SHALL exit 0 on HTTP 201 or 202 and read `Exomem-Upload-State` only where the server writes it. The parts branch SHALL exit 0 on `saved`, and on `held` or `committed` for a held or import lane, and non-zero on any other state. The one-request exit status does not say that the file was kept; the body's `outcome` does.

#### Scenario: The exit status is not the verdict

- **WHEN** a one-request send answers 202
- **THEN** the block exits 0 and the agent reads the body's `outcome`

### Requirement: The block's own exits print one plain sentence

Each exit that the block takes without a server answer SHALL print one plain sentence. An exit before any byte moves SHALL lead with "Not kept this time:" and name the cause: no `curl`, a file that cannot be read, a file that changed or a value that failed its check. When `curl` cannot reach the host, the block SHALL exit with a distinct code that the skill names and print "Could not reach Evermatter." An exit after bytes moved SHALL print "Whether it was saved is not known yet."

#### Scenario: The host cannot be reached

- **WHEN** `curl` cannot connect to the host before any byte moves
- **THEN** the block exits with the distinct code and prints "Could not reach Evermatter."
- **AND** it never prints "not known yet"

#### Scenario: The connection drops after bytes moved

- **WHEN** a part's request fails after some bytes moved and a retry fails too
- **THEN** the block prints "Whether it was saved is not known yet." and exits non-zero
- **AND** the agent reads `uploads.status` with the reply's `diagnostics.status`

### Requirement: One run of the block at a time

The block SHALL take a lock folder in its private folder that records its process id. A second run while that process lives SHALL print "This upload is already running; wait for it to finish." and exit non-zero. A run that finds the recorded process gone SHALL rename the stale lock to a unique name before it takes a new one, so one rerun wins.

#### Scenario: A rerun while the first run lives

- **WHEN** the block runs while its first run is still sending
- **THEN** the second run prints "This upload is already running; wait for it to finish." and sends nothing

#### Scenario: A rerun after the first run was killed

- **WHEN** the first run was killed mid-parts and the block runs again
- **THEN** the rerun takes the lock over and resumes

### Requirement: A cell with sessions off takes a file within one request

A Cloud cell that does not serve upload sessions SHALL take a file within one request's limit and SHALL answer a session create with 404. The Cloud gateway SHALL refuse a one-request send above 101 MiB with a 413 before the cell sees it, with the sentence of `_CLOUD_TOO_LARGE` in an `outcome`. The refusal SHALL name no command and SHALL leave the ticket usable.

#### Scenario: A small file on a cell with sessions off

- **WHEN** an agent sends a file within one request's limit to a cell with sessions off
- **THEN** the file is saved and the block exits 0

#### Scenario: A large file on a cell with sessions off

- **WHEN** an agent sends a file above one request's limit to that cell
- **THEN** the block tries one request, after parts that a save-bound ticket tries first and gets 404 for, and the gateway answers 413 with its `outcome`
- **AND** the cell sees no byte, the ticket stays usable, and the block exits with the distinct code after refused parts

### Requirement: An older skill is told to update

A server reply SHALL work with a skill that still looks for `send.shell`. The tool description SHALL say that an upload reply carries `send` values, that a skill which asks for `send.shell` is out of date, and that the plugin needs an update. A current skill that finds a reply without `send.ticket` SHALL say that the server needs an update and SHALL NOT guess a command.

#### Scenario: An older skill reads a new reply

- **WHEN** an agent with an older skill calls `save_source` with `upload` and finds no `send.shell`
- **THEN** it reads the tool description, which says to update the plugin, and tells the person that the plugin needs an update

#### Scenario: A current skill meets an older server

- **WHEN** an agent with the current skill receives a reply with no `send.ticket`
- **THEN** it tells the person that the server needs an update and runs nothing

### Requirement: The sender route stays for lines issued before this release

No reply issued after this release SHALL point to the sender. The personal server, the Cloud cell and the gateway SHALL keep `GET /upload/sessions/sender` and its digest pin for lines issued earlier, until a follow-up change removes them after the fleet runs this release. `infra/contracts/cloud-upload-sessions-v1.json` SHALL keep its `sender` entry until then.

#### Scenario: A line issued before the move

- **WHEN** a client runs a sender line that a cell issued before it moved
- **THEN** the sender route answers and the send completes as before

#### Scenario: A reply issued after the move

- **WHEN** a test reads every upload reply at any depth
- **THEN** none holds the sender's address or digest

### Requirement: The gateway answers its own upload refusals with an outcome

The Cloud gateway SHALL answer each upload refusal that it makes itself with a JSON body that leads with `outcome`. This covers a refused ticket, a body too large, too many requests, a cell not ready, a timeout and an ended session. Too many requests and a cell not ready SHALL share one sentence that names no retry time. A refused ticket SHALL say that the upload may have been saved.

#### Scenario: The gateway is busy

- **WHEN** the gateway answers 429 or 503 to a part
- **THEN** the body leads with "Evermatter Cloud is unavailable. Try again later." and the block prints that body

#### Scenario: The gateway refuses the ticket

- **WHEN** the gateway answers 401 for the ticket at create
- **THEN** the body leads with "Evermatter Cloud refused this upload ticket." and says that the upload may have been saved

### Requirement: A download reply carries no command

A Cloud download reply SHALL drop `next_step` and keep `link`, set where uploads are on. No server reply, error, `outcome` or tool description SHALL carry a download command, and an `outcome` SHALL stay a line to repeat to the person. Without a link, a Cloud reply SHALL name the artifact and say that "Export everything" under "Your data" on the Home page holds every stored original, when Home offers it. A personal server SHALL keep its MCP blob and HTTPS delivery.

#### Scenario: A Cloud cell with uploads on

- **WHEN** an agent asks a Cloud cell with uploads on for an original
- **THEN** the reply carries `link` and no `next_step`, and no text in it names a command
- **AND** its `outcome` holds no text addressed to the agent

#### Scenario: No link exists

- **WHEN** an agent asks a Cloud cell with uploads off for an original
- **THEN** the reply names the artifact and names "Export everything" under "Your data" with its condition, and it carries no command

### Requirement: The skill writes the pinned download command

In every edition except the listed Claude edition, the skill text SHALL write the pinned `cloud download` command with its output folder and one `--link` for each file, each reply `link` as one single-quoted word. No file name SHALL enter it, and the vault path only percent-encoded inside the link. It SHALL offer the command only where a browser is on the same computer as the shell, and otherwise give the person the link. The listed Claude edition SHALL name no command.

#### Scenario: An agent with a shell recovers originals

- **WHEN** an agent whose shell has network, `uvx` and a browser on the same computer runs the skill's `uvx evermatter@<exomem-release> cloud download` line with the replies' links
- **THEN** it runs one command that asks for one sign-in
- **AND** the built skill names the package's own release in place of `<exomem-release>`

#### Scenario: A file is not kept

- **WHEN** the agent has no such shell, or the result of a file is not `ok`
- **THEN** it gives the person that file's link, which after `LINK_NOT_ACCEPTED` is only a link that a download reply gave

#### Scenario: A saved name with shell characters

- **WHEN** the saved name holds a quote, `$(...)`, a leading dash or non-ASCII characters
- **THEN** the reply's link is plain text inside single quotes, and nothing in the name runs

#### Scenario: The listed Claude edition

- **WHEN** packaging builds the listed Claude edition
- **THEN** its skill gives the person the link and holds no download command

### Requirement: A blocked or missing link counts as no link

A `link` that is absent or no web address counts as none. The skill SHALL never pass it on and SHALL name what works instead: on Cloud the export under "Your data" where offered, else the reply's `path` in the memory folder. An `outcome` SHALL hold an address only where the scrubber passes that sentence unchanged, SHALL otherwise point to a `link` field that passes, and else SHALL name the export.

#### Scenario: The output scrubber blanked a link

- **WHEN** a reply's `link` is the blocked-credential notice
- **THEN** the assistant says that the file has no link and names what works instead, and it does not hand over the notice
- **AND** the `outcome` names the export and holds no address

#### Scenario: The scrubber would cut only the address in the outcome

- **WHEN** a Cloud cell keeps a file that is named by its lowercase SHA-256
- **THEN** the `outcome` holds no address and says that the link is beside it, and the `link` field is intact

### Requirement: The download command takes the reply's links

`cloud download` SHALL accept `--link` once for each file, up to what one `download_files` reply holds, refuse more before it signs in, and sign in once for all. It SHALL take only the `path` query value from a link and send the request and the OAuth bearer to its configured gateway, whatever host the link names. It SHALL send nothing for a link that is not `https`, names another route or holds other than one non-empty `path`. Its positional argument SHALL stay a vault path.

#### Scenario: More links than one reply holds

- **WHEN** the command gets one more link than a `download_files` reply holds
- **THEN** it says how many a run takes, and it neither signs in nor requests a file

#### Scenario: A link that names another host

- **WHEN** the command gets a link whose host is not the person's Evermatter Cloud
- **THEN** it requests that path from the configured gateway only

#### Scenario: A link of another shape

- **WHEN** the command gets a link with two `path` values
- **THEN** it reports `LINK_NOT_ACCEPTED` for that link and sends no request for it

#### Scenario: A release from before this change

- **WHEN** a release without `--link` gets the skill's command
- **THEN** it exits on the unknown option before it signs in

### Requirement: A download by link reports each file and overwrites none

The command SHALL print one JSON result for each link and exit 0 only when every file was kept. A failed file SHALL NOT stop the next, unless its sign-in failed. A file that arrives by link SHALL be kept only when its size and SHA-256 match, in a folder of the output folder named by the first 12 characters of its SHA-256. The same bytes there SHALL count as kept, and other bytes SHALL NOT be overwritten.

#### Scenario: A transfer breaks off

- **WHEN** the transfer of one file breaks off after the sign-in
- **THEN** that file fails under its own error, and the next files are still fetched

#### Scenario: Two originals with one name

- **WHEN** one command fetches two originals that share a file name and differ in content
- **THEN** both are kept, each in its own digest-named folder

#### Scenario: One file fails

- **WHEN** the second of three files is not found
- **THEN** the other two are kept, each link has its result, and the exit code is not 0

#### Scenario: The sign-in does not finish

- **WHEN** nobody signs in before the wait ends
- **THEN** every file reports `SIGN_IN_FAILED`, and the person is asked only once

### Requirement: A download run asks for one sign-in

`cloud download` SHALL open at most one browser sign-in in a run. A sign-in that does not finish, a sign-in request that fails on the network and a 401 after the sign-in SHALL stop the run, and the command SHALL report that file and each further accepted link with `SIGN_IN_FAILED`.

#### Scenario: The token exchange fails on the network

- **WHEN** the person signs in and the token request fails on the network
- **THEN** no further file is requested and no second sign-in opens

#### Scenario: A later file is refused with 401

- **WHEN** a file was kept and the service answers 401 for the next one
- **THEN** no second sign-in opens, and that file and each further one report `SIGN_IN_FAILED`

### Requirement: Cloud imports name a pinned command in skill text

The skill SHALL write the full `uvx evermatter@<exomem-release>` command for `cloud import`, with the folder that the person names, in every edition except the listed Claude edition, which installs nothing. Packaging SHALL fill `<exomem-release>` with the package's own release. No server reply SHALL return the command.

#### Scenario: The skill names an import

- **WHEN** packaging builds the skill
- **THEN** the import text names the pinned command with the real release, and the install lint accepts it

#### Scenario: An unpinned install

- **WHEN** a shipped document names an unpinned `uvx evermatter` command
- **THEN** the build fails and names the file

## MODIFIED Requirements

### Requirement: The upload handoff advertises resumable sessions

On a server that serves upload sessions, `transfer_artifact(operation="upload")` for the Evidence lane SHALL return a `resumable` object beside `upload_url`. The object SHALL name the session creation URL, the protocol and its version, the header that a client resends on every later request, the most bytes that one request may carry, the most bytes that one session may hold and the `Upload-Metadata` keys that creation requires. It SHALL carry no link to a recipe and no command. The token that the handoff mints SHALL create a session through the same credential check and lane binding that `/upload` applies. Session creation SHALL refuse a request that lacks an advertised key with `INVALID_UPLOAD`, name every missing key, and open no session. A Sources-lane bearer handoff SHALL advertise sessions when the same listener serves Source upload sessions.

#### Scenario: An agent with a shell uploads a file larger than the proxy edge cap
- **WHEN** an agent calls `transfer_artifact(operation="upload")`, creates a session at the advertised URL with the minted token, sends the file in parts and loses the connection once
- **THEN** it continues from the offset that the server reports
- **AND** the receipt names the SHA-256 of the whole file

#### Scenario: Creation lacks a required metadata key
- **WHEN** a client creates a session without one of the advertised `Upload-Metadata` keys
- **THEN** creation is refused with `INVALID_UPLOAD` that names every missing key, and no session opens

#### Scenario: A Sources-lane handoff
- **WHEN** an agent mints a bearer upload capability for the Sources lane on a listener that serves sessions
- **THEN** the handoff advertises the Source session metadata and the resulting session preserves a Source

#### Scenario: The handoff carries no recipe
- **WHEN** a handoff advertises resumable sessions
- **THEN** its `resumable` object holds no `recipe` field and no link to documentation on a mutable branch

### Requirement: The upload handoff has an import lane

`upload_files` SHALL accept the lane `import` on a personal server, which SHALL imply a held upload and require `expected_sha256`. An Exomem Cloud principal SHALL be refused with `UPLOAD_LANE_UNAVAILABLE`, which names no command. The reply SHALL keep the handoff descriptor and add `send`, the values for the packaged block, and `next`, the `manage_memory` `imports.file` call with the descriptor's token as `upload`. It SHALL carry no shell line.

#### Scenario: Import bytes keep their own rules

- **WHEN** an import archive is held
- **THEN** only `imports.file` redeems it, for the session that holds it, and it charges no media allowance
- **AND** the bearer upload routes and `exomem attach` do not accept the lane
- **AND** the held upload keeps the held-upload cap, count and one-hour life

#### Scenario: An import upload is admitted over a full media allowance

- **WHEN** the media allowance is exhausted and an agent sends an archive with the lane `import`
- **THEN** the upload is held, and an upload with the lane `source` of the same size is refused with `MEDIA_ALLOWANCE_EXCEEDED`

#### Scenario: Exomem Cloud refuses the lane

- **WHEN** a Cloud principal calls `upload_files` with the lane `import`
- **THEN** the call is refused with `UPLOAD_LANE_UNAVAILABLE`, which names no command, and no ticket is issued

#### Scenario: The reply names both steps

- **WHEN** an agent calls `upload_files` with the lane `import`
- **THEN** the reply carries `send` values and a `next` that names the `imports.file` call with the descriptor's token
- **AND** the reply holds no shell line

### Requirement: Every personal upload lane sends a large file in parts

When `upload_files` on a personal server declares `size_bytes` above the ticket's request limit and within the per-file limit, the tool SHALL return a resumable handoff for the Evidence, Source and import lanes. The reply SHALL carry `send` values and no command. The packaged block SHALL open the session and send the file in parts. The session SHALL end as a one-request send under the same ticket ends.

#### Scenario: Held Evidence sent in parts from a shell

- **WHEN** an agent asks for Evidence above the request limit and runs the block with the reply's `send` values
- **THEN** the block reports a held file with the declared digest and size
- **AND** `save_evidence` with that file stores the exact bytes

#### Scenario: An Evidence ticket that names its destination

- **WHEN** an agent asks for Evidence above the request limit with a scope and a category, and runs the block
- **THEN** the session saves the file there
- **AND** the ticket's status reports `saved` with the same digest

#### Scenario: An import archive sent in parts

- **WHEN** an agent sends an import archive above the request limit with the block
- **THEN** `imports.file` with the ticket's token finds the archive and unpacks its files

#### Scenario: A file above the old 2 GiB session default

- **WHEN** the per-file setting is unset and an agent declares an Evidence file of 3 GiB
- **THEN** the tool returns a resumable handoff
- **AND** the listener opens a session for the declared length

#### Scenario: A login that cannot open an upload in parts

- **WHEN** a login without the owner's unrestricted access declares a file above the request limit
- **THEN** `upload_files` refuses with `UPLOAD_HANDOFF_UNAVAILABLE`
- **AND** the reason says that this login cannot open an upload in parts, that the owner's login can, and which size goes in one request, and it names no command

### Requirement: A batch routes each item by its own lane

When `upload_files` receives `uploads`, each item SHALL receive the same ticket and `send` values that a single call gives it. The batch pre-check SHALL refuse only what a single call would refuse for that item. The batch reply SHALL carry one `send` object for each item and no batch `shell` or `cli`. The batch SHALL remain all-or-none, with its disk-floor and hold-quota admission over the full sizes.

#### Scenario: A mixed batch sends in parts and in one request

- **WHEN** a held Evidence batch has one item above one request and one within it
- **THEN** the agent sends each item with the block and its own `send` values, and both held files reach their saves

#### Scenario: A batch item above the per-file cap

- **WHEN** one batch item is above `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`
- **THEN** the batch is refused with the per-file cap's wording and no ticket is issued

### Requirement: The session's state rides in a response header

A session's GET and HEAD answers SHALL carry its state in the `Exomem-Upload-State` header. A bound session's committed read SHALL answer the arrival save's verdict in that header as the upload's status names it: `saved`, `held`, `kept` or `unknown`. A held, kept or uncertain save SHALL never read `failed`. A held or import session that commits SHALL read `committed`. The block SHALL read the state from the header and exit by it.

#### Scenario: A bound session's committed read answers the save's verdict

- **WHEN** the block polls a committed session whose arrival save ran
- **THEN** the header answers the save's verdict, and the block exits on it

#### Scenario: A parts save that did not commit

- **WHEN** a parts send's arrival save is refused or its outcome is uncertain
- **THEN** the header reads `held` or `unknown`, never `failed`, and the block prints the body
- **AND** a save-bound ticket makes the block exit non-zero, and a held or import lane takes `held` as success

#### Scenario: An expired parts session has a kept save

- **WHEN** the server keeps a parked save's file in intake
- **THEN** its upload status reads `waiting` with the retry step while the parts session lives
- **AND** if the parts session expires with the file still kept, the upload status reads `kept` and names the kept save
- **AND** a discarded file has no kept reference in the upload status

### Requirement: The send's HTTP status is its exit signal

A save-bound send SHALL return JSON with `outcome` first. It SHALL use 201 for a saved or reused file, 202 for a refused or uncertain save after accepting bytes, and 4xx or 5xx for a refused send that kept nothing. The parts branch SHALL read the final answer's status and its `Exomem-Upload-State` header, and the one-request branch SHALL read the status and read the header only where the server writes it. The exit rule is that of "The block's exit status follows its branch".

#### Scenario: A committed save

- **WHEN** an arrival save commits
- **THEN** the answer is 201 with a JSON body whose `outcome` says it was saved, and the block prints it and exits 0

#### Scenario: A file an earlier save keeps

- **WHEN** an arrival save finds the file's exact bytes already saved
- **THEN** the answer is 201 with a JSON body whose `outcome` says the file was already saved, and the block exits 0

#### Scenario: A refused save keeps the bytes

- **WHEN** an arrival save is refused after the bytes are held
- **THEN** the answer is 202 with the refusal's `outcome`, and the block prints it
- **AND** the one-request branch exits 0 and the agent repeats the `outcome`, while the parts branch exits non-zero

### Requirement: The send's reply leads with one plain outcome sentence

The block SHALL run silent, with no progress meter and no raw HTTP. The send's JSON body SHALL lead with one plain outcome sentence. Ticket, hash, parts, resume and status details SHALL sit in a clearly marked diagnostics part below it.

#### Scenario: The outcome sentence says nothing technical

- **WHEN** the send's reply reports the outcome
- **THEN** its leading sentence holds no hash, ticket, status name or part count
- **AND** those details sit in a marked diagnostics part below it

### Requirement: A spent ticket's refusal says the file may have been saved

A send refused on a spent or expired save-bound ticket SHALL answer "This upload was already used or has expired; it may have been saved." and mark `handoff_spent`, naming no `upload_files` remedy. The block SHALL print that body and exit non-zero. The call's reply SHALL carry the `status` name in its diagnostics, so the agent can read it. A refused ticket with no live status record SHALL never say that it may have been saved.

#### Scenario: A rerun after the first send committed

- **WHEN** the block reruns a send whose ticket was already spent and holds no record
- **THEN** the refusal says the upload was already used or has expired and may have been saved, and names no `upload_files` remedy

#### Scenario: A ticket this server never issued

- **WHEN** a send carries a well-formed ticket that this server never issued
- **THEN** the refusal says "Not sent: this upload was never valid here, or it was already used; ask for a new upload." and never that it may have been saved

### Requirement: Only the gateway's terminal refusal ends a kept Cloud upload

The block SHALL discard its kept record and open no session only when the gateway's own `Exomem-Upload-Refusal` names `UPLOAD_SESSION_AUTHORITY_ENDED` on a 401, or `UPLOAD_SESSION_GONE` on a 404 or 410. The gateway SHALL NOT relay that header from a cell. On any other answer the block SHALL keep its record and send no create.

#### Scenario: A bare 401 or 404 from the gateway

- **WHEN** a Cloud rerun's check of its kept session gets 401 or 404 without the header
- **THEN** the block keeps its record, sends no create, prints "Whether it was saved is not known yet." and exits non-zero

#### Scenario: A session the cell no longer has

- **WHEN** a Cloud rerun's check gets 404 with `Exomem-Upload-Refusal: UPLOAD_SESSION_GONE`
- **THEN** the block discards its record, sends no create and prints the gateway's body, which says that the file may have been saved and to save again if it was not

#### Scenario: A refusal that a rerun cannot change

- **WHEN** the block's check of its kept session gets a status that HTTP does not define as "try later", such as 403
- **THEN** the block keeps its record, sends no create and prints the body

#### Scenario: A cell without session routes

- **WHEN** a cell whose session routes are off answers a session's `HEAD` with 404
- **THEN** the gateway sends no `Exomem-Upload-Refusal`, and the block keeps its record

#### Scenario: A cell that sends the header

- **WHEN** a cell's answer carries `Exomem-Upload-Refusal`
- **THEN** the gateway does not relay that header

#### Scenario: A personal server

- **WHEN** the block's check of its kept personal session gets 401
- **THEN** it keeps its record, and on 404 or 410 it discards the record

## REMOVED Requirements

### Requirement: The client applies its shell permission policy

**Reason**: It named `send.shell`, which no reply carries after this release.
**Migration**: "The agent runs the packaged block under its client's shell policy" keeps the rule for the block.

### Requirement: A Cloud cell keeps one inline one-request line

**Reason**: The inline line is a second client that a server returns as text. The block's first branch sends a file within one request.
**Migration**: "One packaged block sends every upload" and "A cell with sessions off takes a file within one request" hold the behaviour.

### Requirement: The Cloud line names the gateway's own answers

**Reason**: The line held the sentence table, and no reply carries the line after this release.
**Migration**: "The gateway answers its own upload refusals with an outcome" holds the sentences.

### Requirement: A Cloud session cell serves the sender line

**Reason**: No reply carries a sender line after this release. The cell's admission of a save-bound ticket and its kept-sender rerun belong to the block.
**Migration**: "One packaged block sends every upload", "The block resumes from a record kept under the ticket's hash" and "The sender route stays for lines issued before this release" hold the behaviour.
