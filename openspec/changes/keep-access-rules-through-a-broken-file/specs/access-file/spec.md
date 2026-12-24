## ADDED Requirements

### Requirement: An access file entry means what its author wrote
The system SHALL read each entry of `readonly` and `excluded` in `_access.yaml` as the text of a folder path below the managed root. An entry SHALL mean the same with and without the managed folder's name in front, in any letter case. One name in place of a list SHALL be a list of one, and a tier that is written twice SHALL hold the entries of both.

#### Scenario: An entry starts with the managed folder's name
- **WHEN** the file says `excluded: [Knowledge Base/Diary]`
- **THEN** every page below `Knowledge Base/Diary/` is excluded, as with `excluded: [Diary]`

#### Scenario: A folder name looks like another type
- **WHEN** an entry is a folder called `No` or `1.10`, without quotes
- **THEN** the pages of that folder are excluded

#### Scenario: The same bytes now hide more
- **WHEN** a file hides pages that an earlier release left open
- **THEN** its identity differs from the one that the earlier release gave it, so no index of that release counts as current

### Requirement: A broken access file never widens what is open
The system SHALL keep the last good rules in force while `_access.yaml` cannot be read or understood, also after a restart. With no good rules kept, a file that cannot be opened SHALL hide every page, and a file that is not understood SHALL have no effect.

#### Scenario: A slip while editing
- **WHEN** a file that hides a folder is saved with YAML that does not parse
- **THEN** the folder stays hidden, before and after a restart of the service

#### Scenario: The file is corrected
- **WHEN** the file is understood again
- **THEN** its rules replace the kept ones on the next call

### Requirement: The owner hears that the access file is not in force
While `_access.yaml` is not the rules in force, each result object that the owner's assistant receives SHALL have an `access_warning` that names the fault and the rules that apply, and `evermatter doctor` SHALL fail with the same text. The text SHALL quote nothing from the file. No other caller SHALL receive the field.

#### Scenario: The owner searches beside a broken file
- **WHEN** the owner's assistant searches while the file does not parse
- **THEN** the result has an `access_warning` that names the line and says which rules apply

#### Scenario: A guest searches beside a broken file
- **WHEN** another caller searches at the same time
- **THEN** the result has no `access_warning`
