# The Evermatter Cloud key custodian (contain-cloud-controller-compromise D9,
# adopt-fair-source-licence D8).
#
# Built from infra/key-custodian as the context, with the repository root as the named
# `repository` context for the licence terms. The image holds this package and its
# locked dependencies, and no cellctl code. The runtime runs as UID 1000 with a
# read-only root filesystem (templates/key-custodian.yaml): nothing is written at
# runtime except the heartbeat under the /tmp emptyDir, and bytecode is compiled at
# build time. The chart's exec probe calls `python3`, which the venv on PATH provides.
#
# Both stages use the same digest-pinned base, so the venv's interpreter
# symlinks resolve in the runtime stage. PYTHON_SLIM_IMAGE in infra/tool-versions.env
# holds the same value; bump both together.
ARG PYTHON_IMAGE=python:3.12-slim@sha256:2f17fc044b579bab302c2e8054d3a686e2cb9a83de48e70534b94cd8ebbe06a9

FROM ${PYTHON_IMAGE} AS build
# The pinned uv writer (infra/tool-versions.env), hash-checked from PyPI.
RUN printf '%s\n' 'uv==0.11.28 --hash=sha256:49fe42df9f42056037473f3876adec1615709b57d3470ed39178ff420f3afb9f --hash=sha256:fab3c31007a611866475824a666f5a721bf0c9335db806355a97fcfba2a6bbb7 --hash=sha256:041e4b80bebc58d7142ac9394370cacd73185fd8d066d6675d14707d83408f6d' > /tmp/uv.txt \
    && pip install --no-cache-dir --require-hashes -r /tmp/uv.txt
WORKDIR /src
COPY pyproject.toml uv.lock ./
# uv.lock pins and hash-checks every dependency; --frozen never rewrites it.
# The project itself is not built (its build backend is not in the lock):
# its source is copied into the venv and compiled below.
RUN UV_PROJECT_ENVIRONMENT=/opt/key-custodian UV_PYTHON=/usr/local/bin/python3 \
    uv sync --frozen --no-dev --no-install-project --compile-bytecode --no-cache
COPY src/keycustodian /opt/key-custodian/lib/python3.12/site-packages/keycustodian
RUN /opt/key-custodian/bin/python3 -m compileall -q /opt/key-custodian/lib/python3.12/site-packages/keycustodian

# The release workflow builds this stage by name (release_recovery.py verify_build_target).
FROM ${PYTHON_IMAGE} AS key-custodian
# The image ships only this repository's FSL-1.1-ALv2 code (docs/licensing/licence-change.md),
# with the licence terms. Every build passes the repository root as the `repository` context.
LABEL org.opencontainers.image.licenses="FSL-1.1-ALv2"
COPY --from=repository LICENSE /LICENSE
COPY --from=build /opt/key-custodian /opt/key-custodian
ENV PATH=/opt/key-custodian/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python3", "-m", "keycustodian"]
