# The Evermatter Cloud release verifier (contain-cloud-controller-compromise D8).
#
# Built from infra/release-verifier as the context, with the repository root as the named
# `repository` context for the licence terms. The image holds this package, its locked
# dependencies and a pinned gh, and no cellctl or key custodian code: it is its own image
# because the key custodian image runs where tenant key material lives, and a network-facing
# verifier does not belong in it. The runtime runs as UID 1000 with a read-only root filesystem
# (templates/release-verifier.yaml): gh and the verifier write only under the /tmp emptyDir,
# and bytecode is compiled at build time.
#
# The Python stages use the same digest-pinned base, so the venv's interpreter symlinks
# resolve in the runtime stage. PYTHON_SLIM_IMAGE in infra/tool-versions.env holds the same
# value; bump both together.
ARG PYTHON_IMAGE=python:3.12-slim@sha256:2f17fc044b579bab302c2e8054d3a686e2cb9a83de48e70534b94cd8ebbe06a9
# Declared here so the FROM line below can name the architecture BuildKit is building for.
ARG TARGETARCH

# gh 2.106.1. BuildKit refuses the download unless its SHA-256 matches the value below, which
# is the release's own checksum file (gh_2.106.1_checksums.txt). Bump version and both hashes together.
FROM scratch AS gh-amd64
ADD --checksum=sha256:1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d \
    https://github.com/cli/cli/releases/download/v2.106.1/gh_2.106.1_linux_amd64.tar.gz /gh.tar.gz
FROM scratch AS gh-arm64
ADD --checksum=sha256:b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024 \
    https://github.com/cli/cli/releases/download/v2.106.1/gh_2.106.1_linux_arm64.tar.gz /gh.tar.gz
FROM gh-${TARGETARCH} AS gh-archive

FROM ${PYTHON_IMAGE} AS build
# The pinned uv writer (infra/tool-versions.env), hash-checked from PyPI.
RUN printf '%s\n' 'uv==0.11.28 --hash=sha256:49fe42df9f42056037473f3876adec1615709b57d3470ed39178ff420f3afb9f --hash=sha256:fab3c31007a611866475824a666f5a721bf0c9335db806355a97fcfba2a6bbb7 --hash=sha256:041e4b80bebc58d7142ac9394370cacd73185fd8d066d6675d14707d83408f6d' > /tmp/uv.txt \
    && pip install --no-cache-dir --require-hashes -r /tmp/uv.txt
WORKDIR /src
COPY pyproject.toml uv.lock ./
# uv.lock pins and hash-checks every dependency; --frozen never rewrites it.
# The project itself is not built (its build backend is not in the lock):
# its source is copied into the venv and compiled below.
RUN UV_PROJECT_ENVIRONMENT=/opt/release-verifier UV_PYTHON=/usr/local/bin/python3 \
    uv sync --frozen --no-dev --no-install-project --compile-bytecode --no-cache
COPY src/releaseverifier /opt/release-verifier/lib/python3.12/site-packages/releaseverifier
RUN /opt/release-verifier/bin/python3 -m compileall -q /opt/release-verifier/lib/python3.12/site-packages/releaseverifier
# Only the binary and its licence leave the archive: the man pages and completions stay behind.
COPY --from=gh-archive /gh.tar.gz /tmp/gh.tar.gz
RUN mkdir /opt/gh && tar --extract --gzip --file /tmp/gh.tar.gz --directory /opt/gh --strip-components=1 --wildcards '*/bin/gh' '*/LICENSE'

# The release workflow builds this stage by name (release_recovery.py verify_build_target).
FROM ${PYTHON_IMAGE} AS release-verifier
# The image ships this repository's FSL-1.1-ALv2 code (docs/licensing/licence-change.md) and
# the gh CLI (MIT, licence at /usr/share/doc/gh/LICENSE). Every build passes the repository
# root as the `repository` context.
LABEL org.opencontainers.image.licenses="FSL-1.1-ALv2"
COPY --from=repository LICENSE /LICENSE
COPY --from=build /opt/release-verifier /opt/release-verifier
COPY --from=build /opt/gh/bin/gh /usr/local/bin/gh
COPY --from=build /opt/gh/LICENSE /usr/share/doc/gh/LICENSE
ENV PATH=/opt/release-verifier/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python3", "-m", "releaseverifier"]
