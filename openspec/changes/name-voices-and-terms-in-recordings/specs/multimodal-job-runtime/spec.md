## MODIFIED Requirements

### Requirement: Multimodal advanced enrichments remain opt-in

Speaker diarization SHALL run by default only on a host where its sidecar is installed, and the operator SHALL be able to turn it off. A standard profile without the sidecar SHALL process OCR, ASR, CLIP, PDF, and Office without diarization.

#### Scenario: Standard profile without advanced enrichments

- **WHEN** a standard installation without the diarization sidecar processes image, audio, and video evidence
- **THEN** baseline OCR, ASR, and CLIP processing is available
- **AND** the worker loads no diarization model

#### Scenario: Installation with the sidecar

- **WHEN** an installation with the diarization sidecar processes a recording and the operator has not turned diarization off
- **THEN** the worker diarizes the recording
