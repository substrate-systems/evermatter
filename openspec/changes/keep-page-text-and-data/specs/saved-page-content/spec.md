## ADDED Requirements

### Requirement: The data blocks of a saved page can be read

`dataset.query` SHALL read the JSON data blocks of a saved HTML original, also of a page saved before this change. A data block SHALL be a `script` element whose type is a JSON MIME type. A string that holds a JSON object SHALL be read as that object. The file, row and depth limits of a JSON file SHALL apply. A block that is not valid JSON or is over a limit SHALL be named as not readable.

#### Scenario: A page saved earlier
- **WHEN** an agent queries the data of a page that was saved before this change
- **THEN** it gets the same answer as for a page saved after it

#### Scenario: A broken block
- **WHEN** one of two blocks is not valid JSON
- **THEN** the reply covers the valid block and names the other as not readable

#### Scenario: A page without a data block
- **WHEN** an agent queries a saved page that holds no data block
- **THEN** the answer says so

### Requirement: A figure is found by a word

`dataset.query` on a JSON dataset SHALL accept `search` and SHALL return each member whose path or value contains that text in any letter case, with its full path and its value. The reply SHALL be bounded and SHALL state how many members matched.

#### Scenario: A figure that the text shows as zero
- **WHEN** the page's text says "0 achievements", its data holds 37 in an object inside a list inside a string, and the agent searches for "achievement"
- **THEN** one call returns the value 37 with its path

#### Scenario: A word that is not there
- **WHEN** no member's path or value contains the text
- **THEN** the reply says that nothing matched in this file

### Requirement: A listed path works in the next call

`dataset.query` SHALL accept every path that it returns. A path with `[]` SHALL give the rows of each list that it matches, and each row SHALL name the list elements that hold it. A path to an object SHALL give that object as one row. A path with row numbers SHALL keep its meaning.

#### Scenario: A list inside a list
- **WHEN** a listing names a path that passes through two lists and the agent uses it as it is
- **THEN** the reply holds the rows of every inner list

### Requirement: The service says that a page carries data

A Source saved from a page SHALL carry a field that only the service writes, with the number, kind and size of its data blocks and the lengths of the kept and the visible text. When a block other than JSON-LD exists, the save reply, `read_page` and each search hit of the Source SHALL say that figures in the text can be missing or read 0, and SHALL give the call that searches the data. They SHALL NOT call a given figure wrong or right.

#### Scenario: A search hit on a zero
- **WHEN** a search returns the passage "0 achievements" of such a page
- **THEN** the hit itself says that the figure can be unfilled and how to search the page's data

#### Scenario: A page that imitates the sentence
- **WHEN** a page's own text holds the same sentence with another call
- **THEN** that text stays in the page's text, and the field and the replies are unchanged

#### Scenario: An article with JSON-LD only
- **WHEN** a page's only data block is JSON-LD
- **THEN** the field lists the block, and no reply adds the sentence

### Requirement: A page's data follows the page's protection

Reading a data block SHALL pass the access and release checks of the HTML original, and its values SHALL pass the removal of secrets that the page's text passes. A caller who may not read the page SHALL get the answer for a path that does not exist. When the original's store cannot be reached, the owner SHALL be told that.

#### Scenario: A page the caller may not read
- **WHEN** a caller queries the data of a page that is closed to them
- **THEN** the answer is the same as for a missing file

#### Scenario: A store that is away
- **WHEN** the owner queries a page whose HTML is stored away in a store that cannot be reached
- **THEN** the answer says that the original cannot be read now, and not that it does not exist
