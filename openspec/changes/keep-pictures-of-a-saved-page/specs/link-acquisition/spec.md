## ADDED Requirements

### Requirement: A saved page names its pictures

The text of a saved web page SHALL end with a section that names the pictures found in the page's main part, each with its caption or alternative text, and its address. The section SHALL come from the HTML that the save fetched, with no further request. Pictures with words SHALL come first, and a picture without words SHALL be named by its address. The section SHALL hold at most 500 pictures. The site's words SHALL stay plain text on one line.

#### Scenario: A page with a chart
- **WHEN** a person saves an article whose main part holds a chart with a caption
- **THEN** the page's text ends with a section that names the caption and the address of the chart
- **AND** the chart is not fetched

#### Scenario: A page of charts without words
- **WHEN** the main part of a page has three pictures with words and 40 charts without any
- **THEN** the section names the three first and then the 40 by their addresses

#### Scenario: A diagram in an SVG file
- **WHEN** a page has a diagram as an SVG file with an alternative text
- **THEN** the section names it with its words and its address

#### Scenario: A caption that looks like markup
- **WHEN** a caption holds line breaks and the marks of a heading and a link
- **THEN** it stands in the section as one line of plain text, and opens neither

#### Scenario: A page that is one large picture
- **WHEN** a page has no main text and one picture
- **THEN** the link is kept as today, and the text of its Source names the picture and its address
- **AND** the first line and the section stand after the person's note

### Requirement: The section gives only addresses that can be saved

A picture whose address `save_source` does not take SHALL be named by its words alone, and SHALL NOT be named when it has none.

#### Scenario: A picture at an address that cannot be saved
- **WHEN** a page has a picture with words and a picture without words, both at `http` addresses
- **THEN** the section names the first by its words alone, and does not name the second

### Requirement: The start of the text leads to the section

A text with the section SHALL begin with one line that says how many pictures are named and that they stand at the end of the text. In the Source of a page that is kept as a link, that line SHALL stand after the address and the person's note. When more pictures were found than are named, the line SHALL also say that more were found, and SHALL give no number of them. A text without the section SHALL NOT have that line.

#### Scenario: A page longer than one read
- **WHEN** an agent reads the first part of a saved page whose section stands in a later part
- **THEN** that first part says how many pictures are named and where they stand

#### Scenario: More pictures than the section names
- **WHEN** a page has 501 pictures at addresses that can be saved
- **THEN** the first line says that 500 pictures are named, and that more were found

#### Scenario: Several pictures share a long caption
- **WHEN** a figure has three pictures and one caption of 300 characters
- **THEN** the line of the first picture holds the whole caption
- **AND** each other line holds its first 100 characters and its own address

### Requirement: The section claims no completeness

The section, the first line and the reply of a save SHALL speak only of pictures that were found. They SHALL NOT say that a page has no pictures, and SHALL NOT say that the kept file holds a drawing. The shipped tool text and media skill SHALL say that a page may have pictures that its text does not name.

#### Scenario: A page whose text names no picture
- **WHEN** a person asks about a chart on a saved page whose text names no picture
- **THEN** the agent says that the saved page does not name one
- **AND** it does not say that the page has none

#### Scenario: A page whose charts a script draws
- **WHEN** the file of a page holds empty elements in which a script draws charts
- **THEN** neither the page nor the reply says that the charts are kept

### Requirement: The section never costs a page its text

The bound on supplied text SHALL be checked for the main text alone. The first line and the section SHALL be cut to what still fits, and left out when no picture fits.

#### Scenario: A long article with many pictures
- **WHEN** the main text is just below the bound and the section would pass it
- **THEN** the whole main text is kept, and the section names fewer pictures
- **AND** the first line gives the number that the section names

### Requirement: A link to a picture keeps the file

`save_source` with the address of a JPEG, PNG, GIF or WebP file SHALL fetch that one file and keep its bytes unchanged as the original of a Source, up to 25 MB. The bytes SHALL decide which of the four types it is. Every rule for the address of another file SHALL hold.

#### Scenario: A chart is kept
- **WHEN** an agent saves the address of a chart that a saved page lists
- **THEN** the file is kept as a Source with the title that the agent gave

#### Scenario: The address gives something else
- **WHEN** an address that ends in `.png` answers with an HTML page that is marked as an image
- **THEN** nothing is kept as a picture, and the reply says that the file is not what the site says it is
