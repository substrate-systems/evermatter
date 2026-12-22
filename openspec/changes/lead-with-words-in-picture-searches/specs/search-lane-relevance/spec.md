## ADDED Requirements

### Requirement: A Picture That Holds The Words Leads

In a search restricted to pictures, by file kind or by recognised people, the pictures whose own text holds every word of the query SHALL take turns with the other pictures, one of them first. Each kind SHALL keep the order that the search gives it without this requirement, after a rerank too. When one kind runs out, the rest of the other SHALL follow. When no picture holds the words, and in every other search, the order SHALL NOT change.

#### Scenario: One picture holds the word

- **WHEN** a search is restricted to images, one image's own text holds the query word, and that image is the least similar one
- **THEN** that image ranks first
- **AND** the other images follow in the order they had

#### Scenario: Many pictures hold a common word

- **WHEN** a search is restricted to images and many images hold the query word
- **THEN** every second result is an image that does not hold it, in the order those images had

#### Scenario: No picture holds the words

- **WHEN** a search is restricted to images and no image holds every word of the query
- **THEN** the results and their order are those of the search without this requirement

#### Scenario: A search of everything

- **WHEN** a search is not restricted to pictures and an image holds the query word
- **THEN** the results and their order are those of the search without this requirement

#### Scenario: The word index fails

- **WHEN** the BM25 lane fails and the keyword lane finds the image that holds the query word
- **THEN** that image ranks first

### Requirement: A Picture's Own Text Is What Was Read Off It

A picture's own text SHALL be its extracted text and its current client and person readings. For a video it is the transcript, or the text of one frame or one further part. Title, file name, folder, tags, caption, notes, words that the reader was not sure of, and marks that stand for missing text SHALL NOT count. A search SHALL open at most 32 pages to look for readings; for any later page the extracted text alone decides.

#### Scenario: Words about a picture

- **WHEN** the query word stands in one image's caption and in another image's extracted text
- **THEN** only the image with the extracted text leads

#### Scenario: A picture without text

- **WHEN** the query is a word of the mark that says a picture has no text
- **THEN** that mark makes no picture lead

#### Scenario: A client reads a word that the extraction missed

- **WHEN** a client's current reading of an image holds the query word and its extracted text does not
- **THEN** that image leads

#### Scenario: A word in one frame of a video

- **WHEN** the text of one frame of a video holds the query word
- **THEN** the video leads

### Requirement: A Picture's Words Match Whole

A text SHALL hold a query word only when the word stands in it whole, split and case folded as in the BM25 lane and before stemming. The words may stand in any order. An accented Latin word of the text SHALL also match without its accents. In a script without spaces, the query's whole run SHALL stand unbroken in the text. A query without letters or digits is held by no picture.

#### Scenario: Part of a longer word

- **WHEN** the query is "cat" and an image's own text holds only "category"
- **THEN** that image does not lead

#### Scenario: Only some of the words

- **WHEN** the query has several words and an image's own text holds all but one
- **THEN** that image does not lead

#### Scenario: A script without spaces

- **WHEN** the query is a run of characters in a script without spaces and a longer run on an image holds it unbroken
- **THEN** that image leads
