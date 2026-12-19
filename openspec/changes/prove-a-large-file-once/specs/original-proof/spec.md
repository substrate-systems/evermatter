## ADDED Requirements

### Requirement: One proof serves every check of a file version

Each access decision on an original SHALL take its digest from one shared function. The receipt of a release SHALL take it there too, and so SHALL an escalation token and a grant on the bytes. The function SHALL use the request's own proof, then the proof that the server remembers for this file version. Only then SHALL it read the file, in chunks. It SHALL NOT hold a whole original in memory or copy it to disk.

#### Scenario: Two moments of one long recording

- **WHEN** an agent reads two moments of a long recording under a rule that only its tag decides
- **THEN** the checks and the receipts of both calls read the whole recording once, in chunks

#### Scenario: A frame of a saved video

- **WHEN** an agent opens a saved frame under such a rule
- **THEN** the check proves the video without a copy of it on disk

#### Scenario: An authorization session

- **WHEN** a caller with an authorization session gets a search notice for a withheld original, and queries a dataset
- **THEN** both checks take the digest from the shared function

#### Scenario: The server restarts or the file changes

- **WHEN** the server restarts, or the file gets a new version
- **THEN** the next check reads the file again

### Requirement: A long proof runs once in the background

When a read with a deadline needs the proof of an original above 64 MiB, the proof SHALL run in the background. It SHALL continue after that read ends, and every later such read of the same file version SHALL join it. At most two background proofs SHALL run at once, and the next SHALL start in the order of their asks. A background proof SHALL take no download slot.

#### Scenario: Several readers of one recording

- **WHEN** a read, a download and an excerpt link ask for the same long recording after a restart
- **THEN** the server reads the recording once

#### Scenario: A picture beside long recordings

- **WHEN** an agent reads a small picture while two long recordings are being proven
- **THEN** the picture does not wait for either of them

### Requirement: A wait for a proof ends

A read-only call with a request budget, and each download route, SHALL stop waiting for proofs 20 seconds before its deadline. All waits of one request SHALL share that limit. A background proof that gets no data for one minute SHALL fail for every caller that waits, and SHALL free its place. While its read still hangs, a further ask SHALL fail at once.

#### Scenario: A proof longer than the request

- **WHEN** an agent reads a recording whose proof takes longer than the request
- **THEN** the call answers before its deadline, and the proof continues

#### Scenario: A disk that stops answering

- **WHEN** the disk gives no data for a minute during a background proof
- **THEN** the proof fails, and a waiting proof of another file starts

### Requirement: A read says that a file is still being checked

A read that fails because a proof is not ready SHALL answer `ORIGINAL_CHECKING`. The answer SHALL say that the file is still being checked, and SHALL name the same call as the next step. Over HTTP it SHALL be status 503 with `Retry-After`. When a search leaves out a result for this reason, its `budget.truncated` SHALL name `original_check`. Neither SHALL carry content, or a path that the caller did not give.

#### Scenario: The agent repeats the call

- **WHEN** `read_media` or `download_files` answered `ORIGINAL_CHECKING`, the agent repeats the call, and the proof is ready by then
- **THEN** the call succeeds without a second read of the whole file for the check

#### Scenario: A download link for a long recording

- **WHEN** a person opens a download link or an excerpt link before the proof is ready
- **THEN** the answer is `ORIGINAL_CHECKING` with `Retry-After`, not `ORIGINAL_UNAVAILABLE`

### Requirement: A withheld file never shows as being checked

`ORIGINAL_CHECKING` and `original_check` SHALL appear only for a file whose size matches its record, and whose recorded identity releases it to this caller. That decision SHALL use no grant that is bound to bytes. In every other case, the answer SHALL be the one for a withheld file.

#### Scenario: A withheld recording

- **WHEN** a caller asks for a recording that a rule by tag withholds, while its proof runs
- **THEN** the answer equals the answer for a path that does not exist

#### Scenario: A release that only a grant on the bytes allows

- **WHEN** only a grant that is bound to bytes releases a recording, and its proof is not ready
- **THEN** the answer is the one for a missing file, and the same call succeeds after the proof

### Requirement: A file replaced during its proof is read again

An original can be replaced or change while the server reads it for a proof. The server SHALL then read the new version from its start, at most two more times. After that, the check SHALL refuse the file. The server SHALL NOT remember a digest from a read during which the file changed.

#### Scenario: A sync tool replaces the file

- **WHEN** a sync tool replaces an original once during its proof, with the same bytes
- **THEN** the check succeeds from the second read
