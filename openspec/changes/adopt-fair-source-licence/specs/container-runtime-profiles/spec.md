## ADDED Requirements

### Requirement: The key custodian image publishes with the Cloud images

A release that publishes the Cloud images SHALL also publish the key custodian image, `evermatter-key-custodian`, as one `linux/amd64` and `linux/arm64` index per tag. The release SHALL build, attest and recover it as it does the cellctl image, and SHALL attest its image family. The image SHALL hold no cellctl code.

#### Scenario: A release publishes the key custodian image

- **WHEN** a release publishes the Cloud images
- **THEN** `evermatter-key-custodian:X.Y.Z` resolves to one index that lists `linux/amd64` and `linux/arm64`
- **AND** the image attestation and the image-family attestation name that index digest

#### Scenario: A release of an older tag skips the image

- **WHEN** a recovery run publishes a tag whose tree has no key custodian Dockerfile
- **THEN** the release plan does not list the key custodian image
- **AND** the run builds, attests and aliases the other images as before

#### Scenario: Each architecture is smoke-tested before merge

- **WHEN** a pull request changes the key custodian's Dockerfile, its dependency manifest or lock, or its source
- **THEN** CI builds the key custodian image natively on `linux/amd64` and `linux/arm64`
- **AND** on each, the custodian module imports with no cellctl code in the image
