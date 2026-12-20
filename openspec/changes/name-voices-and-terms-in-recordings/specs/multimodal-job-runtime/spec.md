## RENAMED Requirements

- FROM: `### Requirement: Multimodal advanced enrichments remain opt-in`
- TO: `### Requirement: The install profile decides whether the diarization sidecar is built`

## MODIFIED Requirements

### Requirement: The install profile decides whether the diarization sidecar is built

The installer and the upgrade SHALL build the diarization sidecar for each release whose install profile includes the diarization extra, whatever `EVERMATTER_DIARIZE` says, and SHALL build none for any other profile. A profile without the sidecar SHALL process OCR, ASR, CLIP, PDF, and Office without diarization. When diarization runs on a host with the sidecar SHALL follow `speaker-diarization`.

#### Scenario: Standard profile without advanced enrichments

- **WHEN** a standard installation without the diarization sidecar processes image, audio, and video evidence
- **THEN** baseline OCR, ASR, and CLIP processing is available
- **AND** the worker loads no diarization model

#### Scenario: An upgrade changes the sidecar lock

- **WHEN** an upgrade of an install whose profile includes diarization brings a new sidecar lock, and `EVERMATTER_DIARIZE` is unset
- **THEN** the upgrade builds the sidecar for the new lock

#### Scenario: The operator has turned diarization off

- **WHEN** an install whose profile includes diarization has `EVERMATTER_DIARIZE=off`
- **THEN** the installer and the upgrade still build the sidecar
- **AND** no recording is diarized unless its request sets `diarize: true`
