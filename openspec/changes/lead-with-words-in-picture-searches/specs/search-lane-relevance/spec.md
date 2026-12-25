## ADDED Requirements

### Requirement: Words On Pictures Lead Only While A Setting Is On

The setting `EVERMATTER_SEARCH_PICTURE_WORDS` SHALL switch the turns for pictures that hold the words, the look for those words, and the order by path of equally similar pictures. It SHALL be off by default, and only the value `on` SHALL switch it on. While it is off, a search SHALL give the results, order and reads that it gives without these requirements. Every requirement on them applies only while it is on.

#### Scenario: The setting is not set

- **WHEN** the setting is absent or `off`, a hybrid search is restricted to images, and one image's own text holds the query word
- **THEN** that image keeps the place that the search gives it without turns
- **AND** the search looks in no page for the words

#### Scenario: The setting is switched on

- **WHEN** the service starts with the setting `on` and the same search is asked
- **THEN** that image ranks first

### Requirement: An Engine Without The Rule Hands The Search Over

While the rule is switched on, an engine that serves searches and does not have the rule SHALL hand a search restricted to pictures to the engine that has it. It SHALL NOT answer with an order of its own.

#### Scenario: Another engine serves searches

- **WHEN** the setting is `on`, and an engine without the rule receives a search restricted to pictures
- **THEN** the order of the results is the one that the engine with the rule gives

### Requirement: A Picture That Holds The Words Leads

In a hybrid search restricted to pictures, by file kind or by recognised people, the first turn SHALL take the next picture whose own text holds every word of the query. The second SHALL take the next unplaced picture of the order that the search gives without this requirement, whatever it holds. The turns SHALL repeat, after a rerank too, and the rest SHALL follow the last such picture. So a picture at place r of that order never ranks below 2r.

#### Scenario: One picture holds the word

- **WHEN** a search is restricted to images, one image's own text holds the query word, and that image is the least similar one
- **THEN** that image ranks first
- **AND** the other images follow in the order they had

#### Scenario: Many pictures hold a common word

- **WHEN** a search is restricted to images and many images behind the first photos hold the query word
- **THEN** every second result is the next of those photos, in the order they had

#### Scenario: Pictures with all the words already lead

- **WHEN** four images hold every word of the query, four hold some of them, and the eight stand in that order
- **THEN** the eight keep that order
- **AND** a page of four shows the four images that hold every word

#### Scenario: No picture holds the words

- **WHEN** a search is restricted to images and no image holds every word of the query
- **THEN** the results and their order are those of the search without this requirement

#### Scenario: The word index fails

- **WHEN** the BM25 lane fails and the keyword lane finds the image that holds the query word
- **THEN** that image ranks first

### Requirement: Other Searches Keep Their Order

A keyword search, a vector search and a search that is not restricted to pictures SHALL keep their order, whatever words a picture holds. When a picture search also reaches outside the managed folder, that step SHALL choose and order the page by its own rule after the turns.

#### Scenario: A keyword search for pictures

- **WHEN** a keyword search is restricted to images and one image's own text holds the query word
- **THEN** the results and their order are those of the search without turns

#### Scenario: A search of everything

- **WHEN** a search is not restricted to pictures and an image holds the query word
- **THEN** the results and their order are those of the search without turns

### Requirement: A Withheld Page Takes No Turn

A picture SHALL count as one that holds the words only when it is released to the reader, and so is the page that holds them. A picture that release withholds SHALL take no turn. The turns SHALL be those that the rule takes over the pages released to that reader, in the order that the search gives without turns. This requirement does not cover that order itself: a withheld page's place in the word lanes and in the pool of a rerank can still move it.

#### Scenario: A withheld picture holds the word

- **WHEN** release withholds from a reader the only image that holds the query word
- **THEN** that image neither counts as one that holds the word nor takes a turn
- **AND** the released images stand in the order that the search gives without turns

#### Scenario: A withheld frame holds the word

- **WHEN** release withholds the only frame of a video that holds the query word, and not the video
- **THEN** that video does not lead

### Requirement: Turns Take No Picture From The Rerank

When a search takes turns, the reranker SHALL score the leading results that it scores without them and, beside these, the page that the turns alone would show. That page adds only pictures that hold the words, at most half of the limit, rounded up. The turns SHALL be taken again after the rerank. The former results alone SHALL decide whether the rerank runs. A result that the cap leaves unscored SHALL follow the scored results of its kind.

