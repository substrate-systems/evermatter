## MODIFIED Requirements

### Requirement: Explicit Model Pre-Download Command

The system SHALL provide an `exomem warm` CLI subcommand that preloads the embedding model, the
reranker and, when enabled, the CLIP model, and fetches the second OCR reader's served artifact when
that reader needs one. It SHALL report each step with its duration and exit `0` on success or `1` if a
required step failed. An optional `--vault` flag SHALL also warm that vault's lexical caches. Under
`EXOMEM_DISABLE_EMBEDDINGS` it SHALL only fetch the artifact and say that it skips the models.

#### Scenario: Warm command pre-downloads models with visible progress

- **WHEN** `exomem warm` is run on a TTY against an installation without cached models
- **THEN** Hugging Face download progress is visible for each model
- **AND** the command reports a duration for each step and exits `0` on success

#### Scenario: Warm command also warms lexical caches with --vault

- **WHEN** `exomem warm --vault <path>` is run without `EXOMEM_DISABLE_EMBEDDINGS`
- **THEN** the parsed-page cache, BM25 corpora, and wikilink resolver for that vault are warmed in
  addition to the model preloads

#### Scenario: Warm command respects the embeddings kill switch

- **WHEN** `exomem warm` is run with `EXOMEM_DISABLE_EMBEDDINGS` set
- **THEN** search-model preloads are skipped with an explanatory message
- **AND** the command does not fail because of the skipped models
- **AND** `--vault` warms no lexical caches

#### Scenario: Warm command fetches the second reader's artifact on a lexical-only install

- **WHEN** `exomem warm` is run with `EXOMEM_DISABLE_EMBEDDINGS` set and the second OCR reader's
  setting names a script that reads from the served artifact
- **THEN** the command fetches the artifact and reports the step
- **AND** it exits `1` when the fetch fails

#### Scenario: Warm command reports failure

- **WHEN** `exomem warm` is run and a required model preload fails
- **THEN** the command exits `1`
- **AND** the failure is reported per step so the operator knows which model failed
