## ADDED Requirements

### Requirement: An import maps as many fields as a collection holds

An import mapping SHALL be able to name as many fields as an item schema holds, and a draft from a saved file SHALL take as many columns. The import SHALL add no smaller limit. The fields that the collection already declares and the targets of a `time` mapping SHALL count toward that number.

#### Scenario: A file of 80 columns

- **WHEN** an agent sends the create and start calls that a preview drafted from a file of 80 columns
- **THEN** the collection's rows hold all 80

### Requirement: Columns beyond a full collection have a place

When a file has more columns than the collection can hold, the draft SHALL name the columns that it leaves out, say how many they are, and carry the preview that drafts a further collection of them under the same key. Its `next` SHALL name that preview. Each further draft SHALL do the same until no column is left. A column whose name no mapping can name SHALL be listed with how to keep it, and SHALL NOT stop the draft of the other columns.

#### Scenario: A file of 300 columns

- **WHEN** an agent sends each draft's calls, and then the preview for the rest, until a draft has none
- **THEN** the collections together hold every column of the file once, and the key in each

### Requirement: A column of a wide file is kept once

A column of one file SHALL go to one collection only, apart from the key, also when the agent's mapping named it for an earlier one and its import has written no row yet. A file that is kept a second time on request SHALL get every column again. The draft SHALL name the columns that it leaves out for this and the collection that keeps them.

#### Scenario: A column that the agent named in the first draft

- **WHEN** the mapping of the first draft names column 190 of a file of 200 columns, and the preview for the rest is sent after its import
- **THEN** the further draft does not take column 190, and names the collection that keeps it

### Requirement: A file whose rows are keyed by ids gets a short draft

A draft's list of columns SHALL name at most 200, and a longer one SHALL give the count and the call that reads the paths of the sampled rows. When the columns would fill more than 8 collections, the draft SHALL offer no further one. It SHALL say that such a file mostly holds ids as column names, how to import it, and how to go on if the columns are real.

#### Scenario: A file whose rows are keyed by ids

- **WHEN** an agent previews a file in which each row has columns of its own, 1,800 in all
- **THEN** the draft names 200 of the columns that it leaves out and their count, offers no further collection, and says to import a copy with one row per thing

### Requirement: A newer export refreshes every collection of a wide file

When a listed collection holds a saved file's rows and agrees with them, the preview's `next` SHALL name its refresh, and then the refresh of each sibling that maps columns of the file which the ones before it do not. The reply SHALL carry each call. A number of collections or the time of the search SHALL NOT cut the siblings.

#### Scenario: A second export of a file of 300 columns

- **WHEN** a file of 300 columns was kept in three collections, and a newer export with changed values and one more row is previewed
- **THEN** `next` names three refreshes and no extension
- **AND** after them the three collections hold the newer values and the new row in every column

#### Scenario: Parts that were refreshed from different exports

- **WHEN** one of the three was refreshed from a second export and the others from a third, and a fourth is previewed
- **THEN** `next` names the three refreshes

### Requirement: Only import jobs make collections siblings

Two collections SHALL count as siblings only when their import jobs took the same rows by the same key from one same file, each for columns of its own. The first file that both read SHALL decide. A collection whose columns go with several sets of one file SHALL belong to the set that was the newest when it began. A preview SHALL NOT name the refresh of a collection that agrees with the rows and is no sibling, and SHALL say that it is a list of its own.

#### Scenario: Two lists from one app that differ by one column

- **WHEN** two people's lists share ids, one list does not map a column that was empty in its first export, and a newer export of that list has the column filled
- **THEN** `next` names the refresh of that list alone and the extension that adds the column
- **AND** after the named calls the other list is unchanged

#### Scenario: A file that was kept twice

- **WHEN** a file of 300 columns is kept a second time in collections of their own, and a newer export is previewed
- **THEN** the second set holds every column too, and `next` names the three collections of one set

#### Scenario: A whole copy after a narrow one

- **WHEN** a collection keeps 5 of a file's 300 columns, the whole file is then kept in three collections, and a newer export is previewed
- **THEN** `next` names the refresh of the three, and after them every column holds the newer values
- **AND** no column of the file is offered again

### Requirement: Another list of the same rows is named with all its parts