#### Scenario: The reranker prefers a photo behind the first places

- **WHEN** the limit is 4, many images hold the query word, and the reranker prefers a photo at place 8 of the order without turns
- **THEN** that photo is the first of the results that do not hold the word

#### Scenario: Images with the word fill the first places

- **WHEN** images that hold the query word fill every place that a rerank scores
- **THEN** they stand in the order of the reranker, and no photo behind them takes a place before them

### Requirement: Pictures Scored Only For The Turns Take First Turns

A picture that a rerank scores only because of the turns is not in the order that the search gives without them, so it SHALL take first turns only. A picture that holds the words SHALL rank no lower than in that order, unless the reranker puts such a picture before it.

#### Scenario: The reranker prefers the pictures that the turns brought

- **WHEN** the limit is 10, images behind every place that a rerank scores hold the query word, and the reranker puts five of these first and one photo next
- **THEN** that photo is the second result

### Requirement: A Picture's Own Text Is What Was Read Off It

A picture's own text SHALL be its extracted text and its current client and person readings. For a video it is the transcript, or the text of one frame or one further part. Title, file name, folder, tags, caption, notes, a transcript's times and speakers' labels, words that the reader was not sure of, and marks that stand for missing text SHALL NOT count.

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

### Requirement: A Doubted Reading Does Not Count

A client or person reading whose confidence lies under the floor that withholds a printed word from search SHALL NOT count as own text. The floor is 70 of 100 unless the installation sets another. A reading at the floor SHALL count. A reading without a confidence SHALL count, because nobody doubted it.

#### Scenario: A reading just under the floor

- **WHEN** a client read the query word off an image with confidence 0.69 and the floor is 70 of 100
- **THEN** that image does not lead

#### Scenario: A reading at the floor

- **WHEN** a client read the query word off an image with confidence 0.70 and the floor is 70 of 100
- **THEN** that image leads

### Requirement: A Picture's Words Match Whole

A text SHALL hold a query word only when the word stands in it whole, split and case folded as in the BM25 lane and before stemming, in any order. An accented Latin word of the text SHALL also match without its accents. In a script without spaces, the query's whole run SHALL stand unbroken in a run of the text; one line break between two characters of such scripts SHALL NOT break a run. A query without letters or digits is held by no picture.

#### Scenario: Part of a longer word

- **WHEN** the query is "cat" and an image's own text holds only "category"
- **THEN** that image does not lead

#### Scenario: Only some of the words

- **WHEN** the query has several words and an image's own text holds all but one
- **THEN** that image does not lead

#### Scenario: A script without spaces

- **WHEN** the query is a run of characters in a script without spaces and a longer run on an image holds it unbroken
- **THEN** that image leads

#### Scenario: A run that wraps on the picture

- **WHEN** the query is "非常出口", one image says "非常" and "出口はこちら" on two lines, and another has an empty line between "非常" and "出口"
- **THEN** only the first image leads

### Requirement: The Search For A Picture's Words Is Bounded

A search SHALL look for the words in the first 256 pages that the word lanes matched. Results come by their better place in the two lanes and then by path, and the pages of one result by path. Of these pages it SHALL open at most 32 to look for readings; for any further page the extracted text alone decides. A picture outside these bounds SHALL count as one that does not hold the words.

#### Scenario: A word that a whole library shares

- **WHEN** thousands of images hold the query word
- **THEN** the search reads the text of 256 pages at most to find those that lead

### Requirement: The Search For A Picture's Words Ends At The Deadline

When the deadline of the call passes, the look for the words SHALL stop before the next page, the pages that it did not reach SHALL count as pages that do not hold the words, and the reply SHALL name the stage among those that the deadline cut.

#### Scenario: The deadline passes between two images

- **WHEN** the deadline passes after the search checked the first of two images that hold the query word
- **THEN** only the first image counts as one that holds the word
- **AND** the reply names the stage as cut

### Requirement: Equally Similar Pictures Rank By Path

Pictures of equal similarity to a query SHALL rank by the path of the picture file, and the frames of one video by their time, whatever the number of pictures in the library.

#### Scenario: Two libraries of different size

- **WHEN** two images have the same similarity in a library of 12 pictures and in one of 61
- **THEN** the image with the lower path ranks first in both
