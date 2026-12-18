## ADDED Requirements

### Requirement: A saved page keeps its sections

The text of a page saved from its link SHALL be the main-text extractor's result in its recall mode. When that text is shorter than the page's visible text, the save reply and the Source SHALL give both lengths. The HTML original SHALL stay as it was received.

#### Scenario: A page of many short sections
- **WHEN** a person saves a page that has a list of figures, a list of months and a list of questions
- **THEN** the Source's text holds all three

#### Scenario: Text that the extractor left out
- **WHEN** the extractor keeps 1,000 of 3,000 visible characters
- **THEN** the reply says so and does not call the text complete

### Requirement: The data blocks of a saved page can be read

`dataset.query` SHALL read the JSON data blocks of a saved HTML original with the paths, filters and limits that it has for a JSON file. A data block SHALL be a `script` element whose type is a JSON MIME type. The reader SHALL follow a path through a string that holds a JSON object or array. It SHALL work for pages saved before this change.

#### Scenario: A figure that the text shows as zero
- **WHEN** the page's text says "0 achievements" and its data block holds 37
- **THEN** a query on the block returns 37

#### Scenario: A page saved earlier
- **WHEN** an agent queries the data of a page that was saved before this change
- **THEN** it gets the same answer as for a page saved after it

#### Scenario: JSON inside a string
- **WHEN** a data block holds a string that is itself a JSON object with a list
- **THEN** a path through that string reaches the rows of the list

### Requirement: The reader says what a page's data holds

A `dataset.query` call on an HTML original without a path to rows SHALL list each data block with its size, its members and its tables, and no values. It SHALL name a block that is not valid JSON or is over a limit. A page without a data block SHALL get a plain answer that says so.

#### Scenario: A first look
- **WHEN** an agent queries a saved page without a path
- **THEN** it gets each table's path and row count, and can use that path in the next call

#### Scenario: A broken block
- **WHEN** one of two blocks is not valid JSON
- **THEN** the reply lists the valid block and names the other as not readable

### Requirement: The Source says that the page carries data

When a saved page holds a readable data block, the save reply and the Source SHALL say so, with the number of blocks, their size and the call that reads them. They SHALL say that figures which a script fills in can be missing or read 0 in the text. They SHALL NOT claim that a figure in the text is wrong or right.

#### Scenario: A later session
- **WHEN** a fresh agent reads the Source and is asked for a figure
- **THEN** the Source itself gives it the call that reads the page's data

#### Scenario: A page without data
- **WHEN** a saved page holds no data block
- **THEN** neither the reply nor the Source mentions data

### Requirement: A page's data follows the page's access

Reading a data block SHALL pass the same access and release checks as reading the HTML original. A caller who may not read the page SHALL get the answer for a path that does not exist.

#### Scenario: A page the caller may not read
- **WHEN** a caller queries the data of a page that is closed to them
- **THEN** the answer is the same as for a missing file