When another list that holds a file's rows fills several collections, `next` SHALL name all of them as one list, and the reply SHALL list each with its calls.

#### Scenario: Two whole copies of a wide file

- **WHEN** a file of 300 columns was kept twice, in three collections each, and a newer export is previewed
- **THEN** `next` names the refreshes of one copy and the three collections of the other, and the reply lists the calls of all six

### Requirement: A preview's work does not grow with the jobs of other files

The search for the collections of one file SHALL read only import jobs of the collections and files that it asks about, and a bounded number of them.

#### Scenario: A store with many finished imports

- **WHEN** a store holds thousands of finished import jobs of other files
- **THEN** the search reads none of them

### Requirement: A column that no field can take is named

When a column of the file has values of mixed types and no sibling maps it, `next` SHALL say that no field can take it, and SHALL NOT offer an extension or a further collection for it.

#### Scenario: Numbers and words in one column

- **WHEN** a newer export has a column with numbers and words beside a full collection
- **THEN** `next` names the column and why it is not kept, and offers no call for it

### Requirement: An extension offers only columns that no sibling collection maps

The extension that a preview offers for a collection, and the revise that it drafts, SHALL leave out every column that a sibling maps, and name the collection that keeps it. The offer SHALL be absent when no column is left. When neither the collection nor a sibling has room, the preview SHALL offer a further collection with the same key instead. The draft SHALL still take a column that the mapping names.

#### Scenario: A second export with one more column

- **WHEN** the newer export also has a column that the first one did not have
- **THEN** the preview offers an extension of one path, and its draft adds that column alone

#### Scenario: One more column beside a full collection

- **WHEN** the one collection of the file holds 128 fields, and a newer export has one more column
- **THEN** the preview offers the refresh, and a further collection that takes that column and the key

### Requirement: An unfinished search offers no extension

When the search for the collections of a file's rows did not finish, or left out a collection that holds some of its ids and is no sibling, `next` SHALL offer no extension and no further collection for new columns. It SHALL say so and how to go on. Collections that were not compared SHALL NOT hold back the draft of a new collection.

#### Scenario: More collections hold the ids than a preview compares

- **WHEN** a collection leads, the file has a new column, and two more collections hold some of its ids and were not compared
- **THEN** `next` names the refreshes, says that two were not compared, and offers no extension

### Requirement: A draft of a wide file says what the daily limit leaves missing

While a file needs more than one automatic collection, each draft SHALL say how many are missing when the daily limit refuses its create, and that the person's yes or the next day goes on.

#### Scenario: The limit is reached after the first of three

- **WHEN** the create of the second collection is refused
- **THEN** its draft says that two are missing, and the same create without `automatic` is accepted

### Requirement: A later import fills the columns that an earlier one left out

A preview of a saved file whose ids a collection holds SHALL offer the extension that adds the columns no saved import maps. Importing it SHALL update the rows with those ids, add no row for them, and keep every field that the new mapping does not name.

#### Scenario: A file that an earlier release cut at its 64th column

- **WHEN** the same file is previewed again, and the drafted revise and start calls are sent
- **THEN** the same rows hold every column, and no row is added

### Requirement: A shortened import reply goes on where it stopped

A preview that lists only part of the source paths, a `check_sum` that lists only part of its groups, and a job status that lists only part of the rejected rows SHALL each say how many are left and name the request that lists the next ones, by `after`. Repeating it SHALL list every one once. Findings on the mapping SHALL NOT be cut.

#### Scenario: A job that rejected 250 rows

- **WHEN** a caller follows each status reply's call until a reply has none
- **THEN** the replies together name all 250 rows once

#### Scenario: A sum over more groups than one report lists

- **WHEN** a caller repeats the preview with `check_sum.after` set as the reply says
- **THEN** the reports together give every group once, and each report gives the same total

### Requirement: A preview says when the rows hold more paths than it follows

A preview SHALL hold at most 10,000 paths, which only stops a file whose rows are keyed by ids. When the rows hold more, every page SHALL say so, the last one too, with or without a collection.

#### Scenario: The last page of a file of 12,000 paths

- **WHEN** a caller reads the last page of the paths that a preview holds
- **THEN** the page names no further page, and says that the rows hold more paths
