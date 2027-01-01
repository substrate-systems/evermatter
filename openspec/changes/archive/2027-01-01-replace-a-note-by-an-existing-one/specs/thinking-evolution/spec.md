## ADDED Requirements

### Requirement: A timeline holds every note that one note replaced

When a page names several pages under `supersedes`, its timeline SHALL hold each of them with its own predecessors, in the order of the list, every page once and before the page that replaced it. In its `transition`, each replaced version SHALL name the page that replaced it, and carry the reason recorded for its own replacement. When no record names one of several predecessors, its reason SHALL be empty, never that of another.

#### Scenario: One note replaced two others
- **WHEN** note C replaced note A for one reason and later note B for another
- **THEN** the timeline from A, from B and from C is the same: A, B, C
- **AND** A and B each show their own reason, and each names C as the note that replaced it

#### Scenario: A replacement that was undone lends no reason
- **WHEN** note C replaced note A for a recorded reason, then note B by mistake, and the replacement of B was undone
- **THEN** A shows its own reason, and never the reason recorded for B, also after B was moved or deleted, as long as the vault records where A is

#### Scenario: The only replaced note was moved by hand
- **WHEN** a person moved A in the file system, so that no record names its present path
- **THEN** A shows the newest reason that C recorded for a note that is no longer at the path it names

#### Scenario: One of the replaced notes has a history of its own
- **WHEN** note C replaced A and B, and B had replaced an earlier note
- **THEN** the timeline is A, the earlier note, B, C
- **AND** A and B name C as the note that replaced them, and the earlier note names B

#### Scenario: The newer note moved after it replaced others
- **WHEN** note C replaced A and B, and C then moved to another folder
- **THEN** A and B still show their own reasons, and name C at its new place

#### Scenario: Other notes took over the former paths
- **WHEN** A and C moved away, and two other notes at their former paths then replaced one another for a reason of their own
- **THEN** the timeline of A and C does not show that reason, also after the other two notes moved away as well

#### Scenario: Links that run in a loop
- **WHEN** two pages name each other under `supersedes`
- **THEN** the timeline holds each page once

#### Scenario: The note that replaced a version is withheld
- **WHEN** the caller may not see the note that replaced the last version it may see
- **THEN** that version has no `transition`, so neither the note nor its reason shows
