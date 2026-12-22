## ADDED Requirements

### Requirement: A Picture That Holds The Words Leads

In a hybrid search restricted to pictures, by file kind or by recognised people, the pictures whose own text holds every word of the query SHALL take turns with the other pictures, one of them first. Each kind SHALL keep the order that the search gives it without this requirement, after a rerank too. When one kind runs out, the rest of the other SHALL follow. When no picture holds the words, the order SHALL NOT change.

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

### Requirement: Turns Take No Picture From The Rerank

When a search takes turns, the reranker SHALL score the leading results that it scores without them and, beside these, the page that the turns alone would show. That page adds at most half of the limit, rounded up. The turns SHALL be taken again after the rerank. The former results alone SHALL decide whether the rerank runs. A result that the cap leaves unscored SHALL follow the scored results of its kind.

#### Scenario: The reranker prefers a photo behind the first places

- **WHEN** the limit is 4, many images hold the query word, and the reranker prefers a photo at place 8 of the order without turns
- **THEN** that photo is the first of the results that do not hold the word

#### Scenario: Images with the word fill the first places

- **WHEN** images that hold the query word fill every place that a rerank scores
- **THEN** the next photo without the word still takes the second place

### Requirement: A Picture's Own Text Is What Was Read Off It

A picture's own text SHALL be its extracted text and its current client and person readings. For a video it is the transcript, or the text of one frame or one further part. Title, file name, folder, tags, caption, notes, words that the reader was not sure of, and marks that stand for missing text SHALL NOT count.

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

A search SHALL look for the words in the first 256 pages that the word lanes matched. Results come by their better place in the two lanes and then by path, and the pages of one result by path. Of these pages it SHALL open at most 32 to look for readings; for any further page the extracted text alone decides. A picture outside these bounds SHALL keep its order among the pictures that do not hold the words.

#### Scenario: A word that a whole library shares

- **WHEN** thousands of images hold the query word
- **THEN** the search reads the text of 256 pages at most to find those that lead

### Requirement: Equally Similar Pictures Rank By Path

Pictures of equal similarity to a query SHALL rank by the path of the picture file, and the frames of one video by their time, whatever the number of pictures in the library.

#### Scenario: Two libraries of different size

- **WHEN** two images have the same similarity in a library of 12 pictures and in one of 61
- **THEN** the image with the lower path ranks first in both
