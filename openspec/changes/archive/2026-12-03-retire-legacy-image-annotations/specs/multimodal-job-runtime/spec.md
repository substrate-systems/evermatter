## MODIFIED Requirements

### Requirement: Multimodal advanced enrichments remain opt-in

Speaker diarization SHALL remain off unless an operator enables it. A standard profile SHALL process OCR, ASR, CLIP, PDF, and Office without diarization.

#### Scenario: Standard profile without advanced enrichments

- **WHEN** a standard installation processes image, audio, and video evidence with diarization off
- **THEN** baseline OCR, ASR, and CLIP processing is available
- **AND** the worker loads no diarization model
