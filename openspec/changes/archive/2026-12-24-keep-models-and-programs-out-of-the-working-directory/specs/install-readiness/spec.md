## ADDED Requirements

### Requirement: A Model Name Means The Hub Model

A lane whose library would read a model name as a local path SHALL refuse a name that also exists relative to the working directory, before that library gets it and without reading that entry. In a lane that loads folders, an absolute path and a name that starts with `./` or `../` SHALL reach the library as that path. A refusal SHALL be the lane's own unavailable state with its remedy, and SHALL NOT be remembered: the next load checks again.

#### Scenario: The working directory holds an entry with the model's name

- **WHEN** a lane whose library reads a name as a path loads a model by its hub name and the working directory holds a file or folder with that name
- **THEN** the library is not called
- **AND** the lane reports that its model is unavailable and names the remedies: start the process from another folder or, in a lane that also loads folders and only for a folder of the operator's own, give the model setting the folder's full path

#### Scenario: The name has no organization

- **WHEN** a model name has no organization and the library adds one of its own
- **THEN** the name is also checked with that organization

#### Scenario: Recall runs without the model

- **WHEN** the search model is refused
- **THEN** search answers from words and marks the answer as degraded
- **AND** when only the ranking model is refused, search keeps the order it had before ranking and marks the answer as degraded, or as warming while the load runs

#### Scenario: A recording is waiting

- **WHEN** the speech model is refused
- **THEN** the job is blocked with that reason, and the next start from another folder returns it to the queue

#### Scenario: The operator gives a path

- **WHEN** a model setting of a lane that loads folders is an absolute path or starts with `./` or `../`
- **THEN** the library gets that path

### Requirement: A Cached Snapshot Keeps The Trust Of A Hub Model

A cached snapshot SHALL NOT be loaded as a path when its files name a module class outside the library.

#### Scenario: A snapshot names classes of its own

- **WHEN** a cached snapshot would be handed over as a path and its files name a module class outside the library
- **THEN** the snapshot is not loaded as a path

### Requirement: Programs Do Not Come From The Working Directory

A managed upgrade SHALL use the `uv` that `EVERMATTER_UV` names, else the pinned `uv` of the source checkout that the running package belongs to, else the `uv` on `PATH`. On Windows, from Python 3.12, the system SHALL leave the working directory out of program lookup.

#### Scenario: An upgrade runs in another project's folder

- **WHEN** a managed upgrade runs in a folder that holds `.uvbin/uv`, the running package does not belong to that folder and `EVERMATTER_UV` is not set
- **THEN** the upgrade uses the `uv` on `PATH`

#### Scenario: A program is looked up on Windows

- **WHEN** Evermatter on Windows with Python 3.12 or later starts a program by its name
- **THEN** the program comes from `PATH`, not from the working directory
