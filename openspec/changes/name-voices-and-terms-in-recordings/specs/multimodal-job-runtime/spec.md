## RENAMED Requirements

- FROM: `### Requirement: Multimodal advanced enrichments remain opt-in`
- TO: `### Requirement: The diarization sidecar is built only where diarization can run`

## MODIFIED Requirements

### Requirement: The diarization sidecar is built only where diarization can run

The installer and the upgrade SHALL build the diarization sidecar only where `EVERMATTER_DIARIZE` is truthy, or is unset with the diarization install profile and the diarizer's device on a usable CUDA GPU. Readiness and `doctor` SHALL evaluate this rule at runtime and, when it holds and the active lock has no sidecar, warn with the build command. A host without it SHALL process OCR, ASR, CLIP, PDF, and Office without diarization. Whether diarization runs SHALL follow `speaker-diarization`.

#### Scenario: Standard profile without advanced enrichments

- **WHEN** a standard installation without the diarization sidecar processes image, audio, and video evidence
- **THEN** baseline OCR, ASR, and CLIP processing is available
- **AND** the worker loads no diarization model

#### Scenario: An upgrade changes the sidecar lock

- **WHEN** an upgrade brings a new sidecar lock to an install whose profile includes diarization and whose diarizer resolves to a usable CUDA GPU, with `EVERMATTER_DIARIZE` unset
- **THEN** the upgrade builds the sidecar for the new lock

#### Scenario: A host that diarizes only on a CPU

- **WHEN** an install's diarizer resolves to the CPU and `EVERMATTER_DIARIZE` is unset
- **THEN** the installer and the upgrade build no sidecar

#### Scenario: The operator has turned diarization off

- **WHEN** an install has `EVERMATTER_DIARIZE=off`
- **THEN** the installer and the upgrade build no sidecar

#### Scenario: Diarization is on but the sidecar is missing

- **WHEN** `EVERMATTER_DIARIZE` is truthy and the active lock has no sidecar
- **THEN** the readiness line and `doctor` warn, not at INFO, and name the command that builds it

#### Scenario: A host comes to diarize by default after the install

- **WHEN** `EVERMATTER_DIARIZE` is unset, the install profile includes diarization, and the active lock has no sidecar
- **AND** the diarizer's device now resolves to a usable CUDA GPU, because the GPU became usable or the owner set a bulk-GPU mode or `EVERMATTER_DIARIZE_DEVICE=cuda`
- **THEN** the readiness line at the next worker start and `doctor` warn, not at INFO, and name the command that builds the sidecar
- **AND** the next upgrade builds it
