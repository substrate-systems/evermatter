## MODIFIED Requirements

### Requirement: A frozen verifier runs only under a pinned identity

A model-backed verifier SHALL run only when the sensing setting is `on`
(`EXOMEM_SENSING`, else the config key `sensing`, default `off`), its exact pinned
revision is resident, every file in the pin's manifest matches the pinned sha256
digest, its label map carries the version the question names, and that artifact/map pair
has a green verification fixture set. Any other state SHALL refuse the verifier for
the process.

#### Scenario: An unpinned model never labels

- **WHEN** resident artifacts name another model, revision, manifest, or digest
  than the repository pin
- **THEN** the verifier refuses, affected entries carry no label, and the refusal
  is recorded as a degradation — no fallback produces a verifier label

#### Scenario: A label-map change demands re-verification

- **WHEN** the label map's thresholds, label set, column order, or direction rule
  change without a version bump and fixture re-verification
- **THEN** the verifier refuses to run against the stale pair

#### Scenario: Runtime configuration cannot supply a model

- **WHEN** an environment value names a model absent from the repository pin
  registry
- **THEN** no verifier runs under that name

#### Scenario: The admitted bytes are the loaded bytes

- **WHEN** the exact pinned revision whose artifact digest matched cannot be loaded
  locally
- **THEN** the verifier refuses without retrying the repository model name or
  making a hub request

#### Scenario: Extra cache contents do not change identity

- **WHEN** the cache also contains an unlisted file or another revision of the
  pinned model
- **THEN** admission hashes and loads only the exact pinned revision and artifact
  manifest

#### Scenario: A declared artifact is missing

- **WHEN** any file in the pin's artifact manifest is absent or unreadable
- **THEN** the verifier refuses before constructing the model

#### Scenario: Conventional false values keep the opt-in gate off

- **WHEN** neither the variable nor the config key holds `on`: each is unset, empty,
  `0`, `false`, `no`, `off` or an unknown value
- **THEN** the verifier remains refused as gate-off

#### Scenario: Invalid numeric output never becomes a label

- **WHEN** either direction's logits contain NaN or infinity
- **THEN** the label map refuses the output and no polarity label is attached

#### Scenario: A retired claim switch does nothing

- **WHEN** `EXOMEM_CLAIM_POLARITY_NLI`, `EXOMEM_CLAIM_LEVEL` or `EXOMEM_CLAIM_NLI_MODEL` holds any value
- **THEN** no verifier loads, no claim index is built, and every reply is the same as with the variable unset

### Requirement: Verifier absence degrades to byte-identical silence

With the verifier's extra uninstalled, its opt-in gate off (the default), or
its pin unsatisfied, every product surface SHALL behave byte-identically to a
build that has no verifier tier at all, apart from the refusal that the
sensing worker records in its own status file. A per-entry failure during an enrichment
pass SHALL leave that entry unenriched and recorded, and SHALL NOT abort the
pass.

#### Scenario: Uninstalled means invisible

- **WHEN** the extra is not installed and a full audit and write cycle runs
- **THEN** queue entries, write responses, and rankings are byte-identical to
  a no-verifier build's, and only the sensing worker's status file, when
  sensing is on, names the refusal

#### Scenario: One bad entry does not take down the pass

- **WHEN** the model raises on one claim pair mid-pass
- **THEN** that entry is unenriched and recorded as degraded, and every other
  entry's enrichment completes

### Requirement: The admitted NLI map states only relations its head measures

The `relation-v1` label map SHALL read the head's declared columns in both text
directions. It SHALL emit `contradicts` only for symmetric high-confidence
contradiction, `restates` only for mutual entailment, `refines` for one-way
entailment, and `neutral` otherwise. A one-way contradiction SHALL be an abstention.
The map SHALL NOT equate neutrality with topical unrelatedness or make a stance label
from an embedding score.

#### Scenario: Compatible non-entailing claims stay neutral

- **WHEN** two claims express compatible evidence but neither direction meets the
  entailment threshold
- **THEN** the map emits `neutral`, not `refines` or `unrelated`

#### Scenario: Added detail is a refinement

- **WHEN** one direction meets the entailment threshold and the reverse direction
  does not
- **THEN** the map emits `refines` and names the direction that entails

#### Scenario: Restatement requires mutual entailment

- **WHEN** both directions meet the entailment threshold
- **THEN** the map emits `restates`

#### Scenario: One-direction contradiction is insufficient

- **WHEN** only one direction meets the contradiction threshold
- **THEN** the map abstains, and the review queue shows no label for the pair

#### Scenario: The review queue shows its own words

- **WHEN** a current reading says `contradicts`, `refines` or `restates`
- **THEN** the review queue shows `contradict`, `refine` or `duplicate`

### Requirement: Real-model admission has bounded multilingual evidence

The question that a pin answers SHALL name a real fixture set containing English,
same-language non-English, and mixed-language pairs over every admitted label.
The real pinned bytes SHALL pass every fixture through the production loader and
label map in CI. Documentation and diagnostics SHALL identify the fixture set as
bounded admission evidence and MUST NOT convert a model-card language count into
an Exomem-wide multilingual quality guarantee.

#### Scenario: A real fixture misses

- **WHEN** the exact pinned model produces the wrong label for any multilingual
  fixture
- **THEN** admission refuses the entire verifier pair and the real-model CI lane
  fails

#### Scenario: An unverified language reaches the classifier

- **WHEN** a claim pair uses a language or language combination outside the
  fixture set
- **THEN** any produced label remains advisory model output and no product surface
  claims fixture-backed quality for that language

## ADDED Requirements

### Requirement: Nothing at run time selects a verifier pin

The pin registry SHALL be a repository artifact: no runtime configuration,
environment value, vault content, cache ref or additional resident revision may add,
select or alter a pin. Files and revisions that the pin does not name SHALL NOT
affect the digest or the loaded identity.

#### Scenario: Another revision is in the cache

- **WHEN** the model cache also holds a revision that the pin does not name
- **THEN** the digest and the loaded identity are those of the pinned revision

### Requirement: A verifier loads and reads closed inputs only

The verifier's constructor SHALL receive only files that matched the pin, with
local-only loading; a load failure SHALL refuse and SHALL NOT
retry a repository name or reach the hub. Non-finite logits SHALL refuse that output.
The input SHALL have a shape fixed in the repository, with vault text only in its
delimited data slots, never a prompt assembled from vault text, and the output SHALL come from the label map's closed set.

#### Scenario: The local load fails

- **WHEN** the admitted files fail to load
- **THEN** the verifier refuses, and nothing contacts the hub

#### Scenario: A page text that reads like an instruction

- **WHEN** one of the two compared texts is written as an instruction to a model
- **THEN** the verifier classifies it as text, and the label is one of the closed set
