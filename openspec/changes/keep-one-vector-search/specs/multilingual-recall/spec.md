## MODIFIED Requirements

### Requirement: A recall sidecar records its vector space and nothing mixes spaces

Every recall sidecar SHALL record the encoder that wrote it: the model, the encoder's fingerprint when a profiled encoder was resident (for a served model this names its revision, quantisation, file format and artefact digest), and the vector width. The width SHALL be read from that record wherever vectors are read, stored or reused, including the claims sidecar and warm-up. A sidecar with rows and no record SHALL be read as `BAAI/bge-base-en-v1.5` at 768 dimensions.

A write of another width SHALL be refused and leave the sidecar unchanged. A query SHALL be encoded for the sidecar the vector lane reads: the serving sidecar, or the build's sidecar while a build serves recall. It SHALL be encoded after that sidecar's encoder is checked against its record and before anything is encoded; when no encoder here serves that space, or a query vector encoded for one sidecar meets another, the vector lane SHALL be reported `unavailable` with reason `vector_space_mismatch`, and the lexical, keyword, graph and temporal lanes SHALL serve. Two fingerprints SHALL be compared exactly when both are known. The claims sidecar SHALL serve nothing from another space and SHALL re-encode every claim under the new one.

#### Scenario: A 1024-dimension sidecar round-trips

- **WHEN** bge-m3 vectors are written to an empty sidecar and read back by a new index
- **THEN** its record names bge-m3 at 1024 dimensions, and search, the matrix and stored-vector reuse all read 1024-dimension rows

#### Scenario: Another build of the same model is refused

- **WHEN** the resident encoder is the sidecar's model but runs bytes with another artefact digest, and no build in the resident encoder's space serves recall
- **THEN** the vector lane is `unavailable` with `vector_space_mismatch`, the query is never encoded, and lexical recall answers
