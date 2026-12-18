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

### Requirement: An agent sees the names in a page's data

`dataset.query` with the path of a saved page and no other argument SHALL list each data block with its size, its tables, and each distinct member name once, within the reply limit. It SHALL count numeric names instead of listing them. When it leaves names out, it SHALL say how many. A call on a JSON, CSV or TSV file without `search` SHALL keep its meaning.

#### Scenario: Filters on an ordinary JSON file
- **WHEN** an agent queries a JSON file that holds a list of rows, with a filter and without `record_path`
- **THEN** it gets the filtered rows, as before this change

#### Scenario: A person's word is not the data's word
- **WHEN** a person asks for hours played and the data calls it `play_seconds`
- **THEN** one look shows the agent that name

### Requirement: A figure is found by a word

`dataset.query` on a saved page or a JSON file SHALL accept `search` and SHALL return the members whose path or value contains that text in any letter case. Members that differ only in list places or numeric keys SHALL form one entry with their number, and the first one's value and exact path. Entries with the fewest path steps SHALL come first. The reply SHALL state how many entries and members matched, also when it is cut.

#### Scenario: A figure that the text shows as zero
- **WHEN** the page's text says "0 achievements", its data holds 37 in an object inside a list inside a string, and the agent searches for "achievement"
- **THEN** one call returns the value 37 with its path

#### Scenario: A word with a thousand matches
- **WHEN** more than a thousand members match and one of them is a total with fewer path steps
- **THEN** the total is in the first entries, and the reply states the full number

#### Scenario: A word that is not there
- **WHEN** no member's path or value contains the text
- **THEN** the reply says that no member holds this text and that the data may use another word, and for a page it points to the list of names

### Requirement: A search combines with few arguments

`search` SHALL go only with `record_path`, `limit` and `offset`. With `record_path`, the search SHALL stay below that path. `limit` and `offset` SHALL count entries. Any other argument beside `search` SHALL be refused by name, and so SHALL `search` on a CSV or TSV file.

#### Scenario: Search with a filter
- **WHEN** a call has both `search` and `filters`
- **THEN** it is refused, and the reply names the two arguments

### Requirement: A returned path works in the next call

`dataset.query` SHALL accept as `record_path` every exact path that it returns. A path to an object or to a single value SHALL give one row. A path to a list SHALL keep its meaning. A member whose name cannot be written in a path SHALL be marked as having none.

#### Scenario: From a search to its record
- **WHEN** the agent removes the last name from a returned path and uses the rest
- **THEN** the reply holds the object around the found value as one row

### Requirement: A Source records what data its page carries

A Source whose original is HTML SHALL carry a field that only the service writes, with the number, kind and size of its data blocks and the lengths of the kept and the visible text. A length that is not known SHALL be marked unknown. A repeat save of the link or the same file SHALL write the field on a Source that has none.

#### Scenario: A page that imitates the field
- **WHEN** a page's own text describes other data blocks or another call
- **THEN** that text stays in the page's text, and the field and the replies are unchanged

### Requirement: The service says that a page carries data

When a page's field lists a block other than JSON-LD, the save reply, `read_page` and a search reply with a hit on the Source SHALL say once that figures in the text can be missing or read 0, with the call that looks at the data. For an HTML Source without the field, they SHALL say that its data was not checked. They SHALL NOT call a given figure wrong or right.

#### Scenario: A search hit on a zero
- **WHEN** a search returns the passage "0 achievements" of such a page
- **THEN** the same reply names the Source, says that its figures can be unfilled, and gives the call that looks at its data

#### Scenario: A page saved earlier
- **WHEN** an agent reads a page that was saved before this change
- **THEN** the reply says that the page's data was not checked and gives the same call

#### Scenario: An article with JSON-LD only
- **WHEN** a page's only data block is JSON-LD
- **THEN** the field lists the block, and no reply adds the sentence

### Requirement: A page's data follows the page's protection

Reading a data block SHALL pass the access and release checks of the HTML original, and each value SHALL pass, together with its path, the removal of secrets that the page's text passes. A caller who may not read the page SHALL get the answer for a path that does not exist. When the original's store cannot be reached, the owner SHALL be told that.

#### Scenario: A page the caller may not read
- **WHEN** a caller queries the data of a page that is closed to them
- **THEN** the answer is the same as for a missing file

#### Scenario: A credential under its name
- **WHEN** a block holds a member named `api_key` with a credential as its value
- **THEN** no reply holds the credential

#### Scenario: A store that is away
- **WHEN** the owner queries a page whose HTML is stored away in a store that cannot be reached
- **THEN** the answer says that the original cannot be read now, and not that it does not exist
