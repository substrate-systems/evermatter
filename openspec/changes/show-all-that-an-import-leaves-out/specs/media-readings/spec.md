## MODIFIED Requirements

### Requirement: Readings cost bounded work

Server OCR SHALL keep word boxes for at most 2,000 words per pass, encoded in at most 160 KiB, one bound for the job result and the page; a pass past either bound SHALL keep its text without boxes. Search SHALL test each current reading against the server words of its page only. A view SHALL list at most 100 overlapping readings and SHALL count the readings it leaves out and say that a smaller part of the picture shows them, and SHALL read each page once per call.

#### Scenario: A dense page is read

- **WHEN** OCR reads more words than the bound
- **THEN** the page keeps its text without word boxes, and a later reading is added beside the text

#### Scenario: A picture with more readings than a view lists

- **WHEN** a shown part of a picture has more than 100 readings
- **THEN** the view lists 100 of them, counts the others and says that a smaller part shows them
